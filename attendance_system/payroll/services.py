# src/attendance_system/payroll/services.py
"""
Phase 4 policy engine — turns raw attendance (attendance.models
.DailyAttendanceFact/AttendanceSession) + an employee's pay config/policy
into a `SalaryBreakdown`.

Architecture — three layers:

  Layer 1 — Shift-level attendance (calculate_shift_attendance)
    Punches → match to one shift window → ShiftResult
    Each shift is calculated independently.  The gap between shifts is
    NOT counted as working or overtime time.

  Layer 2 — Daily aggregation (aggregate_shifts)
    ShiftResult × N → DailyAggregate
    The salary engine only ever sees this normalized daily total.

  Layer 3 — Salary policy (compute_salary_breakdown_with_policy)
    DailyAggregate → DailyPolicyOutcome → SalaryBreakdown
    Completely unaware of how many shifts contributed to the aggregate.

Money math uses `Decimal` throughout (not float) since this produces
figures that end up on real payslips.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, List, Optional, Sequence

from django.utils import timezone as django_timezone

from attendance_system.attendance.models import AttendanceSession, DailyAttendanceFact
from attendance_system.employees.models import WorkSchedule
from attendance_system.payroll import nepal_payroll_policy as law
from attendance_system.payroll.models import ContributionScheme, SalaryConfig, SalaryType

TWO_PLACES = Decimal("0.01")
PAYROLL_BASIS_DAYS = Decimal("30")


def _q(value: Decimal) -> Decimal:
    """Round money/hour figures to 2 decimal places, half-up."""
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


# --------------------------------------------------------------------- #
# Session/time helpers                                                   #
# --------------------------------------------------------------------- #

def _local_dt(dt) -> datetime:
    """Return `dt` localised to the project timezone."""
    return django_timezone.localtime(dt)


def _merge_intervals_minutes(intervals: List[tuple]) -> int:
    """
    Merges a list of (start_dt, end_dt) tuples and returns the total
    minutes covered — i.e. the union, not the sum. This is what makes
    overlapping late/personal-leave/early-leave windows count once
    instead of stacking (item 13 of the multi-shift review): a 09:00-10:00
    late arrival overlapping a 09:30-11:30 personal leave should deduct
    09:00-11:30 = 150 minutes, not 60+120=180.
    """
    spans = [(s, e) for s, e in intervals if e > s]
    if not spans:
        return 0
    spans.sort(key=lambda pair: pair[0])
    merged = [spans[0]]
    for start, end in spans[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    total_seconds = sum((e - s).total_seconds() for s, e in merged)
    return int(total_seconds // 60)


def _round_down_to_half_hour(minutes: int) -> Decimal:
    """Convert minutes to payable hours, flooring to 30-minute blocks.

    A remainder below 30 minutes does not affect pay; a remainder of at
    least 30 minutes is paid as half an hour.  For example, 89 minutes is
    1.0 payable hour and 90 minutes is 1.5 payable hours.
    """
    return Decimal(max(0, minutes) // 30) / Decimal("2")


# --------------------------------------------------------------------- #
# Layer 1 — Shift-level helpers                                         #
# --------------------------------------------------------------------- #

def _resolve_shift_window(schedule: WorkSchedule, anchor_date: date):
    """
    Returns (shift_start_dt, shift_end_dt) as timezone-aware datetimes.

    For overnight shifts (crosses_midnight=True, e.g. 22:00→06:00) the
    end is placed on anchor_date+1 so arithmetic stays correct across
    midnight.  For normal same-day shifts both datetimes share
    anchor_date.
    """
    start_dt = django_timezone.make_aware(
        datetime.combine(anchor_date, schedule.shift_start)
    )
    if schedule.crosses_midnight:
        end_dt = django_timezone.make_aware(
            datetime.combine(anchor_date + timedelta(days=1), schedule.shift_end)
        )
    else:
        end_dt = django_timezone.make_aware(
            datetime.combine(anchor_date, schedule.shift_end)
        )
    return start_dt, end_dt


def _match_sessions_to_shift(
    schedule: WorkSchedule,
    sessions: Sequence[AttendanceSession],
    anchor_date: date,
    grace_minutes: int = 60,
) -> List[AttendanceSession]:
    """
    Returns the subset of `sessions` whose check-in falls within this
    shift's window (shift_start − grace_minutes … shift_end).

    The `grace_minutes` here is a wide matching window (default 60 min)
    used only for punch-to-shift assignment, not for lateness scoring.
    The actual grace period for lateness is taken from the salary policy.
    """
    start_dt, end_dt = _resolve_shift_window(schedule, anchor_date)
    window_open = start_dt - timedelta(minutes=grace_minutes)

    matched = []
    for session in sessions:
        if session.check_in is None:
            continue
        local_in = _local_dt(session.check_in)
        # Use the aware datetimes for comparison (avoids tz issues)
        if window_open <= local_in <= end_dt:
            matched.append(session)
    return matched


# --------------------------------------------------------------------- #
# Personal leave — actual time intervals (item 4)                       #
# --------------------------------------------------------------------- #

def get_personal_leave_intervals_for_shift(employee_id, anchor_date, start_dt, end_dt):
    """
    Returns the list of (start, end) datetime tuples — clamped to
    [start_dt, end_dt] — for this employee's APPROVED PersonalLeaveInterval
    rows overlapping this shift window. Imported lazily (leave app may not
    be installed in every host project, matching the existing pattern used
    for CalendarEntry/festival allowance below).
    """
    try:
        from attendance_system.leave.models import LeaveRequestStatus, PersonalLeaveInterval
    except Exception:
        return []

    intervals = PersonalLeaveInterval.objects.filter(
        employee_id=employee_id,
        status=LeaveRequestStatus.APPROVED,
        start_datetime__lt=end_dt,
        end_datetime__gt=start_dt,
    )
    clamped = []
    for interval in intervals:
        s = max(_local_dt(interval.start_datetime), start_dt)
        e = min(_local_dt(interval.end_datetime), end_dt)
        if e > s:
            clamped.append((s, e))
    return clamped


# --------------------------------------------------------------------- #
# Layer 1 — ShiftResult dataclass + calculator                          #
# --------------------------------------------------------------------- #

@dataclass
class ShiftResult:
    """
    The complete attendance outcome for a single shift.

    All minute values are non-negative integers.  Regular minutes =
    worked_minutes minus overtime; it can be less than scheduled_minutes
    when the employee left early.
    """
    # Which schedule produced this result
    schedule_id: object  # WorkSchedule pk (any hashable)
    shift_name: str

    # Schedule (as planned) — payable minutes, i.e. duration minus break.
    scheduled_minutes: int

    # PRESENT: at least one session matched this shift.
    # ABSENT: no punches matched this shift at all — the employee was
    #   never here, which is a different thing from leaving early.
    status: str = "present"

    # What actually happened
    actual_check_in: Optional[datetime] = None   # local-aware dt of first matched punch
    actual_check_out: Optional[datetime] = None  # local-aware dt of last matched punch

    worked_minutes: int = 0        # sum of closed sessions within this shift, net of break
    late_minutes: int = 0          # arrival after shift_start (after grace)
    early_leave_minutes: int = 0   # departure before shift_end (0 when ABSENT — see status)
    personal_leave_minutes: int = 0  # personal-leave time overlapping this shift
    absent_minutes: int = 0        # scheduled minutes never worked because the shift was skipped entirely

    regular_minutes: int = 0      # worked_minutes − overtime_minutes
    overtime_minutes: int = 0     # time worked outside this shift's window, across all sessions

    # Deduction minutes actually owed for daily salary, after merging
    # overlapping late/personal-leave/early-leave windows (item 13). Do
    # NOT sum late_minutes+early_leave_minutes+personal_leave_minutes
    # yourself — those three can overlap in time.
    deduction_minutes: int = 0


def calculate_shift_attendance(
    schedule: WorkSchedule,
    sessions: Sequence[AttendanceSession],
    anchor_date: date,
    policy: dict,
    personal_leave_total_minutes: int = 0,
    total_scheduled_minutes_for_day: int = 0,
    employee_id=None,
) -> ShiftResult:
    """
    Layer 1: calculates attendance for ONE shift window.

    Args:
        schedule: The WorkSchedule being evaluated.
        sessions: ONLY the sessions already matched to this shift
                  (use _match_sessions_to_shift before calling this).
        anchor_date: The calendar date on which the shift begins.
        policy: The employee's effective salary policy dict.
        personal_leave_total_minutes: Day-level personal-leave minutes
            stored on DailyAttendanceFact. Used ONLY as a fallback when the
            employee has no PersonalLeaveInterval rows for this date —
            distributed proportionally across shifts, exactly as before.
        total_scheduled_minutes_for_day: Sum of scheduled minutes across
            ALL shifts for the day (used for the proportional-fallback
            personal-leave distribution above).
        employee_id: Needed to look up PersonalLeaveInterval rows. Optional
            only for backward compatibility with direct callers/tests that
            don't care about interval-based personal leave.

    Returns:
        ShiftResult with all per-shift metrics filled.
    """
    start_dt, end_dt = _resolve_shift_window(schedule, anchor_date)
    scheduled_minutes = schedule.payable_minutes if hasattr(schedule, "payable_minutes") else int(
        (end_dt - start_dt).total_seconds() // 60
    )
    break_minutes = getattr(schedule, "break_minutes", 0)

    grace = policy["grace_period_minutes"]

    if not sessions:
        # No punches for this shift at all — the employee was ABSENT from
        # this shift, which is not the same thing as leaving early
        # (item 11): don't report early_leave_minutes for a shift nobody
        # showed up to.
        return ShiftResult(
            schedule_id=schedule.pk,
            shift_name=schedule.shift_name or "Default",
            scheduled_minutes=scheduled_minutes,
            status="absent",
            actual_check_in=None,
            actual_check_out=None,
            worked_minutes=0,
            late_minutes=0,
            early_leave_minutes=0,
            personal_leave_minutes=0,
            absent_minutes=scheduled_minutes,
            regular_minutes=0,
            overtime_minutes=0,
            deduction_minutes=0,
        )

    # --- Worked minutes: sum all closed sessions within the shift window,
    # net of the shift's unpaid break (item 5) -------------------------
    raw_worked_minutes = 0
    for session in sessions:
        if session.check_out is None:
            continue
        s_in = _local_dt(session.check_in)
        s_out = _local_dt(session.check_out)
        clamped_in = max(s_in, start_dt)
        clamped_out = min(s_out, end_dt)
        if clamped_out > clamped_in:
            raw_worked_minutes += int((clamped_out - clamped_in).total_seconds() // 60)
    worked_minutes = max(0, raw_worked_minutes - break_minutes)

    # --- Overtime: minutes actually worked OUTSIDE this shift's window,
    # summed across every session — not just "last checkout minus shift
    # end" (item 14), which over-counts when there's a gap between the
    # last in-window session and a later one (e.g. shift 09-13, punches
    # 09-13 and 14-16: only 14-16 is overtime, not 13-16).
    overtime_minutes = 0
    sorted_sessions = sorted(sessions, key=lambda s: s.check_in)
    for session in sorted_sessions:
        if session.check_out is None:
            continue
        s_in = _local_dt(session.check_in)
        s_out = _local_dt(session.check_out)
        if s_out > end_dt:
            ot_start = max(s_in, end_dt)
            if s_out > ot_start:
                overtime_minutes += int((s_out - ot_start).total_seconds() // 60)

    # --- Lateness -------------------------------------------------------
    first_session = sorted_sessions[0]
    first_in_local = _local_dt(first_session.check_in)
    actual_check_in = first_in_local

    raw_late = int((first_in_local - start_dt).total_seconds() // 60)
    late_minutes = max(0, raw_late) if raw_late > grace else 0
    late_interval = (start_dt, min(start_dt + timedelta(minutes=late_minutes), end_dt)) if late_minutes else None

    # --- Early leave ----------------------------------------------------
    # Only meaningful when the last session ends before shift_end.
    last_session = sorted_sessions[-1]
    actual_check_out: Optional[datetime] = None
    early_leave_minutes = 0
    early_interval = None
    if last_session.check_out is not None:
        last_out_local = _local_dt(last_session.check_out)
        actual_check_out = last_out_local
        early = int((end_dt - min(last_out_local, end_dt)).total_seconds() // 60)
        early_leave_minutes = max(0, early)
        if early_leave_minutes:
            early_interval = (max(end_dt - timedelta(minutes=early_leave_minutes), start_dt), end_dt)

    # --- Personal leave ---------------------------------------------------
    # Prefer actual PersonalLeaveInterval rows, intersected with this
    # shift's window, over the old day-level-minutes proportional guess
    # (item 4). Only fall back to the proportional split when the
    # employee has no interval rows recorded for this date at all, so
    # existing integrations that only ever set personal_leave_minutes
    # keep working unchanged.
    personal_leave_intervals = []
    if employee_id is not None:
        personal_leave_intervals = get_personal_leave_intervals_for_shift(
            employee_id, anchor_date, start_dt, end_dt
        )

    if personal_leave_intervals:
        shift_personal_leave = _merge_intervals_minutes(personal_leave_intervals)
    elif total_scheduled_minutes_for_day > 0 and personal_leave_total_minutes > 0:
        proportion = Decimal(scheduled_minutes) / Decimal(total_scheduled_minutes_for_day)
        shift_personal_leave = int(
            (Decimal(personal_leave_total_minutes) * proportion).to_integral_value()
        )
        personal_leave_intervals = []  # no real intervals to merge against — used as a flat minute count below
    else:
        shift_personal_leave = 0

    # A closed check-out followed by a later check-in inside the same shift
    # is unpaid time. Treat the gap as a deduction even though it is neither
    # a late arrival nor an early departure.
    worked_intervals = []
    for session in sorted_sessions:
        if session.check_out is None:
            continue
        interval_start = max(_local_dt(session.check_in), start_dt)
        interval_end = min(_local_dt(session.check_out), end_dt)
        if interval_end > interval_start:
            worked_intervals.append((interval_start, interval_end))

    internal_gap_intervals = []
    if worked_intervals:
        worked_intervals.sort(key=lambda pair: pair[0])
        merged_worked = [worked_intervals[0]]
        for interval_start, interval_end in worked_intervals[1:]:
            last_start, last_end = merged_worked[-1]
            if interval_start <= last_end:
                merged_worked[-1] = (last_start, max(last_end, interval_end))
            else:
                internal_gap_intervals.append((last_end, interval_start))
                merged_worked.append((interval_start, interval_end))

    # --- Merge overlapping deduction windows (item 13) -------------------
    # Only include a category if the policy actually wants it deducted as
    # hours — 'late_deduction'=='half_day' is handled at the day level via
    # day_credit instead, and 'ignore' modes should contribute 0, not just
    # get merged away silently.
    deduction_intervals = list(internal_gap_intervals)
    if policy.get("personal_leave") == "deduct_hours":
        deduction_intervals.extend(personal_leave_intervals)
    if late_interval and policy.get("late_deduction") == "hours":
        deduction_intervals.append(late_interval)
    if early_interval and policy.get("early_leave") == "deduct_hours":
        deduction_intervals.append(early_interval)
    if deduction_intervals:
        deduction_minutes = _merge_intervals_minutes(deduction_intervals)
    else:
        deduction_minutes = 0
    # Proportional-fallback personal leave isn't a real interval, so it
    # can't be merged geometrically — just add it on top (best-effort,
    # matches the old behaviour for integrations without interval data).
    if (
        not personal_leave_intervals
        and shift_personal_leave
        and policy.get("personal_leave") == "deduct_hours"
    ):
        deduction_minutes += shift_personal_leave

    regular_minutes = max(0, worked_minutes - overtime_minutes)

    return ShiftResult(
        schedule_id=schedule.pk,
        shift_name=schedule.shift_name or "Default",
        scheduled_minutes=scheduled_minutes,
        status="present",
        actual_check_in=actual_check_in,
        actual_check_out=actual_check_out,
        worked_minutes=worked_minutes,
        late_minutes=late_minutes,
        early_leave_minutes=early_leave_minutes,
        personal_leave_minutes=shift_personal_leave,
        absent_minutes=0,
        regular_minutes=regular_minutes,
        overtime_minutes=overtime_minutes,
        deduction_minutes=deduction_minutes,
    )


# --------------------------------------------------------------------- #
# Layer 2 — Daily aggregation                                           #
# --------------------------------------------------------------------- #

@dataclass
class DailyAggregate:
    """
    Summed result across all shifts for one employee on one calendar day.
    The salary policy layer consumes this — it never needs to know how
    many shifts contributed.
    """
    scheduled_minutes: int = 0
    worked_minutes: int = 0
    regular_minutes: int = 0
    overtime_minutes: int = 0
    late_minutes: int = 0
    early_leave_minutes: int = 0
    personal_leave_minutes: int = 0
    absent_minutes: int = 0
    deduction_minutes: int = 0
    shift_results: List[ShiftResult] = field(default_factory=list)


def aggregate_shifts(shift_results: Sequence[ShiftResult]) -> DailyAggregate:
    """
    Layer 2: sums ShiftResult objects into a single DailyAggregate.
    """
    agg = DailyAggregate(shift_results=list(shift_results))
    for r in shift_results:
        agg.scheduled_minutes += r.scheduled_minutes
        agg.worked_minutes += r.worked_minutes
        agg.regular_minutes += r.regular_minutes
        agg.overtime_minutes += r.overtime_minutes
        agg.late_minutes += r.late_minutes
        agg.early_leave_minutes += r.early_leave_minutes
        agg.personal_leave_minutes += r.personal_leave_minutes
        agg.absent_minutes += r.absent_minutes
        agg.deduction_minutes += r.deduction_minutes
    return agg


# --------------------------------------------------------------------- #
# Daily outcome (per-day policy application)                            #
# --------------------------------------------------------------------- #

@dataclass
class DailyPolicyOutcome:
    day_type: str
    worked_minutes: int = 0
    late_minutes: int = 0
    early_leave_minutes: int = 0
    personal_leave_minutes: int = 0
    # Hours to deduct from pay at the hourly rate — populated for
    # daily salary types.
    deduction_hours: Decimal = field(default_factory=lambda: Decimal("0"))
    # Day credit toward the day-count buckets: 1 = full day, 0.5 = half
    # day, 0 = not payable as a day (unpaid leave/absent).
    day_credit: Decimal = field(default_factory=lambda: Decimal("0"))
    # True when the late policy is treating this worked day as a half
    # day (late_deduction == 'half_day').
    counted_as_half_day: bool = False
    # Expose the daily aggregate for callers that need raw shift details
    daily_aggregate: Optional[DailyAggregate] = None


def derive_daily_outcome(
    fact: DailyAttendanceFact, policy: dict, schedule: "WorkSchedule"
) -> DailyPolicyOutcome:
    """
    Layer 2→3 bridge: applies the effective salary policy to one day's
    raw attendance fact.

    Shifts are resolved via attendance.services.get_schedules_for_date —
    the single schedule resolver (item 7/22) — rather than blindly using
    every WorkSchedule row the employee has ever had. Each shift is
    calculated independently via calculate_shift_attendance(), then the
    results are aggregated. The `schedule` argument is only used as the
    last-resort fallback when the resolver finds nothing at all.
    """
    if fact.day_type != DailyAttendanceFact.DayType.WORKED:
        day_credit = Decimal("1") if fact.day_type in (
            DailyAttendanceFact.DayType.HOLIDAY,
            DailyAttendanceFact.DayType.PAID_LEAVE,
        ) else Decimal("0")
        return DailyPolicyOutcome(day_type=fact.day_type, day_credit=day_credit)

    sessions = list(fact.sessions.all().order_by("check_in"))

    # THE schedule resolver (item 1/7/22): shifts actually assigned to
    # this calendar date, not just "every WorkSchedule row this employee
    # has ever had".
    from attendance_system.attendance.services import get_schedules_for_date

    all_schedules: List[WorkSchedule] = get_schedules_for_date(fact.employee, fact.date)
    if not all_schedules:
        all_schedules = [schedule] if schedule else []

    anchor_date = fact.date
    personal_leave_total = max(0, fact.personal_leave_minutes)

    # Total scheduled (payable) minutes across ALL shifts (used for the
    # proportional personal-leave fallback inside calculate_shift_attendance).
    total_scheduled_minutes = 0
    for sched in all_schedules:
        total_scheduled_minutes += sched.payable_minutes

    # --- Layer 1: process each shift independently ----------------------
    # Each session is assigned to at most one shift (the first shift whose
    # window covers the check-in time).  Sessions that don't match any
    # shift window are simply ignored.
    unassigned = list(sessions)
    shift_results: List[ShiftResult] = []

    for sched in all_schedules:
        matched = _match_sessions_to_shift(sched, unassigned, anchor_date)
        # Remove matched sessions so they can't be double-counted in a
        # later shift (shouldn't happen in normal use, but defensive).
        matched_ids = {id(s) for s in matched}
        unassigned = [s for s in unassigned if id(s) not in matched_ids]

        result = calculate_shift_attendance(
            schedule=sched,
            sessions=matched,
            anchor_date=anchor_date,
            policy=policy,
            personal_leave_total_minutes=personal_leave_total,
            total_scheduled_minutes_for_day=total_scheduled_minutes,
            employee_id=fact.employee_id,
        )
        shift_results.append(result)

    # --- Layer 2: aggregate all shift results ---------------------------
    agg = aggregate_shifts(shift_results)

    # --- Layer 3: apply salary policy rules to the aggregate ------------
    deduction_hours = Decimal("0")
    counted_as_half_day = False
    day_credit = Decimal("1")

    # If the day has an open session (employee checked in, no check-out yet)
    # or no minutes were worked at all, the day is in progress.
    # Salary must NOT be added during check-in; day credit is 0 until checkout!
    has_open_session = any(s.check_out is None for s in sessions)
    if has_open_session or agg.worked_minutes == 0:
        day_credit = Decimal("0")
        counted_as_half_day = False
    else:
        if agg.late_minutes > 0 and policy["late_deduction"] == "half_day":
            counted_as_half_day = True
            day_credit = Decimal("0.5")

        # Minimum attendance qualification (item 12): below the configured
        # ratio of scheduled minutes actually worked, a day can't be a
        # full day (or even a half day) no matter how briefly the
        # employee clocked in. Disabled (ratio 0, the default) means
        # this block never downgrades anything — identical to the old
        # "any worked_minutes > 0 = full day" behaviour.
        full_ratio = Decimal(str(policy.get("min_worked_ratio_for_full_day") or 0))
        half_ratio = Decimal(str(policy.get("min_worked_ratio_for_half_day") or 0))
        if agg.scheduled_minutes > 0 and not counted_as_half_day:
            worked_ratio = Decimal(agg.worked_minutes) / Decimal(agg.scheduled_minutes)
            if full_ratio > 0 and worked_ratio < full_ratio:
                if half_ratio > 0 and worked_ratio >= half_ratio:
                    counted_as_half_day = True
                    day_credit = Decimal("0.5")
                elif half_ratio > 0:
                    day_credit = Decimal("0")
                # half_ratio disabled (0): fall through, still a full day —
                # only the full-day threshold is configured.

        # Daily salary's hourly deduction: the merged, non-overlapping
        # (item 13) deduction minutes already computed per-shift, which
        # already respects each category's ignore/deduct_hours/half_day
        # policy setting (see calculate_shift_attendance).
        deduction_hours = _round_down_to_half_hour(agg.deduction_minutes)

    if policy["salary_type"] == "hourly":
        # PER_HOUR pay is actual worked minutes × rate — worked_minutes
        # already nets out lateness, early leave, and any personal leave
        # taken away from the clock (they simply weren't clocked in for
        # that time). Deducting late/early/personal hours again on top
        # would double-count the same missing time (item 3). Hourly pay
        # never applies deduction_hours; overtime is still added on top
        # via the aggregate's overtime_minutes, same as any other policy.
        deduction_hours = Decimal("0")

    return DailyPolicyOutcome(
        day_type=DailyAttendanceFact.DayType.WORKED,
        worked_minutes=agg.worked_minutes,
        late_minutes=agg.late_minutes,
        early_leave_minutes=agg.early_leave_minutes,
        personal_leave_minutes=agg.personal_leave_minutes,
        deduction_hours=deduction_hours,
        day_credit=day_credit,
        counted_as_half_day=counted_as_half_day,
        daily_aggregate=agg,
    )



# --------------------------------------------------------------------- #
# Pay-period summary                                                     #
# --------------------------------------------------------------------- #

@dataclass
class PolicyDerivedPeriod:
    summary: dict
    total_deduction_hours: Decimal
    total_worked_minutes: int


def derive_pay_period_summary(
    facts: Iterable[DailyAttendanceFact],
    policy: dict,
    schedule: WorkSchedule,
) -> PolicyDerivedPeriod:
    """
    Walks a period's raw daily facts through the policy and folds them
    into a `PayPeriodAttendanceSummary`-shaped dict.

    Each day's shifts are resolved inside derive_daily_outcome via the
    schedule resolver, so days with different shifts are handled correctly.

    Overtime is capped PER ACTUAL CALENDAR WEEK (ISO week, item 20) rather
    than the old `payable_days / 6` approximation, which didn't line up
    real weeks at all for periods that don't start on a week boundary.
    """
    full_days_worked = 0
    half_days = 0
    paid_holidays = 0
    paid_leave_days = 0
    unpaid_leave_days = 0
    total_deduction_hours = Decimal("0")
    total_worked_minutes = 0

    daily_cap_minutes = law.OvertimeRules.MAX_HOURS_PER_DAY * 60
    weekly_cap_minutes = law.OvertimeRules.MAX_HOURS_PER_WEEK * 60
    overtime_minutes_logged = 0
    # ISO (year, week) -> minutes of day-capped overtime accrued so far.
    weekly_overtime_minutes: dict = {}

    for fact in facts:
        outcome = derive_daily_outcome(fact, policy, schedule)
        total_deduction_hours += outcome.deduction_hours
        total_worked_minutes += outcome.worked_minutes

        if fact.day_type == DailyAttendanceFact.DayType.HOLIDAY:
            paid_holidays += 1
        elif fact.day_type == DailyAttendanceFact.DayType.PAID_LEAVE:
            paid_leave_days += 1
        elif fact.day_type == DailyAttendanceFact.DayType.UNPAID_LEAVE:
            unpaid_leave_days += 1
        elif fact.day_type == DailyAttendanceFact.DayType.ABSENT:
            pass  # Not payable, not counted in any bucket.
        elif fact.day_type == DailyAttendanceFact.DayType.WORKED:
            if outcome.counted_as_half_day:
                half_days += 1
            elif outcome.day_credit >= Decimal("1"):
                full_days_worked += 1
            elif outcome.day_credit >= Decimal("0.5"):
                half_days += 1
            # If day_credit is 0 (open session / checked in without checkout / 0 worked minutes),
            # neither full_days_worked nor half_days is incremented.
            if outcome.daily_aggregate is not None:
                day_overtime = outcome.daily_aggregate.overtime_minutes
                overtime_minutes_logged += day_overtime
                day_overtime_capped = min(day_overtime, daily_cap_minutes)
                week_key = fact.date.isocalendar()[:2]  # (iso_year, iso_week)
                weekly_overtime_minutes[week_key] = (
                    weekly_overtime_minutes.get(week_key, 0) + day_overtime_capped
                )

    overtime_minutes_payable = sum(
        min(minutes, weekly_cap_minutes) for minutes in weekly_overtime_minutes.values()
    )

    summary = {
        "full_days_worked": Decimal(full_days_worked),
        "half_days": half_days,
        "paid_holidays": paid_holidays,
        "paid_leave_days": paid_leave_days,
        "unpaid_leave_days": unpaid_leave_days,
        # Salary time is paid in completed 30-minute blocks. Legal caps are
        # applied to the raw minutes above, before this payroll rounding.
        "overtime_hours": _round_down_to_half_hour(overtime_minutes_payable),
        "overtime_hours_logged": _round_down_to_half_hour(overtime_minutes_logged),
    }
    return PolicyDerivedPeriod(
        summary=summary,
        total_deduction_hours=_q(total_deduction_hours),
        total_worked_minutes=total_worked_minutes,
    )


# --------------------------------------------------------------------- #
# Salary pipeline                                                        #
#                                                                        #
#   facts ──► derive_pay_period_summary ──► rates ──► pay engine ──►     #
#   overtime ──► statutory layer ──► ONE breakdown dict                  #
#                                                                        #
# Every function below does exactly one step and returns plain values,   #
# so any number on a payslip can be traced back to a single line here.   #
# --------------------------------------------------------------------- #

ZERO = Decimal("0")


@dataclass(frozen=True)
class PayRates:
    """
    The four rates the pipeline uses. Each is rounded ONCE to 2 decimals
    and every pay line is then `quantity × rate` using these same rounded
    values, so the label shown on screen always equals the amount.
    """
    per_day: Decimal          # (basic + dearness) / 30                -> daily pay, paid holidays/leave
    regular_hourly: Decimal   # (basic + dearness) / (30 × hrs/day)    -> hourly pay and daily-policy deductions
    basic_hourly: Decimal     # basic / (30 × hrs/day)                 -> overtime pay basis
    overtime: Decimal         # basic_hourly × overtime multiplier     -> overtime pay


def compute_pay_rates(config: SalaryConfig, hours_per_day: Decimal) -> PayRates:
    """Step 1 — turn the salary config into explicit rates (30-day basis)."""
    gross_monthly = config.basic_salary + config.dearness_allowance
    hours_in_period = PAYROLL_BASIS_DAYS * hours_per_day
    if hours_in_period > 0:
        regular_hourly = gross_monthly / hours_in_period
        basic_hourly = config.basic_salary / hours_in_period
    else:
        regular_hourly = basic_hourly = ZERO
    return PayRates(
        per_day=_q(gross_monthly / PAYROLL_BASIS_DAYS),
        regular_hourly=_q(regular_hourly),
        basic_hourly=_q(basic_hourly),
        overtime=_q(basic_hourly * config.overtime_multiplier),
    )


def total_hours_per_day(schedule: Optional[WorkSchedule], all_schedules: Optional[Sequence[WorkSchedule]]) -> Decimal:
    """Scheduled hours per day, summed across all shifts (8 when nothing is set)."""
    if all_schedules:
        return sum((_dec(ws.hours_per_day) for ws in all_schedules), ZERO)
    return max(_dec(getattr(schedule, "hours_per_day", Decimal("8.0"))), ZERO)


@dataclass(frozen=True)
class BasePay:
    """Result of a pay engine: what was earned before overtime/deductions."""
    regular_pay: Decimal            # pay for time actually worked
    paid_days_pay: Decimal          # paid holidays + paid leave, at the daily rate
    payable_days: Decimal           # worked + paid days (hourly: hours ÷ hrs/day, for statutory proration)
    payable_hours: Optional[Decimal]  # hourly employees only


def _daily_engine(summary: dict, rates: PayRates) -> BasePay:
    """
    Step 2a — DAILY / DAILY+HOURLY employees:
        pay = payable days × daily rate   (capped at the 30-day basis)
    """
    paid_days = _dec(summary["paid_holidays"]) + _dec(summary["paid_leave_days"])
    worked_days = _dec(summary["full_days_worked"]) + _dec(summary["half_days"]) * Decimal("0.5")
    payable_days = min(worked_days + paid_days, PAYROLL_BASIS_DAYS)
    paid_days_used = min(paid_days, payable_days)
    return BasePay(
        regular_pay=rates.per_day * (payable_days - paid_days_used),
        paid_days_pay=rates.per_day * paid_days_used,
        payable_days=payable_days,
        payable_hours=None,
    )


def _hourly_engine(summary: dict, worked_minutes: int, rates: PayRates, hours_per_day: Decimal) -> BasePay:
    """
    Step 2b — HOURLY employees:
        pay = payable hours × regular hourly rate
    Payable hours are the worked minutes floored to 30-minute blocks. Late /
    early / personal-leave time is already missing from worked minutes, so
    nothing is deducted again. Holidays and paid leave are still paid as
    whole days, and total pay stays within one month's salary.
    """
    paid_days = min(_dec(summary["paid_holidays"]) + _dec(summary["paid_leave_days"]), PAYROLL_BASIS_DAYS)
    max_hours = (PAYROLL_BASIS_DAYS - paid_days) * hours_per_day
    payable_hours = min(_round_down_to_half_hour(worked_minutes), max_hours)
    worked_days_equivalent = payable_hours / hours_per_day if hours_per_day > 0 else ZERO
    return BasePay(
        regular_pay=payable_hours * rates.regular_hourly,
        paid_days_pay=paid_days * rates.per_day,
        payable_days=paid_days + worked_days_equivalent,
        payable_hours=payable_hours,
    )


def _statutory_layer(config: SalaryConfig, payable_days: Decimal) -> tuple:
    """
    Step 4 — SSF / PF on the prorated basic salary.
    Returns (employee_share, employer_share).
    """
    base = config.basic_salary * (payable_days / PAYROLL_BASIS_DAYS)
    if config.contribution_scheme == ContributionScheme.SSF:
        scheme = law.SSFRates
    elif config.contribution_scheme == ContributionScheme.PF:
        scheme = law.PFRates
    else:
        return ZERO, ZERO
    return base * Decimal(str(scheme.EMPLOYEE)), base * Decimal(str(scheme.EMPLOYER))


def compute_salary_breakdown_with_policy(
    config: SalaryConfig,
    schedule: WorkSchedule,
    policy: dict,
    facts: Iterable[DailyAttendanceFact],
    period_start: "date | None" = None,
    period_end: "date | None" = None,
    all_schedules: "Optional[List[WorkSchedule]]" = None,
) -> dict:
    """
    The single entry point: raw daily attendance + salary config + policy
    → one fully-explicit salary breakdown. Nothing is stored; callers
    (ledger, API, UI) read this dict and never recompute.

    `all_schedules` lets multi-shift employees use the SUM of their shifts'
    hours per day as the hourly-rate divisor.
    """
    # Attendance outside the employment period is never payable.
    facts = list(facts)
    employment_start, employment_end = employment_period(config.employee, period_start, period_end)
    if period_start is not None and period_end is not None:
        if employment_start is None or employment_end is None:
            facts = []
        else:
            facts = [f for f in facts if employment_start <= f.date <= employment_end]

    salary_type = policy["salary_type"]
    hours_per_day = total_hours_per_day(schedule, all_schedules)

    # Attendance → period totals (days, worked minutes, overtime, deduction hours)
    period = derive_pay_period_summary(facts, policy, schedule)
    summary = period.summary

    # Rates → pay engine (hourly OR daily)
    rates = compute_pay_rates(config, hours_per_day)
    if salary_type == SalaryType.HOURLY:
        base = _hourly_engine(summary, period.total_worked_minutes, rates, hours_per_day)
        deduction_hours = ZERO  # unworked time is already excluded from payable hours
    else:
        base = _daily_engine(summary, rates)
        deduction_hours = period.total_deduction_hours
    base_pay = base.regular_pay + base.paid_days_pay

    # Overtime (same rule for every salary type)
    overtime_hours_logged = _dec(summary["overtime_hours_logged"])
    overtime_hours_capped = _dec(summary["overtime_hours"])
    if config.overtime_enabled:
        overtime_hours_payable = overtime_hours_capped
        overtime_hours_over_cap = max(overtime_hours_logged - overtime_hours_capped, ZERO)
    else:
        overtime_hours_payable = overtime_hours_over_cap = ZERO
    overtime_pay = overtime_hours_payable * rates.overtime

    # Totals
    gross_salary = base_pay + overtime_pay
    # Daily salary is based on basic + dearness, so an unworked hour must
    # use that same hourly equivalent. Using basic_hourly here under-deducts
    # whenever dearness allowance is configured (e.g. NPR 1,040/day ÷ 8 = 130).
    deduction_amount = deduction_hours * rates.regular_hourly
    employee_contribution, employer_contribution = _statutory_layer(config, base.payable_days)
    net_salary = max(ZERO, gross_salary - deduction_amount - employee_contribution)

    gross_monthly = config.basic_salary + config.dearness_allowance
    minimum_wage_shortfall = max(Decimal(law.NepalMinimumWage.total()) - gross_monthly, ZERO)

    employment_days = (
        (employment_end - employment_start).days + 1
        if employment_start is not None and employment_end is not None
        else None
    )

    return {
        # --- which engine produced this ---
        "salary_type": salary_type,
        # --- attendance counts ---
        "full_days_worked": _q(_dec(summary["full_days_worked"])),
        "half_days": summary["half_days"],
        "half_days_equivalent": _q(_dec(summary["half_days"]) * Decimal("0.5")),
        "paid_holidays": summary["paid_holidays"],
        "paid_leave": summary["paid_leave_days"],
        "unpaid_leave_excluded": summary["unpaid_leave_days"],
        "payable_days": _q(base.payable_days),
        "payable_hours": _q(base.payable_hours) if base.payable_hours is not None else None,
        "total_payable_hours": _q((base.payable_hours or ZERO) + overtime_hours_payable) if base.payable_hours is not None else None,
        "salary_basis_days": int(PAYROLL_BASIS_DAYS),
        # --- rates ---
        "per_day_rate": rates.per_day,
        "regular_hourly_rate": rates.regular_hourly,
        "hourly_rate": rates.basic_hourly,
        "overtime_rate": rates.overtime,
        # --- earnings ---
        "regular_pay": _q(base.regular_pay),
        "paid_days_pay": _q(base.paid_days_pay),
        "base_pay": _q(base_pay),
        "overtime_hours_logged": _q(overtime_hours_logged),
        "overtime_hours_payable": _q(overtime_hours_payable),
        "overtime_hours_over_cap": _q(overtime_hours_over_cap),
        "overtime_pay": _q(overtime_pay),
        "gross_salary": _q(gross_salary),
        # --- deductions ---
        "policy_deduction_hours": _q(deduction_hours),
        "policy_deduction_amount": _q(deduction_amount),
        "employee_contribution": _q(employee_contribution),
        "employer_contribution": _q(employer_contribution),
        # --- result ---
        "net_salary": _q(net_salary),
        "final_salary": _q(net_salary),
        # --- compliance / bookkeeping ---
        # Festival allowance is a lump sum released explicitly by an admin
        # (ledger_services.release_festival_allowance); never part of monthly pay.
        "festival_allowance_paid": Decimal("0.00"),
        "minimum_wage_compliant": minimum_wage_shortfall == 0,
        "minimum_wage_shortfall": _q(minimum_wage_shortfall),
        "festival_allowance_shortfall": check_festival_allowance_compliance(config)["shortfall"],
        "overtime_multiplier_compliant": is_overtime_multiplier_compliant(config.overtime_multiplier),
        "employment_period_start": employment_start,
        "employment_period_end": employment_end,
        "employment_days": employment_days,
    }


def get_employee_schedules(employee) -> tuple:
    """Returns (primary_schedule, all_schedules); primary is None when the employee has no schedule."""
    all_schedules = list(employee.work_schedules.all().order_by("shift_start"))
    primary = next((s for s in all_schedules if s.is_default), None) or (all_schedules[0] if all_schedules else None)
    return primary, all_schedules


def employment_period(employee, period_start: "date | None", period_end: "date | None"):
    """Return the real-date intersection of a payroll period and tenure."""
    if period_start is None or period_end is None:
        return period_start, period_end
    start = max(period_start, employee.joined_on) if employee.joined_on else period_start
    end = min(period_end, employee.leaving_on) if employee.leaving_on else period_end
    return (start, end) if start <= end else (None, None)


# --------------------------------------------------------------------- #
# Compliance checks                                                      #
# --------------------------------------------------------------------- #

def check_minimum_wage_compliance(config: SalaryConfig) -> dict:
    """Quick standalone check for a compliance banner — doesn't need a full breakdown."""
    gross = config.basic_salary + config.dearness_allowance
    shortfall = max(Decimal(law.NepalMinimumWage.total()) - gross, Decimal("0"))
    return {"compliant": shortfall == 0, "shortfall": _q(shortfall)}


def check_festival_allowance_compliance(config: SalaryConfig) -> dict:
    """
    Sec. 34 — festival allowance must be at least one month's basic
    salary; employers may set the configured amount higher, never
    lower. Compliant/0 when the allowance is disabled.
    """
    if not config.festival_allowance_enabled:
        return {"compliant": True, "shortfall": Decimal("0.00")}
    floor = config.basic_salary * law.FESTIVAL_ALLOWANCE_MONTHS_PER_YEAR
    shortfall = max(floor - config.festival_allowance_amount, Decimal("0"))
    return {"compliant": shortfall == 0, "shortfall": _q(shortfall)}


def is_overtime_multiplier_compliant(multiplier: Decimal) -> bool:
    """Flags an overtime multiplier below the sec. 29 legal floor of 1.5x."""
    return multiplier >= Decimal(str(law.OvertimeRules.MIN_MULTIPLIER))


def get_daily_facts_for_period(employee_id, start: date, end: date):
    """Convenience query: an employee's DailyAttendanceFact rows for a
    date range (inclusive), prefetching sessions since the policy
    engine reads them per fact."""
    return (
        DailyAttendanceFact.objects.filter(
            employee_id=employee_id, date__gte=start, date__lte=end
        )
        .prefetch_related("sessions")
        .order_by("date")
    )
