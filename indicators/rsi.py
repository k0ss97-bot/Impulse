from __future__ import annotations

from collections.abc import Sequence


def rsi_wilder(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder RSI using RMA after the initial simple average of gains/losses."""
    if period <= 0:
        raise ValueError("period must be positive")
    output: list[float | None] = [None] * len(closes)
    if len(closes) <= period:
        return output
    gains = [0.0]
    losses = [0.0]
    for previous, current in zip(closes, closes[1:]):
        change = current - previous
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    average_gain = sum(gains[1 : period + 1]) / period
    average_loss = sum(losses[1 : period + 1]) / period
    output[period] = _to_rsi(average_gain, average_loss)
    for index in range(period + 1, len(closes)):
        average_gain = (average_gain * (period - 1) + gains[index]) / period
        average_loss = (average_loss * (period - 1) + losses[index]) / period
        output[index] = _to_rsi(average_gain, average_loss)
    return output


def _to_rsi(average_gain: float, average_loss: float) -> float:
    if average_loss == 0:
        return 100.0
    ratio = average_gain / average_loss
    return 100.0 - 100.0 / (1.0 + ratio)
