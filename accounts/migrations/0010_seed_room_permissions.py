# Generated manually for seeding room and stay permissions into accounts_permission
from django.db import migrations


ROOM_PERMISSIONS = (
    ("rooms.view", "View rooms, room types and status history"),
    ("rooms.create", "Create rooms and room types"),
    ("rooms.update", "Update rooms and room status"),
    ("rooms.delete", "Delete / deactivate rooms and room types"),
    ("stays.view", "View stays, folios and guest register"),
    ("stays.create", "Check in guests / create stays"),
    ("stays.update", "Modify stays (shift room, extend, add charges)"),
    ("stays.checkout", "Check out guests and generate invoices"),
)


def seed_room_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")

    permissions = {}
    for code, name in ROOM_PERMISSIONS:
        permissions[code], _ = Permission.objects.get_or_create(
            code=code,
            defaults={"name": name},
        )

    # Attach to existing Restaurant Admin roles
    for role in Role.objects.filter(
        restaurant__isnull=False,
        name="Restaurant Admin",
        is_system_role=True,
    ):
        for perm in permissions.values():
            RolePermission.objects.get_or_create(role=role, permission=perm)

    # Attach to Super User role
    superuser_role = Role.objects.filter(
        restaurant=None,
        name="Super User",
        is_system_role=True,
    ).first()
    if superuser_role:
        for perm in permissions.values():
            RolePermission.objects.get_or_create(role=superuser_role, permission=perm)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0009_seed_all_rbac_permissions")]

    operations = [migrations.RunPython(seed_room_permissions, migrations.RunPython.noop)]
