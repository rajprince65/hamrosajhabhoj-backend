# src/attendance_system/attendance/services.py
"""
Business-logic layer for turning raw punches into the computed shapes the
frontend expects (status labels, hours worked, monthly summaries). Kept
separate from serializers.py so the same logic is reusable by other apps
(e.g. payroll in Phase 4/5) or management commands without importing DRF.
"""
import calendar
from datetime import datetime, timedelta

from django.utils import timezone

from attendance_system.common.conf import app_settings

from .models import DailyAttendanceFact


def format_time_label(dt):
    """
    '9:02 AM'-style label, matching the frontend's AttendanceSession.checkIn
    format. Built by hand (not via strftime's %-I) because the leading-zero
    -stripping strftime flags aren't portable across platforms.
    """
    if dt is None:
        return None
    local = timezone.localtime(dt)
    hour_12 = local.hour % 12 or 12
    return f"{hour_12}:{local.strftime('%M %p')}"


def format_date_label(d):
    """'Aug 29, 2026'-style label, matching frontend date-label fields."""
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def get_or_create_today_fact(employee):
    today = timezone.localdate()
    fact, _ = DailyAttendanceFact.objects.get_or_create(
        employee=employee,
        date=today,
        defaults={"day_type": DailyAttendanceFact.DayType.WORKED},
    )
    return fact


def is_persisted(fact):
    """
    Whether this fact has actually been saved to the DB. NOTE: `fact.pk is
    None` does NOT work for this — BaseModel's UUID primary key gets a
    value from `default=uuid.uuid4` the moment the instance is
    constructed, saved or not, so `.pk` is always truthy. `_state.adding`
    is the real signal Django uses internally to distinguish "in memory
    only" from "saved" instances.
    """
    return not fact._state.adding


def has_open_session(fact):
    if not is_persisted(fact):
        return False
    return fact.sessions.filter(check_out__isnull=True).exists()


def record_check_in(employee):
    """Returns (fact, session, error_message). error_message is None on success."""
    fact = get_or_create_today_fact(employee)
    if has_open_session(fact):
        return fact, None, "Already checked in."
    if fact.day_type != DailyAttendanceFact.DayType.WORKED:
        fact.day_type = DailyAttendanceFact.DayType.WORKED
        fact.save(update_fields=["day_type"])
    session = fact.sessions.create(check_in=timezone.now())
    return fact, session, None


def record_check_out(employee):
    """Returns (fact, session, error_message). error_message is None on success."""
    today = timezone.localdate()
    fact = get_or_create_today_fact(employee)
    open_session = fact.sessions.filter(check_out__isnull=True).order_by("-check_in").first()
    if open_session is None:
        # Check yesterday's fact in case of an overnight shift crossing midnight
        yesterday = today - timedelta(days=1)
        yesterday_fact = DailyAttendanceFact.objects.filter(employee=employee, date=yesterday).first()
        if yesterday_fact:
            open_session = yesterday_fact.sessions.filter(check_out__isnull=True).order_by("-check_in").first()
            if open_session is not None:
                fact = yesterday_fact

    if open_session is None:
        return fact, None, "No open session to check out of."
    open_session.check_out = timezone.now()
    open_session.save(update_fields=["check_out"])
    return fact, open_session, None


def compute_hours_worked(fact, *, count_open=True):
    """Decimal hours across all of a fact's sessions."""
    if not is_persisted(fact):
        return 0.0
    total = timedelta()
    now = timezone.now()
    for session in fact.sessions.all():
        end = session.check_out or (now if count_open else None)
        if end is None:
            continue
        total += end - session.check_in
    return round(total.total_seconds() / 3600, 2)


def get_schedules_for_date(employee, target_date) -> list:
    """
    Single schedule resolver (Item 1, 7, 21, 22).
    Returns the active WorkSchedule rows for `employee` on `target_date`.
    Filters by weekday (days_of_week or weekly_off_days).
    """
    if not hasattr(employee, "work_schedules"):
        sched = getattr(employee, "work_schedule", None)
        return [sched] if sched else []

    all_schedules = list(employee.work_schedules.all().order_by("shift_start"))
    if not all_schedules:
        return []

    target_weekday = target_date.strftime("%A").lower()
    matched = []
    for sched in all_schedules:
        active_days = sched.days_of_week if getattr(sched, "days_of_week", None) else None
        if active_days:
            if target_weekday in active_days:
                matched.append(sched)
        else:
            offs = getattr(sched, "weekly_off_days", None) or []
            if target_weekday not in offs:
                matched.append(sched)

    if matched:
        return matched

    # If day-specific configuration exists and this day has no active shifts (e.g. weekly off),
    # return empty list so it isn't treated as an absent work day.
    has_day_filter = any(bool(getattr(s, "days_of_week", None) or getattr(s, "weekly_off_days", None)) for s in all_schedules)
    if not has_day_filter:
        return all_schedules
    return []


def get_employee_schedule_for_date(employee, target_date):
    """Returns the primary schedule active on target_date, or default fallback."""
    schedules = get_schedules_for_date(employee, target_date)
    if schedules:
        for s in schedules:
            if getattr(s, "is_default", False):
                return s
        return schedules[0]
    if hasattr(employee, "work_schedules"):
        return employee.work_schedules.filter(is_default=True).first() or employee.work_schedules.first()
    return getattr(employee, "work_schedule", None)


def _find_schedule_for_check_in(employee, local_check_in):
    """
    Finds matching schedule from employee.work_schedules for local_check_in time.
    Uses get_schedules_for_date first (Item 22).
    """
    schedules = get_schedules_for_date(employee, local_check_in.date())
    if not schedules and hasattr(employee, "work_schedules"):
        schedules = list(employee.work_schedules.all().order_by("shift_start"))
    if not schedules:
        return getattr(employee, "work_schedule", None)

    check_in_min = local_check_in.hour * 60 + local_check_in.minute
    best = None
    for sched in schedules:
        start_min = sched.shift_start.hour * 60 + sched.shift_start.minute
        end_min = sched.shift_end.hour * 60 + sched.shift_end.minute
        if (start_min - 60) <= check_in_min <= end_min:
            if best is None:
                best = sched
            else:
                if abs(check_in_min - (sched.shift_start.hour * 60 + sched.shift_start.minute)) < abs(
                    check_in_min - (best.shift_start.hour * 60 + best.shift_start.minute)
                ):
                    best = sched
    if best is None:
        defaults = [s for s in schedules if getattr(s, "is_default", False)]
        best = defaults[0] if defaults else schedules[0]
    return best


def is_late(fact):
    """
    Checks if any check-in is later than its matching shift_start + grace period.
    When multiple shifts exist per day, each shift arrival is evaluated independently.
    """
    if not is_persisted(fact):
        return False
    sessions = fact.sessions.order_by("check_in")
    if not sessions.exists():
        return False

    grace = app_settings.DEFAULT_GRACE_PERIOD_MINUTES
    for session in sessions:
        if session.check_in is None:
            continue
        local_check_in = timezone.localtime(session.check_in)
        schedule = _find_schedule_for_check_in(fact.employee, local_check_in)
        if schedule is None:
            continue
        shift_start_dt = datetime.combine(local_check_in.date(), schedule.shift_start)
        if timezone.is_naive(shift_start_dt):
            shift_start_dt = timezone.make_aware(shift_start_dt, local_check_in.tzinfo)
        if local_check_in > shift_start_dt + timedelta(minutes=grace):
            return True
    return False


def compute_status(fact):
    """Maps a DailyAttendanceFact to the frontend's `AttendanceStatus`."""
    DayType = DailyAttendanceFact.DayType
    if fact.day_type in (DayType.PAID_LEAVE, DayType.UNPAID_LEAVE, DayType.HOLIDAY):
        return "on_leave"
    if fact.day_type == DayType.ABSENT:
        return "absent"
    # worked
    if has_open_session(fact):
        return "late" if is_late(fact) else "working"
    if is_persisted(fact) and fact.sessions.exists():
        return "late" if is_late(fact) else "done"
    return "absent"


def compute_log_status(fact):
    """Maps a DailyAttendanceFact to the frontend's `EmployeeAttendanceLogStatus`."""
    mapping = {
        DailyAttendanceFact.DayType.HOLIDAY: "holiday",
        DailyAttendanceFact.DayType.PAID_LEAVE: "paid_leave",
        DailyAttendanceFact.DayType.UNPAID_LEAVE: "unpaid_leave",
        DailyAttendanceFact.DayType.ABSENT: "absent",
    }
    if fact.day_type in mapping:
        return mapping[fact.day_type]
    if fact.day_type == DailyAttendanceFact.DayType.WORKED:
        if is_late(fact):
            return "late_arrival"
        return "present"
    return "absent"


def compute_month_summary(employee, year, month):
    """
    Matches the frontend's `MyAttendanceSummary` shape exactly. `halfDays`
    is hardcoded to 0 here — deriving a genuine half-day from lateness/
    early-leave belongs to the company salary policy engine (Phase 4), not
    to this raw-facts layer.
    """
    DayType = DailyAttendanceFact.DayType
    facts = DailyAttendanceFact.objects.filter(
        employee=employee, date__year=year, date__month=month
    ).prefetch_related("sessions")

    days_present = days_late = days_absent = days_on_leave = 0
    total_hours = 0.0

    for fact in facts:
        if fact.day_type == DayType.ABSENT:
            days_absent += 1
        elif fact.day_type in (DayType.PAID_LEAVE, DayType.UNPAID_LEAVE):
            days_on_leave += 1
        elif fact.day_type == DayType.HOLIDAY:
            continue
        elif fact.sessions.exists():
            days_present += 1
            if is_late(fact):
                days_late += 1
            total_hours += compute_hours_worked(fact, count_open=False)

    days_in_month = calendar.monthrange(year, month)[1]
    total_working_days = sum(
        1
        for day in range(1, days_in_month + 1)
        if datetime(year, month, day).weekday() != 5  # Saturday — matches DEFAULT_WORKING_DAYS_PER_MONTH's assumption
    )

    return {
        "month": datetime(year, month, 1).strftime("%B %Y"),
        "totalWorkingDays": total_working_days,
        "daysPresent": days_present,
        "daysLate": days_late,
        "daysAbsent": days_absent,
        "daysOnLeave": days_on_leave,
        "halfDays": 0,
        "totalHoursWorked": round(total_hours, 1),
    }