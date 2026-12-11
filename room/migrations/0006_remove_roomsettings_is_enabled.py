from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0005_stay_additional_guests"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="roomsettings",
            name="is_enabled",
        ),
    ]
