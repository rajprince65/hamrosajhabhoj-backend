"""Time-based table charge.

A table can carry an hourly rate (Table.hourly_charge). The charge for a
stay is worked out in whole half-hour blocks, always rounded DOWN:

    1h 35m  -> 3 blocks (1h 30m billed)
    1h 29m  -> 2 blocks (1h 00m billed)
    0h 25m  -> 0 blocks (nothing billed yet)

Each block costs half the hourly rate. Pure functions, no DB access, so
they're trivial to unit-test and safe to call from serializers/services.
"""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

BLOCK_MINUTES = 30
_TWO_PLACES = Decimal("0.01")


def billable_blocks(started_at: datetime | None, ended_at: datetime) -> int:
    """Whole half-hour blocks between the two moments (partial block dropped)."""
    if started_at is None or ended_at <= started_at:
        return 0
    return int((ended_at - started_at).total_seconds() // (BLOCK_MINUTES * 60))


def table_usage_charge(hourly_rate, started_at: datetime | None, ended_at: datetime) -> tuple[Decimal, int]:
    """Returns (amount, billed_minutes) for one stretch of table use."""
    rate = Decimal(hourly_rate or 0)
    if rate <= 0:
        # Free table: nothing to bill, and no "billed time" to report either.
        return Decimal("0.00"), 0
    blocks = billable_blocks(started_at, ended_at)
    amount = (rate * blocks * BLOCK_MINUTES / 60).quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    return amount, blocks * BLOCK_MINUTES