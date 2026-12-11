# src/attendance_system/leave/models.py
"""
Phase 3: leave requests + the company calendar.

Two things are deliberately kept separate here, mirroring the frontend's
own split between types/calendarLeave.types.ts and types/attendance.types.ts:

- `LeavePolicy` is admin-configured metadata (name, color, annual quota,
  accrual rules) — matches useLeavePolicies.ts. Nothing employee-specific
  lives here.
- `LeaveRequest` is what an employee actually submits, using the fixed
  `LeaveType` choices the frontend's LeaveRequestForm.tsx already hardcodes
  (sick/casual/annual/unpaid/maternity/paternity) rather than a loose FK to
  LeavePolicy — the two aren't 1:1 in the frontend today, so the backend
  doesn't invent a relationship the UI doesn't have yet.

`CalendarEntry` + `WorkingDaysConfig` back useCompanyCalendar.ts.
"""
import uuid

from django.conf import settings
from django.db import models

from attendance_system.common.models import BaseModel
from attendance_system.employees.models import Employee


class LeaveType(models.TextChoices):
    """Matches the frontend's `LeaveType` union exactly (attendance.types.ts)."""

    SICK = "sick", "Sick leave"
    CASUAL = "casual", "Casual leave"
    ANNUAL = "annual", "Annual leave"
    UNPAID = "unpaid", "Unpaid leave"
    MATERNITY = "maternity", "Maternity leave"
    PATERNITY = "paternity", "Paternity leave"


class LeaveDuration(models.TextChoices):
    """Matches the frontend's `LeaveDuration` union exactly."""

    FULL_DAY = "full_day", "Full day"
    HALF_DAY_MORNING = "half_day_morning", "Half day (morning)"
    HALF_DAY_AFTERNOON = "half_day_afternoon", "Half day (afternoon)"


class LeaveRequestStatus(models.TextChoices):
    """Matches the frontend's `LeaveRequestStatus` union exactly."""

    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class LeavePolicy(BaseModel):
    """
    Admin-configured leave category — matches the frontend's `LeavePolicy`
    type (types/calendarLeave.types.ts) field-for-field.
    """

    class AccrualType(models.TextChoices):
        UPFRONT = "upfront", "Upfront"
        MONTHLY = "monthly", "Monthly"
        NONE = "none", "None"

    class GenderRestriction(models.TextChoices):
        FEMALE = "female", "Female"
        MALE = "male", "Male"

    tenant = models.ForeignKey(
        getattr(settings, "ATTENDANCE_TENANT_MODEL", "attendance_system_common.Tenant"), null=True, blank=True,
        on_delete=models.CASCADE, related_name="attendance_leave_policies",
    )
    name = models.CharField(max_length=100)
    color = models.CharField(
        max_length=20,
        help_text="Hex color used for the swatch, calendar dots, and badges (e.g. '#2563eb').",
    )
    annual_quota = models.PositiveIntegerField(help_text="Days granted per year.")
    accrual_type = models.CharField(
        max_length=10, choices=AccrualType.choices, default=AccrualType.UPFRONT
    )
    carry_forward_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Max days that can be carried into next year. Blank/0 = no carry-forward.",
    )
    carry_forward_expiry_months = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Months after year-end that carried-forward days expire.",
    )
    requires_approval = models.BooleanField(default=True)
    allow_half_day = models.BooleanField(default=True)
    gender_restriction = models.CharField(
        max_length=10,
        choices=GenderRestriction.choices,
        null=True,
        blank=True,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "leave policies"

    def __str__(self):
        return self.name


class LeaveRequest(BaseModel):
    """
    One employee's request for time off — matches the frontend's
    `LeaveRequest` type and the submit/approve/reject flow already built
    in LeaveRequestForm.tsx, MyLeaveRequestsList.tsx and
    Dashboard/LeaveRequestsCard.tsx.
    """

    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name="leave_requests"
    )
    leave_type = models.CharField(max_length=20, choices=LeaveType.choices)
    duration = models.CharField(
        max_length=20, choices=LeaveDuration.choices, default=LeaveDuration.FULL_DAY
    )
    start_date = models.DateField()
    end_date = models.DateField()
    total_days = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        help_text="Inclusive day count; 0.5 for any half-day duration.",
    )
    reason = models.TextField(blank=True)
    status = models.CharField(
        max_length=10, choices=LeaveRequestStatus.choices, default=LeaveRequestStatus.PENDING
    )
    applied_on = models.DateField(
        auto_now_add=True,
        help_text="Date the request was submitted — matches LeaveRequest.appliedOn.",
    )
    decided_on = models.DateField(
        null=True,
        blank=True,
        help_text="Date an admin approved/rejected this request. Null while pending.",
    )
    decision_note = models.TextField(
        blank=True, help_text="Optional note left by the approver, e.g. a rejection reason."
    )

    class Meta:
        ordering = ["-applied_on", "-created_at"]

    def __str__(self):
        return f"{self.employee.name} — {self.leave_type} ({self.start_date} to {self.end_date})"


class CalendarEntry(BaseModel):
    """
    A single day marked on the company calendar — matches the frontend's
    `CalendarEntry` type (types/calendarLeave.types.ts).
    """

    class EntryType(models.TextChoices):
        PUBLIC_HOLIDAY = "public_holiday", "Public holiday"
        OPTIONAL_HOLIDAY = "optional_holiday", "Optional holiday"
        COMPANY_EVENT = "company_event", "Company event"
        FESTIVAL_ALLOWANCE = "festival_allowance", "Festival Allowance Day"

    tenant = models.ForeignKey(
        getattr(settings, "ATTENDANCE_TENANT_MODEL", "attendance_system_common.Tenant"), null=True, blank=True,
        on_delete=models.CASCADE, related_name="attendance_calendar_entries",
    )
    title = models.CharField(max_length=150)
    date = models.DateField()
    type = models.CharField(max_length=20, choices=EntryType.choices)
    recurring_yearly = models.BooleanField(
        default=False,
        help_text="If true, this entry repeats on the same month/day every year.",
    )
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["date"]
        verbose_name_plural = "calendar entries"

    def __str__(self):
        return f"{self.title} ({self.date})"


class WorkingDaysConfig(BaseModel):
    """
    Which weekdays count as working days — matches the frontend's
    `WorkingDaysConfig` type. Kept as a singleton row per host project
    (see `WorkingDaysConfig.get_solo()`), the same "one config row" shape
    useCompanyCalendar.ts assumes for `workingDays`.
    """

    tenant = models.ForeignKey(
        getattr(settings, "ATTENDANCE_TENANT_MODEL", "attendance_system_common.Tenant"), null=True, blank=True,
        on_delete=models.CASCADE, related_name="attendance_working_days_configs",
    )
    working_weekdays = models.JSONField(
        default=list,
        blank=True,
        help_text="0 = Sunday ... 6 = Saturday, matching WorkingDaysConfig.workingWeekdays.",
    )

    # Nepal's standard work week (Sunday-Friday, Saturday off) — a sane
    # default for the first `get_solo()` call, tunable per host project
    # afterwards through the API.
    DEFAULT_WORKING_WEEKDAYS = [0, 1, 2, 3, 4]

    # Fixed, deterministic UUID so `get_solo()` always targets the same
    # row instead of accidentally creating a second "singleton".
    SOLO_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

    class Meta:
        verbose_name_plural = "working days config"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(tenant__isnull=False),
                name="unique_working_days_config_per_tenant",
            )
        ]

    def __str__(self):
        return f"Working days: {self.working_weekdays}"

    @classmethod
    def get_solo(cls, tenant=None):
        """
        Returns the single config row, creating it with sane defaults on
        first access. This package is meant to be pip-installed into a
        host project, so there's exactly one calendar config per install —
        no tenant/company model exists yet to key multiple rows off of.
        """
        if tenant is None:
            obj, _created = cls.objects.get_or_create(
                id=cls.SOLO_ID,
                defaults={"working_weekdays": list(cls.DEFAULT_WORKING_WEEKDAYS)},
            )
        else:
            obj, _created = cls.objects.get_or_create(
                tenant=tenant,
                defaults={"working_weekdays": list(cls.DEFAULT_WORKING_WEEKDAYS)},
            )
        return obj


class PersonalLeaveInterval(BaseModel):
    """
    Time-interval based personal leave (Item 4 of multi-shift architecture).
    Allows exact intersection with scheduled shifts rather than rough
    day-level minute approximations.
    """

    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name="personal_leave_intervals"
    )
    date = models.DateField()
    start_datetime = models.DateTimeField()
    end_datetime = models.DateTimeField()
    reason = models.CharField(max_length=255, blank=True)
    status = models.CharField(
        max_length=10,
        choices=LeaveRequestStatus.choices,
        default=LeaveRequestStatus.APPROVED,
    )

    class Meta:
        ordering = ["start_datetime"]
        verbose_name = "personal leave interval"
        verbose_name_plural = "personal leave intervals"

    def __str__(self):
        return (
            f"{self.employee.name} — personal leave on {self.date} "
            f"({self.start_datetime:%H:%M}–{self.end_datetime:%H:%M})"
        )
