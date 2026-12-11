from django.db import migrations, models


def enable_existing_room_settings(apps, schema_editor):
    RoomSettings = apps.get_model("room", "RoomSettings")
    RoomSettings.objects.filter(is_enabled=False).update(is_enabled=True)


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0003_phase3_food_and_invoices"),
    ]

    operations = [
        migrations.AlterField(
            model_name="roomsettings",
            name="is_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.RunPython(
            code=enable_existing_room_settings,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
