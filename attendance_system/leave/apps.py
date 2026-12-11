# src/attendance_system/leave/apps.py
from django.apps import AppConfig


class LeaveConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "attendance_system.leave"

    # Same explicit-namespaced-label reasoning as the other apps in this
    # package — avoids colliding with a host project's own "leave" app.
    label = "attendance_system_leave"