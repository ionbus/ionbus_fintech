"""Allocate whole-share fills across ordered groups, one batch at a time."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from fractions import Fraction
from heapq import heappop, heappush
from itertools import chain
from math import floor, fsum, isfinite
from typing import Generic, NotRequired, TypedDict, TypeVar

from numpy import floating, integer

GroupKey = str | tuple[str, ...]
_Key = TypeVar("_Key", bound=GroupKey)
_Quantity = int | integer
_Price = float | integer | floating


class Fill(TypedDict, Generic[_Key]):
    """One batch, including the actual assignment at its optional price."""

    quantity: int
    price: float | None
    allocations: dict[_Key, int]


class AllocatorState(TypedDict):
    """JSON-compatible state. The ordered list preserves tie priority."""

    quantity: int
    groups: list[list[str]]
    initial: dict[str, int]
    initial_px_qty_sum: NotRequired[dict[str, float | None]]
    initial_price_sums: NotRequired[dict[str, float]]  # Legacy snapshots
    fills: list[Fill[str]]
    group_keys: NotRequired[dict[str, str | list[str]]]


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


def _quantity(value: _Quantity, *, minimum: int = 1) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, integer))
        or value < minimum
    ):
        raise ValueError(f"Quantity must be an integer of at least {minimum}")
    return int(value)


def _price(price: _Price) -> float:
    if (
        isinstance(price, bool)
        or not isinstance(price, (int, float, integer, floating))
        or not isfinite(price)
    ):
        raise ValueError(f"Expected a finite numeric price, got {price!r}")
    return float(price)


class FillAllocator(Generic[_Key]):
    """Use Webster allocation to give the same counts for any batch split.

    Supply positive relative weights in tie-break order. Optional filled
    quantities are authoritative. Prefer px_qty_sum by group on restart.
    Supply average_prices only if the sums are unavailable.
    """

    def __init__(
        self,
        quantity: _Quantity,
        weights: Mapping[_Key, _Price | Fraction | Decimal],
        *,
        filled: Mapping[_Key, _Quantity] | None = None,
        average_prices: Mapping[_Key, _Price | None] | None = None,
        px_qty_sum: Mapping[_Key, _Price | None] | None = None,
    ) -> None:
        self._quantity = _quantity(quantity)
        if not weights:
            raise ValueError("Supply at least one group")
        for key in weights:
            parts = key if isinstance(key, tuple) else (key,)
            if not parts or any(
                not isinstance(part, str) or not part.strip()
                for part in parts
            ):
                raise ValueError(
                    "Expected a nonempty string or tuple of nonempty "
                    f"strings, got {key!r}"
                )
        self._groups = tuple(weights)
        self._weights: list[Fraction] = []
        for group, value in weights.items():
            if isinstance(value, integer):
                value = int(value)
            elif isinstance(value, floating):
                # Preserve decimal ties such as float32(0.4) versus 0.4.
                value = Decimal(str(value))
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
            self._quantity, self._weights, [0] * len(weights)
        )
        self._initial = self._counts(filled or {})
        self._filled = self._initial.copy()
        self._initial_px_qty_sum = self._restart_sums(
            average_prices, px_qty_sum
        )
        self._fills: list[Fill[_Key]] = []

    def _restart_sums(
        self,
        averages: Mapping[_Key, _Price | None] | None,
        sums: Mapping[_Key, _Price | None] | None,
    ) -> dict[_Key, float]:
        if averages is not None and sums is not None:
            raise ValueError("Supply average_prices or px_qty_sum, not both")
        values = averages if averages is not None else sums
        totals: dict[_Key, float] = {}
        if values is None:
            return totals
        counts = self.filled
        for group, shares in counts.items():
            if shares and group not in values:
                raise ValueError(
                    f"Missing restart price for {group!r}. "
                    "Use None for an unknown price."
                )
        for group, value in values.items():
            if group not in counts:
                raise ValueError(
                    f"Unknown group in restart prices: {group!r}"
                )
            if value is None:
                continue
            price = _price(value)
            shares = counts[group]
            if not shares and price != 0:
                raise ValueError(f"No filled shares for {group!r}")
            totals[group] = (
                _price(shares * price) if averages is not None else price
            )
        return totals

    def _counts(self, values: Mapping[_Key, _Quantity]) -> list[int]:
        if set(values).difference(self._groups):
            raise ValueError("Unknown group in allocation")
        return [_quantity(values.get(g, 0), minimum=0) for g in self._groups]

    def _by_group(self, counts: list[int]) -> dict[_Key, int]:
        return dict(zip(self._groups, counts, strict=True))

    @property
    def quantity(self) -> int:
        return self._quantity

    @property
    def targets(self) -> dict[_Key, int]:
        return self._by_group(self._targets)

    @property
    def filled(self) -> dict[_Key, int]:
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
    def fills(self) -> list[Fill[_Key]]:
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
    def px_qty_sum(self) -> dict[_Key, float | None]:
        """Sum price times allocated shares by group, including prior fills."""
        initial = self._initial_px_qty_sum
        if any(
            n and g not in initial
            for g, n in zip(self._groups, self._initial, strict=True)
        ):
            return dict.fromkeys(self._groups)
        priced = [
            (f["allocations"], f["price"])
            for f in self._fills
            if f["price"] is not None
        ]
        if len(priced) != len(self._fills):
            return dict.fromkeys(self._groups)
        return {
            group: fsum(
                chain(
                    (initial.get(group, 0.0),),
                    (batch[group] * price for batch, price in priced),
                )
            )
            for group in self._groups
        }

    @property
    def average_prices(self) -> dict[_Key, float | None]:
        """Display only. Rounded restart averages can distort P&L."""
        counts = self.filled
        return {
            group: (
                total / counts[group]
                if total is not None and counts[group]
                else None
            )
            for group, total in self.px_qty_sum.items()
        }

    def add(
        self, quantity: _Quantity, price: _Price | None = None
    ) -> dict[_Key, int]:
        """Allocate one batch and return just its shares for each group."""
        quantity = _quantity(quantity)
        price = None if price is None else _price(price)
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
        # JSON object keys must be strings. Keep string-only snapshots intact.
        indexed = any(isinstance(g, tuple) for g in self._groups)
        ids = {
            g: str(i) if indexed else str(g)
            for i, g in enumerate(self._groups)
        }
        state = AllocatorState(
            quantity=self.quantity,
            groups=[
                [ids[g], str(w)]
                for g, w in zip(self._groups, self._weights, strict=True)
            ],
            initial=dict(zip(ids.values(), self._initial, strict=True)),
            initial_px_qty_sum={
                ids[g]: self._initial_px_qty_sum.get(g) for g in self._groups
            },
            fills=[
                Fill(
                    quantity=f["quantity"],
                    price=f["price"],
                    allocations={
                        ids[g]: n for g, n in f["allocations"].items()
                    },
                )
                for f in self._fills
            ],
        )
        if indexed:
            state["group_keys"] = {
                name: list(g) if isinstance(g, tuple) else g
                for g, name in ids.items()
            }
        return state

    @classmethod
    def from_state(
        cls: type[FillAllocator[GroupKey]], state: AllocatorState
    ) -> FillAllocator[GroupKey]:
        """Restore recorded assignments exactly, including prior prices."""
        labels = state.get("group_keys")

        def key(name: str) -> GroupKey:
            if labels is None:
                return name
            if name not in labels:
                raise ValueError(f"Unknown group in saved state: {name!r}")
            label = labels[name]
            return tuple(label) if isinstance(label, list) else label

        weights = {key(g): Fraction(w) for g, w in state["groups"]}
        if len(weights) != len(state["groups"]):
            raise ValueError("Duplicate group in saved state")
        sums = state.get("initial_px_qty_sum")
        if sums is None and "initial_price_sums" in state:
            # Older snapshots omitted groups with unknown prices.
            sums = dict.fromkeys((g for g, _ in state["groups"]), None)
            sums.update(state["initial_price_sums"])
        obj = cls(
            state["quantity"],
            weights,
            filled={key(g): n for g, n in state["initial"].items()},
            px_qty_sum=(
                None if sums is None else {key(g): v for g, v in sums.items()}
            ),
        )
        for fill in state["fills"]:
            counts = obj._counts(
                {key(g): n for g, n in fill["allocations"].items()}
            )
            quantity = _quantity(fill["quantity"])
            price = fill["price"]
            if sum(counts) != quantity:
                raise ValueError(
                    "Saved allocations must sum to the fill quantity"
                )
            price = None if price is None else _price(price)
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
