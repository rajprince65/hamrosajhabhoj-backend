# orders/selectors.py
"""Read-side helpers for table occupancy.

A table is *occupied* while it has at least one order that hasn't been
settled yet (pending or served -- guests are still seated after the food
goes out). It becomes vacant again the moment that order is settled or
deleted.

Occupancy is always derived from Order rows by table **id**, never by table
name. Names are only unique within one floor, so "Table 3" on the ground
floor and "Table 3" upstairs are two different tables.
"""
from django.db.models import Exists, OuterRef, QuerySet, Subquery

from .models import Order, OrderStatus

# Statuses that keep a table taken. If you'd rather free the table as soon
# as the food is served, drop SERVED from this tuple -- nothing else changes.
OCCUPYING_STATUSES = (OrderStatus.PENDING, OrderStatus.SERVED)


def _active_orders() -> QuerySet:
    return Order.objects.filter(status__in=OCCUPYING_STATUSES)


def annotate_table_occupancy(tables: QuerySet) -> QuerySet:
    """Adds `is_occupied` and `occupied_since` to a Table queryset in a
    single query (no per-table lookups)."""
    active = _active_orders().filter(table=OuterRef("pk"))
    return tables.annotate(
        is_occupied=Exists(active),
        occupied_since=Subquery(active.order_by("created_at").values("created_at")[:1]),
    )


def table_occupied_since(table):
    """created_at of the oldest open order on this table, or None if vacant."""
    return (
        _active_orders()
        .filter(table=table)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )


def table_is_occupied(table, *, exclude_order=None) -> bool:
    """True if `table` has an open order. Pass `exclude_order` when moving
    an existing order so it doesn't count against its own destination."""
    qs = _active_orders().filter(table=table)
    if exclude_order is not None:
        qs = qs.exclude(pk=exclude_order.pk)
    return qs.exists()