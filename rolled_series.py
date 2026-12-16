"""Apply stored futures holding periods independently of their generator."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

import duckdb
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
from ionbus_parquet_cache import CacheRegistry


def get_rolls() -> pd.DataFrame:
    """Read every stored schedule from the current IonBus snapshot."""
    dataset = CacheRegistry.instance().get_dataset("futures.reference.rolls")
    if dataset is None:
        raise ValueError("Register a futures cache or supply rolls")
    dataset.refresh()
    return dataset.read_data()


def get_roll_info(
    root: str,
    series_number: int = 1,
    name: str | None = None,
    *,
    rolls: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Select one schedule from the cache or an already loaded collection."""
    if type(series_number) is not int or not 1 <= series_number <= 10:
        raise ValueError("series_number must be an integer from 1 to 10")
    if rolls is None:
        rolls = get_rolls()
    selected = rolls.loc[
        (rolls["root"] == root) & (rolls["series_number"] == series_number)
    ]
    if name is None and "name" in selected and not selected.empty:
        name = selected["name"].iloc[0]
    if name is not None:
        if "name" not in selected:
            raise ValueError("The supplied rolling frame has no names")
        selected = selected.loc[selected["name"] == name]
    if selected.empty:
        raise ValueError(
            f"No roll schedule for {root} {series_number}, {name=}"
        )

    return selected.reset_index(drop=True)


def _validate_schedule(roll_info: pd.DataFrame) -> pd.DataFrame:
    """Check a single schedule without requiring generator metadata."""
    if roll_info.empty:
        raise ValueError("roll_info must contain at least one holding")
    required = {"root", "contract_id", "start_inclusive", "end_inclusive"}
    if missing := required.difference(roll_info.columns):
        raise ValueError(f"Missing holding period columns: {sorted(missing)}")
    for field in ("root", "series_number", "name"):
        if (
            field in roll_info
            and len(roll_info[field].drop_duplicates()) != 1
        ):
            raise ValueError(
                f"Expected one schedule, found multiple {field} values"
            )
    root = roll_info["root"].iloc[0]
    if not isinstance(root, str) or not root.strip():
        raise ValueError("Expected a nonempty root")
    selected = roll_info.copy()
    for field in ("start_inclusive", "end_inclusive"):
        selected[field] = pd.to_datetime(selected[field]).dt.normalize()
    selected = selected.sort_values("start_inclusive", ignore_index=True)
    starts, ends = selected.start_inclusive, selected.end_inclusive
    if starts.isna().any() or selected.contract_id.isna().any():
        raise ValueError(
            "Holding periods require start dates and contract IDs"
        )
    next_starts = starts.shift(-1).iloc[:-1]
    if (ends < starts).any() or not (
        ends.iloc[:-1] + pd.Timedelta(days=1) == next_starts
    ).all():
        raise ValueError(
            "Holding periods must be continuous and non-overlapping"
        )
    return selected


class Adjustment(StrEnum):
    ADDITIVE = "additive"
    MULTIPLICATIVE = "multiplicative"
    NONE = "none"


class Anchor(StrEnum):
    START = "start"
    END = "end"


def _parse_anchor(value: Anchor | str | date) -> Anchor | date:
    if isinstance(value, date) and not pd.isna(value):
        return value.date() if isinstance(value, datetime) else value
    if isinstance(value, str):
        if value in (Anchor.START, Anchor.END):
            return Anchor(value)
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                "Expected start, end or an ISO anchor date"
            ) from exc
    raise ValueError("Expected start, end or an anchor date")


def _roll_factors(
    schedule: pd.DataFrame,
    extreme_factor: float,
    allow_extreme_factors: bool,
) -> np.ndarray:
    """Check each outgoing ratio before accumulating adjustments."""
    if isinstance(extreme_factor, bool) or not 1 <= extreme_factor < np.inf:
        raise ValueError("extreme_factor must be finite and at least 1")
    low, high = 1 / extreme_factor, extreme_factor
    if "factor" not in schedule:
        raise ValueError("Multiplicative rolls require a factor column")
    values = schedule.factor.iloc[:-1].to_numpy(dtype=float, na_value=np.nan)
    invalid = ~np.isfinite(values) | (values <= 0)
    outside = (values < low) | (values > high)
    if invalid.any():
        index = int(np.flatnonzero(invalid)[0])
        reason = "Multiplicative rolls require positive finite factors"
    elif outside.any() and not allow_extreme_factors:
        index = int(np.flatnonzero(outside)[0])
        reason = (
            f"Factor outside [{low}, {high}]. Check prices before setting "
            "allow_extreme_factors=True"
        )
    else:
        return values
    row = schedule.iloc[index]
    prices = ", ".join(
        f"{field}={row[field]}"
        for field in ("front_price", "back_price")
        if field in schedule
    )
    detail = (
        f"{row.contract_id} to {schedule.contract_id.iloc[index + 1]} "
        f"on {row.end_inclusive:%Y-%m-%d}, factor={values[index]}"
    )
    if prices:
        detail += f", {prices}"
    raise ValueError(f"{reason} ({detail})")


def _offsets(
    schedule: pd.DataFrame,
    adjustment: Adjustment,
    anchor: Anchor | date,
    extreme_factor: float,
    allow_extreme_factors: bool,
) -> np.ndarray:
    """Keep the anchor contract unchanged and adjust in both directions."""
    # The last holding has no outgoing transition.
    transitions = schedule.iloc[:-1]
    if isinstance(anchor, date):
        # Count transitions strictly before the date. This also maps
        # out-of-range dates to the first or last holding.
        pivot = int(
            transitions.end_inclusive.searchsorted(
                pd.Timestamp(anchor), side="left"
            )
        )
    else:
        pivot = 0 if anchor == Anchor.START else len(transitions)
    if transitions.empty:
        return np.array(
            [1.0 if adjustment == Adjustment.MULTIPLICATIVE else 0.0]
        )
    if adjustment == Adjustment.ADDITIVE:
        if "delta" not in schedule:
            raise ValueError("Additive rolls require a delta column")
        deltas = transitions.delta.to_numpy(dtype=float)
        if not np.isfinite(deltas).all():
            raise ValueError("Additive rolls require finite deltas")
        return np.r_[
            deltas[:pivot][::-1].cumsum()[::-1],
            0.0,
            -deltas[pivot:].cumsum(),
        ]
    elif adjustment == Adjustment.MULTIPLICATIVE:
        factors = _roll_factors(
            schedule, extreme_factor, allow_extreme_factors
        )
        return np.r_[
            factors[:pivot][::-1].cumprod()[::-1],
            1.0,
            1.0 / factors[pivot:].cumprod(),
        ]
    return np.zeros(len(schedule))


def _roll_query(root: str, timestamp_column: str | None) -> str:
    """Quote the root as a literal and the sort column as an identifier."""
    root_literal = root.replace("'", "''")
    order_by = "b.date"
    if timestamp_column is not None:
        identifier = timestamp_column.replace('"', '""')
        order_by += f', b."{identifier}"'
    return f"""
        SELECT b.*, p.roll_offset
        FROM bars_to_roll b JOIN periods p ON b.contract_id = p.contract_id
         AND b.date BETWEEN p.start_inclusive
                        AND COALESCE(p.end_inclusive, DATE 'infinity')
        WHERE b.root = '{root_literal}'
        ORDER BY {order_by}
    """


def get_rolled_series(
    dataset: ds.Dataset,
    roll_info: pd.DataFrame,
    *,
    adjustment: Adjustment | str = Adjustment.ADDITIVE,
    anchor: Anchor | str | date = Anchor.END,
    timestamp_column: str | None = None,
    extreme_factor: float = 2.0,
    allow_extreme_factors: bool = False,
) -> pd.DataFrame:
    """Apply one holding schedule to daily or intraday bars in trading order.

    Pass a frame from get_roll_info or any compatible external generator.
    Bars need root, contract_id, close and exchange trading date (date).
    Sort by date alone unless timestamp_column supplies a secondary key.
    Multiplicative factors must be positive and finite. Set
    allow_extreme_factors to bypass only the inclusive range
    [1 / extreme_factor, extreme_factor].
    Return the original bar prices with adjusted_close alongside close.
    Anchor the full schedule to its first or last contract, or supply a
    date to keep that holding unchanged. Only roll_info sets the anchor,
    even when the dataset excludes the anchor date.
    Use the supplied inclusive dates and outgoing adjustments verbatim.
    """
    schedule = _validate_schedule(roll_info)
    root = schedule["root"].iloc[0]
    adjustment = Adjustment(adjustment)
    anchor = _parse_anchor(anchor)
    if (
        timestamp_column is not None
        and timestamp_column not in dataset.schema.names
    ):
        raise ValueError(f"Unknown timestamp column {timestamp_column!r}")

    offsets = _offsets(
        schedule, adjustment, anchor, extreme_factor, allow_extreme_factors
    )
    periods = schedule[
        ["contract_id", "start_inclusive", "end_inclusive"]
    ].assign(roll_offset=offsets)
    # Filter twice deliberately. Arrow prunes files before DuckDB scans.
    # DuckDB 1.0.0 pushed down root equality but missed a two-root IN
    # filter. 1.4.3 pushed down both. The first fixed version is unknown.
    # Keep WHERE so DuckDB can also apply the predicate independently.
    scan = dataset.filter(ds.field("root") == root)
    with duckdb.connect() as db:
        db.register("bars_to_roll", scan)
        # Older DuckDB releases cannot scan pandas 3 string columns directly.
        db.register(
            "periods", pa.Table.from_pandas(periods, preserve_index=False)
        )
        query = db.sql(_roll_query(root, timestamp_column))
        result = query.to_arrow_table().to_pandas()
    offset = result.pop("roll_offset")
    for field in ("series_number", "name"):
        result[field] = schedule[field].iloc[0] if field in schedule else None
    if adjustment == Adjustment.ADDITIVE:
        result["adjusted_close"] = result["close"] + offset
    elif adjustment == Adjustment.MULTIPLICATIVE:
        result["adjusted_close"] = result["close"] * offset
    else:
        result["adjusted_close"] = result["close"]
    return result
