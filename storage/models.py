from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ImpulseEvent:
    event_id: str
    exchange: str
    symbol: str
    squeeze_anchor_time_ms: int
    squeeze_percentile: float
    minimum_bb_width: float | None
    minimum_bb_width_time_ms: int | None
    state: str
    prepare_time_ms: int | None
    early_time_ms: int | None
    confirmed_time_ms: int | None
    breakout_level: float | None
    prepare_skipped_same_bar: bool
    close_reason: str | None


@dataclass(frozen=True)
class OutboxItem:
    notification_id: str
    idempotency_key: str
    signal_id: str
    event_id: str
    signal_type: str
    candle_time_ms: int
    payload: str
    chart_path: str | None
    attempts: int
    telegram_message_id: int | None = None
