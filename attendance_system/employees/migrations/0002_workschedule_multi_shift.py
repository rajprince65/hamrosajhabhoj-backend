# Generated manually for multi-shift support.
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("attendance_system_employees", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="workschedule",
            name="shift_name",
            field=models.CharField(
                blank=True,
                default="",
                max_length=100,
                help_text="Human-readable label for this shift, e.g. Morning or Afternoon.",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="workschedule",
            name="is_default",
            field=models.BooleanField(
                default=True,
                help_text="When True, used for payroll base calculations. One per employee.",
            ),
        ),
        migrations.AlterField(
            model_name="workschedule",
            name="employee",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="work_schedules",
                to="attendance_system_employees.employee",
            ),
        ),
        migrations.AlterModelOptions(
            name="workschedule",
            options={"ordering": ["shift_start"]},
        ),
    ]