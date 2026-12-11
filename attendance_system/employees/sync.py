"""Helpers for host applications to give every tenant member an HR profile.

Nothing about the person is copied: the Employee row only links the user to
the tenant and holds HR-owned fields. Identity (name, email) is always read
from the user.
"""

from .models import Employee


def ensure_employee_profile(user, tenant, joined_on=None):
    """
    Return ``(employee, created)`` for this user in this tenant, creating a
    blank HR profile if none exists. Existing profiles are never modified.
    """
    return Employee.objects.get_or_create(
        tenant=tenant,
        user=user,
        defaults={"joined_on": joined_on},
    )