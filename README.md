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

## AI agent guide

Read the [API guide for agents](README_AI.md) directly or use the
`agent_skill` module included in `ionbus_utils` 1.4.0.0 and later.
Run these commands in the environment where `ionbus_fintech` is installed.

```bash
python -m ionbus_utils.agent_skill show ionbus_fintech
python -m ionbus_utils.agent_skill show ionbus_fintech docs/instruments.md
```

To make the guide discoverable in a project, run the following command
from that project's root. Choose `codex`, `claude`, or `all` for both.

```bash
python -m ionbus_utils.agent_skill install ionbus_fintech --platform all --project .
```

The generated skill loads the guide from the active Python environment.
See the [shared installer guide](https://github.com/ionbus/ionbus_utils/blob/main/README_AGENT_SKILLS.md)
for user-level installation and resource lookup.

Maintainers can follow the [release guide](RELEASING.md).
