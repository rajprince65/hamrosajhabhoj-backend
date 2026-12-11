"""
ONE-TIME, run BEFORE the new employees models/migration are applied.

Links existing Employee rows that have no `user` to the user of the same
restaurant whose email matches (case-insensitive). It relies on the OLD
Employee fields (`email`, `name`), which the new migration removes, so run it
while the old models are still in place.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction

from accounts.models import RestaurantMembership
from attendance_system.employees.models import Employee


class Command(BaseCommand):
    help = "Link Employee rows without a user to the matching restaurant member by email."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report without writing.")

    def handle(self, *args, **options):
        users_by_key = defaultdict(set)
        for m in RestaurantMembership.objects.select_related("user"):
            email = (m.user.email or "").strip().lower()
            if email:
                users_by_key[(m.restaurant_id, email)].add(m.user_id)

        taken = set(
            Employee.objects.filter(user__isnull=False).values_list("tenant_id", "user_id")
        )

        linked, problems = [], []
        for emp in Employee.objects.filter(user__isnull=True):
            email = (emp.email or "").strip().lower()
            candidates = users_by_key.get((emp.tenant_id, email), set()) if email else set()
            if len(candidates) != 1:
                reason = "no email" if not email else ("no matching member" if not candidates else "ambiguous")
                problems.append((emp, reason))
                continue
            user_id = next(iter(candidates))
            if (emp.tenant_id, user_id) in taken:
                problems.append((emp, "user already linked to another employee"))
                continue
            taken.add((emp.tenant_id, user_id))
            linked.append((emp, user_id))

        if not options["dry_run"]:
            with transaction.atomic():
                for emp, user_id in linked:
                    Employee.objects.filter(pk=emp.pk).update(user_id=user_id)

        prefix = "[dry run] would link" if options["dry_run"] else "Linked"
        self.stdout.write(self.style.SUCCESS(f"{prefix} {len(linked)} employee(s)."))
        if problems:
            self.stdout.write(self.style.WARNING(
                f"{len(problems)} employee(s) could NOT be linked and must be fixed by hand "
                "(set their user in the admin, or delete them if they are not real staff):"
            ))
            for emp, reason in problems:
                self.stdout.write(f"  - {emp.pk}  {emp.name!r}  <{emp.email}>  — {reason}")
        else:
            self.stdout.write(self.style.SUCCESS("Every employee now has a user. Safe to continue."))