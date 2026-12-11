from rest_framework.permissions import BasePermission


class BelongsToRestaurant(BasePermission):
    """Requires request.restaurant to already be set (by your auth
    middleware/backend, the same place billing/other tenant apps get it
    from) and blocks reads/writes on objects from a different restaurant.

    If your project doesn't set request.restaurant yet, the simplest fix
    is a small middleware that does something like:
        request.restaurant = getattr(request.user, "restaurant", None)
    right after AuthenticationMiddleware.
    """

    message = "No restaurant context found for this request."

    def has_permission(self, request, view):
        restaurant = getattr(request, "restaurant", None)
        if restaurant is None and getattr(request.user, "is_authenticated", False):
            restaurant = getattr(request.user, "restaurant", None)
            request.restaurant = restaurant
        return restaurant is not None

    def has_object_permission(self, request, view, obj):
        return obj.restaurant_id == request.restaurant.id