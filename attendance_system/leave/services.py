# src/attendance_system/leave/services.py
"""
Small, framework-agnostic helpers the views delegate to — kept separate
from views.py the same way attendance/services.py and payroll/services.py
do, so this logic can be unit-tested (and reused by Phase 4's payroll
ledger, which will need to know which days were on approved leave) without
spinning up a request.
"""
from datetime import date

from django.db.models import Q

from .models import CalendarEntry, LeaveDuration, LeaveRequest, LeaveRequestStatus


def compute_total_days(start_date: date, end_date: date, duration: str) -> float:
    """
    Mirrors the frontend's `daysBetweenInclusive` (lib/attendanceTime.ts):
    half-day durations are always 0.5 days regardless of the date range,
    otherwise it's an inclusive day count, floored at 1.
    """
    if duration != LeaveDuration.FULL_DAY:
        return 0.5
    diff = (end_date - start_date).days
    return float(max(1, diff + 1))


def decide_leave_request(leave_request: LeaveRequest, *, approve: bool, note: str = "") -> LeaveRequest:
    """
    Applies an approve/reject decision — matches the admin flow in
    Dashboard/LeaveRequestsCard.tsx (`handleConfirm`, which only ever
    flips `status`). `decided_on` is recorded server-side rather than
    trusted from the client.
    """
    leave_request.status = (
        LeaveRequestStatus.APPROVED if approve else LeaveRequestStatus.REJECTED
    )
    leave_request.decision_note = note
    leave_request.decided_on = date.today()
    leave_request.save(update_fields=["status", "decision_note", "decided_on", "updated_at"])
    return leave_request


def calendar_entries_for_year(year: int, month: int | None = None):
    """
    Matches useCompanyCalendar.ts's `entriesForYear` / `entriesForMonth`
    memos: a non-recurring entry only shows in the year it's dated for, but
    a `recurring_yearly` entry (e.g. a fixed public holiday) shows every
    year regardless of which year its stored `date` falls in.

    `month` is 0-indexed (0 = January), matching the frontend's use of
    JS `Date#getMonth()` — pass it through unchanged from query params.
    """
    qs = CalendarEntry.objects.filter(Q(date__year=year) | Q(recurring_yearly=True))
    if month is not None:
        qs = qs.filter(date__month=month + 1)
    return qs


def calendar_stats_for_year(year: int, working_weekdays: list[int], tenant=None) -> dict:
    """Matches useCompanyCalendar.ts's `stats` memo."""
    entries = calendar_entries_for_year(year)
    if tenant is not None:
        entries = entries.filter(tenant=tenant)
    return {
        "publicHolidays": entries.filter(type=CalendarEntry.EntryType.PUBLIC_HOLIDAY).count(),
        "optionalHolidays": entries.filter(type=CalendarEntry.EntryType.OPTIONAL_HOLIDAY).count(),
        "events": entries.filter(type=CalendarEntry.EntryType.COMPANY_EVENT).count(),
        "workingDaysPerWeek": len(working_weekdays),
    }
