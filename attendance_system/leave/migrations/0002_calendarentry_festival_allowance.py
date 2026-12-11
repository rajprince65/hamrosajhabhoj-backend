# Adds FESTIVAL_ALLOWANCE to CalendarEntry.EntryType choices.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("attendance_system_leave", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="calendarentry",
            name="type",
            field=models.CharField(
                max_length=20,
                choices=[
                    ("public_holiday", "Public holiday"),
                    ("optional_holiday", "Optional holiday"),
                    ("company_event", "Company event"),
                    ("festival_allowance", "Festival Allowance Day"),
                ],
            ),
        ),
    ]