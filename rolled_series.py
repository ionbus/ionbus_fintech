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


def _offsets(
    schedule: pd.DataFrame,
    adjustment: Adjustment,
    anchor: Anchor | date,
    bar_dates: pd.Series,
) -> np.ndarray:
    """Keep the anchor contract unchanged and adjust in both directions."""
    # The last holding has no outgoing transition.
    schedule = schedule.iloc[:-1]
    if isinstance(anchor, date) and not bar_dates.empty:
        endpoints = bar_dates.take([0, -1])
        first, last = pd.to_datetime(endpoints).dt.date.tolist()
        if anchor < first:
            anchor = Anchor.START
        elif anchor > last:
            anchor = Anchor.END
    if isinstance(anchor, date):
        # A roll at today's close still belongs to the outgoing contract.
        pivot = int(
            schedule.end_inclusive.searchsorted(
                pd.Timestamp(anchor), side="left"
            )
        )
    else:
        pivot = 0 if anchor == Anchor.START else len(schedule)
    if schedule.empty:
        return np.array(
            [1.0 if adjustment == Adjustment.MULTIPLICATIVE else 0.0]
        )
    if adjustment == Adjustment.ADDITIVE:
        if "delta" not in schedule:
            raise ValueError("Additive rolls require a delta column")
        deltas = schedule.delta.to_numpy(dtype=float)
        if not np.isfinite(deltas).all():
            raise ValueError("Additive rolls require finite deltas")
        return np.r_[
            deltas[:pivot][::-1].cumsum()[::-1],
            0.0,
            -deltas[pivot:].cumsum(),
        ]
    elif adjustment == Adjustment.MULTIPLICATIVE:
        if "factor" not in schedule:
            raise ValueError("Multiplicative rolls require a factor column")
        factors = schedule.factor.to_numpy(dtype=float)
        if not np.isfinite(factors).all() or (factors <= 0).any():
            raise ValueError(
                "Multiplicative rolls require positive finite factors"
            )
        return np.r_[
            factors[:pivot][::-1].cumprod()[::-1],
            1.0,
            1.0 / factors[pivot:].cumprod(),
        ]
    return np.zeros(len(schedule) + 1)


def get_rolled_series(
    dataset: ds.Dataset,
    roll_info: pd.DataFrame,
    *,
    adjustment: Adjustment | str = Adjustment.ADDITIVE,
    anchor: Anchor | str | date = Anchor.END,
) -> pd.DataFrame:
    """Apply one holding schedule to daily or intraday bars in trading order.

    Pass a frame from get_roll_info or any compatible external generator.
    Bars need root, contract_id and exchange trading date (date). Intraday
    bars may also carry a timestamp. All supplied frames remain unchanged.
    Return the original bar prices with adjusted_close alongside close.
    Anchor the full schedule to its first or last contract, or supply a
    date to keep that holding unchanged. Dates outside the returned bars
    use the corresponding schedule endpoint.
    Use the supplied inclusive dates and outgoing adjustments verbatim.
    """
    schedule = _validate_schedule(roll_info)
    root = schedule["root"].iloc[0]
    adjustment = Adjustment(adjustment)
    anchor = _parse_anchor(anchor)
    if root == "CL.Comdty" and adjustment == Adjustment.MULTIPLICATIVE:
        raise ValueError("Use additive or unadjusted prices for CL.Comdty")

    periods = schedule[
        ["contract_id", "start_inclusive", "end_inclusive"]
    ].assign(period_index=np.arange(len(schedule)))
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
            """
            SELECT b.*, p.period_index
            FROM bars_to_roll b JOIN periods p ON b.contract_id = p.contract_id
             AND b.date BETWEEN p.start_inclusive
                            AND COALESCE(p.end_inclusive, DATE 'infinity')
            WHERE b.root = ?
            ORDER BY b.date
            """,
            params=[root],
        )
        result = query.to_arrow_table().to_pandas()
    offsets = _offsets(schedule, adjustment, anchor, result["date"])
    offset = offsets[result.pop("period_index").to_numpy()]
    for field in ("series_number", "name"):
        result[field] = schedule[field].iloc[0] if field in schedule else None
    if adjustment == Adjustment.ADDITIVE:
        result["adjusted_close"] = result["close"] + offset
    elif adjustment == Adjustment.MULTIPLICATIVE:
        result["adjusted_close"] = result["close"] * offset
    else:
        result["adjusted_close"] = result["close"]
    if "timestamp" in result:
        result = result.sort_values(["date", "timestamp"], ignore_index=True)
    return result
