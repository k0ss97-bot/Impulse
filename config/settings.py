from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import ast

try:  # PyYAML is preferred in deployment; the fallback keeps the fixed config self-contained for diagnostics/tests.
    import yaml
except ImportError:  # pragma: no cover - exercised only on minimal Python installs
    yaml = None


@dataclass(frozen=True)
class StrategySettings:
    name: str
    config_version: str
    signal_only: bool
    auto_trading_enabled: bool


@dataclass(frozen=True)
class MarketSettings:
    exchange: str
    category: str
    quote: str
    min_1h_bars: int
    min_4h_bars: int
    universe_refresh_minutes: int
    excluded_symbols: tuple[str, ...]


@dataclass(frozen=True)
class BollingerSettings:
    period: int
    std_multiplier: float
    ddof: int
    percentile_lookback_4h: int
    percentile_min_history_4h: int
    squeeze_percentile_max: float
    squeeze_window_4h: int
    squeeze_bars_required: int
    squeeze_reset_percentile_min: float
    expansion_ratio: float
    squeeze_valid_hours: int


@dataclass(frozen=True)
class MovingAverageSettings:
    type: str
    fast: int
    middle: int
    slow: int


@dataclass(frozen=True)
class MacdSettings:
    fast: int
    slow: int
    signal: int
    comparison_bars: int
    min_histogram_improvements: int


@dataclass(frozen=True)
class RsiSettings:
    period: int
    method: str
    min_value: float
    comparison_bars: int
    min_improvements: int


@dataclass(frozen=True)
class BaseHighSettings:
    lookback_1h: int
    prepare_distance_max_pct: float


@dataclass(frozen=True)
class StateSettings:
    prepare_min_features: int
    early_min_features: int
    prepare_valid_hours: int
    event_expiry_hours: int
    confirmation_bars: int


@dataclass(frozen=True)
class ExtensionSettings:
    early_max_pct: float
    developing_max_pct: float
    late_max_pct: float


@dataclass(frozen=True)
class ScheduleSettings:
    scan_1h_delay_seconds: int
    scan_4h_delay_seconds: int


@dataclass(frozen=True)
class BacktestSettings:
    period_days: int
    target_prepare_per_day_min: float
    target_prepare_per_day_max: float
    target_early_per_day_min: float
    target_early_per_day_max: float
    hard_min_early_signals: int
    hard_max_gap_without_early_days: int
    excessive_noise_early_per_day: float
    random_seed: int


@dataclass(frozen=True)
class NotificationSettings:
    send_prepare: bool
    send_early: bool
    send_confirmed: bool
    send_overheated: bool
    attach_chart: bool
    daily_health_report: bool
    prepare_digest_enabled: bool = False
    prepare_digest_interval_hours: int = 4
    early_batch_threshold_per_hour: int = 3


@dataclass(frozen=True)
class Settings:
    strategy: StrategySettings
    market: MarketSettings
    bollinger: BollingerSettings
    moving_averages: MovingAverageSettings
    macd: MacdSettings
    rsi: RsiSettings
    base_high: BaseHighSettings
    states: StateSettings
    extension_labels: ExtensionSettings
    schedule: ScheduleSettings
    backtest: BacktestSettings
    notifications: NotificationSettings


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"Missing or invalid configuration section: {name}")
    return value


def load_settings(path: str | Path | None = None) -> Settings:
    path = Path(path or Path(__file__).with_name("impulse_simple_v1.yaml"))
    text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(text) if yaml is not None else _parse_fixed_yaml(text)
    if not isinstance(raw, dict):
        raise ValueError("Configuration root must be a mapping")
    parent = raw.pop("extends", None)
    if parent is not None:
        parent_path = path.with_name(str(parent))
        parent_text = parent_path.read_text(encoding="utf-8")
        base = yaml.safe_load(parent_text) if yaml is not None else _parse_fixed_yaml(parent_text)
        if not isinstance(base, dict):
            raise ValueError(f"Invalid base configuration: {parent_path}")
        raw = _merge_mappings(base, raw)

    strategy = _section(raw, "strategy")
    market = _section(raw, "market")
    bollinger = _section(raw, "bollinger")
    moving_averages = _section(raw, "moving_averages")
    macd = _section(raw, "macd")
    rsi = _section(raw, "rsi")
    base_high = _section(raw, "base_high")
    states = _section(raw, "states")
    extension_labels = _section(raw, "extension_labels")
    schedule = _section(raw, "schedule")
    backtest = _section(raw, "backtest")
    notifications = _section(raw, "notifications")

    result = Settings(
        strategy=StrategySettings(**strategy),
        market=MarketSettings(
            **{**market, "excluded_symbols": tuple(market.get("excluded_symbols", []))}
        ),
        bollinger=BollingerSettings(**bollinger),
        moving_averages=MovingAverageSettings(**moving_averages),
        macd=MacdSettings(**macd),
        rsi=RsiSettings(**rsi),
        base_high=BaseHighSettings(**base_high),
        states=StateSettings(**states),
        extension_labels=ExtensionSettings(**extension_labels),
        schedule=ScheduleSettings(**schedule),
        backtest=BacktestSettings(**backtest),
        notifications=NotificationSettings(**notifications),
    )
    if result.moving_averages.type != "SMA":
        raise ValueError("impulse-simple-v1 requires SMA, not EMA")
    if result.rsi.method.lower() != "wilder":
        raise ValueError("impulse-simple-v1 requires Wilder RSI")
    if not result.strategy.signal_only or result.strategy.auto_trading_enabled:
        raise ValueError("This project is signal-only; automatic trading is forbidden")
    return result


def _merge_mappings(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge_mappings(result[key], value)
        else:
            result[key] = value
    return result


def _parse_fixed_yaml(text: str) -> dict[str, Any]:
    """Minimal YAML subset parser for this checked-in configuration only.

    Deployment installs PyYAML from requirements.txt. This intentionally supports mappings,
    scalars and one-line lists, not arbitrary YAML documents.
    """
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for source_line in text.splitlines():
        line = source_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        key, separator, raw_value = line.strip().partition(":")
        if not separator:
            raise ValueError(f"Unsupported configuration line: {source_line}")
        while stack[-1][0] >= indent:
            stack.pop()
        container = stack[-1][1]
        value = raw_value.strip()
        if not value:
            nested: dict[str, Any] = {}
            container[key] = nested
            stack.append((indent, nested))
        else:
            container[key] = _parse_scalar(value)
    return root


def _parse_scalar(value: str) -> Any:
    lower = value.lower()
    if lower in {"true", "false"}:
        return lower == "true"
    if value.startswith("[") and value.endswith("]"):
        return [item.strip().strip("'\"") for item in value[1:-1].split(",") if item.strip()]
    if value.startswith(("'", '"')):
        return ast.literal_eval(value)
    try:
        return float(value) if any(marker in value for marker in ".eE") else int(value)
    except ValueError:
        return value
