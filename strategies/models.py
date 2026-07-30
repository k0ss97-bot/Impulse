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
    local_high_20: float | None
    distance_to_high_pct: float | None
    feature_a: bool
    feature_b: bool
    feature_c: bool
    feature_d: bool
    feature_e: bool
    volume_ratio: float | None

    @property
    def features_count(self) -> int:
        return sum((self.feature_a, self.feature_b, self.feature_c, self.feature_d, self.feature_e))

    @property
    def breakout(self) -> bool:
        return self.local_high_20 is not None and self.close > self.local_high_20


@dataclass(frozen=True)
class SqueezePoint:
    candle_time_ms: int
    bb_width: float
    percentile: float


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
