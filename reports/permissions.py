"""Opt-in RBAC for report endpoints.

By default any authenticated user of the restaurant can read reports. Set
`REPORTS_REQUIRE_PERMISSIONS = True` in settings once you've added the codes
`reports.view` and `reports.manage` to your seed_rbac command and granted
them to the right roles.
"""
from django.conf import settings
from rest_framework.permissions import BasePermission

from accounts.models import RestaurantMembership
from accounts.services.rbac import is_global_superuser
from reports.services.common import get_restaurant


class _CodePermission(BasePermission):
    code = ""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if not getattr(settings, "REPORTS_REQUIRE_PERMISSIONS", False):
            return True
        if is_global_superuser(user):
            return True
        restaurant = get_restaurant(request)
        return RestaurantMembership.objects.filter(
            user=user,
            restaurant=restaurant,
            is_active=True,
            role__permissions__code=self.code,
        ).exists()


class CanViewReports(_CodePermission):
    code = "reports.view"


class CanManageReports(_CodePermission):
    code = "reports.manage"