"""Allocate whole-share fills across ordered groups, one batch at a time."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from heapq import heappop, heappush
from math import floor, fsum, isfinite
from typing import TypedDict


class Fill(TypedDict):
    """One batch, including the actual assignment at its optional price."""

    quantity: int
    price: float | None
    allocations: dict[str, int]


class AllocatorState(TypedDict):
    """JSON-compatible state. The ordered list preserves tie priority."""

    quantity: int
    groups: list[list[str]]
    initial: dict[str, int]
    fills: list[Fill]


def _apportion(
    total: int,
    weights: list[Fraction],
    lower: list[int],
) -> list[int]:
    """Compute Webster counts for a cumulative total with fixed prior fills."""
    if total < sum(lower):
        raise ValueError("Total cannot be less than prior fills")

    # The continuous optimum is max(lower[i], scale * weights[i]).
    # Freeze groups ahead of that level in descending fill-ratio order.
    # Each removal lowers the scale, so one sorted pass suffices.
    remaining = total
    weight = sum(weights, Fraction(0))
    scale = remaining / weight
    ratios = [n / w for n, w in zip(lower, weights, strict=True)]
    for i in sorted(
        range(len(weights)), key=ratios.__getitem__, reverse=True
    ):
        if ratios[i] <= scale:
            break
        remaining -= lower[i]
        weight -= weights[i]
        scale = remaining / weight

    # Rounding selects every marginal share costing at most 2 * scale.
    # Each rounding error is at most 0.5, so |residual| <= len(weights) / 2.
    counts = [
        max(n, floor(w * scale + Fraction(1, 2)))
        for n, w in zip(lower, weights, strict=True)
    ]
    residual = total - sum(counts)
    if not residual:
        return counts
    direction = 1 if residual > 0 else -1
    heap: list[tuple[Fraction, int]] = []

    def offer(i: int) -> None:
        if direction < 0 and counts[i] == lower[i]:
            return
        # Add the cheapest next share or undo the most costly new one.
        # Reverse the tie order for removals so earlier groups keep ties.
        cost = (2 * direction * counts[i] + 1) / weights[i]
        heappush(heap, (cost, direction * i))

    for i in range(len(weights)):
        offer(i)
    for _ in range(abs(residual)):
        _, index = heappop(heap)
        i = abs(index)
        counts[i] += direction
        offer(i)
    return counts


def _check_price(price: float | None) -> None:
    if price is not None and (
        isinstance(price, bool)
        or not isinstance(price, (int, float))
        or not isfinite(price)
    ):
        raise ValueError("price must be finite or None")


class FillAllocator:
    """Use Webster allocation to give the same counts for any batch split.

    Supply positive relative weights in tie-break order. Optional filled
    quantities are authoritative and have no associated price history.
    """

    def __init__(
        self,
        quantity: int,
        weights: Mapping[str, float | Fraction | Decimal],
        *,
        filled: Mapping[str, int] | None = None,
    ) -> None:
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("quantity must be a positive whole number")
        if not weights or any(
            not isinstance(key, str) or not key.strip() for key in weights
        ):
            raise ValueError("Supply at least one nonempty group name")
        self._quantity = quantity
        self._groups = tuple(weights)
        self._weights: list[Fraction] = []
        for group, value in weights.items():
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float, Fraction, Decimal))
                or (isinstance(value, float) and not isfinite(value))
                or (isinstance(value, Decimal) and not value.is_finite())
                or value <= 0
            ):
                raise ValueError(
                    f"Expected a positive finite weight for {group!r}, "
                    f"got {value!r}"
                )
            self._weights.append(
                Fraction(str(value))
                if isinstance(value, float)
                else Fraction(value)
            )
        self._targets = _apportion(
            quantity, self._weights, [0] * len(weights)
        )
        self._initial = self._counts(filled or {})
        self._filled = self._initial.copy()
        self._fills: list[Fill] = []

    def _counts(self, values: Mapping[str, int]) -> list[int]:
        if set(values).difference(self._groups):
            raise ValueError("Unknown group in allocation")
        counts = [values.get(group, 0) for group in self._groups]
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError(
                "Allocated quantities must be nonnegative integers"
            )
        return counts

    def _by_group(self, counts: list[int]) -> dict[str, int]:
        return dict(zip(self._groups, counts, strict=True))

    @property
    def quantity(self) -> int:
        return self._quantity

    @property
    def targets(self) -> dict[str, int]:
        return self._by_group(self._targets)

    @property
    def filled(self) -> dict[str, int]:
        return self._by_group(self._filled)

    @property
    def total_filled(self) -> int:
        return sum(self._filled)

    @property
    def is_consistent(self) -> bool:
        """Whether current counts match Webster from zero at this fill total."""
        return self._filled == _apportion(
            self.total_filled, self._weights, [0] * len(self._groups)
        )

    @property
    def fills(self) -> list[Fill]:
        """Return independent copies of all recorded batches."""
        return [
            Fill(
                quantity=f["quantity"],
                price=f["price"],
                allocations=f["allocations"].copy(),
            )
            for f in self._fills
        ]

    @property
    def average_prices(self) -> dict[str, float | None]:
        """Return group averages only when every share has a price."""
        priced = [
            (f["allocations"], f["price"])
            for f in self._fills
            if f["price"] is not None
        ]
        if any(self._initial) or len(priced) != len(self._fills):
            return dict.fromkeys(self._groups)
        return {
            group: (
                fsum(batch[group] * price for batch, price in priced) / shares
                if shares
                else None
            )
            for group, shares in self.filled.items()
        }

    def add(
        self, quantity: int, price: float | None = None
    ) -> dict[str, int]:
        """Allocate one batch and return just its shares for each group."""
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("Fill quantity must be a positive integer")
        _check_price(price)
        # Keep the original weights even after the order is fully filled.
        counts = _apportion(
            self.total_filled + quantity, self._weights, self._filled
        )
        batch = self._by_group(
            [n - old for n, old in zip(counts, self._filled, strict=True)]
        )
        self._fills.append(
            Fill(quantity=quantity, price=price, allocations=batch.copy())
        )
        self._filled = counts
        return batch

    def to_state(self) -> AllocatorState:
        """Export enough information to resume without reassigning fills."""
        return AllocatorState(
            quantity=self.quantity,
            groups=[
                [g, str(w)]
                for g, w in zip(self._groups, self._weights, strict=True)
            ],
            initial=self._by_group(self._initial),
            fills=self.fills,
        )

    @classmethod
    def from_state(cls, state: AllocatorState) -> FillAllocator:
        """Restore recorded assignments exactly, including prior prices."""
        weights = {g: Fraction(w) for g, w in state["groups"]}
        if len(weights) != len(state["groups"]):
            raise ValueError("Duplicate group in saved state")
        obj = cls(state["quantity"], weights, filled=state["initial"])
        for fill in state["fills"]:
            counts = obj._counts(fill["allocations"])
            quantity, price = fill["quantity"], fill["price"]
            if (
                type(quantity) is not int
                or quantity <= 0
                or sum(counts) != quantity
            ):
                raise ValueError(
                    "Saved allocations must sum to the fill quantity"
                )
            _check_price(price)
            obj._filled = [
                n + x for n, x in zip(obj._filled, counts, strict=True)
            ]
            obj._fills.append(
                Fill(
                    quantity=quantity,
                    price=price,
                    allocations=obj._by_group(counts),
                )
            )
        return obj
