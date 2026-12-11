from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import RestaurantMembership
from attendance_system.employees.models import Employee
from attendance_system.employees.sync import ensure_employee_profile


class Command(BaseCommand):
    help = (
        "Create a blank HR profile (Employee) for every RestaurantMembership "
        "that doesn't have one. Nothing is copied from the user; existing "
        "profiles are untouched. Safe to re-run."
    )

    def add_arguments(self, parser):
        parser.add_argument("--restaurant", type=int, help="Only this restaurant id.")
        parser.add_argument("--dry-run", action="store_true", help="Report without writing.")

    def handle(self, *args, **options):
        memberships = RestaurantMembership.objects.select_related(
            "user", "restaurant"
        ).order_by("restaurant_id", "id")
        if options["restaurant"] is not None:
            memberships = memberships.filter(restaurant_id=options["restaurant"])

        existing = set(Employee.objects.values_list("tenant_id", "user_id"))
        missing = [m for m in memberships if (m.restaurant_id, m.user_id) not in existing]

        if not options["dry_run"]:
            with transaction.atomic():
                for m in missing:
                    ensure_employee_profile(
                        user=m.user,
                        tenant=m.restaurant,
                        joined_on=m.created_at.date() if m.created_at else None,
                    )

        prefix = "[dry run] would create" if options["dry_run"] else "Created"
        self.stdout.write(self.style.SUCCESS(f"{prefix} {len(missing)} employee profile(s)."))