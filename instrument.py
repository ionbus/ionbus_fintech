"""Scalar calculations for linear instruments with fixed ticks and lots."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction
from functools import cache

from numpy import floating, integer

_Number = Decimal | str | int | float | integer | floating
_SETTING = "IONBUS_FINTECH_AS_DECIMAL"


class Rounding(StrEnum):
    """Directions on the number line. NEAREST breaks ties toward even."""

    NEAREST = "nearest"
    UP = "up"
    DOWN = "down"
    TOWARD_ZERO = "toward_zero"
    AWAY_FROM_ZERO = "away_from_zero"
    HALF_AWAY_FROM_ZERO = "half_away_from_zero"


@cache
def _default_as_decimal() -> bool:
    value = os.environ.get(_SETTING, "true").strip().lower()
    if value in {"true", "yes", "on", "1"}:
        return True
    if value in {"false", "no", "off", "0"}:
        return False
    raise ValueError(f"Invalid {_SETTING} value: {value!r}")


def _output(value: Decimal, as_decimal: bool | None) -> Decimal | float:
    if as_decimal is None:
        as_decimal = _default_as_decimal()
    return value if as_decimal else float(value)


def _decimal(value: _Number, name: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{name} must be a finite number") from None
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def _positive(value: _Number, name: str) -> Decimal:
    result = _decimal(value, name)
    if result <= 0:
        raise ValueError(f"{name} must be positive")
    return result


def _tolerance(value: _Number, name: str) -> Decimal:
    result = _decimal(value, name)
    if not 0 <= result < Decimal("0.5"):
        raise ValueError(f"{name} must be in [0, 0.5)")
    return result


def _count(
    value: Decimal,
    step: Decimal,
    tolerance: Decimal,
    rounding: Rounding | None,
) -> int | None:
    """Return the increment count, or None for an unaligned strict input."""
    # Decimal division can round a quotient onto a tie or tolerance boundary.
    ratio = Fraction(value) / Fraction(step)
    lower, remainder = divmod(ratio.numerator, ratio.denominator)
    denominator = ratio.denominator
    margin = Fraction(tolerance) * denominator
    if remainder <= margin:
        return lower
    if denominator - remainder <= margin:
        return lower + 1
    if rounding is None:
        return None

    if rounding == Rounding.UP:
        return lower + 1
    if rounding == Rounding.DOWN:
        return lower
    if rounding == Rounding.TOWARD_ZERO:
        return lower + int(value < 0)
    if rounding == Rounding.AWAY_FROM_ZERO:
        return lower + int(value > 0)
    if 2 * remainder == denominator:
        if rounding == Rounding.HALF_AWAY_FROM_ZERO:
            return lower + int(value > 0)
        return lower + lower % 2
    return lower + int(2 * remainder > denominator)


@dataclass(frozen=True, init=False)
class Instrument:
    """A reusable instrument definition with amounts in its own currency."""

    tick_size: Decimal
    lot_size: Decimal | None
    multiplier: Decimal
    currency: str
    calendar: str | None
    tick_tolerance: Decimal
    lot_tolerance: Decimal
    allow_negative_prices: bool

    def __init__(
        self,
        tick_size: _Number,
        lot_size: _Number | None = 1,
        multiplier: _Number = 1,
        currency: str = "USD",
        calendar: str | None = None,
        tick_tolerance: _Number = "1e-6",
        lot_tolerance: _Number = "1e-6",
        allow_negative_prices: bool = False,
    ) -> None:
        if not isinstance(allow_negative_prices, bool):
            raise TypeError("allow_negative_prices must be a bool")
        object.__setattr__(
            self, "allow_negative_prices", allow_negative_prices
        )
        if not isinstance(currency, str) or not currency.strip():
            raise ValueError("currency must be a nonempty string")
        if calendar is not None and (
            not isinstance(calendar, str) or not calendar.strip()
        ):
            raise ValueError("calendar must be a nonempty name or None")
        lot = None if lot_size is None else _positive(lot_size, "lot_size")
        object.__setattr__(
            self, "tick_size", _positive(tick_size, "tick_size")
        )
        object.__setattr__(self, "lot_size", lot)
        object.__setattr__(
            self, "multiplier", _positive(multiplier, "multiplier")
        )
        object.__setattr__(self, "currency", currency)
        object.__setattr__(self, "calendar", calendar)
        object.__setattr__(
            self,
            "tick_tolerance",
            _tolerance(tick_tolerance, "tick_tolerance"),
        )
        object.__setattr__(
            self, "lot_tolerance", _tolerance(lot_tolerance, "lot_tolerance")
        )

    def _price(self, price: _Number, name: str = "price") -> Decimal:
        value = _decimal(price, name)
        if value < 0 and not self.allow_negative_prices:
            raise ValueError(f"{name} cannot be negative for this instrument")
        return value

    def get_tick_size(
        self, price: _Number | None = None, *, as_decimal: bool | None = None
    ) -> Decimal | float:
        """Return the fixed increment at any price."""
        if price is not None:
            self._price(price)
        return _output(self.tick_size, as_decimal)

    def tick_value(
        self, price: _Number | None = None, *, as_decimal: bool | None = None
    ) -> Decimal | float:
        """Return the cash value of one tick for one unit."""
        if price is not None:
            self._price(price)
        return _output(self.tick_size * self.multiplier, as_decimal)

    def is_valid_price(self, price: _Number) -> bool:
        """Check tick alignment including tolerance."""
        try:
            value = self._price(price)
        except ValueError:
            return False
        return (
            _count(value, self.tick_size, self.tick_tolerance, None)
            is not None
        )

    def is_valid_quantity(self, quantity: _Number) -> bool:
        """Check lot alignment, allowing any finite amount without a lot."""
        try:
            value = _decimal(quantity, "quantity")
        except ValueError:
            return False
        return (
            self.lot_size is None
            or _count(value, self.lot_size, self.lot_tolerance, None)
            is not None
        )

    def price_to_ticks(
        self, price: _Number, *, rounding: Rounding | None = None
    ) -> int:
        """Require tick alignment unless a rounding mode is supplied."""
        mode = None if rounding is None else Rounding(rounding)
        count = _count(
            self._price(price),
            self.tick_size,
            self.tick_tolerance,
            mode,
        )
        if count is None:
            raise ValueError(
                f"Price {price!r} is off tick (tick size {self.tick_size})"
            )
        return count

    def ticks_to_price(
        self, ticks: int | integer, *, as_decimal: bool | None = None
    ) -> Decimal | float:
        """Convert a signed integer tick count to a price."""
        if isinstance(ticks, bool) or not isinstance(ticks, (int, integer)):
            raise TypeError("ticks must be an integer")
        return _output(self._price(self.tick_size * int(ticks)), as_decimal)

    def round_price(
        self,
        price: _Number,
        *,
        rounding: Rounding = Rounding.NEAREST,
        as_decimal: bool | None = None,
    ) -> Decimal | float:
        """Snap to a tick, defaulting to nearest with half-even ties."""
        ticks = self.price_to_ticks(price, rounding=rounding)
        return self.ticks_to_price(ticks, as_decimal=as_decimal)

    def round_quantity(
        self,
        quantity: _Number,
        *,
        rounding: Rounding = Rounding.NEAREST,
        as_decimal: bool | None = None,
    ) -> Decimal | float:
        """Snap to a lot, preserving unrestricted fractional quantities."""
        value = _decimal(quantity, "quantity")
        mode = Rounding(rounding)
        if self.lot_size is not None:
            count = _count(value, self.lot_size, self.lot_tolerance, mode)
            assert count is not None
            value = count * self.lot_size
        return _output(value, as_decimal)

    def pnl(
        self,
        start_price: _Number,
        end_price: _Number,
        quantity: _Number,
        *,
        as_decimal: bool | None = None,
    ) -> Decimal | float:
        """Calculate gross P&L for a signed quantity at the supplied prices."""
        start = self._price(start_price, "start_price")
        end = self._price(end_price, "end_price")
        units = _decimal(quantity, "quantity")
        return _output((end - start) * units * self.multiplier, as_decimal)
