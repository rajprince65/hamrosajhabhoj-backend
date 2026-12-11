from django.conf import settings
from django.utils.module_loading import import_string
from rest_framework.permissions import BasePermission, IsAuthenticated

from .tenancy import tenant_for_request


class HasAttendancePermission(BasePermission):
    """Authenticate and require a host-defined capability in the active tenant."""

    def __init__(self, code):
        self.code = code

    def __call__(self):
        return self

    def has_permission(self, request, view):
        if not IsAuthenticated().has_permission(request, view):
            return False
        tenant = tenant_for_request(request)
        if tenant is None:
            return False
        checker_path = getattr(settings, "ATTENDANCE_PERMISSION_CHECKER", None)
        if checker_path:
            return import_string(checker_path)(request, self.code, tenant)
        if not getattr(request.user, "is_staff", False):
            return False
        from attendance_system.employees.models import Employee

        return Employee.objects.filter(
            user=request.user, tenant=tenant, is_active=True
        ).exists()


class AttendanceReadPermission(HasAttendancePermission):
    def __init__(self):
        super().__init__("attendance.view")


class AttendanceManagePermission(HasAttendancePermission):
    def __init__(self):
        super().__init__("attendance.manage")
