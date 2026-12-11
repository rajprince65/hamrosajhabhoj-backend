from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from reports.models import CustomerFeedback


# ── Query-string input ───────────────────────────────────────────────────────
class ReportQuerySerializer(serializers.Serializer):
    """Shared query params. `from`/`to` arrive as date_from/date_to (see
    query_data). Defaults: current year/month, last 30 days."""

    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    year = serializers.IntegerField(required=False, min_value=2000, max_value=2100)
    month = serializers.IntegerField(required=False, min_value=1, max_value=12)
    view = serializers.ChoiceField(choices=["monthly", "weekly"], default="monthly")
    sort_by = serializers.ChoiceField(choices=["orders", "revenue"], default="orders")
    limit = serializers.IntegerField(default=8, min_value=1, max_value=50)

    def validate(self, attrs):
        today = timezone.localdate()
        attrs.setdefault("year", today.year)
        attrs.setdefault("month", today.month)
        attrs.setdefault("date_to", today)
        attrs.setdefault("date_from", attrs["date_to"] - timedelta(days=29))
        if attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError({"from": "Must be on or before 'to'."})
        if (attrs["date_to"] - attrs["date_from"]).days > 366:
            raise serializers.ValidationError("Date range cannot exceed one year.")
        return attrs


def query_data(request):
    qp = request.query_params
    data = {k: qp[k] for k in ("year", "month", "view", "sort_by", "limit") if qp.get(k)}
    if qp.get("from"):
        data["date_from"] = qp["from"]
    if qp.get("to"):
        data["date_to"] = qp["to"]
    return data


class RevenueTargetWriteSerializer(serializers.Serializer):
    year = serializers.IntegerField(min_value=2000, max_value=2100)
    month = serializers.IntegerField(min_value=1, max_value=12)
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0.01)


class FeedbackCreateSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomerFeedback
        fields = [
            "id", "order", "food_quality", "service", "ambience",
            "value_for_money", "cleanliness", "comment", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def validate_order(self, order):
        restaurant = self.context["restaurant"]
        if order is not None and order.restaurant_id != restaurant.id:
            raise serializers.ValidationError("Order does not belong to your restaurant.")
        return order


# ── Response shapes (camelCase to match the frontend types) ──────────────────
class ChangeMetricSerializer(serializers.Serializer):
    value = serializers.FloatField()
    previous = serializers.FloatField()
    change = serializers.FloatField()


class SummarySerializer(serializers.Serializer):
    period = serializers.DictField(child=serializers.IntegerField())
    revenue = ChangeMetricSerializer()
    orders = ChangeMetricSerializer()
    customers = ChangeMetricSerializer()
    target = serializers.DictField(child=serializers.FloatField())


class RevenueOverviewSerializer(serializers.Serializer):
    view = serializers.CharField()
    categories = serializers.ListField(child=serializers.CharField())
    revenue = serializers.ListField(child=serializers.FloatField())
    orders = serializers.ListField(child=serializers.IntegerField())


class RevenueTargetSerializer(serializers.Serializer):
    year = serializers.IntegerField()
    month = serializers.IntegerField()
    hasTarget = serializers.BooleanField()
    target = serializers.FloatField()
    actual = serializers.FloatField()
    percent = serializers.FloatField()
    gap = serializers.FloatField()
    changeVsPrevMonth = serializers.FloatField()


class OrderTypeSeriesSerializer(serializers.Serializer):
    categories = serializers.ListField(child=serializers.CharField())
    series = serializers.ListField(child=serializers.DictField())


class PaymentMethodItemSerializer(serializers.Serializer):
    method = serializers.CharField()
    amount = serializers.FloatField()
    percentage = serializers.FloatField()


class PaymentMethodsSerializer(serializers.Serializer):
    total = serializers.FloatField()
    methods = PaymentMethodItemSerializer(many=True)


class TopItemSerializer(serializers.Serializer):
    name = serializers.CharField()
    orders = serializers.IntegerField()
    revenue = serializers.FloatField()


class TableOccupancySerializer(serializers.Serializer):
    hours = serializers.ListField(child=serializers.CharField())
    rates = serializers.ListField(child=serializers.FloatField())
    peakHour = serializers.CharField()
    dailyAvg = serializers.IntegerField()
    totalTables = serializers.IntegerField()


class StaffPerformanceSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    ordersHandled = serializers.IntegerField()
    revenue = serializers.FloatField()
    avgRating = serializers.FloatField()


class FeedbackScoreSerializer(serializers.Serializer):
    category = serializers.CharField()
    score = serializers.FloatField()


class FeedbackSummarySerializer(serializers.Serializer):
    scores = FeedbackScoreSerializer(many=True)
    overall = serializers.FloatField()
    responses = serializers.IntegerField()