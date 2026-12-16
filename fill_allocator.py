"""Allocate whole-share fills across ordered groups, one batch at a time."""

from __future__ import annotations

from collections.abc import Mapping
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
    upper: list[int] | None = None,
) -> list[int]:
    """Minimize squared percentage deviations subject to prior assignments.

    The ideal cumulative counts are proportional to the weights. Each
    squared count error is divided by the corresponding weight squared.
    A common scale on all weights leaves the optimum unchanged.
    """
    scale = Fraction(total, 1) / sum(weights)
    ideal = [w * scale for w in weights]
    squares = [w * w for w in weights]
    # The continuous optimum shifts each free ideal by a common multiple
    # of weight squared. Freeze groups that cannot give back past fills.
    # Optional caps are at or above the ideals, so only rounding can hit one.
    free = [i for i, w in enumerate(weights) if w]
    remaining = total - sum(lower) + sum(lower[i] for i in free)
    counts = lower.copy()
    while free:
        shift = (remaining - sum(ideal[i] for i in free)) / sum(
            squares[i] for i in free
        )
        frozen = {i for i in free if ideal[i] + shift * squares[i] < lower[i]}
        if not frozen:
            for i in free:
                counts[i] = floor(
                    ideal[i] + shift * squares[i] + Fraction(1, 2)
                )
            break
        remaining -= sum(lower[i] for i in frozen)
        free = [i for i in free if i not in frozen]

    # Nearest-integer rounding minimizes each shifted cost independently.
    # Restore the exact sum with the cheapest one-share changes. Convexity
    # makes successive changes more expensive. Ties favor earlier groups
    # when adding, and later groups when taking back a rounded-up share.
    residual = total - sum(counts)
    if not residual:
        return counts
    direction = 1 if residual > 0 else -1
    heap: list[tuple[Fraction, int]] = []

    def offer(i: int) -> None:
        candidate = counts[i] + direction
        if not weights[i] or candidate < lower[i]:
            return
        if upper is not None and candidate > upper[i]:
            return
        cost = (1 + 2 * direction * (counts[i] - ideal[i])) / squares[i]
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
    """Allocate batches against an order, preserving earlier assignments.

    Supply positive relative weights in tie-break order. Optional filled
    quantities are authoritative and have no associated price history.
    """

    def __init__(
        self,
        quantity: int,
        allocations: Mapping[str, float | Fraction],
        *,
        filled: Mapping[str, int] | None = None,
    ) -> None:
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("quantity must be a positive whole number")
        if not allocations or any(
            not isinstance(key, str) or not key.strip() for key in allocations
        ):
            raise ValueError("Supply at least one nonempty group name")
        self._quantity = quantity
        self._groups = tuple(allocations)
        self._weights = [
            Fraction(str(value)) for value in allocations.values()
        ]
        if any(w <= 0 for w in self._weights):
            raise ValueError("Allocation weights must be positive")
        self._targets = _apportion(
            quantity, self._weights, [0] * len(allocations)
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
        """Share-weighted mean by group, using only fills with a price."""
        result: dict[str, float | None] = {}
        for group in self._groups:
            priced = [
                (f["allocations"][group], f["price"])
                for f in self._fills
                if f["price"] is not None
            ]
            shares = sum(n for n, _ in priced)
            result[group] = (
                fsum(n * p for n, p in priced) / shares if shares else None
            )
        return result

    def add(
        self, quantity: int, price: float | None = None
    ) -> dict[str, int]:
        """Allocate one batch and return just its shares for each group."""
        if type(quantity) is not int or quantity <= 0:
            raise ValueError("Fill quantity must be a positive integer")
        _check_price(price)
        total = self.total_filled + quantity
        counts = self._filled
        if self.total_filled < self.quantity:
            counts = _apportion(
                min(total, self.quantity),
                [Fraction(n) for n in self._targets],
                counts,
                self._targets,
            )
        if total > self.quantity:
            base = [
                min(n, t) for n, t in zip(counts, self._targets, strict=True)
            ]
            excess = [n - b for n, b in zip(counts, base, strict=True)]
            extra = _apportion(total - sum(base), self._weights, excess)
            counts = [b + x for b, x in zip(base, extra, strict=True)]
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
