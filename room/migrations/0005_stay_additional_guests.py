from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("room", "0004_enable_room_settings_default"),
    ]

    operations = [
        migrations.AddField(
            model_name="stay",
            name="additional_guests",
            field=models.ManyToManyField(
                blank=True,
                related_name="additional_stays",
                to="room.guest",
            ),
        ),
    ]
