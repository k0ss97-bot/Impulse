from __future__ import annotations

from config.settings import Settings
from indicators.bollinger import bollinger_bands, causal_percentile
from market.models import Candle
from strategies.models import SqueezePoint


def calculate_squeezes(candles: list[Candle], settings: Settings) -> list[SqueezePoint | None]:
    closes = [candle.close for candle in candles]
    _, _, _, widths = bollinger_bands(
        closes, settings.bollinger.period, settings.bollinger.std_multiplier, settings.bollinger.ddof
    )
    percentiles = causal_percentile(
        widths,
        settings.bollinger.percentile_lookback_4h,
        settings.bollinger.percentile_min_history_4h,
    )
    return [
        SqueezePoint(candle.start_ms, width, percentile)
        if width is not None and percentile is not None and percentile <= settings.bollinger.squeeze_percentile_max
        else None
        for candle, width, percentile in zip(candles, widths, percentiles)
    ]


def squeeze_anchor_at(
    squeezes: list[SqueezePoint | None], four_hour_candles: list[Candle], at_ms: int, settings: Settings
) -> SqueezePoint | None:
    """Return the latest eligible squeeze, without requiring narrow bands at the breakout."""
    closed_positions = [
        index for index, candle in enumerate(four_hour_candles)
        if candle.start_ms + 4 * 60 * 60 * 1000 <= at_ms
    ]
    if not closed_positions:
        return None
    first_recent_index = max(0, closed_positions[-1] - settings.bollinger.squeeze_recent_bars_4h + 1)
    eligible = [
        squeeze for index, (candle, squeeze) in enumerate(zip(four_hour_candles, squeezes))
        if index >= first_recent_index and index in closed_positions and squeeze is not None
        and at_ms - candle.start_ms <= settings.bollinger.squeeze_valid_hours * 60 * 60 * 1000
    ]
    return eligible[-1] if eligible else None
