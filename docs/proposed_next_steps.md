# Proposed next steps for IonBus Fintech

IonBus Fintech currently handles [futures rolls](futures-rolls.md),
[fill allocations](allocations.md), and [instrument math](instruments.md).
The next utilities could help users
turn portfolio targets into orders, combine trades across strategies, and
update positions, risk, and P&L as fills arrive.

These are proposals. The module names and Python examples illustrate
possible interfaces.

## Recommended build order

1. **Instrument math.** Extend scalar calculations to Polars expressions
   and DuckDB SQL. Check both against the same rounding and precision
   tests. Add currency conversion separately.
2. **Position and P&L tracking.** Let each account, fund, or strategy
   update its position and P&L immediately after an allocation. Start with
   one instrument and verify that restarting from yesterday’s position
   and mark reproduces today’s P&L.
3. **Order netting and internal crossing.** Combine strategy orders before
   execution and pass the remaining quantities to the fill allocator.
   Reconcile each strategy’s trades against the net market execution.

**Keep each utility independently usable.** A position tracker should
accept fills from any source. Risk calculations should accept a portfolio
DataFrame without requiring a tracker. This follows the same principle as
`get_rolled_series`, which accepts a compatible schedule from any generator.

## Historical instrument definitions

Tick sizes, lot sizes, contract multipliers, and trading calendars can
change over time. When replaying a trade or reconstructing daily P&L,
use the definition in effect on the trading date. Applying today’s
multiplier to an older trade could change its reported P&L.

A future `InstrumentRegistry` could load a DataFrame supplied by the
caller, including one read from SQL. Store one row per instrument and
effective period. When a specification changes, add a new row and retain
the previous definition.

| instrument_id | effective_from | effective_to | tick_size |
| --- | --- | --- | ---: |
| XYZ | 2020-01-01 | 2024-06-30 | 0.05 |
| XYZ | 2024-07-01 | | 0.01 |

In this example, both dates are inclusive and a blank `effective_to`
leaves the period open. An `as_of` lookup should match exactly one row
or raise a clear error if the history has a gap or overlap at that date.

```python
instruments = InstrumentRegistry.from_dataframe(df)
xyz = instruments.get_instrument("XYZ", as_of="2024-06-28")
# The tick size for this trade was 0.05.
```

## Candidate utilities

| Proposed module | Purpose | Priority |
| --- | --- | --- |
| `instrument.py` | Extend fixed tick and lot calculations to vectorized inputs. | High |
| `position_tracker.py` | Track positions, average entry prices, turnover, and realized and unrealized P&L. | High |
| `order_netting.py` | Match opposing strategy orders and retain attribution for external fills. | High |
| `order_rounding.py` | Convert fractional targets into executable positions while controlling tracking error. | High |
| `portfolio_rebalance.py` | Compare current and target positions to determine the trades required. | High |
| `trade_matching.py` | Match opening and closing trades using FIFO, LIFO, or average cost. | High |
| `performance.py` | Calculate returns, volatility, Sharpe ratios, and drawdowns. | High |
| `risk.py` | Calculate portfolio risk, marginal risk, and each position’s risk contribution. | High |
| `futures_spread.py` | Construct calendar and intercommodity spreads from specified legs and ratios. | Medium |
| `transaction_costs.py` | Calculate commissions, fees, and slippage. | Medium |
| `bar_resampling.py` | Aggregate fine-grained market data into coarser bars using trading sessions. | Medium |
| `execution_analysis.py` | Compare executions with VWAP, arrival price, and other benchmarks. | Medium |

## Five workflows worth exploring

### 1. Track a position as fills arrive

Track one instrument for one allocation group. Positive quantities are
buys and negative quantities are sells. A mark updates the valuation
without changing the position.

```python
position = PositionTracker(multiplier=50)
position.add(10, price=6000)
position.add(5, price=6010)
position.add(-7, price=6020)
position.mark(6030)
```

Starting flat, the group now holds eight contracts. Before fees, total
P&L is $16,500. The realized and unrealized split depends on the accounting
method, but the total should agree across methods.

Test partial closes, a sale that takes a long position through zero into
a short position, and restarts. Yesterday’s closing mark provides the
baseline for intraday P&L. Carry the original cost basis as well when
reporting realized and unrealized P&L since entry.

#### Position book

Initialize a `PositionBook` with beginning-of-day (BOD) positions by
group and instrument, plus yesterday’s close for each instrument held
overnight. The book names the dimensions in tuple order. Each instrument
definition supplies the multiplier used to convert price changes into
P&L and the currency in which that P&L is expressed.

```python
book = PositionBook(
    dimensions=("fund", "strategy"),
    instruments={"XYZ": Instrument(tick_size="0.01")},
    bod_positions={
        ("Fund A", "Trend"): {"XYZ": 100},
        ("Fund B", "Trend"): {"XYZ": -40},
    },
    previous_close={"XYZ": 100},
)
weights = {("Fund A", "Trend"): 3, ("Fund B", "Trend"): 1}
order = FillAllocator(100, weights)
allocation = order.add(20, price=102)
book.apply_allocations("XYZ", allocation, side=Side.BUY, price=102)
book.mark("XYZ", 103)
```

The book accepts unsigned quantities directly from `FillAllocator.add()`
or any other allocation source. The `Side` string enum determines the sign
of each quantity passed to `PositionTracker.add()`. `Side.BUY` preserves
the quantity and `Side.SELL` negates it. Skip zero allocations.

At the previous close, daily P&L starts at zero. At 103, Fund A holds
115 shares and has earned $315. Fund B is short 35 shares and has lost
$115. Trend holds 80 shares net and has earned $200 before fees.
Of that $200, the overnight position earned $180 and the new shares
earned $20. Keep the opening quantities and closes unchanged throughout
the day so these components remain visible.

Store each position once per group and instrument. Derive totals by fund,
strategy, or any combination of dimensions. A new group starts flat.
Require a previous close for every nonzero BOD position, even when the
overall portfolio nets to zero.

When loading BOD positions or applying a batch, normalize each string
key to a one-element tuple. Require one element per declared dimension
and reject duplicate keys after normalization before updating any position.
In a fund-only book, `"Fund A"` and `("Fund A",)` refer to the same fund
across batches. Supplying both in one batch is an error. In the example
above, every key must include both a fund and a strategy.

### 2. Net orders across strategies

Suppose three strategies submit orders for the same instrument. If the
orders are eligible to cross, one possible allocation is to split the
internal buys in proportion to the two buy orders.

| Strategy | Requested trade | Internal cross | Remaining market order |
| --- | ---: | ---: | ---: |
| Alpha | +1,000 | +429 | +571 |
| Beta | −600 | −600 | 0 |
| Gamma | +400 | +171 | +229 |
| **Total** | **+800** | **0** | **+800** |

The caller would specify crossing eligibility and the transfer price.
Record both sides of the cross. For the remaining 800 shares, initialize
`FillAllocator` with weights of 571 for Alpha and 229 for Gamma. If the
market order fills only partially, each strategy can still update its
position from the internal trades and its actual external fills.

### 3. Round positions at the portfolio level

An optimizer can produce fractional futures positions. Rounding each
instrument independently gives a useful baseline.

| Instrument | Target contracts | Nearest whole position |
| --- | ---: | ---: |
| ES | 3.72 | 4 |
| NQ | −2.48 | −2 |
| YM | 1.51 | 2 |

The nearest positions may weaken a hedge. Compare nearby combinations
using the estimated tracking error of the whole portfolio. Account for
contract multipliers, lot sizes, covariance, and exposure limits. Include
current holdings and transaction costs when evaluating the trades needed
to reach each candidate.

Return the chosen positions, required trades, and estimated tracking
error alongside the independent rounding baseline. The table alone
does not supply enough information to identify the lowest-risk choice.

### 4. Generate futures roll orders

Use a holding schedule to determine which positions need to move on a
given trading date.

```python
orders = get_roll_orders(positions, roll_info, trading_date)
```

For a long position of eight contracts, a quantity-preserving roll sells
eight of `cur_id` and buys eight of `next_id`. A different sizing policy
could preserve dollar exposure or estimated risk. Support individual
legs and calendar spread orders.

Start with a partially completed roll as a test case. If three of eight
spreads have filled, only five remain. Account for outstanding orders
before proposing additional trades. Use actual contract prices for
sizing and execution. Continuous adjusted prices serve historical analysis.

### 5. Attribute intraday P&L

Use yesterday’s positions and marks, today’s allocated executions, current
marks, and any applicable FX rates and fees to explain the day’s P&L.
Support a DataFrame calculation so users can reconstruct a historical day
without running a live position tracker.

| Component | Example P&L |
| --- | ---: |
| Positions carried overnight | $12,000 |
| Today’s trades | −$2,500 |
| FX movement | $300 |
| Commissions | −$120 |
| **Total** | **$9,680** |

For a linear instrument in one currency, mark the opening position from
yesterday’s close and each signed fill from its execution price. Apply
the contract multiplier and deduct fees. Use actual execution records
because displayed average fill prices can lose precision on restart.
The component totals should reconcile with the position tracker for the
same marks, trades, and fees.

[Back to IonBus Fintech](../README.md)
