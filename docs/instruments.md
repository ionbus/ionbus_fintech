# Instrument math

Use an immutable `Instrument` to share the same price, quantity, and
cash conventions across orders and positions. Several contracts can use
the same definition.

```python
from decimal import Decimal
from ionbus_fintech import Instrument, Rounding

es = Instrument(tick_size="0.25", multiplier=50)
contracts = {"ESH27": es, "ESM27": es}

assert es.get_tick_size() == Decimal("0.25")
assert es.round_price(75.51) == Decimal("75.50")
assert es.price_to_ticks(75.50) == 302
assert es.ticks_to_price(302) == Decimal("75.50")
assert es.tick_value() == Decimal("12.50")
assert es.pnl(100, 102, quantity=5) == Decimal("500")
```

## Definition

| Parameter | Default | Meaning |
| --- | --- | --- |
| `tick_size` | Required | Positive price increment |
| `lot_size` | `1` | Positive quantity increment, or `None` for any finite quantity |
| `multiplier` | `1` | Cash per price point per unit |
| `currency` | `"USD"` | Currency of tick value and P&L |
| `calendar` | `None` | Optional calendar name, stored as metadata |
| `tick_tolerance` | `"1e-6"` | Fraction of one tick |
| `lot_tolerance` | `"1e-6"` | Fraction of one lot |
| `allow_negative_prices` | `False` | Permit prices below zero |

Only fixed increments are supported. Both `get_tick_size(price=None)`
and `tick_value(price=None)` accept a price for future tick tables.
Tick value equals tick size times multiplier. For linear instruments,
`pnl(start_price, end_price, quantity)` multiplies the price change by
the signed quantity and multiplier. Use negative quantities for shorts.
P&L uses the supplied prices and quantities without rounding to ticks
or lots. It excludes fees and currency conversion.

Zero is always a valid price. By default, `is_valid_price()` returns
`False` for negative prices and calculations reject them with `ValueError`
before applying any rounding or tolerance. Negative quantities remain
valid for short positions. Enable negative prices per instrument when
needed.

```python
oil = Instrument(tick_size="0.01", multiplier=1000, allow_negative_prices=True)
assert oil.price_to_ticks("-1.25") == -125
assert oil.pnl("-1.25", "0.25", quantity=1) == Decimal("1500")
```

## Rounding and validation

`round_price()` and `round_quantity()` default to `Rounding.NEAREST`.
The table shows results in units of ticks or lots. Halfway ties go to
the even increment count by default.

| Rounding mode | 1.5 | 2.5 | −1.5 | −2.5 |
| --- | ---: | ---: | ---: | ---: |
| `NEAREST` | 2 | 2 | −2 | −2 |
| `UP` | 2 | 3 | −1 | −2 |
| `DOWN` | 1 | 2 | −2 | −3 |
| `TOWARD_ZERO` | 1 | 2 | −1 | −2 |
| `AWAY_FROM_ZERO` | 2 | 3 | −2 | −3 |
| `HALF_AWAY_FROM_ZERO` | 2 | 3 | −2 | −3 |

Values within tolerance snap to the aligned value before directional
rounding. Tolerances include the boundary and must be at least zero and
less than half an increment. Set them to zero for exact validation.

`price_to_ticks()` returns an integer. By default it raises `ValueError`
for off-tick prices. Pass a rounding mode to allow conversion.

```python
assert es.is_valid_price("75.50000001")
assert es.round_price("75.50000001", rounding=Rounding.UP) == Decimal("75.50")
assert not es.is_valid_price("75.51")
assert es.price_to_ticks("75.51", rounding=Rounding.UP) == 303
assert es.price_to_ticks("75.51", rounding=Rounding.DOWN) == 302

equity = Instrument(tick_size="0.01", lot_size=None)
assert equity.is_valid_quantity("0.12345")
assert equity.round_quantity("0.12345") == Decimal("0.12345")
```

## Decimal output

Supply numbers as decimal strings, integers, floats, or `Decimal` values.
Float inputs are converted using `Decimal(str(value))`. Numeric fields
on the definition retain decimal precision. Calculation methods return
`Decimal` by default, except for integer counts and boolean checks.

Set `IONBUS_FINTECH_AS_DECIMAL=false` for float results. The first call
that needs the default reads and caches it, so you can set the variable
after import. Accepted values are true/false, yes/no, on/off, and 1/0,
ignoring case. Other values raise `ValueError`.

Explicit `as_decimal=True` or `False` bypasses the setting, including
its initialization. Conversion to float happens after calculation.
This setting leaves the fill allocator and rolled series unchanged.

```python
assert es.tick_value(as_decimal=False) == 12.5
assert es.tick_value(as_decimal=True) == Decimal("12.50")
```
