from django.db import migrations, models
import django.db.models.deletion
import uuid
from django.utils import timezone


def migrate_legacy_accruals(apps, schema_editor):
    Policy = apps.get_model("attendance_system_payroll", "CompanySalaryPolicy")
    Override = apps.get_model("attendance_system_payroll", "EmployeeSalaryPolicyOverride")
    Transaction = apps.get_model("attendance_system_payroll", "SalaryTransaction")
    Cutover = apps.get_model("attendance_system_payroll", "PayrollCutover")
    Policy.objects.filter(salary_type="daily_plus_hourly").update(salary_type="daily")
    Override.objects.filter(salary_type="daily_plus_hourly").update(salary_type="daily")
    Transaction.objects.filter(type="daily_accrual").delete()
    Cutover.objects.get_or_create(key="main", defaults={"effective_from": timezone.localdate()})


class Migration(migrations.Migration):
    dependencies = [("attendance_system_payroll", "0011_companysalarypolicy_unique_salary_policy_per_tenant")]

    operations = [
        migrations.CreateModel(
            name="DailySalaryRecord",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, serialize=False, editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("date", models.DateField(db_index=True)),
                ("salary_type", models.CharField(max_length=10, choices=[("daily", "Daily"), ("hourly", "Hourly")])),
                ("status", models.CharField(max_length=12, default="final", choices=[("provisional", "Provisional"), ("final", "Final")])),
                ("worked_minutes", models.PositiveIntegerField(default=0)),
                ("day_credit", models.DecimalField(max_digits=5, decimal_places=2, default=0)),
                ("deduction_hours", models.DecimalField(max_digits=7, decimal_places=2, default=0)),
                ("overtime_minutes", models.PositiveIntegerField(default=0)),
                ("base_pay", models.DecimalField(max_digits=12, decimal_places=2, default=0)),
                ("deduction_amount", models.DecimalField(max_digits=12, decimal_places=2, default=0)),
                ("net_pay", models.DecimalField(max_digits=12, decimal_places=2, default=0)),
                ("details", models.JSONField(default=dict, blank=True)),
                ("employee", models.ForeignKey(to="attendance_system_employees.employee", on_delete=django.db.models.deletion.CASCADE, related_name="daily_salary_records")),
            ],
            options={"ordering": ["-date"]},
        ),
        migrations.AddConstraint(model_name="dailysalaryrecord", constraint=models.UniqueConstraint(fields=("employee", "date"), name="unique_daily_salary_employee_date")),
        migrations.CreateModel(
            name="MonthlySalarySummary",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, serialize=False, editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("year", models.PositiveSmallIntegerField()),
                ("month", models.PositiveSmallIntegerField()),
                ("status", models.CharField(max_length=10, default="open", choices=[("open", "Open"), ("closed", "Closed")])),
                ("net_pay", models.DecimalField(max_digits=12, decimal_places=2, default=0)),
                ("breakdown", models.JSONField(default=dict, blank=True)),
                ("employee", models.ForeignKey(to="attendance_system_employees.employee", on_delete=django.db.models.deletion.CASCADE, related_name="monthly_salary_summaries")),
            ],
            options={"ordering": ["-year", "-month"]},
        ),
        migrations.AddConstraint(model_name="monthlysalarysummary", constraint=models.UniqueConstraint(fields=("employee", "year", "month"), name="unique_monthly_salary_employee_month")),
        migrations.CreateModel(
            name="PayrollCutover",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, serialize=False, editable=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("key", models.CharField(max_length=20, unique=True, default="main")),
                ("effective_from", models.DateField()),
            ],
        ),
        migrations.RunPython(migrate_legacy_accruals, migrations.RunPython.noop),
        migrations.RemoveConstraint(model_name="salarytransaction", name="unique_daily_accrual_per_employee_date"),
        migrations.RemoveField(model_name="salarytransaction", name="accrual_date"),
        migrations.AlterField(model_name="salarytransaction", name="type", field=models.CharField(max_length=26, choices=[("payment", "Payment"), ("hold", "Hold"), ("hold_release", "Hold release"), ("config_updated", "Configuration updated"), ("festival_allowance_release", "Festival allowance release")])),
        migrations.RemoveField(model_name="salaryconfig", name="working_days_per_month"),
        migrations.AlterField(model_name="companysalarypolicy", name="salary_type", field=models.CharField(max_length=20, choices=[("daily", "Daily"), ("hourly", "Hourly")])),
        migrations.AlterField(model_name="employeesalarypolicyoverride", name="salary_type", field=models.CharField(max_length=20, null=True, blank=True, choices=[("daily", "Daily"), ("hourly", "Hourly")])),
    ]
