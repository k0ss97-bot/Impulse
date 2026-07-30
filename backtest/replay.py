from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from uuid import uuid4

from config.settings import Settings
from market.models import Candle
from market.history_store import CandleStore
from market.universe import exclusion_reason, is_real_crypto_usdt_perpetual_symbol
from runner import HOUR_MS, ImpulseRunner, _count_features, _empty_diagnostics, _with_episode
from strategies.features import calculate_features
from strategies.impulse_simple_v1 import calculate_episode_series, calculate_squeezes


@dataclass(frozen=True)
class ReplayResult:
    run_id: str
    started_at_ms: int
    completed_at_ms: int
    period_start_ms: int
    period_end_ms: int
    symbols_requested: int
    symbols_analyzed: int
    errors: int
    diagnostics: dict[str, int]
    universe_hash: str
    excluded_symbols: dict[str, str]


class ReplayEngine:
    """Runs the same event machine as live, one closed 1H candle at a time."""

    def __init__(self, settings: Settings, database: str, *, cache_database: str | None = None) -> None:
        self.runner = ImpulseRunner(settings, database, charts_dir="data/replay_charts")
        self.settings = settings
        self.cache = CandleStore(cache_database) if cache_database is not None else self.runner.candles

    def run(self, days: int | None = None, *, symbols: list[str] | None = None,
            end_ms: int | None = None) -> ReplayResult:
        end_ms = end_ms or int(time.time() * 1000)
        run_id = str(uuid4())
        started_at_ms = int(time.time() * 1000)
        days = days or self.settings.backtest.period_days
        start_ms = end_ms - days * 24 * HOUR_MS
        excluded: dict[str, str] = {}
        universe = symbols if symbols is not None else self._cached_universe(excluded)
        diagnostics = _empty_diagnostics(); diagnostics["universe_total"] = len(universe)
        errors = 0; analyzed = 0
        for index, symbol in enumerate(universe, start=1):
            if index == 1 or index % 10 == 0:
                print(f"[REPLAY] symbol={index}/{len(universe)} current={symbol}", flush=True)
            try:
                one_hour = self._load_cached(symbol, "60", start_ms - 3 * 24 * HOUR_MS, end_ms)
                four_hour = self._load_cached(symbol, "240", start_ms - 35 * 24 * HOUR_MS, end_ms)
                if not one_hour or not four_hour:
                    continue
                self._replay_symbol(symbol, one_hour, four_hour, start_ms, end_ms, diagnostics)
                analyzed += 1; diagnostics["data_ok"] += 1
            except Exception:
                errors += 1
        return ReplayResult(
            run_id, started_at_ms, int(time.time() * 1000), start_ms, end_ms, len(universe), analyzed, errors,
            diagnostics, _universe_hash(universe), excluded,
        )

    def _cached_universe(self, excluded: dict[str, str]) -> list[str]:
        with self.cache._connect() as conn:
            rows = conn.execute(
                """SELECT DISTINCT h.symbol FROM ohlcv_cache h
                   WHERE h.source='bybit-last-price' AND h.interval='60'
                   AND EXISTS (SELECT 1 FROM ohlcv_cache f WHERE f.source=h.source AND f.symbol=h.symbol AND f.interval='240')
                   ORDER BY h.symbol"""
            ).fetchall()
        configured_excluded = set(self.settings.market.excluded_symbols)
        result = []
        for row in rows:
            symbol = row["symbol"]
            reason = "configured_excluded_symbol" if symbol in configured_excluded else exclusion_reason(symbol)
            if reason is not None:
                excluded[symbol] = reason
                continue
            if not is_real_crypto_usdt_perpetual_symbol(symbol):
                excluded[symbol] = "not_usdt_perpetual_symbol"
                continue
            result.append(symbol)
        return result

    def _load_cached(self, symbol: str, interval: str, start_ms: int, end_ms: int) -> list[Candle]:
        from market.validators import timeframe_ms

        span = timeframe_ms(interval)
        start = (start_ms // span) * span
        last_closed_start = (end_ms // span) * span - span
        return self.cache.get_closed("bybit-last-price", symbol, interval, start, last_closed_start, end_ms)

    def _replay_symbol(
        self, symbol: str, one_hour: list[Candle], four_hour: list[Candle], start_ms: int,
        end_ms: int, diagnostics: dict[str, int]
    ) -> None:
        features = calculate_features(one_hour, self.settings)
        squeezes = calculate_squeezes(four_hour, self.settings)
        episodes = calculate_episode_series(squeezes, four_hour, self.settings)
        closed_4h_count = 0
        for candle, snapshot in zip(one_hour, features):
            if not start_ms <= candle.start_ms <= end_ms:
                continue
            at_ms = candle.start_ms + HOUR_MS
            while closed_4h_count < len(four_hour) and four_hour[closed_4h_count].start_ms + 4 * HOUR_MS <= at_ms:
                closed_4h_count += 1
            episode = episodes[closed_4h_count - 1] if closed_4h_count else None
            if episode is None:
                continue
            diagnostics["squeeze_recent"] += 1
            event = self.runner.repository.get_or_create_event(
                exchange="bybit", symbol=symbol, squeeze_anchor_time_ms=episode.start_time_ms,
                squeeze_percentile=episode.start_percentile, minimum_bb_width=episode.minimum_bb_width,
                minimum_bb_width_time_ms=episode.minimum_bb_width_time_ms, now_ms=candle.start_ms,
                config_version=self.settings.strategy.config_version,
            )
            snapshot = _with_episode(snapshot, episode)
            _count_features(snapshot, diagnostics)
            diagnostics["features_3_of_5"] += int(snapshot.features_count >= self.settings.states.prepare_min_features)
            diagnostics["breakout_detected"] += int(snapshot.breakout)
            diagnostics["features_4_of_5"] += int(snapshot.features_count >= self.settings.states.early_min_features)
            actions = self.runner.machine.process(event, snapshot, candle.start_ms)
            for action in actions:
                diagnostics[f"{action.signal_type.lower()}_new"] += 1


def _universe_hash(symbols: list[str]) -> str:
    payload = "\n".join(sorted(symbols)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
