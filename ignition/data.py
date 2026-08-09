from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from market.adapters import ExchangeAdapter, ExchangeInstrument
from market.history_store import CandleStore
from market.models import Candle
from market.validators import closed_candles, timeframe_ms


@dataclass(frozen=True)
class DataPaths:
    root: Path
    cache_db: Path
    state_db: Path
    reports: Path


def data_paths() -> DataPaths:
    root = Path(os.environ.get("IMPULSE_DATA_ROOT", "data/ignition")).expanduser().resolve()
    return DataPaths(root, root / "market_cache.db", root / "ignition_state.db", root / "reports")


class CachedMarketData:
    def __init__(self, cache_db: str | Path, *, allow_api: bool = True) -> None:
        self.store = CandleStore(cache_db)
        self.allow_api = allow_api

    def load(
        self, adapter: ExchangeAdapter, instrument: ExchangeInstrument, interval: str,
        start_ms: int, end_ms: int, now_ms: int,
    ) -> list[Candle]:
        span = timeframe_ms(interval)
        aligned_start = (start_ms // span) * span
        last_start = min((end_ms // span) * span, (now_ms // span) * span - span)
        if last_start < aligned_start:
            return []
        missing = self.store.missing_start_times(
            adapter.source, instrument.normalized_symbol, interval, aligned_start, last_start
        )
        if missing and self.allow_api:
            for range_start, range_end in contiguous_ranges(missing, span):
                downloaded = adapter.candles(instrument.exchange_symbol, interval, range_start, range_end)
                valid_times = set(range(range_start, range_end + 1, span))
                self.store.put_many(
                    adapter.source, instrument.normalized_symbol, interval,
                    [candle for candle in downloaded if candle.start_ms in valid_times],
                )
        values = self.store.get(adapter.source, instrument.normalized_symbol, interval, aligned_start, last_start)
        return closed_candles(values, interval, now_ms)

    def instruments(self, adapter: ExchangeAdapter) -> list[ExchangeInstrument]:
        if self.allow_api:
            values=adapter.instruments()
            with self.store._write_lock:
                with self.store._connect() as connection:
                    connection.executemany(
                        """INSERT INTO instrument_cache(exchange,exchange_symbol,normalized_symbol,active,quote,asset_type,launch_time_ms,updated_at)
                           VALUES(?,?,?,?,?,?,?,CAST(strftime('%s','now') AS INTEGER)*1000)
                           ON CONFLICT(exchange,exchange_symbol) DO UPDATE SET normalized_symbol=excluded.normalized_symbol,
                           active=excluded.active,quote=excluded.quote,asset_type=excluded.asset_type,
                           launch_time_ms=excluded.launch_time_ms,updated_at=excluded.updated_at""",
                        [(v.exchange,v.exchange_symbol,v.normalized_symbol,int(v.active),v.quote,v.asset_type,v.launch_time_ms) for v in values],
                    )
            return values
        with self.store._connect() as connection:
            rows=connection.execute("SELECT * FROM instrument_cache WHERE exchange=? ORDER BY exchange_symbol",(adapter.name,)).fetchall()
        if not rows: raise RuntimeError(f"no cached instrument metadata for {adapter.name}")
        return [ExchangeInstrument(row["exchange"],row["exchange_symbol"],row["normalized_symbol"],bool(row["active"]),row["quote"],row["asset_type"],row["launch_time_ms"]) for row in rows]

    def cached_instruments(self, exchange: str) -> list[str]:
        source = f"{exchange}-last-price"
        with self.store._connect() as connection:
            rows = connection.execute(
                """SELECT DISTINCT symbol FROM ohlcv_cache WHERE source=? AND interval='5m'
                   AND EXISTS(SELECT 1 FROM ohlcv_cache x WHERE x.source=? AND x.symbol=ohlcv_cache.symbol AND x.interval='15m')
                   AND EXISTS(SELECT 1 FROM ohlcv_cache y WHERE y.source=? AND y.symbol=ohlcv_cache.symbol AND y.interval='4h')
                   ORDER BY symbol""", (source, source, source),
            ).fetchall()
        return [str(row["symbol"]) for row in rows]


def contiguous_ranges(times: list[int], span: int) -> list[tuple[int, int]]:
    if not times:
        return []
    ranges: list[tuple[int, int]] = []
    start = previous = times[0]
    for value in times[1:]:
        if value != previous + span:
            ranges.append((start, previous))
            start = value
        previous = value
    ranges.append((start, previous))
    return ranges
