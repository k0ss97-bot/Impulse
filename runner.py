from __future__ import annotations

import argparse
import hashlib
import json
import logging
import subprocess
import time
from dataclasses import asdict
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from config.settings import Settings, load_settings
from market.bybit_client import BybitClient
from market.history_store import CandleStore
from market.models import Candle, Ticker
from market.universe import eligible_symbols
from market.validators import timeframe_ms, validate_candles
from notifications.charts import render_chart
from notifications.formatters import SignalContext, format_signal
from notifications.outbox import drain_outbox
from notifications.telegram import TelegramClient
from storage.repository import Repository
from strategies.features import calculate_features
from strategies.impulse_simple_v1 import calculate_squeezes, squeeze_episode_at
from strategies.state_machine import StateMachine


LOG = logging.getLogger("impulse_simple")
HOUR_MS = 60 * 60 * 1000


class ImpulseRunner:
    def __init__(self, settings: Settings, database: str, *, charts_dir: str = "data/charts") -> None:
        self.settings = settings
        self.client = BybitClient()
        self.candles = CandleStore(database)
        self.repository = Repository(database)
        self.machine = StateMachine(self.repository, settings)
        self.telegram = TelegramClient()
        self.charts_dir = charts_dir

    def refresh_universe(self) -> list[str]:
        return eligible_symbols(self.client.get_linear_instruments(), self.settings.market.excluded_symbols)

    def scan(self, timeframe: str, *, now_ms: int | None = None, symbols: list[str] | None = None) -> dict[str, int]:
        if timeframe not in {"1h", "4h"}:
            raise ValueError("timeframe must be 1h or 4h")
        now_ms = now_ms or int(time.time() * 1000)
        universe = symbols if symbols is not None else self.refresh_universe()
        run_id = self.repository.begin_scan(timeframe, len(universe), now_ms, self.settings.strategy.config_version)
        diagnostics = _empty_diagnostics()
        diagnostics["universe_total"] = len(universe)
        diagnostics["expired"] += self.repository.expire_stale_squeezes(
            now_ms, self.settings.bollinger.squeeze_valid_hours
        )
        try:
            ticker_map = self.client.get_linear_tickers() if timeframe == "1h" else {}
        except Exception as error:
            LOG.warning("ticker context unavailable: %s", error)
            ticker_map = {}
        try:
            btc_1h = self._load_candles("BTCUSDT", "60", now_ms - 30 * 24 * HOUR_MS, now_ms)
            btc_returns = _btc_returns(btc_1h)
        except Exception as error:
            # BTC is display context; loss of it must never block a valid signal.
            LOG.warning("BTC context unavailable: %s", error)
            btc_returns = {}
        errors = 0
        for symbol in universe:
            try:
                one_hour, four_hour = self._symbol_candles(symbol, now_ms)
                if timeframe == "4h":
                    self._scan_4h(symbol, four_hour, now_ms, diagnostics)
                else:
                    self._scan_1h(symbol, one_hour, four_hour, ticker_map.get(symbol), btc_returns, now_ms, diagnostics)
                diagnostics["data_ok"] += 1
            except Exception as error:  # One bad listing must not interrupt the market-wide scan.
                errors += 1
                LOG.warning("symbol=%s scan failed: %s", symbol, error)
        if self.settings.notifications.prepare_digest_enabled:
            self.repository.queue_prepare_digest(now_ms, self.settings.notifications.prepare_digest_interval_hours)
        sent, failed = drain_outbox(
            self.repository, self.telegram, now_ms,
            early_batch_threshold=self.settings.notifications.early_batch_threshold_per_hour,
        )
        diagnostics["telegram_sent"] += sent
        diagnostics["telegram_failed"] += failed
        self.repository.finish_scan(run_id, int(time.time() * 1000), diagnostics["data_ok"], errors, diagnostics)
        LOG.info("[IMPULSE SIMPLE %s] %s", timeframe.upper(), " ".join(f"{k}={v}" for k, v in diagnostics.items()))
        return diagnostics

    def _symbol_candles(self, symbol: str, now_ms: int) -> tuple[list[Candle], list[Candle]]:
        # 35d holds 120 BB-width observations after the 20-bar BB warmup; 1H includes enough history for all indicators.
        one_hour = self._load_candles(symbol, "60", now_ms - 10 * 24 * HOUR_MS, now_ms)
        four_hour = self._load_candles(symbol, "240", now_ms - 40 * 24 * HOUR_MS, now_ms)
        errors_1h = validate_candles(one_hour, "60", self.settings.market.min_1h_bars)
        errors_4h = validate_candles(four_hour, "240", self.settings.market.min_4h_bars)
        if errors_1h or errors_4h:
            raise ValueError(f"OHLC validation failed 1h={errors_1h} 4h={errors_4h}")
        return one_hour, four_hour

    def _load_candles(self, symbol: str, interval: str, start_ms: int, now_ms: int) -> list[Candle]:
        span = timeframe_ms(interval)
        start = (start_ms // span) * span
        last_closed_start = (now_ms // span) * span - span
        missing = self.candles.missing_start_times("bybit-last-price", symbol, interval, start, last_closed_start)
        if missing:
            # Query only ranges with absent cache rows. Bybit pages backwards from the oldest known timestamp.
            for range_start, range_end in _contiguous_ranges(missing, span):
                downloaded = list(self.client.iter_klines(symbol, interval, start_ms=range_start, end_ms=range_end))
                allowed = set(range(range_start, range_end + 1, span))
                self.candles.put_many(
                    "bybit-last-price", symbol, interval,
                    [candle for candle in downloaded if candle.start_ms in allowed],
                )
        return self.candles.get_closed("bybit-last-price", symbol, interval, start, last_closed_start, now_ms)

    def _scan_4h(self, symbol: str, candles: list[Candle], now_ms: int, diagnostics: dict[str, int]) -> None:
        squeezes = calculate_squeezes(candles, self.settings)
        episode = squeeze_episode_at(squeezes, candles, candles[-1].start_ms + 4 * HOUR_MS, self.settings)
        if episode is not None:
            self.repository.get_or_create_event(
                exchange="bybit", symbol=symbol, squeeze_anchor_time_ms=episode.start_time_ms,
                squeeze_percentile=episode.start_percentile, minimum_bb_width=episode.minimum_bb_width,
                minimum_bb_width_time_ms=episode.minimum_bb_width_time_ms, now_ms=now_ms,
                config_version=self.settings.strategy.config_version,
            )
            diagnostics["squeeze_recent"] += 1

    def _scan_1h(
        self, symbol: str, one_hour: list[Candle], four_hour: list[Candle], ticker: Ticker | None,
        btc_returns: dict[int, float | None], now_ms: int, diagnostics: dict[str, int]
    ) -> None:
        features = calculate_features(one_hour, self.settings)
        squeezes = calculate_squeezes(four_hour, self.settings)
        cursor = self.repository.get_cursor(symbol, "1h")
        # First live start observes the last fully closed candle; later starts replay every missed hour in order.
        if cursor is None:
            cursor = one_hour[-2].start_ms if len(one_hour) > 1 else 0
        for candle, snapshot in zip(one_hour, features):
            if candle.start_ms <= cursor:
                continue
            episode = squeeze_episode_at(squeezes, four_hour, candle.start_ms + HOUR_MS, self.settings)
            if episode is None:
                self.repository.set_cursor(symbol, "1h", candle.start_ms)
                continue
            diagnostics["squeeze_recent"] += 1
            event = self.repository.get_or_create_event(
                exchange="bybit", symbol=symbol, squeeze_anchor_time_ms=episode.start_time_ms,
                squeeze_percentile=episode.start_percentile, minimum_bb_width=episode.minimum_bb_width,
                minimum_bb_width_time_ms=episode.minimum_bb_width_time_ms, now_ms=now_ms,
                config_version=self.settings.strategy.config_version,
            )
            snapshot = _with_episode(snapshot, episode)
            _count_features(snapshot, diagnostics)
            if snapshot.features_count >= self.settings.states.prepare_min_features:
                diagnostics["features_3_of_5"] += 1
            if snapshot.breakout:
                diagnostics["breakout_detected"] += 1
            if snapshot.features_count >= self.settings.states.early_min_features:
                diagnostics["features_4_of_5"] += 1
            def build_delivery(action):
                delivery_enabled = {
                    "PREPARE": self.settings.notifications.send_prepare,
                    "EARLY": self.settings.notifications.send_early,
                    "CONFIRMED": self.settings.notifications.send_confirmed,
                }[action.signal_type]
                if not delivery_enabled:
                    return None, None
                try:
                    oi_changes = _oi_changes(self.client.get_open_interest_history(symbol, "1h", 30))
                except Exception as error:
                    LOG.warning("symbol=%s OI context unavailable: %s", symbol, error)
                    oi_changes = {1: None, 4: None, 24: None}
                context = _build_context(
                    action.candle_time_ms, episode.start_time_ms, episode.start_percentile, ticker, btc_returns, oi_changes,
                )
                chart = None
                if self.settings.notifications.attach_chart and action.signal_type in {"PREPARE", "EARLY"}:
                    try:
                        chart = render_chart(symbol, action, four_hour, one_hour, self.settings, self.charts_dir)
                    except Exception as error:
                        # A visual aid cannot discard the already-persistent signal notification.
                        LOG.warning("symbol=%s chart generation failed: %s", symbol, error)
                return format_signal(action, context), chart

            candle_btc = btc_returns.get(candle.start_ms, {})
            actions = self.machine.process(
                event, snapshot, now_ms, delivery_builder=build_delivery,
                feature_context={
                    "funding": ticker.funding_rate if ticker else None,
                    "btc_return_4h": candle_btc.get(4),
                },
            )
            event_after = self.repository.get_event(event.event_id)
            if event_after.state in {"EXPIRED_NO_BREAKOUT", "EARLY_UNCONFIRMED"} and event.state != event_after.state:
                diagnostics["expired"] += 1
            for action in actions:
                diagnostics[f"{action.signal_type.lower()}_new"] += 1
            self.repository.set_cursor(symbol, "1h", candle.start_ms)


def _contiguous_ranges(items: list[int], step: int) -> list[tuple[int, int]]:
    if not items:
        return []
    ranges: list[tuple[int, int]] = []
    start = previous = items[0]
    for value in items[1:]:
        if value != previous + step:
            ranges.append((start, previous))
            start = value
        previous = value
    ranges.append((start, previous))
    return ranges


def _empty_diagnostics() -> dict[str, int]:
    return {
        "universe_total": 0, "data_ok": 0, "squeeze_recent": 0, "feature_a_passed": 0,
        "feature_b_passed": 0, "feature_c_passed": 0, "feature_d_passed": 0, "feature_e_passed": 0,
        "features_3_of_5": 0, "prepare_new": 0, "breakout_detected": 0, "features_4_of_5": 0,
        "early_new": 0, "confirmed_new": 0, "expired": 0, "duplicates_suppressed": 0,
        "telegram_sent": 0, "telegram_failed": 0,
    }


def _count_features(snapshot, diagnostics: dict[str, int]) -> None:
    diagnostics["feature_a_passed"] += int(snapshot.feature_a)
    diagnostics["feature_b_passed"] += int(snapshot.feature_b)
    diagnostics["feature_c_passed"] += int(snapshot.feature_c)
    diagnostics["feature_d_passed"] += int(snapshot.feature_d)
    diagnostics["feature_e_passed"] += int(snapshot.feature_e)


def _with_episode(snapshot, episode):
    return replace(
        snapshot, minimum_episode_bb_width=episode.minimum_bb_width,
        current_bb_width=episode.current_bb_width,
        previous_closed_4h_bb_width=episode.previous_closed_bb_width,
    )


def _btc_returns(candles: list[Candle]) -> dict[int, dict[int, float | None]]:
    result: dict[int, dict[int, float | None]] = {}
    by_time = {candle.start_ms: candle for candle in candles}
    for candle in candles:
        values: dict[int, float | None] = {}
        for hours in (1, 4, 24):
            base = by_time.get(candle.start_ms - hours * HOUR_MS)
            values[hours] = ((candle.close / base.close - 1) * 100) if base and base.close else None
        result[candle.start_ms] = values
    return result


def _build_context(candle_time_ms: int, anchor_ms: int, percentile: float, ticker: Ticker | None,
                   btc_returns: dict[int, dict[int, float | None]], oi_changes: dict[int, float | None]) -> SignalContext:
    btc = btc_returns.get(candle_time_ms, {})
    return SignalContext(
        squeeze_hours_ago=(candle_time_ms - anchor_ms) / HOUR_MS, squeeze_percentile=percentile,
        turnover_24h=ticker.turnover_24h if ticker else None, funding=ticker.funding_rate if ticker else None,
        oi_change_1h=oi_changes.get(1), oi_change_4h=oi_changes.get(4), oi_change_24h=oi_changes.get(24),
        spread_pct=ticker.spread_pct if ticker else None, btc_return_1h=btc.get(1), btc_return_4h=btc.get(4),
        btc_return_24h=btc.get(24),
    )


def _oi_changes(values: list[tuple[int, float]]) -> dict[int, float | None]:
    if not values:
        return {1: None, 4: None, 24: None}
    end_time, end_value = values[-1]
    result: dict[int, float | None] = {}
    for hours in (1, 4, 24):
        candidates = [value for timestamp, value in values if timestamp <= end_time - hours * HOUR_MS]
        baseline = candidates[-1] if candidates else None
        result[hours] = (end_value / baseline - 1) * 100 if baseline else None
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Signal-only Bybit Impulse Simple scanner")
    parser.add_argument("command", choices=["scan", "replay", "test-telegram"], nargs="?", default="scan")
    parser.add_argument("--timeframe", choices=["1h", "4h"], default="1h")
    parser.add_argument("--database", default="data/impulse_simple.db")
    parser.add_argument("--cache-database", help="Read-only OHLCV source for an offline replay; never calls the API")
    parser.add_argument("--config", default="config/impulse_simple_v1.yaml")
    parser.add_argument("--symbol", action="append", dest="symbols")
    parser.add_argument("--days", type=int, help="Replay length; defaults to the fixed configuration value")
    parser.add_argument("--end-ms", type=int, help="Fixed replay end timestamp in UTC milliseconds")
    parser.add_argument("--report-dir", default="reports")
    parser.add_argument("--no-charts", action="store_true", help="Skip replay chart rendering but still create metrics")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = load_settings(args.config)
    runner = ImpulseRunner(settings, args.database)
    if args.command == "test-telegram":
        response = runner.telegram.get_me()
        if response.get("ok") is not True:
            raise SystemExit("Telegram getMe failed")
        runner.telegram.send_test_message()
        print("Telegram getMe and thread test passed")
        return
    if args.command == "replay":
        from backtest.replay import ReplayEngine
        from backtest.reports import build_replay_report

        replay = ReplayEngine(settings, args.database, cache_database=args.cache_database)
        result = replay.run(args.days, symbols=args.symbols, end_ms=args.end_ms)
        with replay.runner.repository._connect() as conn:
            symbols = [row["symbol"] for row in conn.execute("SELECT DISTINCT symbol FROM impulse_events")]
        candle_lookup = {
            symbol: replay.cache.get(
                "bybit-last-price", symbol, "60", result.period_start_ms - 3 * 24 * HOUR_MS, result.period_end_ms
            )
            for symbol in symbols
        }
        report = build_replay_report(
            replay.runner.repository, candle_lookup, result.period_start_ms, result.period_end_ms, args.report_dir,
            audit={
                "run_id": result.run_id,
                "commit_hash": _git_commit_hash(),
                "config_hash": _config_hash(settings),
                "universe_hash": result.universe_hash,
                "started_at": _iso(result.started_at_ms),
                "completed_at": _iso(result.completed_at_ms),
                "database_path": str(Path(args.database).resolve()),
                "cache_database_path": str(Path(args.cache_database).resolve()) if args.cache_database else None,
                "processed_symbols": result.symbols_analyzed,
                "universe_symbols": result.symbols_requested,
                "replay_errors": result.errors,
                "excluded_symbols": result.excluded_symbols,
            },
        )
        if not args.no_charts:
            from backtest.visuals import generate_visual_samples

            four_hour_lookup = {
                symbol: replay.cache.get(
                    "bybit-last-price", symbol, "240", result.period_start_ms - 35 * 24 * HOUR_MS,
                    result.period_end_ms
                )
                for symbol in symbols
            }
            generate_visual_samples(
                replay.runner.repository, candle_lookup, four_hour_lookup, settings, Path(args.report_dir) / "charts"
            )
        print("Replay technical implementation completed. Frequency and outcomes require user review.")
        print(report["frequency"])
        return
    runner.scan(args.timeframe, symbols=args.symbols)


def _config_hash(settings: Settings) -> str:
    payload = json.dumps(asdict(settings), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _git_commit_hash() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def _iso(milliseconds: int) -> str:
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat()


if __name__ == "__main__":
    main()
