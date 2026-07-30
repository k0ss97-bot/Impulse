from __future__ import annotations

import time
from dataclasses import dataclass

from config.settings import Settings
from market.models import Candle
from runner import HOUR_MS, ImpulseRunner, _count_features, _empty_diagnostics
from strategies.features import calculate_features
from strategies.impulse_simple_v1 import calculate_squeezes, squeeze_anchor_at


@dataclass(frozen=True)
class ReplayResult:
    period_start_ms: int
    period_end_ms: int
    symbols_requested: int
    symbols_analyzed: int
    errors: int
    diagnostics: dict[str, int]


class ReplayEngine:
    """Runs the same event machine as live, one closed 1H candle at a time."""

    def __init__(self, settings: Settings, database: str) -> None:
        self.runner = ImpulseRunner(settings, database, charts_dir="data/replay_charts")
        self.settings = settings

    def run(self, days: int | None = None, *, symbols: list[str] | None = None,
            end_ms: int | None = None) -> ReplayResult:
        end_ms = end_ms or int(time.time() * 1000)
        days = days or self.settings.backtest.period_days
        start_ms = end_ms - days * 24 * HOUR_MS
        universe = symbols if symbols is not None else self.runner.refresh_universe()
        diagnostics = _empty_diagnostics(); diagnostics["universe_total"] = len(universe)
        errors = 0; analyzed = 0
        for index, symbol in enumerate(universe, start=1):
            if index == 1 or index % 10 == 0:
                print(f"[REPLAY] symbol={index}/{len(universe)} current={symbol}", flush=True)
            try:
                one_hour = self.runner._load_candles(symbol, "60", start_ms - 3 * 24 * HOUR_MS, end_ms)
                four_hour = self.runner._load_candles(symbol, "240", start_ms - 35 * 24 * HOUR_MS, end_ms)
                if not one_hour or not four_hour:
                    continue
                self._replay_symbol(symbol, one_hour, four_hour, start_ms, end_ms, diagnostics)
                analyzed += 1; diagnostics["data_ok"] += 1
            except Exception:
                errors += 1
        return ReplayResult(start_ms, end_ms, len(universe), analyzed, errors, diagnostics)

    def _replay_symbol(
        self, symbol: str, one_hour: list[Candle], four_hour: list[Candle], start_ms: int,
        end_ms: int, diagnostics: dict[str, int]
    ) -> None:
        features = calculate_features(one_hour, self.settings)
        squeezes = calculate_squeezes(four_hour, self.settings)
        for candle, snapshot in zip(one_hour, features):
            if not start_ms <= candle.start_ms <= end_ms:
                continue
            anchor = squeeze_anchor_at(squeezes, four_hour, candle.start_ms + HOUR_MS, self.settings)
            if anchor is None:
                continue
            diagnostics["squeeze_recent"] += 1
            event = self.runner.repository.get_or_create_event(
                exchange="bybit", symbol=symbol, squeeze_anchor_time_ms=anchor.candle_time_ms,
                squeeze_percentile=anchor.percentile, now_ms=candle.start_ms,
                config_version=self.settings.strategy.config_version,
            )
            _count_features(snapshot, diagnostics)
            diagnostics["features_3_of_5"] += int(snapshot.features_count >= self.settings.states.prepare_min_features)
            diagnostics["breakout_detected"] += int(snapshot.breakout)
            diagnostics["features_4_of_5"] += int(snapshot.features_count >= self.settings.states.early_min_features)
            actions = self.runner.machine.process(event, snapshot, candle.start_ms)
            for action in actions:
                diagnostics[f"{action.signal_type.lower()}_new"] += 1
