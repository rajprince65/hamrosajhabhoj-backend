"""
Tenant middleware — resolves ``request.restaurant`` and ``request.permissions``
from the authenticated user's RestaurantMembership.

Add to settings.MIDDLEWARE *after* AuthenticationMiddleware:

    "accounts.middleware.TenantMiddleware",
"""

from accounts.services.rbac import get_restaurant_for_user, get_user_permissions


class TenantMiddleware:
    """Resolves the current restaurant context for every authenticated request.

    - ``request.restaurant`` — the Restaurant instance the user is acting in
      (None for unauthenticated requests and platform superusers not scoped
      to a specific restaurant).
    - ``request.permissions`` — frozenset of permission codes the user holds
      in that restaurant (empty frozenset when restaurant is None, but platform
      superusers receive the full set).

    Platform superusers may pass ``X-Restaurant-Id: <id>`` to scope themselves
    to a specific restaurant for admin/impersonation purposes.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)

        if user is not None and user.is_authenticated:
            # Allow platform superusers to scope to a specific restaurant via header.
            restaurant_id = None
            header_val = request.headers.get("X-Restaurant-Id")
            if header_val:
                try:
                    restaurant_id = int(header_val)
                except (ValueError, TypeError):
                    pass

            restaurant = get_restaurant_for_user(user, restaurant_id=restaurant_id)
            request.restaurant = restaurant
            request.permissions = get_user_permissions(user, restaurant) if restaurant else frozenset()
        else:
            request.restaurant = None
            request.permissions = frozenset()

        return self.get_response(request)
