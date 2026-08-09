from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # The deployment installs PyYAML; tests can use the checked-in fixed-YAML parser.
    yaml = None


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    signal_only: bool
    auto_trading_enabled: bool


@dataclass(frozen=True)
class ExchangeConfig:
    enabled: tuple[str, ...]


@dataclass(frozen=True)
class UniverseConfig:
    crypto_only: bool
    min_closed_4h_bars: int
    min_closed_15m_bars: int
    min_closed_5m_bars: int


@dataclass(frozen=True)
class BollingerConfig:
    period: int
    std_multiplier: float
    source: str
    middle_ma: str
    ddof: int
    percentile_lookback_4h_bars: int


@dataclass(frozen=True)
class SqueezeConfig:
    detection_percentile_max: float
    strong_percentile_max: float
    extreme_percentile_max: float
    required_bars: int
    window_bars: int
    reset_percentile_min: float
    reset_required_bars: int
    expiry_hours: int
    episode_close_after_confirmed_hours: int


@dataclass(frozen=True)
class ReleaseConfig:
    started_expansion_ratio: float
    ignition_expansion_ratio: float
    confirmation_expansion_ratio: float


@dataclass(frozen=True)
class BreakoutConfig:
    scan_timeframe: str
    confirmation_timeframe: str
    buffer_pct: float
    max_signals_per_direction_per_episode: int


@dataclass(frozen=True)
class ScheduleConfig:
    scan_4h_delay_seconds: int
    scan_15m_delay_seconds: int
    scan_5m_delay_seconds: int
    universe_refresh_minutes: int


@dataclass(frozen=True)
class NotificationConfig:
    send_extreme_watch: bool
    strong_watch_digest_hours: int
    send_ignition: bool
    send_confirmation: bool
    send_false_breakout: bool
    attach_chart: bool
    live_enabled: bool


@dataclass(frozen=True)
class ReplayConfig:
    days: int
    use_live_state_machine: bool
    automatic_optimization: bool
    random_seed: int


@dataclass(frozen=True)
class IgnitionSettings:
    strategy: StrategyConfig
    exchanges: ExchangeConfig
    universe: UniverseConfig
    bollinger: BollingerConfig
    squeeze: SqueezeConfig
    release: ReleaseConfig
    breakout: BreakoutConfig
    schedule: ScheduleConfig
    notifications: NotificationConfig
    replay: ReplayConfig


def load_ignition_settings(path: str | Path | None = None) -> IgnitionSettings:
    source = Path(path or Path(__file__).parents[1] / "config" / "bb_squeeze_ignition_v1.yaml")
    text = source.read_text(encoding="utf-8")
    if yaml is not None:
        raw = yaml.safe_load(text)
    else:
        from config.settings import _parse_fixed_yaml
        raw = _parse_fixed_yaml(text)
    if not isinstance(raw, dict):
        raise ValueError("configuration root must be a mapping")
    settings = IgnitionSettings(
        strategy=StrategyConfig(**_section(raw, "strategy")),
        exchanges=ExchangeConfig(tuple(_section(raw, "exchanges")["enabled"])),
        universe=UniverseConfig(**_section(raw, "universe")),
        bollinger=BollingerConfig(**_section(raw, "bollinger")),
        squeeze=SqueezeConfig(**_section(raw, "squeeze")),
        release=ReleaseConfig(**_section(raw, "release")),
        breakout=BreakoutConfig(**_section(raw, "breakout")),
        schedule=ScheduleConfig(**_section(raw, "schedule")),
        notifications=NotificationConfig(**_section(raw, "notifications")),
        replay=ReplayConfig(**_section(raw, "replay")),
    )
    _validate(settings)
    return settings


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"missing configuration section: {key}")
    return value


def _validate(settings: IgnitionSettings) -> None:
    if not settings.strategy.signal_only or settings.strategy.auto_trading_enabled:
        raise ValueError("automatic trading is forbidden")
    if settings.notifications.live_enabled:
        raise ValueError("live Telegram must remain disabled until replay approval")
    if settings.replay.automatic_optimization:
        raise ValueError("automatic optimization is forbidden")
    if settings.bollinger.source != "close" or settings.bollinger.middle_ma != "SMA":
        raise ValueError("BB Squeeze Ignition v1 requires close/SMA Bollinger Bands")
    if settings.squeeze.required_bars > settings.squeeze.window_bars:
        raise ValueError("required squeeze bars cannot exceed window bars")
    if settings.breakout.buffer_pct < 0:
        raise ValueError("breakout buffer must be non-negative")
