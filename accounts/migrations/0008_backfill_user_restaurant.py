from django.db import migrations


def backfill_user_restaurant(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Membership = apps.get_model("accounts", "RestaurantMembership")

    memberships = (
        Membership.objects.filter(is_active=True)
        .order_by("user_id", "id")
        .values_list("user_id", "restaurant_id")
    )
    assigned_users = set()
    for user_id, restaurant_id in memberships:
        if user_id in assigned_users:
            continue
        User.objects.filter(pk=user_id, restaurant_id__isnull=True).update(
            restaurant_id=restaurant_id
        )
        assigned_users.add(user_id)


def reverse_backfill_user_restaurant(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Membership = apps.get_model("accounts", "RestaurantMembership")
    membership_user_ids = Membership.objects.values_list("user_id", flat=True)
    User.objects.filter(pk__in=membership_user_ids).update(restaurant_id=None)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0007_create_attendance_employees_for_memberships")]

    operations = [
        migrations.RunPython(backfill_user_restaurant, reverse_backfill_user_restaurant),
    ]
