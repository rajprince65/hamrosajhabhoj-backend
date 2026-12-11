"""Settle historical attendance into daily payroll records and month summaries."""
from collections import defaultdict
from datetime import date
import calendar

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from attendance_system.attendance.models import DailyAttendanceFact
from attendance_system.employees.models import Employee
from attendance_system.payroll.daily_engine import build_month, settle_day
from attendance_system.payroll.models import PayrollCutover


class Command(BaseCommand):
    help = "Backfill payroll records and monthly summaries from existing attendance facts."

    def add_arguments(self, parser):
        parser.add_argument("--from-date", help="First date to include (YYYY-MM-DD). Defaults to earliest attendance.")
        parser.add_argument("--to-date", help="Last date to include (YYYY-MM-DD). Defaults to Nepal local today.")
        parser.add_argument("--employee-id", help="Only backfill one employee UUID.")

    def handle(self, *args, **options):
        try:
            end_date = date.fromisoformat(options["to_date"]) if options.get("to_date") else timezone.localdate()
            requested_start = date.fromisoformat(options["from_date"]) if options.get("from_date") else None
        except ValueError as exc:
            raise CommandError("Dates must use YYYY-MM-DD format.") from exc
        if requested_start and requested_start > end_date:
            raise CommandError("--from-date must be on or before --to-date.")

        employees = Employee.objects.filter(salary_config__isnull=False).select_related("salary_config")
        if options.get("employee_id"):
            employees = employees.filter(pk=options["employee_id"])
        if not employees.exists():
            self.stdout.write(self.style.WARNING("No employees with salary configuration were found."))
            return

        cutoff = PayrollCutover.objects.filter(key="main").values_list("effective_from", flat=True).first()
        settlements = []
        month_keys_by_employee = defaultdict(set)
        for employee in employees.iterator():
            facts = DailyAttendanceFact.objects.filter(
                employee=employee, date__lte=end_date
            ).order_by("date")
            if employee.joined_on:
                facts = facts.filter(date__gte=employee.joined_on)
            if requested_start:
                facts = facts.filter(date__gte=requested_start)
            for target_date in facts.values_list("date", flat=True).distinct().iterator():
                settlements.append((employee, target_date))
                month_keys_by_employee[employee.pk].add((target_date.year, target_date.month))

        if not settlements:
            self.stdout.write(self.style.WARNING("No attendance facts in the requested date range."))
            return

        earliest_date = min(target_date for _, target_date in settlements)
        if cutoff is None or earliest_date < cutoff:
            PayrollCutover.objects.update_or_create(
                key="main", defaults={"effective_from": earliest_date}
            )
            self.stdout.write(f"Payroll cutover set to {earliest_date}.")

        employees_by_id = {employee.pk: employee for employee, _ in settlements}
        settled_count = 0
        for employee, target_date in settlements:
            record, error = settle_day(employee, target_date)
            if error:
                self.stdout.write(self.style.WARNING(f"{employee.name} {target_date}: {error}"))
            elif record:
                settled_count += 1

        summary_count = 0
        for employee_id, month_keys in month_keys_by_employee.items():
            employee = employees_by_id[employee_id]
            for year, month in sorted(month_keys):
                month_end = date(year, month, calendar.monthrange(year, month)[1])
                summary, error = build_month(employee, year, month, close=month_end <= end_date)
                if error:
                    self.stdout.write(self.style.WARNING(f"{employee.name} {year}-{month:02d}: {error}"))
                elif summary:
                    summary_count += 1

        self.stdout.write(self.style.SUCCESS(
            f"Backfilled {settled_count} daily record(s) and {summary_count} monthly summary(ies) through {end_date}."
        ))
