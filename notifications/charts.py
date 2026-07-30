from __future__ import annotations

from math import nan
from pathlib import Path

from config.settings import Settings
from indicators.bollinger import bollinger_bands, causal_percentile
from indicators.macd import macd
from indicators.moving_averages import sma
from indicators.rsi import rsi_wilder
from market.models import Candle
from strategies.models import EventAction


def render_chart(
    symbol: str, action: EventAction, candles_4h: list[Candle], candles_1h: list[Candle],
    settings: Settings, output_dir: str | Path = "data/charts"
) -> str | None:
    """Render only candles available at the signal; no future bars enter the figure."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    selected_4h = [c for c in candles_4h if c.start_ms <= action.candle_time_ms][-100:]
    selected_1h = [c for c in candles_1h if c.start_ms <= action.candle_time_ms][-120:]
    if not selected_4h or not selected_1h:
        return None
    figure, axes = plt.subplots(5, 1, figsize=(13, 15), gridspec_kw={"height_ratios": [2, 3, 1, 1, 1]})
    _draw_4h(axes[0], selected_4h, action, settings)
    _draw_1h(axes[1], selected_1h, action, settings)
    axes[2].bar(range(len(selected_1h)), [c.volume for c in selected_1h], color="#5271ff")
    axes[2].set_ylabel("Volume")
    rsi = rsi_wilder([c.close for c in selected_1h], settings.rsi.period)
    axes[3].plot(rsi, color="#f6a623")
    axes[3].axhline(40, color="#777", linewidth=.8); axes[3].axhline(70, color="#777", linewidth=.8)
    axes[3].set_ylim(0, 100); axes[3].set_ylabel("RSI14")
    macd_line, signal, histogram = macd([c.close for c in selected_1h], settings.macd.fast, settings.macd.slow, settings.macd.signal)
    axes[4].bar(range(len(histogram)), histogram, color=["#2dbf73" if value >= 0 else "#d95d5d" for value in histogram])
    axes[4].plot(macd_line, color="#3178c6", label="MACD")
    axes[4].plot(signal, color="#ff9800", label="Signal")
    axes[4].legend(loc="upper left"); axes[4].set_ylabel("MACD")
    figure.suptitle(f"{symbol} — {action.signal_type} — closed candles only", fontweight="bold")
    figure.tight_layout()
    destination = Path(output_dir); destination.mkdir(parents=True, exist_ok=True)
    output = destination / f"{symbol}_{action.signal_type}_{action.candle_time_ms}.png"
    figure.savefig(output, dpi=150); plt.close(figure)
    return str(output)


def _draw_4h(axis, candles: list[Candle], action: EventAction, settings: Settings) -> None:
    closes = [c.close for c in candles]
    middle, upper, lower, widths = bollinger_bands(closes, settings.bollinger.period, settings.bollinger.std_multiplier, settings.bollinger.ddof)
    percentile = causal_percentile(widths, settings.bollinger.percentile_lookback_4h, settings.bollinger.percentile_min_history_4h)
    x = range(len(candles)); axis.plot(x, closes, color="#222", label="Close")
    axis.plot(x, _numeric(middle), color="#6f6f6f", linewidth=.9, label="BB middle")
    axis.plot(x, _numeric(upper), color="#5fa8d3", linewidth=.9)
    axis.plot(x, _numeric(lower), color="#5fa8d3", linewidth=.9)
    axis.fill_between(x, _numeric(lower), _numeric(upper), color="#5fa8d3", alpha=.12)
    for period, color in ((5, "#df5c5c"), (10, "#e9b949"), (30, "#8d65c5")):
        axis.plot(x, _numeric(sma(closes, period)), color=color, linewidth=.9, label=f"SMA{period}")
    squeeze_index = next((i for i, candle in enumerate(candles) if candle.start_ms == _anchor(action.event_id)), None)
    if squeeze_index is not None:
        axis.axvline(squeeze_index, color="#2dbf73", linestyle="--", label=f"Squeeze {percentile[squeeze_index]:.0%}")
    axis.set_title("4H: Bollinger Bands, SMA and latest squeeze"); axis.legend(ncol=4, fontsize=7)


def _draw_1h(axis, candles: list[Candle], action: EventAction, settings: Settings) -> None:
    closes = [c.close for c in candles]; x = range(len(candles))
    axis.plot(x, closes, color="#222", label="Close")
    for period, color in ((5, "#df5c5c"), (10, "#e9b949"), (30, "#8d65c5")):
        axis.plot(x, _numeric(sma(closes, period)), color=color, linewidth=.9, label=f"SMA{period}")
    if action.breakout_level:
        axis.axhline(action.breakout_level, color="#2dbf73", linestyle="--", label="Local High 20 / breakout")
    signal_index = len(candles) - 1
    axis.scatter([signal_index], [action.price], color="#e91e63", s=32, zorder=4, label=action.signal_type)
    axis.set_title("1H: price, SMA and breakout level"); axis.legend(ncol=5, fontsize=7)


def _anchor(event_id: str) -> int:
    return int(event_id.rsplit(":", 1)[1])


def _numeric(values: list[float | None]) -> list[float]:
    return [nan if value is None else value for value in values]
