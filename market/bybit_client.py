from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from market.models import Candle, Instrument, Ticker


class BybitClient:
    """Small public-only Bybit V5 client.

    This client has no credentials and deliberately exposes no private/trading endpoints.
    """

    _rate_lock = threading.Lock()
    _last_request_at = 0.0

    def __init__(
        self,
        base_url: str = "https://api.bybit.com",
        min_request_interval_seconds: float = 0.15,
        timeout_seconds: int = 20,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.min_request_interval_seconds = min_request_interval_seconds
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    def get_linear_instruments(self) -> list[Instrument]:
        instruments: list[Instrument] = []
        cursor: str | None = None
        while True:
            params: dict[str, str] = {"category": "linear", "limit": "1000"}
            if cursor:
                params["cursor"] = cursor
            response = self._get("/v5/market/instruments-info", params)
            result = response["result"]
            for item in result.get("list", []):
                instruments.append(
                    Instrument(
                        symbol=str(item.get("symbol", "")),
                        status=str(item.get("status", "")),
                        quote_coin=str(item.get("quoteCoin", "")),
                        contract_type=str(item.get("contractType", "")),
                        launch_time_ms=_optional_int(item.get("launchTime")),
                        symbol_type=str(item.get("symbolType", "")),
                    )
                )
            cursor = result.get("nextPageCursor") or None
            if not cursor:
                break
        return instruments

    def get_linear_tickers(self) -> dict[str, Ticker]:
        response = self._get("/v5/market/tickers", {"category": "linear"})
        tickers: dict[str, Ticker] = {}
        for item in response["result"].get("list", []):
            symbol = str(item.get("symbol", ""))
            tickers[symbol] = Ticker(
                symbol=symbol,
                last_price=_float(item.get("lastPrice")),
                turnover_24h=_float(item.get("turnover24h")),
                volume_24h=_float(item.get("volume24h")),
                open_interest=_optional_float(item.get("openInterest")),
                funding_rate=_optional_float(item.get("fundingRate")),
                next_funding_time_ms=_optional_int(item.get("nextFundingTime")),
                bid=_optional_float(item.get("bid1Price")),
                ask=_optional_float(item.get("ask1Price")),
            )
        return tickers

    def iter_klines(
        self,
        symbol: str,
        interval: str,
        *,
        start_ms: int,
        end_ms: int,
        page_limit: int = 1000,
    ) -> Iterator[Candle]:
        """Page backward using `end=oldest_timestamp-1`, exactly as required."""
        if interval not in {"60", "240"}:
            raise ValueError("impulse-simple-v1 supports only 60 and 240 minute klines")
        page_end = end_ms
        seen: set[int] = set()
        while page_end >= start_ms:
            response = self._get(
                "/v5/market/kline",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "interval": interval,
                    "limit": str(page_limit),
                    "end": str(page_end),
                },
            )
            rows = response["result"].get("list", [])
            if not rows:
                break
            candles = [_to_candle(row) for row in rows]
            oldest = min(candle.start_ms for candle in candles)
            for candle in candles:
                if start_ms <= candle.start_ms <= end_ms and candle.start_ms not in seen:
                    seen.add(candle.start_ms)
                    yield candle
            if oldest <= start_ms:
                break
            page_end = oldest - 1

    def get_open_interest_history(
        self, symbol: str, interval: str, limit: int = 200
    ) -> list[tuple[int, float]]:
        """Best-effort context data; callers must tolerate unavailable OI."""
        try:
            response = self._get(
                "/v5/market/open-interest",
                {
                    "category": "linear",
                    "symbol": symbol,
                    "intervalTime": interval,
                    "limit": str(limit),
                },
            )
        except RuntimeError:
            return []
        values = [
            (int(item["timestamp"]), _float(item["openInterest"]))
            for item in response["result"].get("list", [])
            if item.get("timestamp") is not None
        ]
        return sorted(values)

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._wait_for_rate_slot()
            try:
                with urlopen(url, timeout=self.timeout_seconds) as response:
                    data = json.loads(response.read().decode("utf-8"))
                if data.get("retCode") == 0:
                    return data
                error = RuntimeError(f"Bybit {data.get('retCode')}: {data.get('retMsg')}")
            except (URLError, HTTPError, TimeoutError, json.JSONDecodeError) as exc:
                error = exc
            if attempt < self.max_retries:
                time.sleep(min(10, 1.5 * (2**attempt)))
        raise RuntimeError(f"Bybit public request failed: {error}")

    def _wait_for_rate_slot(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            wait = self.min_request_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            type(self)._last_request_at = time.monotonic()


def _to_candle(row: list[str]) -> Candle:
    return Candle(
        start_ms=int(row[0]),
        open=_float(row[1]),
        high=_float(row[2]),
        low=_float(row[3]),
        close=_float(row[4]),
        volume=_float(row[5]),
        turnover=_float(row[6]),
    )


def _float(value: Any) -> float:
    return float(value or 0)


def _optional_float(value: Any) -> float | None:
    return None if value in (None, "") else float(value)


def _optional_int(value: Any) -> int | None:
    return None if value in (None, "") else int(value)
