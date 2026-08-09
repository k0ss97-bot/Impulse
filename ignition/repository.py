from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ignition.models import IgnitionSignal, SqueezeEpisode


class IgnitionRepository:
    """Single-writer, WAL-backed state and idempotent signal/outbox storage."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _migrate(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS squeeze_episodes (
                    episode_id TEXT PRIMARY KEY,
                    exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    episode_start_time INTEGER NOT NULL,
                    last_squeeze_time INTEGER NOT NULL,
                    minimum_bb_width REAL NOT NULL,
                    minimum_bb_width_time INTEGER NOT NULL,
                    minimum_percentile REAL NOT NULL,
                    median_bb_width_lookback REAL NOT NULL,
                    compression_ratio REAL NOT NULL,
                    duration_4h_bars INTEGER NOT NULL,
                    duration_hours REAL NOT NULL,
                    squeeze_high REAL,
                    squeeze_low REAL,
                    body_high REAL,
                    body_low REAL,
                    range_pct REAL,
                    frozen_high REAL,
                    frozen_low REAL,
                    release_start_time INTEGER,
                    state TEXT NOT NULL,
                    ignition_up_time INTEGER,
                    ignition_down_time INTEGER,
                    confirmed_up_time INTEGER,
                    confirmed_down_time INTEGER,
                    false_breakout_up_time INTEGER,
                    false_breakout_down_time INTEGER,
                    previous_projected_width REAL,
                    reset_bars INTEGER NOT NULL DEFAULT 0,
                    confirmation_checked_up INTEGER NOT NULL DEFAULT 0,
                    confirmation_checked_down INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    closed_at INTEGER,
                    close_reason TEXT,
                    config_hash TEXT NOT NULL,
                    code_commit TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_squeeze_active
                    ON squeeze_episodes(exchange, symbol, state);

                CREATE TABLE IF NOT EXISTS squeeze_snapshots (
                    episode_id TEXT NOT NULL,
                    timestamp INTEGER NOT NULL,
                    timeframe TEXT NOT NULL,
                    bb_width REAL,
                    bb_percentile REAL,
                    projected_4h_bb_width REAL,
                    expansion_ratio REAL,
                    price REAL,
                    squeeze_high REAL,
                    squeeze_low REAL,
                    state TEXT NOT NULL,
                    PRIMARY KEY(episode_id, timestamp, timeframe)
                );

                CREATE TABLE IF NOT EXISTS ignition_signals (
                    signal_id TEXT PRIMARY KEY,
                    episode_id TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    signal_time INTEGER NOT NULL,
                    signal_price REAL NOT NULL,
                    boundary_price REAL NOT NULL,
                    breakout_pct REAL NOT NULL,
                    expansion_ratio REAL NOT NULL,
                    squeeze_class TEXT NOT NULL,
                    minimum_percentile REAL NOT NULL,
                    compression_ratio REAL NOT NULL,
                    duration_hours REAL NOT NULL,
                    telegram_status TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(episode_id, direction, signal_type)
                );
                CREATE INDEX IF NOT EXISTS idx_ignition_signal_time ON ignition_signals(signal_time);

                CREATE TABLE IF NOT EXISTS signal_outcomes (
                    signal_id TEXT PRIMARY KEY,
                    return_15m REAL, return_1h REAL, return_4h REAL, return_12h REAL, return_24h REAL, return_72h REAL,
                    mfe_15m REAL, mfe_1h REAL, mfe_4h REAL, mfe_12h REAL, mfe_24h REAL, mfe_72h REAL,
                    mae_15m REAL, mae_1h REAL, mae_4h REAL, mae_12h REAL, mae_24h REAL, mae_72h REAL,
                    returned_inside_range INTEGER, false_breakout INTEGER,
                    time_to_2pct REAL, time_to_5pct REAL, time_to_10pct REAL, time_to_20pct REAL,
                    time_to_max_15m REAL, time_to_max_1h REAL, time_to_max_4h REAL,
                    time_to_max_12h REAL, time_to_max_24h REAL, time_to_max_72h REAL
                );

                CREATE TABLE IF NOT EXISTS ignition_outbox (
                    notification_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    signal_id TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL,
                    chart_path TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_retry_at INTEGER NOT NULL,
                    sent_at INTEGER,
                    telegram_message_id INTEGER,
                    status TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ignition_cursors (
                    exchange TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    candle_time INTEGER NOT NULL,
                    PRIMARY KEY(exchange, symbol, timeframe)
                );

                CREATE TABLE IF NOT EXISTS ignition_scan_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at INTEGER NOT NULL,
                    completed_at INTEGER,
                    timeframe TEXT NOT NULL,
                    exchange TEXT,
                    symbols_total INTEGER NOT NULL,
                    symbols_processed INTEGER NOT NULL DEFAULT 0,
                    api_errors INTEGER NOT NULL DEFAULT 0,
                    retries INTEGER NOT NULL DEFAULT 0,
                    elapsed_seconds REAL,
                    diagnostics_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            existing = {row[1] for row in connection.execute("PRAGMA table_info(signal_outcomes)")}
            for horizon in ("15m", "1h", "4h", "12h", "24h", "72h"):
                column = f"time_to_max_{horizon}"
                if column not in existing:
                    connection.execute(f"ALTER TABLE signal_outcomes ADD COLUMN {column} REAL")

    def save_episode(self, episode: SqueezeEpisode, now_ms: int) -> None:
        values = asdict(episode)
        columns = [
            "episode_id", "exchange", "symbol", "episode_start_time", "last_squeeze_time",
            "minimum_bb_width", "minimum_bb_width_time", "minimum_percentile", "median_bb_width_lookback",
            "compression_ratio", "duration_4h_bars", "duration_hours", "squeeze_high", "squeeze_low",
            "body_high", "body_low", "range_pct", "frozen_high", "frozen_low", "release_start_time", "state",
            "ignition_up_time", "ignition_down_time", "confirmed_up_time", "confirmed_down_time",
            "false_breakout_up_time", "false_breakout_down_time", "previous_projected_width", "reset_bars",
            "confirmation_checked_up", "confirmation_checked_down", "closed_at", "close_reason", "config_hash",
            "code_commit",
        ]
        payload = [values[column] for column in columns]
        payload[columns.index("confirmation_checked_up")] = int(episode.confirmation_checked_up)
        payload[columns.index("confirmation_checked_down")] = int(episode.confirmation_checked_down)
        insert_columns = columns + ["created_at", "updated_at"]
        update_columns = [column for column in columns if column != "episode_id"] + ["updated_at"]
        placeholders = ",".join("?" for _ in insert_columns)
        assignments = ",".join(f"{column}=excluded.{column}" for column in update_columns)
        with self._connect() as connection:
            connection.execute(
                f"INSERT INTO squeeze_episodes({','.join(insert_columns)}) VALUES({placeholders}) "
                f"ON CONFLICT(episode_id) DO UPDATE SET {assignments}",
                (*payload, now_ms, now_ms),
            )

    def get_episode(self, episode_id: str) -> SqueezeEpisode | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM squeeze_episodes WHERE episode_id=?", (episode_id,)).fetchone()
        return _episode(row) if row else None

    def active_episode(self, exchange: str, symbol: str) -> SqueezeEpisode | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM squeeze_episodes WHERE exchange=? AND symbol=? AND state!='EXPIRED'
                   ORDER BY episode_start_time DESC LIMIT 1""", (exchange, symbol),
            ).fetchone()
        return _episode(row) if row else None

    def latest_episode(self, exchange: str, symbol: str) -> SqueezeEpisode | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM squeeze_episodes WHERE exchange=? AND symbol=? ORDER BY episode_start_time DESC LIMIT 1",
                (exchange, symbol),
            ).fetchone()
        return _episode(row) if row else None

    def active_candidates(self) -> list[tuple[str, str]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT exchange,symbol FROM squeeze_episodes WHERE state!='EXPIRED' ORDER BY exchange,symbol"
            ).fetchall()
        return [(row["exchange"], row["symbol"]) for row in rows]

    def record_snapshot(
        self, episode: SqueezeEpisode, timestamp: int, timeframe: str, *, bb_width: float | None = None,
        bb_percentile: float | None = None, projected_width: float | None = None,
        expansion_ratio: float | None = None, price: float | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO squeeze_snapshots(
                    episode_id,timestamp,timeframe,bb_width,bb_percentile,projected_4h_bb_width,
                    expansion_ratio,price,squeeze_high,squeeze_low,state
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (episode.episode_id, timestamp, timeframe, bb_width, bb_percentile, projected_width,
                 expansion_ratio, price, episode.squeeze_high, episode.squeeze_low, episode.state),
            )

    def record_signal(self, signal: IgnitionSignal, now_ms: int, *, payload: str | None = None, chart_path: str | None = None) -> bool:
        telegram_status = "PENDING" if payload is not None else "NOT_REQUESTED"
        try:
            with self._connect() as connection:
                connection.execute(
                    """INSERT INTO ignition_signals(
                        signal_id,episode_id,exchange,symbol,direction,signal_type,signal_time,signal_price,
                        boundary_price,breakout_pct,expansion_ratio,squeeze_class,minimum_percentile,
                        compression_ratio,duration_hours,telegram_status,created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (signal.signal_id, signal.episode_id, signal.exchange, signal.symbol, signal.direction,
                     signal.signal_type, signal.signal_time, signal.signal_price, signal.boundary_price,
                     signal.breakout_pct, signal.expansion_ratio, signal.squeeze_class, signal.minimum_percentile,
                     signal.compression_ratio, signal.duration_hours, telegram_status, now_ms),
                )
                if payload is not None:
                    connection.execute(
                        """INSERT INTO ignition_outbox(
                            notification_id,idempotency_key,signal_id,payload,chart_path,next_retry_at,status
                        ) VALUES(?,?,?,?,?,?,'PENDING')""",
                        (str(uuid.uuid4()), signal.signal_id, signal.signal_id, payload, chart_path, now_ms),
                    )
        except sqlite3.IntegrityError:
            return False
        return True

    def set_outcome(self, signal_id: str, values: dict[str, Any]) -> None:
        columns = ["signal_id", *values.keys()]
        placeholders = ",".join("?" for _ in columns)
        assignments = ",".join(f"{column}=excluded.{column}" for column in values)
        with self._connect() as connection:
            connection.execute(
                f"INSERT INTO signal_outcomes({','.join(columns)}) VALUES({placeholders}) "
                f"ON CONFLICT(signal_id) DO UPDATE SET {assignments}",
                (signal_id, *values.values()),
            )

    def due_outbox(self, now_ms: int) -> list[sqlite3.Row]:
        with self._connect() as connection:
            return connection.execute(
                """SELECT * FROM ignition_outbox
                   WHERE sent_at IS NULL AND status='PENDING' AND next_retry_at<=?
                   ORDER BY next_retry_at, notification_id""", (now_ms,),
            ).fetchall()

    def mark_outbox_sent(self, notification_id: str, now_ms: int, message_id: int | None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE ignition_outbox SET sent_at=?,telegram_message_id=?,status='SENT' WHERE notification_id=? AND sent_at IS NULL",
                (now_ms, message_id, notification_id),
            )
            connection.execute(
                """UPDATE ignition_signals SET telegram_status='SENT'
                   WHERE signal_id=(SELECT signal_id FROM ignition_outbox WHERE notification_id=?)""",
                (notification_id,),
            )

    def retry_outbox(self, notification_id: str, error: str, next_retry_at: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE ignition_outbox SET attempts=attempts+1,last_error=?,next_retry_at=?,status='PENDING'
                   WHERE notification_id=? AND sent_at IS NULL""", (error[:1000], next_retry_at, notification_id),
            )

    def get_cursor(self, exchange: str, symbol: str, timeframe: str) -> int | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT candle_time FROM ignition_cursors WHERE exchange=? AND symbol=? AND timeframe=?",
                (exchange, symbol, timeframe),
            ).fetchone()
        return int(row["candle_time"]) if row else None

    def set_cursor(self, exchange: str, symbol: str, timeframe: str, candle_time: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO ignition_cursors(exchange,symbol,timeframe,candle_time) VALUES(?,?,?,?)
                   ON CONFLICT(exchange,symbol,timeframe) DO UPDATE SET candle_time=MAX(candle_time,excluded.candle_time)""",
                (exchange, symbol, timeframe, candle_time),
            )

    def begin_scan(self, timeframe: str, exchange: str | None, total: int, now_ms: int) -> str:
        run_id = str(uuid.uuid4())
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO ignition_scan_runs(run_id,started_at,timeframe,exchange,symbols_total) VALUES(?,?,?,?,?)",
                (run_id, now_ms, timeframe, exchange, total),
            )
        return run_id

    def finish_scan(self, run_id: str, now_ms: int, processed: int, errors: int, retries: int, elapsed: float, diagnostics: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE ignition_scan_runs SET completed_at=?,symbols_processed=?,api_errors=?,retries=?,
                   elapsed_seconds=?,diagnostics_json=? WHERE run_id=?""",
                (now_ms, processed, errors, retries, elapsed, json.dumps(diagnostics, sort_keys=True), run_id),
            )

    def table_rows(self, table: str) -> list[sqlite3.Row]:
        allowed = {"squeeze_episodes", "squeeze_snapshots", "ignition_signals", "signal_outcomes", "ignition_scan_runs"}
        if table not in allowed:
            raise ValueError(table)
        with self._connect() as connection:
            return connection.execute(f"SELECT * FROM {table}").fetchall()


def _episode(row: sqlite3.Row) -> SqueezeEpisode:
    return SqueezeEpisode(
        episode_id=row["episode_id"], exchange=row["exchange"], symbol=row["symbol"],
        episode_start_time=row["episode_start_time"], last_squeeze_time=row["last_squeeze_time"],
        minimum_bb_width=row["minimum_bb_width"], minimum_bb_width_time=row["minimum_bb_width_time"],
        minimum_percentile=row["minimum_percentile"], median_bb_width_lookback=row["median_bb_width_lookback"],
        compression_ratio=row["compression_ratio"], duration_4h_bars=row["duration_4h_bars"],
        duration_hours=row["duration_hours"], squeeze_high=row["squeeze_high"], squeeze_low=row["squeeze_low"],
        body_high=row["body_high"], body_low=row["body_low"], range_pct=row["range_pct"],
        frozen_high=row["frozen_high"], frozen_low=row["frozen_low"], release_start_time=row["release_start_time"],
        state=row["state"], closed_at=row["closed_at"], close_reason=row["close_reason"],
        ignition_up_time=row["ignition_up_time"], ignition_down_time=row["ignition_down_time"],
        confirmed_up_time=row["confirmed_up_time"], confirmed_down_time=row["confirmed_down_time"],
        false_breakout_up_time=row["false_breakout_up_time"], false_breakout_down_time=row["false_breakout_down_time"],
        previous_projected_width=row["previous_projected_width"], reset_bars=row["reset_bars"],
        confirmation_checked_up=bool(row["confirmation_checked_up"]),
        confirmation_checked_down=bool(row["confirmation_checked_down"]), config_hash=row["config_hash"],
        code_commit=row["code_commit"],
    )
