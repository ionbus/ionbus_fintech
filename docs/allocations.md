# Fill allocations

`FillAllocator` tracks one order. Supply a whole-share quantity and a
dictionary of positive, finite relative weights. Weights of 0.4 and 0.6
work the same way as 40 and 60. In a tie, the earlier group in the
dictionary gets the extra share.

Use `int`, `float`, `Fraction` or `Decimal` values. Invalid weights,
including booleans and numeric strings, raise `ValueError` with the
group name and offending value.

```python
from fill_allocator import FillAllocator

weights = {"Alpha": 40, "Beta": 30, "Gamma": 20, "Delta": 10}
order = FillAllocator(quantity=10_000, weights=weights)

first = order.add(4_003, price=50.25)
# {"Alpha": 1601, "Beta": 1201, "Gamma": 801, "Delta": 400}

second = order.add(997, price=50.50)
# {"Alpha": 399, "Beta": 299, "Gamma": 199, "Delta": 100}

print(order.filled)
# {"Alpha": 2000, "Beta": 1500, "Gamma": 1000, "Delta": 500}
```

Each `add()` returns just that batch, including zero quantities. It
preserves all prior assignments. To keep execution prices distinct, call
`add()` once per price. `fills` records each batch.

`average_prices` reports each group's share-weighted average when every
fill has a price. A group with no shares gets `None`. If any batch lacks
a price, **all groups get `None`**, even after later priced fills. A
price of zero counts as a price.

## Why we use Webster’s method

**Batching should never change who gets the shares.** For the same
starting counts, weights and group order, six shares in one call must
give the same cumulative result as five shares followed by one. This
guarantee applies to quantities. Group average prices can still depend
on which executions were combined.

Consider an 11-share order with weights 3, 3 and 5. Minimizing each
group’s squared percentage error equally gives 1 / 1 / 3 at five shares
and 2 / 2 / 2 at six. Moving between those two results would require
taking a share back from the third group.

Webster’s method (also called Sainte-Laguë) weights each squared
percentage error by the group’s target size. This gives the following
sequence, with ties resolved in dictionary order.

| Total filled | A | B | C | Who received the last share? |
| ---: | ---: | ---: | ---: | --- |
| 4 | 1 | 1 | 2 | C |
| 5 | 2 | 1 | 2 | A |
| 6 | 2 | 2 | 2 | B |
| 7 | 2 | 2 | 3 | C |

```python
split = FillAllocator(11, {"A": 3, "B": 3, "C": 5})
assert split.add(5) == {"A": 2, "B": 1, "C": 2}
assert split.add(1) == {"A": 0, "B": 1, "C": 0}

single = FillAllocator(11, {"A": 3, "B": 3, "C": 5})
assert single.add(6) == split.filled == {"A": 2, "B": 2, "C": 2}
```

### Why the sequence is independent of batch size

Let $Q$ be the order quantity, $q_i$ each group’s **unrounded**
proportional target, $x_i$ its assigned shares and $t$ the total filled.
Webster minimizes the weighted error

$$
\sum_i q_i \left(\frac{x_i}{q_i} - \frac{t}{Q}\right)^2.
$$

For a fixed total, expanding the square leaves only
$\sum_i x_i^2/q_i$ dependent on the split. Giving the next share to
group $i$ increases that expression by $(2x_i+1)/q_i$. The group with
the lowest cost wins. Since every target is proportional to its original
weight, the allocator can use the supplied weights directly.

Each group’s successive costs increase and depend only on its own count
and weight. The cheapest available shares therefore follow a fixed order.
Splitting a batch just changes where we pause in that order. The tradeoff
is that the same percentage error matters more for a larger group, while
a one-share deviation still matters more for a smaller group.

### How far can a group be from pro rata?

Webster does **not** guarantee that every group stays within one share
of its exact proportional allocation. This can happen with lopsided
weights. For example, consider 15 shares split among four groups.

| Group | Weight | Pro rata | Assigned |
| --- | ---: | ---: | ---: |
| A | 1 | 0.44 | 0 |
| B | 3 | 1.32 | 1 |
| C | 3 | 1.32 | 1 |
| D | 27 | 11.91 | 13 |

Rounding each group to the nearest share gives 0 / 1 / 1 / 12, a total
of 14. Giving the last share to D minimizes the weighted error, even
though D ends up about 1.09 shares above pro rata. We accept this
tradeoff for Webster’s efficient, batch-independent allocation.
`is_consistent` is `True` here because the counts match Webster’s result
for 15 shares.

### Computing a batch and handling overfills

The allocator computes the cumulative split directly. It holds groups
already ahead at their existing counts, rescales the remaining weights
and rounds half up. If the counts fall short, it adds the cheapest next
shares. If they exceed the total, it removes the costliest newly assigned
shares, resolving ties in reverse group order. Prior fills are always
preserved. For $n$ groups this takes $O(n \log n)$ arithmetic operations
without looping over every share.

`targets` shows the whole-share split at the requested quantity starting
from zero. The original weights still determine every fill, including
overfills. For a 10-share order split equally three ways, the counts
progress from 4 / 3 / 3 at ten shares to 4 / 4 / 3 at eleven and 4 / 4 / 4
at twelve. One batch of twelve produces the same result.

## Resuming an order

To resume from known allocations, pass `filled=` with cumulative share
counts. Missing groups start at zero. Keep the original group order for
tie-breaking. These initial counts have no price history. Counts above a
group target or the order quantity are accepted. The allocator preserves
them and applies Webster’s rule to future shares from that starting point.

```python
resumed = FillAllocator(10_000, weights, filled=order.filled)
next_batch = resumed.add(100)
```

To preserve prices, batch history and group order, save the state after
each batch and restore it on restart. The caller handles storage.

```python
import json

saved = json.dumps(order.to_state())
restored = FillAllocator.from_state(json.loads(saved))
```

### Checking a resumed allocation

`order.is_consistent` is `True` when allocating `order.total_filled` shares
from zero with the same weights and tie order would give exactly the
current group counts. This read-only property checks cumulative counts
only. It does not audit individual batches or prices.

For example, suppose A already has 60 shares of a 100-share order split
equally between A and B. The allocator keeps A’s shares and gives B the
next 40. The order is now fully filled, but the split is still 60 / 40.

```python
uneven = FillAllocator(100, {"A": 1, "B": 1}, filled={"A": 60})
assert not uneven.is_consistent
assert uneven.add(40) == {"A": 0, "B": 40}
assert not uneven.is_consistent

uneven.add(20)
assert uneven.filled == {"A": 60, "B": 60}
assert uneven.is_consistent
```

At 120 shares the order is overfilled, yet the split matches Webster
for that total. Even while `is_consistent` is `False`, splitting future
fills into batches gives the same final counts from the same starting
allocation.

## Changing an order

Each allocator has a fixed order quantity and fixed weights. If either
changes, create a new allocator. Pass the original allocator’s `filled`
counts to preserve shares already assigned.

```python
original = FillAllocator(10_000, {"A": 60, "B": 40})
original.add(4_000, price=50.25)

revised = FillAllocator(10_000, {"A": 50, "B": 50}, filled=original.filled)
assert revised.add(800) == {"A": 0, "B": 800}
assert revised.filled == {"A": 2_400, "B": 2_400}
```

Keep the original allocator or its saved state for earlier batches and
prices. Passing any nonzero counts through `filled=` leaves the new
allocator without prices for those shares, so `average_prices` returns
`None` for every group.

[Back to IonBus Fintech](../README.md)
