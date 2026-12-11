"""Sales-side reports. Everything is computed from billing.Bill / BillLine —
the frozen, settled records — never from live orders, so figures can't drift
after a menu price or VAT change."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.utils import timezone

from billing.models import Bill, BillLine
from reports.models import MonthlyRevenueTarget

from .common import MONTHS, month_bounds, num, pct_change, prev_month, range_bounds

_DEC = DecimalField(max_digits=14, decimal_places=2)
_ZERO = Value(Decimal("0.00"), output_field=_DEC)

ORDER_TYPE_LABELS = {"dine_in": "Dine-In", "takeaway": "Takeaway", "delivery": "Delivery"}


def _sum(field):
    return Coalesce(Sum(field), _ZERO, output_field=_DEC)


def _bills(restaurant, start, end):
    # order_by() clears Bill.Meta.ordering so it doesn't leak into GROUP BY.
    return Bill.objects.filter(
        restaurant=restaurant, created_at__gte=start, created_at__lt=end
    ).order_by()


# ── KPI cards ────────────────────────────────────────────────────────────────
def _month_totals(restaurant, year, month):
    start, end = month_bounds(year, month)
    agg = _bills(restaurant, start, end).aggregate(
        revenue=_sum("grand_total"),
        orders=Count("id"),
        registered=Count("customer", distinct=True),
        walk_ins=Count("id", filter=Q(customer__isnull=True)),
    )
    return {
        "revenue": num(agg["revenue"]),
        "orders": agg["orders"],
        # Registered customers (distinct) + each walk-in bill as one visit.
        "customers": agg["registered"] + agg["walk_ins"],
    }


def _target_amount(restaurant, year, month) -> Decimal:
    value = (
        MonthlyRevenueTarget.objects.filter(restaurant=restaurant, year=year, month=month)
        .values_list("amount", flat=True)
        .first()
    )
    return Decimal(value or 0)


def kpi_summary(restaurant, year, month):
    cur = _month_totals(restaurant, year, month)
    py, pm = prev_month(year, month)
    prev = _month_totals(restaurant, py, pm)
    target = float(_target_amount(restaurant, year, month))
    percent = round(cur["revenue"] / target * 100, 2) if target else 0.0

    def metric(key):
        return {"value": cur[key], "previous": prev[key], "change": pct_change(cur[key], prev[key])}

    return {
        "period": {"year": year, "month": month},
        "revenue": metric("revenue"),
        "orders": metric("orders"),
        "customers": metric("customers"),
        "target": {"percent": percent, "change": round(percent - 100, 2) if target else 0.0},
    }


# ── Revenue target card ──────────────────────────────────────────────────────
def revenue_target(restaurant, year, month):
    target = float(_target_amount(restaurant, year, month))
    actual = _month_totals(restaurant, year, month)["revenue"]
    py, pm = prev_month(year, month)
    previous = _month_totals(restaurant, py, pm)["revenue"]
    return {
        "year": year,
        "month": month,
        "hasTarget": target > 0,
        "target": target,
        "actual": actual,
        "percent": round(actual / target * 100, 1) if target else 0.0,
        "gap": round(max(target - actual, 0), 2),
        "changeVsPrevMonth": pct_change(actual, previous),
    }


def set_revenue_target(restaurant, year, month, amount):
    MonthlyRevenueTarget.objects.update_or_create(
        restaurant=restaurant, year=year, month=month, defaults={"amount": amount}
    )
    return revenue_target(restaurant, year, month)


# ── Revenue / orders bar chart ───────────────────────────────────────────────
def revenue_overview(restaurant, view, year):
    tz = timezone.get_current_timezone()

    if view == "weekly":
        today = timezone.localdate()
        days = [today - timedelta(days=6 - i) for i in range(7)]
        start, end = range_bounds(days[0], days[-1])
        rows = (
            _bills(restaurant, start, end)
            .annotate(d=TruncDate("created_at", tzinfo=tz))
            .values("d")
            .annotate(revenue=_sum("grand_total"), orders=Count("id"))
            .order_by()
        )
        by_day = {r["d"]: r for r in rows}
        return {
            "view": "weekly",
            "categories": [d.strftime("%a") for d in days],
            "revenue": [num(by_day[d]["revenue"]) if d in by_day else 0.0 for d in days],
            "orders": [by_day[d]["orders"] if d in by_day else 0 for d in days],
        }

    start, _ = month_bounds(year, 1)
    _, end = month_bounds(year, 12)
    rows = (
        _bills(restaurant, start, end)
        .annotate(m=TruncMonth("created_at", tzinfo=tz))
        .values("m")
        .annotate(revenue=_sum("grand_total"), orders=Count("id"))
        .order_by()
    )
    revenue, orders = [0.0] * 12, [0] * 12
    for r in rows:
        i = r["m"].month - 1
        revenue[i], orders[i] = num(r["revenue"]), r["orders"]
    return {"view": "monthly", "categories": MONTHS, "revenue": revenue, "orders": orders}


# ── Order-type breakdown ─────────────────────────────────────────────────────
def order_type_series(restaurant, year):
    """Bills per month per *primary* order type (a mixed bill counts once,
    under Bill.order_type)."""
    tz = timezone.get_current_timezone()
    start, _ = month_bounds(year, 1)
    _, end = month_bounds(year, 12)
    rows = (
        _bills(restaurant, start, end)
        .annotate(m=TruncMonth("created_at", tzinfo=tz))
        .values("m", "order_type")
        .annotate(n=Count("id"))
        .order_by()
    )
    data = {key: [0] * 12 for key in ORDER_TYPE_LABELS}
    for r in rows:
        if r["order_type"] in data:
            data[r["order_type"]][r["m"].month - 1] = r["n"]
    return {
        "categories": MONTHS,
        "series": [{"name": label, "data": data[key]} for key, label in ORDER_TYPE_LABELS.items()],
    }


# ── Payment methods donut ────────────────────────────────────────────────────
def payment_methods(restaurant, date_from, date_to, max_slices=4):
    """Split of money by how it was paid. Cash is net of change given back
    (cash_amount - change_returned), digital is grouped by provider, and any
    unpaid balance shows as 'Due'."""
    start, end = range_bounds(date_from, date_to)
    bills = _bills(restaurant, start, end)

    totals = bills.aggregate(
        cash=Sum(F("cash_amount") - F("change_returned")), due=Sum("due_amount")
    )
    items = [("Cash", max(Decimal(totals["cash"] or 0), Decimal(0)))]
    digital = (
        bills.filter(digital_amount__gt=0)
        .values("digital_provider")
        .annotate(total=Sum("digital_amount"))
        .order_by()
    )
    items += [((r["digital_provider"] or "Digital"), Decimal(r["total"])) for r in digital]
    items.append(("Due", Decimal(totals["due"] or 0)))

    items = sorted((i for i in items if i[1] > 0), key=lambda i: i[1], reverse=True)
    if len(items) > max_slices:
        rest = sum((a for _, a in items[max_slices - 1:]), Decimal(0))
        items = items[: max_slices - 1] + [("Other", rest)]

    total = sum((a for _, a in items), Decimal(0))
    return {
        "total": num(total),
        "methods": [
            {
                "method": name,
                "amount": num(amount),
                "percentage": round(float(amount / total * 100), 1) if total else 0.0,
            }
            for name, amount in items
        ],
    }


# ── Top selling items ────────────────────────────────────────────────────────
def top_items(restaurant, date_from, date_to, sort_by="orders", limit=8):
    """`orders` = units sold, `revenue` = sum of line totals. Ranking is done
    in SQL on `sort_by`, so the revenue tab isn't limited to the top-N by
    quantity."""
    start, end = range_bounds(date_from, date_to)
    rows = (
        BillLine.objects.filter(
            bill__restaurant=restaurant, bill__created_at__gte=start, bill__created_at__lt=end
        )
        .values("name")
        .annotate(orders=Sum("quantity"), revenue=_sum("line_total"))
        .order_by("-orders" if sort_by == "orders" else "-revenue", "name")[:limit]
    )
    return [
        {"name": r["name"], "orders": int(r["orders"] or 0), "revenue": num(r["revenue"])}
        for r in rows
    ]