from __future__ import annotations

import unittest

from indicators.bollinger import bollinger_bands, causal_percentile
from indicators.macd import macd
from indicators.moving_averages import sma
from indicators.rsi import rsi_wilder


class IndicatorTests(unittest.TestCase):
    def test_sma(self) -> None:
        self.assertEqual(sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])

    def test_bollinger_uses_population_standard_deviation(self) -> None:
        middle, upper, lower, width = bollinger_bands([1, 2, 3, 4], period=4, std_multiplier=2, ddof=0)
        self.assertEqual(middle[-1], 2.5)
        self.assertAlmostEqual(upper[-1], 4.7360679775)
        self.assertAlmostEqual(lower[-1], 0.2639320225)
        self.assertAlmostEqual(width[-1], (upper[-1] - lower[-1]) / middle[-1])

    def test_causal_percentile_includes_current_value_only(self) -> None:
        values = [1.0, 2.0, 0.5, 3.0]
        self.assertEqual(causal_percentile(values, lookback=3, min_history=2), [None, 1.0, 1 / 3, 1.0])

    def test_macd_and_histogram_are_consistent(self) -> None:
        line, signal, histogram = macd([1, 2, 3, 4, 5, 6, 7, 8] * 5)
        self.assertEqual(len(line), 40)
        self.assertTrue(all(value is not None for value in line + signal + histogram))
        self.assertAlmostEqual(histogram[-1], line[-1] - signal[-1])

    def test_wilder_rsi(self) -> None:
        values = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.1, 45.42, 45.84, 46.08,
                  45.89, 46.03, 45.61, 46.28, 46.28]
        result = rsi_wilder(values, 14)
        self.assertIsNone(result[13])
        self.assertIsNotNone(result[14])
        self.assertGreaterEqual(result[14], 0)
        self.assertLessEqual(result[14], 100)
