"""Operations-side reports: table occupancy, staff performance, feedback."""
from collections import defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Avg, Count, DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from billing.models import Bill
from orders.models import Order
from reports.models import CustomerFeedback
from table_management.models import Table

from .common import hour_label, num, range_bounds

FEEDBACK_CATEGORIES = [
    ("food_quality", "Food Quality"),
    ("service", "Service"),
    ("ambience", "Ambience"),
    ("value_for_money", "Value for Money"),
    ("cleanliness", "Cleanliness"),
]

# An order that was never settled (e.g. abandoned) must not occupy its table
# forever; cap an open-ended stay at this many hours.
OPEN_ORDER_CAP = timedelta(hours=12)


# ── Table occupancy ──────────────────────────────────────────────────────────
def table_occupancy(restaurant, date_from, date_to):
    """Average share of tables occupied, per hour of day.

    A table counts as occupied for the part of each hour that a dine-in order
    sat on it (table_started_at/created_at -> settled_at). Per-hour rates are
    averaged over the days in the range that had any dine-in activity, so a
    closed day doesn't drag the average to zero.
    """
    total_tables = Table.objects.filter(floor__restaurant=restaurant).count()
    start, end = range_bounds(date_from, date_to)
    now = timezone.now()

    orders = (
        Order.objects.filter(restaurant=restaurant, table__isnull=False, created_at__lt=end)
        .filter(Q(settled_at__isnull=True) | Q(settled_at__gte=start))
        .order_by()
        .values("table_id", "table_started_at", "created_at", "settled_at")
    )

    local_start = timezone.localtime(start)
    local_end = timezone.localtime(end)
    slots = defaultdict(lambda: defaultdict(float))  # (date, hour) -> {table_id: minutes}

    for o in orders:
        begin = o["table_started_at"] or o["created_at"]
        finish = o["settled_at"] or min(now, begin + OPEN_ORDER_CAP)
        b = max(timezone.localtime(begin), local_start)
        e = min(timezone.localtime(finish), local_end)
        if e <= b:
            continue
        cur = b.replace(minute=0, second=0, microsecond=0)
        while cur < e:
            nxt = cur + timedelta(hours=1)
            minutes = (min(e, nxt) - max(b, cur)).total_seconds() / 60
            if minutes > 0:
                slots[(cur.date(), cur.hour)][o["table_id"]] += minutes
            cur = nxt

    days = {d for d, _ in slots}
    active_hours = sorted({h for _, h in slots})
    hours = list(range(active_hours[0], active_hours[-1] + 1)) if active_hours else list(range(9, 22))

    occupied = {
        key: sum(min(m, 60) / 60 for m in tables.values()) for key, tables in slots.items()
    }
    rates = []
    for h in hours:
        if days and total_tables:
            avg = sum(occupied.get((d, h), 0.0) for d in days) / len(days)
            rates.append(min(round(avg / total_tables * 100, 1), 100.0))
        else:
            rates.append(0.0)

    peak = hour_label(hours[rates.index(max(rates))]) if rates and max(rates) > 0 else "—"
    return {
        "hours": [hour_label(h) for h in hours],
        "rates": rates,
        "peakHour": peak,
        "dailyAvg": round(sum(rates) / len(rates)) if rates else 0,
        "totalTables": total_tables,
    }


# ── Staff performance ────────────────────────────────────────────────────────
def staff_performance(restaurant, date_from, date_to):
    """Per waiter (Order.taken_by): orders taken, revenue from their settled
    bills, and average `service` rating from feedback linked to their orders
    (0 when there is no feedback yet)."""
    start, end = range_bounds(date_from, date_to)

    handled = dict(
        Order.objects.filter(
            restaurant=restaurant, created_at__gte=start, created_at__lt=end, taken_by__isnull=False
        )
        .order_by()
        .values_list("taken_by")
        .annotate(n=Count("id"))
    )
    revenue = dict(
        Bill.objects.filter(
            restaurant=restaurant,
            created_at__gte=start,
            created_at__lt=end,
            order__taken_by__isnull=False,
        )
        .order_by()
        .values_list("order__taken_by")
        .annotate(
            total=Coalesce(
                Sum("grand_total"),
                Value(0),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )
    )
    ratings = dict(
        CustomerFeedback.objects.filter(
            restaurant=restaurant,
            created_at__gte=start,
            created_at__lt=end,
            order__taken_by__isnull=False,
        )
        .order_by()
        .values_list("order__taken_by")
        .annotate(avg=Avg("service"))
    )

    ids = set(handled) | set(revenue) | set(ratings)
    users = {u.pk: u for u in get_user_model().objects.filter(pk__in=ids)}

    def name(uid):
        u = users.get(uid)
        if not u:
            return "Unknown"
        return (u.get_full_name() or "").strip() or u.email or u.get_username()

    rows = [
        {
            "id": uid,
            "name": name(uid),
            "ordersHandled": handled.get(uid, 0),
            "revenue": num(revenue.get(uid)),
            "avgRating": round(float(ratings.get(uid) or 0), 1),
        }
        for uid in ids
    ]
    return sorted(rows, key=lambda r: r["ordersHandled"], reverse=True)


# ── Customer feedback ────────────────────────────────────────────────────────
def feedback_summary(restaurant, date_from, date_to):
    start, end = range_bounds(date_from, date_to)
    qs = CustomerFeedback.objects.filter(
        restaurant=restaurant, created_at__gte=start, created_at__lt=end
    ).order_by()
    agg = qs.aggregate(responses=Count("id"), **{f: Avg(f) for f, _ in FEEDBACK_CATEGORIES})
    scores = [
        {"category": label, "score": round(float(agg[field] or 0), 1)}
        for field, label in FEEDBACK_CATEGORIES
    ]
    rated = [s["score"] for s in scores if s["score"] > 0]
    return {
        "scores": scores,
        "overall": round(sum(rated) / len(rated), 1) if rated else 0.0,
        "responses": agg["responses"],
    }