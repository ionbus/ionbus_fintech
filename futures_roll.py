"""Build futures roll schedules and apply them to unadjusted bars."""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd
from ionbus_parquet_cache import NonDatedParquetDataset

if __package__:
    from .rolled_series import (
        Adjustment,
        Anchor,
        _normalize_roll_columns,
        get_roll_info,
        get_rolled_series,
        get_rolls,
    )
else:
    # Support the standalone notebook in a source checkout.
    from rolled_series import (
        Adjustment,
        Anchor,
        _normalize_roll_columns,
        get_roll_info,
        get_rolled_series,
        get_rolls,
    )

__all__ = [
    "Adjustment",
    "Anchor",
    "RollBreakWarning",
    "RollRule",
    "calculate_rolling_frame",
    "get_roll_info",
    "get_rolled_series",
    "get_rolls",
    "holding_periods_from_events",
    "update_rolling_frame",
]


class RollBreakWarning(UserWarning):
    """The next due pair cannot be connected to the completed chain."""


@dataclass(frozen=True)
class RollRule:
    """Identify one named schedule and choose its roll timing.

    days_before_expiry counts business days back from the last trade date.
    day_of_month uses the first eligible contract's named month. Values
    1–31 select a day in that month. Negative values count calendar days
    back from the first of that month. Zero raises ValueError.
    Specify exactly one timing rule.
    """

    root: str
    series_number: int
    name: str

    days_before_expiry: int | None = None
    day_of_month: int | None = None
    lookback: int = 10
    first_period_months: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.root, str) or not self.root.strip():
            raise ValueError("root must be a nonempty string")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name must be a nonempty string")
        if (
            type(self.series_number) is not int
            or not 1 <= self.series_number <= 10
        ):
            raise ValueError("series_number must be an integer from 1 to 10")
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
            or self.day_of_month == 0
            or self.day_of_month > 31
        ):
            raise ValueError(
                "day_of_month must be a negative integer or 1 to 31"
            )

    def target(
        self,
        month: int,
        expiry: pd.Timestamp | pd.api.typing.NaTType,
        calendar: pd.offsets.CustomBusinessDay,
    ) -> pd.Timestamp | pd.api.typing.NaTType:
        """Return the target date before adjusting for nontrading days."""
        if self.day_of_month is not None:
            year, month_number = divmod(int(month), 100)
            if self.day_of_month < 0:
                first = pd.Timestamp(year, month_number, 1)
                return first + pd.Timedelta(days=self.day_of_month)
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
    "name",
    "cur_id",
    "trigger_id",
    "next_id",
    "rule",
    "parameter",
    "lookback",
    "expiry",
    "date_basis",
    "target_date",
    "roll_date",
    "cur_px",
    "next_px",
    "delta",
    "factor",
]


def holding_periods_from_events(
    events: pd.DataFrame,
    first_period_months: int | None = None,
    *,
    first_start: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """Convert one chronological event chain into explicit holdings."""
    events = _normalize_roll_columns(events)
    if events.empty:
        dates = pd.Series(index=events.index, dtype="datetime64[ns]")
        return events.assign(
            cur_id=None, start_inclusive=dates, end_inclusive=dates
        )
    dates = pd.to_datetime(events.roll_date).dt.normalize()
    if (
        dates.isna().any()
        or not dates.is_monotonic_increasing
        or not dates.is_unique
        or events.cur_id.iloc[1:].tolist()
        != events.next_id.iloc[:-1].tolist()
        or len(events[["root", "series_number", "name"]].drop_duplicates())
        != 1
    ):
        raise ValueError("Expected one chronological roll chain")
    if first_start is None:
        months = first_period_months
        if months is None:
            months = {"ES.Index": 3, "CL.Comdty": 1}.get(events.root.iloc[0])
        if type(months) is not int or months < 1:
            raise ValueError(
                "Supply a positive first_period_months for this root"
            )
        first_start = dates.iloc[0] - pd.DateOffset(months=months)
    if first_start > dates.iloc[0]:
        raise ValueError("First holding starts after its end")
    # Copy the identity and rule metadata, leaving outgoing fields null.
    identity = [
        "root",
        "series_number",
        "name",
        "rule",
        "parameter",
        "lookback",
    ]
    current = events.iloc[[-1]][events.columns.intersection(identity)].assign(
        cur_id=events.next_id.iloc[-1]
    )
    periods = pd.concat([events, current], ignore_index=True)
    periods.insert(
        4, "start_inclusive", [first_start, *(dates + pd.Timedelta(days=1))]
    )
    periods.insert(5, "end_inclusive", [*dates, pd.NaT])
    return periods


def calculate_rolling_frame(
    daily_bars: pd.DataFrame,
    contracts: pd.DataFrame,
    rule: RollRule,
    *,
    existing: pd.DataFrame | None = None,
    contract_id_column: str = "contract_id",
    reference_id_column: str = "contract_id",
    price_field: str = "close",
    calendar: pd.offsets.CustomBusinessDay | None = None,
) -> pd.DataFrame:
    """Build one named holding schedule, retaining the open final contract.

    contract_id_column names the daily bar ID. reference_id_column names
    its counterpart in the contracts table.
    """
    first_start = None
    if existing is not None:
        existing = _normalize_roll_columns(existing)
    events = existing if existing is not None and not existing.empty else None
    if (
        existing is not None
        and not existing.empty
        and "start_inclusive" in existing
    ):
        if not set(_FIELDS).issubset(existing.columns):
            raise ValueError(
                "Refresh this schedule with its original generator"
            )
        if not pd.isna(existing.end_inclusive.iloc[-1]):
            raise ValueError("Expected an open final holding")
        if (
            len(existing) < 2
            or existing.cur_id.iloc[-1] != existing.next_id.iloc[-2]
        ):
            raise ValueError("Expected a matching open holding")
        first_start = existing.start_inclusive.iloc[-1]
        events = existing.iloc[:-1][_FIELDS]
    updated = _calculate_events(
        daily_bars,
        contracts,
        rule,
        existing=events,
        contract_id_column=contract_id_column,
        reference_id_column=reference_id_column,
        price_field=price_field,
        calendar=calendar,
    )
    if existing is not None and first_start is not None:
        completed = existing.iloc[:-1]
        if len(updated) == len(completed):
            return existing
        # Close only the previously open holding. Never re-estimate saved dates.
        tail = holding_periods_from_events(
            updated.iloc[len(completed) :], first_start=first_start
        )
        return pd.concat([completed, tail], ignore_index=True)
    return holding_periods_from_events(updated, rule.first_period_months)


def _calculate_events(
    daily_bars: pd.DataFrame,
    contracts: pd.DataFrame,
    rule: RollRule,
    *,
    existing: pd.DataFrame | None = None,
    contract_id_column: str = "contract_id",
    reference_id_column: str = "contract_id",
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
    root, series_number = rule.root, rule.series_number
    if calendar is None:
        calendar = pd.offsets.CustomBusinessDay()
    chain = contracts.loc[contracts.root == root].sort_values(
        "contract_month"
    )
    if reference_id_column not in chain:
        raise ValueError(
            f"Unknown reference ID column {reference_id_column!r}"
        )
    if contract_id_column not in daily_bars:
        raise ValueError(f"Unknown contract ID column {contract_id_column!r}")
    for key in ("contract_month", reference_id_column):
        if chain[key].isna().any() or not chain[key].is_unique:
            raise ValueError(f"Expected unique non-null {key} for {root}")
    # Offset the priced pair only. Keep the target calendar at the front.
    ids = chain[reference_id_column].iloc[series_number - 1 :].tolist()
    method = (
        "days_before_expiry"
        if rule.days_before_expiry is not None
        else "day_of_month"
    )
    parameter = getattr(rule, method)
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
        if "name" not in previous or "trigger_id" not in previous:
            previous = previous.copy()
            if "name" not in previous:
                previous.insert(2, "name", rule.name)
            if "trigger_id" not in previous:
                previous.insert(
                    4,
                    "trigger_id",
                    chain[reference_id_column].iloc[:n].tolist(),
                )
        expected = {
            "name": rule.name,
            "root": root,
            "rule": method,
            "parameter": parameter,
            "lookback": rule.lookback,
        }
        if any(
            not previous[k].eq(v).fillna(False).to_numpy().all()
            for k, v in expected.items()
        ):
            raise ValueError(
                "Saved schedule has a different root, name or rule"
            )
        if (
            previous.trigger_id.tolist()
            != chain[reference_id_column].iloc[:n].tolist()
            or previous.cur_id.tolist() != ids[:n]
            or previous.next_id.tolist() != ids[1 : n + 1]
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
        daily_bars.root == root, ["date", contract_id_column, price_field]
    ].copy()
    bars["date"] = pd.to_datetime(bars.date).dt.normalize()
    # Later contracts can have prices well before the front is due to roll.
    through = bars.date.max()
    if pd.isna(through):
        return previous
    bars = bars[bars[contract_id_column].isin(ids[n:])]
    prices = bars.pivot(
        index="date", columns=contract_id_column, values=price_field
    ).sort_index()
    last = pd.Timestamp(previous.roll_date.iloc[-1]) if n else None
    rows = []
    for i in range(n, len(ids) - 1):
        front, back = ids[i : i + 2]
        contract = chain.iloc[i]
        raw_expiry = contract.get("last_trade_date")
        expiry = pd.NaT if raw_expiry is None else pd.Timestamp(raw_expiry)
        target = rule.target(contract.contract_month, expiry, calendar)
        if not isinstance(target, pd.Timestamp):
            warnings.warn(
                f"{contract[reference_id_column]}: missing expiry, deferring roll",
                RollBreakWarning,
                stacklevel=2,
            )
            break
        due = calendar.rollback(target)
        if due > through:
            break
        # Missing bars still count toward the business-day search limit.
        sessions = pd.date_range(
            end=due, periods=rule.lookback + 1, freq=calendar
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
                "name": rule.name,
                "trigger_id": contract[reference_id_column],
                "cur_id": front,
                "next_id": back,
                "rule": method,
                "parameter": parameter,
                "lookback": rule.lookback,
                "expiry": expiry,
                "date_basis": contract.get("date_basis"),
                "target_date": target,
                "roll_date": last,
                "cur_px": f,
                "next_px": b,
                "delta": b - f,
                "factor": b / f if f else np.nan,
            }
        )
    if not rows:
        return previous
    new = pd.DataFrame(rows, columns=_FIELDS).astype({"date_basis": "str"})
    return pd.concat([previous, new], ignore_index=True) if n else new


def update_rolling_frame(
    output: NonDatedParquetDataset,
    daily_bars: pd.DataFrame,
    contracts: pd.DataFrame,
    rule: RollRule,
    *,
    contract_id_column: str = "contract_id",
    reference_id_column: str = "contract_id",
    price_field: str = "close",
    calendar: pd.offsets.CustomBusinessDay | None = None,
) -> pd.DataFrame:
    """Return one schedule and append new events to the shared snapshot."""
    output.refresh()
    saved = (
        output.read_data().reset_index(drop=True)
        if output.current_suffix is not None
        else None
    )
    previous = None
    if saved is not None:
        saved = _normalize_roll_columns(saved)
        if "start_inclusive" not in saved:
            raise ValueError(
                "Convert the event snapshot to holding periods first"
            )
        previous = saved.loc[
            (saved.root == rule.root)
            & (saved.series_number == rule.series_number)
            & (saved["name"] == rule.name)
        ]
    frame = calculate_rolling_frame(
        daily_bars,
        contracts,
        rule,
        existing=(
            previous.reset_index(drop=True) if previous is not None else None
        ),
        contract_id_column=contract_id_column,
        reference_id_column=reference_id_column,
        price_field=price_field,
        calendar=calendar,
    )
    count = len(previous) if previous is not None else 0
    if len(frame) > count:
        snapshot = frame
        if saved is not None and previous is not None:
            # Replace the open row in place so default schedule order is stable.
            pos = int(previous.index[-1]) if count else len(saved)
            snapshot = pd.concat(
                [
                    saved.iloc[:pos],
                    frame.iloc[max(count - 1, 0) :],
                    saved.iloc[pos + 1 :],
                ],
                ignore_index=True,
            )
        # The previous snapshot's dates and timing rule may no longer apply.
        provenance = {}
        if saved is not None:
            provenance["previous_snapshot"] = output.current_suffix
            daily = output.read_provenance().get("daily_dataset")
            if daily:
                provenance["daily_dataset"] = daily
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rolls.parquet"
            snapshot.to_parquet(path, index=False, engine="pyarrow")
            output.import_snapshot(path, provenance=provenance)
    return frame
