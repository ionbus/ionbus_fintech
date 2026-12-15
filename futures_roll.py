"""Build futures roll schedules and apply them to unadjusted bars."""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import duckdb
import numpy as np
import pandas as pd
from ionbus_parquet_cache import CacheRegistry, NonDatedParquetDataset


class RollBreakWarning(UserWarning):
    """The next due pair cannot be connected to the completed chain."""


@dataclass(frozen=True)
class RollRule:
    """Choose exactly one target rule for a contract chain."""

    days_before_expiry: int | None = None
    day_of_month: int | None = None
    lookback: int = 10

    def __post_init__(self) -> None:
        if type(self.lookback) is not int or self.lookback < 0:
            raise ValueError(
                "lookback must be a nonnegative number of business days"
            )
        if (self.days_before_expiry is None) == (self.day_of_month is None):
            raise ValueError("Specify exactly one roll rule")
        if self.days_before_expiry is not None:
            if (
                type(self.days_before_expiry) is not int
                or self.days_before_expiry < 0
            ):
                raise ValueError(
                    "days_before_expiry must be a nonnegative integer"
                )
        elif (
            type(self.day_of_month) is not int
            or not 1 <= self.day_of_month <= 31
        ):
            raise ValueError("day_of_month must be an integer from 1 to 31")

    def target(
        self,
        month: int,
        expiry: pd.Timestamp | pd.api.typing.NaTType,
        calendar: pd.offsets.CustomBusinessDay,
    ) -> pd.Timestamp | pd.api.typing.NaTType:
        """Return the target date before adjusting for nontrading days."""
        if self.day_of_month is not None:
            year, month_number = divmod(int(month), 100)
            return pd.Timestamp(year, month_number, self.day_of_month)
        if not isinstance(expiry, pd.Timestamp):
            return pd.NaT
        assert self.days_before_expiry is not None
        if self.days_before_expiry == 0:
            return expiry
        return expiry - self.days_before_expiry * calendar


_FIELDS = [
    "root",
    "series_number",
    "front_id",
    "back_id",
    "rule",
    "parameter",
    "lookback",
    "price_field",
    "expiry",
    "date_basis",
    "target_date",
    "roll_date",
    "front_price",
    "back_price",
    "delta",
    "factor",
]


def calculate_rolling_frame(
    daily_bars: pd.DataFrame,
    contracts: pd.DataFrame,
    roll_rule: RollRule,
    *,
    root: str,
    series_number: int = 1,
    existing: pd.DataFrame | None = None,
    price_field: str = "close",
    calendar: pd.offsets.CustomBusinessDay | None = None,
) -> pd.DataFrame:
    """Append completed rolls using the full eligible chain for one root.

    Supply daily history through the last complete session. For incremental
    runs include enough history for the first pending pair's backward search.
    The caller selects eligible months and supplies approved last_trade_date
    values. The day-of-month rule uses contract_month (YYYYMM).
    The nearest eligible contract sets the target for every series.
    Series N searches independently for prices on contracts N and N+1.
    """
    if type(series_number) is not int or series_number < 1:
        raise ValueError("series_number must be a positive integer")
    if calendar is None:
        calendar = pd.offsets.CustomBusinessDay()
    chain = contracts.loc[contracts.root == root].sort_values(
        "contract_month"
    )
    for key in ("contract_month", "contract_id"):
        if chain[key].isna().any() or not chain[key].is_unique:
            raise ValueError(f"Expected unique non-null {key} for {root}")
    # Offset the priced pair only. Keep the target calendar at the front.
    ids = chain.contract_id.iloc[series_number - 1 :].tolist()
    rule = (
        "days_before_expiry"
        if roll_rule.days_before_expiry is not None
        else "day_of_month"
    )
    parameter = getattr(roll_rule, rule)
    previous = (
        existing if existing is not None else pd.DataFrame(columns=_FIELDS)
    )
    n = len(previous)
    if n:
        # Frames saved before series numbering always represented series 1.
        if "series_number" not in previous:
            previous = previous.copy()
            previous.insert(1, "series_number", 1)
        if not previous.series_number.eq(series_number).fillna(False).all():
            raise ValueError("Saved schedule has a different series number")
        expected = {
            "root": root,
            "rule": rule,
            "parameter": parameter,
            "lookback": roll_rule.lookback,
            "price_field": price_field,
        }
        if any(
            not previous[k].eq(v).fillna(False).to_numpy().all()
            for k, v in expected.items()
        ):
            raise ValueError(
                "Saved schedule has a different root, rule or price field"
            )
        if (
            previous.front_id.tolist() != ids[:n]
            or previous.back_id.tolist() != ids[1 : n + 1]
        ):
            raise ValueError(
                "Saved rolls do not match the supplied contract chain"
            )
        dates = previous.roll_date
        if not dates.is_monotonic_increasing or not dates.is_unique:
            raise ValueError("Saved roll dates must be strictly increasing")
    if n + 1 >= len(ids):
        return previous

    bars = daily_bars.loc[
        daily_bars.root == root, ["date", "contract_id", price_field]
    ].copy()
    bars["date"] = pd.to_datetime(bars.date).dt.normalize()
    # Later contracts can have prices well before the front is due to roll.
    through = bars.date.max()
    if pd.isna(through):
        return previous
    bars = bars[bars.contract_id.isin(ids[n:])]
    prices = bars.pivot(
        index="date", columns="contract_id", values=price_field
    ).sort_index()
    last = pd.Timestamp(previous.roll_date.iloc[-1]) if n else None
    rows = []
    for i in range(n, len(ids) - 1):
        front, back = ids[i : i + 2]
        contract = chain.iloc[i]
        raw_expiry = contract.get("last_trade_date")
        expiry = pd.NaT if raw_expiry is None else pd.Timestamp(raw_expiry)
        target = roll_rule.target(contract.contract_month, expiry, calendar)
        if not isinstance(target, pd.Timestamp):
            warnings.warn(
                f"{contract.contract_id}: missing expiry, deferring roll",
                RollBreakWarning,
                stacklevel=2,
            )
            break
        due = calendar.rollback(target)
        if due > through:
            break
        # Missing bars still count toward the business-day search limit.
        sessions = pd.date_range(
            end=due, periods=roll_rule.lookback + 1, freq=calendar
        )
        pair = prices.reindex(index=sessions, columns=[front, back]).dropna()
        if last is not None:
            pair = pair.loc[pair.index > last]
        pair = pair[np.isfinite(pair).all(axis=1)]
        if pair.empty:
            warnings.warn(
                f"{front} to {back}: no common price after the previous roll "
                f"within {sessions[0]:%Y-%m-%d} through {due:%Y-%m-%d}",
                RollBreakWarning,
                stacklevel=2,
            )
            break
        last = pair.index[-1]
        f, b = map(float, pair.iloc[-1])
        rows.append(
            {
                "root": root,
                "series_number": series_number,
                "front_id": front,
                "back_id": back,
                "rule": rule,
                "parameter": parameter,
                "lookback": roll_rule.lookback,
                "price_field": price_field,
                "expiry": expiry,
                "date_basis": contract.get("date_basis"),
                "target_date": target,
                "roll_date": last,
                "front_price": f,
                "back_price": b,
                "delta": b - f,
                "factor": b / f if f else np.nan,
            }
        )
    if not rows:
        return previous
    new = pd.DataFrame(rows, columns=_FIELDS)
    return pd.concat([previous, new], ignore_index=True) if n else new


def update_rolling_frame(
    output: NonDatedParquetDataset,
    daily_bars: pd.DataFrame,
    contracts: pd.DataFrame,
    roll_rule: RollRule,
    *,
    root: str,
    series_number: int = 1,
    price_field: str = "close",
    calendar: pd.offsets.CustomBusinessDay | None = None,
) -> pd.DataFrame:
    """Publish a full local snapshot only when a single writer adds rolls."""
    output.refresh()
    saved = output.read_data() if output.current_suffix is not None else None
    frame = calculate_rolling_frame(
        daily_bars,
        contracts,
        roll_rule,
        root=root,
        series_number=series_number,
        existing=saved,
        price_field=price_field,
        calendar=calendar,
    )
    if len(frame) > (len(saved) if saved is not None else 0):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rolls.parquet"
            frame.to_parquet(path, index=False, engine="pyarrow")
            output.import_snapshot(path)
    return frame


def _select_schedule(
    rolls: pd.DataFrame, root: str, series_number: int, name: str | None
) -> pd.DataFrame:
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

    selected = selected.copy()
    selected["roll_date"] = pd.to_datetime(
        selected["roll_date"]
    ).dt.normalize()
    selected = selected.sort_values("roll_date").reset_index(drop=True)
    if selected[["roll_date", "front_id", "back_id"]].isna().any().any():
        raise ValueError("Roll dates and contract IDs must be present")
    if not selected.roll_date.is_unique:
        raise ValueError("Roll dates must be unique")
    ids = [*selected.front_id, selected.back_id.iloc[-1]]
    if ids[1:] != selected.back_id.tolist() or len(set(ids)) != len(ids):
        raise ValueError("Roll events must form a continuous contract chain")
    return selected


Adjustment = Literal["additive", "multiplicative", "none"]


def _holding_periods(
    schedule: pd.DataFrame, adjustment: Adjustment, first_period_months: int
) -> pd.DataFrame:
    """The outgoing contract owns its roll session through the close."""
    dates = schedule.roll_date
    first = dates.iloc[0] - pd.DateOffset(months=first_period_months)
    switches = (dates + pd.Timedelta(days=1)).tolist()
    periods = pd.DataFrame(
        {
            "contract_id": [schedule.front_id.iloc[0], *schedule.back_id],
            "start_inclusive": [first, *switches],
            "end_exclusive": [*switches, pd.NaT],
        }
    )
    # Each outgoing contract includes its own roll and all later rolls.
    if adjustment == "additive":
        deltas = schedule.delta.to_numpy(dtype=float)
        if not np.isfinite(deltas).all():
            raise ValueError("Additive rolls require finite deltas")
        periods["offset_value"] = np.r_[deltas[::-1].cumsum()[::-1], 0.0]
    elif adjustment == "multiplicative":
        factors = schedule.factor.to_numpy(dtype=float)
        if not np.isfinite(factors).all() or (factors <= 0).any():
            raise ValueError(
                "Multiplicative rolls require positive finite factors"
            )
        periods["offset_value"] = np.r_[factors[::-1].cumprod()[::-1], 1.0]
    else:
        periods["offset_value"] = 0.0
    return periods


def get_rolled_series(
    root: str,
    series_number: int = 1,
    name: str | None = None,
    *,
    adjustment: Adjustment = "additive",
    first_period_months: int | None = None,
    rolls: pd.DataFrame | None = None,
    bars: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Select a schedule and return its continuous bars in trading order.

    Omit name to pick the first schedule for this root and series number.
    Supply frames directly or register the futures cache with CacheRegistry.
    Bars need root, contract_id and exchange trading date (date). Intraday
    bars may also carry a timestamp. All supplied frames remain unchanged.
    Start one cycle before the first roll (three months for ES, one for CL).
    Keep the last incoming contract until its bars end or the next roll.
    """
    if type(series_number) is not int or not 1 <= series_number <= 10:
        raise ValueError("series_number must be an integer from 1 to 10")
    if adjustment not in ("none", "additive", "multiplicative"):
        raise ValueError(f"Unknown adjustment: {adjustment}")
    if root == "CL.Comdty" and adjustment == "multiplicative":
        raise ValueError("Use additive or unadjusted prices for CL.Comdty")

    daily = "futures.daily.choweric"
    if rolls is None:
        dataset = CacheRegistry.instance().get_dataset(
            "futures.reference.rolls"
        )
        if dataset is None:
            raise ValueError("Register a futures cache or supply rolls")
        dataset.refresh()
        rolls = dataset.read_data()
        provenance = dataset.read_provenance()
        daily = provenance.get("daily_dataset", daily)
    schedule = _select_schedule(rolls, root, series_number, name)
    if first_period_months is None:
        first_period_months = {"ES.Index": 3, "CL.Comdty": 1}.get(root)
    if type(first_period_months) is not int or first_period_months < 1:
        raise ValueError(
            "Supply a positive first_period_months for this root"
        )
    periods = _holding_periods(schedule, adjustment, first_period_months)
    if bars is None:
        source = CacheRegistry.instance().get_dataset(daily)
        if source is None:
            raise ValueError("Register a futures cache or supply bars")
        source.refresh()
        bars = source.read_data(filters=[("root", "=", root)])

    # Join only the keys so the original dtypes and timestamps survive.
    keys = bars.loc[:, ["root", "contract_id", "date"]].copy()
    keys["bar_index"] = np.arange(len(bars))
    keys["date"] = pd.to_datetime(keys["date"]).dt.normalize()
    with duckdb.connect() as db:
        db.register("bar_keys", keys)
        db.register("periods", periods)
        matches = db.execute(
            """
            SELECT b.bar_index, p.offset_value
            FROM bar_keys b JOIN periods p ON b.contract_id = p.contract_id
             AND b.date >= p.start_inclusive
             AND (p.end_exclusive IS NULL OR b.date < p.end_exclusive)
            WHERE b.root = ?
            ORDER BY b.date, b.bar_index
            """,
            [root],
        ).df()
    result = bars.iloc[matches.bar_index.to_numpy()].reset_index(drop=True)
    result["series_number"] = series_number
    result["name"] = schedule["name"].iloc[0] if "name" in schedule else None
    if adjustment != "none":
        offset = matches.offset_value
        for field in ("open", "high", "low", "close", "settle"):
            if field in result:
                prices = result[field]
                result[field] = (
                    prices + offset
                    if adjustment == "additive"
                    else prices * offset
                )
    if "timestamp" in result:
        result = result.sort_values(["date", "timestamp"], ignore_index=True)
    return result
