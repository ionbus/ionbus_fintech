# IonBus Fintech

IonBus Fintech provides Python tools for market data, orders, and fills.

- **[Futures rolls](docs/futures-rolls.md)** — Build a continuous futures
  series from daily or intraday bars. Define your own roll rules or use
  an existing schedule.
- **[Fill allocations](docs/allocations.md)** — Split fills across accounts
  or groups using Webster’s method. Cumulative share counts stay the same
  however you batch the fills.
- **[Instrument math](docs/instruments.md)** — Round prices and quantities
  to ticks and lots, validate orders, and calculate tick values and P&L.

## Installation

Requires Python 3.11 or later.

### PyPI

```bash
python -m pip install ionbus-fintech
```

### Conda

```bash
conda install -c ionbus -c conda-forge ionbus-fintech
```

## Usage

```python
from ionbus_fintech import FillAllocator, Instrument, RollRule, get_rolled_series
```
