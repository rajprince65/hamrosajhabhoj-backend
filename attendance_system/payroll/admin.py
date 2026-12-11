from django.contrib import admin

from .models import (
    CompanySalaryPolicy,
    EmployeeSalaryPolicyOverride,
    SalaryConfig,
    SalaryHold,
    SalaryTransaction,
)


@admin.register(CompanySalaryPolicy)
class CompanySalaryPolicyAdmin(admin.ModelAdmin):
    # Singleton — nothing to list/filter meaningfully, but keeping it
    # registered lets HR see/edit it without a dedicated frontend screen.
    list_display = ("salary_type", "grace_period_minutes", "late_deduction", "early_leave", "personal_leave")

    def has_add_permission(self, request):
        # Only ever one row (get_solo()) — block "Add" so nobody
        # accidentally creates a second policy that never gets read.
        return not CompanySalaryPolicy.objects.exists()


@admin.register(SalaryConfig)
class SalaryConfigAdmin(admin.ModelAdmin):
    list_display = (
        "employee",
        "basic_salary",
        "dearness_allowance",
        "contribution_scheme",
        "overtime_enabled",
    )
    list_filter = ("contribution_scheme", "overtime_enabled", "festival_allowance_enabled")
    search_fields = ("employee__name",)
    autocomplete_fields = ("employee",)


@admin.register(EmployeeSalaryPolicyOverride)
class EmployeeSalaryPolicyOverrideAdmin(admin.ModelAdmin):
    list_display = ("employee", "salary_type", "late_deduction", "early_leave", "personal_leave")
    search_fields = ("employee__name",)
    autocomplete_fields = ("employee",)


@admin.register(SalaryTransaction)
class SalaryTransactionAdmin(admin.ModelAdmin):
    # Append-only statement rows — never editable after the fact, so HR
    # can audit but can't quietly rewrite history.
    list_display = ("employee", "type", "amount", "balance_after", "created_at")
    list_filter = ("type",)
    search_fields = ("employee__name", "note")
    autocomplete_fields = ("employee",)
    readonly_fields = ("employee", "type", "amount", "note", "balance_after", "created_at", "updated_at")

    def has_add_permission(self, request):
        # Created only through the ledger service functions (payment/
        # hold/release), which keep balance_after in sync — never by hand.
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SalaryHold)
class SalaryHoldAdmin(admin.ModelAdmin):
    list_display = ("employee", "amount", "reason", "active", "created_at", "released_at")
    list_filter = ("active",)
    search_fields = ("employee__name", "reason")
    autocomplete_fields = ("employee",)
    readonly_fields = ("history",)