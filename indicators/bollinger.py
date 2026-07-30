from __future__ import annotations

from collections.abc import Sequence
from math import sqrt

from indicators.moving_averages import sma


def bollinger_bands(
    closes: Sequence[float],
    period: int = 20,
    std_multiplier: float = 2.0,
    ddof: int = 0,
) -> tuple[list[float | None], list[float | None], list[float | None], list[float | None]]:
    """Return middle, upper, lower and normalized width; std uses ddof=0 by default."""
    if ddof < 0 or ddof >= period:
        raise ValueError("ddof must be non-negative and smaller than period")
    middle = sma(closes, period)
    upper: list[float | None] = []
    lower: list[float | None] = []
    widths: list[float | None] = []
    for index, mean in enumerate(middle):
        if mean is None:
            upper.append(None)
            lower.append(None)
            widths.append(None)
            continue
        window = closes[index - period + 1 : index + 1]
        variance = sum((value - mean) ** 2 for value in window) / (period - ddof)
        deviation = sqrt(variance)
        band_upper = mean + std_multiplier * deviation
        band_lower = mean - std_multiplier * deviation
        upper.append(band_upper)
        lower.append(band_lower)
        widths.append((band_upper - band_lower) / mean if mean else None)
    return middle, upper, lower, widths


def causal_percentile(
    values: Sequence[float | None],
    lookback: int,
    min_history: int,
) -> list[float | None]:
    """Inclusive percentile of each value in its causal trailing sample.

    Ties count as less-or-equal; this makes a narrow flat band remain a valid squeeze.
    """
    if min_history <= 0 or lookback <= 0:
        raise ValueError("lookback and min_history must be positive")
    result: list[float | None] = []
    observed: list[float] = []
    for value in values:
        if value is not None:
            observed.append(value)
        sample = observed[-lookback:]
        if value is None or len(sample) < min_history:
            result.append(None)
        else:
            result.append(sum(item <= value for item in sample) / len(sample))
    return result
