# src/attendance_system/attendance/models.py
"""
Raw attendance facts: the dumb, un-opinionated record of what actually
happened on a given day, kept deliberately separate from what it MEANS for
pay. Mirrors the frontend's `DailyAttendanceFact` doc comment
(types/attendance.types.ts) — the company salary policy (Phase 4) decides
how lateness/early-leave/personal-leave affect pay; this app only records
the facts.
"""
from django.db import models

from attendance_system.common.models import BaseModel
from attendance_system.employees.models import Employee


class DailyAttendanceFact(BaseModel):
    """One row per employee per calendar day."""

    class DayType(models.TextChoices):
        WORKED = "worked", "Worked"
        HOLIDAY = "holiday", "Holiday"
        PAID_LEAVE = "paid_leave", "Paid leave"
        UNPAID_LEAVE = "unpaid_leave", "Unpaid leave"
        ABSENT = "absent", "Absent"

    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name="attendance_facts"
    )
    date = models.DateField()
    day_type = models.CharField(
        max_length=20, choices=DayType.choices, default=DayType.WORKED
    )
    personal_leave_minutes = models.PositiveIntegerField(
        default=0,
        help_text=(
            "Self-declared personal-leave minutes taken during the day — "
            "can't be inferred from session gaps alone, since a gap could "
            "just be an unpaid break. Matches "
            "DailyAttendanceFact.personalLeaveMinutes on the frontend."
        ),
    )

    class Meta:
        ordering = ["-date"]
        constraints = [
            models.UniqueConstraint(
                fields=["employee", "date"],
                name="unique_employee_attendance_per_day",
            )
        ]

    def __str__(self):
        return f"{self.employee.name} — {self.date} ({self.day_type})"


class AttendanceSession(BaseModel):
    """
    One check-in/check-out punch, belonging to a single day's fact. A day
    can have any number of these (lunch break out-and-back-in, stepping out
    for personal work) — matches the frontend's `AttendanceSession` type
    exactly (checkIn always set, checkOut null while still open).
    """

    daily_fact = models.ForeignKey(
        DailyAttendanceFact, on_delete=models.CASCADE, related_name="sessions"
    )
    check_in = models.DateTimeField()
    check_out = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Null while this session is still open.",
    )

    class Meta:
        ordering = ["check_in"]

    def __str__(self):
        return f"{self.daily_fact.employee.name} — {self.check_in:%Y-%m-%d %H:%M}"