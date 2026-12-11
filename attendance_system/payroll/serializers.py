from datetime import datetime

from django.utils import timezone
from rest_framework import serializers

from attendance_system.attendance.services import format_date_label, format_time_label

from .models import CompanySalaryPolicy, EmployeeSalaryPolicyOverride, SalaryConfig, SalaryHold, SalaryTransaction


class SalaryConfigSerializer(serializers.ModelSerializer):
    """Matches the frontend's `SalaryConfig` type field-for-field."""

    basicSalary = serializers.DecimalField(
        source="basic_salary", max_digits=12, decimal_places=2, coerce_to_string=False
    )
    dearnessAllowance = serializers.DecimalField(
        source="dearness_allowance", max_digits=12, decimal_places=2, coerce_to_string=False
    )
    overtimeEnabled = serializers.BooleanField(source="overtime_enabled")
    overtimeMultiplier = serializers.DecimalField(
        source="overtime_multiplier", max_digits=4, decimal_places=2, coerce_to_string=False
    )
    contributionScheme = serializers.ChoiceField(
        source="contribution_scheme", choices=SalaryConfig._meta.get_field("contribution_scheme").choices
    )
    festivalAllowanceEnabled = serializers.BooleanField(source="festival_allowance_enabled")
    festivalAllowanceAmount = serializers.DecimalField(
        source="festival_allowance_amount", max_digits=12, decimal_places=2, coerce_to_string=False
    )

    class Meta:
        model = SalaryConfig
        fields = [
            "id",
            "basicSalary",
            "dearnessAllowance",
            "overtimeEnabled",
            "overtimeMultiplier",
            "contributionScheme",
            "festivalAllowanceEnabled",
            "festivalAllowanceAmount",
        ]
        read_only_fields = ["id"]

    def validate_overtimeMultiplier(self, value):
        from .models import CompanySalaryPolicy
        from .services import is_overtime_multiplier_compliant

        employee = self.context.get("employee")
        policy = CompanySalaryPolicy.get_solo(employee.tenant if employee else None)
        # Only hard-block when the admin has switched enforcement on.
        # When enforce_overtime_floor=False (default) the compliance
        # endpoint shows a warning but the save still goes through.
        if policy.enforce_overtime_floor and not is_overtime_multiplier_compliant(value):
            raise serializers.ValidationError(
                "Overtime multiplier cannot be below the Labour Act sec. 29 floor of 1.5x "
                "(enforcement is ON in company salary policy)."
            )
        return value

    def create(self, validated_data):
        employee = self.context["employee"]
        return SalaryConfig.objects.create(employee=employee, **validated_data)

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class CompanySalaryPolicySerializer(serializers.ModelSerializer):
    """The singleton company-wide default policy."""

    salaryType = serializers.ChoiceField(
        source="salary_type", choices=CompanySalaryPolicy._meta.get_field("salary_type").choices
    )
    gracePeriodMinutes = serializers.IntegerField(source="grace_period_minutes")
    lateDeduction = serializers.ChoiceField(
        source="late_deduction", choices=CompanySalaryPolicy._meta.get_field("late_deduction").choices
    )
    earlyLeave = serializers.ChoiceField(
        source="early_leave", choices=CompanySalaryPolicy._meta.get_field("early_leave").choices
    )
    personalLeave = serializers.ChoiceField(
        source="personal_leave", choices=CompanySalaryPolicy._meta.get_field("personal_leave").choices
    )
    enforceMinimumWage = serializers.BooleanField(source="enforce_minimum_wage", required=False)
    enforceOvertimeFloor = serializers.BooleanField(source="enforce_overtime_floor", required=False)
    minWorkedRatioForFullDay = serializers.DecimalField(
        source="min_worked_ratio_for_full_day",
        max_digits=4,
        decimal_places=3,
        coerce_to_string=False,
        required=False,
    )
    minWorkedRatioForHalfDay = serializers.DecimalField(
        source="min_worked_ratio_for_half_day",
        max_digits=4,
        decimal_places=3,
        coerce_to_string=False,
        required=False,
    )

    class Meta:
        model = CompanySalaryPolicy
        fields = [
            "salaryType",
            "gracePeriodMinutes",
            "lateDeduction",
            "earlyLeave",
            "personalLeave",
            "enforceMinimumWage",
            "enforceOvertimeFloor",
            "minWorkedRatioForFullDay",
            "minWorkedRatioForHalfDay",
        ]

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class EmployeeSalaryPolicyOverrideSerializer(serializers.ModelSerializer):
    """
    Per-employee override. Every field is optional/nullable — omit a
    field (or send null) to fall back to the company default for that
    field. `GET` returns the raw override rows (nulls included); use the
    `/effective/` action for the already-merged policy.
    """

    salaryType = serializers.ChoiceField(
        source="salary_type",
        choices=CompanySalaryPolicy._meta.get_field("salary_type").choices,
        required=False,
        allow_null=True,
    )
    gracePeriodMinutes = serializers.IntegerField(
        source="grace_period_minutes", required=False, allow_null=True
    )
    lateDeduction = serializers.ChoiceField(
        source="late_deduction",
        choices=CompanySalaryPolicy._meta.get_field("late_deduction").choices,
        required=False,
        allow_null=True,
    )
    earlyLeave = serializers.ChoiceField(
        source="early_leave",
        choices=CompanySalaryPolicy._meta.get_field("early_leave").choices,
        required=False,
        allow_null=True,
    )
    personalLeave = serializers.ChoiceField(
        source="personal_leave",
        choices=CompanySalaryPolicy._meta.get_field("personal_leave").choices,
        required=False,
        allow_null=True,
    )

    class Meta:
        model = EmployeeSalaryPolicyOverride
        fields = ["salaryType", "gracePeriodMinutes", "lateDeduction", "earlyLeave", "personalLeave"]

    def create(self, validated_data):
        employee = self.context["employee"]
        return EmployeeSalaryPolicyOverride.objects.create(employee=employee, **validated_data)

    def update(self, instance, validated_data):
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance


class EffectivePolicySerializer(serializers.Serializer):
    """Read-only: the merged company-default + employee-override result
    from payroll.models.get_effective_policy — what the policy engine
    actually consumes."""

    salaryType = serializers.CharField(source="salary_type")
    gracePeriodMinutes = serializers.IntegerField(source="grace_period_minutes")
    lateDeduction = serializers.CharField(source="late_deduction")
    earlyLeave = serializers.CharField(source="early_leave")
    personalLeave = serializers.CharField(source="personal_leave")
    minWorkedRatioForFullDay = serializers.DecimalField(
        source="min_worked_ratio_for_full_day", max_digits=4, decimal_places=3, coerce_to_string=False, required=False
    )
    minWorkedRatioForHalfDay = serializers.DecimalField(
        source="min_worked_ratio_for_half_day", max_digits=4, decimal_places=3, coerce_to_string=False, required=False
    )


class SalaryBreakdownSerializer(serializers.Serializer):
    """
    Read-only: matches the frontend's `SalaryBreakdown` type
    field-for-field. Never backed by a model — this is the computed
    output of services.compute_salary_breakdown_with_policy, serialized
    straight from the dict it returns.
    """

    fullDaysWorked = serializers.DecimalField(source="full_days_worked", max_digits=6, decimal_places=2, coerce_to_string=False)
    halfDays = serializers.IntegerField(source="half_days")
    halfDaysEquivalent = serializers.DecimalField(source="half_days_equivalent", max_digits=6, decimal_places=2, coerce_to_string=False)
    paidHolidays = serializers.IntegerField(source="paid_holidays")
    paidLeave = serializers.IntegerField(source="paid_leave")
    unpaidLeaveExcluded = serializers.IntegerField(source="unpaid_leave_excluded")
    payableDays = serializers.DecimalField(source="payable_days", max_digits=6, decimal_places=2, coerce_to_string=False)
    salaryType = serializers.CharField(source="salary_type")
    # Hourly employees only (null for daily): hours actually paid, after 30-minute flooring.
    payableHours = serializers.DecimalField(
        source="payable_hours", max_digits=7, decimal_places=2, coerce_to_string=False, allow_null=True
    )
    totalPayableHours = serializers.DecimalField(
        source="total_payable_hours", max_digits=7, decimal_places=2, coerce_to_string=False, allow_null=True, required=False
    )
    salaryBasisDays = serializers.IntegerField(source="salary_basis_days", required=False)
    employmentPeriodStart = serializers.DateField(source="employment_period_start", required=False, allow_null=True)
    employmentPeriodEnd = serializers.DateField(source="employment_period_end", required=False, allow_null=True)
    employmentDays = serializers.IntegerField(source="employment_days", required=False, allow_null=True)
    perDayRate = serializers.DecimalField(source="per_day_rate", max_digits=12, decimal_places=2, coerce_to_string=False)
    # basePay = regularPay + paidDaysPay
    regularPay = serializers.DecimalField(source="regular_pay", max_digits=12, decimal_places=2, coerce_to_string=False)
    paidDaysPay = serializers.DecimalField(source="paid_days_pay", max_digits=12, decimal_places=2, coerce_to_string=False)
    basePay = serializers.DecimalField(source="base_pay", max_digits=12, decimal_places=2, coerce_to_string=False)
    # Rate the hourly engine pays at: (basic + dearness) / (30 × hrs/day).
    regularHourlyRate = serializers.DecimalField(source="regular_hourly_rate", max_digits=12, decimal_places=2, coerce_to_string=False)
    # Basic-only hourly rate: used for overtime and unworked-time deductions.
    hourlyRate = serializers.DecimalField(source="hourly_rate", max_digits=12, decimal_places=2, coerce_to_string=False)
    overtimeRate = serializers.DecimalField(source="overtime_rate", max_digits=12, decimal_places=2, coerce_to_string=False)
    overtimeHoursLogged = serializers.DecimalField(source="overtime_hours_logged", max_digits=6, decimal_places=2, coerce_to_string=False)
    overtimeHoursPayable = serializers.DecimalField(source="overtime_hours_payable", max_digits=6, decimal_places=2, coerce_to_string=False)
    overtimeHoursOverCap = serializers.DecimalField(source="overtime_hours_over_cap", max_digits=6, decimal_places=2, coerce_to_string=False)
    overtimePay = serializers.DecimalField(source="overtime_pay", max_digits=12, decimal_places=2, coerce_to_string=False)
    grossSalary = serializers.DecimalField(source="gross_salary", max_digits=12, decimal_places=2, coerce_to_string=False)
    employeeContribution = serializers.DecimalField(source="employee_contribution", max_digits=12, decimal_places=2, coerce_to_string=False)
    employerContribution = serializers.DecimalField(source="employer_contribution", max_digits=12, decimal_places=2, coerce_to_string=False)
    festivalAllowancePaid = serializers.DecimalField(source="festival_allowance_paid", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    netSalary = serializers.DecimalField(source="net_salary", max_digits=12, decimal_places=2, coerce_to_string=False)
    finalSalary = serializers.DecimalField(source="final_salary", max_digits=12, decimal_places=2, coerce_to_string=False)
    minimumWageCompliant = serializers.BooleanField(source="minimum_wage_compliant")
    minimumWageShortfall = serializers.DecimalField(source="minimum_wage_shortfall", max_digits=12, decimal_places=2, coerce_to_string=False)
    festivalAllowanceShortfall = serializers.DecimalField(source="festival_allowance_shortfall", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    overtimeMultiplierCompliant = serializers.BooleanField(source="overtime_multiplier_compliant", required=False)
    policyDeductionHours = serializers.DecimalField(source="policy_deduction_hours", max_digits=6, decimal_places=2, coerce_to_string=False)
    policyDeductionAmount = serializers.DecimalField(source="policy_deduction_amount", max_digits=12, decimal_places=2, coerce_to_string=False)


class ComplianceCheckSerializer(serializers.Serializer):
    """Shared shape for the minimum-wage and festival-allowance compliance checks."""

    compliant = serializers.BooleanField()
    shortfall = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=False)


# --------------------------------------------------------------------
# Phase 5 — salary ledger
# --------------------------------------------------------------------


class PayPeriodAttendanceSummarySerializer(serializers.Serializer):
    """Matches the frontend's `PayPeriodAttendanceSummary` type exactly — nested inside a MonthlyLedgerEntry."""

    fullDaysWorked = serializers.DecimalField(source="full_days_worked", max_digits=6, decimal_places=2, coerce_to_string=False)
    halfDays = serializers.IntegerField(source="half_days")
    paidHolidays = serializers.IntegerField(source="paid_holidays")
    paidLeaveDays = serializers.IntegerField(source="paid_leave_days")
    unpaidLeaveDays = serializers.IntegerField(source="unpaid_leave_days")
    overtimeHours = serializers.DecimalField(source="overtime_hours", max_digits=6, decimal_places=2, coerce_to_string=False)
    payableHours = serializers.DecimalField(
        source="payable_hours", max_digits=7, decimal_places=2, coerce_to_string=False, required=False, allow_null=True
    )


class MonthlyLedgerEntrySerializer(serializers.Serializer):
    """
    Read-only: matches the frontend's `MonthlyLedgerEntry` type. Never
    backed by a model — this is a plain dict computed live by
    ledger_services.list_monthly_ledger_entries, serialized straight
    from what it returns.
    """

    id = serializers.CharField()
    employeeId = serializers.CharField(source="employee_id")
    month = serializers.CharField()
    isCurrentMonth = serializers.BooleanField(source="is_current_month")
    daysElapsed = serializers.IntegerField(source="days_elapsed")
    dailySalary = serializers.DecimalField(source="daily_salary", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    # Net pay is read from the persisted monthly summary.
    netPay = serializers.DecimalField(source="net_pay", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    festivalAllowancePaid = serializers.DecimalField(source="festival_allowance_paid", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    paidStatus = serializers.CharField(source="paid_status")
    attendanceSummary = PayPeriodAttendanceSummarySerializer(source="attendance_summary")
    breakdown = SalaryBreakdownSerializer(required=False)


class SalaryLedgerTotalsSerializer(serializers.Serializer):
    """Read-only: matches the frontend's `SalaryLedgerTotals` type."""

    totalAccumulated = serializers.DecimalField(source="total_accumulated", max_digits=12, decimal_places=2, coerce_to_string=False)
    totalPaid = serializers.DecimalField(source="total_paid", max_digits=12, decimal_places=2, coerce_to_string=False)
    totalHeld = serializers.DecimalField(source="total_held", max_digits=12, decimal_places=2, coerce_to_string=False)
    totalPayable = serializers.DecimalField(source="total_payable", max_digits=12, decimal_places=2, coerce_to_string=False)
    todayDailySalary = serializers.DecimalField(source="today_daily_salary", max_digits=12, decimal_places=2, coerce_to_string=False, required=False)
    asOfDate = serializers.CharField(source="as_of_date")
    asOfTime = serializers.CharField(source="as_of_time")



class SalaryTransactionSerializer(serializers.ModelSerializer):
    """Matches the frontend's `SalaryTransaction` type field-for-field."""

    employeeId = serializers.CharField(source="employee_id", read_only=True)
    date = serializers.SerializerMethodField()
    time = serializers.SerializerMethodField()
    balanceAfter = serializers.DecimalField(
        source="balance_after", max_digits=12, decimal_places=2, coerce_to_string=False, read_only=True
    )

    class Meta:
        model = SalaryTransaction
        fields = ["id", "employeeId", "type", "amount", "date", "time", "note", "balanceAfter"]
        read_only_fields = fields

    def get_date(self, obj):
        return format_date_label(timezone.localtime(obj.created_at).date())

    def get_time(self, obj):
        return format_time_label(obj.created_at)


class SalaryHoldHistoryEntrySerializer(serializers.Serializer):
    """One place/increase event inside a SalaryHold's `history` list."""

    date = serializers.SerializerMethodField()
    time = serializers.SerializerMethodField()
    amountAdded = serializers.SerializerMethodField()

    def get_date(self, obj):
        return format_date_label(timezone.localtime(datetime.fromisoformat(obj["at"])).date())

    def get_time(self, obj):
        return format_time_label(datetime.fromisoformat(obj["at"]))

    def get_amountAdded(self, obj):
        return float(obj["amount_added"])


class SalaryHoldSerializer(serializers.ModelSerializer):
    """Matches the frontend's `SalaryHold` type field-for-field."""

    employeeId = serializers.CharField(source="employee_id", read_only=True)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, coerce_to_string=False, read_only=True)
    createdDate = serializers.SerializerMethodField()
    createdTime = serializers.SerializerMethodField()
    releasedDate = serializers.SerializerMethodField()
    releasedTime = serializers.SerializerMethodField()
    history = serializers.SerializerMethodField()

    class Meta:
        model = SalaryHold
        fields = ["id", "employeeId", "amount", "reason", "createdDate", "createdTime", "active", "releasedDate", "releasedTime", "history"]
        read_only_fields = fields

    def get_createdDate(self, obj):
        return format_date_label(timezone.localtime(obj.created_at).date())

    def get_createdTime(self, obj):
        return format_time_label(obj.created_at)

    def get_releasedDate(self, obj):
        return format_date_label(timezone.localtime(obj.released_at).date()) if obj.released_at else None

    def get_releasedTime(self, obj):
        return format_time_label(obj.released_at) if obj.released_at else None

    def get_history(self, obj):
        return SalaryHoldHistoryEntrySerializer(obj.history, many=True).data


class RecordPaymentInputSerializer(serializers.Serializer):
    """POST body for placing a payment against the payable balance."""

    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    note = serializers.CharField(required=False, allow_blank=True, default="")


class PlaceOrIncreaseHoldInputSerializer(serializers.Serializer):
    """POST body for placing a new hold, or growing an existing one via `existingHoldId`."""

    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    existingHoldId = serializers.UUIDField(required=False, allow_null=True, default=None)
