from django.db import migrations


PERMISSIONS = (
    ("restaurant.view", "View restaurant details"),
    ("restaurant.update", "Update restaurant settings"),
    ("restaurant.delete", "Delete restaurant"),
    ("users.view", "View users in restaurant"),
    ("users.create", "Create users in restaurant"),
    ("users.update", "Update users in restaurant"),
    ("users.delete", "Delete users in restaurant"),
    ("roles.view", "View roles"),
    ("roles.create", "Create roles"),
    ("roles.update", "Update roles & assign permissions"),
    ("roles.delete", "Delete roles"),
    ("menu.view", "View menu items & categories"),
    ("menu.create", "Create menu items & categories"),
    ("menu.update", "Update menu items & categories"),
    ("menu.delete", "Delete menu items & categories"),
    ("orders.view", "View orders"),
    ("orders.create", "Create orders"),
    ("orders.update", "Update / serve orders"),
    ("orders.delete", "Delete orders"),
    ("inventory.view", "View stock items & categories"),
    ("inventory.create", "Create stock items"),
    ("inventory.update", "Update stock items"),
    ("inventory.adjust", "Restock / correct / count stock"),
    ("billing.view", "View bills"),
    ("billing.create", "Settle bills"),
    ("customers.view", "View customers"),
    ("customers.create", "Create customers"),
    ("customers.update", "Update customers"),
    ("customers.delete", "Delete customers"),
    ("dues.view", "View dues"),
    ("dues.create", "Add due entries"),
    ("dues.update", "Pay / edit dues"),
    ("dues.delete", "Delete due parties"),
    ("expenses.view", "View expenses"),
    ("expenses.create", "Create expenses"),
    ("expenses.update", "Update expenses"),
    ("expenses.delete", "Delete expenses"),
    ("tables.view", "View floors & tables"),
    ("tables.create", "Create floors & tables"),
    ("tables.update", "Update floors & tables"),
    ("tables.delete", "Delete floors & tables"),
    ("calendar.view", "View calendar events"),
    ("calendar.create", "Create calendar events"),
    ("calendar.update", "Update calendar events"),
    ("calendar.delete", "Delete calendar events"),
    ("attendance.view", "View attendance and employee records"),
    ("attendance.manage", "Manage attendance, leave and payroll"),
    ("reports.view", "View reports"),
    ("settings.view", "View restaurant settings"),
    ("settings.update", "Update restaurant settings"),
    ("platform.restaurants.view", "Platform: view all restaurants"),
    ("platform.restaurants.create", "Platform: create restaurants"),
    ("platform.restaurants.update", "Platform: update any restaurant"),
    ("platform.restaurants.delete", "Platform: delete any restaurant"),
    ("platform.users.manage", "Platform: manage platform users"),
)


def seed_permissions(apps, schema_editor):
    Permission = apps.get_model("accounts", "Permission")
    Role = apps.get_model("accounts", "Role")
    RolePermission = apps.get_model("accounts", "RolePermission")

    permissions = {}
    for code, name in PERMISSIONS:
        permissions[code], _ = Permission.objects.get_or_create(
            code=code,
            defaults={"name": name},
        )

    admin_permissions = [
        permission
        for code, permission in permissions.items()
        if not code.startswith("platform.")
    ]
    for role in Role.objects.filter(
        restaurant__isnull=False,
        name="Restaurant Admin",
        is_system_role=True,
    ):
        for permission in admin_permissions:
            RolePermission.objects.get_or_create(role=role, permission=permission)

    superuser_role, _ = Role.objects.get_or_create(
        restaurant=None,
        name="Super User",
        defaults={
            "is_system_role": True,
            "description": "Platform-level superuser role.",
        },
    )
    for permission in permissions.values():
        RolePermission.objects.get_or_create(
            role=superuser_role,
            permission=permission,
        )


class Migration(migrations.Migration):
    dependencies = [("accounts", "0008_backfill_user_restaurant")]

    operations = [migrations.RunPython(seed_permissions, migrations.RunPython.noop)]
