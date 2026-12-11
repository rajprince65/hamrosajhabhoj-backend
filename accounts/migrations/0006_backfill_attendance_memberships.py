from django.db import migrations


def backfill_attendance_memberships(apps, schema_editor):
    Employee = apps.get_model("attendance_system_employees", "Employee")
    Membership = apps.get_model("accounts", "RestaurantMembership")
    User = apps.get_model("accounts", "User")

    for employee in Employee.objects.filter(user__isnull=False, tenant__isnull=True).iterator():
        memberships = list(
            Membership.objects.filter(user_id=employee.user_id)
            .select_related("restaurant", "role")
            .order_by("restaurant__name")
        )
        if not memberships:
            legacy_tenant_id = User.objects.filter(pk=employee.user_id).values_list(
                "restaurant_id", flat=True
            ).first()
            if legacy_tenant_id:
                employee.tenant_id = legacy_tenant_id
                employee.save(update_fields=["tenant"])
            continue

        legacy_tenant_id = User.objects.filter(pk=employee.user_id).values_list(
            "restaurant_id", flat=True
        ).first()
        selected = next(
            (membership for membership in memberships if membership.restaurant_id == legacy_tenant_id),
            memberships[0],
        )
        employee.tenant_id = selected.restaurant_id
        employee.is_active = bool(employee.is_active and selected.is_active)
        employee.role = selected.role.name
        employee.save(update_fields=["tenant", "is_active", "role"])

        for membership in memberships:
            if membership.restaurant_id == selected.restaurant_id:
                continue
            Employee.objects.get_or_create(
                tenant_id=membership.restaurant_id,
                user_id=employee.user_id,
                defaults={
                    "name": employee.name,
                    "initials": employee.initials,
                    "department": employee.department,
                    "role": membership.role.name,
                    "shift": employee.shift,
                    "email": employee.email,
                    "phone": employee.phone,
                    "joined_on": employee.joined_on,
                    "leaving_on": employee.leaving_on,
                    "is_active": bool(employee.is_active and membership.is_active),
                },
            )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0005_attendance_permissions"),
        ("attendance_system_employees", "0007_employee_tenant_alter_employee_user_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_attendance_memberships, migrations.RunPython.noop)
    ]
