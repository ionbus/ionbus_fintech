# Fill allocations

`FillAllocator` tracks one order. Supply a whole-share quantity and a
dictionary of positive relative weights. Fractions such as 0.4 and 0.6
work the same way as 40 and 60. In a tie, the earlier group in the
dictionary gets the extra share.

```python
from fill_allocator import FillAllocator

weights = {"Alpha": 40, "Beta": 30, "Gamma": 20, "Delta": 10}
order = FillAllocator(quantity=10_000, allocations=weights)

first = order.add(4_003, price=50.25)
# {"Alpha": 1601, "Beta": 1201, "Gamma": 801, "Delta": 400}

second = order.add(997, price=50.50)
# {"Alpha": 399, "Beta": 299, "Gamma": 199, "Delta": 100}

print(order.filled)
# {"Alpha": 2000, "Beta": 1500, "Gamma": 1000, "Delta": 500}
```

Each `add()` returns just that batch, including zero quantities. It
preserves all prior assignments. To keep execution prices distinct, call
`add()` once per price. `fills` records each batch and `average_prices`
reports each group's share-weighted average across priced fills only.
A group with no priced shares has an average of `None`.

## Whole-share allocation

The allocator first sets integer `targets` using the requested weights.
For example, equal weights on 10 shares give 4, 3 and 3. Each batch
minimizes the sum of squared differences between each group's cumulative
fill percentage and the whole order's fill percentage. At 5,000 of
10,000 shares, the goal is for every group to be 50% filled.

The calculation starts with fractional quantities, accounting for shares
already assigned. It adds 0.5 and truncates each quantity. If the sum is
off, it adds or removes a share wherever that gives the lowest squared
error, repeating until the quantities balance. A group with a zero
target receives no shares during the original order.

A batch crossing the order quantity completes the targets first.
The allocator distributes cumulative excess shares using the original
weights, so prior overfills count toward subsequent allocations.

## Resuming an order

To resume from known allocations, pass `filled=` with cumulative share
counts. Missing groups start at zero. Keep the original group order for
tie-breaking. These initial counts have no price history.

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

[Back to IonBus Fintech](../README.md)
