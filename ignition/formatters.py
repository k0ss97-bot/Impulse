from __future__ import annotations

from datetime import datetime, timezone

from ignition.models import IgnitionSignal, SqueezeEpisode


def format_signal(signal: IgnitionSignal, episode: SqueezeEpisode, context: dict[str, object] | None = None) -> str:
    icon = "⚡" if signal.signal_type.startswith("IGNITION") else ("✅" if signal.signal_type.startswith("CONFIRMED") else "↩️")
    title = signal.signal_type.replace("_", " ")
    boundary = "High" if signal.direction == "UP" else "Low"
    lines = [
        f"{icon} {title} — выход из сжатия",
        "",
        f"Монета: {signal.symbol}",
        f"Биржа: {signal.exchange.upper()}",
        f"Цена: {signal.signal_price:.10g}",
        f"Время: {_utc(signal.signal_time)} UTC",
        "",
        "Сжатие:",
        f"• класс: {signal.squeeze_class}",
        f"• BB Width Percentile: {signal.minimum_percentile * 100:.2f}%",
        f"• Compression Ratio: {signal.compression_ratio:.2f}×",
        f"• длительность: {signal.duration_hours:.1f} часов",
        f"• минимальная BB Width: {episode.minimum_bb_width * 100:.3f}%",
        "",
        "Диапазон:",
        f"• High: {_price(episode.frozen_high)}",
        f"• Low: {_price(episode.frozen_low)}",
        f"• ширина: {_optional(episode.range_pct, '%')}",
        "",
        "Выход:",
        f"• направление: {signal.direction}",
        f"• закрытие 5M за {boundary}: {signal.breakout_pct:+.2f}%",
        f"• BB Expansion Ratio: {signal.expansion_ratio:.3f}",
    ]
    if context:
        lines.extend(["", "Контекст (не является фильтром):"])
        lines.extend(f"• {key}: {value}" for key, value in context.items())
    return "\n".join(lines)


def format_extreme_watch(episode: SqueezeEpisode) -> str:
    return "\n".join([
        "🔒 EXTREME SQUEEZE", "", f"Монета: {episode.symbol}", f"Биржа: {episode.exchange.upper()}",
        "Таймфрейм: 4H", "", f"BB Width Percentile: {episode.minimum_percentile * 100:.2f}%",
        f"Compression Ratio: {episode.compression_ratio:.2f}×", f"Продолжительность: {episode.duration_hours:.1f} часов",
        "", "Диапазон:", f"High: {_price(episode.squeeze_high)}", f"Low: {_price(episode.squeeze_low)}",
        f"Ширина диапазона: {_optional(episode.range_pct, '%')}", "", "Направление пока не определено.",
        "Ждём выход из диапазона.",
    ])


def _utc(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def _price(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.10g}"


def _optional(value: float | None, suffix: str) -> str:
    return "n/a" if value is None else f"{value:.2f}{suffix}"
