# Payroll close schedule

## Deploy the schema before the application code

The materialized payroll code reads `PayrollCutover`, `DailySalaryRecord`, and
`MonthlySalarySummary`. Apply the payroll migration before deploying code that
uses those models:

```sh
python manage.py migrate attendance_system_payroll
```

If an API request fails with `relation "attendance_system_payroll_payrollcutover"
does not exist`, the running database has not applied migration
`0012_materialized_salary_pipeline`. This is a schema deployment issue; rerun
the migration command against the same database used by the application, then
restart the application workers.

Migration `0012` starts materialized accrual on its deployment date, maps the
removed `daily_plus_hourly` setting to `daily`, and removes legacy daily accrual
audit transactions and the obsolete configurable working-day field. Existing
salary configuration and payment/hold transactions remain in place.

Run the daily settlement command from cron at 11:59 PM Nepal time. Set the
cron daemon's timezone explicitly so the run follows Asia/Kathmandu even when
the server uses UTC:

```cron
CRON_TZ=Asia/Kathmandu
59 23 * * * cd /path/to/backend && /path/to/venv/bin/python manage.py close_payroll_day
```

The command is safe to rerun. To catch up after an outage, pass a date range:

```sh
python manage.py close_payroll_day --from-date 2026-10-15 --date 2026-10-18
```

The payroll cutover date is recorded by migration `0012`. To include
attendance that predates that initial cutover, backfill existing attendance
facts and rebuild their monthly summaries:

```sh
python manage.py backfill_payroll
```

The backfill is idempotent. It moves the cutover back to the earliest included
attendance date, settles the existing facts, and rebuilds affected monthly
summaries. Use `--from-date`, `--to-date`, or `--employee-id` to limit the
range. A day with an open punch is closed at the assigned shift's scheduled
end before its daily salary record is finalized.
