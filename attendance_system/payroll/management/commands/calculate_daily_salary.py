"""Backward-compatible alias for the settled daily payroll command."""
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Deprecated alias; run close_payroll_day instead."

    def add_arguments(self, parser):
        parser.add_argument("--date")
        parser.add_argument("--employee-id")

    def handle(self, *args, **options):
        call_command("close_payroll_day", date=options.get("date"), employee_id=options.get("employee_id"))
