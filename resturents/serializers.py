from rest_framework import serializers

from .models import BankQrCode, DeliveryCharge, Restaurant


class BankQrCodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankQrCode
        fields = ["id", "bank_name", "qr_image"]
        read_only_fields = ["id"]


class DeliveryChargeSerializer(serializers.ModelSerializer):
    # Plain JSON number (not "50.00") so the frontend doesn't have to parse it.
    amount = serializers.DecimalField(
        max_digits=8, decimal_places=2, min_value=0, coerce_to_string=False
    )

    class Meta:
        model = DeliveryCharge
        fields = ["id", "name", "amount"]
        read_only_fields = ["id"]


class RestaurantSerializer(serializers.ModelSerializer):
    # Bank QR rows are managed through their own endpoint (each row can
    # carry a file, which doesn't mix cleanly with a single JSON/multipart
    # PATCH on the parent) — here they're read-only, for display only.
    bank_qr_codes = BankQrCodeSerializer(many=True, read_only=True)
    # Same idea: delivery tiers have their own endpoint, read-only here.
    delivery_charges = DeliveryChargeSerializer(many=True, read_only=True)
    printer_width_display = serializers.CharField(
        source="get_printer_width_display", read_only=True
    )

    class Meta:
        model = Restaurant
        fields = [
            "id",
            "name",
            "code",
            "slug",
            "address",
            "contact_email",
            "contact_phone",
            "owner_name",
            "printer_width",
            "printer_width_display",
            "bank_qr_codes",
            "delivery_charges",
            "is_active",
            "created_at",
        ]
        # is_active is read-only here on purpose: a restaurant admin can PATCH their own
        # restaurant, and must not be able to switch it off/on. Only the platform
        # superuser changes it, through PlatformRestaurantViewSet.set_active.
        read_only_fields = ["slug", "created_at", "is_active"]