from django.db import migrations


PERMISSIONS = (
    ("attendance.view", "View attendance and employee records"),
    ("attendance.manage", "Manage attendance, leave and payroll records"),
)


def add_attendance_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")

    permissions = {}
    for code, name in PERMISSIONS:
        permissions[code], _ = Permission.objects.get_or_create(
            code=code, defaults={"name": name}
        )

    admin_roles = Role.objects.filter(
        restaurant__isnull=False,
        name="Restaurant Admin",
        is_system_role=True,
    )
    for role in admin_roles:
        for permission in permissions.values():
            RolePermission.objects.get_or_create(role=role, permission=permission)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0004_permission_user_is_platform_superuser_role_and_more")]

    operations = [migrations.RunPython(add_attendance_permissions, migrations.RunPython.noop)]
