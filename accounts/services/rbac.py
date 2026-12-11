"""
Core RBAC service functions for HamroSajhaBhoj.

All permission checks in views/serializers must go through these functions —
never access RestaurantMembership / Role / Permission directly in views.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from accounts.models import User
    from resturents.models import Restaurant


# ─── All permission codes understood by the platform ────────────────────────
# Keep this in sync with seed_rbac.py.

PERMISSION_CODES: list[tuple[str, str]] = [
    # Restaurant-level settings
    ("restaurant.view",    "View restaurant details"),
    ("restaurant.update",  "Update restaurant settings"),
    ("restaurant.delete",  "Delete restaurant"),

    # User management (within a restaurant)
    ("users.view",    "View users in restaurant"),
    ("users.create",  "Create users in restaurant"),
    ("users.update",  "Update users in restaurant"),
    ("users.delete",  "Delete users in restaurant"),

    # Role management (within a restaurant)
    ("roles.view",    "View roles"),
    ("roles.create",  "Create roles"),
    ("roles.update",  "Update roles & assign permissions"),
    ("roles.delete",  "Delete roles"),

    # Menu
    ("menu.view",    "View menu items & categories"),
    ("menu.create",  "Create menu items & categories"),
    ("menu.update",  "Update menu items & categories"),
    ("menu.delete",  "Delete menu items & categories"),

    # Orders
    ("orders.view",    "View orders"),
    ("orders.create",  "Create orders"),
    ("orders.update",  "Update / serve orders"),
    ("orders.delete",  "Delete orders"),

    # Inventory
    ("inventory.view",    "View stock items & categories"),
    ("inventory.create",  "Create stock items"),
    ("inventory.update",  "Update stock items"),
    ("inventory.adjust",  "Restock / correct / count stock"),

    # Billing
    ("billing.view",    "View bills"),
    ("billing.create",  "Settle bills"),

    # Customers
    ("customers.view",    "View customers"),
    ("customers.create",  "Create customers"),
    ("customers.update",  "Update customers"),
    ("customers.delete",  "Delete customers"),

    # Dues
    ("dues.view",    "View dues"),
    ("dues.create",  "Add due entries"),
    ("dues.update",  "Pay / edit dues"),
    ("dues.delete",  "Delete due parties"),

    # Expenses
    ("expenses.view",    "View expenses"),
    ("expenses.create",  "Create expenses"),
    ("expenses.update",  "Update expenses"),
    ("expenses.delete",  "Delete expenses"),

    # Tables
    ("tables.view",    "View floors & tables"),
    ("tables.create",  "Create floors & tables"),
    ("tables.update",  "Update floors & tables"),
    ("tables.delete",  "Delete floors & tables"),

    # Calendar
    ("calendar.view",    "View calendar events"),
    ("calendar.create",  "Create calendar events"),
    ("calendar.update",  "Update calendar events"),
    ("calendar.delete",  "Delete calendar events"),

    # Attendance, leave and payroll
    ("attendance.view",   "View attendance and employee records"),
    ("attendance.manage", "Manage attendance, leave and payroll records"),

    # Reports / dashboard
    ("reports.view", "View reports and dashboard analytics"),

    # Restaurant settings (printer, QR, delivery charges)
    ("settings.view",   "View restaurant settings"),
    ("settings.update", "Update restaurant settings"),

    # Rooms
    ("rooms.view",    "View rooms, room types and status history"),
    ("rooms.create",  "Create rooms and room types"),
    ("rooms.update",  "Update rooms and room status"),
    ("rooms.delete",  "Delete / deactivate rooms and room types"),

    # Stays
    ("stays.view",     "View stays, folios and guest register"),
    ("stays.create",   "Check in guests / create stays"),
    ("stays.update",   "Modify stays (shift room, extend, add charges)"),
    ("stays.checkout", "Check out guests and generate invoices"),

    # Platform-only (Super User)
    ("platform.restaurants.view",    "Platform: view all restaurants"),
    ("platform.restaurants.create",  "Platform: create restaurants"),
    ("platform.restaurants.update",  "Platform: update any restaurant"),
    ("platform.restaurants.delete",  "Platform: delete any restaurant"),
    ("platform.users.manage",        "Platform: manage platform users"),
]

# Permissions bundled into the auto-created "Restaurant Admin" role.
RESTAURANT_ADMIN_PERMISSIONS: frozenset[str] = frozenset(
    code for code, _ in PERMISSION_CODES
    if not code.startswith("platform.")
)


RESTAURANT_ADMIN_ROLE_NAME = "Restaurant Admin"


def is_admin_role(role) -> bool:
    """True for the auto-created system 'Restaurant Admin' role."""
    return bool(role and role.is_system_role and role.name == RESTAURANT_ADMIN_ROLE_NAME)


def is_global_superuser(user) -> bool:
    """True for Django superusers and platform-level superusers."""
    return bool(
        user
        and (
            getattr(user, "is_superuser", False)
            or getattr(user, "is_platform_superuser", False)
        )
    )


def get_restaurant_for_user(user: "User", restaurant_id: int | None = None) -> "Restaurant | None":
    """Return the Restaurant the user is currently operating in.

    Resolution order:
    1. If ``restaurant_id`` is supplied (e.g. from the X-Restaurant-Id header)
       and the user has an active membership there, use it.
    2. Otherwise fall back to the first active membership (alphabetical by
       restaurant name for determinism).
    3. For platform superusers with no memberships, return None (they receive
       global access through ``has_permission``).

    Note: for legacy views still using ``user.restaurant`` (FK), this helper
    also returns that value as a fallback while the migration is in progress.
    """
    from accounts.models import RestaurantMembership

    # A membership only counts while BOTH the membership and its restaurant are active.
    qs = RestaurantMembership.objects.filter(
        user=user, is_active=True, restaurant__is_active=True
    ).select_related("restaurant").order_by("restaurant__name")

    if restaurant_id is not None:
        membership = qs.filter(restaurant_id=restaurant_id).first()
        if membership:
            return membership.restaurant

    membership = qs.first()
    if membership:
        return membership.restaurant

    # Fallback to the legacy FK (removed once all views are migrated) -- but only for
    # users who have no membership rows at all, so a deactivated membership or a
    # deactivated restaurant can never be bypassed through the old column.
    if RestaurantMembership.objects.filter(user=user).exists():
        return None
    legacy = getattr(user, "restaurant", None)
    return legacy if legacy is not None and legacy.is_active else None


def get_user_permissions(user: "User", restaurant: "Restaurant") -> frozenset[str]:
    """Return the set of permission codes the user holds in ``restaurant``."""
    from accounts.models import RestaurantMembership

    if is_global_superuser(user):
        return frozenset(code for code, _ in PERMISSION_CODES)

    membership = (
        RestaurantMembership.objects
        .filter(
            user=user,
            restaurant=restaurant,
            is_active=True,
            restaurant__is_active=True,
        )
        .select_related("role")
        .first()
    )
    if not membership:
        return frozenset()

    return frozenset(
        membership.role.permissions.values_list("code", flat=True)
    )


def has_permission(user: "User", permission_code: str, restaurant: "Restaurant | None") -> bool:
    """Return True if the user may perform ``permission_code`` in ``restaurant``.

    Superusers always pass regardless of restaurant context.
    """
    if not user.is_active:
        return False

    if is_global_superuser(user):
        return True

    if restaurant is None:
        return False

    return permission_code in get_user_permissions(user, restaurant)


def is_restaurant_admin(user: "User", restaurant: "Restaurant") -> bool:
    """Return True if the user holds the system 'Restaurant Admin' role there."""
    from accounts.models import RestaurantMembership

    if is_global_superuser(user):
        return True

    return RestaurantMembership.objects.filter(
        user=user,
        restaurant=restaurant,
        is_active=True,
        restaurant__is_active=True,
        role__name=RESTAURANT_ADMIN_ROLE_NAME,
        role__is_system_role=True,
    ).exists()