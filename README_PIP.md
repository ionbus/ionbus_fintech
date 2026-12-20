# IonBus Fintech

Calculate instrument values, build continuous futures series and allocate
whole-share fills across accounts, funds, and strategies. Requires Python
3.11 or later.

## Installation

### PyPI

```bash
python -m pip install ionbus-fintech
```

### Conda

```bash
conda install -c ionbus -c conda-forge ionbus-fintech
```

## Allocate fills

```python
from ionbus_fintech import FillAllocator

order = FillAllocator(100, weights={"Alpha": 60, "Beta": 40})
assert order.add(25, price=50.25) == {"Alpha": 15, "Beta": 10}
assert order.add(75, price=50.50) == {"Alpha": 45, "Beta": 30}
```

Each group receives the same total number of shares whether you process
fills individually or in batches. See the
[allocation guide](https://github.com/ionbus/ionbus_fintech/blob/main/docs/allocations.md).

## Roll futures

Use a named schedule or supply your own holding periods. Apply additive
or multiplicative adjustments to daily or intraday PyArrow datasets.
See the [futures guide](https://github.com/ionbus/ionbus_fintech/blob/main/docs/futures-rolls.md)
for examples.

## Instrument math

Use `Instrument` to validate and round prices and quantities, calculate
tick values, and mark linear positions in their instrument currency.
See the [instrument guide](https://github.com/ionbus/ionbus_fintech/blob/main/docs/instruments.md).
