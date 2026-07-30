from __future__ import annotations

from statistics import median

from config.settings import Settings
from indicators.macd import macd
from indicators.moving_averages import sma
from indicators.rsi import rsi_wilder
from market.models import Candle
from strategies.models import FeatureSnapshot


def calculate_features(candles: list[Candle], settings: Settings) -> list[FeatureSnapshot]:
    """Calculate A–E causally on sequentially closed one-hour candles."""
    closes = [candle.close for candle in candles]
    volumes = [candle.volume for candle in candles]
    sma5 = sma(closes, settings.moving_averages.fast)
    sma10 = sma(closes, settings.moving_averages.middle)
    sma30 = sma(closes, settings.moving_averages.slow)
    macd_line, signal_line, histogram = macd(
        closes, settings.macd.fast, settings.macd.slow, settings.macd.signal
    )
    rsi = rsi_wilder(closes, settings.rsi.period)
    snapshots: list[FeatureSnapshot] = []

    for index, candle in enumerate(candles):
        local_high = (
            max(item.high for item in candles[index - settings.local_high.lookback_1h : index])
            if index >= settings.local_high.lookback_1h
            else None
        )
        distance = None
        if local_high:
            distance = max(0.0, (local_high - candle.close) / local_high * 100)

        a = _feature_a(macd_line, histogram, index, settings.macd.comparison_bars,
                       settings.macd.min_histogram_improvements)
        b = _feature_b(rsi, index, settings.rsi.min_value, settings.rsi.comparison_bars,
                       settings.rsi.min_improvements)
        c = sma30[index] is not None and candle.close > sma30[index]
        d = _feature_d(sma5, sma10, sma30, index)
        e = local_high is not None and candle.close >= local_high * (
            1 - settings.local_high.prepare_distance_max_pct / 100
        )
        volume_ratio = _volume_ratio(volumes, index)
        snapshots.append(
            FeatureSnapshot(
                candle_time_ms=candle.start_ms,
                close=candle.close,
                sma5=sma5[index], sma10=sma10[index], sma30=sma30[index],
                macd=macd_line[index], macd_signal=signal_line[index],
                macd_histogram=histogram[index], rsi=rsi[index], local_high_20=local_high,
                distance_to_high_pct=distance, feature_a=a, feature_b=b, feature_c=c,
                feature_d=d, feature_e=e, volume_ratio=volume_ratio,
            )
        )
    return snapshots


def _feature_a(
    line: list[float | None], histogram: list[float | None], index: int,
    comparison_bars: int, required_improvements: int,
) -> bool:
    if index < comparison_bars or line[index] is None or line[index - comparison_bars] is None:
        return False
    a1 = line[index] > line[index - comparison_bars]
    transitions = [
        histogram[position] is not None and histogram[position - 1] is not None
        and histogram[position] > histogram[position - 1]
        for position in range(index - comparison_bars + 1, index + 1)
    ]
    return a1 or sum(transitions) >= required_improvements


def _feature_b(
    values: list[float | None], index: int, minimum: float,
    comparison_bars: int, required_improvements: int,
) -> bool:
    if index < comparison_bars or values[index] is None or values[index] < minimum:
        return False
    improvements = [
        values[position] is not None and values[position - 1] is not None
        and values[position] > values[position - 1]
        for position in range(index - comparison_bars + 1, index + 1)
    ]
    return sum(improvements) >= required_improvements


def _feature_d(
    sma5: list[float | None], sma10: list[float | None], sma30: list[float | None], index: int
) -> bool:
    if index == 0 or any(value is None for value in (sma5[index], sma10[index], sma30[index],
                                                      sma5[index - 1], sma10[index - 1])):
        return False
    d1 = sma5[index] > sma5[index - 1]
    d2 = sma5[index] >= sma10[index] or (sma10[index] - sma5[index]) < (
        sma10[index - 1] - sma5[index - 1]
    )
    d3 = max(sma5[index], sma10[index]) > sma30[index]
    return d1 and d2 and d3


def _volume_ratio(volumes: list[float], index: int, lookback: int = 20) -> float | None:
    if index < lookback:
        return None
    baseline = median(volumes[index - lookback : index])
    return volumes[index] / baseline if baseline > 0 else None
