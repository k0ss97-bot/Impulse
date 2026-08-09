from __future__ import annotations

from market.models import Candle


def timeframe_ms(interval: str) -> int:
    if interval in {"5", "5m"}:
        return 5 * 60 * 1000
    if interval in {"15", "15m"}:
        return 15 * 60 * 1000
    if interval == "60":
        return 60 * 60 * 1000
    if interval in {"240", "4h"}:
        return 4 * 60 * 60 * 1000
    raise ValueError(f"unsupported interval: {interval}")


def closed_candles(candles: list[Candle], interval: str, now_ms: int) -> list[Candle]:
    span = timeframe_ms(interval)
    return [candle for candle in candles if candle.start_ms + span <= now_ms]


def validate_candles(candles: list[Candle], interval: str, minimum: int) -> list[str]:
    errors: list[str] = []
    if len(candles) < minimum:
        errors.append(f"need_at_least_{minimum}_bars")
        return errors
    span = timeframe_ms(interval)
    previous: int | None = None
    for candle in candles:
        if candle.open <= 0 or candle.high <= 0 or candle.low <= 0 or candle.close <= 0:
            errors.append("non_positive_ohlc")
            break
        if candle.low > min(candle.open, candle.close) or candle.high < max(candle.open, candle.close):
            errors.append("invalid_ohlc_range")
            break
        if previous is not None:
            if candle.start_ms == previous:
                errors.append("duplicate_timestamp")
                break
            if candle.start_ms < previous:
                errors.append("timestamps_not_ascending")
                break
            if candle.start_ms - previous != span:
                errors.append("missing_candle")
                break
        previous = candle.start_ms
    return errors
