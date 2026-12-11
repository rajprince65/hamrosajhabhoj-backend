import json
import logging
from decimal import Decimal

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from redis.exceptions import RedisError
from rest_framework.renderers import JSONRenderer

from inventory import services as inventory_services
from menu.models import AddonOption, MenuItem, MenuItemVariant
from table_management.charging import table_usage_charge
from table_management.models import Table

from .models import ORDER_TYPE_PRIORITY, Order, OrderCounter, OrderItem, OrderItemAddon, OrderItemBatch, OrderStatus, OrderType
from .selectors import table_is_occupied
from .serializers import OrderSerializer

InsufficientStockError = inventory_services.InsufficientStockError
logger = logging.getLogger(__name__)

# order_type values that actually get packed — used to decide whether a
# line picks up the menu item's packaging_cost. Dine-in food is served on
# plates, never boxed, so it's excluded.
_PACKAGED_ORDER_TYPES = (OrderType.TAKEAWAY, OrderType.DELIVERY)
ORDER_ITEM_BATCH_MERGE_WINDOW_SECONDS = 60


class TableOccupiedError(Exception):
    """Raised when an order is placed on (or moved to) a table that already
    has an open order. Views translate this into a 409."""

    def __init__(self, table: Table):
        self.table = table
        super().__init__(
            f"{table.name} ({table.floor.name}) already has an open order. "
            "Settle it first or choose a different table."
        )


def _lock_table(table: Table) -> Table:
    """Row-locks the table until the surrounding transaction ends. Two
    requests racing for the same table queue up here, so the second one
    sees the first one's order when it runs the occupancy check. Must be
    called inside transaction.atomic."""
    return Table.objects.select_for_update().get(pk=table.pk)


def next_order_no(restaurant) -> int:
    counter, _ = OrderCounter.objects.get_or_create(restaurant=restaurant)
    counter = OrderCounter.objects.select_for_update().get(pk=counter.pk)
    counter.last_value += 1
    counter.save(update_fields=["last_value"])
    return counter.last_value


def _broadcast_order(order: Order, event: str) -> None:
    """Pushes a live update to every WebSocket connected for this order's
    restaurant (orders/consumers.py's OrderConsumer joins this same group
    name on connect). Fire only after a mutation is durably committed —
    see the transaction.on_commit(...) call sites below for why. A
    notification outage must not turn a committed order into an API error."""
    layer = get_channel_layer()
    payload = json.loads(JSONRenderer().render(OrderSerializer(order).data))
    try:
        async_to_sync(layer.group_send)(
            f"restaurant_{order.restaurant_id}_orders",
            {"type": "order.event", "payload": {"event": event, "order": payload}},
        )
    except RedisError:
        logger.warning(
            "Unable to broadcast order %s %s event; Redis is unavailable.",
            order.pk,
            event,
            exc_info=True,
        )


def _sync_order_status(order: Order) -> None:
    """Keeps order.status in step with its lines: 'served' once every line
    is fully served or cancelled, 'pending' again as soon as any line has
    something left (e.g. items were added to an already-served order).
    Settled orders are never touched. Call inside transaction.atomic, on an
    Order instance whose `items` aren't prefetched."""
    if order.status == OrderStatus.SETTLED:
        return

    items = list(order.items.all())
    all_handled = bool(items) and all(i.remaining_quantity == 0 for i in items)

    if all_handled and order.status != OrderStatus.SERVED:
        order.status = OrderStatus.SERVED
        order.served_at = timezone.now()
    elif not all_handled and order.status != OrderStatus.PENDING:
        order.status = OrderStatus.PENDING
        order.served_at = None
    else:
        return
    order.save(update_fields=["status", "served_at", "updated_at"])


def _primary_order_type(order_types) -> str:
    """The single label for an order that may mix modes (ORDER_TYPE_PRIORITY)."""
    present = set(order_types)
    for candidate in ORDER_TYPE_PRIORITY:
        if candidate in present:
            return candidate
    return OrderType.DINE_IN


def _create_order_item(*, order: Order, restaurant, row: dict, taken_by=None) -> OrderItem:
    menu_item = get_object_or_404(MenuItem, pk=row["menu_item_id"], restaurant=restaurant)
    variant = None
    if row.get("variant_id"):
        variant = get_object_or_404(MenuItemVariant, pk=row["variant_id"], menu_item=menu_item)
    quantity = row.get("quantity", 1)

    # Packaging is only charged when the line is actually being packed for
    # takeaway/delivery — see _PACKAGED_ORDER_TYPES and MenuItem.packaging_cost's
    # docstring. When a variant was picked and it has its own packaging_cost
    # set (> 0), that overrides the item's — see MenuItemVariant.
    # packaging_cost's docstring for why 0 means "inherit" rather than
    # "free". Snapshotted here (not computed later from the live menu item/
    # variant) for the same reason unit_price is: a later edit to either
    # packaging cost must never change what an already-placed order totals.
    if row["order_type"] in _PACKAGED_ORDER_TYPES:
        packaging_cost = variant.packaging_cost if (variant and variant.packaging_cost) else menu_item.packaging_cost
    else:
        packaging_cost = Decimal("0")

    item = OrderItem.objects.create(
        order=order,
        menu_item=menu_item,
        menu_item_name=menu_item.name,
        order_type=row["order_type"],
        variant=variant,
        variant_name=variant.name if variant else "",
        unit_price=variant.price if variant else menu_item.base_price,
        packaging_cost=packaging_cost,
        quantity=quantity,
        note=row.get("note", ""),
    )
    now = timezone.now()
    newest_batch = OrderItemBatch.objects.select_for_update().filter(
        order=order, menu_item=menu_item, variant=variant, service_type=row["order_type"]
    ).order_by("-added_at", "-id").first()
    if (
        newest_batch
        and newest_batch.served_qty == 0
        and newest_batch.cancelled_qty == 0
        and (now - newest_batch.added_at).total_seconds() <= ORDER_ITEM_BATCH_MERGE_WINDOW_SECONDS
    ):
        newest_batch.qty += quantity
        newest_batch.save(update_fields=["qty"])
    else:
        OrderItemBatch.objects.create(
            order=order, order_item=item, menu_item=menu_item, variant=variant,
            service_type=row["order_type"], added_at=now, qty=quantity,
        )

    addon_rows = []
    for addon_id in row.get("addon_ids", []):
        addon = get_object_or_404(AddonOption, pk=addon_id, menu_item=menu_item)
        addon_rows.append(OrderItemAddon(order_item=item, addon=addon, name=addon.name, price=addon.price))
    OrderItemAddon.objects.bulk_create(addon_rows)

    # Soft availability check only — nothing is deducted from stock here.
    # Actual deduction happens once the order is billed and settled (see
    # billing.services.settle_with_bill and inventory.services.
    # record_consumption's docstring). This just gives whoever is taking
    # the order immediate feedback if the kitchen is already out of an
    # ingredient, without prematurely committing stock to an order that
    # might sit pending for a while, get its lines cancelled, or never get
    # settled at all.
    inventory_services.check_stock_availability(
        menu_item=menu_item,
        variant=variant,
        quantity=Decimal(quantity),
    )

    return item


@transaction.atomic
def create_order(
    *,
    restaurant,
    items_payload: list[dict],
    table: Table | None = None,
    table_name_override: str = "",
    customer_name: str = "",
    customer_phone: str = "",
    delivery_address_line1: str = "",
    delivery_charge=None,
    comment: str = "",
    taken_by=None,
) -> Order:
    """Places ONE order for a whole checkout. Every row in `items_payload`
    carries its own "order_type", so a single order can hold dine-in,
    takeaway and delivery lines together and gets settled with one bill.

    The table is only used (locked, occupancy-checked, stored) if some line is
    dine-in; the delivery address is only kept if some line is delivery.
    Everything happens in one transaction — if any line fails (e.g. the
    kitchen is already out of an ingredient a line needs — see
    inventory.services.check_stock_availability) no part of the order is
    created. Note this is an availability check only: placing the order
    does NOT deduct stock — that happens later, when the order is billed
    (see billing.services.settle_with_bill).

    `table_hourly_rate` is snapshotted from the chosen table's
    `hourly_charge` (0 for a normal table) at the moment the order is
    placed — same snapshot convention as `table_name`, so a later change to
    the table's rate never rewrites what this order (or its eventual bill)
    charges. The charge itself is worked out later, from the time the order
    spends on the table (see Order.table_charge_until)."""
    modes = {row["order_type"] for row in items_payload}

    if OrderType.DINE_IN in modes:
        if table is None:
            raise ValueError("A table is required for dine-in items.")
        table = _lock_table(table)
        if table_is_occupied(table):
            raise TableOccupiedError(table)
    else:
        table = None

    if OrderType.DELIVERY not in modes:
        customer_name = customer_phone = ""
        delivery_address_line1 = ""
        delivery_charge = None

    order = Order.objects.create(
        restaurant=restaurant,
        order_no=next_order_no(restaurant),
        order_type=_primary_order_type(modes),
        table=table,
        table_name=table.name if table else (table_name_override if OrderType.ROOM in modes else ""),
        table_hourly_rate=table.hourly_charge if table else Decimal("0"),
        customer_name=customer_name,
        customer_phone=customer_phone,
        delivery_address_line1=delivery_address_line1,
        delivery_charge_name=delivery_charge.name if delivery_charge else "",
        delivery_charge_amount=delivery_charge.amount if delivery_charge else 0,
        comment=comment,
        taken_by=taken_by,
    )

    for row in items_payload:
        _create_order_item(order=order, restaurant=restaurant, row=row, taken_by=taken_by)

    transaction.on_commit(lambda: _broadcast_order(order, "created"))
    return order


@transaction.atomic
def add_items_to_order(
    *, order: Order, items_payload: list[dict], taken_by=None,
    customer_name: str | None = None, customer_phone: str | None = None,
    delivery_address_line1: str | None = None, delivery_charge=None,
) -> Order:
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == OrderStatus.SETTLED:
        raise ValueError("Cannot add items to a settled order.")

    has_delivery_items = any(row["order_type"] == OrderType.DELIVERY for row in items_payload)
    if has_delivery_items:
        resolved_address = delivery_address_line1 if delivery_address_line1 is not None else order.delivery_address_line1
        if len(resolved_address.strip()) < 4:
            raise ValueError("A delivery address is required for delivery items.")
        order.customer_name = customer_name if customer_name is not None else order.customer_name
        order.customer_phone = customer_phone if customer_phone is not None else order.customer_phone
        order.delivery_address_line1 = resolved_address
        if delivery_charge is not None:
            order.delivery_charge_name = delivery_charge.name
            order.delivery_charge_amount = delivery_charge.amount
        order.save(update_fields=[
            "customer_name", "customer_phone", "delivery_address_line1",
            "delivery_charge_name", "delivery_charge_amount", "updated_at",
        ])

    # Validate every line's mode against what this order actually has before
    # creating anything: dine-in lines need the order's table, delivery lines
    # its delivery address.
    for row in items_payload:
        if row["order_type"] == OrderType.ROOM and order.order_type != OrderType.ROOM:
            raise ValueError("Room items can only be added to a room order.")
        if order.order_type == OrderType.ROOM and row["order_type"] != OrderType.ROOM:
            raise ValueError("Only room items can be added to a room order.")
        if row["order_type"] == OrderType.DINE_IN and order.table_id is None:
            raise ValueError("This order has no table, so dine-in items can't be added to it.")
        if row["order_type"] == OrderType.DELIVERY and not order.delivery_address_line1.strip():
            raise ValueError("This order has no delivery address, so delivery items can't be added to it.")

    for row in items_payload:
        _create_order_item(order=order, restaurant=order.restaurant, row=row, taken_by=taken_by)

    # New lines start fully pending, so an already-served order goes back to
    # pending until they're handled too.
    _sync_order_status(order)

    order.order_type = _primary_order_type(order.items.values_list("order_type", flat=True))
    order.updated_at = timezone.now()
    order.save(update_fields=["order_type", "updated_at"])
    transaction.on_commit(lambda: _broadcast_order(order, "items_added"))
    return order


@transaction.atomic
def update_item_fulfilment(*, order: Order, updates: list[dict]) -> Order:
    """Backs Orderdetailscard's Pending popup. Each update is
    {"item_id", "serve_qty", "cancel_qty"} — *increments* added to the
    line's served/cancelled totals, never more than what's still pending on
    that line. The order flips to 'served' once every line is fully handled.

    Note: stock isn't deducted until the order is billed (see
    billing.services.settle_with_bill) — a cancelled unit was never
    deducted in the first place, so there's nothing to restock here. Its
    `cancelled_quantity` simply keeps it out of `billable_quantity`, which
    is what billing.services.build_totals uses to decide what actually
    gets billed AND deducted at settle time."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == OrderStatus.SETTLED:
        raise ValueError("Cannot update items on a settled order.")

    lines = {item.pk: item for item in order.items.select_for_update()}

    for row in updates:
        item = lines.get(row["item_id"])
        if item is None:
            raise ValueError("One of the items does not belong to this order.")

        serve, cancel = row["serve_qty"], row["cancel_qty"]
        if serve + cancel > item.remaining_quantity:
            raise ValueError(
                f"Only {item.remaining_quantity} of {item.menu_item_name} "
                "left to serve or cancel."
            )

        item.served_quantity += serve
        item.cancelled_quantity += cancel
        item.save(update_fields=["served_quantity", "cancelled_quantity"])

        # Keep the batch ledger in step with the legacy per-line popup.
        remaining_serve, remaining_cancel = serve, cancel
        batches = list(OrderItemBatch.objects.select_for_update().filter(
            order=order, menu_item_id=item.menu_item_id, variant_id=item.variant_id,
            service_type=item.order_type,
        ).order_by("added_at", "id"))
        for batch in batches:
            outstanding = batch.remaining_quantity
            use_serve = min(outstanding, remaining_serve)
            batch.served_qty += use_serve
            remaining_serve -= use_serve
            outstanding -= use_serve
            use_cancel = min(outstanding, remaining_cancel)
            batch.cancelled_qty += use_cancel
            remaining_cancel -= use_cancel
            if use_serve or use_cancel:
                batch.save(update_fields=["served_qty", "cancelled_qty"])
            if not remaining_serve and not remaining_cancel:
                break

    _sync_order_status(order)

    order.updated_at = timezone.now()
    order.save(update_fields=["updated_at"])
    transaction.on_commit(lambda: _broadcast_order(order, "items_updated"))
    return order


@transaction.atomic
def mark_served(order: Order) -> Order:
    """Whole-order shortcut: serves whatever is still pending on every line.
    (The ticket UI now goes through update_item_fulfilment instead, but this
    endpoint is kept working and consistent with the per-line counts.)"""
    for item in order.items.all():
        remaining = item.remaining_quantity
        if remaining:
            item.served_quantity += remaining
            item.save(update_fields=["served_quantity"])

    order.status = OrderStatus.SERVED
    order.served_at = timezone.now()
    order.save(update_fields=["status", "served_at", "updated_at"])
    transaction.on_commit(lambda: _broadcast_order(order, "served"))
    return order


@transaction.atomic
def mark_settled(order: Order) -> Order:
    """Called by billing.services.settle_with_bill or room.services.post_order_to_room
    when an order is settled (billed or posted to a guest folio). The broadcast
    waits for the surrounding transaction to commit."""
    order.status = OrderStatus.SETTLED
    order.settled_at = timezone.now()
    order.save(update_fields=["status", "settled_at", "updated_at"])
    transaction.on_commit(lambda: _broadcast_order(order, "settled"))
    return order


@transaction.atomic
def fulfil_item_batches(*, menu_item_id, variant_id, entries, action: str, restaurant):
    """Validate and allocate a menu item's row quantities oldest batch first."""
    if action not in ("serve", "cancel"):
        raise ValueError("Invalid fulfilment action.")
    requested = {}
    for entry in entries:
        key = (entry["order_id"], entry["service_type"])
        requested[key] = requested.get(key, 0) + entry["qty"]

    order_ids = {key[0] for key in requested}
    locked_orders = {
        order.pk: order for order in Order.objects.select_for_update().filter(
            pk__in=order_ids, restaurant=restaurant
        )
    }

    locked = {}
    remaining_by_key = {}
    for (order_id, service_type), qty in requested.items():
        if order_id not in locked_orders or locked_orders[order_id].status == OrderStatus.SETTLED:
            raise BatchQuantityError(order_id, service_type, 0)
        batches = list(OrderItemBatch.objects.select_for_update().filter(
            order_id=order_id, order__restaurant=restaurant, menu_item_id=menu_item_id,
            variant_id=variant_id, service_type=service_type,
        ).order_by("added_at", "id"))
        remaining = sum(batch.remaining_quantity for batch in batches)
        invalid_entry = any(
            entry["order_id"] == order_id and entry["service_type"] == service_type and entry["qty"] < 1
            for entry in entries
        )
        if invalid_entry or qty < 1 or qty > remaining:
            raise BatchQuantityError(order_id, service_type, remaining)
        locked[(order_id, service_type)] = batches
        remaining_by_key[(order_id, service_type)] = qty

    touched_order_ids = set()
    for key, batches in locked.items():
        to_apply = remaining_by_key[key]
        for batch in batches:
            amount = min(to_apply, batch.remaining_quantity)
            if amount:
                if action == "serve":
                    batch.served_qty += amount
                else:
                    batch.cancelled_qty += amount
                batch.save(update_fields=["served_qty", "cancelled_qty"])
                to_apply -= amount
            if not to_apply:
                break
        touched_order_ids.add(key[0])

    for order in Order.objects.select_for_update().filter(pk__in=touched_order_ids, restaurant=restaurant):
        # Keep legacy order lines (and the billing settle guard) in sync with
        # the batch ledger. Totals are distributed across equivalent lines.
        all_batches = OrderItemBatch.objects.filter(order=order).select_related("menu_item")
        order_items = list(order.items.select_for_update().order_by("id"))
        for line in order_items:
            line_batches = all_batches.filter(
                menu_item_id=line.menu_item_id, variant_id=line.variant_id, service_type=line.order_type
            )
            served_total = sum(line_batches.values_list("served_qty", flat=True))
            cancelled_total = sum(line_batches.values_list("cancelled_qty", flat=True))
            preceding = [other for other in order_items if other.pk < line.pk and
                         (other.menu_item_id, other.variant_id, other.order_type) ==
                         (line.menu_item_id, line.variant_id, line.order_type)]
            before_served = sum(other.served_quantity for other in preceding)
            before_cancelled = sum(other.cancelled_quantity for other in preceding)
            line.served_quantity = min(line.quantity, max(0, served_total - before_served))
            line.cancelled_quantity = min(
                line.quantity - line.served_quantity,
                max(0, cancelled_total - before_cancelled),
            )
            line.save(update_fields=["served_quantity", "cancelled_quantity"])
        _sync_order_status(order)
        order.save(update_fields=["updated_at"])
        transaction.on_commit(lambda order=order: _broadcast_order(order, "items_updated"))


class BatchQuantityError(ValueError):
    def __init__(self, order_id, service_type, remaining):
        self.order_id = str(order_id)
        self.service_type = service_type
        self.remaining = remaining
        super().__init__("qty_exceeds_remaining")


@transaction.atomic
def shift_table(order: Order, table: Table) -> Order:
    """Moves an order onto a different table.

    Table charge is time-based (see table_management.charging), so a shift
    closes out the stretch spent on the OLD table first: its charge and
    billed minutes are added to the order's accrued totals. The new table's
    hourly rate is then snapshotted and its clock starts now — shifting from
    a regular table onto a cabin (or back) bills each table's time at that
    table's own rate."""
    table = _lock_table(table)
    if table_is_occupied(table, exclude_order=order):
        raise TableOccupiedError(table)

    now = timezone.now()
    amount, minutes = table_usage_charge(
        order.table_hourly_rate, order.table_started_at or order.created_at, now
    )
    order.table_charge_accrued += amount
    order.table_minutes_accrued += minutes

    order.table = table
    order.table_name = table.name
    order.table_hourly_rate = table.hourly_charge
    order.table_started_at = now
    order.save(
        update_fields=[
            "table",
            "table_name",
            "table_hourly_rate",
            "table_started_at",
            "table_charge_accrued",
            "table_minutes_accrued",
            "updated_at",
        ]
    )
    transaction.on_commit(lambda: _broadcast_order(order, "table_shifted"))
    return order
