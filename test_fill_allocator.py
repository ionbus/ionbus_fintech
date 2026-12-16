"""Independent checks of whole-share allocation and restart behavior."""

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from fractions import Fraction
from itertools import product
from random import Random
from typing import Any

from fill_allocator import FillAllocator, _apportion


def exhaustive(
    weights: tuple[int, ...],
    prior: tuple[int, ...],
    batch: int,
) -> tuple[int, ...]:
    """Try every split of a small batch, breaking ties by group order."""
    target = Fraction(sum(prior) + batch, sum(weights))
    choices = []
    for a in range(batch + 1):
        for b in range(batch - a + 1):
            split = (a, b, batch - a - b)
            final = [x + y for x, y in zip(prior, split, strict=True)]
            error = sum(
                w * (Fraction(x, w) - target) ** 2
                for x, w in zip(final, weights, strict=True)
            )
            choices.append((error, tuple(-x for x in split), split))
    return min(choices)[2]


class FillAllocatorTests(unittest.TestCase):
    def test_batches_and_completion(self) -> None:
        allocator = FillAllocator(
            10_000, {"A": 0.4, "B": 0.3, "C": 0.2, "D": 0.1}
        )
        self.assertEqual(
            allocator.add(4003), {"A": 1601, "B": 1201, "C": 801, "D": 400}
        )
        self.assertEqual(
            allocator.add(997), {"A": 399, "B": 299, "C": 199, "D": 100}
        )
        self.assertEqual(allocator.total_filled, 5000)
        allocator.add(5000)
        self.assertEqual(allocator.filled, allocator.targets)

    def test_round_up_down_and_ordered_ties(self) -> None:
        groups = {"Z": 1, "B": 1, "A": 1}
        self.assertEqual(
            FillAllocator(10, groups).targets, {"Z": 4, "B": 3, "A": 3}
        )
        self.assertEqual(
            FillAllocator(11, groups).targets, {"Z": 4, "B": 4, "A": 3}
        )
        # Both ideals end in .5. The last group loses a rounded share.
        self.assertEqual(
            FillAllocator(1, {"Z": 1, "A": 1}).targets, {"Z": 1, "A": 0}
        )
        allocator = FillAllocator(300, groups)
        self.assertEqual(allocator.add(1), {"Z": 1, "B": 0, "A": 0})
        self.assertEqual(allocator.add(1), {"Z": 0, "B": 1, "A": 0})
        self.assertEqual(allocator.add(1), {"Z": 0, "B": 0, "A": 1})

    def test_fractional_targets_against_exhaustive_search(self) -> None:
        for weights in product(range(1, 4), repeat=3):
            for quantity in range(1, 9):
                allocator = FillAllocator(
                    quantity, dict(zip("ABC", weights, strict=True))
                )
                self.assertEqual(
                    tuple(allocator.targets.values()),
                    exhaustive(weights, (0, 0, 0), quantity),
                )
                self.assertEqual(allocator.add(quantity), allocator.targets)

    def test_every_small_batch_against_exhaustive_search(self) -> None:
        for weights in [(2, 3, 5), (1, 1, 8), (3, 3, 3)]:
            for prior in product(*(range(w + 1) for w in weights)):
                for size in range(1, sum(weights) - sum(prior) + 4):
                    allocator = FillAllocator(
                        sum(weights),
                        dict(zip("ABC", weights, strict=True)),
                        filled=dict(zip("ABC", prior, strict=True)),
                    )
                    self.assertEqual(
                        tuple(allocator.add(size).values()),
                        exhaustive(weights, prior, size),
                        (weights, prior, size),
                    )

    def test_crossing_and_repeated_overfills(self) -> None:
        allocator = FillAllocator(10, {"Z": 1, "A": 1, "B": 1})
        allocator.add(9)
        self.assertEqual(sum(allocator.add(2).values()), 2)
        self.assertEqual(allocator.filled, {"Z": 4, "A": 4, "B": 3})
        allocator.add(1)
        self.assertEqual(allocator.filled, {"Z": 4, "A": 4, "B": 4})
        allocator.add(1)
        self.assertEqual(allocator.filled, {"Z": 5, "A": 4, "B": 4})
        allocator = FillAllocator(10, {"A": 7, "B": 3})
        self.assertEqual(allocator.add(20), {"A": 14, "B": 6})

    def test_batch_independence(self) -> None:
        for batches in ((6,), (5, 1), (3, 3), (1,) * 6):
            order = FillAllocator(11, {"A": 3, "B": 3, "C": 5})
            for size in batches:
                order.add(size)
            self.assertEqual(order.filled, {"A": 2, "B": 2, "C": 2})
        for batches in ((12,), (10, 2), (9, 2, 1), (1,) * 12):
            order = FillAllocator(10, {"A": 1, "B": 1, "C": 1})
            for size in batches:
                order.add(size)
            self.assertEqual(order.filled, {"A": 4, "B": 4, "C": 4})

    def test_direct_batches_match_webster_sequence(self) -> None:
        groups = {"Z": 3, "A": 3, "C": 5, "B": 1}
        for prior in ({}, {"B": 4}, {"Z": 10, "C": 9}):
            order = FillAllocator(10, groups, filled=prior)
            counts = order.filled
            for size in (1, 4, 1, 5, 12, 37):
                before = counts.copy()
                for _ in range(size):
                    winner = min(
                        groups,
                        key=lambda g: Fraction(2 * counts[g] + 1, groups[g]),
                    )
                    counts[winner] += 1
                self.assertEqual(
                    order.add(size),
                    {g: counts[g] - before[g] for g in groups},
                )
                self.assertEqual(order.filled, counts)
                order = FillAllocator.from_state(order.to_state())

    def test_random_batches_match_webster_sequence(self) -> None:
        rng = Random(1729)
        for case in range(150):
            weights = {
                f"group_{i}": Fraction(rng.randint(1, 50), rng.randint(1, 10))
                for i in range(rng.randint(2, 30))
            }
            counts = {
                g: rng.randint(0, 10) if case % 2 else 0 for g in weights
            }
            order = FillAllocator(50, weights=weights, filled=counts.copy())
            for _ in range(4):
                size = rng.randint(1, 30)
                expected = dict.fromkeys(weights, 0)
                for _ in range(size):
                    winner = min(
                        weights,
                        key=lambda g: (2 * counts[g] + 1) / weights[g],
                    )
                    counts[winner] += 1
                    expected[winner] += 1
                with self.subTest(case=case, size=size):
                    self.assertEqual(order.add(size), expected)
                    self.assertEqual(order.filled, counts)

    def test_invalid_weights_identify_group_and_value(self) -> None:
        invalid: list[Any] = [
            True,
            False,
            "0.4",
            "abc",
            None,
            0,
            -1,
            float("inf"),
            float("-inf"),
            float("nan"),
            Decimal("NaN"),
            Decimal("Infinity"),
            Fraction(-1, 2),
            1j,
        ]
        for value in invalid:
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    FillAllocator(10, {"A": 1, "B": value})
                self.assertIn("weight for 'B'", str(error.exception))
                self.assertIn(repr(value), str(error.exception))

    def test_numeric_weights(self) -> None:
        weights = {"A": 1, "B": 0.4, "C": Decimal("0.4"), "D": Fraction(2, 5)}
        order = FillAllocator(22, weights)
        self.assertEqual(order.targets, {"A": 10, "B": 4, "C": 4, "D": 4})

    def test_total_below_prior_fills(self) -> None:
        with self.assertRaisesRegex(ValueError, "prior fills"):
            _apportion(3, [Fraction(1), Fraction(1)], [2, 2])

    def test_zero_target_can_receive_overfill(self) -> None:
        order = FillAllocator(3, {"large": 100, "small": 1})
        self.assertEqual(order.targets, {"large": 3, "small": 0})
        order.add(3)
        self.assertEqual(order.add(98), {"large": 97, "small": 1})

    def test_consistency_after_catching_up(self) -> None:
        order = FillAllocator(100, {"A": 1, "B": 1}, filled={"A": 60})
        self.assertFalse(order.is_consistent)
        self.assertEqual(order.add(40), {"A": 0, "B": 40})
        restored = FillAllocator.from_state(order.to_state())
        self.assertFalse(restored.is_consistent)
        restored.add(20)
        self.assertEqual(restored.filled, {"A": 60, "B": 60})
        self.assertTrue(restored.is_consistent)

    def test_consistency_respects_tie_order(self) -> None:
        groups = {"Z": 1, "A": 1}
        order = FillAllocator(10, groups)
        self.assertTrue(order.is_consistent)
        order.add(1)
        self.assertTrue(order.is_consistent)
        other = FillAllocator(10, groups, filled={"A": 1})
        self.assertFalse(other.is_consistent)

    def test_incomplete_prices(self) -> None:
        order = FillAllocator(10, {"A": 1, "B": 1})
        order.add(1, price=0)
        self.assertEqual(order.average_prices, {"A": 0, "B": None})
        order.add(1)
        missing = {"A": None, "B": None}
        self.assertEqual(order.average_prices, missing)
        restored = FillAllocator.from_state(order.to_state())
        restored.add(2, price=12)
        self.assertEqual(restored.average_prices, missing)

    def test_initial_counts_have_no_prices(self) -> None:
        allocator = FillAllocator(100, {"Z": 1, "A": 1}, filled={"Z": 2})
        batch = allocator.add(2, price=10)
        self.assertEqual(batch, {"Z": 0, "A": 2})
        self.assertEqual(allocator.average_prices, {"Z": None, "A": None})

    def test_prices_and_json_restart(self) -> None:
        allocator = FillAllocator(100, {"Z": 1, "A": 1})
        batch = allocator.add(2, price=10)
        batch["A"] = 999
        self.assertEqual(allocator.average_prices, {"Z": 10, "A": 10})
        self.assertEqual(allocator.fills[0]["allocations"]["A"], 1)
        allocator.add(4, price=16)
        self.assertEqual(allocator.average_prices, {"Z": 14, "A": 14})
        state = json.loads(json.dumps(allocator.to_state(), sort_keys=True))
        restored = FillAllocator.from_state(state)
        self.assertEqual(restored.fills, allocator.fills)
        self.assertEqual(restored.filled, allocator.filled)
        self.assertEqual(restored.average_prices, allocator.average_prices)
        self.assertEqual(restored.add(1), {"Z": 1, "A": 0})
        self.assertEqual(restored.add(100), {"Z": 50, "A": 50})
        restarted = FillAllocator(
            100, {"Z": 1, "A": 1}, filled=restored.filled
        )
        self.assertEqual(restarted.add(5), restored.add(5))

    def test_invalid_inputs_leave_state_unchanged(self) -> None:
        for weights in ({}, {"A": -1}, {"A": 0}, {"A": float("nan")}):
            with self.assertRaises(ValueError):
                FillAllocator(100, weights)
        for initial in ({"A": -1}, {"B": 2}):
            with self.assertRaises(ValueError):
                FillAllocator(100, {"A": 1}, filled=initial)
        allocator = FillAllocator(100, {"A": 1})
        for size in (0, -1, True):
            with self.assertRaises(ValueError):
                allocator.add(size)
        with self.assertRaises(ValueError):
            allocator.add(1, price=float("inf"))
        self.assertEqual(allocator.total_filled, 0)
        self.assertEqual(allocator.fills, [])

    def test_large_order(self) -> None:
        allocator = FillAllocator(10**12, {"A": 3, "B": 1})
        self.assertEqual(
            allocator.add(10**11), {"A": 75_000_000_000, "B": 25_000_000_000}
        )
