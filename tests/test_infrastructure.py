from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import orchestrator
import runner as runner_module
from config.settings import load_settings
from market.models import Instrument
from market.universe import eligible_symbols
from market.models import Candle
from market.history_store import CandleStore
from notifications.outbox import drain_outbox
from storage.repository import Repository
from strategies.models import FeatureSnapshot, SqueezeEpisode


class InfrastructureTests(unittest.TestCase):
    def test_bothost_scheduler_uses_4h_delay_at_boundary(self) -> None:
        before_boundary = datetime(2026, 1, 1, 3, 10, tzinfo=timezone.utc)
        ordinary_hour = datetime(2026, 1, 1, 4, 10, tzinfo=timezone.utc)
        self.assertEqual(
            orchestrator.next_cycle_at(before_boundary, 60, 90),
            datetime(2026, 1, 1, 4, 1, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            orchestrator.next_cycle_at(ordinary_hour, 60, 90),
            datetime(2026, 1, 1, 5, 1, tzinfo=timezone.utc),
        )

    def test_four_hour_boundary_is_serial_four_hour_then_one_hour(self) -> None:
        calls = []

        class FakeRunner:
            def __init__(self, settings, database):
                pass

            def scan(self, timeframe, **kwargs):
                calls.append(timeframe)
                return {}

        original = orchestrator.ImpulseRunner
        try:
            orchestrator.ImpulseRunner = FakeRunner
            orchestrator.run_cycle(now_ms=1_767_225_660_000, database="unused.db")  # 2026-01-01 00:01 UTC
        finally:
            orchestrator.ImpulseRunner = original
        self.assertEqual(calls, ["4h", "1h"])

    def test_non_boundary_runs_only_one_hour(self) -> None:
        calls = []

        class FakeRunner:
            def __init__(self, settings, database):
                pass

            def scan(self, timeframe, **kwargs):
                calls.append(timeframe)
                return {}

        original = orchestrator.ImpulseRunner
        try:
            orchestrator.ImpulseRunner = FakeRunner
            orchestrator.run_cycle(now_ms=1_767_229_260_000, database="unused.db")  # 2026-01-01 01:01 UTC
        finally:
            orchestrator.ImpulseRunner = original
        self.assertEqual(calls, ["1h"])

    def test_sqlite_wal_and_busy_timeout_are_enabled_per_connection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            repository = Repository(path)
            candles = CandleStore(path)
            with repository._connect() as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
            with candles._connect() as connection:
                self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 30000)

    def test_universe_excludes_non_crypto_usdt_perpetuals(self) -> None:
        instruments = [
            Instrument("BTCUSDT", "Trading", "USDT", "LinearPerpetual", None),
            Instrument("NEWCOINUSDT", "Trading", "USDT", "LinearPerpetual", None, "innovation"),
            Instrument("TSLAUSDT", "Trading", "USDT", "LinearPerpetual", None, "stock"),
            Instrument("AMGNUSDT", "Trading", "USDT", "LinearPerpetual", None, "stock"),
            Instrument("XAUUSDT", "Trading", "USDT", "LinearPerpetual", None, "commodity"),
            Instrument("RLUSDUSDT", "Trading", "USDT", "LinearPerpetual", None),
            Instrument("ETHBTCUSDT", "Trading", "USDT", "LinearPerpetual", None),
        ]
        self.assertEqual(eligible_symbols(instruments, ()), ["BTCUSDT", "NEWCOINUSDT"])

    def test_prepare_digest_and_early_batch_delivery_semantics(self) -> None:
        class FakeTelegram:
            enabled = True

            def __init__(self):
                self.calls = []

            def send(self, text, chart_path=None, reply_to_message_id=None):
                self.calls.append((text, reply_to_message_id))
                return {"ok": True, "result": {"message_id": len(self.calls) + 100}}

        with tempfile.TemporaryDirectory() as directory:
            repository = Repository(Path(directory) / "state.db")
            for index, symbol in enumerate(("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"), start=1):
                event = repository.get_or_create_event(
                    exchange="bybit", symbol=symbol, squeeze_anchor_time_ms=index, squeeze_percentile=.15,
                    minimum_bb_width=.01, minimum_bb_width_time_ms=0, now_ms=0, config_version="test",
                )
                signal_id = repository.record_signal(
                    event_id=event.event_id, signal_type="PREPARE", candle_time_ms=60_000, price=1,
                    breakout_level=None, extension_pct=None, extension_label=None, features_count=3, now_ms=60_000,
                )
                self.assertIsNotNone(signal_id)
                repository.transition_signal_and_enqueue(
                    event_id=event.event_id, now_ms=120_000, state="EARLY", signal_type="EARLY",
                    candle_time_ms=3_600_000, price=2, breakout_level=1, extension_pct=1,
                    extension_label="ранний", features_count=4, event_updates={"early_time_ms": 3_600_000},
                    payload=f"EARLY {symbol}", chart_path=None,
                )
            self.assertTrue(repository.queue_prepare_digest(4 * 3_600_000, 4))
            fake = FakeTelegram()
            sent, failed = drain_outbox(repository, fake, 4 * 3_600_000, early_batch_threshold=3)
            self.assertEqual((sent, failed), (5, 0))
            self.assertEqual(len(fake.calls), 2)
            self.assertTrue(fake.calls[0][0].startswith("EARLY batch"))
            self.assertTrue(fake.calls[1][0].startswith("PREPARE digest"))

            first_event_id = "bybit:AAAUSDT:1"
            repository.transition_signal_and_enqueue(
                event_id=first_event_id, now_ms=5 * 3_600_000, state="CONFIRMED", signal_type="CONFIRMED",
                candle_time_ms=5 * 3_600_000, price=3, breakout_level=1, extension_pct=2,
                extension_label="ранний", features_count=5, event_updates={"confirmed_time_ms": 5 * 3_600_000},
                payload="CONFIRMED AAAUSDT", chart_path=None, closed=True,
            )
            sent, failed = drain_outbox(repository, fake, 5 * 3_600_000, early_batch_threshold=3)
            self.assertEqual((sent, failed), (1, 0))
            self.assertEqual(fake.calls[-1], ("CONFIRMED AAAUSDT", 101))

            reopened = Repository(Path(directory) / "state.db")
            sent, failed = drain_outbox(reopened, fake, 5 * 3_600_000, early_batch_threshold=3)
            self.assertEqual((sent, failed), (0, 0))
            self.assertEqual(len(fake.calls), 3)

    def test_missed_one_hour_candles_are_processed_in_order_after_restart(self) -> None:
        processed = []
        settings = load_settings()
        with tempfile.TemporaryDirectory() as directory:
            repository = Repository(Path(directory) / "state.db")
            repository.set_cursor("BTCUSDT", "1h", 3_600_000)

            instance = runner_module.ImpulseRunner.__new__(runner_module.ImpulseRunner)
            instance.settings = settings
            instance.repository = repository
            instance.client = object()
            instance.charts_dir = "unused"

            class FakeMachine:
                def process(self, event, snapshot, now_ms, delivery_builder=None, feature_context=None):
                    processed.append(snapshot.candle_time_ms)
                    return []

            instance.machine = FakeMachine()
            one_hour = [Candle(index * 3_600_000, 1, 1, 1, 1, 1, 1) for index in range(5)]
            four_hour = [Candle(0, 1, 1, 1, 1, 1, 1)]
            episode = SqueezeEpisode(0, .15, .01, 0, .012, .011)
            snapshots = [
                FeatureSnapshot(
                    candle_time_ms=candle.start_ms, close=1, sma5=1, sma10=1, sma30=1, macd=1,
                    macd_signal=1, macd_histogram=0, rsi=50, base_high=1, distance_to_high_pct=0,
                    feature_a=False, feature_b=False, feature_c=False, feature_d=False, feature_e=False,
                    volume_ratio=1, minimum_episode_bb_width=.01, current_bb_width=.012,
                    previous_closed_4h_bb_width=.011,
                )
                for candle in one_hour
            ]
            original_features = runner_module.calculate_features
            original_squeezes = runner_module.calculate_squeezes
            original_episode_at = runner_module.squeeze_episode_at
            try:
                runner_module.calculate_features = lambda candles, current_settings: snapshots
                runner_module.calculate_squeezes = lambda candles, current_settings: []
                runner_module.squeeze_episode_at = lambda points, candles, at_ms, current_settings: episode
                instance._scan_1h("BTCUSDT", one_hour, four_hour, None, {}, 5 * 3_600_000, runner_module._empty_diagnostics())
            finally:
                runner_module.calculate_features = original_features
                runner_module.calculate_squeezes = original_squeezes
                runner_module.squeeze_episode_at = original_episode_at

            self.assertEqual(processed, [2 * 3_600_000, 3 * 3_600_000, 4 * 3_600_000])
            self.assertEqual(repository.get_cursor("BTCUSDT", "1h"), 4 * 3_600_000)
