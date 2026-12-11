from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from .models import (
    ConsumptionDeduction, ConsumptionRecord, LogType, StockBatch, StockCount, StockCountItem, StockCountStatus,
    StockItem, StockLog, Wastage, WastageDeduction,
)
from .unit_conversion import convert_quantity


class InsufficientStockError(Exception):
    def __init__(self, shortfalls: list[dict]):
        self.shortfalls = shortfalls
        super().__init__("Not enough stock to fulfill this sale")


def item_quantity(item: StockItem) -> Decimal:
    return item.batches.aggregate(total=Sum("quantity"))["total"] or Decimal("0")


def deduct_stock(item: StockItem, qty: Decimal, reason: str, log_type: str = LogType.SALE,
                  related_consumption: ConsumptionRecord | None = None) -> StockLog:
    previous_qty = item_quantity(item)
    remaining = qty

    for batch in item.batches.order_by("arrival_date").select_for_update():
        if remaining <= 0:
            break
        taken = min(batch.quantity, remaining)
        remaining -= taken
        if taken == batch.quantity:
            batch.delete()
        else:
            batch.quantity -= taken
            batch.save(update_fields=["quantity"])

    new_qty = previous_qty - qty
    item.last_updated = timezone.now()
    item.save(update_fields=["last_updated"])

    return StockLog.objects.create(
        restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=-qty,
        previous_qty=previous_qty, new_qty=new_qty, reason=reason,
        type=log_type, related_consumption=related_consumption,
    )


def _resolve_recipe(menu_item, variant):
    """Variant override wins if it has any ingredient rows; otherwise
    fall back to the parent menu item's base recipe."""
    if variant is not None:
        variant_rows = list(variant.ingredients.select_related("stock_item"))
        if variant_rows:
            return variant_rows
    return list(menu_item.ingredients.select_related("stock_item"))


def _required_in_stock_unit(ingredient, multiplier: Decimal) -> Decimal:
    """A recipe row's `quantity_required` is expressed in the row's own
    `unit`, which may differ from the stock item's `unit` (e.g. a recipe
    written as "150 g" of something stocked in kg). Scale by however many
    units were sold/wasted, then convert into the stock item's unit — that
    conversion result is what actually gets compared against/removed from
    stock, since batches are always tracked in the stock item's own unit."""
    amount = ingredient.quantity_required * multiplier
    return convert_quantity(amount, ingredient.unit, ingredient.stock_item.unit)


def _shortfalls_for(ingredients, items: dict, multiplier: Decimal) -> list[dict]:
    """Shared by check_stock_availability, record_consumption and
    record_wastage — the single place that compares required-vs-available
    for a recipe's ingredients and reports what's short."""
    shortfalls = []
    for ing in ingredients:
        item = items[ing.stock_item_id]
        required = _required_in_stock_unit(ing, multiplier)
        if item_quantity(item) < required:
            shortfalls.append({
                "stockItemName": item.name, "required": required,
                "available": item_quantity(item), "unit": item.unit,
            })
    return shortfalls


def check_stock_availability(menu_item, variant, quantity: Decimal) -> None:
    """Non-mutating "can this sale go through right now" check — deducts
    nothing. Meant to be called when an order line is placed/added (see
    orders.services._create_order_item) so the person taking the order gets
    immediate feedback if the kitchen is already out of an ingredient,
    without committing stock to an order that might sit pending, get
    cancelled, or never get settled. Actual deduction only happens once the
    order is billed — see record_consumption's docstring.

    Deliberately doesn't lock rows (no select_for_update): it's advisory,
    not authoritative. The authoritative, race-safe check happens inside
    record_consumption at settle time, under lock, same as before. Raises
    InsufficientStockError with the same shortfall shape record_consumption
    raises if anything required isn't currently available."""
    ingredients = _resolve_recipe(menu_item, variant)
    if not ingredients:
        return

    item_ids = sorted({ing.stock_item_id for ing in ingredients})
    items = {i.id: i for i in StockItem.objects.filter(id__in=item_ids)}

    shortfalls = _shortfalls_for(ingredients, items, quantity)
    if shortfalls:
        raise InsufficientStockError(shortfalls)


@dataclass
class ConsumptionResult:
    consumption: ConsumptionRecord
    logs: list[StockLog]


@transaction.atomic
def record_consumption(menu_item, variant, quantity_sold: Decimal, order_id=None, order_item_id=None,
                        recorded_by=None) -> ConsumptionResult:
    """Deduct ingredients for `quantity_sold` units of a sold menu item /
    variant and log why. This is inventory's one integration point for the
    `orders`/`billing` apps: stock is deducted here ONLY once a sale is
    actually billed — call this from `billing.services.settle_with_bill`
    (same process, `from inventory import services`), passing the
    originating order's `order_id`/`order_item_id` through so the resulting
    ConsumptionRecord and StockLog rows can be traced back to that order.
    Placing/adding an order line does NOT call this — it only calls
    check_stock_availability (a non-mutating look-ahead) — so nothing is
    actually removed from stock until the bill is settled. Inventory never
    computes or stores revenue — that stays entirely in `orders`/`billing`."""
    restaurant = menu_item.restaurant
    ingredients = _resolve_recipe(menu_item, variant)

    # Not every menu item needs inventory tracking (e.g. a bought-in bottled
    # drink with no recipe defined) — record the consumption with no
    # deductions rather than blocking the sale outright.
    if ingredients:
        item_ids = sorted({ing.stock_item_id for ing in ingredients})
        items = {i.id: i for i in StockItem.objects.filter(id__in=item_ids).select_for_update()}

        shortfalls = _shortfalls_for(ingredients, items, quantity_sold)
        if shortfalls:
            raise InsufficientStockError(shortfalls)
    else:
        items = {}

    consumption = ConsumptionRecord.objects.create(
        restaurant=restaurant, menu_item=menu_item, menu_item_name=menu_item.name,
        variant=variant, variant_name=variant.name if variant else "",
        quantity_sold=quantity_sold, order_id=order_id, order_item_id=order_item_id,
        recorded_by=recorded_by,
    )

    logs, deductions = [], []
    for ing in ingredients:
        item = items[ing.stock_item_id]
        required = _required_in_stock_unit(ing, quantity_sold)
        label = f"{menu_item.name}{f' ({variant.name})' if variant else ''}"
        logs.append(deduct_stock(item, required, f"Sale: {label} × {quantity_sold}",
                                  LogType.SALE, related_consumption=consumption))
        deductions.append(ConsumptionDeduction(
            consumption=consumption, stock_item=item, stock_item_name=item.name,
            quantity_deducted=required, unit=item.unit,
        ))
    ConsumptionDeduction.objects.bulk_create(deductions)

    return ConsumptionResult(consumption=consumption, logs=logs)


@dataclass
class WastageResult:
    wastage: Wastage
    logs: list[StockLog]


@transaction.atomic
def record_wastage(menu_item, variant, quantity_wasted: Decimal, reason: str = "", recorded_by=None) -> WastageResult:
    """Same recipe-driven deduction as record_consumption, but logged
    separately (type=WASTE) and never touches ConsumptionRecord/orders data
    — sales and wastage stay independent numbers that are only summed when
    computing theoretical consumption for a stock item."""
    restaurant = menu_item.restaurant
    ingredients = _resolve_recipe(menu_item, variant)

    if ingredients:
        item_ids = sorted({ing.stock_item_id for ing in ingredients})
        items = {i.id: i for i in StockItem.objects.filter(id__in=item_ids).select_for_update()}

        shortfalls = _shortfalls_for(ingredients, items, quantity_wasted)
        if shortfalls:
            raise InsufficientStockError(shortfalls)
    else:
        items = {}

    wastage = Wastage.objects.create(
        restaurant=restaurant, menu_item=menu_item, menu_item_name=menu_item.name,
        variant=variant, variant_name=variant.name if variant else "",
        quantity_wasted=quantity_wasted, reason=reason, recorded_by=recorded_by,
    )

    logs, deductions = [], []
    for ing in ingredients:
        item = items[ing.stock_item_id]
        required = _required_in_stock_unit(ing, quantity_wasted)
        label = f"{menu_item.name}{f' ({variant.name})' if variant else ''}"
        logs.append(deduct_stock(item, required, f"Wastage: {label} × {quantity_wasted}", LogType.WASTE))
        deductions.append(WastageDeduction(
            wastage=wastage, stock_item=item, stock_item_name=item.name,
            quantity_deducted=required, unit=item.unit,
        ))
    WastageDeduction.objects.bulk_create(deductions)

    return WastageResult(wastage=wastage, logs=logs)


@transaction.atomic
def restock(item: StockItem, qty: Decimal, expiry_date=None, cost: Decimal | None = None) -> StockLog:
    item = StockItem.objects.select_for_update().get(pk=item.pk)
    previous_qty = item_quantity(item)

    StockBatch.objects.create(
        stock_item=item, quantity=qty, expiry_date=expiry_date,
        cost_per_unit=cost if cost is not None else item.cost_per_unit,
    )
    if cost is not None:
        item.cost_per_unit = cost
    item.last_updated = timezone.now()
    item.save(update_fields=["cost_per_unit", "last_updated"])

    return StockLog.objects.create(
        restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=qty,
        previous_qty=previous_qty, new_qty=previous_qty + qty,
        reason=f"Restock: added batch{f' expiring {expiry_date}' if expiry_date else ''}",
        type=LogType.RESTOCK,
    )


@transaction.atomic
def remove_batch(batch: StockBatch, reason: str | None = None) -> StockLog:
    item = StockItem.objects.select_for_update().get(pk=batch.stock_item_id)
    previous_qty = item_quantity(item)
    removed_qty, expiry = batch.quantity, batch.expiry_date
    batch.delete()

    return StockLog.objects.create(
        restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=-removed_qty,
        previous_qty=previous_qty, new_qty=previous_qty - removed_qty,
        reason=reason or f"Removed batch (exp: {expiry or 'N/A'})",
        type=LogType.WASTE, expiry_date=expiry,
    )


@transaction.atomic
def clear_expired_batches(item: StockItem) -> StockLog | None:
    item = StockItem.objects.select_for_update().get(pk=item.pk)
    today = timezone.localdate()
    expired = list(item.batches.filter(expiry_date__lt=today))
    if not expired:
        return None

    previous_qty = item_quantity(item)
    removed_qty = sum(b.quantity for b in expired)
    earliest_expiry = min(b.expiry_date for b in expired)
    StockBatch.objects.filter(id__in=[b.id for b in expired]).delete()

    return StockLog.objects.create(
        restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=-removed_qty,
        previous_qty=previous_qty, new_qty=previous_qty - removed_qty,
        reason="Expired stock removed", type=LogType.WASTE, expiry_date=earliest_expiry,
    )


@transaction.atomic
def start_stock_count(restaurant, notes: str = "", created_by=None) -> StockCount:
    """Snapshot every stock item's current (expected) quantity into a new
    draft StockCount. A manager fills in `actual_quantity` per row later —
    this is deliberately NOT expected to happen every day."""
    stock_count = StockCount.objects.create(restaurant=restaurant, notes=notes, created_by=created_by)
    items = StockItem.objects.filter(restaurant=restaurant).select_for_update()
    StockCountItem.objects.bulk_create([
        StockCountItem(
            stock_count=stock_count, stock_item=item, stock_item_name=item.name,
            unit=item.unit, system_quantity=item_quantity(item),
        )
        for item in items
    ])
    return stock_count


@transaction.atomic
def confirm_stock_count(stock_count: StockCount, confirmed_by=None) -> list[StockLog]:
    """Turn every counted row's variance (actual - system) into a
    StockAdjustment. Rows left uncounted (actual_quantity is None) or with
    zero variance are skipped — this never touches sales figures, only the
    stock item's own quantity via a StockLog/StockBatch, exactly like
    restock/deduct_stock do."""
    if stock_count.status == StockCountStatus.CONFIRMED:
        return []

    logs = []
    for count_item in stock_count.items.select_related("stock_item").select_for_update():
        if count_item.actual_quantity is None or count_item.stock_item_id is None:
            continue
        variance = count_item.actual_quantity - count_item.system_quantity
        if variance == 0:
            continue

        item = StockItem.objects.select_for_update().get(pk=count_item.stock_item_id)
        reason_label = count_item.get_reason_display() if count_item.reason else "Stock count adjustment"
        note = f" — {count_item.note}" if count_item.note else ""
        full_reason = f"Stock count adjustment: {reason_label}{note}"

        if variance > 0:
            current_qty = item_quantity(item)
            StockBatch.objects.create(stock_item=item, quantity=variance, cost_per_unit=item.cost_per_unit)
            item.last_updated = timezone.now()
            item.save(update_fields=["last_updated"])
            logs.append(StockLog.objects.create(
                restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=variance,
                previous_qty=current_qty, new_qty=current_qty + variance,
                reason=full_reason, type=LogType.ADJUSTMENT,
            ))
        else:
            logs.append(deduct_stock(item, -variance, full_reason, LogType.ADJUSTMENT))

    stock_count.status = StockCountStatus.CONFIRMED
    stock_count.confirmed_at = timezone.now()
    stock_count.confirmed_by = confirmed_by
    stock_count.save(update_fields=["status", "confirmed_at", "confirmed_by"])
    return logs


# ─── Daily stock ledger ──────────────────────────────────────────────────────
#
# Deliberately NOT a new model. Every StockLog row already carries
# previous_qty/new_qty/change/type/timestamp for every movement that has
# ever touched an item's stock (restock, sale, waste, adjustment, manual
# add/remove) — that's already a complete ledger. "Opening stock for a
# day" and "closing stock for a day" are just the first previous_qty and
# last new_qty among that day's logs, so the daily view below is computed
# on read rather than stored, which also means it can never drift out of
# sync with the logs it's built from.

@transaction.atomic
def correct_stock(item: StockItem, new_quantity: Decimal, reason: str = "", corrected_by=None) -> StockLog | None:
    """Admin-facing "the system number is wrong, just fix it" action. Unlike
    StockCount (which snapshots every item and expects a physical count
    filled in later), this corrects a single item immediately: compute the
    difference against current stock and log it as an ADJUSTMENT exactly
    like confirm_stock_count() does per-row, adding a batch for a surplus
    or deducting FIFO for a shortfall. Returns None (no-op, no log created)
    if new_quantity already matches current stock."""
    item = StockItem.objects.select_for_update().get(pk=item.pk)
    current_qty = item_quantity(item)
    diff = new_quantity - current_qty
    if diff == 0:
        return None

    full_reason = reason or "Manual stock correction"
    if corrected_by is not None:
        full_reason = f"{full_reason} (by {corrected_by})"

    if diff > 0:
        StockBatch.objects.create(stock_item=item, quantity=diff, cost_per_unit=item.cost_per_unit)
        item.last_updated = timezone.now()
        item.save(update_fields=["last_updated"])
        return StockLog.objects.create(
            restaurant=item.restaurant, stock_item=item, stock_item_name=item.name, change=diff,
            previous_qty=current_qty, new_qty=new_quantity,
            reason=full_reason, type=LogType.ADJUSTMENT,
        )
    return deduct_stock(item, -diff, full_reason, LogType.ADJUSTMENT)


def daily_stock_history(item: StockItem, date_from: date, date_to: date) -> list[dict]:
    """Build a per-calendar-day ledger for `item` covering [date_from,
    date_to] inclusive: opening stock, stock added (restocks), stock used
    (sales), waste, manual adjustments, and closing stock — plus the raw
    StockLog rows for that day, so the UI can show exactly which movement
    produced each change (and, per the RESTOCK ones, which day stock was
    added on).

    A day with no logs at all simply carries the previous day's closing
    stock forward as both its opening and closing figure — it's not
    treated as a gap.
    """
    tz = timezone.get_current_timezone()
    range_start = timezone.make_aware(datetime.combine(date_from, time.min), tz)
    range_end = timezone.make_aware(datetime.combine(date_to, time.max), tz)

    # The opening balance for the very first day in range is the closing
    # (new_qty) of whatever log last touched this item before range_start.
    # If the item has no history before that point, it opened at 0.
    prior_log = item.logs.filter(timestamp__lt=range_start).order_by("-timestamp").first()
    running_opening = prior_log.new_qty if prior_log else Decimal("0")

    logs = list(
        item.logs.filter(timestamp__gte=range_start, timestamp__lte=range_end).order_by("timestamp")
    )
    logs_by_day: dict[date, list] = {}
    for log in logs:
        logs_by_day.setdefault(timezone.localtime(log.timestamp).date(), []).append(log)

    days = []
    current_day = date_from
    while current_day <= date_to:
        day_logs = logs_by_day.get(current_day, [])
        opening = running_opening
        added = used = waste = adjustment = Decimal("0")

        for log in day_logs:
            if log.type == LogType.RESTOCK:
                added += log.change
            elif log.type == LogType.SALE:
                used += -log.change
            elif log.type == LogType.WASTE:
                waste += -log.change
            elif log.type in (LogType.ADJUSTMENT, LogType.MANUAL_ADD, LogType.MANUAL_REMOVE):
                adjustment += log.change

        closing = day_logs[-1].new_qty if day_logs else opening

        days.append({
            "date": current_day,
            "opening_stock": opening,
            "added": added,
            "used": used,
            "waste": waste,
            "adjustment": adjustment,
            "closing_stock": closing,
            "movements": day_logs,
        })

        running_opening = closing
        current_day += timedelta(days=1)

    return days