from __future__ import annotations

from statistics import median, pstdev

from indicators.macd import macd
from indicators.moving_averages import sma
from indicators.rsi import rsi_wilder
from market.models import Candle, Ticker


def indicator_context(candles_15m: list[Candle], ticker: Ticker | None = None, btc_4h_return: float | None = None) -> dict[str, object]:
    """Descriptive context only. The state machine never receives this mapping."""
    if not candles_15m:
        return ticker_context(ticker, btc_4h_return)
    closes=[c.close for c in candles_15m]; volumes=[c.volume for c in candles_15m]
    rsi=rsi_wilder(closes,14)[-1]; macd_line,_,histogram=macd(closes)
    med=median(volumes[-96:]) if volumes else 0; std=pstdev(volumes[-96:]) if len(volumes[-96:])>1 else 0
    result: dict[str,object]={
        "RSI14 15M": "n/a" if rsi is None else f"{rsi:.1f}",
        "MACD 15M": "вверх" if histogram[-1] >= histogram[-2] else "вниз",
        "SMA5/10/30": "/".join("n/a" if values[-1] is None else f"{values[-1]:.8g}" for values in (sma(closes,5),sma(closes,10),sma(closes,30))),
        "Volume ratio 15M": "n/a" if med<=0 else f"{volumes[-1]/med:.2f}×",
        "Volume z-score": "n/a" if std<=0 else f"{(volumes[-1]-med)/std:+.2f}",
    }
    result.update(ticker_context(ticker,btc_4h_return)); return result


def ticker_context(ticker: Ticker | None, btc_4h_return: float | None) -> dict[str,object]:
    if ticker is None:
        result={}
    else:
        result={
            "OI": "n/a" if ticker.open_interest is None else f"{ticker.open_interest:.8g}",
            "Funding": "n/a" if ticker.funding_rate is None else f"{ticker.funding_rate*100:+.4f}%",
            "24H turnover": f"{ticker.turnover_24h:.8g}",
            "Spread": "n/a" if ticker.spread_pct is None else f"{ticker.spread_pct:.4f}%",
        }
    result["BTC return 4H"]="n/a" if btc_4h_return is None else f"{btc_4h_return:+.2f}%"
    return result
