from __future__ import annotations

import time
import unittest
from datetime import date
from tempfile import TemporaryDirectory

import pandas as pd
from ionbus_parquet_cache import NonDatedParquetDataset

from futures_roll import (
    Adjustment,
    Anchor,
    RollBreakWarning,
    RollRule,
    calculate_rolling_frame,
    get_rolled_series,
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
        self.rule = RollRule(days_before_expiry=5)

    def calc(
        self,
        data: pd.DataFrame,
        rule: RollRule | None = None,
        *,
        existing: pd.DataFrame | None = None,
        series_number: int = 1,
        calendar: pd.offsets.CustomBusinessDay | None = None,
    ) -> pd.DataFrame:
        return calculate_rolling_frame(
            data,
            self.chain,
            rule or self.rule,
            root="ES.Index",
            series_number=series_number,
            existing=existing,
            calendar=calendar,
        )

    def test_series_identity_and_legacy_frames(self) -> None:
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        first = self.calc(data)
        self.assertEqual(first.series_number.tolist(), [1])
        legacy = first.drop(columns="series_number")
        pd.testing.assert_frame_equal(self.calc(data, existing=legacy), first)
        for saved in (first, legacy):
            with self.assertRaisesRegex(ValueError, "different series"):
                self.calc(data, existing=saved, series_number=2)
        for invalid in (0, -1, True):
            with self.assertRaisesRegex(ValueError, "positive integer"):
                self.calc(data, series_number=invalid)
        self.assertTrue(self.calc(data, series_number=10).empty)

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
                self.rule,
                root="CL.Comdty",
                series_number=rank,
                existing=existing,
            )

        march = data.iloc[:5]
        first = compute(march, 1)
        tenth = compute(march, 10)
        self.assertEqual(first.roll_date.iloc[0], pd.Timestamp("2025-03-14"))
        self.assertEqual(tenth.target_date.iloc[0], first.target_date.iloc[0])
        self.assertEqual(tenth.roll_date.iloc[0], pd.Timestamp("2025-03-13"))
        self.assertEqual(tenth.factor.iloc[0], 63 / 60)
        with self.assertWarnsRegex(RollBreakWarning, "C10 to C11"):
            self.assertTrue(compute(march.iloc[:3], 10).empty)
        pd.testing.assert_frame_equal(compute(march.iloc[:3], 1), first)
        full = compute(data, 10, tenth)
        self.assertEqual(full.front_id.tolist(), ["C10", "C11"])
        self.assertEqual(full.back_id.tolist(), ["C11", "C12"])
        self.assertEqual(full.delta.tolist(), [3, 4])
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
                self.calc(
                    data, RollRule(days_before_expiry=5, lookback=9)
                ).empty
            )

    def test_missing_expiry_only_blocks_expiry_rule(self) -> None:
        self.chain = self.chain.drop(columns="last_trade_date")
        data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
        with self.assertWarnsRegex(RollBreakWarning, "H: missing expiry"):
            self.assertTrue(self.calc(data).empty)
        rolls = self.calc(data, RollRule(day_of_month=14))
        self.assertEqual(rolls.delta.tolist(), [1])
        self.assertTrue(pd.isna(rolls.expiry.iloc[0]))

    def test_holiday_and_zero(self) -> None:
        calendar = pd.offsets.CustomBusinessDay(holidays=["2025-03-14"])
        data = bars(
            ("2025-03-13", "H", 0),
            ("2025-03-13", "M", -2),
            ("2025-03-14", "H", 5),
            ("2025-03-14", "M", 6),
        )
        row = self.calc(
            data, RollRule(day_of_month=15, lookback=0), calendar=calendar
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
        self.assertEqual(first.factor.tolist(), [-0.5])
        complete = pd.concat([data, bars(("2025-06-13", "M", 4))])
        pd.testing.assert_frame_equal(
            self.calc(complete, existing=first), self.calc(complete)
        )

    def test_snapshot_refresh(self) -> None:
        with TemporaryDirectory() as tmp:

            def update(
                data: pd.DataFrame, chain: pd.DataFrame
            ) -> tuple[NonDatedParquetDataset, pd.DataFrame]:
                output = NonDatedParquetDataset(
                    cache_dir=tmp, name="test.rolls"
                )
                frame = update_rolling_frame(
                    output, data, chain, self.rule, root="ES.Index"
                )
                return output, frame

            data = bars(("2025-03-14", "H", 2), ("2025-03-14", "M", 3))
            output, first = update(data, self.chain.iloc[:2])
            suffix = output.current_suffix
            self.assertIsNotNone(suffix)
            output, unchanged = update(data, self.chain)
            self.assertEqual(output.current_suffix, suffix)
            pd.testing.assert_frame_equal(first, unchanged)
            with self.assertRaises(ValueError):
                self.calc(data, RollRule(day_of_month=10), existing=first)
            # IonBus snapshot suffixes have one-second resolution.
            time.sleep(1.05)
            output, full = update(
                bars(("2025-06-13", "M", 4), ("2025-06-13", "U", 7)),
                self.chain,
            )
            self.assertNotEqual(output.current_suffix, suffix)
            self.assertEqual(full.delta.tolist(), [1, 3])
            pd.testing.assert_frame_equal(output.read_data(), full)


class SeriesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rolls = pd.DataFrame(
            {
                "root": "ES.Index",
                "series_number": 1,
                "name": "Charles 1",
                "front_id": ["H", "M", "U"],
                "back_id": ["M", "U", "Z"],
                "roll_date": ["2025-03-14", "2025-06-13", "2025-09-12"],
                "delta": [100, 10, -2],
                "factor": [2, 1.25, 0.5],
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

    def test_cumulative_prices_and_edges(self) -> None:
        cases: dict[Adjustment, list[float]] = {
            Adjustment.NONE: [1, 8, 40, 51, 4, 3, 7],
            Adjustment.ADDITIVE: [109, 16, 48, 49, 2, 3, 7],
            Adjustment.MULTIPLICATIVE: [1.25, 5, 25, 25.5, 2, 3, 7],
        }
        for method, expected in cases.items():
            result = get_rolled_series(
                "ES.Index",
                rolls=self.rolls.iloc[::-1],
                bars=self.data.iloc[::-1],
                adjustment=method,
            )
            self.assertEqual(result.contract_id.tolist(), list("HMMUUZZ"))
            self.assertEqual(result.close.tolist(), cases[Adjustment.NONE])
            self.assertEqual(result.adjusted_close.tolist(), expected)
            self.assertTrue(result.volume.eq(10).all())
            self.assertTrue(result.open_interest.eq(20).all())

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
                "ES.Index",
                rolls=self.rolls,
                bars=self.data,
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
            "ES.Index",
            rolls=self.rolls,
            bars=self.data.tail(1),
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
                "ES.Index",
                rolls=self.rolls,
                bars=self.data,
                adjustment=method,
                anchor=date(2025, 6, 13),
            )
            pd.testing.assert_series_equal(
                result.adjusted_close,
                pd.Series(expected, name="adjusted_close"),
            )
        weekend = get_rolled_series(
            "ES.Index", rolls=self.rolls, bars=self.data, anchor="2025-06-14"
        )
        self.assertEqual(
            weekend.adjusted_close.tolist(), [111, 18, 50, 51, 4, 5, 9]
        )

    def test_dates_outside_returned_bars_use_schedule_endpoints(self) -> None:
        for data, when, endpoint in [
            (self.data, date(2025, 3, 12), Anchor.START),
            (self.data, date(2025, 12, 2), Anchor.END),
            (self.data.iloc[3:6], date(2025, 6, 12), Anchor.START),
            (self.data.iloc[3:6], date(2025, 6, 17), Anchor.END),
        ]:
            actual = get_rolled_series(
                "ES.Index", rolls=self.rolls, bars=data, anchor=when
            )
            expected = get_rolled_series(
                "ES.Index", rolls=self.rolls, bars=data, anchor=endpoint
            )
            pd.testing.assert_frame_equal(actual, expected)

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
            result = get_rolled_series(
                root,
                rolls=self.rolls.iloc[:1].assign(root=root),
                bars=data.assign(root=root),
                adjustment="none",
            )
            self.assertEqual(result.close.tolist(), expected)

    def test_selection(self) -> None:
        other = self.rolls.assign(name="Bob 2", delta=1)
        rolls = pd.concat(
            [self.rolls.assign(series_number=10), other, self.rolls]
        )
        first = get_rolled_series(
            "ES.Index", 1, None, bars=self.data, rolls=rolls
        )
        self.assertEqual(first["name"].unique().tolist(), ["Bob 2"])
        self.assertEqual(first.adjusted_close.iloc[0], 4)
        for rank in (1, 10):
            selected = get_rolled_series(
                "ES.Index", rank, "Charles 1", bars=self.data, rolls=rolls
            )
            self.assertEqual(selected.adjusted_close.iloc[0], 109)
            self.assertTrue(selected.series_number.eq(rank).all())
        for rank in (0, 11, True, 2):
            with self.assertRaises(ValueError):
                get_rolled_series(
                    "ES.Index", rank, bars=self.data, rolls=rolls
                )
        with self.assertRaisesRegex(ValueError, "No roll schedule"):
            get_rolled_series(
                "ES.Index", 1, "Bob", bars=self.data, rolls=rolls
            )

    def test_one_roll_and_intraday(self) -> None:
        data = bars(("2025-03-17", "M", 2), ("2025-03-17", "M", 1)).assign(
            timestamp=pd.to_datetime(["2025-03-17 09:30", "2025-03-16 18:00"])
        )
        result = get_rolled_series(
            "ES.Index", rolls=self.rolls.iloc[:1], bars=data
        )
        self.assertEqual(result.close.tolist(), [1, 2])
        self.assertEqual(
            result.timestamp.tolist(), data.timestamp.tolist()[::-1]
        )
        result = get_rolled_series(
            "ES.Index",
            rolls=self.rolls,
            bars=data.assign(open=3, high=4, low=1, settle=2),
        )
        self.assertEqual(result.close.tolist(), [1, 2])
        self.assertEqual(result.adjusted_close.tolist(), [9, 10])
        self.assertEqual(
            result.loc[0, ["open", "high", "low", "settle"]].tolist(),
            [3, 4, 1, 2],
        )
        self.assertEqual(data.close.tolist(), [2, 1])

    def test_bad_chain_and_invalid_ratios(self) -> None:
        with self.assertRaisesRegex(ValueError, "continuous"):
            get_rolled_series(
                "ES.Index", rolls=self.rolls.drop(index=1), bars=self.data
            )
        with self.assertRaisesRegex(ValueError, "positive finite"):
            get_rolled_series(
                "ES.Index",
                rolls=self.rolls.assign(factor=-1),
                bars=self.data,
                adjustment="multiplicative",
            )
        with self.assertRaisesRegex(ValueError, "CL.Comdty"):
            get_rolled_series("CL.Comdty", adjustment="multiplicative")
