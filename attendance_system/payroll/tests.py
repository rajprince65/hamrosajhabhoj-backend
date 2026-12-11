"""Tests for the backend-owned salary calculation and materialized ledger."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from attendance_system.attendance.models import AttendanceSession, DailyAttendanceFact
from attendance_system.employees.models import Employee, WorkSchedule

from .daily_engine import build_month, settle_day
from .models import (
    CompanySalaryPolicy,
    DailySalaryRecord,
    MonthlySalarySummary,
    PayrollCutover,
    SalaryConfig,
)
from .signals import rebuild_employee_payroll
from . import services
from .services import _round_down_to_half_hour, compute_pay_rates


class PayrollCalculationTests(TestCase):
    """Exercise hourly/daily rates and settlement through the payroll service."""

    target_date = datetime(2026, 10, 15).date()

    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            username="payroll-test-user",
            email="payroll-test@example.com",
            password="unused-test-password",
            first_name="Payroll",
            last_name="Test",
        )
        self.employee = Employee.objects.create(user=self.user, joined_on=self.target_date - timedelta(days=3))
        self.schedule = WorkSchedule.objects.create(
            employee=self.employee,
            shift_start=time(9, 0),
            shift_end=time(17, 0),
            hours_per_day=Decimal("8.00"),
        )
        self.config = SalaryConfig.objects.create(
            employee=self.employee,
            basic_salary=Decimal("26000.00"),
            dearness_allowance=Decimal("5200.00"),
            overtime_enabled=True,
            overtime_multiplier=Decimal("1.50"),
            contribution_scheme="none",
            festival_allowance_enabled=False,
        )
        self.policy = CompanySalaryPolicy.get_solo()
        self.policy.salary_type = "daily"
        self.policy.grace_period_minutes = 0
        self.policy.late_deduction = "none"
        self.policy.early_leave = "ignore"
        self.policy.personal_leave = "ignore"
        self.policy.save()
        PayrollCutover.objects.update_or_create(
            key="main", defaults={"effective_from": self.target_date}
        )

    def _record_worked_day(self, target_date=None, *, check_in=time(9, 0), check_out=time(17, 0)):
        target_date = target_date or self.target_date
        fact = DailyAttendanceFact.objects.create(
            employee=self.employee,
            date=target_date,
            day_type=DailyAttendanceFact.DayType.WORKED,
        )
        zone = timezone.get_current_timezone()
        AttendanceSession.objects.create(
            daily_fact=fact,
            check_in=timezone.make_aware(datetime.combine(target_date, check_in), zone),
            check_out=timezone.make_aware(datetime.combine(target_date, check_out), zone),
        )
        return fact

    def test_rate_calculation_uses_fixed_thirty_day_month(self):
        rates = compute_pay_rates(self.config, Decimal("8.00"))

        self.assertEqual(rates.per_day, Decimal("1040.00"))
        self.assertEqual(rates.regular_hourly, Decimal("130.00"))
        self.assertEqual(rates.basic_hourly, Decimal("108.33"))
        self.assertEqual(rates.overtime, Decimal("162.50"))

    def test_worked_minutes_are_floored_to_half_hour_blocks(self):
        self.assertEqual(_round_down_to_half_hour(29), Decimal("0.00"))
        self.assertEqual(_round_down_to_half_hour(30), Decimal("0.50"))
        self.assertEqual(_round_down_to_half_hour(89), Decimal("1.00"))
        self.assertEqual(_round_down_to_half_hour(90), Decimal("1.50"))

    def test_daily_salary_settlement_is_idempotent_and_builds_month(self):
        self._record_worked_day()

        first, error = settle_day(self.employee, self.target_date)
        self.assertIsNone(error)
        second, error = settle_day(self.employee, self.target_date)

        self.assertIsNone(error)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(DailySalaryRecord.objects.filter(employee=self.employee).count(), 1)
        self.assertEqual(second.salary_type, "daily")
        self.assertEqual(second.status, DailySalaryRecord.Status.FINAL)
        self.assertEqual(second.base_pay, Decimal("1040.00"))

        summary, error = build_month(self.employee, self.target_date.year, self.target_date.month)
        self.assertIsNone(error)
        self.assertEqual(summary.net_pay, Decimal("1040.00"))
        self.assertEqual(summary.breakdown["salary_type"], "daily")
        self.assertTrue(
            MonthlySalarySummary.objects.filter(
                employee=self.employee,
                year=self.target_date.year,
                month=self.target_date.month,
            ).exists()
        )

    def test_hourly_salary_uses_worked_hours_times_hourly_rate(self):
        self.policy.salary_type = "hourly"
        self.policy.save()
        self._record_worked_day()

        record, error = settle_day(self.employee, self.target_date)

        self.assertIsNone(error)
        self.assertEqual(record.salary_type, "hourly")
        self.assertEqual(record.worked_minutes, 480)
        self.assertEqual(record.base_pay, Decimal("1040.00"))
        self.assertEqual(record.details["payable_hours"], "8.00")

    def test_daily_policy_deduction_uses_full_daily_rate_hourly_equivalent(self):
        summary = {
            "full_days_worked": Decimal("4"),
            "half_days": 0,
            "paid_holidays": 0,
            "paid_leave_days": 0,
            "unpaid_leave_days": 0,
            "overtime_hours_logged": Decimal("0"),
            "overtime_hours": Decimal("0"),
        }
        period = SimpleNamespace(
            summary=summary,
            total_worked_minutes=4 * 8 * 60,
            total_deduction_hours=Decimal("16.00"),
        )

        with patch("attendance_system.payroll.services.derive_pay_period_summary", return_value=period):
            breakdown = services.compute_salary_breakdown_with_policy(
                self.config,
                self.schedule,
                {"salary_type": "daily"},
                [],
            )

        self.assertEqual(breakdown["per_day_rate"], Decimal("1040.00"))
        self.assertEqual(breakdown["regular_hourly_rate"], Decimal("130.00"))
        self.assertEqual(breakdown["policy_deduction_hours"], Decimal("16.00"))
        self.assertEqual(breakdown["policy_deduction_amount"], Decimal("2080.00"))
        self.assertEqual(breakdown["net_salary"], Decimal("2080.00"))

    def test_missing_attendance_does_not_create_a_salary_record(self):
        record, error = settle_day(self.employee, self.target_date)

        self.assertIsNone(record)
        self.assertEqual(error, "No attendance fact exists for this date.")
        self.assertFalse(DailySalaryRecord.objects.filter(employee=self.employee).exists())

    def test_salary_config_change_rebuilds_existing_daily_and_monthly_pay(self):
        self._record_worked_day()
        record, error = settle_day(self.employee, self.target_date)
        self.assertIsNone(error)
        self.assertEqual(record.net_pay, Decimal("1040.00"))

        self.config.basic_salary = Decimal("30000.00")
        self.config.dearness_allowance = Decimal("0.00")
        self.config.save()
        rebuild_employee_payroll(self.employee.pk)

        record.refresh_from_db()
        summary = MonthlySalarySummary.objects.get(
            employee=self.employee,
            year=self.target_date.year,
            month=self.target_date.month,
        )
        self.assertEqual(record.base_pay, Decimal("1000.00"))
        self.assertEqual(record.net_pay, Decimal("1000.00"))
        self.assertEqual(summary.net_pay, Decimal("1000.00"))

    def test_backfill_includes_attendance_before_migration_cutover(self):
        previous_day = self.target_date - timedelta(days=1)
        self._record_worked_day(previous_day)

        call_command("backfill_payroll", to_date=self.target_date.isoformat())

        record = DailySalaryRecord.objects.get(employee=self.employee, date=previous_day)
        self.assertEqual(record.base_pay, Decimal("1040.00"))
        self.assertEqual(
            PayrollCutover.objects.get(key="main").effective_from,
            previous_day,
        )
        summary = MonthlySalarySummary.objects.get(
            employee=self.employee,
            year=previous_day.year,
            month=previous_day.month,
        )
        self.assertEqual(summary.net_pay, Decimal("1040.00"))
