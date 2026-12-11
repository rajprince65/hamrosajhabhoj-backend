from django.apps import AppConfig


class PayrollConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "attendance_system.payroll"
    label = "attendance_system_payroll"

    def ready(self):
        from attendance_system.payroll import signals  # noqa: F401
