import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import RestaurantMembership

logger = logging.getLogger(__name__)


@receiver(post_save, sender=RestaurantMembership)
def ensure_attendance_employee(sender, instance, created=False, raw=False, **kwargs):
    """
    Every new restaurant membership gets a blank HR profile (Employee) linked
    to the same user. No user data is copied; name/email are read from the
    user. Existing profiles are left alone.

    A failure here must never break user/admin creation (the account is already
    committed by the time this runs), so errors are logged instead of raised.
    """
    if raw or not created:  # fixtures, or updates to an existing membership
        return

    user, tenant = instance.user, instance.restaurant
    joined_on = instance.created_at.date() if instance.created_at else None

    def _create_profile():
        try:
            from attendance_system.employees.sync import ensure_employee_profile

            ensure_employee_profile(user=user, tenant=tenant, joined_on=joined_on)
        except Exception:
            logger.exception("Could not create attendance profile for user %s", user.pk)

    transaction.on_commit(_create_profile)