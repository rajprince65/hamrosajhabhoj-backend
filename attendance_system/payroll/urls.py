# attendance_system/payroll/urls.py
from django.urls import path

from .views import (
    CompanySalaryPolicyView,
    ClosePayrollDayView,
    EffectivePolicyView,
    FestivalAllowanceReleaseView,
    FestivalAllowanceStatusView,
    RecordPaymentView,
    SalaryBreakdownView,
    SalaryComplianceView,
    SalaryConfigView,
    SalaryHoldListCreateView,
    SalaryHoldReleaseView,
    SalaryLedgerView,
    SalaryPolicyOverrideView,
    SalaryTransactionListView,
)

app_name = "payroll"

urlpatterns = [
    path("payroll/close-day/", ClosePayrollDayView.as_view(), name="close-payroll-day"),
    # ----------------------------------------------------------------
    # Company-wide salary policy (singleton)
    # ----------------------------------------------------------------
    path(
        "payroll/company-policy/",
        CompanySalaryPolicyView.as_view(),
        name="company-salary-policy",
    ),

    # ----------------------------------------------------------------
    # Per-employee salary config & policy override
    # ----------------------------------------------------------------
    path(
        "payroll/employees/<uuid:employee_id>/salary-config/",
        SalaryConfigView.as_view(),
        name="employee-salary-config",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/salary-policy-override/",
        SalaryPolicyOverrideView.as_view(),
        name="employee-salary-policy-override",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/effective-policy/",
        EffectivePolicyView.as_view(),
        name="employee-effective-policy",
    ),

    # ----------------------------------------------------------------
    # Live salary breakdown & compliance checks
    # ----------------------------------------------------------------
    path(
        "payroll/employees/<uuid:employee_id>/salary-breakdown/",
        SalaryBreakdownView.as_view(),
        name="employee-salary-breakdown",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/compliance/",
        SalaryComplianceView.as_view(),
        name="employee-salary-compliance",
    ),

    # ----------------------------------------------------------------
    # Salary ledger — monthly entries + running totals + transactions
    # GET  payroll/employees/<id>/ledger/          → entries + totals combined
    # POST payroll/employees/<id>/ledger/payments/ → record a payment
    # GET/POST payroll/employees/<id>/ledger/holds/ → list or place holds
    # POST payroll/employees/<id>/ledger/holds/<id>/release/ → release hold
    # GET  payroll/employees/<id>/ledger/transactions/ → full statement
    # ----------------------------------------------------------------
    path(
        "payroll/employees/<uuid:employee_id>/ledger/",
        SalaryLedgerView.as_view(),
        name="employee-ledger",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/ledger/payments/",
        RecordPaymentView.as_view(),
        name="employee-ledger-payments",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/ledger/holds/",
        SalaryHoldListCreateView.as_view(),
        name="employee-ledger-holds",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/ledger/holds/<uuid:hold_id>/release/",
        SalaryHoldReleaseView.as_view(),
        name="employee-ledger-hold-release",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/ledger/transactions/",
        SalaryTransactionListView.as_view(),
        name="employee-ledger-transactions",
    ),

    # ----------------------------------------------------------------
    # Festival allowance — admin-triggered one-time-per-year release
    # ----------------------------------------------------------------
    path(
        "payroll/employees/<uuid:employee_id>/festival-allowance/",
        FestivalAllowanceStatusView.as_view(),
        name="employee-festival-allowance-status",
    ),
    path(
        "payroll/employees/<uuid:employee_id>/festival-allowance/release/",
        FestivalAllowanceReleaseView.as_view(),
        name="employee-festival-allowance-release",
    ),
]
