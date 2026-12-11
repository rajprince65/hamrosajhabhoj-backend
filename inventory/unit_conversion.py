"""Unit conversion between the StockUnit choices.

A recipe row's amount can be written in a different (but dimensionally
compatible) unit than the stock item it consumes is stocked in — e.g. a
recipe can call for "150 g" of an ingredient that's stocked in kg, or
"0.5 L" of something stocked in ml. This module is the single place that
knows which StockUnit values are inter-convertible and how, so both the
serializers (validation) and services.py (actual deduction math) stay in
sync.

Each dict below maps a StockUnit to how many of a canonical base unit one
of it is worth. Two units are convertible only if they appear in the same
table. `pcs`/`dozen` are convertible with each other; `bag` is treated as
its own unit (recipes must be written in `bag` if the stock item is
stocked in `bag` — there's no universal "how many pcs in a bag").
"""
from decimal import Decimal

from .models import StockUnit

_MASS_TO_GRAMS = {
    StockUnit.KG: Decimal("1000"),
    StockUnit.G: Decimal("1"),
}
_VOLUME_TO_ML = {
    StockUnit.L: Decimal("1000"),
    StockUnit.ML: Decimal("1"),
}
_COUNT_TO_PCS = {
    StockUnit.PCS: Decimal("1"),
    StockUnit.DOZEN: Decimal("12"),
}
_BAG = {
    StockUnit.BAG: Decimal("1"),
}

_CONVERSION_TABLES = [_MASS_TO_GRAMS, _VOLUME_TO_ML, _COUNT_TO_PCS, _BAG]


class IncompatibleUnitsError(ValueError):
    def __init__(self, from_unit: str, to_unit: str):
        self.from_unit = from_unit
        self.to_unit = to_unit
        super().__init__(f"Cannot convert '{from_unit}' to '{to_unit}': incompatible units")


def units_compatible(unit_a: str, unit_b: str) -> bool:
    if unit_a == unit_b:
        return True
    return any(unit_a in table and unit_b in table for table in _CONVERSION_TABLES)


def convert_quantity(amount: Decimal, from_unit: str, to_unit: str) -> Decimal:
    """Convert `amount` expressed in `from_unit` into `to_unit`. Raises
    IncompatibleUnitsError if the two units aren't in the same dimension
    (e.g. trying to convert `kg` into `pcs`)."""
    if from_unit == to_unit:
        return amount
    for table in _CONVERSION_TABLES:
        if from_unit in table and to_unit in table:
            grams_or_ml_or_pcs = amount * table[from_unit]
            return grams_or_ml_or_pcs / table[to_unit]
    raise IncompatibleUnitsError(from_unit, to_unit)