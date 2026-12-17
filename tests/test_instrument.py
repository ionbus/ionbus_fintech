"""Tests for fixed-increment instrument math."""

from __future__ import annotations

import os
import unittest
from dataclasses import FrozenInstanceError
from decimal import Decimal as D
from unittest.mock import patch

import numpy as np

from ionbus_fintech import Instrument, Rounding
from ionbus_fintech.instrument import _default_as_decimal

ENV = "IONBUS_FINTECH_AS_DECIMAL"


class InstrumentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(ENV, None)
        _default_as_decimal.cache_clear()
        self.addCleanup(_default_as_decimal.cache_clear)
        self.es = Instrument(tick_size="0.25", multiplier=50)

    def test_definition(self) -> None:
        self.assertEqual(self.es.currency, "USD")
        self.assertFalse(self.es.allow_negative_prices)
        self.assertFalse(self.es.is_valid_price(-1))
        self.assertIsNone(self.es.calendar)
        self.assertEqual(self.es.lot_size, D(1))
        self.assertIsInstance(self.es.multiplier, D)
        self.assertEqual(self.es.get_tick_size(), D("0.25"))
        self.assertEqual(self.es.get_tick_size(10), D("0.25"))
        self.assertEqual(self.es.tick_value(price=10), D("12.50"))
        for field in ("currency", "calendar"):
            with self.assertRaises(FrozenInstanceError):
                setattr(self.es, field, "CAD")
        other = Instrument(0.01, currency="CAD", calendar="TSX")
        self.assertEqual(other.tick_size, D("0.01"))
        self.assertEqual(other.calendar, "TSX")
        self.assertEqual(other.currency, "CAD")

    def test_invalid_definitions(self) -> None:
        for value in (0, -1, True, "abc", "NaN", float("inf")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "tick_size"):
                    Instrument(value)
                with self.assertRaisesRegex(ValueError, "lot_size"):
                    Instrument(1, lot_size=value)
                with self.assertRaisesRegex(ValueError, "multiplier"):
                    Instrument(1, multiplier=value)
        for value in ("-0.1", "0.5", "NaN"):
            with self.assertRaisesRegex(ValueError, "tick_tolerance"):
                Instrument(1, tick_tolerance=value)
            with self.assertRaisesRegex(ValueError, "lot_tolerance"):
                Instrument(1, lot_tolerance=value)
        with self.assertRaises(ValueError):
            Instrument(1, currency=" ")
        with self.assertRaises(ValueError):
            Instrument(1, calendar="")

    def test_negative_prices(self) -> None:
        signed = Instrument("0.25", allow_negative_prices=True)
        self.assertTrue(signed.is_valid_price(-1))
        self.assertEqual(signed.price_to_ticks(-1), -4)
        self.assertEqual(signed.ticks_to_price(-4), -1)
        self.assertEqual(signed.pnl(-1, 1, quantity=-2), -4)
        self.assertEqual(signed.tick_value(-1), D("0.25"))
        positive = Instrument("0.25", allow_negative_prices=False)
        self.assertTrue(positive.is_valid_price(0))
        self.assertFalse(positive.is_valid_price(-1))
        self.assertEqual(positive.pnl(0, 1, quantity=-2), -2)
        self.assertTrue(positive.is_valid_quantity(-1))
        with self.assertRaises(ValueError):
            positive.round_price("-0.00000001", rounding=Rounding.UP)
        with self.assertRaises(ValueError):
            positive.price_to_ticks(-1)
        with self.assertRaises(ValueError):
            positive.ticks_to_price(-1)
        with self.assertRaises(ValueError):
            positive.pnl(-1, 1, quantity=1)
        with self.assertRaises(ValueError):
            positive.pnl(1, -1, quantity=1)
        with self.assertRaises(ValueError):
            positive.get_tick_size(-1)
        with self.assertRaises(ValueError):
            positive.tick_value(-1)

    def test_rounding_modes(self) -> None:
        instrument = Instrument(
            "0.25", lot_size="0.25", allow_negative_prices=True
        )
        expected = {
            Rounding.NEAREST: [2, 2, -2, -2],
            Rounding.UP: [2, 3, -1, -2],
            Rounding.DOWN: [1, 2, -2, -3],
            Rounding.TOWARD_ZERO: [1, 2, -1, -2],
            Rounding.AWAY_FROM_ZERO: [2, 3, -2, -3],
            Rounding.HALF_AWAY_FROM_ZERO: [2, 3, -2, -3],
        }
        prices = ("0.375", "0.625", "-0.375", "-0.625")
        for mode, counts in expected.items():
            for price, ticks in zip(prices, counts, strict=True):
                with self.subTest(price=price, mode=mode):
                    self.assertEqual(
                        instrument.price_to_ticks(price, rounding=mode), ticks
                    )
                    result = D("0.25") * ticks
                    self.assertEqual(
                        instrument.round_price(price, rounding=mode), result
                    )
                    self.assertEqual(
                        instrument.round_quantity(price, rounding=mode),
                        result,
                    )

    def test_half_even_and_near_ties(self) -> None:
        instrument = Instrument("0.03")
        self.assertEqual(instrument.round_price("0.075"), D("0.06"))
        self.assertEqual(instrument.round_price("0.045"), D("0.06"))
        above = "0.07500000000000000000000000000001"
        below = "0.04499999999999999999999999999999"
        self.assertEqual(instrument.round_price(above), D("0.09"))
        self.assertEqual(instrument.round_price(below), D("0.03"))
        self.assertEqual(instrument.round_quantity(-2.5), -2)

    def test_price_tolerance(self) -> None:
        for price in (75.50000001, "75.49999975", D("75.50000025")):
            self.assertTrue(self.es.is_valid_price(price))
            self.assertEqual(self.es.price_to_ticks(price), 302)
            for mode in Rounding:
                self.assertEqual(
                    self.es.round_price(price, rounding=mode), D("75.50")
                )
        for price in ("75.500000251", 75.51):
            self.assertFalse(self.es.is_valid_price(price))
            with self.assertRaisesRegex(ValueError, "off tick"):
                self.es.price_to_ticks(price)
            self.assertEqual(
                self.es.price_to_ticks(price, rounding=Rounding.UP), 303
            )
        strict = Instrument("0.25", tick_tolerance=0)
        self.assertFalse(strict.is_valid_price(75.50000001))
        self.assertEqual(
            strict.round_price(75.50000001, rounding=Rounding.UP), D("75.75")
        )

    def test_fractional_lots(self) -> None:
        instrument = Instrument(1, lot_size="0.001", lot_tolerance="0.01")
        self.assertTrue(instrument.is_valid_quantity("-0.00201"))
        self.assertFalse(instrument.is_valid_quantity("-0.002011"))
        self.assertEqual(
            instrument.round_quantity("-0.00201", rounding=Rounding.DOWN),
            D("-0.002"),
        )
        self.assertEqual(instrument.round_quantity("0.0035"), D("0.004"))
        unrestricted = Instrument(1, lot_size=None)
        self.assertTrue(unrestricted.is_valid_quantity("-0.123456"))
        self.assertEqual(
            unrestricted.round_quantity("-0.123456", rounding=Rounding.UP),
            D("-0.123456"),
        )
        self.assertIsInstance(
            unrestricted.round_quantity(1, as_decimal=False), float
        )

    def test_ticks_and_numpy(self) -> None:
        for count in (0, 145, np.int64(301)):
            price = self.es.ticks_to_price(count)
            self.assertEqual(self.es.price_to_ticks(price), count)
        self.assertEqual(self.es.round_price(np.float32(1.2)), D("1.25"))
        with self.assertRaises(TypeError):
            self.es.ticks_to_price(True)

    def test_nonfinite_inputs(self) -> None:
        unrestricted = Instrument(1, lot_size=None)
        for value in ("NaN", float("inf"), "-Infinity", True, "abc"):
            self.assertFalse(self.es.is_valid_price(value))
            self.assertFalse(unrestricted.is_valid_quantity(value))
            with self.assertRaises(ValueError):
                self.es.round_price(value)
            with self.assertRaises(ValueError):
                unrestricted.round_quantity(value)
            with self.assertRaises(ValueError):
                self.es.pnl(10, value, 1)

    def test_pnl(self) -> None:
        self.assertEqual(self.es.pnl(100, 102, quantity=5), D(500))
        self.assertEqual(self.es.pnl(102, 100, quantity=-5), D(500))
        self.assertEqual(self.es.pnl(0.1, 0.3, quantity="-0.25"), D("-2.5"))
        self.assertEqual(self.es.pnl(0, 1, quantity=0), 0)

    def test_lazy_setting(self) -> None:
        os.environ[ENV] = "typo"
        self.assertIsInstance(self.es.get_tick_size(as_decimal=False), float)
        self.assertIsInstance(self.es.round_price(1, as_decimal=True), D)
        self.assertEqual(self.es.price_to_ticks(1), 4)
        self.assertTrue(self.es.is_valid_quantity(1))
        with self.assertRaisesRegex(ValueError, ENV):
            self.es.tick_value()
        os.environ[ENV] = "off"
        self.assertIsInstance(self.es.tick_value(), float)
        os.environ[ENV] = "yes"
        self.assertIsInstance(Instrument(1).pnl(1, 2, 3), float)
        self.assertIsInstance(self.es.round_quantity(1), float)
        self.assertIsInstance(self.es.ticks_to_price(4), float)
        self.assertIsInstance(self.es.pnl(1, 2, 3, as_decimal=True), D)

    def test_output_types(self) -> None:
        self.assertIsInstance(self.es.round_price(1), D)
        for value in ("on", "1", "YES", "true", "off", "0", "NO", "false"):
            _default_as_decimal.cache_clear()
            os.environ[ENV] = value
            result = self.es.round_price(1)
            expected = D if value in ("on", "1", "YES", "true") else float
            self.assertIsInstance(result, expected)
