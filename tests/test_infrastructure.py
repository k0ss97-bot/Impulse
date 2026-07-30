from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import orchestrator
from market.history_store import CandleStore
from storage.repository import Repository


class InfrastructureTests(unittest.TestCase):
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
