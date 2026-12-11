from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils.text import slugify


class Restaurant(models.Model):
    """The tenant. Every restaurant's data (menu, categories,
    tables, etc.) is scoped to one of these — no cross-restaurant sharing."""

    PRINTER_WIDTH_CHOICES = [
        (32, "32 (58mm compact printer)"),
        (40, "40 (70mm printer)"),
        (42, "42 (80mm standard printer)"),
        (48, "48 (wide 80mm printer)"),
        (64, "64 (large format printer)"),
    ]

    name = models.CharField(max_length=150, unique=True)
    slug = models.SlugField(max_length=160, unique=True, blank=True)
    code = models.CharField(max_length=20, unique=True, blank=True)
    address = models.CharField(max_length=255, blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=30, blank=True)
    owner_name = models.CharField(max_length=150, blank=True)
    printer_width = models.PositiveSmallIntegerField(
        choices=PRINTER_WIDTH_CHOICES,
        default=48,
        help_text="Characters per line used when formatting printed bills/receipts.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Platform-controlled switch. When off, nobody in this restaurant can use it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        if not self.code:
            self.code = self._generate_code()
        super().save(*args, **kwargs)

    def _generate_code(self):
        last = Restaurant.objects.order_by("-id").first()
        next_id = (last.id + 1) if last else 1
        return f"{next_id:05d}"


def bank_qr_upload_path(instance, filename):
    return f"bank_qr_codes/{instance.restaurant.slug}/{filename}"


class BankQrCode(models.Model):
    """A bank/wallet payment QR code shown on a restaurant's printed bill."""

    restaurant = models.ForeignKey(
        Restaurant, related_name="bank_qr_codes", on_delete=models.CASCADE
    )
    bank_name = models.CharField(max_length=100)
    qr_image = models.ImageField(upload_to=bank_qr_upload_path, blank=True, null=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.bank_name} ({self.restaurant.name})"


class DeliveryCharge(models.Model):
    """One delivery-fee tier for a restaurant, e.g. "Short distance",
    "Mid distance", "Long distance". A restaurant can define as many tiers
    as it needs; a delivery order will pick one of them. (Nothing in the
    orders/billing apps reads this table yet — it's just stored and exposed
    for now.)"""

    restaurant = models.ForeignKey(
        Restaurant, related_name="delivery_charges", on_delete=models.CASCADE
    )
    name = models.CharField(max_length=100)
    amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal("0"))],
    )

    class Meta:
        # Cheapest tier first, so a list reads short -> mid -> long.
        ordering = ["amount", "id"]

    def __str__(self):
        return f"{self.name} - {self.amount} ({self.restaurant.name})"