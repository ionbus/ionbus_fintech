# IonBus Fintech

## Futures rolls

### Named roll instructions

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

Store one instruction per row in [roll_instructions.csv](roll_instructions.csv).
The four `Charles 1` instructions cover ES.Index 1 and CL.Comdty 1, 2 and
10. All target five business days before expiry. The `rule` column names
the `RollRule` argument and
`parameter` supplies its integer value.

The IonBus non-dated dataset `futures.reference.rolls` stores the four
schedules in one Parquet file per snapshot. Each event is unique by
`(root, series_number, name, front_id)`. The `anchor_id` identifies the
contract setting the target date. Select one schedule before accumulating
adjustments or joining to bars.

```python
events = registry.read_data("futures.reference.rolls")
cl10 = events.loc[
    (events.root == "CL.Comdty")
    & (events.series_number == 10)
    & (events["name"] == "Charles 1")
].sort_values("roll_date")
```

For example, another user could define two versions for the same root.

| Series | Name | Target roll date |
| --- | --- | --- |
| ES.Index 1 | Bob1 | 4 business days before expiry |
| ES.Index 1 | Bob2 | 6 business days before expiry |

Bob can keep both versions and compare the resulting series on the same
price data. A new snapshot of `Bob2` extends its history under the same
instruction. It leaves `Bob1` untouched.

#### Planned workflow

1. **Define and save.** Bob saves `ES.Index` / `Bob2` with a rule of six
   business days before expiry. This instruction can exist before any
   rolls have been calculated.
2. **Build or refresh.** A periodic job reads each saved instruction and
   looks up its frame by root, series number and name. It builds missing frames
   from daily history and checks existing frames for newly due rolls.
   When it adds rolls, it saves the complete updated frame under the same
   root, series number and name.
3. **Select and apply.** Requesting `ES.Index` / `Bob2` selects that
   frame for daily or intraday bars. Requesting just `ES.Index` selects
   the first available frame for series 1 of that root. The order is unspecified,
   so supply the name when the choice matters.

### Working with a rolling frame

Register the IonBus cache once. The function reads the latest roll and
daily snapshots. It passes a lazy, root-filtered PyArrow dataset from
IonBus to DuckDB. Arrow can prune unrelated partitions even on DuckDB
versions that do not push the SQL filter down. DuckDB also checks the
root in the query. Only matching bars are materialized in pandas.

```python
from ionbus_parquet_cache import CacheRegistry
from futures_roll import get_rolled_series

registry = CacheRegistry.instance(futures=cache_dir)
es = get_rolled_series("ES.Index")
cl10 = get_rolled_series("CL.Comdty", 10, "Charles 1")
raw = get_rolled_series("CL.Comdty", 2, None, adjustment="none")
```

For a custom schedule, supply its rolling frame and bars directly.

```python
from futures_roll import RollRule, calculate_rolling_frame

rule = RollRule(days_before_expiry=6, lookback=10)
rolls = calculate_rolling_frame(daily_bars, contracts, rule, root="ES.Index")
minutes = get_rolled_series("ES.Index", rolls=rolls, bars=minute_bars)
```

### 1. Calculate the rolling frame

`calculate_rolling_frame` uses unadjusted daily bars and contract reference
data to produce one row per completed roll. Each row records both factors.
The frame can be saved and reused independently of the daily bars.

#### Initial build and daily updates

The existing `update_rolling_frame` helper handles one schedule at a time.
Use a separate output dataset for this helper. To refresh the combined
dataset, calculate each schedule independently, attach its name and
anchor IDs, then publish all schedules together in one snapshot.
Both functions default to series 1.

```python
from ionbus_parquet_cache import NonDatedParquetDataset
from futures_roll import update_rolling_frame

output = NonDatedParquetDataset(cache_dir=cache_dir, name="rolls.ES.Index.1.Bob2")
rolls = update_rolling_frame(
    output, daily_bars, contracts, rule, root="ES.Index", series_number=1
)
```

Supply the complete eligible chain with `root`, `contract_id` and integer
`contract_month` (YYYYMM). For expiry rules supply approved `last_trade_date`
values and optionally `date_basis`. The alternative `RollRule(day_of_month=15)`
currently uses the contract month. Daily bars need `root`, `contract_id`,
`date` and the chosen price field (default `close`). Include the full search
window for every pending roll. The latest supplied date for the root marks
the last complete session. Pass a pandas `CustomBusinessDay` as `calendar`
to account for holidays. The default counts Monday through Friday.

The updater loads the latest snapshot, preserves completed rolls and
resumes at the first pending pair. It publishes a complete replacement
snapshot only when it adds rolls. Use one writer per dataset. For corrected
history or changed calendars, rebuild from scratch into a fresh dataset.

#### Find a roll date for each contract pair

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
| Day of the expiry month | Start on calendar day D of the expiry month. | For D = 15 and a June expiry, start on June 15. |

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

#### Record each roll

Save the product root, series number, both contract IDs, rule and parameter, target date,
actual roll date, both prices, additive delta and multiplicative factor.
For expiry-based rolls, `expiry` and `date_basis` describe the first
contract that sets the target. The `front_id` and `back_id` columns
identify the two contracts priced for the selected series.

Each row describes only that roll. Compute both factors from the unadjusted
front price F and back price B on the actual roll date. If F is exactly
zero, keep the roll and its additive delta and store a null for the
undefined ratio.

### 2. Get a rolled series

`get_rolled_series(root, series_number=1, name=None)` accepts ranks 1–10.
With `name=None`, the first name for the matching root and rank wins in
stored row order. An unknown schedule raises `ValueError`. Output includes
the selected series number, name and active contract ID.

Pass `bars=` with `root`, `contract_id` and exchange trading `date` for
custom data. Include `timestamp` for intraday ordering. The function
preserves the input frequency and uses the roll dates
and factors exactly as recorded. Missing intraday bars leave gaps in the
output without triggering a new search for a roll date.

#### Select bars with DuckDB

The first holding starts one cycle before the earliest actual roll date,
inclusive. Use three calendar months for ES.Index and one for CL.Comdty
at every rank. Set `first_period_months` to override this or specify a
cycle for another root. The final incoming contract stays active through
its latest available bar until the schedule gains another roll.

For example, suppose ESH2025 rolls into ESM2025 at the close on March 14.
Under the close-of-day convention, March 14 belongs to ESH2025.
The next trading session, March 17, starts the ESM2025 period.

| root | contract_id | start_inclusive | end_exclusive |
| --- | --- | --- | --- |
| ES.Index | ESH2025 | 2024-12-14 | 2025-03-15 |
| ES.Index | ESM2025 | 2025-03-15 | NULL |

These dates are illustrative. This DuckDB range join shows the daily case.
For intraday bars, use the exchange trading date for the range comparison
and the original timestamp for ordering. An overnight session can start
on the calendar day before its trading date.

```sql
SELECT d.*
FROM futures_daily AS d
JOIN holding_periods AS h
  ON d.contract_id = h.contract_id
 AND d.date >= h.start_inclusive
 AND (h.end_exclusive IS NULL OR d.date < h.end_exclusive)
WHERE d.root = ?
ORDER BY d.date;
```

An inner join omits dates when the selected contract has no bar.

#### Why filter the root twice?

The PyArrow filter lets IonBus skip unrelated Parquet files before DuckDB
reads the bars. The SQL `WHERE` clause enforces the requested root for
every input, including caller-supplied DataFrames that bypass IonBus.

We cannot assume which DuckDB version a caller has installed. In our
tests, both 1.0.0 and 1.4.3 pushed down the single-root equality filter
used above. With `root IN ('ES.Index', 'NQ.Index')`, DuckDB 1.0.0 opened
all 299 files, while 1.4.3 opened only the 48 matching files. We have
not identified the first release that fixed this case. Filtering in
PyArrow kept the scan to 48 files on both versions.

#### Apply cumulative adjustments

Set `adjustment` to `Adjustment.ADDITIVE` (default),
`Adjustment.MULTIPLICATIVE` or `Adjustment.NONE`. Both `Adjustment` and
`Anchor` are string enums. Their lowercase string values still work.
The original bar fields, including OHLC and settlement, stay unchanged.
`adjusted_close` contains the adjusted close, or a copy of `close`
when adjustment is `"none"`. Both prices come from one series call.

```python
from datetime import date

from futures_roll import Adjustment, Anchor, get_rolled_series

es = get_rolled_series(
    "ES.Index", 1, "Charles 1",
    adjustment=Adjustment.ADDITIVE, anchor=date(2010, 1, 4),
)
es.plot(x="date", y=["close", "adjusted_close"], backend="plotly")
```

CL.Comdty rejects multiplicative adjustment.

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
returned bar use `Anchor.START`. Dates after the last use `Anchor.END`.

Select both settings interactively in [the ES notebook](es1_close.py).

| Method | Store per roll | End anchor | Start anchor |
| --- | --- | --- | --- |
| Additive | `delta = B - F` | Add subsequent gaps | Subtract prior gaps |
| Multiplicative | `factor = B / F` | Multiply by subsequent ratios | Divide by prior ratios |

For example, if the front is 100 and the back is 105, store +5 and 1.05.
An end anchor maps 100 to 105. A start anchor maps 105 to 100.

### Input data and open decisions

Use unadjusted prices. Match contracts by product root and contract ID,
and order them by contract month.

- **Contract selection.** Decide which delivery months qualify for each root.
- **Calendar and expiry.** Choose the business-day calendar and acceptable
  expiry sources. Distinguish confirmed dates from estimates and flag
  missing dates. The last observed trading date can differ from
  expiry. The delivery month can also differ from the last-trade month.
- **Price eligibility.** Choose the price field and how to handle zero
  volume.

### Research notes for the roll design

These are proposed checks and examples. The two target rules above remain
the starting point.

#### Which dates and months count?

- Define the month for a day-of-month rule explicitly. Under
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

#### Historical prices and simulated trades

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

#### Optional extensions

Use prior-session liquidity as a diagnostic before introducing a crossover
rule. [Databento](https://databento.com/docs/conventions/symbology) supports
prior-day volume and open-interest rankings. Check the data provider's
open-interest lag before applying another shift. A staged roll such as the
[S&P GSCI](https://www.spglobal.com/spdji/en/documents/methodologies/methodology-sp-gsci.pdf)
requires daily position weights across multiple sessions.
