import json

from django.db import transaction
from django.db.models import Count, Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from accounts.permissions import HasRestaurantPermission
from resturents.mixins import TenantScopedQuerysetMixin, get_request_restaurant
from inventory.models import MenuItemIngredient, MenuItemVariantIngredient

from .models import Category, MenuItem, MenuItemVariant
from .serializers import CategorySerializer, MenuItemInputSerializer, MenuItemSerializer

# Fields from MenuItemInputSerializer errors that get surfaced to the frontend
# on PATCH (edit). Anything else is reported as a generic "detail" message.
_SURFACED_ERROR_FIELDS = {"name", "categoryId", "basePrice", "packagingCost"}


def _first_error(errors):
    """Return a readable message from DRF serializer errors (nested-safe)."""
    for field, msgs in errors.items():
        if isinstance(msgs, (list, tuple)) and msgs:
            first = msgs[0]
            if isinstance(first, dict):
                return f"{field}: {_first_error(first)}"
            return f"{field}: {first}"
        if isinstance(msgs, dict):
            return f"{field}: {_first_error(msgs)}"
        return f"{field}: {msgs}"
    return "Invalid data."


def _replace_item_ingredients(menu_item, ingredients):
    menu_item.ingredients.all().delete()
    MenuItemIngredient.objects.bulk_create([
        MenuItemIngredient(
            menu_item=menu_item,
            stock_item_id=ingredient["stockItemId"],
            quantity_required=ingredient["quantityRequired"],
        )
        for ingredient in ingredients
    ])


def _replace_variant_ingredients(variant, ingredients):
    variant.ingredients.all().delete()
    MenuItemVariantIngredient.objects.bulk_create([
        MenuItemVariantIngredient(
            variant=variant,
            stock_item_id=ingredient["stockItemId"],
            quantity_required=ingredient["quantityRequired"],
        )
        for ingredient in ingredients
    ])


class CategoryViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """
    GET    /api/categories/       -> initial state of `categories`
    POST   /api/categories/       -> handleAdd (create)
    PATCH  /api/categories/{id}/  -> handleAdd (edit)
    DELETE /api/categories/{id}/  -> handleDelete
    """

    serializer_class = CategorySerializer
    queryset = Category.objects.all()

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("menu.view")()]
        if self.action == "create":
            return [IsAuthenticated(), HasRestaurantPermission("menu.create")()]
        if self.action in ("update", "partial_update"):
            return [IsAuthenticated(), HasRestaurantPermission("menu.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("menu.delete")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        return super().get_queryset().annotate(item_count=Count("menu_items")).order_by("created_at")

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance.menu_items.exists():
            return Response(
                {"detail": "Cannot delete a category that still has menu items."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().destroy(request, *args, **kwargs)


class MenuItemViewSet(TenantScopedQuerysetMixin, viewsets.ModelViewSet):
    """
    GET    /api/menu-items/              -> filteredItems (client can also
                                              filter server-side via
                                              ?category=&status=&search=)
    POST   /api/menu-items/batch/        -> handleSubmitBatch (create path)
    PATCH  /api/menu-items/{id}/         -> handleSubmitBatch (edit path)
    DELETE /api/menu-items/{id}/         -> handleDelete
    """

    queryset = MenuItem.objects.select_related("category").prefetch_related(
        "ingredients__stock_item", "variants__ingredients__stock_item", "variants"
    ).all()
    serializer_class = MenuItemSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated(), HasRestaurantPermission("menu.view")()]
        if self.action in ("create", "batch_create"):
            return [IsAuthenticated(), HasRestaurantPermission("menu.create")()]
        if self.action in ("update", "partial_update"):
            return [IsAuthenticated(), HasRestaurantPermission("menu.update")()]
        if self.action == "destroy":
            return [IsAuthenticated(), HasRestaurantPermission("menu.delete")()]
        return [IsAuthenticated()]

    def get_queryset(self):
        qs = super().get_queryset()
        category = self.request.query_params.get("category")
        status_param = self.request.query_params.get("status")
        search = self.request.query_params.get("search")
        if category:
            qs = qs.filter(category_id=category)
        if status_param:
            qs = qs.filter(status=status_param)
        if search:
            qs = qs.filter(Q(name__icontains=search) | Q(category__name__icontains=search))
        return qs

    @staticmethod
    def _parse_payload(raw, expect=list):
        """Parse the multipart `payload` JSON string.

        `expect` is the JSON type the endpoint needs: `list` for the batch
        create endpoint, `dict` for the single-item PATCH endpoint.
        """
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return None, Response({"detail": "Invalid or missing 'payload' field."}, status=400)
        if not isinstance(payload, expect):
            kind = "array of menu items" if expect is list else "object"
            return None, Response({"detail": f"'payload' must be a JSON {kind}."}, status=400)
        return payload, None

    @action(detail=False, methods=["post"], url_path="batch")
    def batch_create(self, request):
        items, err = self._parse_payload(request.data.get("payload", "[]"), expect=list)
        if err:
            return err

        errors = {}
        validated = []
        for index, raw_item in enumerate(items):
            if not isinstance(raw_item, dict):
                errors[index] = {"item": "Each menu item must be a JSON object."}
                continue
            serializer = MenuItemInputSerializer(data=raw_item, context={"request": request})
            if serializer.is_valid():
                validated.append(serializer.validated_data)
            else:
                errors[index] = {
                    field: (msgs[0] if isinstance(msgs, (list, tuple)) and msgs else str(msgs))
                    for field, msgs in serializer.errors.items()
                }

        if errors:
            return Response({"errors": errors}, status=status.HTTP_400_BAD_REQUEST)

        restaurant = get_request_restaurant(request)

        created_items = []
        with transaction.atomic():
            for data in validated:
                image_key = data.get("image_key")
                menu_item = MenuItem.objects.create(
                    restaurant=restaurant,
                    category_id=data["categoryId"],
                    name=data["name"],
                    base_price=data["basePrice"],
                    packaging_cost=data.get("packagingCost", 0),
                    short_code=data.get("shortCode", ""),
                    status=data.get("status", "active"),
                    seasonal=data.get("seasonal", False),
                    is_available=data.get("isAvailable", True),
                    image=request.FILES.get(image_key) if image_key else None,
                )
                _replace_item_ingredients(menu_item, data.get("ingredients", []))
                for v in data.get("variants", []):
                    v_image_key = v.get("image_key")
                    menu_item_variant = MenuItemVariant.objects.create(
                        menu_item=menu_item,
                        name=v.get("name", ""),
                        price=v.get("price") or 0,
                        packaging_cost=v.get("packagingCost") or 0,
                        is_available=v.get("isAvailable", True),
                        sort_order=v.get("sortOrder", 1),
                        image=request.FILES.get(v_image_key) if v_image_key else None,
                    )
                    _replace_variant_ingredients(menu_item_variant, v.get("ingredients", []))
                created_items.append(menu_item)

        return Response(
            MenuItemSerializer(created_items, many=True, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()

        # The edit form sends ONE item as a JSON object (not an array like
        # the batch endpoint) — this was the cause of the constant 400s.
        data, err = self._parse_payload(request.data.get("payload", "{}"), expect=dict)
        if err:
            return err

        serializer = MenuItemInputSerializer(data=data, context={"request": request})
        if not serializer.is_valid():
            surfaced = {
                field: msgs[0]
                for field, msgs in serializer.errors.items()
                if field in _SURFACED_ERROR_FIELDS and isinstance(msgs, (list, tuple)) and msgs
            }
            if surfaced:
                return Response({"errors": {0: surfaced}}, status=status.HTTP_400_BAD_REQUEST)
            # Error is in a field the form has no slot for (e.g. variants,
            # status) — return a readable message instead of an empty one.
            return Response(
                {"detail": _first_error(serializer.errors)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated = serializer.validated_data

        with transaction.atomic():
            instance.category_id = validated["categoryId"]
            instance.name = validated["name"]
            instance.base_price = validated["basePrice"]
            instance.packaging_cost = validated.get("packagingCost", 0)
            instance.short_code = validated.get("shortCode", "")
            instance.status = validated.get("status", "active")
            instance.seasonal = validated.get("seasonal", False)

            # Only change availability if the client actually sent it —
            # otherwise the serializer default (True) would silently flip an
            # "unavailable" item back to available on every edit.
            if "isAvailable" in data:
                instance.is_available = validated["isAvailable"]

            image_key = validated.get("image_key")
            if image_key and request.FILES.get(image_key):
                instance.image = request.FILES[image_key]
            instance.save()

            # Only replace the recipe ingredients if the client sent them.
            # The menu edit form doesn't, so without this guard every edit
            # would wipe the item's recipe.
            if "ingredients" in data:
                _replace_item_ingredients(instance, validated.get("ingredients", []))

            # Only sync variants if the client sent a "variants" list.
            if "variants" in data:
                raw_variants = data.get("variants") or []
                existing_ids = set(instance.variants.values_list("id", flat=True))
                kept_ids = set()

                for v, raw_v in zip(validated.get("variants", []), raw_variants):
                    variant_pk = None
                    raw_id = v.get("id")
                    if raw_id:
                        try:
                            candidate = int(raw_id)
                            if candidate in existing_ids:
                                variant_pk = candidate
                        except (TypeError, ValueError):
                            variant_pk = None

                    v_image_key = v.get("image_key")
                    v_image = request.FILES.get(v_image_key) if v_image_key else None
                    sends_ingredients = isinstance(raw_v, dict) and "ingredients" in raw_v

                    if variant_pk:
                        variant = instance.variants.get(pk=variant_pk)
                        variant.name = v.get("name", "")
                        variant.price = v.get("price") or 0
                        variant.packaging_cost = v.get("packagingCost") or 0
                        variant.is_available = v.get("isAvailable", True)
                        variant.sort_order = v.get("sortOrder", 1)
                        if v_image:
                            variant.image = v_image
                        variant.save()
                        # Keep the variant's existing recipe unless the
                        # client explicitly sent a new one.
                        if sends_ingredients:
                            _replace_variant_ingredients(variant, v.get("ingredients", []))
                        kept_ids.add(variant_pk)
                    else:
                        new_variant = MenuItemVariant.objects.create(
                            menu_item=instance,
                            name=v.get("name", ""),
                            price=v.get("price") or 0,
                            packaging_cost=v.get("packagingCost") or 0,
                            is_available=v.get("isAvailable", True),
                            sort_order=v.get("sortOrder", 1),
                            image=v_image,
                        )
                        if sends_ingredients:
                            _replace_variant_ingredients(new_variant, v.get("ingredients", []))
                        kept_ids.add(new_variant.id)

                instance.variants.exclude(pk__in=kept_ids).delete()

        # Re-fetch so prefetched ingredients/variants reflect the changes.
        instance = self.get_queryset().get(pk=instance.pk)
        return Response(MenuItemSerializer(instance, context={"request": request}).data)