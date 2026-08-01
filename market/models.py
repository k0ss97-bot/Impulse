from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    """A public Bybit last-price candle; start_ms is always a UTC boundary."""

    start_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float


@dataclass(frozen=True)
class Ticker:
    symbol: str
    last_price: float
    turnover_24h: float
    volume_24h: float
    open_interest: float | None
    funding_rate: float | None
    next_funding_time_ms: int | None
    bid: float | None
    ask: float | None

    @property
    def spread_pct(self) -> float | None:
        if not self.bid or not self.ask or self.bid <= 0:
            return None
        return (self.ask - self.bid) / self.bid * 100


@dataclass(frozen=True)
class Instrument:
    symbol: str
    status: str
    quote_coin: str
    contract_type: str
    launch_time_ms: int | None
    symbol_type: str = ""
