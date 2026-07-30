from __future__ import annotations

from collections.abc import Sequence


def sma(values: Sequence[float], period: int) -> list[float | None]:
    if period <= 0:
        raise ValueError("period must be positive")
    output: list[float | None] = []
    running = 0.0
    for index, value in enumerate(values):
        running += value
        if index >= period:
            running -= values[index - period]
        output.append(running / period if index >= period - 1 else None)
    return output


def ema(values: Sequence[float], period: int) -> list[float | None]:
    """Causal EMA seeded at the first observation, used only by MACD."""
    if period <= 0:
        raise ValueError("period must be positive")
    if not values:
        return []
    alpha = 2.0 / (period + 1)
    output: list[float | None] = []
    previous = float(values[0])
    for value in values:
        previous = previous + alpha * (float(value) - previous)
        output.append(previous)
    return output
