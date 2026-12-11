"""
Management command: seed_rbac

Creates the canonical Permission objects and the platform-level Super User
role.  Also creates a "Restaurant Admin" system role for every existing
Restaurant that doesn't already have one and grants it all non-platform
permissions.

Run once after applying the RBAC migration:
    python manage.py seed_rbac

Safe to re-run (uses get_or_create throughout).
"""

from django.core.management.base import BaseCommand

from accounts.models import Permission, Role, RolePermission
from accounts.services.rbac import PERMISSION_CODES, RESTAURANT_ADMIN_PERMISSIONS
from resturents.models import Restaurant


class Command(BaseCommand):
    help = "Seed Permission records and default system Roles."

    def handle(self, *args, **options):
        self.stdout.write("Seeding permissions...")
        self._seed_permissions()

        self.stdout.write("Seeding platform Super User role...")
        self._seed_superuser_role()

        self.stdout.write("Seeding Restaurant Admin roles for existing restaurants...")
        self._seed_restaurant_admin_roles()

        self.stdout.write("Migrating existing user restaurants to memberships...")
        self._migrate_existing_users()

        self.stdout.write(self.style.SUCCESS("RBAC seed complete."))

    # ── helpers ──────────────────────────────────────────────────────────────

    def _seed_permissions(self):
        created = 0
        for code, name in PERMISSION_CODES:
            _, was_created = Permission.objects.get_or_create(
                code=code,
                defaults={"name": name},
            )
            if was_created:
                created += 1
        self.stdout.write(f"  {created} new permission(s) created.")

    def _seed_superuser_role(self):
        role, created = Role.objects.get_or_create(
            restaurant=None,
            name="Super User",
            defaults={"is_system_role": True, "description": "Platform-level superuser role."},
        )
        if created:
            self.stdout.write("  Created Super User role.")
        else:
            self.stdout.write("  Super User role already exists.")

        # Grant all permissions to the Super User role.
        all_perms = Permission.objects.all()
        for perm in all_perms:
            RolePermission.objects.get_or_create(role=role, permission=perm)

    def _seed_restaurant_admin_roles(self):
        admin_perms = Permission.objects.filter(code__in=RESTAURANT_ADMIN_PERMISSIONS)
        created_count = 0

        for restaurant in Restaurant.objects.all():
            role, was_created = Role.objects.get_or_create(
                restaurant=restaurant,
                name="Restaurant Admin",
                defaults={
                    "is_system_role": True,
                    "description": "Full access to this restaurant's data.",
                },
            )
            if was_created:
                created_count += 1

            # Ensure all admin permissions are assigned (idempotent).
            for perm in admin_perms:
                RolePermission.objects.get_or_create(role=role, permission=perm)

        self.stdout.write(f"  {created_count} new Restaurant Admin role(s) created.")

    def _migrate_existing_users(self):
        from accounts.models import RestaurantMembership, User

        linked = 0
        for user in User.objects.all():
            if user.restaurant:
                admin_role = Role.objects.filter(
                    restaurant=user.restaurant,
                    name="Restaurant Admin",
                    is_system_role=True,
                ).first()
                if admin_role:
                    _, was_created = RestaurantMembership.objects.get_or_create(
                        user=user,
                        restaurant=user.restaurant,
                        defaults={"role": admin_role, "is_active": True},
                    )
                    if was_created:
                        linked += 1

            # If user was Django superuser, also mark them as platform superuser
            if user.is_superuser and not user.is_platform_superuser:
                user.is_platform_superuser = True
                user.save(update_fields=["is_platform_superuser"])

        self.stdout.write(f"  {linked} user membership(s) created from existing user.restaurant.")
