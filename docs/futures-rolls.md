# Futures rolls

A rolled futures series follows successive contracts as one continuous
price history. The roll information tells you which contract to use on
each date and how to adjust prices when the contract changes.

1. **Define a rule.** Choose a product, contract rank, schedule name and
   timing rule, such as five business days before expiry or the 15th
   of the contract month.
2. **Calculate roll information.** Use daily prices and contract details
   to find the actual roll dates. Save each contract’s inclusive start
   and end dates and the price adjustments for the roll into the next contract.
3. **Build a rolled series.** Pass a PyArrow dataset and the roll information
   to `get_rolled_series`. The same schedule works for daily, minute or
   second bars.

**Already have roll information?** [Start at step 3](#3-build-a-rolled-series).
A compatible pandas DataFrame from any source works. You can skip rule
definition, calculation and cache registration entirely.

```python
from ionbus_fintech import get_rolled_series

prices = get_rolled_series(dataset, roll_info)
```

## 1. Define a rule

A futures product can have several equally valid roll schedules. Each
**roll instruction** is identified by `(root, series_number, name)`.
The series number selects a position in the eligible contract chain.
The name identifies a user's version of the rule. For example, the
`1` in the name `Charles 1` is independent of the series number.

| Series | Outgoing contract | Incoming contract |
| --- | --- | --- |
| CL.Comdty 1 | First | Second |
| CL.Comdty 2 | Second | Third |
| CL.Comdty 10 | Tenth | Eleventh |

Each series searches its own pair for a common price date. A missing bar
in the eleventh contract can move or break the tenth series' roll even
when the first two contracts have prices on the target date.

Store one instruction per row in [roll_instructions.csv](../roll_instructions.csv).
The four `Charles 1` instructions cover ES.Index 1 and CL.Comdty 1, 2 and
10. All target five business days before expiry. The `rule` column names
the timing argument on `RollRule` and `parameter` supplies its integer value.
Each `RollRule` carries the root, series number (1–10), name and one
of two timing rules.

- `days_before_expiry` counts business days back from the last trade date.
- `day_of_month` uses the **contract month** encoded in the symbol and
  stored in `contract_month` (YYYYMM). In 2025, M5, U5 and Z5 designate
  June, September and December, even if trading ends in an earlier month.

Positive values (1–31) select a day that must exist in the contract month.
Negative values count calendar days back from the first of that month.

| `day_of_month` | Target for M5 (June 2025) |
| --- | --- |
| `15` | June 15 |
| `1` | June 1 |
| `0` | Invalid, raises `ValueError` |
| `-1` | May 31 |
| `-12` | May 20 |

The usual backward search starts at the target. May 31, 2025 is a
Saturday, so the first date checked is Friday, May 30. To target the
expiry date itself, use `days_before_expiry=0`.

For example, another user could define two versions for the same root.

| Series | Name | Target roll date |
| --- | --- | --- |
| ES.Index 1 | Bob1 | 4 business days before expiry |
| ES.Index 1 | Bob2 | 6 business days before expiry |

Bob can keep both versions and compare the resulting series on the same
price data. A new snapshot of `Bob2` extends its history under the same
instruction. It leaves `Bob1` untouched.

## 2. Calculate roll information

`calculate_rolling_frame` uses unadjusted daily bars and contract reference
data to produce a holding schedule. After the first completed roll,
N transitions give N + 1 holdings. The last row has a null end date,
delta and factor. An update closes that row and adds a new open row.

The built-in generator starts the first holding one cycle before the
earliest actual roll. The default is three calendar months for ES.Index
and one for CL.Comdty at every rank. Set `first_period_months` on
`RollRule` for another cycle. The start is saved with the holding.

To migrate a legacy event frame, call `holding_periods_from_events`
on each named schedule in chronological order before combining them.

For example, calculate the `Bob2` schedule from daily bars and reuse it
with a minute-bar dataset.

```python
from ionbus_fintech import RollRule, calculate_rolling_frame

rule = RollRule(
    root="ES.Index",
    series_number=1,
    name="Bob2",
    days_before_expiry=6,
    lookback=10,
)
roll_info = calculate_rolling_frame(daily_bars, contracts, rule)
minutes = get_rolled_series(minute_dataset, roll_info)
```

The IonBus non-dated dataset `futures.reference.rolls` stores all
schedules in one Parquet file per snapshot. **One row describes one
contract holding.** Each schedule is a sequence of inclusive calendar
intervals. The final holding may have a null end date.

### Initial build and daily updates

`update_rolling_frame` selects the schedule by the rule’s root, series
number and name. It returns that schedule and preserves the other
schedules in the shared snapshot. For an in-memory update, pass only
the matching schedule as `existing` to `calculate_rolling_frame`.

```python
from ionbus_parquet_cache import CacheRegistry
from ionbus_fintech import update_rolling_frame

registry = CacheRegistry.instance(futures=cache_dir)
output = registry.get_dataset("futures.reference.rolls")
rolls = update_rolling_frame(output, daily_bars, contracts, rule)
```

Supply the complete eligible chain with `root`, `contract_id` and integer
`contract_month` (YYYYMM). For expiry rules supply approved `last_trade_date`
values and optionally `date_basis`. To target the 15th of the contract
month, use `day_of_month=15` in place of `days_before_expiry=6`.
Daily bars need `root`, `contract_id`,
`date` and the chosen price field (default `close`). Include the full search
window for every pending roll. The latest supplied date for the root marks
the last complete session. Pass a pandas `CustomBusinessDay` as `calendar`
to account for holidays. The default counts Monday through Friday.

For both `calculate_rolling_frame` and `update_rolling_frame`, use
`contract_id_column="ticker"` if the daily bars identify contracts by
`ticker`. Set `reference_id_column="symbol"` if the contracts table uses
`symbol`. Both default to `contract_id`. The values must match across
the two sources.

Use `price_field=` to select the daily input column for each calculation.
The schedule stores the two observed prices and their adjustments. It
omits the source column name, which can differ across datasets. When
extending a schedule, use the same price convention even if the column
name changes.

The updater loads the latest snapshot, preserves completed rolls and
resumes at the first pending pair. It publishes a complete replacement
snapshot only when it adds rolls. Use one writer per dataset. For corrected
history or changed calendars, rebuild from scratch into a fresh dataset.

### Find a roll date for each contract pair

For a given product, the **front** is the contract being rolled out of and
the **back** is the contract being rolled into. Keep that pair fixed while
searching for a date.

The first eligible contract sets the target for all series using the same
rule. For example, when March is first, its expiry sets the target for
both CL 1 and CL 10. If contracts 1 and 2 have prices on Friday but 10
and 11 last have common prices on Thursday, CL 1 rolls Friday and CL 10
rolls Thursday. Each search starts at the original target, even if another
series rolled earlier. Advance the chain one position for the next target.

| Rule | Target | Example |
| --- | --- | --- |
| Business days before expiry | Count back N business days, excluding expiry itself. | Five business days before a Friday expiry is the preceding Friday in a week without holidays. |
| Day of the contract month | Select a calendar day in the month or count backward from its first day. | For a June contract, 15 targets June 15 and −12 targets May 20. |

For either rule, check the target date first. If it is a weekend or holiday,
move to the preceding business day. If either contract lacks a usable price
on that day, keep moving back one business day at a time. Use the latest
business day on or before the target with prices for **both contracts on
the same day**. For example, if June 15 is a holiday and the back contract
has no price on June 14, try June 13 if it is a business day.

Keep the target date and actual roll date separately. Check the target
session and up to `lookback` earlier business days (10 by default), always
after the previous roll. If no pair of finite prices exists, emit
`RollBreakWarning` and stop the chain. A subsequent run retries that pair.
Future targets wait until their session is covered.

### Record each roll

Each completed holding records three contract IDs.

| Column | Meaning | CL 10 example |
| --- | --- | --- |
| `cur_id` | Contract held until the roll | CLX2022 |
| `next_id` | Contract held after the roll | CLZ2022 |
| `trigger_id` | Nearest eligible contract that sets the target date | CLG2022 |

At rank 1, `trigger_id` matches `cur_id`. At higher ranks, the
trigger sets the timing while the two priced contracts sit farther
along the chain. For expiry rules, `expiry` and `date_basis` describe
the trigger. Each completed row also records the rule, its parameter,
the target date, the actual roll date and both prices.

On the roll date, `cur_px` is the unadjusted price of `cur_id` and
`next_px` is the unadjusted price of `next_id`. The generator records
`delta = next_px - cur_px` and `factor = next_px / cur_px`. If `cur_px`
is zero, it keeps the delta and leaves the ratio null.

Older schedules are converted in memory on read. The reader maps
`contract_id` or `front_id` to `cur_id`, `back_id` to `next_id`,
`front_price` and `back_price` to `cur_px` and `next_px`, and `anchor_id`
to `trigger_id`. It drops the old `price_field` column. The next update
that adds rolls writes the new layout.

## 3. Build a rolled series

`get_rolled_series(dataset, roll_info)` applies a single schedule without
reading the cache. Output includes the active contract ID and any series
number and name supplied by the frame.

Bars need `root`, `close`, an exchange trading date (`date`) and a
contract ID. The default ID column is `contract_id`. To use a different
column, pass its name when rolling. For example, for minute bars with
a `ticker` column and a `timestamp` column, use

```python
minutes = get_rolled_series(
    minute_dataset, roll_info,
    contract_id_column="ticker", timestamp_column="timestamp",
)
```

DuckDB matches each bar’s `ticker` to the schedule’s `cur_id`. The result
keeps the original `ticker` column and bar frequency. Missing intraday
bars leave gaps without triggering a new search for a roll date.

### Supplying a schedule from another generator

The reader uses the saved holdings directly. The generator can choose
contracts and dates by any method. Pass one pandas DataFrame as
`roll_info` with continuous, non-overlapping holding periods.

| Columns | Meaning |
| --- | --- |
| `root` | Product root used to filter the dataset |
| `series_number`, `name` | Optional labels for an external schedule |
| `cur_id` | Contract to read for this interval |
| `start`, `end` | First and last exchange dates, both inclusive |
| `delta`, `factor` | Additive gap and price ratio for the transition to the next row |

Only the chosen adjustment column is needed for pricing. The final
row has no outgoing transition, so its raw `delta` and `factor` are
unused. Its cumulative adjustments still apply to its bars. The reader
never looks up expiry dates, estimates the first start or runs a roll rule.

### Select a stored schedule

`get_roll_info(root, series_number=1, name=None)` accepts ranks 1–10.
With `name=None`, the first name for the matching root and rank wins in
stored row order. An unknown schedule raises `ValueError`.

The first six columns are `cur_id`, `next_id`, `start`, `end`,
`cum_additive_factor` and `cum_mult_factor`. All other fields follow.
`next_id` identifies the next contract. If the input omits that column,
the reader derives it from the next holding.

Both `start` and `end` include the specified trading date. A missing
`end` leaves the holding open. Stored schedules and external frames
using `start_inclusive` and `end_inclusive` are still accepted.

Pass the PyArrow dataset to roll as the first argument. Its rows determine
the frequency. The same holding schedule works with daily, minute or
second bars. Call `get_roll_info` to select a schedule from IonBus or
supply a DataFrame directly to `get_rolled_series`.

```python
from ionbus_parquet_cache import CacheRegistry
from ionbus_fintech import get_roll_info, get_rolled_series

registry = CacheRegistry.instance(futures=cache_dir)
daily = registry.get_dataset("futures.daily.choweric").pyarrow_dataset()
roll_info = get_roll_info("ES.Index", 1, "Charles 1")
es = get_rolled_series(daily, roll_info)
raw = get_rolled_series(daily, roll_info, adjustment="none")
```

After registering the cache, load all holdings once and select a schedule
by its root, rank and name. The same frame can serve multiple requests.

```python
from ionbus_fintech import get_roll_info, get_rolls

rolls = get_rolls()
available = rolls[["root", "series_number", "name"]].drop_duplicates()
roll_info = get_roll_info("ES.Index", 1, "Charles 1", rolls=rolls)
```

### Select bars with DuckDB

DuckDB joins bars to the selected holdings by contract ID and the stored
date range. A null end includes all subsequent bars for that contract.

For example, suppose ESH2025 rolls into ESM2025 at the close on March 14.
Both dates are inclusive. Each completed holding ends one calendar day
before the next starts, even if that end date falls on a Sunday or holiday.
ESH2025 includes March 14. ESM2025 starts on Saturday, March 15, even
if its first available bar is Monday, March 17.

| root | cur_id | start | end |
| --- | --- | --- | --- |
| ES.Index | ESH2025 | 2024-12-14 | 2025-03-14 |
| ES.Index | ESM2025 | 2025-03-15 | NULL |

These dates are illustrative. This DuckDB range join shows the daily case.
For intraday bars, use the exchange trading date for the range comparison
and the original timestamp for ordering. An overnight session can start
on the calendar day before its trading date.

```sql
SELECT d.*
FROM futures_daily AS d
JOIN holding_periods AS h
  ON d.contract_id = h.cur_id
 AND d.date BETWEEN h."start"
                AND COALESCE(h."end", DATE 'infinity')
WHERE d.root = ?
ORDER BY d.date;
```

An inner join omits dates when the selected contract has no bar.

### Why filter the root twice?

The reader adds a lazy root filter to the supplied PyArrow dataset,
preserving any existing filters. Arrow can skip unrelated root partitions.
DuckDB also checks the requested root in the SQL `WHERE` clause.

We cannot assume which DuckDB version a caller has installed. In our
tests, both 1.0.0 and 1.4.3 pushed down the single-root equality filter
used above. With `root IN ('ES.Index', 'NQ.Index')`, DuckDB 1.0.0 opened
all 299 files, while 1.4.3 opened only the 48 matching files. We have
not identified the first release that fixed this case. Filtering in
PyArrow kept the scan to 48 files on both versions.

### Apply cumulative adjustments

Set `adjustment` to `Adjustment.ADDITIVE` (default),
`Adjustment.MULTIPLICATIVE` or `Adjustment.NONE`. Both `Adjustment` and
`Anchor` are string enums. Their lowercase string values still work.
The original bar fields, including OHLC and settlement, stay unchanged.
`adjusted_close` contains the adjusted close, or a copy of `close`
when adjustment is `"none"`. Both prices come from one series call.

```python
from datetime import date

from ionbus_fintech import Adjustment, Anchor, get_roll_info, get_rolled_series

roll_info = get_roll_info(
    "ES.Index", 1, "Charles 1", anchor=date(2010, 1, 4)
)
print(roll_info[["cur_id", "cum_additive_factor", "cum_mult_factor"]])
es = get_rolled_series(daily, roll_info, adjustment=Adjustment.ADDITIVE)
es.plot(x="date", y=["close", "adjusted_close"], backend="plotly")
```

`get_roll_info` adds three columns in memory. The stored schedule stays
unchanged. `adjustment_anchor` records the selected anchor. For every
holding, including the last, additive pricing uses
`close + cum_additive_factor` and multiplicative pricing uses
`close * cum_mult_factor`. The anchor holding always has 0 and 1.

`get_rolled_series` uses the schedule's anchor unless you pass an explicit
`anchor=` override. It recomputes adjustments from the raw transitions.
Schedules without an anchor default to the end. A missing or nonpositive
ratio leaves `cum_mult_factor` undefined wherever the calculation crosses
that roll. Multiplicative pricing still checks all ratios and their limits.

For products that trade near zero, **use additive adjustment only** across
the entire series. Still record every defined ratio, including negative
ratios and ratios from dates when both prices are positive.

The default `Anchor.END` leaves the newest contract unchanged.
`Anchor.START` keeps the oldest contract unchanged. Both refer to the
full roll schedule even when you supply a slice of bars.

Pass a date or an ISO string such as `"2010-01-04"` to keep the contract
active on that date unchanged (additive offset 0 or multiplier 1).
The outgoing contract owns the roll date. The incoming contract takes
over the next calendar day, even on a weekend. Dates before the first
holding use `Anchor.START`. Dates after the final holding use `Anchor.END`.

Only `roll_info` determines the anchor. For example, if you anchor on
January 4 and filter the bars to start on January 5, the January 4 holding
still sets the price scale. Filtering bars leaves the adjusted prices
on overlapping dates unchanged.

Select both settings interactively in [the ES notebook](../es1_close.py).

| Method | Store per roll | End anchor | Start anchor |
| --- | --- | --- | --- |
| Additive | `delta = B - F` | Add subsequent gaps | Subtract prior gaps |
| Multiplicative | `factor = B / F` | Multiply by subsequent ratios | Divide by prior ratios |

For example, if the front is 100 and the back is 105, store +5 and 1.05.
An end anchor maps 100 to 105. A start anchor maps 105 to 100.

## Input data and open decisions

Use unadjusted prices. Match contracts by product root and contract ID,
and order them by contract month.

- **Contract selection.** Decide which delivery months qualify for each root.
- **Calendar and expiry.** Choose the business-day calendar and acceptable
  expiry sources. Distinguish confirmed dates from estimates and flag
  missing dates. The last observed trading date can differ from
  expiry. The delivery month can also differ from the last-trade month.
- **Price eligibility.** Choose the price field and how to handle zero
  volume.

## Research notes for the roll design

These are proposed checks and examples. The two target rules above remain
the starting point.

### Which dates and months count?

- Check that the target falls within the contract’s trading life. Under
  [NYMEX Rule 200.102.F](https://www.cmegroup.com/content/dam/cmegroup/rulebook/NYMEX/2/200.pdf),
  June WTI crude stops trading in May. June 15 would be too late. Flag an
  invalid target separately from a missing price.
- For physical delivery, check the applicable position, notice and broker
  deadlines independently of last trade. The
  [CME gold calendar](https://www.cmegroup.com/markets/metals/precious/gold/calendar)
  shows February 2027 gold with first position on January 28, first notice
  on January 29 and last trade on February 24.
- Specify eligible back months by product. For example,
  [CME's gold settlement procedure](https://www.cmegroup.com/content/dam/cmegroup/notices/ser/2025/12/ser-9637.pdf)
  distinguishes six base months from other listings. Record the effective
  dates of any conventions used for historical data.
- Count product trading sessions independently of missing bars. A weekday
  convention can differ from a fixed session offset. For example,
  [CME's customary US equity index roll](https://www.cmegroup.com/trading/equity-index/rolldates.html)
  is Monday before the third Friday, even when last trade shifts to Thursday.

### Historical prices and simulated trades

- Store the target, common pricing date, first session using the new
  contract, and reason for moving the date. Limit the search so it cannot
  cross the prior roll. Flag stale matches and unresolved pairs.
- Backward search is retrospective. If a missing Tuesday close causes a
  match on Monday, a simulation cannot assume it knew on Monday to trade.
  Keep simulated execution dates separate from historical pricing dates.
- For a close-to-close roll on day t, use the front through t
  and the back from the next session. The next price change for one long
  contract is B(t+1) − B(t). Use the gap B(t) − F(t) only for adjustment.
  Calculate P&L from raw contracts, multipliers and costs.
  Keep the adjustment anchor and input snapshots for reproducibility.
- A negative ratio reverses price moves when applied to earlier prices.
  [CME explicitly supports zero and negative prices](https://www.cmegroup.com/notices/clearing/2020/04/Chadv20-160.html).

### Optional extensions

Use prior-session liquidity as a diagnostic before introducing a crossover
rule. [Databento](https://databento.com/docs/conventions/symbology) supports
prior-day volume and open-interest rankings. Check the data provider's
open-interest lag before applying another shift. A staged roll such as the
[S&P GSCI](https://www.spglobal.com/spdji/en/documents/methodologies/methodology-sp-gsci.pdf)
requires daily position weights across multiple sessions.

[Back to IonBus Fintech](../README.md)
