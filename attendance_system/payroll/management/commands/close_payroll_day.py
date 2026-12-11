import datetime
import calendar

from django.core.management.base import BaseCommand
from django.utils import timezone

from attendance_system.employees.models import Employee
from attendance_system.payroll.daily_engine import build_month, settle_day


class Command(BaseCommand):
    help = "Idempotently settle payroll attendance for a local date and rebuild its monthly summary."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Date to settle (YYYY-MM-DD); defaults to Nepal local today.")
        parser.add_argument("--from-date", help="Catch up every date from YYYY-MM-DD through --date.")
        parser.add_argument("--employee-id", help="Only settle one employee UUID.")

    def handle(self, *args, **options):
        end_date = datetime.date.fromisoformat(options["date"]) if options.get("date") else timezone.localdate()
        start_date = datetime.date.fromisoformat(options["from_date"]) if options.get("from_date") else end_date
        if start_date > end_date:
            raise ValueError("--from-date must be on or before --date")
        employees = Employee.objects.filter(is_active=True, salary_config__isnull=False)
        if options.get("employee_id"):
            employees = employees.filter(pk=options["employee_id"])
        day_count = 0
        months = set()
        current = start_date
        while current <= end_date:
            months.add((current.year, current.month))
            current += datetime.timedelta(days=1)
        for employee in employees.select_related("salary_config").iterator():
            current = start_date
            while current <= end_date:
                record, error = settle_day(employee, current)
                if error:
                    self.stdout.write(f"{employee.name} {current}: {error}")
                elif record:
                    day_count += 1
                current += datetime.timedelta(days=1)
            for year, month in sorted(months):
                month_end = datetime.date(year, month, calendar.monthrange(year, month)[1])
                summary, error = build_month(employee, year, month, close=month_end <= end_date)
                if error:
                    self.stdout.write(f"{employee.name} {year}-{month:02d}: {error}")
        self.stdout.write(self.style.SUCCESS(f"Settled or refreshed {day_count} daily payroll record(s) through {end_date}."))
