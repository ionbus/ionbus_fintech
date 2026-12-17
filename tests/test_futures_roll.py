from __future__ import annotations

import time
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
from ionbus_parquet_cache import NonDatedParquetDataset

from ionbus_fintech import (
    Adjustment,
    Anchor,
    RollBreakWarning,
    RollRule,
    calculate_rolling_frame,
    get_roll_info,
    get_rolled_series,
    holding_periods_from_events,
    update_rolling_frame,
)


def bars(*rows: tuple[str, str, float]) -> pd.DataFrame:
    return pd.DataFrame(
        rows, columns=["date", "contract_id", "close"]
    ).assign(root="ES.Index")


class RollTests(unittest.TestCase):
    def setUp(self) -> None:
        self.chain = pd.DataFrame(
            {
                "root": "ES.Index",
                "contract_id": ["H", "M", "U"],
                "contract_month": [202503, 202506, 202509],
                "last_trade_date": ["2025-03-21", "2025-06-20", "2025-09-19"],
            }
        )
        self.rule = RollRule("ES.Index", 1, "Charles 1", days_before_expiry=5)

    def calc(
        self,
        data: pd.DataFrame,
        rule: RollRule | None = None,
        *,
        existing: pd.DataFrame | None = None,
        calendar: pd.offsets.CustomBusinessDay | None = None,
    ) -> pd.DataFrame:
        return calculate_rolling_frame(
            data,
            self.chain,
            rule or self.rule,
            existing=existing,
            calendar=calendar,
        )

    def test_series_identity_and_legacy_frames(self) -> None:
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        first = self.calc(data)
        self.assertEqual(first.series_number.tolist(), [1, 1])
        self.assertEqual(first["name"].tolist(), ["Charles 1"] * 2)
        self.assertEqual(first.trigger_id.dropna().tolist(), ["H"])
        with self.assertRaisesRegex(ValueError, "name"):
            self.calc(data, replace(self.rule, name="Bob2"), existing=first)
        legacy = (
            first.iloc[:-1]
            .rename(columns={"cur_id": "front_id"})
            .drop(
                columns=[
                    "series_number",
                    "name",
                    "trigger_id",
                    "start_inclusive",
                    "end_inclusive",
                ]
            )
        )
        pd.testing.assert_frame_equal(self.calc(data, existing=legacy), first)
        for saved in (first, legacy):
            with self.assertRaisesRegex(ValueError, "different series"):
                self.calc(
                    data, replace(self.rule, series_number=2), existing=saved
                )
        for invalid in (0, -1, True, 11):
            with self.assertRaisesRegex(ValueError, "series_number"):
                replace(self.rule, series_number=invalid)
        self.assertTrue(
            self.calc(data, replace(self.rule, series_number=10)).empty
        )

    def test_resume_legacy_holdings_with_renamed_price_column(self) -> None:
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        first = self.calc(data)
        legacy = first.rename(
            columns={
                "trigger_id": "anchor_id",
                "cur_id": "contract_id",
                "next_id": "back_id",
                "cur_px": "front_price",
                "next_px": "back_price",
            }
        ).assign(front_id=["H", None], price_field="close")
        later = bars(("2025-06-13", "M", 4), ("2025-06-13", "U", 7))
        updated = calculate_rolling_frame(
            later.rename(columns={"close": "last"}),
            self.chain,
            self.rule,
            existing=legacy,
            price_field="last",
        )
        pd.testing.assert_frame_equal(
            updated, self.calc(pd.concat([data, later]))
        )
        self.assertTrue(
            {"price_field", "anchor_id", "front_id"}.isdisjoint(updated)
        )
        with self.assertRaisesRegex(ValueError, "Conflicting front_id"):
            self.calc(data, existing=legacy.assign(front_id=["M", None]))

    def test_ranked_pairs_search_independently(self) -> None:
        months = pd.date_range("2025-03-01", periods=12, freq="MS")
        chain = pd.DataFrame(
            {
                "root": "CL.Comdty",
                "contract_id": [f"C{i}" for i in range(1, 13)],
                "contract_month": months.strftime("%Y%m").astype(int),
                "last_trade_date": months + pd.Timedelta(days=20),
            }
        )
        data = bars(
            ("2025-03-14", "C1", 51),
            ("2025-03-14", "C2", 52),
            ("2025-03-14", "C10", 59),
            ("2025-03-13", "C10", 60),
            ("2025-03-13", "C11", 63),
            ("2025-04-14", "C11", 70),
            ("2025-04-14", "C12", 74),
        ).assign(root="CL.Comdty")

        def compute(
            daily: pd.DataFrame,
            rank: int,
            existing: pd.DataFrame | None = None,
        ) -> pd.DataFrame:
            return calculate_rolling_frame(
                daily,
                chain,
                replace(self.rule, root="CL.Comdty", series_number=rank),
                existing=existing,
            )

        march = data.iloc[:5]
        first = compute(march, 1)
        tenth = compute(march, 10)
        self.assertEqual(first.roll_date.iloc[0], pd.Timestamp("2025-03-14"))
        self.assertEqual(tenth.target_date.iloc[0], first.target_date.iloc[0])
        self.assertEqual(tenth.roll_date.iloc[0], pd.Timestamp("2025-03-13"))
        self.assertEqual(tenth.trigger_id.iloc[:-1].tolist(), ["C1"])
        self.assertEqual(tenth.factor.iloc[0], 63 / 60)
        self.assertEqual(tenth.cur_px.iloc[0], 60)
        self.assertEqual(tenth.next_px.iloc[0], 63)
        with self.assertWarnsRegex(RollBreakWarning, "C10 to C11"):
            self.assertTrue(compute(march.iloc[:3], 10).empty)
        pd.testing.assert_frame_equal(compute(march.iloc[:3], 1), first)
        full = compute(data, 10, tenth)
        self.assertEqual(full.cur_id.iloc[:-1].tolist(), ["C10", "C11"])
        self.assertEqual(full.next_id.iloc[:-1].tolist(), ["C11", "C12"])
        self.assertEqual(full.delta.iloc[:-1].tolist(), [3, 4])
        pd.testing.assert_frame_equal(full, compute(data, 10))

    def test_window_counts_sessions_even_when_bars_missing(self) -> None:
        data = bars(
            ("2025-02-27", "H", 1),
            ("2025-02-27", "M", 2),
            ("2025-02-28", "H", 4),
            ("2025-02-28", "M", 6),
            ("2025-03-14", "H", 5),
        )
        row = self.calc(data).iloc[0]
        self.assertEqual(row.target_date, pd.Timestamp("2025-03-14"))
        self.assertEqual(row.roll_date, pd.Timestamp("2025-02-28"))
        self.assertEqual((row.delta, row.factor), (2, 1.5))
        with self.assertWarns(RollBreakWarning):
            self.assertTrue(self.calc(data.drop(index=3)).empty)
        with self.assertWarns(RollBreakWarning):
            self.assertTrue(
                self.calc(data, replace(self.rule, lookback=9)).empty
            )

    def test_missing_expiry_only_blocks_expiry_rule(self) -> None:
        self.chain = self.chain.drop(columns="last_trade_date")
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        with self.assertWarnsRegex(RollBreakWarning, "H: missing expiry"):
            self.assertTrue(self.calc(data).empty)
        rolls = self.calc(
            data, RollRule("ES.Index", 1, "Charles 1", day_of_month=14)
        )
        self.assertEqual(rolls.delta.iloc[:-1].tolist(), [1])
        self.assertTrue(pd.isna(rolls.expiry.iloc[0]))

    def test_contract_month_offsets(self) -> None:
        calendar = pd.offsets.CustomBusinessDay()
        for month, day, expected in [
            (202506, -12, "2025-05-20"),
            (202506, 1, "2025-06-01"),
            (202501, -1, "2024-12-31"),
            (202403, -1, "2024-02-29"),
        ]:
            rule = RollRule("ES.Index", 1, "Test", day_of_month=day)
            self.assertEqual(
                rule.target(month, pd.NaT, calendar), pd.Timestamp(expected)
            )
        for invalid in (0, 32, True):
            with self.assertRaisesRegex(ValueError, "day_of_month"):
                RollRule("ES.Index", 1, "Test", day_of_month=invalid)

    def test_negative_day_weekend(self) -> None:
        rule = RollRule("ES.Index", 1, "Test", day_of_month=-1)
        data = bars(("2025-05-30", "M", 2), ("2025-05-30", "U", 3))
        frame = calculate_rolling_frame(data, self.chain.iloc[1:], rule)
        self.assertEqual(
            frame.target_date.iloc[0], pd.Timestamp("2025-05-31")
        )
        self.assertEqual(frame.roll_date.iloc[0], pd.Timestamp("2025-05-30"))
        self.assertEqual(frame.parameter.iloc[0], -1)

    def test_holiday_and_zero(self) -> None:
        calendar = pd.offsets.CustomBusinessDay(holidays=["2025-03-14"])
        data = bars(
            ("2025-03-13", "H", 0),
            ("2025-03-13", "M", -2),
            ("2025-03-14", "H", 5),
            ("2025-03-14", "M", 6),
        )
        row = self.calc(
            data,
            RollRule("ES.Index", 1, "Charles 1", day_of_month=15, lookback=0),
            calendar=calendar,
        ).iloc[0]
        self.assertEqual(row.roll_date, pd.Timestamp("2025-03-13"))
        self.assertEqual(row.delta, -2)
        self.assertTrue(pd.isna(row.factor))

    def test_wait_for_due_date_and_retry_break(self) -> None:
        early = bars(("2025-03-13", "H", 1), ("2025-03-13", "M", 2))
        self.assertTrue(self.calc(early).empty)
        data = bars(
            ("2025-03-14", "H", -4),
            ("2025-03-14", "M", 2),
            ("2025-06-13", "U", 5),
        )
        with self.assertWarns(RollBreakWarning):
            first = self.calc(data)
        self.assertEqual(first.factor.iloc[:-1].tolist(), [-0.5])
        complete = pd.concat([data, bars(("2025-06-13", "M", 4))])
        pd.testing.assert_frame_equal(
            self.calc(complete, existing=first), self.calc(complete)
        )

    def test_shared_snapshot(self) -> None:
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        first = self.calc(data)
        others = pd.concat(
            [
                first.assign(name="Bob2"),
                first.assign(series_number=2),
                first.assign(root="CL.Comdty"),
            ],
            ignore_index=True,
        )
        with TemporaryDirectory() as tmp:
            output = NonDatedParquetDataset(cache_dir=tmp, name="test.rolls")
            path = Path(tmp) / "seed.parquet"
            legacy = others.rename(
                columns={
                    "trigger_id": "anchor_id",
                    "cur_id": "contract_id",
                    "next_id": "back_id",
                    "cur_px": "front_price",
                    "next_px": "back_price",
                }
            ).assign(
                front_id=others.cur_id.where(others.next_id.notna()),
                price_field="close",
            )
            legacy.to_parquet(path, index=False)
            output.import_snapshot(
                path, provenance={"daily_dataset": "test.daily"}
            )
            time.sleep(1.05)
            result = update_rolling_frame(
                output,
                data.rename(columns={"contract_id": "ticker"}),
                self.chain.rename(columns={"contract_id": "symbol"}),
                self.rule,
                contract_id_column="ticker",
                reference_id_column="symbol",
            )
            pd.testing.assert_frame_equal(result, first)
            expected = pd.concat([others, first], ignore_index=True)
            pd.testing.assert_frame_equal(output.read_data(), expected)
            self.assertEqual(
                output.read_provenance()["daily_dataset"], "test.daily"
            )
            pd.testing.assert_frame_equal(
                update_rolling_frame(output, data, self.chain, self.rule),
                first,
            )

    def test_snapshot_refresh(self) -> None:
        with TemporaryDirectory() as tmp:

            def update(
                data: pd.DataFrame, chain: pd.DataFrame
            ) -> tuple[NonDatedParquetDataset, pd.DataFrame]:
                output = NonDatedParquetDataset(
                    cache_dir=tmp, name="test.rolls"
                )
                frame = update_rolling_frame(output, data, chain, self.rule)
                return output, frame

            data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
            output, first = update(data, self.chain.iloc[:2])
            suffix = output.current_suffix
            self.assertIsNotNone(suffix)
            output, unchanged = update(data, self.chain)
            self.assertEqual(output.current_suffix, suffix)
            pd.testing.assert_frame_equal(first, unchanged)
            with self.assertRaises(ValueError):
                self.calc(
                    data,
                    RollRule("ES.Index", 1, "Charles 1", day_of_month=10),
                    existing=first,
                )
            # IonBus snapshot suffixes have one-second resolution.
            time.sleep(1.05)
            output, full = update(
                bars(("2025-06-13", "M", 4), ("2025-06-13", "U", 7)),
                self.chain,
            )
            self.assertNotEqual(output.current_suffix, suffix)
            self.assertEqual(full.delta.iloc[:-1].tolist(), [1, 3])
            pd.testing.assert_frame_equal(output.read_data(), full)


def dataset(frame: pd.DataFrame) -> ds.Dataset:
    frame = frame.assign(date=pd.to_datetime(frame.date).dt.date)
    return ds.dataset(pa.Table.from_pandas(frame, preserve_index=False))


class SeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rolls = pd.DataFrame(
            {
                "root": "ES.Index",
                "series_number": 1,
                "name": "Charles 1",
                "contract_id": list("HMUZ"),
                "start_inclusive": [
                    "2024-12-14",
                    "2025-03-15",
                    "2025-06-14",
                    "2025-09-13",
                ],
                "end_inclusive": [
                    "2025-03-14",
                    "2025-06-13",
                    "2025-09-12",
                    None,
                ],
                "delta": [100, 10, -2, None],
                "factor": [2, 1.25, 0.5, None],
            }
        )
        self.data = bars(
            ("2025-03-13", "H", 1),
            ("2025-03-14", "M", 2),
            ("2025-03-17", "M", 8),
            ("2025-06-13", "M", 40),
            ("2025-06-13", "U", 50),
            ("2025-06-16", "U", 51),
            ("2025-09-12", "U", 4),
            ("2025-09-15", "Z", 3),
            ("2025-12-01", "Z", 7),
        ).assign(volume=10, open_interest=20)

    def test_preserve_dataset_filter_and_select_root(self) -> None:
        other = self.data.assign(root="Other", close=99)
        source = dataset(pd.concat([self.data, other]))
        filtered = source.filter(ds.field("date") >= date(2025, 9, 15))
        result = get_rolled_series(filtered, self.rolls)
        self.assertEqual(result.close.tolist(), [3, 7])
        self.assertEqual(filtered.count_rows(), 4)

    def test_cumulative_prices_and_edges(self) -> None:
        cases: dict[Adjustment, list[float]] = {
            Adjustment.NONE: [1, 8, 40, 51, 4, 3, 7],
            Adjustment.ADDITIVE: [109, 16, 48, 49, 2, 3, 7],
            Adjustment.MULTIPLICATIVE: [1.25, 5, 25, 25.5, 2, 3, 7],
        }
        for method, expected in cases.items():
            result = get_rolled_series(
                dataset(self.data.iloc[::-1]),
                self.rolls.iloc[::-1],
                adjustment=method,
            )
            self.assertEqual(result.contract_id.tolist(), list("HMMUUZZ"))
            self.assertEqual(result.close.tolist(), cases[Adjustment.NONE])
            self.assertEqual(result.adjusted_close.tolist(), expected)
            self.assertTrue(result.volume.eq(10).all())
            self.assertTrue(result.open_interest.eq(20).all())

    def test_roll_info_layout(self) -> None:
        original = self.rolls.assign(
            front_id=list("HMUZ"),
            anchor_id=list("HMUZ"),
            price_field="close",
            back_id=["M", "U", "Z", None],
        )
        reordered = get_roll_info("ES.Index", rolls=original)
        self.assertEqual(
            reordered.columns[6:].tolist(),
            [
                "root",
                "series_number",
                "name",
                "delta",
                "factor",
                "trigger_id",
                "adjustment_anchor",
            ],
        )
        ids = ["cur_id", "trigger_id", "next_id"]
        original = original.rename(
            columns={
                "anchor_id": "trigger_id",
                "contract_id": "cur_id",
                "back_id": "next_id",
            }
        )
        pd.testing.assert_frame_equal(
            reordered.reindex(columns=ids), original.reindex(columns=ids)
        )
        info = get_roll_info("ES.Index", rolls=self.rolls.iloc[::-1])
        self.assertEqual(
            info.columns[:6].tolist(),
            [
                "cur_id",
                "next_id",
                "start",
                "end",
                "cum_additive_factor",
                "cum_mult_factor",
            ],
        )
        self.assertEqual(info.next_id.iloc[:-1].tolist(), list("MUZ"))
        self.assertTrue(pd.isna(info.next_id.iloc[-1]))
        self.assertEqual(info.end.iloc[0], pd.Timestamp("2025-03-14"))
        self.assertEqual(info.start.iloc[1], pd.Timestamp("2025-03-15"))
        self.assertTrue(pd.isna(info.end.iloc[-1]))
        self.assertNotIn("start_inclusive", info)
        self.assertNotIn("end_inclusive", info)
        pd.testing.assert_frame_equal(
            get_roll_info("ES.Index", rolls=info), info
        )

    def test_roll_info_cumulative_adjustments(self) -> None:
        for anchor, offsets, factors in [
            ("end", [108, 8, -2, 0], [1.25, 0.625, 0.5, 1]),
            ("start", [0, -100, -110, -108], [1, 0.5, 0.4, 0.8]),
            ("2025-06-13", [100, 0, -10, -8], [2, 1, 0.8, 1.6]),
        ]:
            info = get_roll_info(
                "ES.Index", rolls=self.rolls.iloc[::-1], anchor=anchor
            )
            self.assertEqual(info.cum_additive_factor.tolist(), offsets)
            self.assertEqual(info.cum_mult_factor.tolist(), factors)
            self.assertTrue(pd.isna(info.factor.iloc[-1]))
            self.assertTrue(pd.isna(info.delta.iloc[-1]))
            for method in ("additive", "multiplicative"):
                source = dataset(self.data)
                expected = get_rolled_series(
                    source, self.rolls, anchor=anchor, adjustment=method
                )
                actual = get_rolled_series(source, info, adjustment=method)
                pd.testing.assert_frame_equal(actual, expected)
        self.assertNotIn("cum_mult_factor", self.rolls)

    def test_explicit_anchor_overrides_schedule(self) -> None:
        info = get_roll_info("ES.Index", rolls=self.rolls, anchor="start")
        result = get_rolled_series(dataset(self.data), info, anchor="end")
        self.assertEqual(result.adjusted_close.iloc[-1], 7)
        self.assertEqual(info.cum_additive_factor.iloc[-1], -108)

    def test_invalid_ratio_does_not_block_additive_inspection(self) -> None:
        rolls = self.rolls.assign(factor=[2, -1, 0.5, None])
        info = get_roll_info("ES.Index", rolls=rolls)
        self.assertTrue(info.cum_mult_factor.iloc[:2].isna().all())
        self.assertEqual(info.cum_mult_factor.iloc[2:].tolist(), [0.5, 1])
        self.assertEqual(info.cum_additive_factor.tolist(), [108, 8, -2, 0])
        with self.assertRaisesRegex(ValueError, "positive finite"):
            get_rolled_series(
                dataset(self.data), info, adjustment="multiplicative"
            )

    def test_start_anchor(self) -> None:
        cases: dict[Adjustment, list[float]] = {
            Adjustment.ADDITIVE: [1.0, -92, -60, -59, -106, -105, -101],
            Adjustment.MULTIPLICATIVE: [1, 4, 20, 20.4, 1.6, 2.4, 5.6],
            Adjustment.NONE: self.data.close.iloc[
                [0, 2, 3, 5, 6, 7, 8]
            ].tolist(),
        }
        for method, expected in cases.items():
            result = get_rolled_series(
                dataset(self.data),
                self.rolls,
                adjustment=method,
                anchor=Anchor.START,
            )
            pd.testing.assert_series_equal(
                result.adjusted_close,
                pd.Series(expected, name="adjusted_close"),
                check_exact=False,
            )
            self.assertEqual(result.close.tolist(), cases[Adjustment.NONE])
        sliced = get_rolled_series(
            dataset(self.data.tail(1)),
            self.rolls,
            adjustment="additive",
            anchor="start",
        )
        self.assertEqual(sliced.adjusted_close.tolist(), [-101])

    def test_date_anchor(self) -> None:
        for method, expected in [
            (Adjustment.ADDITIVE, [101.0, 8, 40, 41, -6, -5, -1]),
            (Adjustment.MULTIPLICATIVE, [2.0, 8, 40, 40.8, 3.2, 4.8, 11.2]),
        ]:
            result = get_rolled_series(
                dataset(self.data),
                self.rolls,
                adjustment=method,
                anchor=date(2025, 6, 13),
            )
            pd.testing.assert_series_equal(
                result.adjusted_close,
                pd.Series(expected, name="adjusted_close"),
            )
        weekend = get_rolled_series(
            dataset(self.data),
            self.rolls,
            anchor="2025-06-14",
        )
        self.assertEqual(
            weekend.adjusted_close.tolist(), [111, 18, 50, 51, 4, 5, 9]
        )

    def test_anchor_is_independent_of_bar_filters(self) -> None:
        source = dataset(self.data)
        start, end = date(2025, 6, 13), date(2025, 6, 16)
        sliced = source.filter(
            (ds.field("date") >= start) & (ds.field("date") <= end)
        )
        for method in (Adjustment.ADDITIVE, Adjustment.MULTIPLICATIVE):
            for when in (date(2025, 6, 12), date(2025, 6, 17)):
                with self.subTest(method=method, anchor=when):
                    full = get_rolled_series(
                        source, self.rolls, adjustment=method, anchor=when
                    )
                    expected = full.loc[full.date.between(start, end)]
                    actual = get_rolled_series(
                        sliced, self.rolls, adjustment=method, anchor=when
                    )
                    pd.testing.assert_frame_equal(
                        actual,
                        expected.reset_index(drop=True),
                        check_exact=True,
                    )

    def test_dates_outside_schedule_use_endpoints(self) -> None:
        rolls = self.rolls.copy()
        rolls.loc[3, "end_inclusive"] = "2025-12-31"
        source = dataset(self.data)
        for when, endpoint in [
            (date(2024, 12, 13), Anchor.START),
            (date(2026, 1, 1), Anchor.END),
        ]:
            actual = get_rolled_series(source, rolls, anchor=when)
            expected = get_rolled_series(source, rolls, anchor=endpoint)
            pd.testing.assert_frame_equal(actual, expected)

    def test_inclusive_calendar_boundaries(self) -> None:
        sunday = pd.Timestamp("2025-03-16")
        monday = pd.Timestamp("2025-03-17")
        periods = self.rolls.iloc[:2].assign(
            start_inclusive=[sunday, monday], end_inclusive=[sunday, pd.NaT]
        )
        self.assertEqual(periods.end_inclusive.iloc[0], sunday)
        self.assertEqual(periods.start_inclusive.iloc[1], monday)
        self.assertTrue(pd.isna(periods.end_inclusive.iloc[1]))
        data = bars(
            ("2025-03-16", "H", 1),
            ("2025-03-16", "M", 2),
            ("2025-03-17", "H", 3),
            ("2025-03-17", "M", 4),
        )
        result = get_rolled_series(dataset(data), periods)
        self.assertEqual(result.close.tolist(), [1, 4])

    def test_first_cycle_and_open_end(self) -> None:
        data = bars(
            ("2024-12-13", "H", 0),
            ("2024-12-14", "H", 1),
            ("2025-02-13", "H", 2),
            ("2025-02-14", "H", 3),
            ("2025-03-14", "H", 4),
            ("2025-03-14", "M", 5),
            ("2025-06-20", "M", 6),
        )
        for root, expected in [
            ("ES.Index", [1, 2, 3, 4, 6]),
            ("CL.Comdty", [3, 4, 6]),
        ]:
            events = pd.DataFrame(
                {
                    "root": root,
                    "series_number": 1,
                    "name": "Charles 1",
                    "front_id": "H",
                    "back_id": "M",
                    "roll_date": ["2025-03-14"],
                }
            )
            result = get_rolled_series(
                dataset(data.assign(root=root)),
                holding_periods_from_events(events),
                adjustment="none",
            )
            self.assertEqual(result.close.tolist(), expected)

    def test_external_schedule(self) -> None:
        periods = self.rolls.iloc[:2].assign(
            root="Custom",
            start_inclusive=["2025-03-14", "2025-03-15"],
            end_inclusive=["2025-03-14", "2025-03-17"],
        )
        periods = periods.drop(columns=["name", "series_number", "factor"])
        result = get_rolled_series(
            dataset(self.data.assign(root="Custom")), periods
        )
        self.assertEqual(result.close.tolist(), [8])

    def test_selection(self) -> None:
        other = self.rolls.assign(name="Bob 2", delta=1)
        rolls = pd.concat(
            [self.rolls.assign(series_number=10), other, self.rolls]
        )
        first = get_rolled_series(
            dataset(self.data), get_roll_info("ES.Index", rolls=rolls)
        )
        self.assertEqual(first["name"].unique().tolist(), ["Bob 2"])
        self.assertEqual(first.adjusted_close.iloc[0], 4)
        for rank in (1, 10):
            selected = get_rolled_series(
                dataset(self.data),
                get_roll_info("ES.Index", rank, "Charles 1", rolls=rolls),
            )
            self.assertEqual(selected.adjusted_close.iloc[0], 109)
            self.assertTrue(selected.series_number.eq(rank).all())
        for rank in (0, 11, True, 2):
            with self.assertRaises(ValueError):
                get_roll_info("ES.Index", rank, rolls=rolls)
        with self.assertRaisesRegex(ValueError, "No roll schedule"):
            get_roll_info("ES.Index", 1, "Bob", rolls=rolls)

    def test_reject_mixed_schedules(self) -> None:
        for other in (
            self.rolls.assign(root="Other"),
            self.rolls.assign(name="Other"),
            self.rolls.assign(series_number=2),
        ):
            with self.assertRaisesRegex(ValueError, "one schedule"):
                get_rolled_series(
                    dataset(self.data), pd.concat([self.rolls, other])
                )

    def test_one_roll_and_intraday(self) -> None:
        data = bars(("2025-03-17", "M", 2), ("2025-03-17", "M", 1)).assign(
            timestamp=pd.to_datetime(["2025-03-17 09:30", "2025-03-16 18:00"])
        )
        result = get_rolled_series(
            dataset(data), self.rolls.iloc[:2], timestamp_column="timestamp"
        )
        self.assertEqual(result.close.tolist(), [1, 2])
        self.assertEqual(
            result.timestamp.tolist(), data.timestamp.tolist()[::-1]
        )
        result = get_rolled_series(
            dataset(data.assign(open=3, high=4, low=1, settle=2)),
            self.rolls,
            timestamp_column="timestamp",
        )
        self.assertEqual(result.close.tolist(), [1, 2])
        self.assertEqual(result.adjusted_close.tolist(), [9, 10])
        self.assertEqual(
            result.loc[0, ["open", "high", "low", "settle"]].tolist(),
            [3, 4, 1, 2],
        )
        self.assertEqual(data.close.tolist(), [2, 1])

    def test_custom_contract_id_column(self) -> None:
        column = 'Contract "Symbol"'
        data = self.data.rename(columns={"contract_id": column})
        info = get_roll_info("ES.Index", rolls=self.rolls)
        result = get_rolled_series(
            dataset(data), info, contract_id_column=column
        )
        expected = get_rolled_series(dataset(self.data), self.rolls)
        pd.testing.assert_frame_equal(
            result, expected.rename(columns={"contract_id": column})
        )
        with self.assertRaisesRegex(ValueError, "Unknown contract ID column"):
            get_rolled_series(dataset(data), info)

    def test_custom_timestamp_column(self) -> None:
        root = "Bob's Index"
        column = 'Trade "Time"'
        data = bars(
            ("2025-03-18", "M", 3),
            ("2025-03-17", "M", 2),
            ("2025-03-17", "M", 1),
        ).assign(root=root, timestamp=[1, 2, 3])
        data[column] = pd.to_datetime(
            ["2025-03-18 09:30", "2025-03-17 09:30", "2025-03-16 18:00"]
        )
        source = dataset(data)
        schedule = self.rolls.assign(root=root)
        result = get_rolled_series(source, schedule, timestamp_column=column)
        self.assertEqual(result.close.tolist(), [1, 2, 3])
        self.assertEqual(result.timestamp.tolist(), [3, 2, 1])
        with self.assertRaisesRegex(ValueError, "missing_time"):
            get_rolled_series(
                source, schedule, timestamp_column="missing_time"
            )

    def test_bad_chain_and_invalid_ratios(self) -> None:
        with self.assertRaisesRegex(ValueError, "continuous"):
            get_rolled_series(dataset(self.data), self.rolls.drop(index=1))
        with self.assertRaisesRegex(ValueError, "positive finite"):
            get_rolled_series(
                dataset(self.data),
                self.rolls.assign(factor=-1),
                adjustment="multiplicative",
            )

    def test_valid_ratios_for_crude(self) -> None:
        result = get_rolled_series(
            dataset(self.data.assign(root="CL.Comdty")),
            self.rolls.assign(root="CL.Comdty"),
            adjustment="multiplicative",
        )
        self.assertEqual(result.adjusted_close.iloc[0], 1.25)

    def test_reciprocal_factor_limit(self) -> None:
        source = dataset(self.data)
        for ratio in (4.0, 0.25):
            periods = self.rolls.iloc[:2].assign(
                factor=[ratio, None], front_price=1, back_price=ratio
            )
            with self.assertRaisesRegex(
                ValueError, "H to M on 2025-03-14.*cur_px"
            ):
                get_rolled_series(
                    source, periods, adjustment="multiplicative"
                )
            custom = get_rolled_series(
                source, periods, adjustment="multiplicative", extreme_factor=4
            )
            override = get_rolled_series(
                source,
                periods,
                adjustment="multiplicative",
                allow_extreme_factors=True,
            )
            self.assertEqual(custom.adjusted_close.iloc[0], ratio)
            pd.testing.assert_frame_equal(custom, override)
        for invalid in (0.5, float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "extreme_factor"):
                get_rolled_series(
                    source,
                    self.rolls,
                    adjustment="multiplicative",
                    extreme_factor=invalid,
                )

    def test_override_still_requires_positive_finite_ratios(self) -> None:
        for ratio in (-1.0, 0.0, float("inf"), float("nan")):
            with self.assertRaisesRegex(ValueError, "positive finite"):
                get_rolled_series(
                    dataset(self.data),
                    self.rolls.assign(factor=ratio),
                    adjustment="multiplicative",
                    allow_extreme_factors=True,
                )
