from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from strategies.models import EventAction


@dataclass(frozen=True)
class SignalContext:
    squeeze_hours_ago: float
    squeeze_percentile: float
    turnover_24h: float | None = None
    funding: float | None = None
    oi_change_1h: float | None = None
    oi_change_4h: float | None = None
    oi_change_24h: float | None = None
    btc_return_1h: float | None = None
    btc_return_4h: float | None = None
    btc_return_24h: float | None = None
    spread_pct: float | None = None
    listing_age_days: float | None = None


def format_signal(action: EventAction, context: SignalContext) -> str:
    if action.signal_type == "PREPARE":
        return _prepare(action, context)
    if action.signal_type == "EARLY":
        return _early(action, context)
    return _confirmed(action, context)


def _prepare(action: EventAction, context: SignalContext) -> str:
    feature = action.features
    return (
        "👀 PREPARE — подготовка к импульсу\n\n"
        f"Монета: {_symbol(action.event_id)}\nБиржа: Bybit\nТаймфреймы: 4H + 1H\n"
        f"Время: {_utc(action.candle_time_ms)}\nЦена: {action.price:g}\n\n"
        "Сжатие Bollinger:\n"
        f"• последнее сжатие: {context.squeeze_hours_ago:.0f} часов назад\n"
        f"• BB Width Percentile: {context.squeeze_percentile:.0%}\n• состояние: активно\n\n"
        f"Признаки: {feature.features_count} из 5\n\n{_features(action)}\n\n"
        f"Локальный максимум 20H: {_value(feature.local_high_20)}\n"
        f"Расстояние до него: {_pct(feature.distance_to_high_pct)}\n\n"
        f"Контекст:\n{_context(action, context)}\n\n"
        "PREPARE — это наблюдение, а не подтверждённый пробой."
    )


def _early(action: EventAction, context: SignalContext) -> str:
    return (
        "🚀 EARLY — ранний импульс\n\n"
        f"Монета: {_symbol(action.event_id)}\nБиржа: Bybit\nВремя: {_utc(action.candle_time_ms)}\nЦена: {action.price:g}\n\n"
        "Пробой:\n"
        f"• уровень: {_value(action.breakout_level)}\n• закрытие выше уровня: да\n"
        f"• удаление: {_pct(action.extension_pct, signed=True)}\n• стадия: {action.extension_label}\n\n"
        f"Признаки: {action.features.features_count} из 5\n\n{_features(action)}\n\n"
        "Сжатие:\n"
        f"• было {context.squeeze_hours_ago:.0f} часов назад\n"
        f"• BB Width Percentile в момент сжатия: {context.squeeze_percentile:.0%}\n\n"
        "Средние:\n"
        f"• SMA5: {_value(action.features.sma5)}\n• SMA10: {_value(action.features.sma10)}\n"
        f"• SMA30: {_value(action.features.sma30)}\n\nКонтекст:\n{_context(action, context)}\n"
        + ("\n⚠️ Цена уже значительно удалена от уровня пробоя.\n" if action.extension_label == "перегрет" else "")
        + "\nСтатус: ждём следующую закрытую 1H-свечу для CONFIRMED."
    )


def _confirmed(action: EventAction, context: SignalContext) -> str:
    return (
        "✅ CONFIRMED — импульс удержал пробой\n\n"
        f"Монета: {_symbol(action.event_id)}\nЦена: {action.price:g}\n"
        f"Уровень пробоя: {_value(action.breakout_level)}\nУдаление: {_pct(action.extension_pct, signed=True)}\n\n"
        "Подтверждение:\n✅ свеча закрылась выше уровня пробоя\n"
        "✅ SMA5 > SMA10 > SMA30\n✅ MACD продолжает расти\n\n"
        f"Предыдущий сигнал EARLY:\n{_utc(action.candle_time_ms - 60 * 60 * 1000)}"
    )


def _features(action: EventAction) -> str:
    feature = action.features
    return "\n".join([
        f"{'✅' if feature.feature_a else '❌'} MACD разворачивается вверх",
        f"{'✅' if feature.feature_b else '❌'} RSI растёт, текущее значение {_value(feature.rsi)}",
        f"{'✅' if feature.feature_c else '❌'} Цена выше SMA30",
        f"{'✅' if feature.feature_d else '❌'} SMA5 и SMA10 раскрываются вверх",
        f"{'✅' if feature.feature_e else '❌'} Закрытие возле/выше локального максимума",
    ])


def _context(action: EventAction, context: SignalContext) -> str:
    volume = action.features.volume_ratio
    volume_label = "нет данных" if volume is None else _volume_label(volume)
    rows = [f"• объём: {_value(volume)}× медианы — {volume_label}"]
    if context.oi_change_1h is None and context.oi_change_4h is None and context.oi_change_24h is None:
        rows.append("• OI: нет данных")
    else:
        rows.append(f"• OI 1H: {_pct(context.oi_change_1h, signed=True)}")
        rows.append(f"• OI 4H: {_pct(context.oi_change_4h, signed=True)}")
        rows.append(f"• OI 24H: {_pct(context.oi_change_24h, signed=True)}")
    rows.append(f"• funding: {_pct(context.funding * 100, signed=True) if context.funding is not None else 'нет данных'}")
    rows.append(f"• BTC 4H: {_pct(context.btc_return_4h, signed=True) if context.btc_return_4h is not None else 'нет данных'}")
    rows.append(f"• оборот 24H: {context.turnover_24h / 1_000_000:.1f} млн USDT" if context.turnover_24h else "• оборот 24H: нет данных")
    if context.spread_pct is not None:
        rows.append(f"• bid/ask spread: {_pct(context.spread_pct)}")
    if context.btc_return_4h is not None and context.btc_return_4h < 0:
        rows.append("⚠️ BTC-контекст отрицательный.")
    return "\n".join(rows)


def _volume_label(value: float) -> str:
    if value < 0.8:
        return "слабый"
    if value <= 1.5:
        return "обычный"
    if value <= 3:
        return "повышенный"
    return "аномальный"


def _symbol(event_id: str) -> str:
    return event_id.split(":", 2)[1]


def _utc(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _value(value: float | None) -> str:
    return "нет данных" if value is None else f"{value:.6g}"


def _pct(value: float | None, signed: bool = False) -> str:
    if value is None:
        return "нет данных"
    return f"{value:+.2f}%" if signed else f"{value:.2f}%"
