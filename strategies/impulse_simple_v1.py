from __future__ import annotations

from config.settings import Settings
from indicators.bollinger import bollinger_bands, causal_percentile
from market.models import Candle
from strategies.models import SqueezeEpisode, SqueezePoint


FOUR_HOUR_MS = 4 * 60 * 60 * 1000


def calculate_squeezes(candles: list[Candle], settings: Settings) -> list[SqueezePoint | None]:
    """Return causal 4H BB observations; episode membership is decided separately."""
    closes = [candle.close for candle in candles]
    _, _, _, widths = bollinger_bands(
        closes, settings.bollinger.period, settings.bollinger.std_multiplier, settings.bollinger.ddof
    )
    percentiles = causal_percentile(
        widths, settings.bollinger.percentile_lookback_4h, settings.bollinger.percentile_min_history_4h,
    )
    return [
        SqueezePoint(candle.start_ms, width, percentile)
        if width is not None and percentile is not None else None
        for candle, width, percentile in zip(candles, widths, percentiles)
    ]


def squeeze_episode_at(
    points: list[SqueezePoint | None], four_hour_candles: list[Candle], at_ms: int, settings: Settings,
) -> SqueezeEpisode | None:
    """Return the active causal episode at ``at_ms``.

    An episode opens when at least two of the most recent three *closed* 4H
    candles are at or below the configured percentile.  It cannot reopen until
    two consecutive closed 4H candles are above the reset percentile.
    """
    closed = [i for i, candle in enumerate(four_hour_candles) if candle.start_ms + FOUR_HOUR_MS <= at_ms]
    if not closed:
        return None
    return calculate_episode_series(points, four_hour_candles, settings)[closed[-1]]


def calculate_episode_series(
    points: list[SqueezePoint | None], four_hour_candles: list[Candle], settings: Settings,
) -> list[SqueezeEpisode | None]:
    """Causally materialize the episode visible after each 4H candle closes."""
    active_start: int | None = None
    active_min_index: int | None = None
    reset_run = 0
    result: list[SqueezeEpisode | None] = []

    for index in range(len(four_hour_candles)):
        point = points[index]
        if point is None:
            result.append(None if active_start is None else _episode(points, active_start, active_min_index, index))
            continue
        wide_reset = point.percentile > settings.bollinger.squeeze_reset_percentile_min

        if active_start is None:
            window = [candidate for candidate in range(max(0, index - settings.bollinger.squeeze_window_4h + 1), index + 1)
                      if points[candidate] is not None]
            qualifying = [candidate for candidate in window if points[candidate].percentile <= settings.bollinger.squeeze_percentile_max]
            if len(qualifying) >= settings.bollinger.squeeze_bars_required:
                active_start = qualifying[0]
                active_min_index = min(
                    range(active_start, index + 1), key=lambda candidate: points[candidate].bb_width
                )
                reset_run = 0
            result.append(None if active_start is None else _episode(points, active_start, active_min_index, index))
            continue

        if active_min_index is None or point.bb_width < points[active_min_index].bb_width:
            active_min_index = index
        reset_run = reset_run + 1 if wide_reset else 0
        if reset_run >= 2:
            active_start = None
            active_min_index = None
            reset_run = 0
        result.append(None if active_start is None else _episode(points, active_start, active_min_index, index))

    return result


def _episode(
    points: list[SqueezePoint | None], active_start: int, active_min_index: int | None, current_index: int,
) -> SqueezeEpisode | None:
    current = points[current_index]
    if active_min_index is None or current is None:
        return None
    previous = points[current_index - 1] if current_index > 0 else None
    start = points[active_start]
    minimum = points[active_min_index]
    return SqueezeEpisode(
        start_time_ms=start.candle_time_ms,
        start_percentile=start.percentile,
        minimum_bb_width=minimum.bb_width,
        minimum_bb_width_time_ms=minimum.candle_time_ms,
        current_bb_width=current.bb_width,
        previous_closed_bb_width=previous.bb_width if previous is not None else None,
    )
