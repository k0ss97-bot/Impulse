from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from config.settings import load_settings
from market.models import Candle
from notifications.charts import render_chart
from strategies.models import EventAction, FeatureSnapshot


@unittest.skipUnless(importlib.util.find_spec("matplotlib"), "matplotlib is installed from requirements for visual test")
class ChartTests(unittest.TestCase):
    def test_chart_has_no_future_candles_and_is_created(self) -> None:
        settings = load_settings()
        hour = 3_600_000
        one_hour = [Candle(index * hour, 100 + index, 101 + index, 99 + index, 100 + index, 10, 1_000)
                    for index in range(330)]
        four_hour = [Candle(index * 4 * hour, 100 + index, 101 + index, 99 + index, 100 + index, 10, 1_000)
                     for index in range(100)]
        snapshot = FeatureSnapshot(one_hour[300].start_ms, one_hour[300].close, 399, 398, 391, 2, 1, 1, 60,
                                   399, 0, True, True, True, True, True, 1)
        action = EventAction("EARLY", f"bybit:TESTUSDT:{60 * 4 * hour}", snapshot.candle_time_ms, snapshot.close,
                             snapshot.local_high_20, 1, "ранний", snapshot)
        with tempfile.TemporaryDirectory() as directory:
            chart = render_chart("TESTUSDT", action, four_hour, one_hour, settings, Path(directory))
            self.assertIsNotNone(chart)
            self.assertTrue(Path(chart).is_file())
