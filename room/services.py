"""
Room app services — Phase 1 & Phase 2.

Phase 1: update_room_status, _force_status_change.
Phase 2: check_in, shift_room, extend_stay, add_charge, void_charge,
         record_payment, preview_folio.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .models import (
    ChargeKind,
    ExtraService,
    Guest,
    PaymentMethod,
    RateMode,
    Room,
    RoomSettings,
    RoomStatus,
    RoomStatusLog,
    Stay,
    StayCharge,
    StayPayment,
    StaySegment,
    StayStatus,
)
from .pricing import SegmentPricing, segment_charge

_TWO_PLACES = Decimal("0.01")
_ZERO = Decimal("0.00")


def _money(value) -> Decimal:
    return Decimal(value or 0).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _pricing_unit_text(pricing: SegmentPricing) -> str:
    units = Decimal(pricing.units)
    value = format(units.normalize(), "f")
    label = pricing.unit_label if units == 1 else f"{pricing.unit_label}s"
    return f"{value} {label}"


def _resolve_adjustment(adj_type: str, value: Decimal, base: Decimal) -> Decimal:
    value = _money(value or 0)
    if adj_type == "percent":
        return _money(base * value / 100)
    return value


# ── Exceptions ───────────────────────────────────────────────────────────────

class RoomStatusError(Exception):
    """Raised when a requested status transition is not permitted."""


class RoomServiceError(Exception):
    """Domain error translated by views into {"detail": msg, "code": code}."""

    def __init__(self, message: str, *, code: str = "room_error", status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


# ── Status transition guard ──────────────────────────────────────────────────

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    RoomStatus.AVAILABLE:   {RoomStatus.OCCUPIED, RoomStatus.MAINTENANCE},
    RoomStatus.OCCUPIED:    {RoomStatus.DIRTY, RoomStatus.MAINTENANCE},
    RoomStatus.DIRTY:       {RoomStatus.AVAILABLE, RoomStatus.MAINTENANCE},
    RoomStatus.MAINTENANCE: {RoomStatus.AVAILABLE, RoomStatus.DIRTY},
}


@transaction.atomic
def update_room_status(room: Room, new_status: str, *, reason: str = "", changed_by=None) -> Room:
    """Change a room's status through the housekeeping/admin API."""
    room = Room.objects.select_for_update().get(pk=room.pk)
    if new_status == room.status:
        return room
    allowed = _ALLOWED_TRANSITIONS.get(room.status, set())
    if new_status not in allowed:
        raise RoomStatusError(
            f"Cannot transition Room {room.room_number} "
            f"from '{room.status}' to '{new_status}'."
        )
    return _force_status_change(room, new_status, reason=reason, changed_by=changed_by)


def _force_status_change(room: Room, new_status: str, *, reason: str = "", changed_by=None) -> Room:
    """Write the status change and append a log entry. Caller holds lock + atomic."""
    old_status = room.status
    room.status = new_status
    room.updated_at = timezone.now()
    room.save(update_fields=["status", "updated_at"])

    RoomStatusLog.objects.create(
        room=room,
        from_status=old_status,
        to_status=new_status,
        reason=reason,
        changed_by=changed_by,
    )
    return room


def _get_settings(restaurant) -> RoomSettings:
    settings, _ = RoomSettings.objects.get_or_create(restaurant=restaurant)
    return settings


# ── Stay Lifecycle (Phase 2) ─────────────────────────────────────────────────

@transaction.atomic
def add_room_to_stay(
    *,
    stay: Stay,
    room_id,
    rate_mode: str | None = None,
    by=None,
) -> "StaySegment":
    """Add an extra room to an already-active stay (family/group booking).

    Opens a new StaySegment for the room without closing any existing segments.
    Each room gets its own segment and its own room charge at checkout.
    """
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError(
            "Only active stays can add rooms.",
            code="stay_not_active",
            status_code=400,
        )

    # Reject duplicate: room already in this stay
    if StaySegment.objects.filter(stay=stay, room_id=room_id, ended_at__isnull=True).exists():
        raise RoomServiceError(
            "This room is already part of the stay.",
            code="room_already_in_stay",
            status_code=409,
        )

    try:
        room = (
            Room.objects.select_for_update(of=("self",))
            .select_related("room_type")
            .get(pk=room_id, restaurant=stay.restaurant)
        )
    except Room.DoesNotExist:
        raise RoomServiceError("Room not found.", code="room_not_found", status_code=404)

    if not room.is_active:
        raise RoomServiceError("This room is inactive.", code="room_inactive", status_code=400)

    if room.status != RoomStatus.AVAILABLE:
        raise RoomServiceError(
            f"Room {room.room_number} is currently '{room.status}' and cannot be added.",
            code="room_unavailable",
            status_code=409,
        )

    if StaySegment.objects.filter(room=room, ended_at__isnull=True).exists():
        raise RoomServiceError(
            f"Room {room.room_number} already has an active stay.",
            code="room_occupied",
            status_code=409,
        )

    resolved_mode = rate_mode or stay.rate_mode
    now = _datetime_now()
    seg = StaySegment.objects.create(
        stay=stay,
        room=room,
        room_number_snapshot=room.room_number,
        rate_mode_snapshot=resolved_mode,
        rate_snapshot=room.effective_rate(resolved_mode),
        daily_cap_snapshot=room.effective_daily_rate(),
        started_at=now,
    )
    _force_status_change(
        room,
        RoomStatus.OCCUPIED,
        reason=f"Added to family stay of {stay.guest.full_name}",
        changed_by=by,
    )
    return seg


@transaction.atomic
def remove_room_from_stay(
    *,
    stay: Stay,
    room_id,
    by=None,
) -> "StayCharge | None":
    """Release one room early from a multi-room stay.

    Closes the segment, freezes the room charge, and marks the room dirty.
    Raises an error if it is the only remaining open room (use checkout instead).
    """
    stay = Stay.objects.select_for_update().select_related("guest").get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError(
            "Only active stays can release rooms.",
            code="stay_not_active",
            status_code=400,
        )

    seg = (
        StaySegment.objects.select_for_update()
        .filter(stay=stay, room_id=room_id, ended_at__isnull=True)
        .first()
    )
    if seg is None:
        raise RoomServiceError(
            "Room is not currently part of this stay.",
            code="room_not_in_stay",
            status_code=404,
        )

    open_count = StaySegment.objects.filter(stay=stay, ended_at__isnull=True).count()
    if open_count <= 1:
        raise RoomServiceError(
            "Cannot release the last room. Use checkout to close the whole stay.",
            code="last_room",
            status_code=400,
        )

    now = _datetime_now()
    settings = _get_settings(stay.restaurant)
    seg.ended_at = now
    seg.save(update_fields=["ended_at"])

    pricing_res = segment_charge(seg, now, settings)
    charge = None
    if pricing_res.total_amount > 0:
        desc = f"Room {seg.room_number_snapshot} ({_pricing_unit_text(pricing_res)})"
        if pricing_res.late_fee > 0:
            desc += f" + late fee {pricing_res.late_fee}"
        charge = StayCharge.objects.create(
            stay=stay,
            kind=ChargeKind.ROOM,
            description=desc,
            quantity=Decimal(pricing_res.units or 1),
            unit_price=seg.rate_snapshot,
            amount=pricing_res.total_amount,
            created_by=by,
        )

    if seg.room_id:
        room = Room.objects.select_for_update().get(pk=seg.room_id)
        _force_status_change(
            room,
            RoomStatus.DIRTY,
            reason=f"Early release from family stay of {stay.guest.full_name}",
            changed_by=by,
        )
    return charge


def _datetime_now():
    """Return current aware datetime. Extracted for easier test-patching."""
    return timezone.now()


@transaction.atomic
def check_in(
    *,
    restaurant,
    room_id,
    additional_room_ids: list | None = None,
    guest_id=None,
    guest_data: dict | None = None,
    additional_guest_ids: list | None = None,
    additional_guests_data: list[dict] | None = None,
    rate_mode: str | None = None,
    expected_check_out_at: datetime | None = None,
    notes: str = "",
    advance_amount: Decimal = _ZERO,
    advance_method: str = PaymentMethod.CASH,
    advance_provider: str = "",
    taken_by=None,
) -> Stay:
    """Check a guest into an available room.

    Locks the room row to prevent concurrent double check-in, snapshots the
    effective rate onto StaySegment, transitions room -> occupied, and
    records any advance payment.
    """
    try:
        # Lock only the Room row. ``room_type`` is nullable, so PostgreSQL
        # cannot apply FOR UPDATE to the outer-joined room_type row.
        room = Room.objects.select_for_update(of=("self",)).select_related("room_type").get(
            pk=room_id, restaurant=restaurant
        )
    except Room.DoesNotExist:
        raise RoomServiceError("Room not found.", code="room_not_found", status_code=404)

    if not room.is_active:
        raise RoomServiceError("This room is inactive.", code="room_inactive", status_code=400)

    if room.status != RoomStatus.AVAILABLE:
        raise RoomServiceError(
            f"Room {room.room_number} is currently '{room.status}' and cannot be checked in.",
            code="room_unavailable",
            status_code=409,
        )

    if StaySegment.objects.filter(room=room, ended_at__isnull=True).exists():
        raise RoomServiceError(
            f"Room {room.room_number} already has an active stay.",
            code="room_occupied",
            status_code=409,
        )

    if guest_id:
        try:
            guest = Guest.objects.get(pk=guest_id, restaurant=restaurant)
        except Guest.DoesNotExist:
            raise RoomServiceError("Guest not found.", code="guest_not_found", status_code=404)
    elif guest_data:
        guest = Guest.objects.create(restaurant=restaurant, **guest_data)
    else:
        raise RoomServiceError(
            "Either guest_id or guest details are required.",
            code="guest_required",
            status_code=400,
        )

    if not rate_mode:
        rate_mode = (
            room.room_type.default_rate_mode
            if room.room_type_id and room.room_type
            else RateMode.DAILY
        )

    now = timezone.now()
    if expected_check_out_at and expected_check_out_at <= now:
        raise RoomServiceError(
            "Expected checkout must be after check-in time.",
            code="invalid_checkout_time",
            status_code=400,
        )

    stay = Stay.objects.create(
        restaurant=restaurant,
        guest=guest,
        status=StayStatus.ACTIVE,
        rate_mode=rate_mode,
        check_in_at=now,
        expected_check_out_at=expected_check_out_at,
        notes=notes,
        taken_by=taken_by,
    )

    companions = []
    if additional_guest_ids:
        existing_companions = list(
            Guest.objects.filter(restaurant=restaurant, pk__in=additional_guest_ids).exclude(pk=guest.pk)
        )
        companions.extend(existing_companions)
    if additional_guests_data:
        for g_data in additional_guests_data:
            companions.append(Guest.objects.create(restaurant=restaurant, **g_data))
    if companions:
        stay.additional_guests.add(*companions)

    StaySegment.objects.create(
        stay=stay,
        room=room,
        room_number_snapshot=room.room_number,
        rate_mode_snapshot=rate_mode,
        rate_snapshot=room.effective_rate(rate_mode),
        daily_cap_snapshot=room.effective_daily_rate(),
        started_at=now,
    )

    _force_status_change(
        room,
        RoomStatus.OCCUPIED,
        reason=f"Check-in: {guest.full_name}",
        changed_by=taken_by,
    )

    advance = _money(advance_amount)
    if advance > 0:
        if advance_method == PaymentMethod.DIGITAL and not advance_provider:
            raise RoomServiceError(
                "Select a bank / provider for digital advance payment.",
                code="digital_provider_required",
                status_code=400,
            )
        StayPayment.objects.create(
            stay=stay,
            amount=advance,
            method=advance_method,
            digital_provider=advance_provider if advance_method == PaymentMethod.DIGITAL else "",
            note="Advance at check-in",
            recorded_by=taken_by,
        )

    # ── Multi-room: add extra rooms under the same stay ──────────────────────
    for extra_room_id in (additional_room_ids or []):
        add_room_to_stay(stay=stay, room_id=extra_room_id, rate_mode=rate_mode, by=taken_by)

    return stay

    # ── This line is now the multi-room injection point ──────────────────────
@transaction.atomic
def add_guest_to_stay(
    *,
    stay: Stay,
    restaurant,
    guest_id=None,
    guest_data: dict | None = None,
) -> Stay:
    """Attach an additional guest / companion to an active stay."""
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError(
            "Cannot modify guests on a closed stay.",
            code="stay_not_active",
            status_code=400,
        )
    if guest_id:
        try:
            guest = Guest.objects.get(pk=guest_id, restaurant=restaurant)
        except Guest.DoesNotExist:
            raise RoomServiceError("Guest not found.", code="guest_not_found", status_code=404)
    elif guest_data:
        guest = Guest.objects.create(restaurant=restaurant, **guest_data)
    else:
        raise RoomServiceError(
            "Either guest_id or guest details are required.",
            code="guest_required",
            status_code=400,
        )

    if guest.pk != stay.guest_id:
        stay.additional_guests.add(guest)
    return stay


@transaction.atomic
def remove_guest_from_stay(*, stay: Stay, guest_id) -> Stay:
    """Remove an additional guest from an active stay."""
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError(
            "Cannot modify guests on a closed stay.",
            code="stay_not_active",
            status_code=400,
        )
    stay.additional_guests.remove(guest_id)
    return stay


@transaction.atomic
def shift_room(
    *,
    stay: Stay,
    new_room_id,
    from_room_id=None,
    rate_mode: str | None = None,
    reason: str = "",
    by=None,
) -> StaySegment:
    """Move an active stay (or a specific room in a multi-room stay) to another available room.

    Closes the target open StaySegment (freezes its room charge as a
    StayCharge row), marks the old room 'dirty', opens a new StaySegment on
    the new room, and marks the new room 'occupied'.
    """
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Only active stays can shift rooms.", code="stay_not_active", status_code=400)

    seg_qs = StaySegment.objects.select_for_update().filter(stay=stay, ended_at__isnull=True)
    if from_room_id:
        seg_qs = seg_qs.filter(room_id=from_room_id)
    current_seg = seg_qs.order_by("started_at").first()
    if current_seg is None:
        raise RoomServiceError("No open room segment found for this stay.", code="no_open_segment", status_code=400)

    if str(current_seg.room_id) == str(new_room_id):
        raise RoomServiceError("Guest is already in this room.", code="same_room", status_code=400)

    try:
        new_room = Room.objects.select_for_update(of=("self",)).select_related("room_type").get(
            pk=new_room_id, restaurant=stay.restaurant
        )
    except Room.DoesNotExist:
        raise RoomServiceError("Destination room not found.", code="room_not_found", status_code=404)

    if not new_room.is_active:
        raise RoomServiceError("Destination room is inactive.", code="room_inactive", status_code=400)

    if new_room.status != RoomStatus.AVAILABLE:
        raise RoomServiceError(
            f"Room {new_room.room_number} is '{new_room.status}' and not available.",
            code="room_unavailable",
            status_code=409,
        )

    if StaySegment.objects.filter(room=new_room, ended_at__isnull=True).exists():
        raise RoomServiceError(
            f"Room {new_room.room_number} already has an active stay.",
            code="room_occupied",
            status_code=409,
        )

    now = timezone.now()
    settings = _get_settings(stay.restaurant)

    current_seg.ended_at = now
    current_seg.save(update_fields=["ended_at"])

    pricing_res = segment_charge(current_seg, now, settings)
    if pricing_res.total_amount > 0:
        desc = f"Room {current_seg.room_number_snapshot} ({_pricing_unit_text(pricing_res)})"
        if pricing_res.late_fee > 0:
            desc += f" + late fee {pricing_res.late_fee}"
        StayCharge.objects.create(
            stay=stay,
            kind=ChargeKind.ROOM,
            description=desc,
            quantity=Decimal(pricing_res.units or 1),
            unit_price=current_seg.rate_snapshot,
            amount=pricing_res.total_amount,
            created_by=by,
        )

    if current_seg.room_id:
        old_room = Room.objects.select_for_update().get(pk=current_seg.room_id)
        _force_status_change(
            old_room,
            RoomStatus.DIRTY,
            reason=reason or f"Shifted to Room {new_room.room_number}",
            changed_by=by,
        )

    resolved_mode = rate_mode or current_seg.rate_mode_snapshot
    new_seg = StaySegment.objects.create(
        stay=stay,
        room=new_room,
        room_number_snapshot=new_room.room_number,
        rate_mode_snapshot=resolved_mode,
        rate_snapshot=new_room.effective_rate(resolved_mode),
        daily_cap_snapshot=new_room.effective_daily_rate(),
        started_at=now,
    )

    _force_status_change(
        new_room,
        RoomStatus.OCCUPIED,
        reason=reason or f"Shifted from Room {current_seg.room_number_snapshot}",
        changed_by=by,
    )

    if stay.rate_mode != resolved_mode:
        stay.rate_mode = resolved_mode
        stay.save(update_fields=["rate_mode", "updated_at"])

    return new_seg


@transaction.atomic
def extend_stay(*, stay: Stay, expected_check_out_at: datetime, by=None) -> Stay:
    """Update expected checkout time for an active stay."""
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Only active stays can be extended.", code="stay_not_active", status_code=400)
    if expected_check_out_at <= stay.check_in_at:
        raise RoomServiceError(
            "Expected checkout must be after check-in time.",
            code="invalid_checkout_time",
            status_code=400,
        )
    stay.expected_check_out_at = expected_check_out_at
    stay.save(update_fields=["expected_check_out_at", "updated_at"])
    return stay


@transaction.atomic
def add_charge(
    *,
    stay: Stay,
    kind: str = ChargeKind.EXTRA,
    description: str = "",
    quantity: Decimal = Decimal("1.00"),
    unit_price: Decimal | None = None,
    extra_service_id=None,
    by=None,
) -> StayCharge:
    """Append an extra service or manual adjustment charge to a stay's folio."""
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot add charges to a closed stay.", code="stay_not_active", status_code=400)

    if kind not in (ChargeKind.EXTRA, ChargeKind.ADJUSTMENT):
        raise RoomServiceError(
            "Only 'extra' or 'adjustment' charges can be added manually.",
            code="invalid_charge_kind",
            status_code=400,
        )

    extra_service = None
    if extra_service_id:
        try:
            extra_service = ExtraService.objects.get(pk=extra_service_id, restaurant=stay.restaurant)
        except ExtraService.DoesNotExist:
            raise RoomServiceError("Extra service not found.", code="service_not_found", status_code=404)
        if not description:
            description = extra_service.name
        if unit_price is None:
            unit_price = extra_service.default_price

    if not description or not description.strip():
        raise RoomServiceError("Charge description is required.", code="description_required", status_code=400)
    if unit_price is None:
        raise RoomServiceError("Unit price is required.", code="price_required", status_code=400)

    qty = _money(quantity)
    if qty <= 0:
        raise RoomServiceError("Quantity must be greater than zero.", code="invalid_quantity", status_code=400)

    price = _money(unit_price)
    amount = _money(qty * price)

    return StayCharge.objects.create(
        stay=stay,
        kind=kind,
        description=description.strip(),
        quantity=qty,
        unit_price=price,
        amount=amount,
        extra_service=extra_service,
        created_by=by,
    )


@transaction.atomic
def void_charge(*, charge: StayCharge, reason: str, by=None) -> StayCharge:
    """Mark a folio charge as voided (never deleted)."""
    charge = StayCharge.objects.select_for_update().select_related("stay").get(pk=charge.pk)
    if charge.stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot void charges on a closed stay.", code="stay_not_active", status_code=400)
    if charge.voided:
        raise RoomServiceError("Charge is already voided.", code="already_voided", status_code=409)
    if not reason or not reason.strip():
        raise RoomServiceError("A reason is required to void a charge.", code="reason_required", status_code=400)

    charge.voided = True
    charge.void_reason = reason.strip()
    charge.voided_by = by
    charge.voided_at = timezone.now()
    charge.save(update_fields=["voided", "void_reason", "voided_by", "voided_at"])
    return charge


@transaction.atomic
def record_payment(
    *,
    stay: Stay,
    amount: Decimal,
    method: str = PaymentMethod.CASH,
    digital_provider: str = "",
    reference: str = "",
    note: str = "",
    by=None,
) -> StayPayment:
    """Record an advance, partial payment, or refund (negative amount) on a stay."""
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot record payments on a closed stay.", code="stay_not_active", status_code=400)

    amt = _money(amount)
    if amt == _ZERO:
        raise RoomServiceError("Payment amount cannot be zero.", code="invalid_amount", status_code=400)

    if method == PaymentMethod.DIGITAL and amt > _ZERO and not digital_provider:
        raise RoomServiceError(
            "Select a bank / provider for digital payment.",
            code="digital_provider_required",
            status_code=400,
        )

    return StayPayment.objects.create(
        stay=stay,
        amount=amt,
        method=method,
        digital_provider=digital_provider if method == PaymentMethod.DIGITAL else "",
        reference=reference,
        note=note,
        recorded_by=by,
    )


# ── Folio Preview ────────────────────────────────────────────────────────────

@dataclass
class OpenSegmentPreview:
    segment_id: str
    room_number: str
    rate_mode: str
    rate: Decimal
    started_at: datetime
    as_of: datetime
    pricing: SegmentPricing


@dataclass
class FolioPreview:
    stay_id: str
    as_of: datetime
    charges: list[StayCharge] = field(default_factory=list)
    open_segments: list[OpenSegmentPreview] = field(default_factory=list)
    payments: list[StayPayment] = field(default_factory=list)
    room_total: Decimal = _ZERO
    food_total: Decimal = _ZERO
    extra_total: Decimal = _ZERO
    adjustment_total: Decimal = _ZERO
    subtotal: Decimal = _ZERO
    discount_type: str = "amount"
    discount_value: Decimal = _ZERO
    discount_amount: Decimal = _ZERO
    service_charge_type: str = "percent"
    service_charge_value: Decimal = _ZERO
    service_charge_amount: Decimal = _ZERO
    vat_type: str = "percent"
    vat_value: Decimal = _ZERO
    vat_amount: Decimal = _ZERO
    grand_total: Decimal = _ZERO
    payments_total: Decimal = _ZERO
    balance_due: Decimal = _ZERO


def preview_folio(
    stay: Stay,
    *,
    as_of: datetime | None = None,
    discount_type: str = "amount",
    discount_value: Decimal = _ZERO,
    service_charge_type: str | None = None,
    service_charge_value: Decimal | None = None,
    vat_type: str | None = None,
    vat_value: Decimal | None = None,
) -> FolioPreview:
    """Compute a live folio snapshot for a stay without mutating anything."""
    now = as_of or timezone.now()
    settings = _get_settings(stay.restaurant)

    sc_type = service_charge_type if service_charge_type is not None else settings.service_charge_type
    sc_val = _money(service_charge_value if service_charge_value is not None else settings.service_charge_value)
    v_type = vat_type if vat_type is not None else settings.vat_type
    v_val = _money(vat_value if vat_value is not None else settings.vat_value)
    disc_val = _money(discount_value)

    charges = list(stay.charges.filter(voided=False).order_by("created_at"))
    payments = list(stay.payments.order_by("recorded_at"))

    room_total = _ZERO
    food_total = _ZERO
    extra_total = _ZERO
    adjustment_total = _ZERO

    for ch in charges:
        if ch.kind == ChargeKind.ROOM:
            room_total += ch.amount
        elif ch.kind == ChargeKind.FOOD:
            food_total += ch.amount
        elif ch.kind == ChargeKind.EXTRA:
            extra_total += ch.amount
        elif ch.kind == ChargeKind.ADJUSTMENT:
            adjustment_total += ch.amount

    open_segments: list[OpenSegmentPreview] = []
    for seg in stay.segments.filter(ended_at__isnull=True).order_by("started_at"):
        p = segment_charge(seg, now, settings)
        room_total += p.total_amount
        open_segments.append(
            OpenSegmentPreview(
                segment_id=str(seg.id),
                room_number=seg.room_number_snapshot,
                rate_mode=seg.rate_mode_snapshot,
                rate=seg.rate_snapshot,
                started_at=seg.started_at,
                as_of=now,
                pricing=p,
            )
        )

    room_total = _money(room_total)
    food_total = _money(food_total)
    extra_total = _money(extra_total)
    adjustment_total = _money(adjustment_total)
    subtotal = _money(room_total + food_total + extra_total + adjustment_total)

    discount_amount = _resolve_adjustment(discount_type, disc_val, subtotal)
    if discount_amount > subtotal:
        raise RoomServiceError(
            "Discount cannot exceed folio subtotal.",
            code="invalid_discount",
            status_code=400,
        )
    taxable = _money(subtotal - discount_amount)
    sc_amount = _resolve_adjustment(sc_type, sc_val, taxable)
    vat_amount = _resolve_adjustment(v_type, v_val, _money(taxable + sc_amount))
    grand_total = _money(taxable + sc_amount + vat_amount)

    payments_total = _money(sum((p.amount for p in payments), _ZERO))
    balance_due = _money(grand_total - payments_total)

    return FolioPreview(
        stay_id=str(stay.id),
        as_of=now,
        charges=charges,
        open_segments=open_segments,
        payments=payments,
        room_total=room_total,
        food_total=food_total,
        extra_total=extra_total,
        adjustment_total=adjustment_total,
        subtotal=subtotal,
        discount_type=discount_type,
        discount_value=disc_val,
        discount_amount=discount_amount,
        service_charge_type=sc_type,
        service_charge_value=sc_val,
        service_charge_amount=sc_amount,
        vat_type=v_type,
        vat_value=v_val,
        vat_amount=vat_amount,
        grand_total=grand_total,
        payments_total=payments_total,
        balance_due=balance_due,
    )


# ─── Phase 3: Room Food Orders & Checkout ────────────────────────────────────

from billing import services as billing_services
from billing.models import Customer as BillingCustomer
from dues import services as due_services
from orders import services as order_services
from orders.models import Order, OrderStatus, OrderType

from .models import InvoiceCounter, StayInvoice, StayInvoiceLine, StayOrder


def next_invoice_no(restaurant) -> int:
    counter, _ = InvoiceCounter.objects.get_or_create(restaurant=restaurant)
    counter = InvoiceCounter.objects.select_for_update().get(pk=counter.pk)
    counter.last_value += 1
    counter.save(update_fields=["last_value"])
    return counter.last_value


@transaction.atomic
def create_room_order(
    *,
    stay: Stay,
    items_payload: list[dict],
    room_number: str | None = None,
    comment: str = "",
    taken_by=None,
) -> Order:
    """Place room-service food on the stay's open ticket, or create one.

    ``room_number`` selects which room's segment to label the kitchen ticket.
    When omitted, the primary (earliest) segment is used. This is critical for
    multi-room family stays so each kitchen ticket names the correct room.
    """
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot place food orders on a closed stay.", code="stay_not_active", status_code=400)

    open_segs = stay.segments.filter(ended_at__isnull=True).order_by("started_at")

    if room_number and room_number.strip():
        seg = open_segs.filter(room_number_snapshot=room_number.strip()).first()
        if seg is None:
            raise RoomServiceError(
                f"Room {room_number} is not currently active in this stay.",
                code="room_not_in_stay",
                status_code=400,
            )
    else:
        seg = open_segs.first()

    if seg is None:
        raise RoomServiceError("No active room segment found for this stay.", code="no_open_segment", status_code=400)

    room_label = seg.room_number_snapshot

    normalized_items = [
        {**row, "order_type": OrderType.ROOM}
        for row in items_payload
    ]

    # Reuse an open order for THE SAME ROOM (not any room in the stay)
    open_order_ids = StayOrder.objects.filter(
        stay=stay,
        posted_to_folio=False,
        room_number_snapshot=room_label,
    ).order_by("-created_at").values_list("order_id", flat=True)
    existing_order = (
        Order.objects.select_for_update()
        .filter(
            pk__in=open_order_ids,
            restaurant=stay.restaurant,
            order_type=OrderType.ROOM,
            status__in=[OrderStatus.PENDING, OrderStatus.SERVED],
        )
        .order_by("-created_at")
        .first()
    )
    if existing_order is not None:
        return order_services.add_items_to_order(
            order=existing_order,
            items_payload=normalized_items,
            taken_by=taken_by,
        )

    order = order_services.create_order(
        restaurant=stay.restaurant,
        items_payload=normalized_items,
        table=None,
        table_name_override=f"Room {room_label}",
        comment=comment,
        taken_by=taken_by,
    )

    StayOrder.objects.create(
        stay=stay,
        order_id=order.id,
        order_no_snapshot=order.order_no,
        room_number_snapshot=room_label,
    )
    return order


@transaction.atomic
def add_items_to_room_order(*, order_id, restaurant, items_payload: list[dict], taken_by=None) -> Order:
    """Add menu items to an existing order through its linked active stay."""
    link = (
        StayOrder.objects.select_for_update()
        .select_related("stay")
        .filter(order_id=order_id, stay__restaurant=restaurant)
        .first()
    )
    if link is None:
        raise RoomServiceError("Room order not found.", code="order_not_linked", status_code=404)
    if link.stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot add food to a closed stay.", code="stay_not_active", status_code=400)
    if link.posted_to_folio:
        raise RoomServiceError("This room order has already been posted to the folio.", code="already_posted", status_code=409)

    order = Order.objects.select_for_update().filter(pk=order_id, restaurant=restaurant).first()
    if order is None or order.order_type != OrderType.ROOM:
        raise RoomServiceError("Room order not found.", code="order_not_found", status_code=404)

    normalized_items = [{**row, "order_type": OrderType.ROOM} for row in items_payload]
    return order_services.add_items_to_order(
        order=order, items_payload=normalized_items, taken_by=taken_by,
    )


@transaction.atomic
def post_order_to_room(*, stay: Stay, order_id, by=None) -> list[StayCharge]:
    """Freeze a served room food order onto the stay's folio and deduct stock.

    Runs assert_billable -> build_totals -> deduct_inventory_for_bill ->
    mark_settled -> StayCharge(kind=FOOD) rows.
    """
    stay = Stay.objects.select_for_update().get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("Cannot post orders to a closed stay.", code="stay_not_active", status_code=400)

    stay_order = (
        StayOrder.objects.select_for_update()
        .filter(order_id=order_id)
        .select_related("stay")
        .first()
    )
    if stay_order is not None and stay_order.stay_id != stay.id:
        raise RoomServiceError("Order is linked to a different room account.", code="order_linked_elsewhere", status_code=409)

    if stay_order is not None and stay_order.posted_to_folio:
        raise RoomServiceError("Order has already been posted to this folio.", code="already_posted", status_code=409)

    try:
        order = Order.objects.select_for_update().get(pk=order_id, restaurant=stay.restaurant)
    except Order.DoesNotExist:
        raise RoomServiceError("Order not found.", code="order_not_found", status_code=404)

    items = list(order.items.select_related("menu_item", "variant").prefetch_related("addons"))
    try:
        billing_services.assert_billable(order, items)
    except billing_services.BillingError as exc:
        raise RoomServiceError(str(exc), code=exc.code, status_code=exc.status_code)

    if stay_order is None:
        stay_order = StayOrder.objects.create(
            stay=stay,
            order_id=order.id,
            order_no_snapshot=order.order_no,
        )

    table_amount, table_minutes = order.table_charge_until(timezone.now())
    totals = billing_services.build_totals(
        items,
        line_adjustments={},
        discount_type="amount",
        discount_value=_ZERO,
        service_charge_type="amount",
        service_charge_value=_ZERO,
        vat_type="amount",
        vat_value=_ZERO,
        delivery_charge_name=order.delivery_charge_name,
        delivery_charge_amount=order.delivery_charge_amount,
        table_charge_amount=table_amount,
        table_billed_minutes=table_minutes,
    )

    billing_services.deduct_inventory_for_bill(order, items, totals.lines, by)
    order_services.mark_settled(order)

    created_charges: list[StayCharge] = []
    for line in totals.lines:
        if line.quantity <= 0:
            continue
        desc = f"{line.name} ({line.variant_name})" if line.variant_name else line.name
        desc = f"[Order #{order.order_no}] {desc}"
        ch = StayCharge.objects.create(
            stay=stay,
            kind=ChargeKind.FOOD,
            description=desc,
            quantity=Decimal(line.quantity),
            unit_price=line.unit_price,
            amount=line.line_total,
            order_id=order.id,
            created_by=by,
        )
        created_charges.append(ch)

    automatic_charges = [
        ("Packaging charge", totals.packaging_charge_amount),
        (totals.delivery_charge_name or "Delivery charge", totals.delivery_charge_amount),
        (f"Table charge ({totals.table_billed_minutes} minutes)", totals.table_charge_amount),
    ]
    for description, amount in automatic_charges:
        if amount <= _ZERO:
            continue
        ch = StayCharge.objects.create(
            stay=stay,
            kind=ChargeKind.FOOD,
            description=f"[Order #{order.order_no}] {description}",
            quantity=Decimal("1"),
            unit_price=amount,
            amount=amount,
            order_id=order.id,
            created_by=by,
        )
        created_charges.append(ch)

    stay_order.posted_to_folio = True
    stay_order.posted_at = timezone.now()
    stay_order.save(update_fields=["posted_to_folio", "posted_at"])
    return created_charges


@transaction.atomic
def check_out(
    *,
    stay: Stay,
    discount_type: str = "amount",
    discount_value: Decimal = _ZERO,
    service_charge_type: str | None = None,
    service_charge_value: Decimal | None = None,
    vat_type: str | None = None,
    vat_value: Decimal | None = None,
    cash_amount: Decimal = _ZERO,
    digital_amount: Decimal = _ZERO,
    digital_provider: str = "",
    tip_amount: Decimal = _ZERO,
    record_due: bool = True,
    customer_id=None,
    by=None,
) -> StayInvoice:
    """Finalize a stay, generate a frozen StayInvoice, handle due, and mark rooms dirty."""
    stay = Stay.objects.select_for_update().select_related("guest", "restaurant").get(pk=stay.pk)
    if stay.status != StayStatus.ACTIVE:
        raise RoomServiceError("This stay has already been closed.", code="stay_not_active", status_code=409)

    # 1. Check linked room food orders: block if any order still has pending items.
    stay_orders = list(stay.stay_orders.select_for_update())
    if stay_orders:
        order_ids = [so.order_id for so in stay_orders]
        orders_by_id = {
            o.id: o
            for o in Order.objects.select_for_update().filter(pk__in=order_ids).prefetch_related("items")
        }
        for so in stay_orders:
            order = orders_by_id.get(so.order_id)
            if order is None:
                continue
            pending = [i for i in order.items.all() if i.remaining_quantity > 0]
            if pending:
                raise RoomServiceError(
                    f"Order #{order.order_no} still has {len(pending)} pending item(s). Serve or cancel them before checkout.",
                    code="items_pending",
                    status_code=400,
                )
            if not so.posted_to_folio and order.status != OrderStatus.SETTLED:
                if any(i.billable_quantity > 0 for i in order.items.all()):
                    post_order_to_room(stay=stay, order_id=order.id, by=by)

    now = timezone.now()
    settings = _get_settings(stay.restaurant)

    # 2. Close open segments, freeze room charges, and mark rooms dirty.
    open_segments = list(
        StaySegment.objects.select_for_update()
        .filter(stay=stay, ended_at__isnull=True)
        .order_by("started_at")
    )
    for seg in open_segments:
        seg.ended_at = now
        seg.save(update_fields=["ended_at"])
        pricing_res = segment_charge(seg, now, settings)
        if pricing_res.total_amount > 0:
            desc = f"Room {seg.room_number_snapshot} ({_pricing_unit_text(pricing_res)})"
            if pricing_res.late_fee > 0:
                desc += f" + late fee {pricing_res.late_fee}"
            StayCharge.objects.create(
                stay=stay,
                kind=ChargeKind.ROOM,
                description=desc,
                quantity=Decimal(pricing_res.units or 1),
                unit_price=seg.rate_snapshot,
                amount=pricing_res.total_amount,
                created_by=by,
            )
        if seg.room_id:
            room = Room.objects.select_for_update().get(pk=seg.room_id)
            _force_status_change(
                room,
                RoomStatus.DIRTY,
                reason=f"Check-out: {stay.guest.full_name}",
                changed_by=by,
            )

    # 3. Compute final folio totals (all segments are now closed).
    folio = preview_folio(
        stay,
        as_of=now,
        discount_type=discount_type,
        discount_value=discount_value,
        service_charge_type=service_charge_type,
        service_charge_value=service_charge_value,
        vat_type=vat_type,
        vat_value=vat_value,
    )

    cash_amt = _money(cash_amount)
    digital_amt = _money(digital_amount)
    tip_amt = _money(tip_amount)
    if digital_amt > 0 and not digital_provider:
        raise RoomServiceError(
            "Select a bank / provider for the digital amount.",
            code="digital_provider_required",
            status_code=400,
        )

    prior_paid = folio.payments_total
    checkout_received = _money(cash_amt + digital_amt)
    balance = _money(folio.grand_total + tip_amt - prior_paid - checkout_received)

    if balance > 0:
        due_amount, change_returned = balance, _ZERO
    elif balance < 0:
        due_amount, change_returned = _ZERO, -balance
    else:
        due_amount, change_returned = _ZERO, _ZERO

    if due_amount > 0 and not record_due:
        raise RoomServiceError(
            "The payment is short. Enable adding the remaining balance to the guest's due account to continue.",
            code="record_due_required",
            status_code=400,
        )

    # Record checkout payment(s) if received now
    if cash_amt > 0:
        StayPayment.objects.create(
            stay=stay,
            amount=cash_amt,
            method=PaymentMethod.CASH,
            note="Checkout payment",
            recorded_by=by,
        )
    if digital_amt > 0:
        StayPayment.objects.create(
            stay=stay,
            amount=digital_amt,
            method=PaymentMethod.DIGITAL,
            digital_provider=digital_provider,
            note="Checkout payment",
            recorded_by=by,
        )

    inv_no = next_invoice_no(stay.restaurant)
    prefix = (settings.invoice_prefix or "INV").strip() or "INV"
    inv_code = f"{prefix}-{inv_no:04d}"

    # 4. Handle due ledger if balance remains unpaid
    resolved_customer_id = customer_id or stay.guest.customer_id
    if due_amount > 0:
        if resolved_customer_id:
            try:
                customer = BillingCustomer.objects.get(pk=resolved_customer_id, restaurant=stay.restaurant)
            except BillingCustomer.DoesNotExist:
                raise RoomServiceError("Customer not found.", code="customer_not_found", status_code=404)
        else:
            # Keep checkout dues attached to the same billing customer shown
            # in Customer Due. Reuse a matching phone record where possible;
            # otherwise create one from the stay guest before adding the due.
            guest_phone = (stay.guest.phone or "").strip()
            customer = None
            if guest_phone:
                customer = (
                    BillingCustomer.objects.select_for_update()
                    .filter(restaurant=stay.restaurant, phone=guest_phone)
                    .order_by("created_at")
                    .first()
                )
            if customer is None:
                customer = BillingCustomer.objects.create(
                    restaurant=stay.restaurant,
                    full_name=stay.guest.full_name,
                    phone=guest_phone,
                    address=stay.guest.address,
                )
        if stay.guest.customer_id != customer.id:
            stay.guest.customer_id = customer.id
            stay.guest.save(update_fields=["customer_id", "updated_at"])
        resolved_customer_id = customer.id
        due_services.add_due(
            customer,
            bill_amount=due_amount,
            paid=_ZERO,
            date=timezone.localdate(),
            remarks=f"Room Invoice {inv_code} ({stay.guest.full_name})",
        )

    all_segments = list(stay.segments.order_by("started_at"))
    room_numbers = ", ".join(dict.fromkeys(s.room_number_snapshot for s in all_segments))

    invoice = StayInvoice.objects.create(
        restaurant=stay.restaurant,
        stay=stay,
        invoice_no=inv_no,
        invoice_code=inv_code,
        guest_name_snapshot=stay.guest.full_name,
        guest_phone_snapshot=stay.guest.phone,
        room_numbers_snapshot=room_numbers,
        check_in_at=stay.check_in_at,
        check_out_at=now,
        room_total=folio.room_total,
        food_total=folio.food_total,
        extra_total=folio.extra_total,
        adjustment_total=folio.adjustment_total,
        subtotal=folio.subtotal,
        discount_type=folio.discount_type,
        discount_value=folio.discount_value,
        discount_amount=folio.discount_amount,
        service_charge_type=folio.service_charge_type,
        service_charge_value=folio.service_charge_value,
        service_charge_amount=folio.service_charge_amount,
        vat_type=folio.vat_type,
        vat_value=folio.vat_value,
        vat_amount=folio.vat_amount,
        grand_total=folio.grand_total,
        advance_paid=prior_paid,
        tip_amount=tip_amt,
        cash_amount=cash_amt,
        digital_amount=digital_amt,
        digital_provider=digital_provider if digital_amt > 0 else "",
        change_returned=change_returned,
        due_amount=due_amount,
        customer_id=resolved_customer_id,
        settled_by=by,
    )

    StayInvoiceLine.objects.bulk_create(
        [
            StayInvoiceLine(
                invoice=invoice,
                kind=ch.kind,
                description=ch.description,
                quantity=ch.quantity,
                unit_price=ch.unit_price,
                amount=ch.amount,
            )
            for ch in folio.charges
        ]
    )

    stay.status = StayStatus.CHECKED_OUT
    stay.check_out_at = now
    stay.save(update_fields=["status", "check_out_at", "updated_at"])

    return invoice
