from rest_framework.exceptions import APIException

from accounts.services.rbac import get_restaurant_for_user


class NoRestaurantContext(APIException):
    """Raised when a request needs a restaurant but the user isn't acting in one
    (e.g. a platform superuser, who belongs to no restaurant)."""

    status_code = 400
    default_detail = (
        "No restaurant selected. Sign in as a restaurant user to manage this data "
        "(platform administrators don't belong to a restaurant)."
    )
    default_code = "no_restaurant_context"


def get_request_restaurant(request):
    """Single source of truth for "which restaurant is this request for".

    Uses ``request.restaurant`` (set by TenantMiddleware) if available, and
    falls back to ``get_restaurant_for_user(request.user)`` for code paths
    that don't go through the middleware (e.g. DRF-level JWT auth).
    Querysets, serializers and views must all resolve the restaurant through
    this function so they can never disagree.
    """
    restaurant = getattr(request, "restaurant", None)
    if not restaurant:
        restaurant = get_restaurant_for_user(request.user)
    return restaurant


class TenantScopedQuerysetMixin:
    """Scope queryset rows and new-object ownership to the authenticated user's
    active restaurant.
    """

    def _get_restaurant(self):
        return get_request_restaurant(self.request)

    def _require_restaurant(self):
        restaurant = self._get_restaurant()
        if restaurant is None:
            raise NoRestaurantContext()
        return restaurant

    def get_queryset(self):
        restaurant = self._get_restaurant()
        qs = super().get_queryset()
        # No restaurant -> no rows (never leak or match rows with a NULL restaurant).
        return qs.none() if restaurant is None else qs.filter(restaurant=restaurant)

    def perform_create(self, serializer):
        serializer.save(restaurant=self._require_restaurant())