from django.db import migrations


def sync_memberships_to_employees(apps, schema_editor):
    Membership = apps.get_model("accounts", "RestaurantMembership")
    Employee = apps.get_model("attendance_system_employees", "Employee")

    for membership in Membership.objects.select_related("user", "restaurant", "role").iterator():
        user = membership.user
        name = " ".join(part for part in (user.first_name, user.last_name) if part).strip()
        name = name or user.email or user.username
        words = [part for part in name.split() if part]
        if len(words) == 1:
            initials = words[0][:2].upper()
        else:
            initials = (words[0][0] + words[-1][0]).upper()

        Employee.objects.update_or_create(
            tenant_id=membership.restaurant_id,
            user_id=membership.user_id,
            defaults={
                "name": name,
                "initials": initials,
                "email": user.email,
                "role": membership.role.name,
                "is_active": bool(membership.is_active and user.is_active),
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_backfill_attendance_memberships"),
        ("attendance_system_employees", "0007_employee_tenant_alter_employee_user_and_more"),
    ]

    operations = [
        migrations.RunPython(sync_memberships_to_employees, migrations.RunPython.noop),
    ]
