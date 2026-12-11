"""
DRF permission classes for HamroSajhaBhoj RBAC.

Usage in a ViewSet:
    permission_classes = [IsAuthenticated, HasRestaurantPermission("orders.view")]

Or for multiple permissions on different actions:
    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("orders.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("orders.create")()]
"""

from rest_framework.permissions import BasePermission, IsAuthenticated

from accounts.services.rbac import (
    get_restaurant_for_user,
    has_permission,
    is_global_superuser,
    is_restaurant_admin,
)


class IsPlatformSuperUser(BasePermission):
    """Allow Django and platform superusers."""

    message = "Only platform superusers can access this resource."

    def has_permission(self, request, view):
        return (
            request.user
            and request.user.is_authenticated
            and is_global_superuser(request.user)
        )


class IsRestaurantAdmin(BasePermission):
    """Allow only users who hold the 'Restaurant Admin' system role in their
    current restaurant, or platform superusers."""

    message = "Only restaurant admins can perform this action."

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if is_global_superuser(request.user):
            return True
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        if not restaurant:
            return False
        return is_restaurant_admin(request.user, restaurant)


class HasRestaurantPermission(BasePermission):
    """Require the user to hold a specific permission in their active restaurant.

    Instantiate with a permission code string:
        HasRestaurantPermission("orders.create")

    Superusers always pass.
    """

    def __init__(self, permission_code: str):
        self.permission_code = permission_code
        self.message = f"You do not have the '{permission_code}' permission."

    def __call__(self):
        # DRF calls permission_classes as callables; return self so the same
        # instance (and thus the same permission_code) is used.
        return self

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if is_global_superuser(request.user):
            return True
        restaurant = getattr(request, "restaurant", None)
        if not restaurant:
            restaurant = get_restaurant_for_user(request.user)
        if not restaurant:
            return False
        return has_permission(request.user, self.permission_code, restaurant)


class CanManageUsers(HasRestaurantPermission):
    """Shorthand: checks 'users.create' (most write user ops need this)."""
    def __init__(self):
        super().__init__("users.create")


class CanManageRoles(HasRestaurantPermission):
    """Shorthand: checks 'roles.create'."""
    def __init__(self):
        super().__init__("roles.create")
