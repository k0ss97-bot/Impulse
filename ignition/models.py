from __future__ import annotations

from dataclasses import dataclass, field


ACTIVE_STATES = {"SQUEEZE_ACTIVE", "RELEASE_STARTED", "IGNITION_UP", "IGNITION_DOWN", "FALSE_BREAKOUT_UP", "FALSE_BREAKOUT_DOWN"}
FINAL_STATES = {"CONFIRMED_UP", "CONFIRMED_DOWN", "EXPIRED"}


@dataclass(frozen=True)
class BBPoint:
    time_ms: int
    width: float
    percentile: float
    median_lookback: float


@dataclass
class SqueezeEpisode:
    episode_id: str
    exchange: str
    symbol: str
    episode_start_time: int
    last_squeeze_time: int
    minimum_bb_width: float
    minimum_bb_width_time: int
    minimum_percentile: float
    median_bb_width_lookback: float
    compression_ratio: float
    duration_4h_bars: int
    duration_hours: float
    squeeze_high: float | None = None
    squeeze_low: float | None = None
    body_high: float | None = None
    body_low: float | None = None
    range_pct: float | None = None
    frozen_high: float | None = None
    frozen_low: float | None = None
    release_start_time: int | None = None
    state: str = "SQUEEZE_ACTIVE"
    closed_at: int | None = None
    close_reason: str | None = None
    ignition_up_time: int | None = None
    ignition_down_time: int | None = None
    confirmed_up_time: int | None = None
    confirmed_down_time: int | None = None
    false_breakout_up_time: int | None = None
    false_breakout_down_time: int | None = None
    previous_projected_width: float | None = None
    reset_bars: int = 0
    confirmation_checked_up: bool = False
    confirmation_checked_down: bool = False
    config_hash: str = ""
    code_commit: str = ""

    @property
    def squeeze_class(self) -> str:
        if self.minimum_percentile <= 0.05:
            return "EXTREME"
        if self.minimum_percentile <= 0.10:
            return "STRONG"
        return "MODERATE"

    @property
    def has_ignition(self) -> bool:
        return self.ignition_up_time is not None or self.ignition_down_time is not None

    def update_range(self, open_: float, high: float, low: float, close: float) -> None:
        if self.release_start_time is not None:
            return
        self.squeeze_high = high if self.squeeze_high is None else max(self.squeeze_high, high)
        self.squeeze_low = low if self.squeeze_low is None else min(self.squeeze_low, low)
        candle_body_high = max(open_, close)
        candle_body_low = min(open_, close)
        self.body_high = candle_body_high if self.body_high is None else max(self.body_high, candle_body_high)
        self.body_low = candle_body_low if self.body_low is None else min(self.body_low, candle_body_low)
        middle = ((self.squeeze_high or 0) + (self.squeeze_low or 0)) / 2
        self.range_pct = ((self.squeeze_high - self.squeeze_low) / middle * 100) if middle else None


@dataclass(frozen=True)
class IgnitionSignal:
    signal_id: str
    episode_id: str
    exchange: str
    symbol: str
    direction: str
    signal_type: str
    signal_time: int
    signal_price: float
    boundary_price: float
    breakout_pct: float
    expansion_ratio: float
    squeeze_class: str
    minimum_percentile: float
    compression_ratio: float
    duration_hours: float


@dataclass(frozen=True)
class Transition:
    episode: SqueezeEpisode
    signals: tuple[IgnitionSignal, ...] = field(default_factory=tuple)

