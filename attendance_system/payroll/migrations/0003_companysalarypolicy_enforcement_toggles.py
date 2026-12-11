# Adds enforce_minimum_wage and enforce_overtime_floor to CompanySalaryPolicy.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("attendance_system_payroll", "0002_salaryhold_salarytransaction"),
    ]

    operations = [
        migrations.AddField(
            model_name="companysalarypolicy",
            name="enforce_minimum_wage",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "When True, saving a SalaryConfig below the statutory minimum "
                    "wage is blocked. When False, a compliance warning is shown but "
                    "the save is allowed."
                ),
            ),
        ),
        migrations.AddField(
            model_name="companysalarypolicy",
            name="enforce_overtime_floor",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "When True, the overtime multiplier cannot be set below 1.5x. "
                    "When False, any multiplier is allowed and a warning is shown."
                ),
            ),
        ),
    ]