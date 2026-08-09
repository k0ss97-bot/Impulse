from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path

from market.models import Candle
from market.validators import closed_candles, timeframe_ms


class CandleStore:
    """Local OHLCV cache keyed by source, symbol and interval."""

    def __init__(self, path: str | Path = "data/impulse_simple.db") -> None:
        self.path = Path(path)
        self._write_lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ohlcv_cache (
                    source TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    start_ms INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    turnover REAL NOT NULL,
                    PRIMARY KEY (source, symbol, interval, start_ms)
                )
                """
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS instrument_cache (
                    exchange TEXT NOT NULL, exchange_symbol TEXT NOT NULL, normalized_symbol TEXT NOT NULL,
                    active INTEGER NOT NULL, quote TEXT NOT NULL, asset_type TEXT NOT NULL,
                    launch_time_ms INTEGER, updated_at INTEGER NOT NULL,
                    PRIMARY KEY(exchange, exchange_symbol)
                )"""
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def put_many(self, source: str, symbol: str, interval: str, candles: list[Candle]) -> None:
        if not candles:
            return
        with self._write_lock:
            with self._connect() as conn:
                conn.executemany(
                """
                INSERT INTO ohlcv_cache (
                    source, symbol, interval, start_ms, open, high, low, close, volume, turnover
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source, symbol, interval, start_ms) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume, turnover=excluded.turnover
                """,
                    [
                        (source, symbol, interval, candle.start_ms, candle.open, candle.high, candle.low,
                         candle.close, candle.volume, candle.turnover)
                        for candle in candles
                    ],
                )

    def get(self, source: str, symbol: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT start_ms, open, high, low, close, volume, turnover
                FROM ohlcv_cache
                WHERE source=? AND symbol=? AND interval=? AND start_ms BETWEEN ? AND ?
                ORDER BY start_ms ASC
                """,
                (source, symbol, interval, start_ms, end_ms),
            ).fetchall()
        return [
            Candle(
                start_ms=row["start_ms"], open=row["open"], high=row["high"], low=row["low"],
                close=row["close"], volume=row["volume"], turnover=row["turnover"]
            )
            for row in rows
        ]

    def missing_start_times(
        self, source: str, symbol: str, interval: str, start_ms: int, end_ms: int
    ) -> list[int]:
        expected = set(range(start_ms, end_ms + 1, timeframe_ms(interval)))
        actual = {candle.start_ms for candle in self.get(source, symbol, interval, start_ms, end_ms)}
        return sorted(expected - actual)

    def get_closed(
        self, source: str, symbol: str, interval: str, start_ms: int, end_ms: int, now_ms: int
    ) -> list[Candle]:
        return closed_candles(self.get(source, symbol, interval, start_ms, end_ms), interval, now_ms)
