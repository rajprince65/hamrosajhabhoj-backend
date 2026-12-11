"""
Pure room pricing calculations — no database access.

Timezone rule: all calendar-night boundaries use Asia/Kathmandu local time,
never UTC.

Hourly pricing:
  - The minimum billable hours are charged as soon as the stay starts.
  - After those hours, each complete ``grace_minutes`` interval adds a
    proportional hourly charge (15 minutes = one quarter of the hourly rate).
  - Capped at ``daily_cap`` when ``daily_cap > 0``.

Daily pricing (calendar nights):
  - Number of calendar nights between local check-in date and local check-out
    date, minimum 1 night whenever ``ended_at > started_at``.
  - If ``ended_at`` in local time is on a later date (or same date if
    applicable) past ``checkout_time + late_grace_minutes``, ``late_fee`` is
    added.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

KATHMANDU_TZ = ZoneInfo("Asia/Kathmandu")
_TWO_PLACES = Decimal("0.01")
_ZERO = Decimal("0.00")


def _money(value) -> Decimal:
    return Decimal(value).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)


def _to_local(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KATHMANDU_TZ)
    return dt.astimezone(KATHMANDU_TZ)


@dataclass(frozen=True)
class SegmentPricing:
    rate_mode: str
    units: int | Decimal
    unit_label: str  # "hour" | "night"
    base_amount: Decimal
    late_fee: Decimal
    total_amount: Decimal


def hourly_charge(
    rate,
    started_at: datetime,
    ended_at: datetime,
    *,
    min_hours: int = 1,
    grace_minutes: int = 15,
    daily_cap=None,
) -> SegmentPricing:
    """Charge the minimum at check-in and prorate later time in fixed intervals."""
    hourly_rate = _money(rate or 0)
    if hourly_rate <= 0 or ended_at < started_at:
        return SegmentPricing(
            rate_mode="hourly",
            units=0,
            unit_label="hour",
            base_amount=_ZERO,
            late_fee=_ZERO,
            total_amount=_ZERO,
        )

    elapsed_seconds = max(0, int((ended_at - started_at).total_seconds()))
    minimum_hours = max(1, int(min_hours or 1))
    interval_seconds = max(1, int(grace_minutes or 15)) * 60
    minimum_seconds = minimum_hours * 60 * 60
    completed_intervals = max(0, (elapsed_seconds - minimum_seconds) // interval_seconds)
    interval_hours = Decimal(interval_seconds) / Decimal(60 * 60)
    billed_hours = Decimal(minimum_hours) + Decimal(completed_intervals) * interval_hours

    amount = _money(hourly_rate * billed_hours)
    if daily_cap is not None:
        cap = _money(daily_cap)
        if cap > 0:
            amount = min(amount, cap)

    return SegmentPricing(
        rate_mode="hourly",
        units=billed_hours,
        unit_label="hour",
        base_amount=amount,
        late_fee=_ZERO,
        total_amount=amount,
    )


def daily_charge(
    rate,
    started_at: datetime,
    ended_at: datetime,
    *,
    checkout_time: time = time(12, 0),
    late_grace_minutes: int = 30,
    late_fee=Decimal("0"),
) -> SegmentPricing:
    """Compute calendar-night room charge in Asia/Kathmandu local time."""
    daily_rate = _money(rate or 0)
    if ended_at <= started_at:
        return SegmentPricing(
            rate_mode="daily",
            units=0,
            unit_label="night",
            base_amount=_ZERO,
            late_fee=_ZERO,
            total_amount=_ZERO,
        )

    start_local = _to_local(started_at)
    end_local = _to_local(ended_at)

    nights = max((end_local.date() - start_local.date()).days, 1)
    base_amount = _money(daily_rate * nights)

    applied_late_fee = _ZERO
    fee = _money(late_fee or 0)
    if fee > 0:
        # Late-checkout threshold on the checkout calendar date
        cutoff = datetime.combine(end_local.date(), checkout_time, tzinfo=KATHMANDU_TZ)
        cutoff_with_grace = cutoff + timedelta(minutes=late_grace_minutes)
        if end_local > cutoff_with_grace:
            applied_late_fee = fee

    return SegmentPricing(
        rate_mode="daily",
        units=nights,
        unit_label="night",
        base_amount=base_amount,
        late_fee=applied_late_fee,
        total_amount=_money(base_amount + applied_late_fee),
    )


def segment_charge(segment, ended_at: datetime, settings) -> SegmentPricing:
    """Dispatch pricing calculation for a StaySegment using RoomSettings."""
    if segment.rate_mode_snapshot == "hourly":
        return hourly_charge(
            segment.rate_snapshot,
            segment.started_at,
            ended_at,
            min_hours=settings.hourly_min_hours,
            grace_minutes=settings.hourly_grace_minutes,
            daily_cap=segment.daily_cap_snapshot,
        )
    return daily_charge(
        segment.rate_snapshot,
        segment.started_at,
        ended_at,
        checkout_time=settings.default_checkout_time,
        late_grace_minutes=settings.late_checkout_grace_minutes,
        late_fee=settings.late_checkout_fee,
    )
