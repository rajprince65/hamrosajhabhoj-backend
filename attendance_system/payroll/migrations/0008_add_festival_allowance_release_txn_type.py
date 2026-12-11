# Migration: add FESTIVAL_ALLOWANCE_RELEASE to SalaryTransaction.type choices.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("attendance_system_payroll", "0007_salarytransaction_accrual_date_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="salarytransaction",
            name="type",
            field=models.CharField(
                max_length=26,
                choices=[
                    ("payment", "Payment"),
                    ("hold", "Hold"),
                    ("hold_release", "Hold release"),
                    ("config_updated", "Configuration updated"),
                    ("daily_accrual", "Daily accrual"),
                    ("festival_allowance_release", "Festival allowance release"),
                ],
            ),
        ),
    ]
