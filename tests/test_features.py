from __future__ import annotations

import unittest

from config.settings import load_settings
from market.models import Candle
from strategies.features import _feature_a, _feature_b, _feature_d, calculate_features


class FeatureTests(unittest.TestCase):
    def test_feature_a_variants(self) -> None:
        line = [-3.0, -2.0, -1.0, 0.0]
        histogram = [-2.0, -3.0, -2.0, -1.0]
        self.assertTrue(_feature_a(line, histogram, 3, 3, 2))  # A1
        self.assertTrue(_feature_a([0, 0, 0, 0], histogram, 3, 3, 2))  # A2

    def test_feature_b_requires_rsi_floor_and_two_improvements(self) -> None:
        self.assertTrue(_feature_b([39.0, 41.0, 42.0, 43.0], 3, 40, 3, 2))
        self.assertFalse(_feature_b([30.0, 31.0, 32.0, 39.0], 3, 40, 3, 2))

    def test_feature_d_requires_all_three_conditions(self) -> None:
        self.assertTrue(_feature_d([1.0, 1.2], [1.1, 1.15], [1.0, 1.0], 1))
        self.assertFalse(_feature_d([1.1, 1.0], [1.0, 1.1], [0.9, 0.9], 1))

    def test_local_high_does_not_include_current_candle(self) -> None:
        settings = load_settings()
        candles = [
            Candle(i * 3_600_000, 9.0, 10.0, 8.0, 9.0, 10.0, 90.0)
            for i in range(20)
        ]
        candles.append(Candle(20 * 3_600_000, 9.0, 100.0, 8.0, 11.0, 10.0, 90.0))
        snapshot = calculate_features(candles, settings)[-1]
        self.assertEqual(snapshot.local_high_20, 10.0)
        self.assertTrue(snapshot.breakout)
        self.assertEqual(snapshot.distance_to_high_pct, 0.0)
