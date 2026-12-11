# src/attendance_system/payroll/ledger_services.py
"""
Materialized monthly salary summaries plus the payment and hold ledger.

  - Monthly entries  : read from persisted MonthlySalarySummary rows.
  - Ledger totals     : sums persisted summaries, payments and holds.
  - Payments / holds  : SalaryTransaction/SalaryHold are real rows (an
                         actual event happened), mutated through the
                         functions below so amount/history/balance_after
                         can't be updated independently and drift apart.

Every mutating/lookup function returns a (result, error_message) tuple,
matching the pattern already used in attendance/services.py and
leave/services.py — error_message is None on success.
"""
import calendar
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from attendance_system.attendance.models import DailyAttendanceFact
from attendance_system.attendance.services import format_date_label, format_time_label
from attendance_system.common.conf import app_settings

from . import services
from .daily_engine import build_month
from .models import MonthlySalarySummary, PayrollCutover, SalaryHold, SalaryTransaction, SalaryTransactionType

# Bound ledger requests so one request cannot materialize an unbounded history.
MAX_LOOKBACK_MONTHS = 120  # 10 years — a sane hard cap on the totals loop below


def _compute_month(employee, config, schedule, policy, year, month):
    """Return a stored summary, materializing it only when it does not exist."""
    summary = MonthlySalarySummary.objects.filter(employee=employee, year=year, month=month).first()
    if summary is None:
        summary, error = build_month(employee, year, month)
        if error:
            return None
    breakdown = summary.breakdown
    is_current = (year, month) == (timezone.localdate().year, timezone.localdate().month)

    days_in_month = calendar.monthrange(year, month)[1]
    result = {
        "year": year,
        "month": month,
        "is_current_month": is_current,
        "days_elapsed": timezone.localdate().day if is_current else days_in_month,
        "net_pay": summary.net_pay,
        "daily_salary": breakdown.get("per_day_rate", "0.00"),
        "festival_allowance_paid": breakdown.get("festival_allowance_paid", "0.00"),
        "attendance_summary": {
            "full_days_worked": breakdown.get("full_days_worked", 0),
            "half_days": breakdown.get("half_days", 0),
            "paid_holidays": breakdown.get("paid_holidays", 0),
            "paid_leave_days": breakdown.get("paid_leave", 0),
            "unpaid_leave_days": breakdown.get("unpaid_leave_excluded", 0),
            "overtime_hours": breakdown.get("overtime_hours_payable", 0),
            "payable_hours": breakdown.get("payable_hours"),
        },
        "breakdown": breakdown,
    }
    return result


def _ledger_start_month(employee):
    """First (year, month) the ledger should consider for this employee —
    their join month if set, else their earliest attendance record, else
    just the current month (nothing to show further back)."""
    today = timezone.localdate()
    cutover = PayrollCutover.objects.filter(key="main").values_list("effective_from", flat=True).first()
    start = max(cutover, employee.joined_on) if cutover and employee.joined_on else cutover or employee.joined_on
    if start:
        return start.year, start.month
    earliest = DailyAttendanceFact.objects.filter(employee=employee).order_by("date").values_list("date", flat=True).first()
    if earliest:
        return earliest.year, earliest.month
    return today.year, today.month


def _iter_months(start_year, start_month, end_year, end_month):
    """Yields (year, month) tuples from start to end inclusive, ascending, capped at MAX_LOOKBACK_MONTHS."""
    y, m = start_year, start_month
    count = 0
    while (y, m) <= (end_year, end_month) and count < MAX_LOOKBACK_MONTHS:
        yield y, m
        count += 1
        m += 1
        if m > 12:
            m = 1
            y += 1


def _months_back(n):
    """Last `n` (year, month) tuples ending at the current month, ascending."""
    today = timezone.localdate()
    y, m = today.year, today.month
    months = []
    for _ in range(n):
        months.append((y, m))
        m -= 1
        if m < 1:
            m = 12
            y -= 1
    return list(reversed(months))


def list_monthly_ledger_entries(employee, months=None):
    """
    Returns (entries, error). `entries` is newest-first, matching a
    typical statement view. `months` caps how many recent months are
    returned (defaults to app_settings.SALARY_LEDGER_MONTHS); the
    current in-progress month is always included.

    paidStatus per month is derived by allocating total lifetime
    payments against months oldest-first (a FIFO statement — the oldest
    unpaid month is settled before a payment counts toward a newer one).
    This is a deliberate backend design choice: the frontend's mock data
    stores paidStatus directly per month rather than deriving it, since
    there's no per-month payment record in the ledger's data model —
    only a running payable balance.
    """
    config = getattr(employee, "salary_config", None)
    if config is None:
        return None, "This employee has no salary configuration set up yet."
    schedule = None
    policy = None

    n = months or app_settings.SALARY_LEDGER_MONTHS
    n = max(1, min(int(n), MAX_LOOKBACK_MONTHS))

    start_year, start_month = _ledger_start_month(employee)
    window = _months_back(n)
    # Never go further back than the employee's actual ledger start.
    window = [(y, m) for (y, m) in window if (y, m) >= (start_year, start_month)] or [window[-1]]

    computed = [_compute_month(employee, config, schedule, policy, y, m) for (y, m) in window]

    total_paid = sum(
        (t.amount for t in SalaryTransaction.objects.filter(
            employee=employee, type=SalaryTransactionType.PAYMENT,
            created_at__date__gte=PayrollCutover.objects.get(key="main").effective_from,
        )),
        Decimal("0"),
    )

    remaining_paid = total_paid
    entries = []
    for entry in computed:
        net_pay = entry["net_pay"]
        if remaining_paid >= net_pay and net_pay > 0:
            paid_status = "paid"
            remaining_paid -= net_pay
        elif remaining_paid > 0:
            paid_status = "partially_paid"
            remaining_paid = Decimal("0")
        else:
            paid_status = "unpaid"

        month_label = date(entry["year"], entry["month"], 1).strftime("%B %Y")
        entries.append(
            {
                "id": f"{employee.id}:{entry['year']:04d}-{entry['month']:02d}",
                "employee_id": str(employee.id),
                "month": month_label,
                "is_current_month": entry["is_current_month"],
                "days_elapsed": entry["days_elapsed"],
                "daily_salary": entry.get("daily_salary", Decimal("0.00")),
                # The policy-aware net pay for this month, straight from
                # compute_salary_breakdown_with_policy (via _compute_month) —
                # this is the number the ledger totals are built from, so the
                # entry must expose it too, or any consumer re-summing entries
                # client-side silently falls back to a policy-blind estimate.
                "net_pay": entry.get("net_pay", Decimal("0.00")),
                "festival_allowance_paid": entry.get("festival_allowance_paid", Decimal("0.00")),
                "paid_status": paid_status,
                "attendance_summary": entry["attendance_summary"],
                # The engine's own breakdown — the UI reads this and never recomputes.
                "breakdown": entry["breakdown"],
            }
        )

    entries.reverse()  # newest first
    return entries, None


def compute_salary_ledger_totals(employee):
    """
    Returns (totals_dict, error). totals_dict keys: total_accumulated,
    total_paid, total_held, total_payable, as_of_date, as_of_time —
    derived from persisted summary rows and transaction records.
    """
    config = getattr(employee, "salary_config", None)
    if config is None:
        return None, "This employee has no salary configuration set up yet."
    schedule = None
    policy = None

    today = timezone.localdate()
    cutover = PayrollCutover.objects.get(key="main").effective_from
    total_accumulated = MonthlySalarySummary.objects.filter(employee=employee, year__gte=cutover.year).exclude(
        year=cutover.year, month__lt=cutover.month
    ).aggregate(total=Sum("net_pay"))["total"] or Decimal("0")
    current_month_daily_salary = Decimal("0.00")
    current = _compute_month(employee, config, schedule, None, today.year, today.month)
    if current:
        current_month_daily_salary = Decimal(str(current.get("daily_salary", "0.00")))

    total_paid = sum(
        (t.amount for t in SalaryTransaction.objects.filter(
            employee=employee, type=SalaryTransactionType.PAYMENT, created_at__date__gte=cutover,
        )),
        Decimal("0"),
    )
    total_held = sum(
        (h.amount for h in SalaryHold.objects.filter(employee=employee, active=True)),
        Decimal("0"),
    )
    total_payable = max(total_accumulated - total_paid - total_held, Decimal("0"))

    now = timezone.localtime()
    return {
        "total_accumulated": services._q(total_accumulated),
        "total_paid": services._q(total_paid),
        "total_held": services._q(total_held),
        "total_payable": services._q(total_payable),
        "today_daily_salary": services._q(current_month_daily_salary),
        "as_of_date": format_date_label(now.date()),
        "as_of_time": format_time_label(now),
    }, None


def record_payment(employee, amount, note):
    """Pays out part (or all) of the payable balance and logs it to the statement."""
    amount = services._dec(amount)
    if amount <= 0:
        return None, "Payment amount must be greater than zero."

    with transaction.atomic():
        totals, error = compute_salary_ledger_totals(employee)
        if error:
            return None, error
        if amount > totals["total_payable"]:
            return None, "Payment amount exceeds the current payable balance."
        txn = SalaryTransaction.objects.create(
            employee=employee,
            type=SalaryTransactionType.PAYMENT,
            amount=services._q(amount),
            note=note or "",
            balance_after=services._q(totals["total_payable"] - amount),
        )
    return txn, None


def place_or_increase_hold(employee, amount, reason, existing_hold_id=None):
    """Places a new hold, or adds `amount` to an existing active hold when `existing_hold_id` is given."""
    amount = services._dec(amount)
    if amount <= 0:
        return None, "Hold amount must be greater than zero."

    with transaction.atomic():
        totals, error = compute_salary_ledger_totals(employee)
        if error:
            return None, error

        if existing_hold_id:
            hold = SalaryHold.objects.filter(pk=existing_hold_id, employee=employee, active=True).first()
            if hold is None:
                return None, "Active hold not found for this employee."
            hold.add_history(services._q(amount))
            hold.save(update_fields=["amount", "history", "updated_at"])
        else:
            if amount > totals["total_payable"]:
                return None, "Hold amount exceeds the current payable balance."
            hold = SalaryHold(employee=employee, amount=Decimal("0.00"), reason=reason or "", active=True)
            hold.add_history(services._q(amount))
            hold.save()

        SalaryTransaction.objects.create(
            employee=employee,
            type=SalaryTransactionType.HOLD,
            amount=services._q(amount),
            note=reason or "",
            balance_after=services._q(totals["total_payable"] - amount),
        )
    return hold, None


def release_hold(employee, hold_id):
    """Releases an active hold, adding its amount back to the payable balance."""
    with transaction.atomic():
        hold = SalaryHold.objects.filter(pk=hold_id, employee=employee, active=True).first()
        if hold is None:
            return None, "Active hold not found for this employee."
        totals, error = compute_salary_ledger_totals(employee)
        if error:
            return None, error

        hold.active = False
        hold.released_at = timezone.now()
        hold.save(update_fields=["active", "released_at", "updated_at"])

        SalaryTransaction.objects.create(
            employee=employee,
            type=SalaryTransactionType.HOLD_RELEASE,
            amount=hold.amount,
            note="Hold released",
            balance_after=services._q(totals["total_payable"] + hold.amount),
        )
    return hold, None


# --------------------------------------------------------------------
# Configuration-change audit entries
#
# A SalaryConfig edit isn't a payment/hold event, but it changes every
# future net-pay calculation, so it's logged to the same statement as a
# zero-amount `config_updated` row — that's what makes "why did the
# payable total jump this month" answerable from the ledger alone.
# --------------------------------------------------------------------

# Field -> human label for the change note. Only fields that actually
# affect pay math are listed — bookkeeping fields (id, timestamps) never
# belong in an audit note.
_CONFIG_CHANGE_LABELS = {
    "basic_salary": "Basic salary",
    "dearness_allowance": "Dearness allowance",
    "overtime_enabled": "Overtime",
    "overtime_multiplier": "Overtime multiplier",
    "contribution_scheme": "Contribution scheme",
    "festival_allowance_enabled": "Festival allowance",
    "festival_allowance_amount": "Festival allowance amount",
}

_CONFIG_MONEY_FIELDS = {"basic_salary", "dearness_allowance", "festival_allowance_amount"}
_CONFIG_BOOL_FIELDS = {"overtime_enabled", "festival_allowance_enabled"}


def config_snapshot(config) -> dict:
    """
    Captures the pay-affecting fields of a SalaryConfig instance as a
    plain dict, taken BEFORE a save, so `diff_salary_config` below has
    something to compare the post-save instance against. Returns {} for
    `config=None` (first-time setup — nothing to diff against).
    """
    if config is None:
        return {}
    return {field: getattr(config, field) for field in _CONFIG_CHANGE_LABELS}


def _format_config_value(field, value):
    if field in _CONFIG_MONEY_FIELDS:
        return f"NPR {services._q(value):,}"
    if field in _CONFIG_BOOL_FIELDS:
        return "on" if value else "off"
    return str(value)


def diff_salary_config(before: dict, config) -> list:
    """
    Compares a pre-save snapshot (`before`, from `config_snapshot`)
    against the just-saved `config` instance and returns human-readable
    "Label X → Y" strings for every field that actually changed. Used to
    build the `config_updated` transaction's note so the statement says
    what changed, not just that something did. Returns [] when nothing
    in `before` differs from `config` (e.g. a save that touched no
    pay-affecting field).
    """
    changes = []
    for field, label in _CONFIG_CHANGE_LABELS.items():
        if field not in before:
            continue
        old_value = before[field]
        new_value = getattr(config, field)
        if old_value != new_value:
            changes.append(f"{label} {_format_config_value(field, old_value)} → {_format_config_value(field, new_value)}")
    return changes


def record_config_update(employee, changes: list, created: bool = False):
    """
    Logs a `config_updated` transaction whenever an admin creates or
    edits an employee's SalaryConfig. Called from SalaryConfigView
    AFTER the SalaryConfig itself has already been saved, so the
    `compute_salary_ledger_totals` call below re-derives `balance_after`
    under the NEW config — the row's balance is what "payable now" looks
    like as of that change, not the stale pre-change figure.

    `changes` is the list returned by `diff_salary_config` (ignored when
    `created=True`, since there's nothing to diff against on first-time
    setup). Returns (None, error) if the employee has no SalaryConfig at
    all yet (shouldn't happen — this is only ever called right after one
    was saved — but mirrors the (result, error) pattern used throughout
    this module).
    """
    with transaction.atomic():
        totals, error = compute_salary_ledger_totals(employee)
        if error:
            return None, error

        if created:
            note = "Salary configuration created."
        elif changes:
            note = "Salary configuration updated — " + "; ".join(changes)
        else:
            note = "Salary configuration saved (no pay-affecting changes)."

        txn = SalaryTransaction.objects.create(
            employee=employee,
            type=SalaryTransactionType.CONFIG_UPDATED,
            amount=Decimal("0.00"),
            note=note,
            balance_after=totals["total_payable"],
        )
    return txn, None



# --------------------------------------------------------------------
# Festival allowance release
#
# Festival allowance is a one-time-per-year lump sum (Nepal Labour Act
# sec. 34 — minimum one month's basic salary). It is NOT accrued
# monthly and NOT paid automatically. The admin must release it
# explicitly via the POST /festival-allowance/release/ endpoint.
# --------------------------------------------------------------------

def release_festival_allowance(employee, note=""):
    """
    Releases the festival allowance as a one-time lump-sum payment for
    the employee. Creates a FESTIVAL_ALLOWANCE_RELEASE SalaryTransaction.

    Returns (transaction, error). Fails if:
    - The employee has no SalaryConfig.
    - Festival allowance is disabled on their SalaryConfig.
    - The festival_allowance_amount is zero or not set.
    """
    config = getattr(employee, "salary_config", None)
    if config is None:
        return None, "This employee has no salary configuration set up yet."

    if not config.festival_allowance_enabled:
        return None, "Festival allowance is not enabled for this employee."

    amount = services._dec(config.festival_allowance_amount)
    if amount <= 0:
        return None, "Festival allowance amount is zero — update the salary config first."

    with transaction.atomic():
        totals, error = compute_salary_ledger_totals(employee)
        if error:
            return None, error

        txn = SalaryTransaction.objects.create(
            employee=employee,
            type=SalaryTransactionType.FESTIVAL_ALLOWANCE_RELEASE,
            amount=services._q(amount),
            note=note or "Festival allowance released.",
            balance_after=services._q(totals["total_accumulated"] + amount - totals["total_paid"] - totals["total_held"]),
        )
        today = timezone.localdate()
        build_month(employee, today.year, today.month)
    return txn, None
