from django.db.models import Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from billing.models import Customer
from billing.serializers import DigitalPaymentOptionSerializer
from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user
from resturents.mixins import TenantScopedQuerysetMixin

from . import services
from .models import Supplier
from .serializers import (
    AddDueInputSerializer,
    CustomerDueDetailSerializer,
    CustomerDueSerializer,
    PayDueInputSerializer,
    SupplierDueDetailSerializer,
    SupplierDueSerializer,
)


def _due_error_response(exc: services.DueError) -> Response:
    return Response({"detail": str(exc), "code": exc.code}, status=exc.status_code)


class BaseDueViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """CRUD + add-due / pay-due for one kind of party. Subclasses only name
    the model and serializers.

      GET    /dues/<kind>/?search=       plain array (no pagination) with totalDue
      POST   /dues/<kind>/               {name, phone, address}
      GET    /dues/<kind>/{id}/          party + full transaction history
      PATCH  /dues/<kind>/{id}/          edit name / phone / address
      DELETE /dues/<kind>/{id}/          409 has_outstanding_due if balance > 0
      POST   /dues/<kind>/{id}/add-due/  {billAmount, paid?, remarks?, date?}
      POST   /dues/<kind>/{id}/pay-due/  {amount, paymentType?, bankId?, remarks?, date?}
                                         (400 payment_exceeds_due)
      GET    /dues/<kind>/payment-options/   the restaurant's bank / wallet QR list
                                             for the Pay Due "Online" payment type

    add-due / pay-due / retrieve / edit all answer with the updated party
    *including* transactions, so the dashboard can drop it straight into state."""

    pagination_class = None

    name_field = "name"  # the model field the search box matches against
    summary_serializer = None
    detail_serializer = None
    default_payment_remark = "Payment received"
    detail_actions = {"retrieve", "update", "partial_update", "add_due", "pay_due"}

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("dues.view")()]
        if self.action in ("create", "add_due"):
            return [IsAuthenticated(), HasRestaurantPermission("dues.create")()]
        if self.action in ("update", "partial_update", "pay_due", "payment_options"):
            return [IsAuthenticated(), HasRestaurantPermission("dues.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("dues.delete")()]
        return [IsAuthenticated()]

    def get_serializer_class(self):
        return self.detail_serializer if self.action in self.detail_actions else self.summary_serializer

    def get_queryset(self):
        qs = super().get_queryset()  # already scoped to the user's restaurant
        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(Q(**{f"{self.name_field}__icontains": search}) | Q(phone__icontains=search))
        return services.with_balance(qs).order_by(self.name_field)

    def _restaurant(self):
        return getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)

    def _detail_response(self, pk, http_status=status.HTTP_200_OK) -> Response:
        party = self.get_queryset().prefetch_related("due_entries").get(pk=pk)
        return Response(self.detail_serializer(party, context=self.get_serializer_context()).data, status=http_status)

    def destroy(self, request, *args, **kwargs):
        party = self.get_object()
        if party.total_due > 0:
            return Response(
                {
                    "detail": f"Can't delete {party}: Rs. {party.total_due:.2f} is still due. Clear the balance first.",
                    "code": "has_outstanding_due",
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"], url_path="add-due")
    def add_due(self, request, pk=None):
        party = self.get_object()
        body = AddDueInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        services.add_due(
            party,
            bill_amount=data["billAmount"],
            paid=data["paid"],
            date=data["date"],
            remarks=data["remarks"],
        )
        return self._detail_response(party.pk, status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="pay-due")
    def pay_due(self, request, pk=None):
        party = self.get_object()
        body = PayDueInputSerializer(data=request.data, context={"restaurant": self._restaurant()})
        body.is_valid(raise_exception=True)
        data = body.validated_data
        try:
            services.pay_due(
                party,
                amount=data["amount"],
                date=data["date"],
                remarks=data["remarks"] or self.default_payment_remark,
                payment_type=data["paymentType"],
                payment_provider=data["paymentProvider"],
            )
        except services.DueError as exc:
            return _due_error_response(exc)
        return self._detail_response(party.pk, status.HTTP_201_CREATED)

    @action(detail=False, methods=["get"], url_path="payment-options")
    def payment_options(self, request):
        """The current restaurant's bank / wallet QR codes (resturents.BankQrCode),
        same shape as billing's /digital-payment-options/ — {id, bankName,
        qrImage}. Lives here too so the dues pages only need dues.* permissions."""
        restaurant = self._restaurant()
        codes = restaurant.bank_qr_codes.all() if restaurant else []
        return Response(DigitalPaymentOptionSerializer(codes, many=True, context={"request": request}).data)


class CustomerDueViewSet(BaseDueViewSet):
    queryset = Customer.objects.all()
    name_field = "full_name"
    summary_serializer = CustomerDueSerializer
    detail_serializer = CustomerDueDetailSerializer


class SupplierDueViewSet(BaseDueViewSet):
    queryset = Supplier.objects.all()
    name_field = "name"
    summary_serializer = SupplierDueSerializer
    detail_serializer = SupplierDueDetailSerializer
    default_payment_remark = "Payment made"