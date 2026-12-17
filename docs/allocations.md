# Fill allocations

## Why use a fill allocator?

`FillAllocator` lets you allocate each fill as it arrives so you can
immediately update each group’s positions, intraday risk, and P&L.
An allocation group can represent an account, a fund, a strategy, or
a combination such as a strategy within a particular fund.

**Allocating fills throughout the day gives each group the same number
of shares as allocating the day's total once at the close.** This holds
even if the order fills only partially. The allocator tracks what each
group has already received so that rounding each fill to whole shares
doesn't keep favoring the same group.

The guarantee applies to share counts. To preserve execution prices for
P&L, allocate each fill at its actual price. See
[Why we use Webster’s method](#why-we-use-websters-method) for the details.

## Getting started

Each allocator tracks one order. Supply a whole-share quantity and a
dictionary of positive, finite relative weights. Weights of 0.4 and 0.6
work the same way as 40 and 60. In a tie, the earlier group in the
dictionary gets the extra share.

Weights can be `int`, `float`, `Fraction` or `Decimal` values. NumPy integer
and floating-point scalars also work for weights and prices. Quantities
must be Python or NumPy integers. Invalid weights, including booleans
and numeric strings, raise `ValueError` with the group name and value.

```python
from ionbus_fintech import FillAllocator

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

**Use `average_prices` for display only.** Mark P&L from the actual
execution prices and allocated quantities. With a complete fill history,
the allocator calculates averages directly from the executions. Restarting
from a rounded average can introduce a small error that grows with the
number of shares.

Prices are optional. If you need averages, supply the price when calling
`add()`. You cannot attach a price to a batch later. Zero is a valid price.

With complete pricing, `average_prices` reports each group's share-weighted
average. A group with no shares gets `None`. If any batch lacks a price,
both `average_prices` and `px_qty_sum` return **`None` for every group**,
even after later priced fills or a full-state restart.

### Allocating across funds and strategies

A group key can be a nonempty string or a nonempty tuple of nonempty
strings. Each tuple is one group with its own weight and tie priority.
The allocator assigns no meaning to tuple elements, so one order can
mix strings and tuples of different lengths. It treats `"Fund A"` and
`("Fund A",)` as distinct groups.

```python
from ionbus_fintech import FillAllocator

fund_weights = {("Fund A", "Trend"): 3, ("Fund B", "Trend"): 1}
allocation = FillAllocator(100, fund_weights).add(20, price=102)
assert allocation == {("Fund A", "Trend"): 15, ("Fund B", "Trend"): 5}
```

The receiving application defines what each tuple element means.
In this example the first element identifies the fund and the second
identifies the strategy. See the
[proposed position book](proposed_next_steps.md#position-book).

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
tie-breaking. Counts above a group target or the order quantity are
accepted. The allocator preserves them and applies Webster’s rule to
future shares from that starting point.

**For a compact restart, save `order.px_qty_sum` alongside `order.filled`.**
Pass both back at full precision to preserve the accuracy of the displayed
average fill prices. This avoids reconstructing totals from rounded averages.

```python
resumed = FillAllocator(
    10_000, weights, filled=order.filled, px_qty_sum=order.px_qty_sum
)
next_batch = resumed.add(100, price=50.75)
```

### Carrying prices forward

Along with `filled=`, you can pass **one** of two dictionaries keyed by
group. Passing both raises `ValueError`.

- **Recommended** — `px_qty_sum=` takes each group's sum of execution
  price times shares allocated to that group across all previous fills.
- **Fallback** — Use `average_prices=` if you only have each group's
  weighted average. The allocator multiplies it by the group's initial
  share count.

For example, two shares at 10 and one at 11 give a price sum of 31.
Restarting with an average rounded to 10.33 reconstructs only 30.99.

```python
by_sum = FillAllocator(10, {"A": 1}, filled={"A": 3}, px_qty_sum={"A": 31})
by_average = FillAllocator(
    10, {"A": 1}, filled={"A": 3}, average_prices={"A": 10.33}
)
assert by_sum.average_prices["A"] == 31 / 3
assert by_average.average_prices["A"] == 10.33
```

If you supply either dictionary, include **every group with filled
shares**. Omitting one raises `ValueError`. Use an explicit `None` for
an unknown price. Groups with no shares can be omitted.

If any prior shares lack pricing, including when you supply counts
alone, `px_qty_sum` and `average_prices` return `None` for every group.
You can still allocate new fills. Prices never affect share assignments.

### Restoring the full state

Floating-point sums can differ slightly when you combine a saved subtotal
with later fills. To reproduce the uninterrupted calculation exactly, save
the full state after each batch. This preserves the individual executions
and group order. The caller handles storage.

```python
import json

saved = json.dumps(order.to_state())
restored = FillAllocator.from_state(json.loads(saved))
```

JSON requires string keys. When any group is a tuple, the snapshot uses
short string IDs and stores the original keys in `group_keys`. Each tuple
becomes a JSON array, so names can contain any separator. String-only
orders keep their original snapshot format.

Named tuples come back as ordinary tuples. Dictionary lookups still work,
but named fields are unavailable. Type checkers see the return type of
`from_state()` as `FillAllocator[GroupKey]`, even if the original keys
had a more specific type such as `tuple[str, str]`.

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

revised = FillAllocator(
    10_000, {"A": 50, "B": 50},
    filled=original.filled, px_qty_sum=original.px_qty_sum,
)
assert revised.add(800, price=50.50) == {"A": 0, "B": 800}
assert revised.filled == {"A": 2_400, "B": 2_400}
```

Keep the original allocator or its saved state for earlier batches and
prices. The new allocator carries forward the counts and price sums.
Its `fills` list starts with the first batch after the change.

[Back to IonBus Fintech](../README.md)
