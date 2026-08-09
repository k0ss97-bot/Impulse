from __future__ import annotations

import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from market.models import Candle, Ticker


@dataclass(frozen=True)
class ExchangeInstrument:
    exchange: str
    exchange_symbol: str
    normalized_symbol: str
    active: bool
    quote: str
    asset_type: str = "crypto"
    launch_time_ms: int | None = None


class ExchangeAdapter(ABC):
    name: str
    source: str

    @abstractmethod
    def instruments(self) -> list[ExchangeInstrument]: ...

    @abstractmethod
    def candles(self, exchange_symbol: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]: ...

    @abstractmethod
    def tickers(self) -> dict[str, Ticker]: ...

    @property
    @abstractmethod
    def retries(self) -> int: ...

    @property
    @abstractmethod
    def api_errors(self) -> int: ...


class _PublicHttp:
    _lock = threading.Lock()
    _last_request = 0.0

    def __init__(self, base_url: str, *, timeout: int = 20, max_retries: int = 4, min_interval: float = 0.05) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_interval = min_interval
        self.retries = 0
        self.errors = 0

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}?{urlencode(params)}"
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                with urlopen(url, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                code = payload.get("retCode", payload.get("code", 0))
                if code in (0, "0", None):
                    return payload
                last_error = RuntimeError(f"API code={code}: {payload.get('retMsg', payload.get('msg', ''))}")
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
                last_error = error
            self.errors += 1
            if attempt < self.max_retries:
                self.retries += 1
                time.sleep(min(15.0, 0.75 * (2**attempt)))
        raise RuntimeError(f"public API request failed: {last_error}")

    def _throttle(self) -> None:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            type(self)._last_request = time.monotonic()


class BybitAdapter(ExchangeAdapter):
    name = "bybit"
    source = "bybit-last-price"

    def __init__(self, base_url: str = "https://api.bybit.com") -> None:
        self.http = _PublicHttp(base_url)

    @property
    def retries(self) -> int: return self.http.retries

    @property
    def api_errors(self) -> int: return self.http.errors

    def instruments(self) -> list[ExchangeInstrument]:
        result: list[ExchangeInstrument] = []
        cursor = ""
        while True:
            params: dict[str, Any] = {"category": "linear", "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            payload = self.http.get("/v5/market/instruments-info", params)["result"]
            for item in payload.get("list", []):
                symbol = str(item.get("symbol", ""))
                symbol_type = str(item.get("symbolType", "")).lower()
                asset_type = symbol_type if symbol_type in {"stock", "commodity", "forex", "index"} else "crypto"
                result.append(ExchangeInstrument(
                    exchange=self.name, exchange_symbol=symbol, normalized_symbol=symbol,
                    active=item.get("status") == "Trading" and item.get("contractType") == "LinearPerpetual",
                    quote=str(item.get("quoteCoin", "")), asset_type=asset_type,
                    launch_time_ms=_optional_int(item.get("launchTime")),
                ))
            cursor = str(payload.get("nextPageCursor") or "")
            if not cursor:
                break
        return result

    def candles(self, exchange_symbol: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        bybit_interval = {"5m": "5", "15m": "15", "4h": "240"}.get(interval, interval)
        seen: dict[int, Candle] = {}
        page_end = end_ms
        while page_end >= start_ms:
            rows = self.http.get("/v5/market/kline", {
                "category": "linear", "symbol": exchange_symbol, "interval": bybit_interval,
                "start": start_ms, "end": page_end, "limit": 1000,
            })["result"].get("list", [])
            if not rows:
                break
            candles = [_bybit_candle(row) for row in rows]
            for candle in candles:
                if start_ms <= candle.start_ms <= end_ms:
                    seen[candle.start_ms] = candle
            oldest = min(candle.start_ms for candle in candles)
            if oldest <= start_ms:
                break
            page_end = oldest - 1
        return sorted(seen.values(), key=lambda item: item.start_ms)

    def tickers(self) -> dict[str, Ticker]:
        rows = self.http.get("/v5/market/tickers", {"category": "linear"})["result"].get("list", [])
        return {str(item["symbol"]): _ticker(str(item["symbol"]), item) for item in rows}


class BingXAdapter(ExchangeAdapter):
    name = "bingx"
    source = "bingx-last-price"

    def __init__(self, base_url: str = "https://open-api.bingx.com") -> None:
        self.http = _PublicHttp(base_url)

    @property
    def retries(self) -> int: return self.http.retries

    @property
    def api_errors(self) -> int: return self.http.errors

    def instruments(self) -> list[ExchangeInstrument]:
        rows = self.http.get("/openApi/swap/v2/quote/contracts", {}).get("data", [])
        result: list[ExchangeInstrument] = []
        for item in rows:
            exchange_symbol = str(item.get("symbol", ""))
            normalized = exchange_symbol.replace("-", "")
            result.append(ExchangeInstrument(
                exchange=self.name, exchange_symbol=exchange_symbol, normalized_symbol=normalized,
                active=int(item.get("status", 0)) == 1 and str(item.get("apiStateOpen", "true")).lower() == "true",
                quote=str(item.get("currency", "")), asset_type="crypto",
                launch_time_ms=_optional_int(item.get("launchTime")),
            ))
        return result

    def candles(self, exchange_symbol: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        seen: dict[int, Candle] = {}
        page_end = end_ms
        while page_end >= start_ms:
            rows = self.http.get("/openApi/swap/v3/quote/klines", {
                "symbol": exchange_symbol, "interval": interval, "startTime": start_ms,
                "endTime": page_end, "limit": 1440,
            }).get("data", [])
            if not rows:
                break
            candles = [_bingx_candle(row) for row in rows]
            for candle in candles:
                if start_ms <= candle.start_ms <= end_ms:
                    seen[candle.start_ms] = candle
            oldest = min(candle.start_ms for candle in candles)
            if oldest <= start_ms:
                break
            page_end = oldest - 1
        return sorted(seen.values(), key=lambda item: item.start_ms)

    def tickers(self) -> dict[str, Ticker]:
        rows = self.http.get("/openApi/swap/v2/quote/ticker", {}).get("data", [])
        if isinstance(rows, dict):
            rows = [rows]
        result: dict[str, Ticker] = {}
        for item in rows:
            symbol = str(item.get("symbol", ""))
            result[symbol] = Ticker(
                symbol=symbol, last_price=_float(item.get("lastPrice")),
                turnover_24h=_float(item.get("quoteVolume")), volume_24h=_float(item.get("volume")),
                open_interest=None, funding_rate=None, next_funding_time_ms=None,
                bid=_optional_float(item.get("bidPrice")), ask=_optional_float(item.get("askPrice")),
            )
        return result


STABLE_BASES = {"USDC", "USDE", "USDD", "DAI", "FDUSD", "TUSD", "USD1", "RLUSD", "USTC", "STBL", "STABLE"}
KNOWN_NON_CRYPTO = {
    "XAU", "XAG", "PAXG", "XAUT", "SPY", "QQQ", "IWM", "TSLA", "NVDA", "AAPL", "AMZN", "META",
    "GOOGL", "MSFT", "COIN", "MSTR", "AMD", "NFLX", "BABA", "JPM", "V", "MA", "KO", "PEP",
    "AMGN", "GILD", "REGN", "UNH", "GE", "LLY", "ORCL", "IBM", "INTC", "WMT", "COST",
    "ETHBTC", "BTCDOM",
}


def crypto_only(instruments: list[ExchangeInstrument]) -> list[ExchangeInstrument]:
    result: list[ExchangeInstrument] = []
    for instrument in instruments:
        base = instrument.normalized_symbol.removesuffix("USDT")
        if not instrument.active or instrument.quote != "USDT" or not instrument.normalized_symbol.endswith("USDT"):
            continue
        if instrument.asset_type != "crypto" or base in STABLE_BASES or base in KNOWN_NON_CRYPTO:
            continue
        # BingX synthetic stocks/indices/FX/commodities use the documented NC family
        # (NCSK, NCSI, NCFX, NCCO). They are not crypto contracts.
        if base.startswith("NC") or base.endswith("STOCK"):
            continue
        result.append(instrument)
    return sorted(result, key=lambda item: (item.exchange, item.normalized_symbol))


def _bybit_candle(row: list[Any]) -> Candle:
    return Candle(int(row[0]), _float(row[1]), _float(row[2]), _float(row[3]), _float(row[4]), _float(row[5]), _float(row[6]))


def _bingx_candle(item: dict[str, Any]) -> Candle:
    close = _float(item.get("close")); volume = _float(item.get("volume"))
    return Candle(int(item["time"]), _float(item.get("open")), _float(item.get("high")),
                  _float(item.get("low")), close, volume, volume * close)


def _ticker(symbol: str, item: dict[str, Any]) -> Ticker:
    return Ticker(
        symbol=symbol, last_price=_float(item.get("lastPrice")), turnover_24h=_float(item.get("turnover24h")),
        volume_24h=_float(item.get("volume24h")), open_interest=_optional_float(item.get("openInterest")),
        funding_rate=_optional_float(item.get("fundingRate")), next_funding_time_ms=_optional_int(item.get("nextFundingTime")),
        bid=_optional_float(item.get("bid1Price")), ask=_optional_float(item.get("ask1Price")),
    )


def _float(value: Any) -> float: return float(value or 0)
def _optional_float(value: Any) -> float | None: return None if value in (None, "") else float(value)
def _optional_int(value: Any) -> int | None: return None if value in (None, "") else int(value)
