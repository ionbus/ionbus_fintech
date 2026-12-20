# ionbus_fintech agent reference

Use the public imports from `ionbus_fintech` on Python 3.11 or later.
The distribution name is `ionbus-fintech`. Choose the entry point that
matches the data the caller already has.

| Task | Entry point | Result |
| --- | --- | --- |
| Validate or round a price or quantity | `Instrument`, `Rounding` | Scalar value or validity flag |
| Split executions across groups | `FillAllocator.add` | Counts for this batch |
| Apply a holding schedule to bars | `get_rolled_series` | pandas DataFrame with `adjusted_close` |
| Select one schedule | `get_roll_info` | Holdings with cumulative adjustments |
| Read all stored schedules | `get_rolls` | Current IonBus snapshot as a pandas DataFrame |
| Generate or extend holdings | `RollRule`, `calculate_rolling_frame` | One holding schedule |
| Persist an incremental update | `update_rolling_frame` | Updated schedule and shared snapshot |

## Instrument math

Use [instrument math](docs/instruments.md) for linear instruments with
fixed price and quantity increments. Share an immutable definition across
contracts by keeping identifiers in a caller-owned mapping.

```python
from decimal import Decimal
from ionbus_fintech import Instrument, Rounding

es = Instrument(tick_size="0.25", multiplier=50)
assert es.price_to_ticks("75.50000001") == 302
assert es.round_price("75.51", rounding=Rounding.UP) == Decimal("75.75")
assert es.pnl(100, 102, quantity=-5, as_decimal=True) == Decimal(-500)
```

- Supply `tick_size`. Defaults include `lot_size=1`, `multiplier=1`,
  `currency="USD"` and `calendar=None`. The calendar name is metadata.
  Use a fractional lot size for fixed fractional increments or `None`
  for unrestricted finite quantities.
- Zero is valid. Set `allow_negative_prices=True` for instruments that
  can trade below zero. Short positions use negative quantities.
- Use `is_valid_price` and `is_valid_quantity` to check alignment.
  `price_to_ticks` raises on an off-tick price unless given a rounding
  mode. `round_price` and `round_quantity` default to half-even ties.
  Directional rounding also snaps within tolerance first. Both tolerances
  default to one millionth of the corresponding increment.
- `ticks_to_price` converts integer counts. `tick_value` gives cash per
  tick per unit. `pnl` uses the supplied prices and signed quantity
  without rounding, fees, or FX conversion.

### Numeric output

Prices, quantities and cash default to `Decimal`. Use decimal strings
for exact inputs. The first call needing the default reads and caches
`IONBUS_FINTECH_AS_DECIMAL`. Accepted values are true/false, yes/no,
on/off and 1/0, ignoring case. Explicit `as_decimal=True` or `False`
bypasses the lookup. Counts remain integers. This setting has no effect
on fill allocation or rolled series.

## Whole-share fills

Use one [fill allocator](docs/allocations.md) per order. Supply positive
relative weights in tie-break order. A nonempty string or a tuple of
nonempty strings identifies one group. The caller owns the meaning of
each dimension and the trade side.

```python
import json
from ionbus_fintech import FillAllocator

weights = {("Fund A", "Trend"): 3, ("Fund B", "Trend"): 1}
order = FillAllocator(100, weights)
batch = order.add(20, price=102)
assert batch == {("Fund A", "Trend"): 15, ("Fund B", "Trend"): 5}
saved = json.dumps(order.to_state())
resumed = FillAllocator.from_state(json.loads(saved))
assert resumed.filled == batch
```

- Send positive whole quantities. Book the returned batch once at its
  execution price. `filled` is cumulative and `targets` describes the
  intended order. Use separate calls for different execution prices.
- Webster allocation gives the same cumulative counts across batch
  splits from the same initial state. Prices can differ by group.
  Overfills follow the original weights. A group can deviate by more
  than one share from pro rata.
- Prefer full state for exact restarts, especially for tuple keys.
  A compact restart takes `filled=` and optionally `px_qty_sum=` or
  `average_prices=`. Prior counts are authoritative. Check
  `is_consistent` against allocation from zero. Create a new allocator
  when amending the order.
- A missing price makes all groups' averages and price sums unavailable.
  Use actual executions for P&L. Averages are for display only.

## Continuous futures

See [futures rolls](docs/futures-rolls.md) for input schemas and examples.
A caller with a schedule can skip rule generation and cache registration.

```python
from ionbus_fintech import Adjustment, get_rolled_series

def adjusted_bars(dataset, roll_info):
    return get_rolled_series(dataset, roll_info, adjustment=Adjustment.ADDITIVE)
```

- Pass a PyArrow Dataset with `root`, exchange trading `date`, `close`
  and `contract_id`. Use `contract_id_column=` for another ID field and
  `timestamp_column=` for intraday ordering within a trading date.
- Pass one pandas schedule with `root`, `cur_id`, `start` and `end`.
  Both dates are inclusive. Holdings must be contiguous. The last end
  may be null. The outgoing contract owns the roll date.
- Supply `delta` for additive adjustment or `factor` for multiplicative
  adjustment on each outgoing transition. The final holding has no
  outgoing transition. Use `Adjustment.NONE` for unadjusted prices.
  Original bar prices remain available alongside `adjusted_close`.
- Anchor to `Anchor.START`, `Anchor.END` or a date. The schedule determines
  the unchanged holding, even if bars cover a shorter period. Dates outside
  the schedule clamp to the nearest end. The reader inherits the schedule
  anchor unless overridden and otherwise defaults to the end.
- Multiplicative factors must be finite and positive. The default range
  is 0.5 through 2.0. `allow_extreme_factors=True` bypasses only the range
  check. Prefer additive adjustment near zero. Keep synthetic adjusted
  prices off the instrument rounding path.

### Stored schedules and generation

```python
from ionbus_fintech import RollRule, calculate_rolling_frame, get_roll_info

def build_schedule(daily_bars, contracts):
    rule = RollRule("ES.Index", 1, "Charles 1", days_before_expiry=5)
    holdings = calculate_rolling_frame(daily_bars, contracts, rule)
    return get_roll_info("ES.Index", 1, "Charles 1", rolls=holdings)
```

- Select a schedule by root, rank 1–10 and name. Omitting the name
  selects the first matching name. Pass `rolls=` to select from memory.
  Otherwise register the futures cache with
  `ionbus_parquet_cache.CacheRegistry` for `futures.reference.rolls`.
  Use the cache's `pyarrow_dataset()` to respect snapshot selection.
  Preserve both the Arrow root filter and DuckDB predicate.
- Use unadjusted daily bars and eligible contracts. Choose exactly one
  of `days_before_expiry` (business days) or `day_of_month` (contract
  month, negative offsets from its first day, zero invalid). Supply
  `calendar=` as a pandas `CustomBusinessDay` for exchange holidays.
- The nearest eligible contract sets the target. Each rank searches
  independently for common prices for contracts N and N+1 on the target
  session or up to ten earlier business days by default. A missing due
  pair emits `RollBreakWarning` and stops the chain.
- Use `existing=` to extend a schedule in memory. For persistence,
  `update_rolling_frame(output, daily_bars, contracts, rule)` takes an
  IonBus non-dated Parquet dataset. Coordinate writes to a shared snapshot.
  Use `holding_periods_from_events` for legacy event frames.

## Reading the installed guides

With `ionbus_utils` 1.4.0.0 or later, run these
commands in the environment containing the target package. Resource paths
are relative to the import package root.

```bash
python -m ionbus_utils.agent_skill show ionbus_fintech
python -m ionbus_utils.agent_skill show ionbus_fintech docs/instruments.md
python -m ionbus_utils.agent_skill show ionbus_fintech docs/allocations.md
python -m ionbus_utils.agent_skill show ionbus_fintech docs/futures-rolls.md
```
