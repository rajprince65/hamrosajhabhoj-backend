"""
Settings-override hook for host projects.

Because this package gets pip-installed into other Django projects, it
can't assume it's safe to hardcode business constants (like the overtime
multiplier or minimum wage floor) directly in code — a host project needs
to be able to tune those without editing this package's source.

Host projects override any of these by adding, in their own settings.py:

    ATTENDANCE_SYSTEM = {
        "DEFAULT_OVERTIME_MULTIPLIER": 2.0,
    }

Anything not overridden falls back to the DEFAULTS below. This mirrors the
pattern Django REST Framework itself uses for its own settings (see
rest_framework.settings.APISettings) — it's a well-worn approach for
exactly this "reusable app with tunable defaults" situation.
"""
from django.conf import settings

DEFAULTS = {
    # Sec. 29 Labour Act 2074 floor is 1.5x; host projects may raise this,
    # never lower it below the legal minimum.
    "DEFAULT_OVERTIME_MULTIPLIER": 1.5,
    # A fixed payroll divisor. Calendar dates still determine attendance
    # and the employee's employment period.
    "DEFAULT_WORKING_DAYS_PER_MONTH": 30,
    # Minutes of lateness tolerated before a late-arrival policy applies.
    "DEFAULT_GRACE_PERIOD_MINUTES": 10,
    # Phase 5 — how many recent months the salary ledger returns by
    # default when no ?months= is given.
    "SALARY_LEDGER_MONTHS": 6,
}


class AttendanceSystemSettings:
    """
    Lazily reads `settings.ATTENDANCE_SYSTEM` on each access rather than at
    import time, so tests can override settings mid-run (e.g. via Django's
    `override_settings`) and see the change take effect immediately.
    """

    def __getattr__(self, attr):
        if attr not in DEFAULTS:
            raise AttributeError(f"Invalid attendance_system setting: '{attr}'")
        user_settings = getattr(settings, "ATTENDANCE_SYSTEM", {})
        return user_settings.get(attr, DEFAULTS[attr])


app_settings = AttendanceSystemSettings()
