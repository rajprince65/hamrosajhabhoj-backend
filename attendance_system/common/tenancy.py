from django.conf import settings
from django.utils.module_loading import import_string


def tenant_for_request(request):
    """Resolve the active tenant using a host-project adapter or common request attributes."""
    resolver_path = getattr(settings, "ATTENDANCE_TENANT_RESOLVER", None)
    if resolver_path:
        return import_string(resolver_path)(request)
    return getattr(request, "tenant", None) or getattr(request, "restaurant", None)


def employees_for_request(request):
    from attendance_system.employees.models import Employee

    tenant = tenant_for_request(request)
    if tenant is None:
        return Employee.objects.none()
    # Name/email now come from the linked user, so load it up front to avoid
    # one extra query per employee in list endpoints.
    return Employee.objects.filter(tenant=tenant).select_related("user")