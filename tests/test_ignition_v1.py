from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ignition.config import load_ignition_settings
from ignition.indicators import bollinger_value, causal_bb_points, expansion_ratio, project_4h_candle, projected_4h_bb_width
from ignition.machine import IgnitionStateMachine
from ignition.models import BBPoint
from ignition.repository import IgnitionRepository
from market.models import Candle


HOUR = 3_600_000


def candle(start: int, close: float, *, open_: float | None = None, high: float | None = None, low: float | None = None) -> Candle:
    open_ = close if open_ is None else open_
    return Candle(start, open_, max(open_, close) if high is None else high, min(open_, close) if low is None else low, close, 1, close)


class IgnitionFormulaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = load_ignition_settings()

    def test_bollinger_formula_ddof_zero(self) -> None:
        closes = [float(value) for value in range(1, 21)]
        middle, upper, lower, width = bollinger_value(closes)
        self.assertAlmostEqual(middle, 10.5)
        self.assertAlmostEqual(upper - lower, 4 * (33.25 ** 0.5))
        self.assertAlmostEqual(width, (upper - lower) / middle)

    def test_percentile_is_causal_and_future_does_not_change_past(self) -> None:
        values = [100 + ((index % 7) - 3) for index in range(80)]
        original = [candle(index * 4 * HOUR, value) for index, value in enumerate(values)]
        before = causal_bb_points(original, self.settings.bollinger)
        after = causal_bb_points(original + [candle(80 * 4 * HOUR, 500)], self.settings.bollinger)
        self.assertEqual(before, after[:-1])

    def test_projected_4h_uses_only_closed_5m_bucket(self) -> None:
        five = [
            Candle(0, 10, 12, 9, 11, 2, 22),
            Candle(5 * 60_000, 11, 13, 10, 12, 3, 36),
            Candle(4 * HOUR, 99, 100, 98, 99, 1, 99),
        ]
        projected = project_4h_candle(five[:2], 0)
        self.assertEqual((projected.open, projected.high, projected.low, projected.close), (10, 13, 9, 12))
        self.assertEqual(projected.volume, 5)

    def test_projected_width_and_expansion(self) -> None:
        four = [candle(index * 4 * HOUR, 100 + index % 3) for index in range(25)]
        projected = candle(25 * 4 * HOUR, 105)
        width = projected_4h_bb_width(four, projected, self.settings.bollinger)
        self.assertGreater(width, 0)
        self.assertAlmostEqual(expansion_ratio(width, width / 2), 2)


class IgnitionMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = load_ignition_settings()
        self.machine = IgnitionStateMachine(self.settings, config_hash="cfg", code_commit="commit")
        self.points = [
            BBPoint(0, .050, .10, .10),
            BBPoint(4 * HOUR, .045, .15, .10),
            BBPoint(8 * HOUR, .060, .30, .10),
            BBPoint(12 * HOUR, .040, .05, .10),
        ]

    def _episode(self):
        transition = self.machine.process_closed_4h(
            exchange="bybit", symbol="TESTUSDT", points=self.points, episode=None, now_ms=16 * HOUR
        )
        episode = transition.episode
        self.assertEqual(episode.episode_id, "bybit:TESTUSDT:0")
        self.assertEqual(episode.squeeze_class, "EXTREME")
        self.assertEqual(episode.duration_4h_bars, 3)
        return episode

    def test_up_ignition_freeze_and_confirmation(self) -> None:
        episode = self._episode()
        self.machine.process_closed_15m(episode, candle(16 * HOUR, 100, open_=99, high=101, low=98), None, 16 * HOUR)
        self.machine.process_closed_5m(episode, candle(16 * HOUR, 100), episode.minimum_bb_width, 16 * HOUR)
        self.machine.process_closed_5m(episode, candle(16 * HOUR + 5 * 60_000, 100), episode.minimum_bb_width * 1.06, 16 * HOUR)
        self.assertEqual(episode.state, "RELEASE_STARTED")
        self.assertEqual((episode.frozen_high, episode.frozen_low), (101, 98))
        ignition = self.machine.process_closed_5m(
            episode, candle(16 * HOUR + 10 * 60_000, 101.5), episode.minimum_bb_width * 1.11, 16 * HOUR
        )
        self.assertEqual([item.signal_type for item in ignition.signals], ["IGNITION_UP"])
        episode.update_range(90, 200, 50, 180)
        self.assertEqual((episode.frozen_high, episode.frozen_low), (101, 98))
        confirmed = self.machine.process_closed_15m(
            episode, candle(16 * HOUR + 15 * 60_000, 102), 1.16, 16 * HOUR + 30 * 60_000
        )
        self.assertEqual([item.signal_type for item in confirmed.signals], ["CONFIRMED_UP"])

    def test_false_breakout_then_opposite_direction_is_allowed(self) -> None:
        episode = self._episode()
        self.machine.process_closed_15m(episode, candle(16 * HOUR, 100, high=101, low=98), None, 16 * HOUR)
        self.machine.process_closed_5m(episode, candle(16 * HOUR, 100), .040, 16 * HOUR)
        self.machine.process_closed_5m(episode, candle(16 * HOUR + 5 * 60_000, 100), .043, 16 * HOUR)
        self.machine.process_closed_5m(episode, candle(16 * HOUR + 10 * 60_000, 102), .045, 16 * HOUR)
        false = self.machine.process_closed_15m(episode, candle(16 * HOUR + 15 * 60_000, 100), 1.12, 16 * HOUR)
        self.assertEqual(false.signals[0].signal_type, "FALSE_BREAKOUT_UP")
        down = self.machine.process_closed_5m(episode, candle(16 * HOUR + 20 * 60_000, 97), .046, 16 * HOUR)
        self.assertEqual(down.signals[0].signal_type, "IGNITION_DOWN")

    def test_squeeze_metrics_are_frozen_after_release(self) -> None:
        episode=self._episode()
        self.machine.process_closed_15m(episode,candle(16*HOUR,100,high=101,low=98),None,16*HOUR)
        self.machine.process_closed_5m(episode,candle(16*HOUR,100),.040,16*HOUR)
        self.machine.process_closed_5m(episode,candle(16*HOUR+5*60_000,100),.043,16*HOUR+5*60_000)
        before=(episode.minimum_bb_width,episode.minimum_bb_width_time,episode.minimum_percentile,episode.duration_4h_bars)
        later=self.points+[BBPoint(16*HOUR,.001,.001,.10)]
        self.machine.process_closed_4h(exchange="bybit",symbol="TESTUSDT",points=later,episode=episode,now_ms=20*HOUR)
        self.assertEqual((episode.minimum_bb_width,episode.minimum_bb_width_time,episode.minimum_percentile,episode.duration_4h_bars),before)


class IgnitionRepositoryTests(unittest.TestCase):
    def test_wal_busy_timeout_and_signal_idempotency(self) -> None:
        settings = load_ignition_settings()
        machine = IgnitionStateMachine(settings)
        points = [BBPoint(index * 4 * HOUR, .04, .05, .10) for index in range(4)]
        episode = machine.process_closed_4h(
            exchange="bingx", symbol="TESTUSDT", points=points, episode=None, now_ms=16 * HOUR
        ).episode
        episode.update_range(100, 101, 99, 100)
        machine.process_closed_5m(episode, candle(16 * HOUR, 100), .04, 16 * HOUR)
        machine.process_closed_5m(episode, candle(16 * HOUR + 5 * 60_000, 100), .043, 16 * HOUR)
        transition = machine.process_closed_5m(episode, candle(16 * HOUR + 10 * 60_000, 102), .045, 16 * HOUR)
        with tempfile.TemporaryDirectory() as directory:
            repository = IgnitionRepository(Path(directory) / "state.db")
            with repository._connect() as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
            repository.save_episode(episode, 16 * HOUR)
            signal = transition.signals[0]
            self.assertTrue(repository.record_signal(signal, 16 * HOUR))
            self.assertFalse(repository.record_signal(signal, 16 * HOUR))
            self.assertEqual(len(repository.table_rows("ignition_signals")), 1)


if __name__ == "__main__":
    unittest.main()
