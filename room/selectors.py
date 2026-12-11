"""
Room app selectors — read-only queries, Phase 1 & Phase 2.
"""
from django.db.models import Prefetch, QuerySet

from .models import Room, RoomStatus, Stay, StaySegment, StayStatus


def rooms_by_status(restaurant, status: str | None = None) -> QuerySet:
    """Return rooms for a restaurant, optionally filtered by status."""
    qs = Room.objects.filter(restaurant=restaurant, is_active=True).select_related("room_type")
    if status:
        qs = qs.filter(status=status)
    return qs


def available_rooms(restaurant) -> QuerySet:
    return rooms_by_status(restaurant, RoomStatus.AVAILABLE)


def occupied_rooms(restaurant) -> QuerySet:
    return rooms_by_status(restaurant, RoomStatus.OCCUPIED)


def stays_for_restaurant(restaurant, status: str | None = None) -> QuerySet:
    """Return stays for a restaurant with guest, segments, and taken_by prefetched."""
    qs = (
        Stay.objects.filter(restaurant=restaurant)
        .select_related("guest", "taken_by")
        .prefetch_related(
            "additional_guests",
            Prefetch("segments", queryset=StaySegment.objects.select_related("room").order_by("started_at")),
        )
    )
    if status:
        qs = qs.filter(status=status)
    return qs


def active_stays(restaurant) -> QuerySet:
    return stays_for_restaurant(restaurant, StayStatus.ACTIVE)
