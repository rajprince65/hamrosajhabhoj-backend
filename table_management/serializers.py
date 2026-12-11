from decimal import Decimal

from rest_framework import serializers

from orders.selectors import table_occupied_since

from .models import Floor, Table


def _user_restaurant(context):
    request = context.get("request")
    return getattr(getattr(request, "user", None), "restaurant", None)


class TableSerializer(serializers.ModelSerializer):
    """`status` / `occupiedSince` are read-only and derived from the table's
    open orders (see orders.selectors). FloorViewSet pre-annotates tables so
    listing floors stays a constant number of queries; for any table that
    wasn't annotated (single PATCH, freshly created tables) it falls back to
    one small lookup.

    `hourlyCharge` is the rate charged per hour of use (private cabin/VIP
    room, etc.) — 0 for an ordinary table. Time is billed in half-hour
    blocks, rounded down (see table_management.charging). It's writable here
    so a single PATCH /tables/{id}/ can rename a table and/or set its rate in
    one call, matching how saveTableEdit already works on the frontend."""

    status = serializers.SerializerMethodField()
    occupiedSince = serializers.SerializerMethodField()
    hourlyCharge = serializers.DecimalField(
        source="hourly_charge", max_digits=10, decimal_places=2, coerce_to_string=False, min_value=0, required=False
    )

    class Meta:
        model = Table
        fields = ["id", "name", "hourlyCharge", "status", "occupiedSince"]

    def _occupancy(self, obj):
        if not hasattr(obj, "is_occupied"):
            since = table_occupied_since(obj)
            obj.is_occupied = since is not None
            obj.occupied_since = since
        return obj.is_occupied, obj.occupied_since

    def get_status(self, obj) -> str:
        occupied, _ = self._occupancy(obj)
        return "occupied" if occupied else "available"

    def get_occupiedSince(self, obj):
        _, since = self._occupancy(obj)
        return since.isoformat() if since else None

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Table name is required.")

        floor = self.instance.floor if self.instance else self.context.get("floor")
        if floor is not None:
            qs = Table.objects.filter(floor=floor, name__iexact=value)
            if self.instance:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError(
                    "A table with this name already exists on this floor."
                )
        return value


class FloorSerializer(serializers.ModelSerializer):
    tables = TableSerializer(many=True, read_only=True)

    class Meta:
        model = Floor
        fields = ["id", "name", "tables"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Floor name is required")

        restaurant = _user_restaurant(self.context)
        qs = Floor.objects.filter(name__iexact=value, restaurant=restaurant)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("Floor already exists")
        return value


class BulkTableCreateItemSerializer(serializers.Serializer):
    """One row of handleAddTables' table_rows — a name plus its own optional
    hourly rate, so a single batch can mix ordinary tables and differently-
    priced cabins. Same field/validation as TableSerializer.hourlyCharge — 0
    (the default) means an ordinary table with no time charge."""

    name = serializers.CharField()
    hourlyCharge = serializers.DecimalField(
        source="hourly_charge", max_digits=10, decimal_places=2, min_value=0, required=False, default=Decimal("0")
    )

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Table name is required.")
        return value


class BulkTableCreateSerializer(serializers.Serializer):
    """Backs handleAddTables — one row per table (name + its own hourly rate)."""

    tables = BulkTableCreateItemSerializer(many=True, allow_empty=False)

    def validate_tables(self, value):
        if not value:
            raise serializers.ValidationError("Enter at least one table name")
        return value


class BulkTableUpdateSerializer(serializers.Serializer):
    """Backs saveBulkEdit — { tableId: newName, ... }."""

    tables = serializers.DictField(child=serializers.CharField(allow_blank=True))