"""
Core identity models: who an employee is, and their work schedule.

Everything here builds on the abstract bases from Phase 0 (see
attendance_system.common.models.BaseModel) — UUID primary key + timestamps
come for free on both models below.
"""
from django.conf import settings
from django.db import models

from attendance_system.common.models import BaseModel


class WeekDay(models.TextChoices):
    SUNDAY = "sunday", "Sunday"
    MONDAY = "monday", "Monday"
    TUESDAY = "tuesday", "Tuesday"
    WEDNESDAY = "wednesday", "Wednesday"
    THURSDAY = "thursday", "Thursday"
    FRIDAY = "friday", "Friday"
    SATURDAY = "saturday", "Saturday"


def user_display_name(user) -> str:
    """Full name, else email, else str(user)."""
    name = " ".join(part for part in (user.first_name, user.last_name) if part).strip()
    return name or getattr(user, "email", "") or str(user)


class Employee(BaseModel):
    """
    HR profile of a login user within one tenant (restaurant).

    There is NO copy of the person's identity here: name and email are read
    live from `user`, so the Users page and the employee pages can never
    disagree. This model only stores what the user model cannot: the
    per-tenant HR data (department, shift label, phone, join/leave dates) and
    the work schedules that hang off it.

    A user can belong to several tenants, hence one profile per
    (tenant, user).
    """

    tenant = models.ForeignKey(
        getattr(settings, "ATTENDANCE_TENANT_MODEL", "attendance_system_common.Tenant"),
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="attendance_employees",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="employee_profiles",
        help_text=(
            "The login account of this employee. Uses whatever "
            "AUTH_USER_MODEL the host project has configured. PROTECT keeps "
            "attendance/payroll history safe: deactivate users instead of "
            "deleting them."
        ),
    )
    department = models.CharField(max_length=100, blank=True)
    role = models.CharField(
        max_length=100,
        blank=True,
        help_text=(
            "HR job title (e.g. 'Head Chef'). Independent of the RBAC role "
            "that controls the user's permissions."
        ),
    )
    shift = models.CharField(
        max_length=50,
        blank=True,
        help_text=(
            "Display label for the employee's shift group (e.g. "
            "'General', 'Night'). Actual shift TIMES live on WorkSchedule "
            "below — this is just the label shown in attendance views."
        ),
    )
    phone = models.CharField(max_length=20, blank=True)
    joined_on = models.DateField(null=True, blank=True)
    leaving_on = models.DateField(
        null=True,
        blank=True,
        help_text="Last calendar day of employment. Payroll is prorated through this date.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text=(
            "Employment status (HR-owned), kept so past attendance/payroll "
            "records don't lose their employee link. Separate from whether "
            "the user can log in."
        ),
    )

    class Meta:
        ordering = ["user__first_name", "user__last_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "user"],
                name="unique_attendance_employee_per_tenant_user",
            )
        ]

    def __str__(self):
        return self.name

    # ---- identity, read live from the user -------------------------------- #
    @property
    def name(self) -> str:
        return user_display_name(self.user)

    @property
    def email(self) -> str:
        return getattr(self.user, "email", "") or ""

    @property
    def initials(self) -> str:
        return self._derive_initials(self.name)

    def clean(self):
        super().clean()
        if self.joined_on and self.leaving_on and self.leaving_on < self.joined_on:
            from django.core.exceptions import ValidationError
            raise ValidationError({"leaving_on": "Leaving date cannot be before joining date."})

    @staticmethod
    def _derive_initials(name: str) -> str:
        parts = [p for p in name.strip().split() if p]
        if not parts:
            return ""
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class WorkSchedule(BaseModel):
    """
    Per-employee work schedule. An employee may have more than one schedule
    per day (e.g. a morning shift AND an afternoon shift). Each schedule row
    is independent — lateness is tracked separately for every shift.

    `is_default` marks the primary schedule used for payroll base calculations
    (e.g. hours_per_day, working_days_per_week). When only one schedule
    exists it is automatically the default.
    """

    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name="work_schedules"
    )
    shift_name = models.CharField(
        max_length=100,
        blank=True,
        help_text=(
            "Human-readable label for this shift, e.g. 'Morning', "
            "'Afternoon', 'Night'. Optional when an employee has only one shift."
        ),
    )
    is_default = models.BooleanField(
        default=True,
        help_text=(
            "When True, this schedule is used for payroll base calculations "
            "(hours_per_day, working_days_per_week). Exactly one schedule per "
            "employee should be marked default."
        ),
    )
    shift_start = models.TimeField()
    shift_end = models.TimeField()
    hours_per_day = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        help_text=(
            "Paid working hours derived automatically from shift times minus "
            "the unpaid break."
        ),
    )
    break_minutes = models.PositiveIntegerField(default=0)
    working_days_per_week = models.PositiveSmallIntegerField(default=6)
    weekly_off_days = models.JSONField(
        default=list,
        blank=True,
        help_text="List of weekday keys, e.g. [\"saturday\"].",
    )
    days_of_week = models.JSONField(
        default=list,
        blank=True,
        help_text="List of weekday keys (e.g. [\"monday\", \"tuesday\"]) when this shift applies. Empty list means all working days.",
    )
    crosses_midnight = models.BooleanField(
        default=False,
        help_text=(
            "Auto-set on save. True when shift_end < shift_start (e.g. "
            "22:00 → 06:00). The shift window is then resolved as "
            "date+shift_start → (date+1)+shift_end internally so that "
            "all time comparisons remain correct across midnight."
        ),
    )

    class Meta:
        ordering = ["shift_start"]

    @property
    def duration_minutes(self) -> int:
        start_min = self.shift_start.hour * 60 + self.shift_start.minute
        end_min = self.shift_end.hour * 60 + self.shift_end.minute
        if self.shift_end < self.shift_start:
            return (1440 - start_min) + end_min
        return end_min - start_min

    @property
    def payable_minutes(self) -> int:
        return max(0, self.duration_minutes - self.break_minutes)

    def clean(self):
        super().clean()
        if self.shift_start == self.shift_end:
            from django.core.exceptions import ValidationError
            raise ValidationError({"shift_end": "Shift start and end time cannot be equal."})

        # Validate that shifts for this employee do not overlap on the same active days
        if hasattr(self, "employee") and self.employee_id:
            from django.core.exceptions import ValidationError
            my_intervals = (
                [(self.shift_start.hour * 60 + self.shift_start.minute, 1440),
                 (0, self.shift_end.hour * 60 + self.shift_end.minute)]
                if self.shift_end < self.shift_start
                else [(self.shift_start.hour * 60 + self.shift_start.minute,
                       self.shift_end.hour * 60 + self.shift_end.minute)]
            )
            my_days = set(self.days_of_week) if self.days_of_week else None

            other_schedules = WorkSchedule.objects.filter(employee=self.employee)
            if self.pk:
                other_schedules = other_schedules.exclude(pk=self.pk)

            for other in other_schedules:
                other_days = set(other.days_of_week) if other.days_of_week else None
                # Check day overlap: if either is None/empty, it applies to all working days
                days_overlap = (
                    True
                    if my_days is None or other_days is None
                    else bool(my_days & other_days)
                )
                if not days_overlap:
                    continue

                other_intervals = (
                    [(other.shift_start.hour * 60 + other.shift_start.minute, 1440),
                     (0, other.shift_end.hour * 60 + other.shift_end.minute)]
                    if other.shift_end < other.shift_start
                    else [(other.shift_start.hour * 60 + other.shift_start.minute,
                           other.shift_end.hour * 60 + other.shift_end.minute)]
                )

                for s1, e1 in my_intervals:
                    for s2, e2 in other_intervals:
                        if max(s1, s2) < min(e1, e2):
                            label = other.shift_name or f"{other.shift_start:%H:%M}–{other.shift_end:%H:%M}"
                            raise ValidationError(
                                f"Shift timings ({self.shift_start:%H:%M}–{self.shift_end:%H:%M}) overlap with existing shift '{label}'."
                            )

    def save(self, *args, **kwargs):
        # Auto-detect overnight shifts so callers never have to set this manually.
        self.crosses_midnight = bool(self.shift_end < self.shift_start)
        from decimal import Decimal

        self.hours_per_day = (Decimal(self.payable_minutes) / Decimal(60)).quantize(Decimal("0.01"))
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        label = self.shift_name or "Default"
        return f"{self.employee.name} — {label} ({self.shift_start:%H:%M}–{self.shift_end:%H:%M})"