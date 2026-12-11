"""Keep materialized payroll rows in sync with attendance and pay inputs."""
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from attendance_system.attendance.models import AttendanceSession, DailyAttendanceFact
from attendance_system.employees.models import Employee, WorkSchedule
from .daily_engine import build_month, settle_day
from .models import (
    CompanySalaryPolicy,
    DailySalaryRecord,
    EmployeeSalaryPolicyOverride,
    PayrollCutover,
    SalaryConfig,
)


def _refresh_if_settled(employee, target_date):
    if not DailySalaryRecord.objects.filter(employee=employee, date=target_date).exists():
        return
    settle_day(employee, target_date)
    build_month(employee, target_date.year, target_date.month)


@receiver(post_save, sender=AttendanceSession)
@receiver(post_delete, sender=AttendanceSession)
def refresh_settled_day_from_session(sender, instance, **kwargs):
    if instance.daily_fact_id:
        _refresh_if_settled(instance.daily_fact.employee, instance.daily_fact.date)


@receiver(post_save, sender=DailyAttendanceFact)
@receiver(post_delete, sender=DailyAttendanceFact)
def refresh_settled_day_from_fact(sender, instance, **kwargs):
    _refresh_if_settled(instance.employee, instance.date)


def rebuild_employee_payroll(employee_id):
    """Recalculate saved days and summaries after an employee's pay inputs change."""
    employee = Employee.objects.filter(pk=employee_id).select_related("salary_config").first()
    if employee is None or not hasattr(employee, "salary_config"):
        return

    cutoff = PayrollCutover.objects.filter(key="main").values_list("effective_from", flat=True).first()
    dates = set(DailySalaryRecord.objects.filter(employee=employee).values_list("date", flat=True))
    facts = DailyAttendanceFact.objects.filter(employee=employee, date__lte=timezone.localdate())
    if cutoff:
        facts = facts.filter(date__gte=cutoff)
    if employee.joined_on:
        facts = facts.filter(date__gte=employee.joined_on)
    dates.update(facts.values_list("date", flat=True))

    months = set()
    for target_date in sorted(dates):
        record, error = settle_day(employee, target_date)
        if record and not error:
            months.add((target_date.year, target_date.month))

    for year, month in sorted(months):
        build_month(employee, year, month)


def _schedule_employee_rebuild(employee_id):
    transaction.on_commit(lambda: rebuild_employee_payroll(employee_id))


@receiver(post_save, sender=SalaryConfig)
def refresh_after_salary_config_change(sender, instance, **kwargs):
    _schedule_employee_rebuild(instance.employee_id)


@receiver(post_save, sender=WorkSchedule)
@receiver(post_delete, sender=WorkSchedule)
def refresh_after_work_schedule_change(sender, instance, **kwargs):
    _schedule_employee_rebuild(instance.employee_id)


@receiver(post_save, sender=EmployeeSalaryPolicyOverride)
@receiver(post_delete, sender=EmployeeSalaryPolicyOverride)
def refresh_after_employee_policy_change(sender, instance, **kwargs):
    _schedule_employee_rebuild(instance.employee_id)


@receiver(post_save, sender=CompanySalaryPolicy)
def refresh_after_company_policy_change(sender, instance, created, update_fields=None, **kwargs):
    if created:
        return
    pay_fields = {
        "salary_type",
        "grace_period_minutes",
        "late_deduction",
        "early_leave",
        "personal_leave",
        "min_worked_ratio_for_full_day",
        "min_worked_ratio_for_half_day",
    }
    if update_fields is not None and not pay_fields.intersection(update_fields):
        return
    employees = Employee.objects.filter(tenant=instance.tenant, salary_config__isnull=False)
    employee_ids = list(employees.values_list("pk", flat=True))

    def rebuild_company_payroll():
        for employee_id in employee_ids:
            rebuild_employee_payroll(employee_id)

    transaction.on_commit(rebuild_company_payroll)
