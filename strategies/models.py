from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


SignalType = Literal["PREPARE", "EARLY", "CONFIRMED"]


@dataclass(frozen=True)
class FeatureSnapshot:
    candle_time_ms: int
    close: float
    sma5: float | None
    sma10: float | None
    sma30: float | None
    macd: float | None
    macd_signal: float | None
    macd_histogram: float | None
    rsi: float | None
    base_high: float | None
    distance_to_high_pct: float | None
    feature_a: bool
    feature_b: bool
    feature_c: bool
    feature_d: bool
    feature_e: bool
    volume_ratio: float | None
    minimum_episode_bb_width: float | None = None
    current_bb_width: float | None = None
    previous_closed_4h_bb_width: float | None = None

    @property
    def features_count(self) -> int:
        return sum((self.feature_a, self.feature_b, self.feature_c, self.feature_d, self.feature_e))

    @property
    def breakout(self) -> bool:
        return self.base_high is not None and self.close > self.base_high


@dataclass(frozen=True)
class SqueezePoint:
    candle_time_ms: int
    bb_width: float
    percentile: float


@dataclass(frozen=True)
class SqueezeEpisode:
    """One causal multi-bar squeeze episode, keyed by its first qualifying 4H candle."""
    start_time_ms: int
    start_percentile: float
    minimum_bb_width: float
    minimum_bb_width_time_ms: int
    current_bb_width: float
    previous_closed_bb_width: float | None


@dataclass(frozen=True)
class EventAction:
    signal_type: SignalType
    event_id: str
    candle_time_ms: int
    price: float
    breakout_level: float | None
    extension_pct: float | None
    extension_label: str | None
    features: FeatureSnapshot
    prepare_skipped_same_bar: bool = False
