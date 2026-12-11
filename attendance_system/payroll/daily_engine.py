"""Daily settlement and monthly materialization for the payroll ledger."""
import calendar
from datetime import date
from datetime import datetime, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from attendance_system.attendance.models import DailyAttendanceFact
from . import services
from .models import DailySalaryRecord, MonthlySalarySummary, PayrollCutover, SalaryTransaction, SalaryTransactionType


def _json_safe(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date,)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def settle_day(employee, target_date: date, *, provisional=False):
    """Idempotently persist one day's payroll result from backend attendance."""
    config = getattr(employee, "salary_config", None)
    if config is None:
        return None, "Employee has no salary configuration."
    cutover = PayrollCutover.objects.filter(key="main").values_list("effective_from", flat=True).first()
    if cutover and target_date < cutover:
        return None, f"Payroll accrual begins on {cutover.isoformat()}."
    fact = DailyAttendanceFact.objects.filter(employee=employee, date=target_date).prefetch_related("sessions").first()
    if fact is None:
        return None, "No attendance fact exists for this date."
    schedule, schedules = services.get_employee_schedules(employee)
    if schedule is None:
        return None, "Employee has no work schedule."
    from .models import get_effective_policy

    policy = get_effective_policy(employee)
    sessions = list(fact.sessions.all().order_by("check_in"))
    open_sessions = [session for session in sessions if session.check_out is None]
    if open_sessions:
        from attendance_system.attendance.services import get_schedules_for_date

        day_schedules = get_schedules_for_date(employee, target_date) or schedules
        for session in open_sessions:
            check_in = timezone.localtime(session.check_in)
            matching = None
            for day_schedule in day_schedules:
                shift_start, shift_end = services._resolve_shift_window(day_schedule, target_date)
                if shift_start - timedelta(minutes=60) <= check_in <= shift_end:
                    matching = shift_end
                    break
            if matching is not None and matching >= check_in:
                # Auto-close at the scheduled end before final settlement.
                session.__class__.objects.filter(pk=session.pk).update(check_out=matching)
                session.check_out = matching
    day_breakdown = services.compute_salary_breakdown_with_policy(
        config, schedule, policy, [fact], period_start=target_date,
        period_end=target_date, all_schedules=schedules,
    )
    outcome = services.derive_daily_outcome(fact, policy, schedule)
    base_pay = day_breakdown["base_pay"]
    deduction_hours = outcome.deduction_hours
    deduction_amount = services._q(day_breakdown["policy_deduction_amount"])
    overtime_minutes = outcome.daily_aggregate.overtime_minutes if outcome.daily_aggregate else 0
    net_pay = services._q(day_breakdown["net_salary"])
    # A still-open punch is never final. A later checkout or catch-up run
    # replaces the provisional result for the same employee and date.
    is_open = any(session.check_out is None for session in sessions)
    status = DailySalaryRecord.Status.PROVISIONAL if provisional or is_open else DailySalaryRecord.Status.FINAL
    values = {
        "salary_type": policy["salary_type"],
        "status": status,
        "worked_minutes": outcome.worked_minutes,
        "day_credit": outcome.day_credit,
        "deduction_hours": deduction_hours,
        "overtime_minutes": overtime_minutes,
        "base_pay": services._q(base_pay),
        "deduction_amount": deduction_amount,
        "net_pay": services._q(net_pay),
        "details": _json_safe({
            **day_breakdown,
            "status": (
                "holiday" if fact.day_type == DailyAttendanceFact.DayType.HOLIDAY else
                "paid_leave" if fact.day_type == DailyAttendanceFact.DayType.PAID_LEAVE else
                "unpaid_leave" if fact.day_type == DailyAttendanceFact.DayType.UNPAID_LEAVE else
                "absent" if fact.day_type == DailyAttendanceFact.DayType.ABSENT else
                "half_day" if outcome.counted_as_half_day else
                "late_arrival" if outcome.late_minutes > 0 else "present"
            ),
        }),
    }
    with transaction.atomic():
        record, _ = DailySalaryRecord.objects.update_or_create(
            employee=employee, date=target_date, defaults=values
        )
    return record, None


def build_month(employee, year: int, month: int, *, close=False):
    """Sum persisted daily results and apply month-level overtime and totals."""
    config = getattr(employee, "salary_config", None)
    if config is None:
        return None, "Employee has no salary configuration."
    schedule, schedules = services.get_employee_schedules(employee)
    if schedule is None:
        return None, "Employee has no work schedule."
    start = date(year, month, 1)
    end = date(year, month, calendar.monthrange(year, month)[1])
    cutover = PayrollCutover.objects.filter(key="main").values_list("effective_from", flat=True).first()
    # Include the days before the month that share its first ISO week, so
    # the weekly OT cap is not reset at a calendar-month boundary.
    cap_context_start = start - timedelta(days=6)
    records_query = DailySalaryRecord.objects.filter(employee=employee, date__range=(cap_context_start, end))
    if cutover:
        records_query = records_query.filter(date__gte=cutover)
    cap_context_records = list(records_query.order_by("date"))
    records = [row for row in cap_context_records if start <= row.date <= end]

    def amount(record, key):
        return Decimal(str(record.details.get(key, 0) or 0))

    full_days = sum(int(amount(row, "full_days_worked")) for row in records)
    half_days = sum(int(amount(row, "half_days")) for row in records)
    paid_holidays = sum(int(amount(row, "paid_holidays")) for row in records)
    paid_leave = sum(int(amount(row, "paid_leave")) for row in records)
    unpaid_leave = sum(int(amount(row, "unpaid_leave_excluded")) for row in records)
    payable_days = sum((amount(row, "payable_days") for row in records), Decimal("0"))
    payable_hours = sum((amount(row, "payable_hours") for row in records), Decimal("0"))
    base_pay = sum((row.base_pay for row in records), Decimal("0"))
    deduction_hours = sum((row.deduction_hours for row in records), Decimal("0"))
    deduction_amount = sum((row.deduction_amount for row in records), Decimal("0"))
    worked_minutes = sum(row.worked_minutes for row in records)

    # Apply the day and ISO-week caps to the stored overtime minutes.
    daily_cap = 4 * 60
    weekly_cap = 24 * 60
    weekly = {}
    month_record_ids = {row.pk for row in records}
    for row in cap_context_records:
        capped = min(row.overtime_minutes, daily_cap)
        key = row.date.isocalendar()[:2]
        weekly.setdefault(key, []).append((row, capped))
    overtime_pay = Decimal("0")
    overtime_minutes_logged = sum(row.overtime_minutes for row in records)
    overtime_minutes_payable = 0
    for days in weekly.values():
        remaining = weekly_cap
        for row, minutes in days:
            payable = min(minutes, remaining)
            remaining -= payable
            if row.pk in month_record_ids:
                overtime_minutes_payable += payable
                overtime_pay += Decimal(payable // 30) / 2 * amount(row, "overtime_rate")
    overtime_hours_logged = Decimal(overtime_minutes_logged // 30) / 2
    overtime_hours_payable = Decimal(overtime_minutes_payable // 30) / 2
    employee_contribution = sum((amount(row, "employee_contribution") for row in records), Decimal("0"))
    employer_contribution = sum((amount(row, "employer_contribution") for row in records), Decimal("0"))
    gross_salary = base_pay + overtime_pay
    net_salary = max(Decimal("0"), gross_salary - deduction_amount - employee_contribution)
    first = records[0].details if records else {}
    payable_days = min(payable_days, Decimal("30"))
    from .models import get_effective_policy
    salary_type = records[-1].salary_type if records else get_effective_policy(employee)["salary_type"]
    rates = services.compute_pay_rates(config, services.total_hours_per_day(schedule, schedules))
    minimum_wage = services.check_minimum_wage_compliance(config)
    festival_compliance = services.check_festival_allowance_compliance(config)
    allowance = SalaryTransaction.objects.filter(
        employee=employee,
        type=SalaryTransactionType.FESTIVAL_ALLOWANCE_RELEASE,
        created_at__date__range=(start, end),
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    regular_pay = sum((amount(row, "regular_pay") for row in records), Decimal("0"))
    paid_days_pay = sum((amount(row, "paid_days_pay") for row in records), Decimal("0"))
    breakdown = {
        "salary_type": salary_type,
        "full_days_worked": Decimal(full_days), "half_days": half_days,
        "half_days_equivalent": Decimal(half_days) / 2,
        "paid_holidays": paid_holidays, "paid_leave": paid_leave,
        "unpaid_leave_excluded": unpaid_leave,
        "payable_days": services._q(payable_days),
        "payable_hours": services._q(payable_hours) if salary_type == "hourly" else None,
        "total_payable_hours": services._q(payable_hours + overtime_hours_payable) if salary_type == "hourly" else None,
        "salary_basis_days": 30,
        "per_day_rate": first.get("per_day_rate", rates.per_day),
        "regular_hourly_rate": first.get("regular_hourly_rate", rates.regular_hourly),
        "hourly_rate": first.get("hourly_rate", rates.basic_hourly),
        "overtime_rate": first.get("overtime_rate", rates.overtime),
        "regular_pay": services._q(regular_pay), "paid_days_pay": services._q(paid_days_pay),
        "base_pay": services._q(base_pay),
        "overtime_hours_logged": services._q(overtime_hours_logged),
        "overtime_hours_payable": services._q(overtime_hours_payable),
        "overtime_hours_over_cap": services._q(max(Decimal("0"), overtime_hours_logged - overtime_hours_payable)),
        "overtime_pay": services._q(overtime_pay), "gross_salary": services._q(gross_salary),
        "policy_deduction_hours": services._q(deduction_hours),
        "policy_deduction_amount": services._q(deduction_amount),
        "employee_contribution": services._q(employee_contribution),
        "employer_contribution": services._q(employer_contribution),
        "festival_allowance_paid": services._q(allowance),
        "net_salary": services._q(net_salary), "final_salary": services._q(net_salary),
        "minimum_wage_compliant": first.get("minimum_wage_compliant", minimum_wage["compliant"]),
        "minimum_wage_shortfall": first.get("minimum_wage_shortfall", minimum_wage["shortfall"]),
        "festival_allowance_shortfall": first.get("festival_allowance_shortfall", festival_compliance["shortfall"]),
        "overtime_multiplier_compliant": first.get("overtime_multiplier_compliant", services.is_overtime_multiplier_compliant(config.overtime_multiplier)),
        "worked_minutes": worked_minutes,
    }
    summary, _ = MonthlySalarySummary.objects.update_or_create(
        employee=employee, year=year, month=month,
        defaults={"status": MonthlySalarySummary.Status.CLOSED if close or (year, month) < (timezone.localdate().year, timezone.localdate().month) or timezone.localdate().day == calendar.monthrange(year, month)[1] else MonthlySalarySummary.Status.OPEN,
                  "net_pay": breakdown["net_salary"], "breakdown": _json_safe(breakdown)},
    )
    return summary, None
