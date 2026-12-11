"""
Adapters that plug the restaurant RBAC into the attendance_system package.

Wired up through settings:

    ATTENDANCE_TENANT_RESOLVER = "accounts.attendance_adapters.attendance_tenant_resolver"
    ATTENDANCE_PERMISSION_CHECKER = "accounts.attendance_adapters.attendance_permission_checker"
"""

from accounts.services.rbac import get_restaurant_for_user, has_permission


def attendance_tenant_resolver(request):
    """
    Return the restaurant the authenticated user is acting in.

    1. Checks request.restaurant (set by TenantMiddleware).
    2. If request is a DRF request or middleware hasn't run yet, resolves
       deterministically via get_restaurant_for_user(request.user).
    """
    restaurant = getattr(request, "restaurant", None)
    if not restaurant and hasattr(request, "_request"):
        restaurant = getattr(request._request, "restaurant", None)

    user = getattr(request, "user", None)
    if not restaurant and user and user.is_authenticated:
        # Check for X-Restaurant-Id header
        restaurant_id = None
        header_val = None
        if hasattr(request, "headers"):
            header_val = request.headers.get("X-Restaurant-Id")
        elif hasattr(request, "META"):
            header_val = request.META.get("HTTP_X_RESTAURANT_ID")
        if header_val:
            try:
                restaurant_id = int(header_val)
            except (ValueError, TypeError):
                pass
        restaurant = get_restaurant_for_user(user, restaurant_id=restaurant_id)
        # Cache on request so subsequent lookups in this request cycle are instant
        try:
            request.restaurant = restaurant
        except Exception:
            pass

    return restaurant


def attendance_permission_checker(request, code, tenant):
    """
    Check whether the user may perform ``code`` (e.g. "attendance.view")
    in ``tenant`` (a Restaurant instance).

    Platform superusers always pass. Everyone else is checked against their
    role's permission set via the RBAC service.
    """
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return False
    if getattr(user, "is_superuser", False) or getattr(user, "is_platform_superuser", False):
        return True
    return has_permission(user, code, tenant)