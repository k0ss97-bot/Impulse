from __future__ import annotations

from collections.abc import Sequence

from indicators.moving_averages import ema


def macd(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    if fast >= slow:
        raise ValueError("MACD fast period must be smaller than slow period")
    fast_line = ema(closes, fast)
    slow_line = ema(closes, slow)
    line = [fast_value - slow_value for fast_value, slow_value in zip(fast_line, slow_line)]
    signal_line = ema([value for value in line if value is not None], signal)
    histogram = [value - signal_value for value, signal_value in zip(line, signal_line)]
    return line, signal_line, histogram
