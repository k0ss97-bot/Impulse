from __future__ import annotations

from collections.abc import Sequence
from math import sqrt
from statistics import median

from ignition.config import BollingerConfig
from ignition.models import BBPoint
from market.models import Candle


FOUR_HOURS_MS = 4 * 60 * 60 * 1000
FIVE_MINUTES_MS = 5 * 60 * 1000


def bollinger_value(closes: Sequence[float], period: int = 20, multiplier: float = 2.0, ddof: int = 0) -> tuple[float, float, float, float]:
    if len(closes) < period:
        raise ValueError(f"need at least {period} closes")
    if ddof < 0 or ddof >= period:
        raise ValueError("ddof must be non-negative and smaller than period")
    window = list(closes[-period:])
    middle = sum(window) / period
    variance = sum((value - middle) ** 2 for value in window) / (period - ddof)
    deviation = sqrt(variance)
    upper = middle + multiplier * deviation
    lower = middle - multiplier * deviation
    width = (upper - lower) / middle if middle else 0.0
    return middle, upper, lower, width


def bb_widths(candles: Sequence[Candle], config: BollingerConfig) -> list[float | None]:
    closes = [candle.close for candle in candles]
    result: list[float | None] = []
    for index in range(len(closes)):
        if index + 1 < config.period:
            result.append(None)
        else:
            result.append(bollinger_value(closes[: index + 1], config.period, config.std_multiplier, config.ddof)[3])
    return result


def causal_bb_points(candles: Sequence[Candle], config: BollingerConfig) -> list[BBPoint | None]:
    """Calculate percentiles using prior closed 4H widths only (no current/future leakage)."""
    widths = bb_widths(candles, config)
    observed: list[float] = []
    result: list[BBPoint | None] = []
    for candle, width in zip(candles, widths):
        if width is None:
            result.append(None)
            continue
        history = observed[-config.percentile_lookback_4h_bars :]
        if not history:
            result.append(None)
        else:
            result.append(BBPoint(
                time_ms=candle.start_ms,
                width=width,
                percentile=sum(item <= width for item in history) / len(history),
                median_lookback=median(history),
            ))
        observed.append(width)
    return result


def project_4h_candle(closed_5m: Sequence[Candle], bucket_start_ms: int) -> Candle:
    bucket = [
        candle for candle in closed_5m
        if bucket_start_ms <= candle.start_ms < bucket_start_ms + FOUR_HOURS_MS
    ]
    if not bucket:
        raise ValueError("no closed 5M candles in projected 4H bucket")
    ordered = sorted(bucket, key=lambda item: item.start_ms)
    return Candle(
        start_ms=bucket_start_ms,
        open=ordered[0].open,
        high=max(item.high for item in ordered),
        low=min(item.low for item in ordered),
        close=ordered[-1].close,
        volume=sum(item.volume for item in ordered),
        turnover=sum(item.turnover for item in ordered),
    )


def projected_4h_bb_width(closed_4h: Sequence[Candle], projected: Candle, config: BollingerConfig) -> float:
    prior = [candle.close for candle in closed_4h if candle.start_ms < projected.start_ms]
    closes = prior[-(config.period - 1) :] + [projected.close]
    return bollinger_value(closes, config.period, config.std_multiplier, config.ddof)[3]


def expansion_ratio(projected_width: float, minimum_episode_width: float) -> float:
    if minimum_episode_width <= 0:
        raise ValueError("minimum episode width must be positive")
    return projected_width / minimum_episode_width

