from django.db import transaction
from django.db.models import Prefetch
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from orders.selectors import annotate_table_occupancy
from accounts.permissions import HasRestaurantPermission
from accounts.services.rbac import get_restaurant_for_user
from resturents.mixins import TenantScopedQuerysetMixin

from .models import Floor, Table
from .serializers import (
    BulkTableCreateSerializer,
    BulkTableUpdateSerializer,
    FloorSerializer,
    TableSerializer,
)


class FloorViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """
    GET    /api/floors/            -> list (used for initial state of `floors`)
    POST   /api/floors/            -> handleAddFloor
    PATCH  /api/floors/{id}/       -> saveFloorName
    DELETE /api/floors/{id}/       -> handleDeleteFloor (cascades tables)
    POST   /api/floors/{id}/tables/        -> handleAddTables
    PATCH  /api/floors/{id}/tables/bulk/   -> saveBulkEdit
    """

    # Tables come back annotated with is_occupied / occupied_since so the
    # table picker can grey out tables that already have an open order.
    queryset = Floor.objects.prefetch_related(
        Prefetch("tables", queryset=annotate_table_occupancy(Table.objects.all()))
    )
    serializer_class = FloorSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("tables.view")()]
        if self.action in ("create", "add_tables"):
            return [IsAuthenticated(), HasRestaurantPermission("tables.create")()]
        if self.action in ("update", "partial_update", "bulk_update_tables"):
            return [IsAuthenticated(), HasRestaurantPermission("tables.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("tables.delete")()]
        return [IsAuthenticated()]

    @action(detail=True, methods=["post"], url_path="tables")
    def add_tables(self, request, pk=None):
        floor = self.get_object()
        serializer = BulkTableCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rows = serializer.validated_data["tables"]

        existing_lower = {n.lower() for n in floor.tables.values_list("name", flat=True)}

        created, errors = [], []
        with transaction.atomic():
            for row in rows:
                name = row["name"]
                if name.lower() in existing_lower:
                    errors.append(f"'{name}' already exists on this floor")
                    continue
                created.append(Table.objects.create(floor=floor, name=name, hourly_charge=row["hourly_charge"]))
                existing_lower.add(name.lower())

        floor.refresh_from_db()
        return Response(
            {
                "floor": FloorSerializer(floor).data,
                "created": TableSerializer(created, many=True).data,
                "errors": errors,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=True, methods=["patch"], url_path="tables/bulk")
    def bulk_update_tables(self, request, pk=None):
        floor = self.get_object()
        serializer = BulkTableUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        table_map = serializer.validated_data["tables"]

        tables = list(floor.tables.all())

        final_names = {}
        for t in tables:
            proposed = table_map.get(str(t.id))
            final_names[t.id] = (proposed.strip() if proposed else "") or t.name

        seen, errors = {}, []
        for tid, name in final_names.items():
            key = name.lower()
            if key in seen:
                errors.append(f"Duplicate table name '{name}'")
            seen[key] = tid

        if errors:
            return Response({"errors": errors}, status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            for t in tables:
                new_name = final_names[t.id]
                if new_name != t.name:
                    t.name = new_name
                    t.save(update_fields=["name", "updated_at"])

        floor.refresh_from_db()
        return Response(FloorSerializer(floor).data)


class TableViewSet(viewsets.ModelViewSet):
    """
    PATCH  /api/tables/{id}/  -> saveTableEdit (single inline rename)
    DELETE /api/tables/{id}/  -> handleDeleteTable
    """

    queryset = annotate_table_occupancy(Table.objects.select_related("floor"))
    serializer_class = TableSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("tables.view")()]
        if self.action in ("update", "partial_update"):
            return [IsAuthenticated(), HasRestaurantPermission("tables.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("tables.delete")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        # Scoped through floor.restaurant since Table has no restaurant FK
        # of its own.
        restaurant = getattr(self.request, "restaurant", None) or get_restaurant_for_user(self.request.user)
        return super().get_queryset().filter(floor__restaurant=restaurant)