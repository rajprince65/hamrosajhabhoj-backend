"""
Migration: add room_number_snapshot to StayOrder (multi-room family booking support).
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0006_remove_roomsettings_is_enabled"),
    ]

    operations = [
        migrations.AddField(
            model_name="stayorder",
            name="room_number_snapshot",
            field=models.CharField(
                blank=True,
                default="",
                max_length=20,
                help_text="Room that originated this food order in a multi-room stay.",
            ),
        ),
    ]
