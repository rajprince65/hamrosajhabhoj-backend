"""Shared helpers: restaurant scoping, date windows, number formatting."""
from datetime import date, datetime, time, timedelta

from django.core.exceptions import PermissionDenied
from django.utils import timezone

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def get_restaurant(request):
    """Resolve the tenant for this request.

    Uses accounts.services.rbac.get_restaurant_for_user when available (the
    multi-restaurant way), falling back to the legacy User.restaurant FK.
    """
    restaurant = None
    try:
        from accounts.services.rbac import get_restaurant_for_user

        restaurant = get_restaurant_for_user(request.user)
    except ImportError:
        pass
    if restaurant is None:
        restaurant = getattr(request.user, "restaurant", None)
    if restaurant is None:
        raise PermissionDenied("No restaurant is associated with this account.")
    return restaurant


def _aware(d: date) -> datetime:
    return timezone.make_aware(datetime.combine(d, time.min))


def range_bounds(date_from: date, date_to: date):
    """Inclusive local-date range -> (start, end) aware datetimes, end exclusive."""
    return _aware(date_from), _aware(date_to + timedelta(days=1))


def month_bounds(year: int, month: int):
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return _aware(first), _aware(nxt)


def prev_month(year: int, month: int):
    return (year - 1, 12) if month == 1 else (year, month - 1)


def pct_change(current, previous) -> float:
    if not previous:
        return 0.0 if not current else 100.0
    return round((current - previous) / previous * 100, 2)


def num(value, places: int = 2) -> float:
    return round(float(value or 0), places)


def hour_label(h: int) -> str:
    return f"{h % 12 or 12} {'AM' if h < 12 else 'PM'}"