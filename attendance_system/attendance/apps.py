# src/attendance_system/attendance/apps.py
from django.apps import AppConfig


class AttendanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "attendance_system.attendance"

    # Same explicit-namespaced-label reasoning as common/apps.py — avoids
    # colliding with a host project's own "attendance" app label.
    label = "attendance_system_attendance"