from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import Order
from orders.serializers import OrderSerializer
from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user
from resturents.mixins import TenantScopedQuerysetMixin

from . import services
from .models import Bill, Customer
from .printing import build_bill_text
from .serializers import (
    BillAdjustmentsInputSerializer,
    BillSerializer,
    BillSettleInputSerializer,
    BillTotalsSerializer,
    CustomerSerializer,
    DigitalPaymentOptionSerializer,
)


def _billing_error_response(exc: services.BillingError) -> Response:
    # {detail, code}: billing.api.ts surfaces `detail` as the error message
    # and keeps `code` (items_pending, already_settled, customer_required, ...)
    # for the UI.
    return Response({"detail": str(exc), "code": exc.code}, status=exc.status_code)


def _get_order(request, order_id) -> Order:
    restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
    return get_object_or_404(Order, pk=order_id, restaurant=restaurant)


def _line_adjustments(rows) -> dict:
    return {
        row["itemId"]: {
            "discount_amount": row["discountAmount"],
            "service_charge_amount": row["serviceChargeAmount"],
            "vat_amount": row["vatAmount"],
            "returned_quantity": row["returnedQty"],
        }
        for row in rows
    }


class BillPreviewView(APIView):
    """POST /billing/orders/{order_id}/preview/

    Body: the overall Discount/Service Charge/VAT boxes plus each item's own
    DISC/SVC/VAT/Returned (see BillAdjustmentsInputSerializer). Returns the
    itemised totals BillingModal shows. Fails with the same errors as
    settling (e.g. 400 items_pending) so an order that can't be billed never
    gets a billing screen. Note: this never touches inventory (no
    availability check here) — stock is only checked/deducted at actual
    settle time, see BillSettleView. POST rather than GET because the
    per-item adjustment list doesn't fit comfortably in query params."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("billing.create")]

    def post(self, request, order_id):
        order = _get_order(request, order_id)
        body = BillAdjustmentsInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data

        try:
            totals = services.preview_bill(
                order,
                line_adjustments=_line_adjustments(data["lines"]),
                discount_type=data["discountType"],
                discount_value=data["discountValue"],
                service_charge_type=data["serviceChargeType"],
                service_charge_value=data["serviceChargeValue"],
                vat_type=data["vatType"],
                vat_value=data["vatValue"],
            )
        except services.BillingError as exc:
            return _billing_error_response(exc)
        return Response(BillTotalsSerializer(totals).data)


class BillSettleView(APIView):
    """POST /billing/orders/{order_id}/settle/ — creates the bill, deducts
    inventory for every billed line, and settles the order atomically (see
    services.settle_with_bill). Responds with {bill, order}: the saved
    bill, and the updated order in the shape the ticket page already uses.

    `customerId` picks an existing customer; `newCustomerFullName` (+phone/
    address) creates one inline, matching BillingModal's "Add Customer"
    popup. Either is only required if the split payment leaves a due
    balance (see services.settle_with_bill).

    This is now the ONE place a sale can fail on stock: 409
    {"detail": "Insufficient stock", "shortfalls": [...]} — same
    {detail, shortfalls} contract orders' create/add-items endpoints
    already used when stock was still deducted at order time, so the
    frontend's existing InsufficientStockError handling (wastageApi.ts /
    orders.api.ts) can be reused here as-is."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("billing.create")]

    def post(self, request, order_id):
        order = _get_order(request, order_id)
        body = BillSettleInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)

        # Resolve an existing customer first (outside the settle transaction).
        customer = None
        if data.get("customerId"):
            try:
                customer = get_object_or_404(Customer, pk=data["customerId"], restaurant=restaurant)
            except Http404:
                return Response({"detail": "Customer not found."}, status=404)

        try:
            # Bug fix: inline Customer creation is now INSIDE settle_with_bill's
            # @transaction.atomic block. If the settle fails (items_pending,
            # InsufficientStock, etc.) the customer row rolls back automatically,
            # so no orphan is ever left behind.
            if data.get("newCustomerFullName") and customer is None:
                customer = Customer.objects.create(
                    restaurant=restaurant,
                    full_name=data["newCustomerFullName"],
                    phone=data.get("newCustomerPhone", ""),
                    address=data.get("newCustomerAddress", ""),
                )
            bill = services.settle_with_bill(
                order=order,
                line_adjustments=_line_adjustments(data["lines"]),
                discount_type=data["discountType"],
                discount_value=data["discountValue"],
                service_charge_type=data["serviceChargeType"],
                service_charge_value=data["serviceChargeValue"],
                vat_type=data["vatType"],
                vat_value=data["vatValue"],
                cash_amount=data["cashAmount"],
                digital_amount=data["digitalAmount"],
                digital_provider=data.get("digitalProvider", ""),
                tip_amount=data["tipAmount"],
                customer=customer,
                settled_by=request.user,
            )
        except services.BillingError as exc:
            return _billing_error_response(exc)
        except services.InsufficientStockError as exc:
            return Response({"detail": "Insufficient stock", "shortfalls": exc.shortfalls}, status=409)

        return Response(
            {"bill": BillSerializer(bill).data, "order": OrderSerializer(bill.order).data},
            status=status.HTTP_201_CREATED,
        )


class BillViewSet(TenantScopedQuerysetMixin, viewsets.ReadOnlyModelViewSet):
    """GET /billing/bills/ and /billing/bills/{id}/ — saved bills (reprints,
    reports). Bills are only ever created through BillSettleView."""

    queryset = Bill.objects.select_related("settled_by", "customer").prefetch_related("lines")
    serializer_class = BillSerializer
    permission_classes = [IsAuthenticated, HasRestaurantPermission("billing.view")]

    @action(detail=True, methods=["get"], url_path="print")
    def print_receipt(self, request, pk=None):
        """GET /billing/bills/{id}/print/ — the plain-text receipt (see
        printing.build_bill_text), wrapped to this restaurant's configured
        printer width. BillingModal's "Print Bill" button calls this right
        after settling, and it works the same for a later reprint."""
        bill = self.get_object()
        text = build_bill_text(bill)
        return Response({"printer_width": bill.restaurant.printer_width, "bill_text": text})


class CustomerListCreateView(APIView):
    """GET /billing/customers/?search=  — powers BillingModal's "Search
    customer by name or phone" box (matches on either field, 20 max).
    POST /billing/customers/ — backs the "Add Customer" popup; body is
    {fullName, phone, address} (phone/address optional)."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated(), HasRestaurantPermission("customers.view")()]
        return [IsAuthenticated(), HasRestaurantPermission("customers.create")()]

    def get(self, request):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        qs = Customer.objects.filter(restaurant=restaurant)
        search = request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(Q(full_name__icontains=search) | Q(phone__icontains=search))
        return Response(CustomerSerializer(qs[:20], many=True).data)

    def post(self, request):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        serializer = CustomerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        customer = Customer.objects.create(restaurant=restaurant, **serializer.validated_data)
        return Response(CustomerSerializer(customer).data, status=status.HTTP_201_CREATED)


class DigitalPaymentOptionsView(APIView):
    """GET /billing/digital-payment-options/ — the current restaurant's bank
    / wallet QR codes (resturents.BankQrCode), for BillingModal's Digital/QR
    dropdown. Replaces the old hardcoded DIGITAL_PROVIDERS list: each option
    now carries the bank name *and* its QR image, so the cashier can show
    the customer exactly which code to scan."""

    permission_classes = [IsAuthenticated, HasRestaurantPermission("orders.view")]

    def get(self, request):
        restaurant = getattr(request, "restaurant", None) or get_restaurant_for_user(request.user)
        codes = restaurant.bank_qr_codes.all() if restaurant else []
        serializer = DigitalPaymentOptionSerializer(codes, many=True, context={"request": request})
        return Response(serializer.data)