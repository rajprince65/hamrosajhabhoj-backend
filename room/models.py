"""
Room Management models.

Architecture notes
──────────────────
• The room app is a *standalone add-on*: it references other apps only
  through loose UUID cross-references or nullable FKs with SET_NULL —
  the same pattern inventory already uses for orders.  No other app
  imports from room.
• Phase 1 models: RoomSettings, RoomType, Room, RoomStatusLog, Guest.
• Phase 2 models: Stay, StaySegment, StayCharge, StayPayment, ExtraService,
  StayOrder.
• Phase 3 models: StayInvoice, StayInvoiceLine, InvoiceCounter.
• Phase 4 models: Reservation.
"""
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


# ─── Status choices ─────────────────────────────────────────────────────────

class RoomStatus(models.TextChoices):
    AVAILABLE   = "available",    _("Available")
    OCCUPIED    = "occupied",     _("Occupied")
    DIRTY       = "dirty",        _("Dirty / Needs cleaning")
    MAINTENANCE = "maintenance",  _("Maintenance")


class RateMode(models.TextChoices):
    HOURLY = "hourly", _("Hourly")
    DAILY  = "daily",  _("Daily")


# ─── RoomSettings ───────────────────────────────────────────────────────────

class RoomSettings(models.Model):
    """Per-restaurant configuration for the room module.

    Fields provide room operation defaults that cashiers can override at checkout.
    """

    restaurant = models.OneToOneField(
        "resturents.Restaurant",
        related_name="room_settings",
        on_delete=models.CASCADE,
    )

    # ── Pricing defaults ────────────────────────────────────────────────
    # Hourly
    hourly_min_hours = models.PositiveSmallIntegerField(default=1)
    # Kept under its existing API/database name for compatibility. This is
    # the post-minimum billing interval (15 min by default), not a free grace.
    hourly_grace_minutes = models.PositiveSmallIntegerField(default=15)

    # Daily — calendar-night mode (checkout_time is a Nepal-local wall-clock time).
    # Use time() with tzinfo=None; the service layer converts to Asia/Kathmandu.
    default_checkout_time = models.TimeField(default="12:00")
    late_checkout_grace_minutes = models.PositiveSmallIntegerField(default=30)
    late_checkout_fee     = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0")
    )

    # ── Invoice adjustment defaults (overridable at checkout) ───────────
    # AdjustmentType values: "amount" | "percent" — same choices as Bill.
    service_charge_type  = models.CharField(max_length=10, default="percent")
    service_charge_value = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0"))
    vat_type             = models.CharField(max_length=10, default="percent")
    vat_value            = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("0"))

    # ── Receipt / invoice ───────────────────────────────────────────────
    invoice_prefix = models.CharField(
        max_length=10, blank=True, default="INV",
        help_text="Prefix for invoice numbers, e.g. 'INV' → INV-001.",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name        = "Room settings"
        verbose_name_plural = "Room settings"

    def __str__(self):
        return f"Room settings — {self.restaurant}"


# ─── RoomType ────────────────────────────────────────────────────────────────

class RoomType(models.Model):
    """e.g. 'Standard', 'Deluxe', 'Suite'.

    Holds the default daily/hourly rate that is *snapshotted* onto a
    StaySegment at check-in time — a later rate change never rewrites
    an already-active segment or a closed invoice.
    """

    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="room_types",
        on_delete=models.CASCADE,
    )
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default="")
    default_rate_mode = models.CharField(
        max_length=10, choices=RateMode.choices, default=RateMode.DAILY
    )
    daily_rate  = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    max_occupancy = models.PositiveSmallIntegerField(default=2)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "name"],
                name="unique_room_type_name_per_restaurant",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.restaurant})"


# ─── Room ────────────────────────────────────────────────────────────────────

class Room(models.Model):
    """The physical room.

    ``status`` is the current housekeeping/occupancy state; every change is
    written to RoomStatusLog so there is a full audit trail.

    ``room_number`` is a snapshot-friendly display string (e.g. '101',
    'Suite A') stored on StaySegment at check-in — this field is what's
    shown in reports even after a room is renamed or removed.

    Rate fields can be overridden per-room, falling back to the RoomType's
    defaults when 0.  Services snapshot the *effective* rate.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="rooms",
        on_delete=models.CASCADE,
    )
    room_type = models.ForeignKey(
        RoomType,
        related_name="rooms",
        null=True, blank=True,
        on_delete=models.SET_NULL,
    )
    room_number = models.CharField(max_length=20)
    description = models.TextField(blank=True, default="")

    status = models.CharField(
        max_length=15, choices=RoomStatus.choices, default=RoomStatus.AVAILABLE
    )

    # Per-room rate overrides. 0 means "use the RoomType default".
    daily_rate  = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))

    floor_or_wing = models.CharField(
        max_length=100, blank=True, default="",
        help_text="Optional grouping label, e.g. '1st Floor', 'East Wing'.",
    )
    max_occupancy = models.PositiveSmallIntegerField(default=2)
    is_active = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["room_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "room_number"],
                name="unique_room_number_per_restaurant",
            )
        ]

    def __str__(self):
        return f"Room {self.room_number} ({self.restaurant})"

    # ── Helpers ─────────────────────────────────────────────────────────

    def effective_daily_rate(self) -> Decimal:
        """Room-level override wins; falls back to room type, then 0."""
        if self.daily_rate > 0:
            return self.daily_rate
        if self.room_type_id and self.room_type:
            return self.room_type.daily_rate
        return Decimal("0")

    def effective_hourly_rate(self) -> Decimal:
        if self.hourly_rate > 0:
            return self.hourly_rate
        if self.room_type_id and self.room_type:
            return self.room_type.hourly_rate
        return Decimal("0")

    def effective_rate(self, mode: str) -> Decimal:
        """Return the effective rate for ``mode`` ('hourly' | 'daily')."""
        if mode == RateMode.HOURLY:
            return self.effective_hourly_rate()
        return self.effective_daily_rate()


# ─── RoomStatusLog ───────────────────────────────────────────────────────────

class RoomStatusLog(models.Model):
    """Append-only audit trail of Room.status transitions.

    Created whenever services change a room's status (check-in, check-out,
    shift, explicit housekeeping update).  Nothing is ever deleted here.
    """

    room       = models.ForeignKey(Room, related_name="status_logs", on_delete=models.CASCADE)
    from_status = models.CharField(max_length=15, choices=RoomStatus.choices, blank=True, default="")
    to_status   = models.CharField(max_length=15, choices=RoomStatus.choices)
    reason      = models.CharField(max_length=255, blank=True, default="")
    changed_by  = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        related_name="+", on_delete=models.SET_NULL,
    )
    changed_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]

    def __str__(self):
        return (
            f"Room {self.room.room_number}: {self.from_status} → {self.to_status} "
            f"at {self.changed_at:%Y-%m-%d %H:%M}"
        )


# ─── Guest ───────────────────────────────────────────────────────────────────

class IdType(models.TextChoices):
    NATIONAL_ID  = "national_id",   _("National ID")
    PASSPORT     = "passport",      _("Passport")
    DRIVING_LIC  = "driving_lic",   _("Driving Licence")
    VOTER_ID     = "voter_id",      _("Voter ID")
    OTHER        = "other",         _("Other")


class Guest(models.Model):
    """Hotel-style guest register entry.

    Holds identity and contact details required by hospitality regulations.
    Links to ``billing.Customer`` lazily — only when a due balance is
    created at checkout (Phase 3).  ``customer_id`` is a UUID stored as a
    plain field (no FK) so the room app never imports from billing.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="room_guests",
        on_delete=models.CASCADE,
    )

    full_name   = models.CharField(max_length=150)
    phone       = models.CharField(max_length=30, blank=True, default="")
    email       = models.EmailField(blank=True, default="")
    nationality = models.CharField(max_length=100, blank=True, default="")
    address     = models.TextField(blank=True, default="")

    id_type   = models.CharField(max_length=15, choices=IdType.choices, blank=True, default="")
    id_number = models.CharField(max_length=100, blank=True, default="")

    # Loose reference to billing.Customer — no FK to avoid cross-app coupling.
    # Set in Phase 3 when a due is recorded at checkout.
    customer_id = models.UUIDField(null=True, blank=True, db_index=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["full_name"]

    def __str__(self):
        return self.full_name


# ─── Phase 2: ExtraService, Stay, StaySegment, StayCharge, StayPayment ───────


class ExtraService(models.Model):
    """Catalog of chargeable extra services (laundry, minibar, airport pickup, etc.)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="room_extra_services",
        on_delete=models.CASCADE,
    )
    name = models.CharField(max_length=150)
    default_price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("0"))
    description = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "name"],
                name="unique_extra_service_name_per_restaurant",
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.default_price})"


class StayStatus(models.TextChoices):
    ACTIVE      = "active",      _("Active")
    CHECKED_OUT = "checked_out", _("Checked Out")
    CANCELLED   = "cancelled",   _("Cancelled")


class Stay(models.Model):
    """One guest's overall visit (may span multiple rooms via StaySegment)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="stays",
        on_delete=models.CASCADE,
    )
    guest = models.ForeignKey(
        Guest,
        related_name="stays",
        on_delete=models.PROTECT,
    )
    additional_guests = models.ManyToManyField(
        Guest,
        related_name="additional_stays",
        blank=True,
    )
    status = models.CharField(
        max_length=15, choices=StayStatus.choices, default=StayStatus.ACTIVE
    )
    rate_mode = models.CharField(
        max_length=10, choices=RateMode.choices, default=RateMode.DAILY
    )
    check_in_at = models.DateTimeField(default=timezone.now)
    expected_check_out_at = models.DateTimeField(null=True, blank=True)
    check_out_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    taken_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-check_in_at"]

    def __str__(self):
        return f"Stay {self.id} — {self.guest.full_name} ({self.status})"

    @property
    def current_segment(self):
        """Return the currently open StaySegment, or None."""
        return self.segments.filter(ended_at__isnull=True).select_related("room").first()


class StaySegment(models.Model):
    """One room stretch within a Stay, with rate snapshotted at segment start.

    Shifting rooms closes the current segment (sets ended_at) and opens a
    new one. The partial UniqueConstraint guarantees at most one open
    segment per room at the database level.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stay = models.ForeignKey(Stay, related_name="segments", on_delete=models.CASCADE)
    room = models.ForeignKey(
        Room,
        related_name="stay_segments",
        null=True, blank=True,
        on_delete=models.SET_NULL,
    )
    room_number_snapshot = models.CharField(max_length=20)
    rate_mode_snapshot = models.CharField(
        max_length=10, choices=RateMode.choices, default=RateMode.DAILY
    )
    rate_snapshot = models.DecimalField(max_digits=10, decimal_places=2)
    daily_cap_snapshot = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0")
    )
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["room"],
                condition=Q(ended_at__isnull=True),
                name="unique_open_segment_per_room",
            )
        ]

    def __str__(self):
        return f"Room {self.room_number_snapshot} ({self.rate_mode_snapshot} @ {self.rate_snapshot})"


class ChargeKind(models.TextChoices):
    ROOM       = "room",       _("Room Charge")
    FOOD       = "food",       _("Food & Beverage")
    EXTRA      = "extra",      _("Extra Service")
    ADJUSTMENT = "adjustment", _("Adjustment")


class StayCharge(models.Model):
    """Immutable folio charge line. Voiding sets voided=True; rows are never deleted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stay = models.ForeignKey(Stay, related_name="charges", on_delete=models.CASCADE)
    kind = models.CharField(max_length=15, choices=ChargeKind.choices)
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    extra_service = models.ForeignKey(
        ExtraService,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    # Loose UUID reference to orders.Order when kind == FOOD (Phase 3).
    order_id = models.UUIDField(null=True, blank=True, db_index=True)

    voided = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=255, blank=True, default="")
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    voided_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        prefix = "[VOID] " if self.voided else ""
        return f"{prefix}{self.kind}: {self.description} ({self.amount})"


class PaymentMethod(models.TextChoices):
    CASH    = "cash",    _("Cash")
    DIGITAL = "digital", _("Digital / QR")


class StayPayment(models.Model):
    """Advance, partial, or checkout payment on a Stay (negative amount = refund)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stay = models.ForeignKey(Stay, related_name="payments", on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    method = models.CharField(
        max_length=15, choices=PaymentMethod.choices, default=PaymentMethod.CASH
    )
    digital_provider = models.CharField(max_length=50, blank=True, default="")
    reference = models.CharField(max_length=100, blank=True, default="")
    note = models.CharField(max_length=255, blank=True, default="")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["recorded_at"]

    def __str__(self):
        return f"{self.method} {self.amount} on Stay {self.stay_id}"


# ─── Phase 3: StayOrder, InvoiceCounter, StayInvoice, StayInvoiceLine ──────


class StayOrder(models.Model):
    """Links a Stay to an orders.Order (loose UUID, no cross-app FK)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    stay = models.ForeignKey(Stay, related_name="stay_orders", on_delete=models.CASCADE)
    order_id = models.UUIDField(db_index=True)
    order_no_snapshot = models.PositiveIntegerField()
    # Tracks which room in a multi-room stay originated this food order.
    # Empty string means the primary (first) room — set on creation.
    room_number_snapshot = models.CharField(max_length=20, blank=True, default="")
    posted_to_folio = models.BooleanField(default=False)
    posted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["stay", "order_id"],
                name="unique_order_per_stay",
            )
        ]

    def __str__(self):
        return f"Stay {self.stay_id} ↔ Order #{self.order_no_snapshot}"


class InvoiceCounter(models.Model):
    """Per-restaurant gapless-ish invoice number sequence (same pattern as BillCounter)."""

    restaurant = models.OneToOneField(
        "resturents.Restaurant",
        related_name="room_invoice_counter",
        on_delete=models.CASCADE,
    )
    last_value = models.PositiveIntegerField(default=0)


class StayInvoice(models.Model):
    """Frozen checkout invoice for a Stay."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    restaurant = models.ForeignKey(
        "resturents.Restaurant",
        related_name="room_invoices",
        on_delete=models.CASCADE,
    )
    stay = models.OneToOneField(
        Stay,
        null=True, blank=True,
        related_name="invoice",
        on_delete=models.SET_NULL,
    )
    invoice_no = models.PositiveIntegerField()
    invoice_code = models.CharField(max_length=40)

    guest_name_snapshot = models.CharField(max_length=150)
    guest_phone_snapshot = models.CharField(max_length=30, blank=True, default="")
    room_numbers_snapshot = models.CharField(max_length=255, blank=True, default="")
    check_in_at = models.DateTimeField()
    check_out_at = models.DateTimeField()

    room_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    food_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    extra_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    adjustment_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    subtotal = models.DecimalField(max_digits=12, decimal_places=2)

    discount_type = models.CharField(max_length=10, default="amount")
    discount_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    service_charge_type = models.CharField(max_length=10, default="percent")
    service_charge_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    service_charge_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    vat_type = models.CharField(max_length=10, default="percent")
    vat_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    vat_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    grand_total = models.DecimalField(max_digits=12, decimal_places=2)

    advance_paid = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    tip_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    cash_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    digital_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    digital_provider = models.CharField(max_length=50, blank=True, default="")
    change_returned = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))
    due_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0"))

    customer_id = models.UUIDField(null=True, blank=True, db_index=True)
    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True, blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["restaurant", "invoice_no"],
                name="unique_room_invoice_no_per_restaurant",
            )
        ]

    def __str__(self):
        return f"{self.invoice_code} — {self.guest_name_snapshot}"


class StayInvoiceLine(models.Model):
    """Snapshot of each non-voided StayCharge at checkout."""

    invoice = models.ForeignKey(StayInvoice, related_name="lines", on_delete=models.CASCADE)
    kind = models.CharField(max_length=15, choices=ChargeKind.choices)
    description = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("1.00"))
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    amount = models.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.description} ({self.amount})"
