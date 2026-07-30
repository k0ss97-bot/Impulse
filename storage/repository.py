from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from storage.models import ImpulseEvent, OutboxItem
from strategies.models import FeatureSnapshot


class Repository:
    """Crash-safe SQLite persistence. All send de-duplication is database backed."""

    def __init__(self, path: str | Path = "data/impulse_simple.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS scan_runs (
                    id TEXT PRIMARY KEY, started_at_ms INTEGER NOT NULL, finished_at_ms INTEGER,
                    timeframe TEXT NOT NULL, universe_size INTEGER NOT NULL, data_ok INTEGER NOT NULL,
                    errors_count INTEGER NOT NULL, status TEXT NOT NULL, config_version TEXT NOT NULL,
                    diagnostics_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS impulse_events (
                    event_id TEXT PRIMARY KEY, exchange TEXT NOT NULL, symbol TEXT NOT NULL,
                    squeeze_anchor_time_ms INTEGER NOT NULL, squeeze_percentile REAL NOT NULL,
                    minimum_bb_width REAL, minimum_bb_width_time_ms INTEGER,
                    state TEXT NOT NULL, prepare_time_ms INTEGER, early_time_ms INTEGER,
                    confirmed_time_ms INTEGER, breakout_level REAL, prepare_skipped_same_bar INTEGER NOT NULL DEFAULT 0,
                    created_at_ms INTEGER NOT NULL, updated_at_ms INTEGER NOT NULL, closed_at_ms INTEGER,
                    close_reason TEXT, config_version TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_impulse_events_symbol ON impulse_events(symbol, squeeze_anchor_time_ms);
                CREATE TABLE IF NOT EXISTS feature_snapshots (
                    event_id TEXT NOT NULL, candle_time_ms INTEGER NOT NULL, close REAL NOT NULL,
                    sma5 REAL, sma10 REAL, sma30 REAL, macd REAL, macd_signal REAL, macd_histogram REAL, rsi REAL,
                    base_high REAL, distance_to_high_pct REAL, feature_a INTEGER NOT NULL, feature_b INTEGER NOT NULL,
                    feature_c INTEGER NOT NULL, feature_d INTEGER NOT NULL, feature_e INTEGER NOT NULL,
                    features_count INTEGER NOT NULL, volume_ratio REAL, oi_change_1h REAL, oi_change_4h REAL,
                    funding REAL, btc_return_4h REAL, minimum_episode_bb_width REAL, current_bb_width REAL,
                    previous_closed_4h_bb_width REAL, PRIMARY KEY(event_id, candle_time_ms)
                );
                CREATE TABLE IF NOT EXISTS signals (
                    signal_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, signal_type TEXT NOT NULL,
                    candle_time_ms INTEGER NOT NULL, price REAL NOT NULL, breakout_level REAL, extension_pct REAL,
                    extension_label TEXT, features_count INTEGER NOT NULL, telegram_status TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL, UNIQUE(event_id, signal_type)
                );
                CREATE INDEX IF NOT EXISTS idx_signals_time ON signals(candle_time_ms);
                CREATE TABLE IF NOT EXISTS notification_outbox (
                    notification_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, signal_id TEXT NOT NULL UNIQUE,
                    payload TEXT NOT NULL, chart_path TEXT, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
                    next_retry_at_ms INTEGER NOT NULL, sent_at_ms INTEGER, status TEXT NOT NULL,
                    telegram_message_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS prepare_digests (
                    bucket_start_ms INTEGER PRIMARY KEY, bucket_end_ms INTEGER NOT NULL,
                    notification_id TEXT, queued_at_ms INTEGER NOT NULL, sent_at_ms INTEGER
                );
                CREATE TABLE IF NOT EXISTS health_reports (
                    report_day TEXT PRIMARY KEY, payload TEXT NOT NULL, queued_at_ms INTEGER NOT NULL, sent_at_ms INTEGER
                );
                CREATE TABLE IF NOT EXISTS symbol_scan_cursors (
                    symbol TEXT NOT NULL, timeframe TEXT NOT NULL, candle_time_ms INTEGER NOT NULL,
                    PRIMARY KEY(symbol, timeframe)
                );
                """
            )
            self._ensure_column(conn, "impulse_events", "minimum_bb_width", "REAL")
            self._ensure_column(conn, "impulse_events", "minimum_bb_width_time_ms", "INTEGER")
            self._ensure_column(conn, "feature_snapshots", "base_high", "REAL")
            self._ensure_column(conn, "feature_snapshots", "minimum_episode_bb_width", "REAL")
            self._ensure_column(conn, "feature_snapshots", "current_bb_width", "REAL")
            self._ensure_column(conn, "feature_snapshots", "previous_closed_4h_bb_width", "REAL")
            self._ensure_column(conn, "notification_outbox", "telegram_message_id", "INTEGER")

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def begin_scan(self, timeframe: str, universe_size: int, started_at_ms: int, config_version: str) -> str:
        run_id = str(uuid.uuid4())
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO scan_runs(id, started_at_ms, timeframe, universe_size, data_ok, errors_count, status, config_version)
                   VALUES (?, ?, ?, ?, 0, 0, 'RUNNING', ?)""",
                (run_id, started_at_ms, timeframe, universe_size, config_version),
            )
        return run_id

    def finish_scan(
        self, run_id: str, finished_at_ms: int, data_ok: int, errors_count: int, diagnostics: dict[str, int]
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE scan_runs SET finished_at_ms=?, data_ok=?, errors_count=?, status='OK', diagnostics_json=?
                   WHERE id=?""",
                (finished_at_ms, data_ok, errors_count, json.dumps(diagnostics, sort_keys=True), run_id),
            )

    def get_or_create_event(
        self, *, exchange: str, symbol: str, squeeze_anchor_time_ms: int, squeeze_percentile: float,
        minimum_bb_width: float, minimum_bb_width_time_ms: int,
        now_ms: int, config_version: str
    ) -> ImpulseEvent:
        event_id = f"{exchange}:{symbol}:{squeeze_anchor_time_ms}"
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO impulse_events(
                    event_id, exchange, symbol, squeeze_anchor_time_ms, squeeze_percentile,
                    minimum_bb_width, minimum_bb_width_time_ms, state,
                    created_at_ms, updated_at_ms, config_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'SQUEEZE_ACTIVE', ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    minimum_bb_width=MIN(impulse_events.minimum_bb_width, excluded.minimum_bb_width),
                    minimum_bb_width_time_ms=CASE WHEN excluded.minimum_bb_width < impulse_events.minimum_bb_width
                        THEN excluded.minimum_bb_width_time_ms ELSE impulse_events.minimum_bb_width_time_ms END,
                    updated_at_ms=excluded.updated_at_ms""",
                (event_id, exchange, symbol, squeeze_anchor_time_ms, squeeze_percentile, minimum_bb_width,
                 minimum_bb_width_time_ms, now_ms, now_ms, config_version),
            )
        return self.get_event(event_id)

    def get_event(self, event_id: str) -> ImpulseEvent:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM impulse_events WHERE event_id=?", (event_id,)).fetchone()
        if row is None:
            raise KeyError(event_id)
        return _event_from_row(row)

    def update_event(self, event_id: str, now_ms: int, *, state: str | None = None,
                     prepare_time_ms: int | None = None, early_time_ms: int | None = None,
                     confirmed_time_ms: int | None = None, breakout_level: float | None = None,
                     prepare_skipped_same_bar: bool | None = None, close_reason: str | None = None,
                     closed: bool = False) -> None:
        fields: dict[str, Any] = {"updated_at_ms": now_ms}
        for name, value in {
            "state": state, "prepare_time_ms": prepare_time_ms, "early_time_ms": early_time_ms,
            "confirmed_time_ms": confirmed_time_ms, "breakout_level": breakout_level,
            "prepare_skipped_same_bar": int(prepare_skipped_same_bar) if prepare_skipped_same_bar is not None else None,
            "close_reason": close_reason,
        }.items():
            if value is not None:
                fields[name] = value
        if closed:
            fields["closed_at_ms"] = now_ms
        assignments = ", ".join(f"{column}=?" for column in fields)
        with self._connect() as conn:
            conn.execute(f"UPDATE impulse_events SET {assignments} WHERE event_id=?", (*fields.values(), event_id))

    def expire_stale_squeezes(self, now_ms: int, valid_hours: int) -> int:
        cutoff = now_ms - valid_hours * 60 * 60 * 1000
        with self._connect() as conn:
            cursor = conn.execute(
                """UPDATE impulse_events SET state='EXPIRED_SQUEEZE', close_reason='EXPIRED_SQUEEZE',
                   updated_at_ms=?, closed_at_ms=?
                   WHERE state IN ('SQUEEZE_ACTIVE', 'PREPARE') AND squeeze_anchor_time_ms<?""",
                (now_ms, now_ms, cutoff),
            )
        return max(0, cursor.rowcount)

    def record_feature_snapshot(
        self, event_id: str, snapshot: FeatureSnapshot, *, oi_change_1h: float | None = None,
        oi_change_4h: float | None = None, funding: float | None = None, btc_return_4h: float | None = None
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO feature_snapshots(
                    event_id,candle_time_ms,close,sma5,sma10,sma30,macd,macd_signal,macd_histogram,rsi,base_high,
                    distance_to_high_pct,feature_a,feature_b,feature_c,feature_d,feature_e,features_count,volume_ratio,
                    oi_change_1h,oi_change_4h,funding,btc_return_4h,minimum_episode_bb_width,current_bb_width,
                    previous_closed_4h_bb_width
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (event_id, snapshot.candle_time_ms, snapshot.close, snapshot.sma5, snapshot.sma10, snapshot.sma30,
                 snapshot.macd, snapshot.macd_signal, snapshot.macd_histogram, snapshot.rsi, snapshot.base_high,
                 snapshot.distance_to_high_pct, int(snapshot.feature_a), int(snapshot.feature_b), int(snapshot.feature_c),
                 int(snapshot.feature_d), int(snapshot.feature_e), snapshot.features_count, snapshot.volume_ratio,
                 oi_change_1h, oi_change_4h, funding, btc_return_4h, snapshot.minimum_episode_bb_width,
                 snapshot.current_bb_width, snapshot.previous_closed_4h_bb_width),
            )

    def record_signal(
        self, *, event_id: str, signal_type: str, candle_time_ms: int, price: float,
        breakout_level: float | None, extension_pct: float | None, extension_label: str | None,
        features_count: int, now_ms: int
    ) -> str | None:
        signal_id = str(uuid.uuid4())
        try:
            with self._connect() as conn:
                conn.execute(
                    """INSERT INTO signals(
                        signal_id,event_id,signal_type,candle_time_ms,price,breakout_level,extension_pct,
                        extension_label,features_count,telegram_status,created_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)""",
                    (signal_id, event_id, signal_type, candle_time_ms, price, breakout_level, extension_pct,
                     extension_label, features_count, now_ms),
                )
        except sqlite3.IntegrityError:
            return None
        return signal_id

    def transition_signal_and_enqueue(
        self, *, event_id: str, now_ms: int, state: str, signal_type: str, candle_time_ms: int,
        price: float, breakout_level: float | None, extension_pct: float | None, extension_label: str | None,
        features_count: int, event_updates: dict[str, Any], payload: str | None = None,
        chart_path: str | None = None, closed: bool = False,
    ) -> bool:
        """Atomically persist a transition, its de-duplicated signal, and its outbox row.

        Replay passes no payload, so it uses the same transition/signal rules without delivery.
        """
        signal_id = str(uuid.uuid4())
        notification_id = str(uuid.uuid4())
        fields: dict[str, Any] = {"state": state, "updated_at_ms": now_ms, **event_updates}
        if closed:
            fields["closed_at_ms"] = now_ms
        assignments = ", ".join(f"{column}=?" for column in fields)
        with self._connect() as conn:
            conn.execute(f"UPDATE impulse_events SET {assignments} WHERE event_id=?", (*fields.values(), event_id))
            inserted = conn.execute(
                """INSERT OR IGNORE INTO signals(
                    signal_id,event_id,signal_type,candle_time_ms,price,breakout_level,extension_pct,
                    extension_label,features_count,telegram_status,created_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (signal_id, event_id, signal_type, candle_time_ms, price, breakout_level, extension_pct,
                 extension_label, features_count, "PENDING" if payload is not None else "NOT_REQUESTED", now_ms),
            )
            if inserted.rowcount != 1:
                return False
            if payload is not None:
                conn.execute(
                    """INSERT INTO notification_outbox(
                        notification_id,idempotency_key,signal_id,payload,chart_path,next_retry_at_ms,status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')""",
                    (notification_id, f"{event_id}:{signal_type}", signal_id, payload, chart_path, now_ms),
                )
        return True

    def enqueue_notification(
        self, signal_id: str, event_id: str, signal_type: str, payload: str, chart_path: str | None, now_ms: int
    ) -> bool:
        notification_id = str(uuid.uuid4())
        try:
            with self._connect() as conn:
                conn.execute(
                    """INSERT INTO notification_outbox(
                        notification_id,idempotency_key,signal_id,payload,chart_path,next_retry_at_ms,status
                    ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')""",
                    (notification_id, f"{event_id}:{signal_type}", signal_id, payload, chart_path, now_ms),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def queue_prepare_digest(self, now_ms: int, interval_hours: int) -> bool:
        interval_ms = interval_hours * 60 * 60 * 1000
        bucket_end = (now_ms // interval_ms) * interval_ms
        bucket_start = bucket_end - interval_ms
        if bucket_start < 0:
            return False
        with self._connect() as conn:
            count = conn.execute(
                """SELECT COUNT(*) FROM signals
                   WHERE signal_type='PREPARE' AND candle_time_ms>=? AND candle_time_ms<?""",
                (bucket_start, bucket_end),
            ).fetchone()[0]
            if count == 0:
                return False
            notification_id = str(uuid.uuid4())
            try:
                conn.execute(
                    """INSERT INTO prepare_digests(bucket_start_ms,bucket_end_ms,notification_id,queued_at_ms)
                       VALUES (?, ?, ?, ?)""",
                    (bucket_start, bucket_end, notification_id, now_ms),
                )
            except sqlite3.IntegrityError:
                return False
            payload = self._format_prepare_digest(conn, bucket_start, bucket_end)
            conn.execute(
                """INSERT INTO notification_outbox(
                    notification_id,idempotency_key,signal_id,payload,chart_path,next_retry_at_ms,status
                ) VALUES (?, ?, ?, ?, NULL, ?, 'PENDING')""",
                (notification_id, f"PREPARE_DIGEST:{bucket_start}", notification_id, payload, now_ms),
            )
        return True

    def _format_prepare_digest(self, conn: sqlite3.Connection, bucket_start_ms: int, bucket_end_ms: int) -> str:
        rows = conn.execute(
            """SELECT e.symbol, s.candle_time_ms, s.price, s.features_count
               FROM signals s JOIN impulse_events e ON e.event_id=s.event_id
               WHERE s.signal_type='PREPARE' AND s.candle_time_ms>=? AND s.candle_time_ms<?
               ORDER BY s.candle_time_ms, e.symbol""",
            (bucket_start_ms, bucket_end_ms),
        ).fetchall()
        lines = [
            "PREPARE digest - Impulse Simple",
            f"Window UTC: {_utc(bucket_start_ms)} - {_utc(bucket_end_ms)}",
            f"Total PREPARE: {len(rows)}",
            "",
        ]
        for row in rows:
            lines.append(f"{_utc(row['candle_time_ms'])} {row['symbol']} price={row['price']:g} features={row['features_count']}/5")
        return "\n".join(lines)

    def due_outbox(self, now_ms: int, limit: int = 50) -> list[OutboxItem]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT o.*, s.signal_type, s.event_id, s.candle_time_ms FROM notification_outbox o
                   LEFT JOIN signals s ON s.signal_id=o.signal_id
                   WHERE o.status='PENDING' AND o.next_retry_at_ms<=?
                   ORDER BY o.next_retry_at_ms LIMIT ?""",
                (now_ms, limit),
            ).fetchall()
        return [
            OutboxItem(row["notification_id"], row["idempotency_key"], row["signal_id"],
                       row["event_id"] or "", row["signal_type"] or "DIGEST", int(row["candle_time_ms"] or 0),
                       row["payload"], row["chart_path"], row["attempts"], row["telegram_message_id"])
            for row in rows
        ]

    def mark_outbox_sent(self, notification_id: str, sent_at_ms: int, telegram_message_id: int | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE notification_outbox SET status='SENT', sent_at_ms=?, telegram_message_id=? WHERE notification_id=?",
                (sent_at_ms, telegram_message_id, notification_id),
            )
            conn.execute(
                """UPDATE signals SET telegram_status='SENT' WHERE signal_id=(
                    SELECT signal_id FROM notification_outbox WHERE notification_id=?
                )""", (notification_id,)
            )
            conn.execute(
                "UPDATE prepare_digests SET sent_at_ms=? WHERE notification_id=?",
                (sent_at_ms, notification_id),
            )

    def retry_outbox(self, notification_id: str, error: str, next_retry_at_ms: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE notification_outbox SET attempts=attempts+1,last_error=?,next_retry_at_ms=?
                   WHERE notification_id=?""", (error[:500], next_retry_at_ms, notification_id)
            )

    def early_message_id_for_event(self, event_id: str) -> int | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT o.telegram_message_id FROM notification_outbox o
                   JOIN signals s ON s.signal_id=o.signal_id
                   WHERE s.event_id=? AND s.signal_type='EARLY' AND o.status='SENT'
                   ORDER BY o.sent_at_ms DESC LIMIT 1""",
                (event_id,),
            ).fetchone()
        return None if row is None or row["telegram_message_id"] is None else int(row["telegram_message_id"])

    def list_signals(self, start_ms: int | None = None, end_ms: int | None = None) -> list[sqlite3.Row]:
        clause, params = "", []
        if start_ms is not None:
            clause += " WHERE candle_time_ms>=?"
            params.append(start_ms)
        if end_ms is not None:
            clause += " AND" if clause else " WHERE"
            clause += " candle_time_ms<=?"
            params.append(end_ms)
        with self._connect() as conn:
            return conn.execute(f"SELECT * FROM signals{clause} ORDER BY candle_time_ms", params).fetchall()

    def latest_scan_at(self, timeframe: str) -> int | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(finished_at_ms) AS latest FROM scan_runs WHERE timeframe=? AND status='OK'", (timeframe,)
            ).fetchone()
        return row["latest"] if row and row["latest"] is not None else None

    def get_cursor(self, symbol: str, timeframe: str) -> int | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT candle_time_ms FROM symbol_scan_cursors WHERE symbol=? AND timeframe=?",
                (symbol, timeframe),
            ).fetchone()
        return None if row is None else int(row["candle_time_ms"])

    def set_cursor(self, symbol: str, timeframe: str, candle_time_ms: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO symbol_scan_cursors(symbol,timeframe,candle_time_ms) VALUES (?, ?, ?)
                   ON CONFLICT(symbol,timeframe) DO UPDATE SET candle_time_ms=excluded.candle_time_ms""",
                (symbol, timeframe, candle_time_ms),
            )

    def diagnostics_since(self, start_ms: int) -> dict[str, int]:
        totals: dict[str, int] = {}
        with self._connect() as conn:
            rows = conn.execute("SELECT diagnostics_json FROM scan_runs WHERE started_at_ms>=?", (start_ms,)).fetchall()
        for row in rows:
            for key, value in json.loads(row["diagnostics_json"]).items():
                totals[key] = totals.get(key, 0) + int(value)
        return totals

    def queue_daily_health(self, report_day: str, payload: str, now_ms: int) -> bool:
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO health_reports(report_day,payload,queued_at_ms) VALUES (?, ?, ?)",
                    (report_day, payload, now_ms),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def mark_daily_health_sent(self, report_day: str, now_ms: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE health_reports SET sent_at_ms=? WHERE report_day=?", (now_ms, report_day))


def _utc(milliseconds: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def _event_from_row(row: sqlite3.Row) -> ImpulseEvent:
    return ImpulseEvent(
        event_id=row["event_id"], exchange=row["exchange"], symbol=row["symbol"],
        squeeze_anchor_time_ms=row["squeeze_anchor_time_ms"], squeeze_percentile=row["squeeze_percentile"],
        minimum_bb_width=row["minimum_bb_width"], minimum_bb_width_time_ms=row["minimum_bb_width_time_ms"],
        state=row["state"], prepare_time_ms=row["prepare_time_ms"], early_time_ms=row["early_time_ms"],
        confirmed_time_ms=row["confirmed_time_ms"], breakout_level=row["breakout_level"],
        prepare_skipped_same_bar=bool(row["prepare_skipped_same_bar"]), close_reason=row["close_reason"],
    )
