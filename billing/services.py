from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from dues import services as due_services
from inventory import services as inventory_services
from orders import services as order_services
from orders.models import Order, OrderItem, OrderStatus, OrderType

from .models import AdjustmentType, Bill, BillCounter, BillLine, Customer

_TWO_PLACES = Decimal("0.01")
_ZERO = Decimal("0.00")

# Lines with these order types get packed, so they carry a packaging charge
# (OrderItem.packaging_cost is already 0 on dine-in lines; this is a second guard).
_PACKAGED_ORDER_TYPES = (OrderType.TAKEAWAY, OrderType.DELIVERY)

# Re-exported so views.py (and anything else importing from billing.services)
# can catch it the same way orders.services already aliases it — settling is
# now the point where a shortfall can actually surface (see settle_with_bill).
InsufficientStockError = inventory_services.InsufficientStockError

# Order.order_type -> the single letter used at the front of a printed
# receipt's order code (see _order_code). Extend this if more order types
# are added; anything not listed falls back to its own first letter.
_ORDER_TYPE_CODE_LETTER = {
    "dine_in": "D",
    "takeaway": "T",
    "delivery": "K",
    "room":     "R",   # Room-service orders (see room.services.post_order_to_room)
}


def _money(value) -> Decimal:
    return Decimal(value).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _order_code(order: Order) -> str:
    """Short receipt identifier — <type letter>-<order created date>-<order
    created time>-<order number>, e.g. "D-20260921-102551-17". Uses the
    order's own creation timestamp (when it was placed), not settle time, so
    it reads the same whether the bill is printed right away or reprinted
    hours later. Snapshotted onto Bill.order_code at settle time (see
    settle_with_bill) since the order itself may later be deleted."""
    letter = _ORDER_TYPE_CODE_LETTER.get(order.order_type, (order.order_type[:1] or "O").upper())
    stamp = order.created_at.strftime("%Y%m%d-%H%M%S")
    return f"{letter}-{stamp}-{order.order_no}"


def _order_note(order: Order) -> str:
    """The order's free-text note (Order.comment), if one was entered.
    Falls back to blank so the receipt prints cleanly even when no comment
    was left. Bug fix: the previous version checked non-existent attribute
    names ('notes', 'special_instructions', …); Order only has 'comment'."""
    for attr in ("comment",):
        value = getattr(order, attr, None)
        if value:
            return str(value)
    return ""


def _delivery_snapshot(order: Order, lines: list) -> dict:
    """Name / phone / address to print on the receipt — only when at least one
    delivery line is actually being billed."""
    if not any(l.order_type == OrderType.DELIVERY and l.quantity > 0 for l in lines):
        return {"delivery_customer_name": "", "delivery_customer_phone": "", "delivery_address": ""}
    return {
        "delivery_customer_name": order.customer_name,
        "delivery_customer_phone": order.customer_phone,
        "delivery_address": order.delivery_address_line1,
    }


class BillingError(Exception):
    """Anything that stops an order from being billed/settled. Views turn it
    into {"detail": message, "code": code} with `status_code`."""

    def __init__(self, message: str, *, code: str = "billing_error", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass
class BillLineData:
    order_item_id: int
    name: str
    variant_name: str
    quantity: int
    unit_price: Decimal
    discount_amount: Decimal
    service_charge_amount: Decimal
    vat_amount: Decimal
    returned_quantity: int
    returned_amount: Decimal
    line_total: Decimal
    # Packaging breakdown (Takeaway/Delivery lines only, else 0): per-unit cost
    # and packaging_cost x billed qty. Not part of line_total.
    packaging_cost: Decimal = _ZERO
    packaging_amount: Decimal = _ZERO
    # Which mode this line was ordered under (dine_in / takeaway / delivery).
    order_type: str = "dine_in"


@dataclass
class BillTotals:
    lines: list[BillLineData] = field(default_factory=list)
    subtotal: Decimal = _ZERO
    discount_type: str = AdjustmentType.AMOUNT
    discount_value: Decimal = _ZERO
    discount_amount: Decimal = _ZERO
    service_charge_type: str = AdjustmentType.AMOUNT
    service_charge_value: Decimal = _ZERO
    service_charge_amount: Decimal = _ZERO
    vat_type: str = AdjustmentType.PERCENT
    vat_value: Decimal = _ZERO
    vat_amount: Decimal = _ZERO
    # Takeaway/Delivery packaging: sum of OrderItem.packaging_cost x billed qty.
    packaging_charge_amount: Decimal = _ZERO
    # Delivery fee picked when the order was placed (snapshotted on the Order).
    # Only charged while at least one Delivery line is still being billed.
    delivery_charge_name: str = ""
    delivery_charge_amount: Decimal = _ZERO
    # Time-based table charge (private cabin/VIP/pool table): the order's
    # hourly rate x the time it sat on the table, in half-hour blocks rounded
    # down (see table_management.charging). 0 for a normal table or a
    # non-dine-in order. table_billed_minutes is the time actually billed.
    table_charge_amount: Decimal = _ZERO
    table_billed_minutes: int = 0
    grand_total: Decimal = _ZERO


def assert_billable(order: Order, items: list[OrderItem]) -> None:
    """The rules for settling: not already settled, every item served (or
    cancelled), and something left to actually charge for."""
    if order.status == OrderStatus.SETTLED:
        raise BillingError("This order has already been settled.", code="already_settled", status_code=409)

    pending = [i for i in items if i.remaining_quantity > 0]
    if pending:
        raise BillingError(
            f"All items must be served before settling. {len(pending)} item(s) still pending.",
            code="items_pending",
        )

    if not any(i.billable_quantity > 0 for i in items):
        raise BillingError(
            "All items on this order were cancelled, so there is nothing to bill. Delete the order instead.",
            code="nothing_to_bill",
        )


def _resolve_adjustment(adj_type: str, value: Decimal, base: Decimal) -> Decimal:
    """A % value is resolved against `base`; an amount value is used as-is
    (capped so it never pushes the base negative on its own)."""
    value = _money(value or 0)
    if adj_type == AdjustmentType.PERCENT:
        return _money(base * value / 100)
    return value


def build_totals(
    items: list[OrderItem],
    *,
    line_adjustments: dict[int, dict],
    discount_type: str,
    discount_value: Decimal,
    service_charge_type: str,
    service_charge_value: Decimal,
    vat_type: str,
    vat_value: Decimal,
    delivery_charge_name: str = "",
    delivery_charge_amount: Decimal = _ZERO,
    table_charge_amount: Decimal = _ZERO,
    table_billed_minutes: int = 0,
) -> BillTotals:
    """The single place bill maths happens — the preview endpoint and the
    settle endpoint both use it, so the bill on screen is exactly the bill
    that gets saved. `BillLineData.quantity` (billed_qty below) is also the
    exact quantity settle_with_bill deducts from inventory for that line —
    see its docstring.

    Per line:   returned      = however many units the cashier marked back
                                 in the RETURNED column (can't exceed what's
                                 billable on the line)
                billed qty    = billable qty - returned
                line_total    = (unit_price x billed qty) - lineDiscount
                                 + lineSvc + lineVat
    Overall:    subtotal       = sum of line totals
                discount       = flat amount, or % of subtotal
                taxable        = subtotal - discount
                service charge = flat amount, or % of taxable
                VAT            = flat amount, or % of (taxable + service charge)
                packaging      = sum of (packaging_cost x billed qty) over the
                                 Takeaway/Delivery lines. Added on top, after VAT —
                                 it is not discounted, service-charged or taxed.
                delivery       = the delivery fee tier picked on the order. Also
                                 added on top and never discounted/taxed, and only
                                 charged while some Delivery line is still billed
                                 (if every delivery unit was cancelled or returned
                                 there is nothing to deliver, so it drops to 0).
                table charge   = the time-based table charge, computed by the
                                 caller from Order.table_charge_until() (hourly
                                 rate x time on the table, half-hour blocks
                                 rounded down — 0 unless the table has an
                                 hourly_charge, e.g. a private cabin). Also added
                                 on top, never discounted/service-charged/taxed.
                grand total    = taxable + service charge + VAT + packaging
                                 + delivery + table charge
    """
    lines: list[BillLineData] = []
    packaging_total = _ZERO
    delivery_billed = False
    for item in items:
        qty = item.billable_quantity
        if qty <= 0:
            continue

        adj = line_adjustments.get(item.id, {})

        returned_qty = int(adj.get("returned_quantity", 0) or 0)
        if returned_qty > qty:
            raise BillingError(
                f"Cannot return more than {qty} of {item.menu_item_name}.", code="invalid_return"
            )
        billed_qty = qty - returned_qty
        if item.order_type == OrderType.DELIVERY and billed_qty > 0:
            delivery_billed = True

        # Packaging follows exactly what is billed: cancelled and returned units
        # are already out of billed_qty, and dine-in lines never carry it.
        packaging_cost = _ZERO
        packaging_amount = _ZERO
        if item.order_type in _PACKAGED_ORDER_TYPES:
            packaging_cost = _money(item.packaging_cost)
            packaging_amount = _money(packaging_cost * billed_qty)
        packaging_total += packaging_amount

        unit = _money(item.unit_price + item.addon_total)
        returned_amount = _money(unit * returned_qty)
        base_total = _money(unit * billed_qty)

        line_discount = _money(adj.get("discount_amount", 0))
        line_service_charge = _money(adj.get("service_charge_amount", 0))
        line_vat = _money(adj.get("vat_amount", 0))

        if line_discount > base_total:
            raise BillingError(
                f"Discount on {item.menu_item_name} can't be more than its total.", code="invalid_discount"
            )

        lines.append(
            BillLineData(
                order_item_id=item.id,
                name=item.menu_item_name,
                variant_name=item.variant_name,
                quantity=billed_qty,
                unit_price=unit,
                discount_amount=line_discount,
                service_charge_amount=line_service_charge,
                vat_amount=line_vat,
                returned_quantity=returned_qty,
                returned_amount=returned_amount,
                line_total=_money(base_total - line_discount + line_service_charge + line_vat),
                packaging_cost=packaging_cost,
                packaging_amount=packaging_amount,
                order_type=item.order_type,
            )
        )

    subtotal = _money(sum((l.line_total for l in lines), _ZERO))

    discount_amount = _resolve_adjustment(discount_type, discount_value, subtotal)
    if discount_amount > subtotal:
        raise BillingError("Discount cannot be more than the bill subtotal.", code="invalid_discount")
    taxable = subtotal - discount_amount

    service_charge_amount = _resolve_adjustment(service_charge_type, service_charge_value, taxable)
    vat_amount = _resolve_adjustment(vat_type, vat_value, taxable + service_charge_amount)

    delivery_amount = _money(delivery_charge_amount or 0) if delivery_billed else _ZERO
    delivery_name = delivery_charge_name if delivery_billed else ""
    # Unlike delivery (which drops to 0 if nothing is left to deliver), the
    # table charge depends only on how long the table was used, not on which
    # lines are still billed — so it's simply what the caller computed.
    table_amount = _money(table_charge_amount or 0)

    return BillTotals(
        lines=lines,
        subtotal=subtotal,
        discount_type=discount_type,
        discount_value=_money(discount_value),
        discount_amount=discount_amount,
        service_charge_type=service_charge_type,
        service_charge_value=_money(service_charge_value),
        service_charge_amount=service_charge_amount,
        vat_type=vat_type,
        vat_value=_money(vat_value),
        vat_amount=vat_amount,
        packaging_charge_amount=packaging_total,
        delivery_charge_name=delivery_name,
        delivery_charge_amount=delivery_amount,
        table_charge_amount=table_amount,
        table_billed_minutes=table_billed_minutes,
        grand_total=_money(
            taxable + service_charge_amount + vat_amount + packaging_total + delivery_amount + table_amount
        ),
    )


def preview_bill(order: Order, *, line_adjustments: dict[int, dict], **adjustments) -> BillTotals:
    """What the bill would be right now. Raises BillingError (e.g. items still
    pending) exactly as settling would, so the modal can't open on an order
    that couldn't be settled. Deliberately does NOT touch inventory at all
    (no availability check, no deduction) — it's a read-only preview; the
    only place stock is ever checked/deducted for a sale is settle_with_bill."""
    items = list(order.items.prefetch_related("addons"))
    assert_billable(order, items)
    table_amount, table_minutes = order.table_charge_until(timezone.now())
    return build_totals(
        items,
        line_adjustments=line_adjustments,
        delivery_charge_name=order.delivery_charge_name,
        delivery_charge_amount=order.delivery_charge_amount,
        table_charge_amount=table_amount,
        table_billed_minutes=table_minutes,
        **adjustments,
    )


def next_bill_no(restaurant) -> int:
    counter, _ = BillCounter.objects.get_or_create(restaurant=restaurant)
    counter = BillCounter.objects.select_for_update().get(pk=counter.pk)
    counter.last_value += 1
    counter.save(update_fields=["last_value"])
    return counter.last_value


def deduct_inventory_for_bill(order: Order, items: list[OrderItem], lines: list[BillLineData], settled_by) -> None:
    """The one place a sale actually leaves stock.

    Called by settle_with_bill for normal (dine-in / takeaway / delivery)
    orders, and also by room.services.post_order_to_room for room-service
    orders that are posted to the guest folio rather than settled as a
    Bill.

    Runs inside a transaction.atomic block; if any line is short
    (InsufficientStockError) the whole transaction rolls back — no rows
    are written and no other line is deducted.

    Each line's quantity is already `billable_quantity - returned_quantity`
    (see build_totals), so cancelled and settle-time-returned units are
    never deducted. A line whose menu item (or variant) was later deleted
    (SET_NULL on OrderItem.menu_item/variant) is skipped — there's no
    recipe left to resolve stock against for it.
    """
    items_by_id = {i.id: i for i in items}
    for line in lines:
        if line.quantity <= 0:
            continue
        item = items_by_id[line.order_item_id]
        if item.menu_item is None:
            continue
        inventory_services.record_consumption(
            menu_item=item.menu_item,
            variant=item.variant,
            quantity_sold=Decimal(line.quantity),
            order_id=order.id,
            order_item_id=item.id,
            recorded_by=settled_by,
        )


@transaction.atomic
def settle_with_bill(
    *,
    order: Order,
    line_adjustments: dict[int, dict],
    discount_type: str,
    discount_value: Decimal,
    service_charge_type: str,
    service_charge_value: Decimal,
    vat_type: str,
    vat_value: Decimal,
    cash_amount: Decimal,
    digital_amount: Decimal,
    digital_provider: str,
    tip_amount: Decimal,
    customer: Customer | None,
    settled_by=None,
) -> Bill:
    """Creates the bill, deducts inventory, and settles the order in one
    transaction — either all three happen or none do. The order row is
    locked first, so a double-click (or two cashiers) can't produce two
    bills: the second request waits, then sees the order already settled.

    Inventory is deducted here — not when the order/items were placed (see
    orders.services._create_order_item, which now only runs a non-mutating
    availability check). If any billed line is short on a required
    ingredient, inventory.services.InsufficientStockError (re-exported
    below as InsufficientStockError) propagates out of this function, the
    whole transaction rolls back, and the order stays open/unsettled so the
    shortfall can be resolved (restock, swap the item, etc.) before trying
    again.

    Split payment: cash_amount + digital_amount don't have to add up to the
    grand total (+ tip). If they fall short, the shortfall becomes
    `due_amount` — which requires `customer` to be set, since a due balance
    has to be saved against someone. If they cover more than what's owed,
    the extra becomes `change_returned` (handed back in cash)."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    items = list(order.items.select_related("menu_item", "variant").prefetch_related("addons"))
    assert_billable(order, items)
    # The table charge is time-based, so it's worked out at the moment of
    # settling (and frozen on the bill below).
    table_amount, table_minutes = order.table_charge_until(timezone.now())
    totals = build_totals(
        items,
        line_adjustments=line_adjustments,
        discount_type=discount_type,
        discount_value=discount_value,
        service_charge_type=service_charge_type,
        service_charge_value=service_charge_value,
        vat_type=vat_type,
        vat_value=vat_value,
        delivery_charge_name=order.delivery_charge_name,
        delivery_charge_amount=order.delivery_charge_amount,
        table_charge_amount=table_amount,
        table_billed_minutes=table_minutes,
    )

    # Deduct ingredients for what's actually being billed. Raises
    # InsufficientStockError (rolling back everything above) before any
    # payment/bill bookkeeping below runs if stock genuinely isn't there.
    _deduct_inventory_for_bill(order, items, totals.lines, settled_by)

    cash_amount = _money(cash_amount)
    digital_amount = _money(digital_amount)
    tip_amount = _money(tip_amount)

    if digital_amount > 0 and not digital_provider:
        raise BillingError("Select a bank / provider for the digital amount.", code="digital_provider_required")

    total_received = cash_amount + digital_amount
    balance = _money(totals.grand_total + tip_amount - total_received)

    if balance > 0:
        if customer is None:
            raise BillingError(
                "Select or add a customer to save the remaining amount as due.", code="customer_required"
            )
        due_amount, change_returned = balance, _ZERO
    elif balance < 0:
        due_amount, change_returned = _ZERO, -balance
    else:
        due_amount, change_returned = _ZERO, _ZERO

    bill = Bill.objects.create(
        restaurant=order.restaurant,
        bill_no=next_bill_no(order.restaurant),
        order=order,
        order_no=order.order_no,
        order_type=order.order_type,
        table_name=order.table_name,
        order_code=_order_code(order),
        note=_order_note(order),
        **_delivery_snapshot(order, totals.lines),
        customer=customer,
        subtotal=totals.subtotal,
        discount_type=totals.discount_type,
        discount_value=totals.discount_value,
        discount_amount=totals.discount_amount,
        service_charge_type=totals.service_charge_type,
        service_charge_value=totals.service_charge_value,
        service_charge_amount=totals.service_charge_amount,
        vat_type=totals.vat_type,
        vat_value=totals.vat_value,
        vat_amount=totals.vat_amount,
        packaging_charge_amount=totals.packaging_charge_amount,
        delivery_charge_name=totals.delivery_charge_name,
        delivery_charge_amount=totals.delivery_charge_amount,
        table_charge_amount=totals.table_charge_amount,
        table_billed_minutes=totals.table_billed_minutes,
        grand_total=totals.grand_total,
        tip_amount=tip_amount,
        cash_amount=cash_amount,
        digital_amount=digital_amount,
        digital_provider=digital_provider if digital_amount > 0 else "",
        change_returned=change_returned,
        due_amount=due_amount,
        settled_by=settled_by,
    )
    BillLine.objects.bulk_create(
        [
            BillLine(
                bill=bill,
                name=l.name,
                variant_name=l.variant_name,
                quantity=l.quantity,
                unit_price=l.unit_price,
                discount_amount=l.discount_amount,
                service_charge_amount=l.service_charge_amount,
                vat_amount=l.vat_amount,
                returned_quantity=l.returned_quantity,
                returned_amount=l.returned_amount,
                line_total=l.line_total,
                packaging_cost=l.packaging_cost,
                packaging_amount=l.packaging_amount,
                order_type=l.order_type,
            )
            for l in totals.lines
        ]
    )

    # An unpaid balance becomes a due on the customer's ledger (Customer Due
    # dashboard) — inside this same transaction, so it can't exist without the bill.
    due_services.record_bill_due(bill)

    # Frees the table and broadcasts the update to other screens (after commit).
    order_services.mark_settled(order)
    return bill