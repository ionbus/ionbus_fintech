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
from ionbus_utils.pandas_utils import frame_regex_column_reorder


def _normalize_roll_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Read legacy events and holdings without rewriting the snapshot."""
    for old, new in (
        ("contract_id", "cur_id"),
        ("front_id", "cur_id"),
        ("back_id", "next_id"),
        ("front_price", "cur_px"),
        ("back_price", "next_px"),
        ("anchor_id", "trigger_id"),
    ):
        if old not in frame:
            continue
        if new not in frame:
            frame = frame.rename(columns={old: new})
            continue
        # The open holding has a cur_id but no outgoing front_id.
        conflict = frame[old].notna() & ~frame[old].eq(frame[new]).fillna(
            False
        )
        if conflict.to_numpy().any():
            raise ValueError(f"Conflicting {old} and {new} values")
        frame = frame.drop(columns=old)
    return frame.drop(columns="price_field", errors="ignore")


def get_rolls() -> pd.DataFrame:
    """Read every stored schedule from the current IonBus snapshot."""
    dataset = CacheRegistry.instance().get_dataset("futures.reference.rolls")
    if dataset is None:
        raise ValueError("Register a futures cache or supply rolls")
    dataset.refresh()
    return _normalize_roll_columns(dataset.read_data())


def get_roll_info(
    root: str,
    series_number: int = 1,
    name: str | None = None,
    *,
    rolls: pd.DataFrame | None = None,
    anchor: Anchor | str | date = "end",
) -> pd.DataFrame:
    """Return holdings with inclusive start and end dates and adjustments.

    A missing end keeps the final contract open. Cumulative adjustments
    apply to the current holding, while delta and factor describe its roll
    into next_id.
    """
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

    schedule = _validate_schedule(selected)
    parsed = _parse_anchor(anchor)
    schedule["adjustment_anchor"] = str(parsed)
    pivot = _anchor_index(schedule, parsed)
    if "next_id" not in schedule:
        schedule["next_id"] = schedule.cur_id.shift(-1)
    for field, output in (
        ("delta", "cum_additive_factor"),
        ("factor", "cum_mult_factor"),
    ):
        values = np.full(len(schedule) - 1, np.nan)
        if field in schedule:
            values = (
                schedule[field]
                .iloc[:-1]
                .to_numpy(dtype=float, na_value=np.nan, copy=True)
            )
        # An unusable ratio must not prevent inspecting an additive roll.
        values[~np.isfinite(values)] = np.nan
        if field == "factor":
            values[values <= 0] = np.nan
        schedule[output] = _accumulate(
            values, pivot, multiplicative=field == "factor"
        )
    return frame_regex_column_reorder(
        schedule,
        "cur_id",
        "next_id",
        "start",
        "end",
        "cum_additive_factor",
        "cum_mult_factor",
        ignore_case=False,
        full_match=True,
        unmatched_at_end=True,
    )


def _validate_schedule(roll_info: pd.DataFrame) -> pd.DataFrame:
    """Check a single schedule without requiring generator metadata."""
    if roll_info.empty:
        raise ValueError("roll_info must contain at least one holding")
    roll_info = _normalize_roll_columns(roll_info)
    # Stored schedules may use the original explicit date names.
    aliases = {"start_inclusive": "start", "end_inclusive": "end"}
    for old, new in aliases.items():
        if old in roll_info and new in roll_info:
            raise ValueError(f"Supply only one of {old} and {new}")
    roll_info = roll_info.rename(columns=aliases)
    required = {"root", "cur_id", "start", "end"}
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
    for field in ("start", "end"):
        selected[field] = pd.to_datetime(selected[field]).dt.normalize()
    selected = selected.sort_values("start", ignore_index=True)
    starts, ends = selected.start, selected.end
    if starts.isna().any() or selected.cur_id.isna().any():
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
        for field in ("cur_px", "next_px")
        if field in schedule
    )
    detail = (
        f"{row.cur_id} to {schedule.cur_id.iloc[index + 1]} "
        f"on {row.end:%Y-%m-%d}, factor={values[index]}"
    )
    if prices:
        detail += f", {prices}"
    raise ValueError(f"{reason} ({detail})")


def _anchor_index(schedule: pd.DataFrame, anchor: Anchor | date) -> int:
    # The last holding has no outgoing transition.
    transitions = schedule.iloc[:-1]
    if isinstance(anchor, date):
        # Count transitions strictly before the date. This also maps
        # out-of-range dates to the first or last holding.
        return int(
            transitions.end.searchsorted(pd.Timestamp(anchor), side="left")
        )
    return 0 if anchor == Anchor.START else len(transitions)


def _accumulate(
    values: np.ndarray, pivot: int, *, multiplicative: bool
) -> np.ndarray:
    """Apply outgoing moves before the anchor and invert them after it."""
    before, after = values[:pivot][::-1], values[pivot:]
    if multiplicative:
        return np.r_[before.cumprod()[::-1], 1.0, 1.0 / after.cumprod()]
    return np.r_[before.cumsum()[::-1], 0.0, -after.cumsum()]


def _offsets(
    schedule: pd.DataFrame,
    adjustment: Adjustment,
    anchor: Anchor | date,
    extreme_factor: float,
    allow_extreme_factors: bool,
) -> np.ndarray:
    """Validate the selected method before applying it to prices."""
    transitions = schedule.iloc[:-1]
    pivot = _anchor_index(schedule, anchor)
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
        return _accumulate(deltas, pivot, multiplicative=False)
    elif adjustment == Adjustment.MULTIPLICATIVE:
        factors = _roll_factors(
            schedule, extreme_factor, allow_extreme_factors
        )
        return _accumulate(factors, pivot, multiplicative=True)
    return np.zeros(len(schedule))


def _roll_query(
    root: str, timestamp_column: str | None, contract_id_column: str
) -> str:
    """Quote the root as a literal and bar column names as identifiers."""
    root_literal = root.replace("'", "''")
    contract = contract_id_column.replace('"', '""')
    order_by = "b.date"
    if timestamp_column is not None:
        identifier = timestamp_column.replace('"', '""')
        order_by += f', b."{identifier}"'
    return f"""
        SELECT b.*, p.roll_offset
        FROM bars_to_roll b JOIN periods p ON b."{contract}" = p.cur_id
         AND b.date BETWEEN p."start"
                        AND COALESCE(p."end", DATE 'infinity')
        WHERE b.root = '{root_literal}'
        ORDER BY {order_by}
    """


def get_rolled_series(
    dataset: ds.Dataset,
    roll_info: pd.DataFrame,
    *,
    adjustment: Adjustment | str = Adjustment.ADDITIVE,
    anchor: Anchor | str | date | None = None,
    contract_id_column: str = "contract_id",
    timestamp_column: str | None = None,
    extreme_factor: float = 2.0,
    allow_extreme_factors: bool = False,
) -> pd.DataFrame:
    """Apply one holding schedule to daily or intraday bars in trading order.

    Pass a frame from get_roll_info or any compatible external generator.
    Bars need root, close, exchange trading date (date) and a contract ID.
    Join contract_id_column to cur_id and retain the input column name.
    Sort by date alone unless timestamp_column supplies a secondary key.
    Multiplicative factors must be positive and finite. Set
    allow_extreme_factors to bypass only the inclusive range
    [1 / extreme_factor, extreme_factor].
    Return the original bar prices with adjusted_close alongside close.
    Default to the schedule's adjustment_anchor, or end if absent.
    Anchor the full schedule to its first or last contract, or supply a
    date to keep that holding unchanged. Only roll_info sets the anchor,
    even when the dataset excludes the anchor date.
    Use the supplied inclusive dates and outgoing adjustments verbatim.
    """
    schedule = _validate_schedule(roll_info)
    root = schedule["root"].iloc[0]
    adjustment = Adjustment(adjustment)
    if anchor is None and "adjustment_anchor" in schedule:
        if schedule.adjustment_anchor.nunique(dropna=False) != 1:
            raise ValueError("Expected one adjustment_anchor per schedule")
        anchor = schedule.adjustment_anchor.iloc[0]
    anchor = _parse_anchor(Anchor.END if anchor is None else anchor)
    if contract_id_column not in dataset.schema.names:
        raise ValueError(f"Unknown contract ID column {contract_id_column!r}")
    if (
        timestamp_column is not None
        and timestamp_column not in dataset.schema.names
    ):
        raise ValueError(f"Unknown timestamp column {timestamp_column!r}")

    offsets = _offsets(
        schedule, adjustment, anchor, extreme_factor, allow_extreme_factors
    )
    periods = schedule[["cur_id", "start", "end"]].assign(roll_offset=offsets)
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
        query = db.sql(
            _roll_query(root, timestamp_column, contract_id_column)
        )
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
