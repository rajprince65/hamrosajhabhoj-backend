# attendance_system/payroll/views.py
"""
Payroll API views.

URL layout (all mounted under api/ in config/urls.py):

  Salary config & policy
  ─────────────────────
  GET/PATCH  payroll/company-policy/
  GET/PUT/PATCH  payroll/employees/<uuid>/salary-config/
  GET/PUT/PATCH  payroll/employees/<uuid>/salary-policy-override/
  GET        payroll/employees/<uuid>/effective-policy/
  GET        payroll/employees/<uuid>/salary-breakdown/?start=&end=
  GET        payroll/employees/<uuid>/compliance/

  Salary ledger
  ─────────────
  GET        payroll/employees/<uuid>/ledger/
  POST       payroll/employees/<uuid>/ledger/payments/
  GET/POST   payroll/employees/<uuid>/ledger/holds/
  POST       payroll/employees/<uuid>/ledger/holds/<uuid>/release/
  GET        payroll/employees/<uuid>/ledger/transactions/
  GET/POST   payroll/employees/<uuid>/festival-allowance/
  POST       payroll/employees/<uuid>/festival-allowance/release/

All mutating endpoints are thin: validate → call service → return result.
Real logic lives in services.py and ledger_services.py.

Permissions: GET endpoints require "attendance.view"; mutating endpoints
require "attendance.manage" — enforced via TenantPayrollAPIView.get_permissions.
"""
from datetime import date
from uuid import UUID

from rest_framework import status as http_status
from rest_framework.response import Response
from rest_framework.views import APIView
from django.utils import timezone

from attendance_system.common.permissions import AttendanceManagePermission, AttendanceReadPermission
from attendance_system.common.tenancy import employees_for_request, tenant_for_request

from . import ledger_services, services
from .daily_engine import build_month, settle_day
from .models import (
    CompanySalaryPolicy,
    EmployeeSalaryPolicyOverride,
    SalaryConfig,
    SalaryHold,
    SalaryTransaction,
    get_effective_policy,
)
from .serializers import (
    CompanySalaryPolicySerializer,
    EffectivePolicySerializer,
    EmployeeSalaryPolicyOverrideSerializer,
    MonthlyLedgerEntrySerializer,
    PlaceOrIncreaseHoldInputSerializer,
    RecordPaymentInputSerializer,
    SalaryBreakdownSerializer,
    SalaryConfigSerializer,
    SalaryHoldSerializer,
    SalaryLedgerTotalsSerializer,
    SalaryTransactionSerializer,
)


# ------------------------------------------------------------------ #
# Shared helpers                                                      #
# ------------------------------------------------------------------ #

def _get_employee(employee_id, request):
    """
    Returns the Employee for `employee_id` or None.
    Mirrors the same helper in attendance.views and leave.views.
    """
    return employees_for_request(request).filter(pk=employee_id).select_related(
        "salary_config", "salary_policy_override"
    ).prefetch_related("work_schedules").first()


def _employee_or_404(employee_id, request):
    """Returns (employee, None) or (None, 404 Response)."""
    emp = _get_employee(employee_id, request)
    if emp is None:
        return None, Response(
            {"detail": "Employee not found."},
            status=http_status.HTTP_404_NOT_FOUND,
        )
    return emp, None


class TenantPayrollAPIView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [AttendanceReadPermission()]
        return [AttendanceManagePermission()]


def _parse_date(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


# ------------------------------------------------------------------ #
# Phase 4 — company salary policy (singleton)                        #
# ------------------------------------------------------------------ #

class CompanySalaryPolicyView(TenantPayrollAPIView):
    """
    GET  /api/payroll/company-policy/   — read the company-wide defaults.
    PATCH /api/payroll/company-policy/  — update any subset of fields.

    This is the singleton row every employee inherits unless they have an
    EmployeeSalaryPolicyOverride that overrides a specific field.
    Matches the frontend's `CompanySalaryPolicy` type exactly.
    """

    def get(self, request):
        policy = CompanySalaryPolicy.get_solo(tenant_for_request(request))
        return Response(CompanySalaryPolicySerializer(policy).data)

    def patch(self, request):
        policy = CompanySalaryPolicy.get_solo(tenant_for_request(request))
        serializer = CompanySalaryPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


# ------------------------------------------------------------------ #
# Phase 4 — per-employee salary config                               #
# ------------------------------------------------------------------ #

class SalaryConfigView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/salary-config/
      — Returns the employee's SalaryConfig, or 404 if none set up yet.

    PUT /api/payroll/employees/<uuid>/salary-config/
      — Creates (if none exists) or fully replaces the config.

    PATCH /api/payroll/employees/<uuid>/salary-config/
      — Partial update of any SalaryConfig fields.

    Matches the frontend's `SalaryConfig` type and backs the salary
    configuration panel in the employee detail page.
    """

    def _get_or_none(self, employee):
        return SalaryConfig.objects.filter(employee=employee).first()

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        config = self._get_or_none(employee)
        if config is None:
            return Response(
                {"detail": "No salary configuration found for this employee."},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response(SalaryConfigSerializer(config).data)

    def post(self, request, employee_id):
        return self.put(request, employee_id)

    def put(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        config = self._get_or_none(employee)
        # Snapshot the pay-affecting fields BEFORE the save — this is the
        # only point where "what it used to be" is still available to
        # diff against once the serializer writes the new values.
        before = ledger_services.config_snapshot(config)
        is_create = config is None

        if config is None:
            serializer = SalaryConfigSerializer(
                data=request.data, context={"employee": employee}
            )
            serializer.is_valid(raise_exception=True)
            instance = serializer.save()
            # Refresh the cached reverse OneToOne on `employee` so the
            # ledger totals computed just below (via record_config_update)
            # see the config that was just created, not the None cached
            # by the earlier select_related() in _get_employee.
            employee.salary_config = instance
            status_code = http_status.HTTP_201_CREATED
        else:
            serializer = SalaryConfigSerializer(
                config, data=request.data, context={"employee": employee}
            )
            serializer.is_valid(raise_exception=True)
            instance = serializer.save()
            status_code = http_status.HTTP_200_OK

        changes = [] if is_create else ledger_services.diff_salary_config(before, instance)
        ledger_services.record_config_update(employee, changes, created=is_create)

        return Response(SalaryConfigSerializer(instance).data, status=status_code)

    def patch(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        config = self._get_or_none(employee)
        if config is None:
            return Response(
                {"detail": "No salary configuration found for this employee."},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        before = ledger_services.config_snapshot(config)
        serializer = SalaryConfigSerializer(
            config, data=request.data, partial=True, context={"employee": employee}
        )
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()

        changes = ledger_services.diff_salary_config(before, instance)
        ledger_services.record_config_update(employee, changes, created=False)

        return Response(SalaryConfigSerializer(instance).data)


# ------------------------------------------------------------------ #
# Phase 4 — per-employee salary policy override                      #
# ------------------------------------------------------------------ #

class SalaryPolicyOverrideView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/salary-policy-override/
      — Returns the raw override row (nulls = "inherit company default").
        Returns {} if no override row exists yet (not a 404, since that
        just means the employee fully inherits the company policy).

    PUT /api/payroll/employees/<uuid>/salary-policy-override/
      — Creates or fully replaces the override.

    PATCH /api/payroll/employees/<uuid>/salary-policy-override/
      — Partial update. Send null for a field to stop overriding it.
    """

    def _get_or_none(self, employee):
        return EmployeeSalaryPolicyOverride.objects.filter(employee=employee).first()

    def _save_override(self, employee, serializer):
        """Persist the validated override fields directly for both PUT and PATCH."""
        instance, _ = EmployeeSalaryPolicyOverride.objects.update_or_create(
            employee=employee,
            defaults=serializer.validated_data,
        )
        instance.refresh_from_db()
        return instance

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        override = self._get_or_none(employee)
        if override is None:
            # No override at all — employee inherits the company default.
            # Return an empty dict so the frontend can distinguish "no
            # override" (empty) from "override exists but has nulls".
            return Response({})
        return Response(EmployeeSalaryPolicyOverrideSerializer(override).data)

    def put(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        override = self._get_or_none(employee)
        if override is None:
            serializer = EmployeeSalaryPolicyOverrideSerializer(
                data=request.data, context={"employee": employee}
            )
            serializer.is_valid(raise_exception=True)
            instance = self._save_override(employee, serializer)
            return Response(
                EmployeeSalaryPolicyOverrideSerializer(instance).data,
                status=http_status.HTTP_201_CREATED,
            )
        serializer = EmployeeSalaryPolicyOverrideSerializer(
            override, data=request.data, context={"employee": employee}
        )
        serializer.is_valid(raise_exception=True)
        instance = self._save_override(employee, serializer)
        return Response(EmployeeSalaryPolicyOverrideSerializer(instance).data)

    def patch(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        override = self._get_or_none(employee)
        if override is None:
            # Treat PATCH-with-no-existing-row as a create, same as PUT —
            # avoids a surprising 404 when the admin just wants to set one
            # override field without caring whether a row exists.
            serializer = EmployeeSalaryPolicyOverrideSerializer(
                data=request.data, context={"employee": employee}
            )
            serializer.is_valid(raise_exception=True)
            instance = self._save_override(employee, serializer)
            return Response(
                EmployeeSalaryPolicyOverrideSerializer(instance).data,
                status=http_status.HTTP_201_CREATED,
            )
        serializer = EmployeeSalaryPolicyOverrideSerializer(
            override, data=request.data, partial=True, context={"employee": employee}
        )
        serializer.is_valid(raise_exception=True)
        instance = self._save_override(employee, serializer)
        return Response(EmployeeSalaryPolicyOverrideSerializer(instance).data)


# ------------------------------------------------------------------ #
# Phase 4 — effective (merged) policy read-only view                 #
# ------------------------------------------------------------------ #

class EffectivePolicyView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/effective-policy/

    Returns the already-merged company-default + per-employee-override
    policy that the salary engine actually consumes (via
    payroll.models.get_effective_policy). Read-only — edit via
    CompanySalaryPolicyView or SalaryPolicyOverrideView.
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        policy = get_effective_policy(employee)
        return Response(EffectivePolicySerializer(policy).data)


# ------------------------------------------------------------------ #
# Phase 4 — live salary breakdown for a date range                   #
# ------------------------------------------------------------------ #

class SalaryBreakdownView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/salary-breakdown/
        ?start=YYYY-MM-DD&end=YYYY-MM-DD

    Returns a persisted monthly summary by default or for ?month=YYYY-MM.
    Explicit ?start=&end= remains available for administrative previews.
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        config = getattr(employee, "salary_config", None)
        if config is None:
            return Response(
                {"detail": "This employee has no salary configuration set up yet."},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        schedule, all_schedules = services.get_employee_schedules(employee)
        if schedule is None:
            return Response(
                {"detail": "This employee has no work schedule set up yet."},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        # Stored daily settlements are the source for the monthly display.
        month_key = request.query_params.get("month")
        if month_key is None and not request.query_params.get("start") and not request.query_params.get("end"):
            today = timezone.localdate()
            month_key = f"{today.year:04d}-{today.month:02d}"
        if month_key:
            try:
                if len(month_key) != 7 or month_key[4] != "-":
                    raise ValueError
                year, month = int(month_key[:4]), int(month_key[5:])
                if not 1 <= month <= 12:
                    raise ValueError
            except (ValueError, TypeError):
                return Response({"detail": "month must use YYYY-MM format."}, status=http_status.HTTP_400_BAD_REQUEST)
            summary, error = build_month(employee, year, month)
            if error:
                return Response({"detail": error}, status=http_status.HTTP_422_UNPROCESSABLE_ENTITY)
            return Response(SalaryBreakdownSerializer(summary.breakdown).data)

        today = timezone.localdate()
        start = _parse_date(request.query_params.get("start")) or today.replace(day=1)
        end = _parse_date(request.query_params.get("end")) or today

        if end < start:
            start, end = end, start

        policy = get_effective_policy(employee)
        facts = services.get_daily_facts_for_period(employee.id, start, end)
        breakdown = services.compute_salary_breakdown_with_policy(
            config, schedule, policy, facts,
            period_start=start, period_end=end,
            all_schedules=all_schedules,
        )
        return Response(SalaryBreakdownSerializer(breakdown).data)


class ClosePayrollDayView(TenantPayrollAPIView):
    """Admin endpoint to idempotently recalculate one employee's day."""

    def post(self, request):
        employee_id = request.data.get("employeeId")
        target_text = request.data.get("date")
        if not employee_id or not target_text:
            return Response({"detail": "employeeId and date are required."}, status=http_status.HTTP_400_BAD_REQUEST)
        try:
            employee_id = UUID(str(employee_id))
        except (TypeError, ValueError, AttributeError):
            return Response({"detail": "employeeId must be a valid UUID."}, status=http_status.HTTP_400_BAD_REQUEST)
        try:
            target_date = date.fromisoformat(target_text)
        except (TypeError, ValueError):
            return Response({"detail": "date must use YYYY-MM-DD format."}, status=http_status.HTTP_400_BAD_REQUEST)
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        record, error = settle_day(employee, target_date)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_422_UNPROCESSABLE_ENTITY)
        summary, error = build_month(employee, target_date.year, target_date.month)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response({"date": target_date.isoformat(), "status": record.status, "netPay": record.net_pay, "monthNetPay": summary.net_pay})


# ------------------------------------------------------------------ #
# Phase 4 — compliance checks                                        #
# ------------------------------------------------------------------ #

class SalaryComplianceView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/compliance/

    Returns compliance checks and company policy enforcement flags:
      - minimumWage: whether basic+dearness meets statutory minimum
      - festivalAllowance: whether configured annual amount meets sec. 34 floor
      - enforceMinimumWage: boolean indicating if admin set this as strict requirement
      - enforceOvertimeFloor: boolean indicating if admin set 1.5x as strict requirement
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        config = getattr(employee, "salary_config", None)
        if config is None:
            return Response(
                {"detail": "This employee has no salary configuration set up yet."},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )
        company_policy = CompanySalaryPolicy.get_solo(tenant_for_request(request))
        return Response(
            {
                "minimumWage": services.check_minimum_wage_compliance(config),
                "festivalAllowance": services.check_festival_allowance_compliance(config),
                "enforceMinimumWage": company_policy.enforce_minimum_wage,
                "enforceOvertimeFloor": company_policy.enforce_overtime_floor,
            }
        )


# ------------------------------------------------------------------ #
# Phase 5 — salary ledger (monthly entries + totals)                 #
# ------------------------------------------------------------------ #

class SalaryLedgerView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/ledger/?months=6

    Returns two keys matching useSalaryLedger.ts's `months` + `totals`:
      - `entries`  — list of MonthlyLedgerEntry (newest first, up to
                     `months` recent months, defaults to
                     app_settings.SALARY_LEDGER_MONTHS = 6).
      - `totals`   — SalaryLedgerTotals (accumulated / paid / held /
                     payable, always derived live, never stale).

    Requires a SalaryConfig to exist; returns 422 if missing.
    Each entry carries the full `breakdown` the engine produced; the UI
    shows it as-is and never recomputes.
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        try:
            months_param = int(request.query_params.get("months", 0)) or None
        except (TypeError, ValueError):
            months_param = None

        entries, error = ledger_services.list_monthly_ledger_entries(employee, months_param)
        if error:
            return Response(
                {"detail": error},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        totals, error = ledger_services.compute_salary_ledger_totals(employee)
        if error:
            return Response(
                {"detail": error},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        return Response(
            {
                "entries": MonthlyLedgerEntrySerializer(entries, many=True).data,
                "totals": SalaryLedgerTotalsSerializer(totals).data,
            }
        )



# ------------------------------------------------------------------ #
# Phase 5 — record a salary payment                                  #
# ------------------------------------------------------------------ #

class RecordPaymentView(TenantPayrollAPIView):
    """
    POST /api/payroll/employees/<uuid>/ledger/payments/

    Body: { "amount": <number>, "note": "<string>" }

    Pays out `amount` against the employee's current payable balance and
    appends it to the transaction statement. Fails if `amount` exceeds
    the current payable balance (validated in ledger_services.record_payment).

    Returns the newly created SalaryTransaction on success.
    """

    def post(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        serializer = RecordPaymentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        txn, error = ledger_services.record_payment(
            employee, data["amount"], data.get("note", "")
        )
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)

        return Response(
            SalaryTransactionSerializer(txn).data,
            status=http_status.HTTP_201_CREATED,
        )


# ------------------------------------------------------------------ #
# Phase 5 — salary holds                                             #
# ------------------------------------------------------------------ #

class SalaryHoldListCreateView(TenantPayrollAPIView):
    """
    GET  /api/payroll/employees/<uuid>/ledger/holds/
      — Lists all holds (active + released) for this employee, newest
        first. Matches useSalaryLedger.ts's `holds` state.

    POST /api/payroll/employees/<uuid>/ledger/holds/
      Body: { "amount": <number>, "reason": "<string>",
              "existingHoldId": "<uuid> | null" }
      — Places a new hold, or grows an existing active hold in place when
        `existingHoldId` is given. Matches `placeOrIncreaseHold` exactly.
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        holds = SalaryHold.objects.filter(employee=employee).order_by("-created_at")
        return Response(SalaryHoldSerializer(holds, many=True).data)

    def post(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        serializer = PlaceOrIncreaseHoldInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        hold, error = ledger_services.place_or_increase_hold(
            employee,
            data["amount"],
            data.get("reason", ""),
            existing_hold_id=data.get("existingHoldId"),
        )
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)

        return Response(
            SalaryHoldSerializer(hold).data,
            status=http_status.HTTP_201_CREATED,
        )


class SalaryHoldReleaseView(TenantPayrollAPIView):
    """
    POST /api/payroll/employees/<uuid>/ledger/holds/<uuid:hold_id>/release/

    Releases an active hold (marks it inactive, stamps `released_at`,
    creates a `hold_release` transaction). Returns the released SalaryHold.
    Fails with 400 if the hold is already inactive or belongs to a
    different employee.
    """

    def post(self, request, employee_id, hold_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        hold, error = ledger_services.release_hold(employee, hold_id)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)

        return Response(SalaryHoldSerializer(hold).data)


# ------------------------------------------------------------------ #
# Phase 5 — transaction statement                                    #
# ------------------------------------------------------------------ #

class SalaryTransactionListView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/ledger/transactions/

    Full transaction history for one employee (payments, holds,
    hold-releases), newest first. Matches useSalaryLedger.ts's
    `transactions` state — the running statement shown under the ledger
    totals card.
    """

    def get(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err
        txns = SalaryTransaction.objects.filter(employee=employee).order_by("-created_at")
        return Response(SalaryTransactionSerializer(txns, many=True).data)


# ------------------------------------------------------------------ #
# Festival allowance release (admin-triggered, one-time per year)    #
# ------------------------------------------------------------------ #

class FestivalAllowanceReleaseView(TenantPayrollAPIView):
    """
    POST /api/payroll/employees/<uuid>/festival-allowance/release/

    Body: { "note": "<optional string>" }

    Releases the festival allowance as a one-time lump-sum for this
    employee. The amount is taken from their SalaryConfig.festival_allowance_amount.
    Festival allowance is NOT accrued monthly — it must be explicitly
    released by an admin once a year (before Dashain or the company's
    chosen festival date per Nepal Labour Act sec. 34).

    Returns the created SalaryTransaction on success.
    Fails with 400 if:
      - The employee has no SalaryConfig.
      - Festival allowance is disabled.
      - The configured amount is zero.
    """

    def post(self, request, employee_id):
        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        note = request.data.get("note", "")
        txn, error = ledger_services.release_festival_allowance(employee, note=note)
        if error:
            return Response({"detail": error}, status=http_status.HTTP_400_BAD_REQUEST)

        return Response(
            SalaryTransactionSerializer(txn).data,
            status=http_status.HTTP_201_CREATED,
        )


class FestivalAllowanceStatusView(TenantPayrollAPIView):
    """
    GET /api/payroll/employees/<uuid>/festival-allowance/

    Returns the festival allowance config and how many times it has
    been released this calendar year for this employee.
    """

    def get(self, request, employee_id):
        from datetime import date as _date
        from .models import SalaryTransactionType as TxType

        employee, err = _employee_or_404(employee_id, request)
        if err:
            return err

        config = getattr(employee, "salary_config", None)
        if config is None:
            return Response(
                {"detail": "This employee has no salary configuration set up yet."},
                status=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        current_year = _date.today().year
        releases_this_year = SalaryTransaction.objects.filter(
            employee=employee,
            type=TxType.FESTIVAL_ALLOWANCE_RELEASE,
            created_at__year=current_year,
        )
        return Response(
            {
                "festivalAllowanceEnabled": config.festival_allowance_enabled,
                "festivalAllowanceAmount": float(config.festival_allowance_amount),
                "releasesThisYear": SalaryTransactionSerializer(releases_this_year, many=True).data,
                "releasedThisYear": releases_this_year.exists(),
            }
        )
