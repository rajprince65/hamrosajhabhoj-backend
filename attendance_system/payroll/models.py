# src/attendance_system/payroll/models.py
"""
Phase 4: what pay means for an employee — SalaryConfig (the numbers) and
the salary policy (the rules for turning attendance into payable time).
Mirrors the frontend's split between `SalaryConfig` and
`CompanySalaryPolicy` (types/attendance.types.ts) exactly.

Two policy models exist on purpose:

- `CompanySalaryPolicy` is a singleton (one row per host-project install,
  same `get_solo()` pattern as leave.WorkingDaysConfig) holding the
  company-wide default.
- `EmployeeSalaryPolicyOverride` is a OneToOne on Employee where every
  field is nullable. A null field means "use the company default"; a
  set field overrides it for that employee only. `effective_policy()"
  below does the merge, so callers (the policy engine in services.py)
  never have to know overrides exist.

Nothing here computes a payslip — that's payroll/services.py. This file
only stores the inputs.
"""
import uuid

from django.conf import settings
from django.db import models

from attendance_system.common.conf import app_settings
from attendance_system.common.models import BaseModel
from attendance_system.employees.models import Employee


def _default_working_days_per_month() -> int:
    """Historical migration default. Payroll now uses a fixed 30-day basis."""
    return 30


def _default_overtime_multiplier():
    # common.conf.app_settings stores this as a plain float; Django does
    # NOT cast a callable field default's return value to the field's
    # native type until the instance is reloaded from the DB, so an
    # in-memory SalaryConfig right after .create() would otherwise hold
    # a raw float here and break the Decimal-only math in services.py.
    from decimal import Decimal

    return Decimal(str(app_settings.DEFAULT_OVERTIME_MULTIPLIER))


class SalaryType(models.TextChoices):
    """Supported salary calculation bases."""

    DAILY = "daily", "Daily"
    HOURLY = "hourly", "Hourly"


class LateDeductionMode(models.TextChoices):
    """Matches the frontend's `LateDeductionMode` union exactly."""

    NONE = "none", "None"
    HOURS = "hours", "Deduct hours"
    HALF_DAY = "half_day", "Count as half day"


class EarlyLeaveMode(models.TextChoices):
    """Matches the frontend's `EarlyLeaveMode` union exactly."""

    DEDUCT_HOURS = "deduct_hours", "Deduct hours"
    IGNORE = "ignore", "Ignore"


class PersonalLeaveMode(models.TextChoices):
    """Matches the frontend's `PersonalLeaveMode` union exactly."""

    DEDUCT_HOURS = "deduct_hours", "Deduct hours"
    IGNORE = "ignore", "Ignore"


class ContributionScheme(models.TextChoices):
    """Matches the frontend's `ContributionScheme` union."""

    NONE = "none", "None"
    SSF = "ssf", "Social Security Fund"
    PF = "pf", "Provident Fund"


class PolicyFieldsMixin(models.Model):
    """
    The five rule fields shared by `CompanySalaryPolicy` and
    `EmployeeSalaryPolicyOverride`. Pulled into a mixin so the two models
    can't drift out of sync with each other or with the frontend's
    `CompanySalaryPolicy` type.
    """

    salary_type = models.CharField(max_length=20, choices=SalaryType.choices)
    grace_period_minutes = models.PositiveIntegerField(
        help_text="Minutes of lateness tolerated before any late policy kicks in."
    )
    late_deduction = models.CharField(max_length=10, choices=LateDeductionMode.choices)
    early_leave = models.CharField(max_length=20, choices=EarlyLeaveMode.choices)
    personal_leave = models.CharField(max_length=20, choices=PersonalLeaveMode.choices)

    class Meta:
        abstract = True


class CompanySalaryPolicy(BaseModel, PolicyFieldsMixin):
    """
    Company-wide default salary policy. Singleton — exactly one row per
    host-project install, same shape as leave.WorkingDaysConfig.
    Individual employees can override any of these via
    `EmployeeSalaryPolicyOverride`.
    """

    SOLO_ID = uuid.UUID("00000000-0000-0000-0000-0000000000f1")

    tenant = models.ForeignKey(
        getattr(settings, "ATTENDANCE_TENANT_MODEL", "attendance_system_common.Tenant"), null=True, blank=True,
        on_delete=models.CASCADE, related_name="attendance_salary_policies",
    )

    # ---- Labour Act enforcement toggles ----
    # When False the compliance check becomes a warning shown in the UI
    # but no longer blocks saving. Admins can operate outside Labour Act
    # 2074 if their company rules differ.
    enforce_minimum_wage = models.BooleanField(
        default=False,
        help_text=(
            "When True, saving a SalaryConfig below the statutory minimum "
            "wage is blocked. When False, a compliance warning is shown but "
            "the save is allowed."
        ),
    )
    enforce_overtime_floor = models.BooleanField(
        default=False,
        help_text=(
            "When True, the overtime multiplier cannot be set below 1.5x "
            "(Labour Act sec. 29 floor). When False, any multiplier ≥ 1.0 "
            "is allowed and a warning is shown instead."
        ),
    )

    # ---- Minimum attendance qualification (item 12 of the multi-shift
    # review) ----
    # Both are fractions of a shift's scheduled (payable) minutes. Default
    # 0 disables the check entirely — any worked time at all still counts
    # as a full day, exactly matching the behaviour before these fields
    # existed, so turning this on is an opt-in per company.
    min_worked_ratio_for_full_day = models.DecimalField(
        max_digits=4,
        decimal_places=3,
        default=0,
        help_text=(
            "Fraction (0-1) of scheduled minutes that must be worked for a "
            "day to count as a full day. E.g. 0.75 on an 8h shift requires "
            "6h worked. 0 = disabled (any worked time counts as a full day)."
        ),
    )
    min_worked_ratio_for_half_day = models.DecimalField(
        max_digits=4,
        decimal_places=3,
        default=0,
        help_text=(
            "Fraction (0-1) of scheduled minutes that must be worked for a "
            "day to count as at least a half day; below this the day is "
            "unpayable (absent/partial). 0 = disabled."
        ),
    )

    class Meta:
        verbose_name = "company salary policy"
        verbose_name_plural = "company salary policy"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(tenant__isnull=False),
                name="unique_salary_policy_per_tenant",
            )
        ]

    def __str__(self):
        return f"Company salary policy ({self.salary_type})"

    @classmethod
    def get_solo(cls, tenant=None) -> "CompanySalaryPolicy":
        """
        Returns the single company policy row, creating it with sane
        defaults (sourced from common.conf.app_settings, so a host
        project can tune the starting point without a migration) on
        first access.
        """
        defaults = {
                "salary_type": SalaryType.DAILY,
                "grace_period_minutes": app_settings.DEFAULT_GRACE_PERIOD_MINUTES,
                "late_deduction": LateDeductionMode.HOURS,
                "early_leave": EarlyLeaveMode.DEDUCT_HOURS,
                "personal_leave": PersonalLeaveMode.DEDUCT_HOURS,
                "enforce_minimum_wage": False,
                "enforce_overtime_floor": False,
                "min_worked_ratio_for_full_day": 0,
                "min_worked_ratio_for_half_day": 0,
            }
        if tenant is None:
            obj, _created = cls.objects.get_or_create(id=cls.SOLO_ID, defaults=defaults)
        else:
            obj, _created = cls.objects.get_or_create(tenant=tenant, defaults=defaults)
        return obj


class EmployeeSalaryPolicyOverride(BaseModel):
    """
    Per-employee override of the company salary policy. Every rule field
    is nullable — null means "inherit the company default", set means
    "override it for this employee". A row existing at all is just
    "this employee has at least one override configured"; it's fine for
    every field on it to still be null.
    """

    employee = models.OneToOneField(
        Employee, on_delete=models.CASCADE, related_name="salary_policy_override"
    )
    salary_type = models.CharField(
        max_length=20, choices=SalaryType.choices, null=True, blank=True
    )
    grace_period_minutes = models.PositiveIntegerField(null=True, blank=True)
    late_deduction = models.CharField(
        max_length=10, choices=LateDeductionMode.choices, null=True, blank=True
    )
    early_leave = models.CharField(
        max_length=20, choices=EarlyLeaveMode.choices, null=True, blank=True
    )
    personal_leave = models.CharField(
        max_length=20, choices=PersonalLeaveMode.choices, null=True, blank=True
    )

    class Meta:
        verbose_name = "employee salary policy override"

    def __str__(self):
        return f"{self.employee.name}'s salary policy override"

    def effective_policy(self) -> dict:
        """
        Merges this override on top of the company default, field by
        field, and returns a plain dict shaped like `CompanySalaryPolicy`
        (salary_type/grace_period_minutes/late_deduction/early_leave/
        personal_leave) — what payroll/services.py actually consumes.
        """
        company = CompanySalaryPolicy.get_solo(self.employee.tenant)
        fields = [
            "salary_type",
            "grace_period_minutes",
            "late_deduction",
            "early_leave",
            "personal_leave",
        ]
        merged = {
            field: getattr(self, field) if getattr(self, field) is not None else getattr(company, field)
            for field in fields
        }
        # Not overridable per-employee yet — always the company-wide value.
        merged["min_worked_ratio_for_full_day"] = company.min_worked_ratio_for_full_day
        merged["min_worked_ratio_for_half_day"] = company.min_worked_ratio_for_half_day
        return merged


def get_effective_policy(employee: Employee) -> dict:
    """
    The single entry point services.py and views.py should use to get an
    employee's effective salary policy — merges their override (if any)
    on top of the company default. Employees with no override row at all
    simply get the company default outright.
    """
    override = getattr(employee, "salary_policy_override", None)
    if override is not None:
        return override.effective_policy()
    company = CompanySalaryPolicy.get_solo(employee.tenant)
    return {
        "salary_type": company.salary_type,
        "grace_period_minutes": company.grace_period_minutes,
        "late_deduction": company.late_deduction,
        "early_leave": company.early_leave,
        "personal_leave": company.personal_leave,
        "min_worked_ratio_for_full_day": company.min_worked_ratio_for_full_day,
        "min_worked_ratio_for_half_day": company.min_worked_ratio_for_half_day,
    }


class SalaryConfig(BaseModel):
    """
    Per-employee pay figures — matches the frontend's `SalaryConfig` type
    field-for-field. One row per employee; pay differs by person even
    when everyone shares the same salary *policy*.
    """

    employee = models.OneToOneField(
        Employee, on_delete=models.CASCADE, related_name="salary_config"
    )
    # Basic remuneration (Labour Act sec. 106) — base for overtime,
    # SSF/PF, gratuity, and festival allowance.
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2)
    # Dearness allowance — inflation offset, paid on top of basic,
    # excluded from OT/contribution math.
    dearness_allowance = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    overtime_enabled = models.BooleanField(default=True)
    # Multiple of the basic hourly rate paid for overtime. Legal floor is
    # 1.5 (sec. 29) — employers may pay more, never less. Validated (not
    # just defaulted) in the serializer, since this one has a legal floor.
    overtime_multiplier = models.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=_default_overtime_multiplier,
    )
    contribution_scheme = models.CharField(
        max_length=10, choices=ContributionScheme.choices, default=ContributionScheme.NONE
    )
    # Sec. 34 — festival allowance paid before Dashain each year. Accrued
    # monthly here for budgeting; paid separately.
    festival_allowance_enabled = models.BooleanField(default=True)
    # Annual festival allowance amount (NPR), set per employee rather
    # than assumed to always equal one month's basic. Sec. 34 floor is
    # one month's basic salary — employers may set this higher, never
    # lower (checked in services.check_festival_allowance_compliance).
    festival_allowance_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        verbose_name = "salary config"
        verbose_name_plural = "salary configs"

    def __str__(self):
        return f"{self.employee.name}'s salary config"


# --------------------------------------------------------------------
# Phase 5: the salary ledger — what's actually accrued, held and paid
# out per employee over time. Deliberately separate from everything
# above: SalaryConfig/CompanySalaryPolicy describe HOW pay is
# calculated, these describe the running record of what happened with
# that calculated pay.
#
# DailySalaryRecord and MonthlySalarySummary are materialized payroll
# results. SalaryTransaction and SalaryHold represent payment and hold
# events, which are distinct from earned salary.
# --------------------------------------------------------------------


class SalaryTransactionType(models.TextChoices):
    """Matches the frontend's `TransactionType` union exactly."""

    PAYMENT = "payment", "Payment"
    HOLD = "hold", "Hold"
    HOLD_RELEASE = "hold_release", "Hold release"
    # Audit-trail entry, not money movement: logged whenever an admin
    # creates or edits an employee's SalaryConfig (see
    # ledger_services.record_config_update), so the statement shows
    # exactly when pay terms changed and what the payable balance was
    # right after — context for any net-pay jump in the months that
    # follow. `amount` is always 0 for this type; `balance_after` still
    # carries the real payable balance re-derived under the new config.
    CONFIG_UPDATED = "config_updated", "Configuration updated"
    # Festival allowance release — one-time lump-sum per year, released
    # explicitly by an admin via the festival-allowance/release/ endpoint.
    # Distinct from PAYMENT so it can be separately tracked and filtered
    # in the statement. `amount` is the full festival_allowance_amount
    # from the employee's SalaryConfig.
    FESTIVAL_ALLOWANCE_RELEASE = "festival_allowance_release", "Festival allowance release"


class SalaryTransaction(BaseModel):
    """
    One line of the employee's salary statement — a payment made, a hold
    placed, or a hold released. Append-only for PAYMENT/HOLD/HOLD_RELEASE/
    CONFIG_UPDATED — nothing there is ever edited or deleted after creation.
    `balance_after` is stored (not recomputed on read) so the statement
    is self-contained even if totals logic changes later.
    """

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="salary_transactions")
    type = models.CharField(max_length=26, choices=SalaryTransactionType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    balance_after = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Payable balance immediately after this transaction — makes the statement self-contained.",
    )
    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.employee.name} — {self.type} {self.amount}"

class SalaryHold(BaseModel):
    """
    An amount held back from an employee's payable balance. `amount` is
    the CURRENT held total — placing a second hold with the same
    `existing_hold_id` grows this in place (via `add_history`) rather
    than stacking a second active hold, matching the frontend's
    `SalaryHold.history` semantics exactly.
    """

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="salary_holds")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    reason = models.CharField(max_length=255)
    active = models.BooleanField(default=True)
    released_at = models.DateTimeField(null=True, blank=True)
    history = models.JSONField(
        default=list,
        blank=True,
        help_text="Every place/increase event, oldest first: [{'at': iso datetime, 'amount_added': '1234.00'}, ...].",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        status = "active" if self.active else "released"
        return f"{self.employee.name} — hold {self.amount} ({status})"

    def add_history(self, amount, at=None):
        """Appends one place/increase event and grows `amount` to match —
        the single place both `amount` and `history` change together, so
        they can't drift out of sync."""
        from django.utils import timezone as _timezone

        at = at or _timezone.now()
        self.amount = self.amount + amount
        self.history = [*self.history, {"at": at.isoformat(), "amount_added": str(amount)}]


class DailySalaryRecord(BaseModel):
    """Backend-settled payroll result for one employee and local calendar day."""

    class Status(models.TextChoices):
        PROVISIONAL = "provisional", "Provisional"
        FINAL = "final", "Final"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="daily_salary_records")
    date = models.DateField(db_index=True)
    salary_type = models.CharField(max_length=10, choices=SalaryType.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.FINAL)
    worked_minutes = models.PositiveIntegerField(default=0)
    day_credit = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    deduction_hours = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    base_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    deduction_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-date"]
        constraints = [models.UniqueConstraint(fields=["employee", "date"], name="unique_daily_salary_employee_date")]


class MonthlySalarySummary(BaseModel):
    """Materialized monthly salary breakdown built from settled daily rows."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="monthly_salary_summaries")
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    net_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    breakdown = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-year", "-month"]
        constraints = [models.UniqueConstraint(fields=["employee", "year", "month"], name="unique_monthly_salary_employee_month")]


class PayrollCutover(BaseModel):
    """The date from which the materialized salary pipeline starts accruing."""

    key = models.CharField(max_length=20, unique=True, default="main")
    effective_from = models.DateField()
