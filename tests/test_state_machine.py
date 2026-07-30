from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from config.settings import load_settings
from storage.repository import Repository
from strategies.models import FeatureSnapshot
from strategies.state_machine import StateMachine


HOUR = 3_600_000


def snapshot(time_ms: int, close: float, *, count: int, local_high: float | None, macd: float,
             sma5: float = 105, sma10: float = 103, sma30: float = 100) -> FeatureSnapshot:
    flags = [index < count for index in range(5)]
    return FeatureSnapshot(
        candle_time_ms=time_ms, close=close, sma5=sma5, sma10=sma10, sma30=sma30,
        macd=macd, macd_signal=0, macd_histogram=0, rsi=55, base_high=local_high,
        distance_to_high_pct=0, feature_a=flags[0], feature_b=flags[1], feature_c=flags[2],
        feature_d=flags[3], feature_e=flags[4], volume_ratio=1,
        minimum_episode_bb_width=.01, current_bb_width=.012, previous_closed_4h_bb_width=.011,
    )


class StateMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.repository = Repository(Path(self.temp.name) / "state.db")
        self.settings = load_settings()
        self.machine = StateMachine(self.repository, self.settings)
        self.event = self.repository.get_or_create_event(
            exchange="bybit", symbol="TESTUSDT", squeeze_anchor_time_ms=0, squeeze_percentile=.2,
            minimum_bb_width=.01, minimum_bb_width_time_ms=0,
            now_ms=0, config_version=self.settings.strategy.config_version,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_prepare_early_confirmed_lifecycle(self) -> None:
        actions = self.machine.process(self.event, snapshot(HOUR, 99, count=3, local_high=100, macd=1), HOUR)
        self.assertEqual([action.signal_type for action in actions], ["PREPARE"])
        actions = self.machine.process(self.repository.get_event(self.event.event_id),
                                       snapshot(2 * HOUR, 101, count=4, local_high=100, macd=2), 2 * HOUR)
        self.assertEqual([action.signal_type for action in actions], ["EARLY"])
        actions = self.machine.process(self.repository.get_event(self.event.event_id),
                                       snapshot(3 * HOUR, 102, count=5, local_high=100, macd=3), 3 * HOUR)
        self.assertEqual([action.signal_type for action in actions], ["CONFIRMED"])
        self.assertEqual(self.repository.get_event(self.event.event_id).state, "CONFIRMED")

    def test_early_same_bar_skips_prepare_notification(self) -> None:
        actions = self.machine.process(self.event, snapshot(HOUR, 101, count=4, local_high=100, macd=1), HOUR)
        self.assertEqual([action.signal_type for action in actions], ["EARLY"])
        self.assertTrue(actions[0].prepare_skipped_same_bar)

    def test_signal_and_outbox_are_created_together(self) -> None:
        actions = self.machine.process(
            self.event, snapshot(HOUR, 99, count=3, local_high=100, macd=1), HOUR,
            delivery_builder=lambda action: (f"{action.signal_type} test", None),
        )
        self.assertEqual([action.signal_type for action in actions], ["PREPARE"])
        queued = self.repository.due_outbox(HOUR)
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].idempotency_key, f"{self.event.event_id}:PREPARE")

        # Reopen the same SQLite file as a fresh process would; delivery state survives.
        reopened = Repository(Path(self.temp.name) / "state.db")
        self.assertEqual(len(reopened.due_outbox(HOUR)), 1)
        self.assertEqual(
            reopened.transition_signal_and_enqueue(
                event_id=self.event.event_id, now_ms=HOUR + 1, state="PREPARE", signal_type="PREPARE",
                candle_time_ms=HOUR, price=99, breakout_level=100, extension_pct=None, extension_label=None,
                features_count=3, event_updates={}, payload="duplicate attempt", chart_path=None,
            ),
            False,
        )
        self.assertEqual(len(reopened.due_outbox(HOUR)), 1)

    def test_no_delayed_confirmation_attempt(self) -> None:
        self.machine.process(self.event, snapshot(HOUR, 101, count=4, local_high=100, macd=1), HOUR)
        self.machine.process(self.repository.get_event(self.event.event_id),
                             snapshot(3 * HOUR, 102, count=5, local_high=100, macd=3), 3 * HOUR)
        self.assertEqual(self.repository.get_event(self.event.event_id).state, "EARLY_UNCONFIRMED")

    def test_prepare_expires_without_breakout(self) -> None:
        self.machine.process(self.event, snapshot(HOUR, 99, count=3, local_high=100, macd=1), HOUR)
        self.machine.process(self.repository.get_event(self.event.event_id),
                             snapshot(26 * HOUR, 99, count=3, local_high=100, macd=2), 26 * HOUR)
        self.assertEqual(self.repository.get_event(self.event.event_id).state, "EXPIRED_NO_BREAKOUT")
