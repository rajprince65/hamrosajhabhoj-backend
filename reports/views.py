from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from reports.services import operations, sales
from reports.services.common import get_restaurant

from .permissions import CanManageReports, CanViewReports
from .serializers import (
    FeedbackCreateSerializer,
    FeedbackSummarySerializer,
    OrderTypeSeriesSerializer,
    PaymentMethodsSerializer,
    ReportQuerySerializer,
    RevenueOverviewSerializer,
    RevenueTargetSerializer,
    RevenueTargetWriteSerializer,
    StaffPerformanceSerializer,
    SummarySerializer,
    TableOccupancySerializer,
    TopItemSerializer,
    query_data,
)


class ReportView(APIView):
    """Base: authenticated + (optional) reports.view, and a helper that
    resolves the restaurant and validated query params in one go. Plain JSON
    responses — report endpoints are not paginated lists."""

    permission_classes = [CanViewReports]

    def context(self, request):
        params = ReportQuerySerializer(data=query_data(request))
        params.is_valid(raise_exception=True)
        return get_restaurant(request), params.validated_data


class SummaryView(ReportView):
    """KPI cards: revenue / orders / customers vs previous month + target %."""

    def get(self, request):
        restaurant, p = self.context(request)
        return Response(SummarySerializer(sales.kpi_summary(restaurant, p["year"], p["month"])).data)


class RevenueOverviewView(ReportView):
    """?view=monthly&year=2026  |  ?view=weekly (last 7 days)"""

    def get(self, request):
        restaurant, p = self.context(request)
        data = sales.revenue_overview(restaurant, p["view"], p["year"])
        return Response(RevenueOverviewSerializer(data).data)


class RevenueTargetView(ReportView):
    """GET ?year=&month= -> progress. PUT {year, month, amount} -> set target."""

    def get_permissions(self):
        return [CanManageReports()] if self.request.method == "PUT" else [CanViewReports()]

    def get(self, request):
        restaurant, p = self.context(request)
        return Response(
            RevenueTargetSerializer(sales.revenue_target(restaurant, p["year"], p["month"])).data
        )

    def put(self, request):
        restaurant = get_restaurant(request)
        body = RevenueTargetWriteSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        d = body.validated_data
        data = sales.set_revenue_target(restaurant, d["year"], d["month"], d["amount"])
        return Response(RevenueTargetSerializer(data).data)


class OrderTypeView(ReportView):
    """?year=2026 -> monthly bills per order type."""

    def get(self, request):
        restaurant, p = self.context(request)
        return Response(OrderTypeSeriesSerializer(sales.order_type_series(restaurant, p["year"])).data)


class PaymentMethodsView(ReportView):
    """?from=YYYY-MM-DD&to=YYYY-MM-DD (default last 30 days)."""

    def get(self, request):
        restaurant, p = self.context(request)
        data = sales.payment_methods(restaurant, p["date_from"], p["date_to"])
        return Response(PaymentMethodsSerializer(data).data)


class TopItemsView(ReportView):
    """?sort_by=orders|revenue&limit=8&from=&to="""

    def get(self, request):
        restaurant, p = self.context(request)
        rows = sales.top_items(restaurant, p["date_from"], p["date_to"], p["sort_by"], p["limit"])
        return Response(TopItemSerializer(rows, many=True).data)


class TableOccupancyView(ReportView):
    def get(self, request):
        restaurant, p = self.context(request)
        data = operations.table_occupancy(restaurant, p["date_from"], p["date_to"])
        return Response(TableOccupancySerializer(data).data)


class StaffPerformanceView(ReportView):
    def get(self, request):
        restaurant, p = self.context(request)
        rows = operations.staff_performance(restaurant, p["date_from"], p["date_to"])
        return Response(StaffPerformanceSerializer(rows, many=True).data)


class FeedbackView(ReportView):
    """GET -> satisfaction summary. POST -> record one customer's feedback
    (any authenticated staff member of the restaurant)."""

    def get_permissions(self):
        return [IsAuthenticated()] if self.request.method == "POST" else [CanViewReports()]

    def get(self, request):
        restaurant, p = self.context(request)
        data = operations.feedback_summary(restaurant, p["date_from"], p["date_to"])
        return Response(FeedbackSummarySerializer(data).data)

    def post(self, request):
        restaurant = get_restaurant(request)
        s = FeedbackCreateSerializer(data=request.data, context={"restaurant": restaurant})
        s.is_valid(raise_exception=True)
        s.save(restaurant=restaurant)
        return Response(s.data, status=status.HTTP_201_CREATED)