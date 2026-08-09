from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from ignition.config import IgnitionSettings
from ignition.data import CachedMarketData
from ignition.indicators import causal_bb_points
from ignition.replay import ReplaySummary
from ignition.repository import IgnitionRepository
from market.models import Candle


HOUR_MS = 3_600_000
HORIZONS = {"15m": 15 * 60_000, "1h": HOUR_MS, "4h": 4 * HOUR_MS, "12h": 12 * HOUR_MS, "24h": 24 * HOUR_MS, "72h": 72 * HOUR_MS}


def build_replay_artifacts(
    settings: IgnitionSettings, repository: IgnitionRepository, cache: CachedMarketData,
    summary: ReplaySummary, output_dir: str | Path, *, positive_pumps: str | Path | None = None,
) -> dict[str, Any]:
    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    episodes = [dict(row) for row in repository.table_rows("squeeze_episodes")]
    signals = [dict(row) for row in repository.table_rows("ignition_signals")]
    outcomes = calculate_outcomes(repository, cache, signals, episodes, summary.period_end_ms)
    _write_csv(destination / "squeeze_episodes.csv", episodes)
    _write_csv(destination / "ignition_signals.csv", signals)
    _write_csv(destination / "signal_outcomes.csv", outcomes)
    false_breakouts = [row for row in signals if row["signal_type"].startswith("FALSE_BREAKOUT")]
    _write_csv(destination / "false_breakouts.csv", false_breakouts)
    hypothesis = hypothesis_rows(episodes, signals, outcomes)
    _write_csv(destination / "hypothesis_report.csv", hypothesis)
    missed = analyze_positive_pumps(positive_pumps, episodes, signals, cache) if positive_pumps else []
    _write_csv(destination / "missed_user_pumps.csv", missed)

    ignition = [row for row in signals if row["signal_type"] in {"IGNITION_UP", "IGNITION_DOWN"}]
    confirmed = [row for row in signals if row["signal_type"] in {"CONFIRMED_UP", "CONFIRMED_DOWN"}]
    signal_times = sorted(row["signal_time"] for row in ignition)
    report = {
        "run_id": summary.run_id,
        "started_at": _iso(summary.started_at_ms),
        "completed_at": _iso(summary.completed_at_ms),
        "code_commit": summary.code_commit,
        "config_hash": summary.config_hash,
        "universe_hash": summary.universe_hash,
        "database_path": str(repository.path.resolve()),
        "exchange_list": list(summary.exchange_list),
        "symbols_total": summary.symbols_total,
        "symbols_processed": summary.symbols_processed,
        "api_errors": summary.api_errors,
        "retries": summary.retries,
        "episodes_total": len(episodes),
        "strong_episodes": sum(.05 < row["minimum_percentile"] <= .10 for row in episodes),
        "extreme_episodes": sum(row["minimum_percentile"] <= .05 for row in episodes),
        "ignition_up_total": sum(row["signal_type"] == "IGNITION_UP" for row in signals),
        "ignition_down_total": sum(row["signal_type"] == "IGNITION_DOWN" for row in signals),
        "confirmed_total": len(confirmed),
        "false_breakouts_total": len(false_breakouts),
        "signals_per_day": len(ignition) / max(1, (summary.period_end_ms - summary.period_start_ms) / (24 * HOUR_MS)),
        "maximum_gap_without_signal_hours": _max_gap_hours(signal_times, summary.period_start_ms, summary.period_end_ms),
        "period_start": _iso(summary.period_start_ms),
        "period_end": _iso(summary.period_end_ms),
        "errors": list(summary.errors),
        "hypothesis_claim": "NOT_EVALUATED" if not hypothesis else "STATISTICS_ONLY_NO_CAUSAL_CLAIM",
    }
    (destination / "replay_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def calculate_outcomes(
    repository: IgnitionRepository, cache: CachedMarketData, signals: list[dict[str, Any]],
    episodes: list[dict[str, Any]], end_ms: int,
) -> list[dict[str, Any]]:
    episode_by_id = {row["episode_id"]: row for row in episodes}
    rows: list[dict[str, Any]] = []
    for signal in signals:
        if signal["signal_type"] not in {"IGNITION_UP", "IGNITION_DOWN"}:
            continue
        source = f"{signal['exchange']}-last-price"
        candles = cache.store.get(
            source, signal["symbol"], "5m", signal["signal_time"], min(end_ms, signal["signal_time"] + 72 * HOUR_MS)
        )
        if not candles:
            continue
        direction = signal["direction"]
        entry = float(signal["signal_price"])
        episode = episode_by_id.get(signal["episode_id"], {})
        values: dict[str, Any] = {}
        for label, span in HORIZONS.items():
            available = [candle for candle in candles if candle.start_ms + 5 * 60_000 <= signal["signal_time"] + span]
            if not available:
                values[f"return_{label}"] = values[f"mfe_{label}"] = values[f"mae_{label}"] = None
                continue
            last = available[-1]
            returns = [_directional_return(direction, entry, candle.close) for candle in available]
            highs = [_directional_return(direction, entry, candle.high if direction == "UP" else candle.low) for candle in available]
            lows = [_directional_return(direction, entry, candle.low if direction == "UP" else candle.high) for candle in available]
            values[f"return_{label}"] = _directional_return(direction, entry, last.close)
            values[f"mfe_{label}"] = max(highs)
            values[f"mae_{label}"] = min(lows)
            maximum_index = max(range(len(highs)), key=highs.__getitem__)
            values[f"time_to_max_{label}"] = (available[maximum_index].start_ms + 5 * 60_000 - signal["signal_time"]) / 60_000
        frozen_low = episode.get("frozen_low"); frozen_high = episode.get("frozen_high")
        values["returned_inside_range"] = int(bool(frozen_low is not None and frozen_high is not None and any(
            frozen_low <= candle.close <= frozen_high for candle in candles
        )))
        values["false_breakout"] = int(any(
            row["episode_id"] == signal["episode_id"] and row["direction"] == direction and row["signal_type"].startswith("FALSE_BREAKOUT")
            for row in signals
        ))
        favorable = [(_directional_return(direction, entry, candle.high if direction == "UP" else candle.low), candle.start_ms + 5 * 60_000) for candle in candles]
        for threshold in (2, 5, 10, 20):
            hit = next((timestamp for move, timestamp in favorable if move >= threshold), None)
            values[f"time_to_{threshold}pct"] = (hit - signal["signal_time"]) / 60_000 if hit else None
        repository.set_outcome(signal["signal_id"], values)
        rows.append({"signal_id": signal["signal_id"], **values})
    return rows


def hypothesis_rows(
    episodes: list[dict[str, Any]], signals: list[dict[str, Any]], outcomes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    outcome_by_signal = {row["signal_id"]: row for row in outcomes}
    episode_by_id = {row["episode_id"]: row for row in episodes}
    ignition = [row for row in signals if row["signal_type"] in {"IGNITION_UP", "IGNITION_DOWN"}]
    signals_by_episode: dict[str, list[dict[str, Any]]] = {}
    for signal in ignition: signals_by_episode.setdefault(signal["episode_id"], []).append(signal)
    joined = [(episode, [(signal, outcome_by_signal.get(signal["signal_id"], {})) for signal in signals_by_episode.get(episode["episode_id"], [])]) for episode in episodes]
    definitions = {
        "minimum_percentile": [("P1_0_2.5", 0, 2.5), ("P2_2.5_5", 2.5, 5), ("P3_5_10", 5, 10), ("P4_10_15", 10, 15), ("P5_15_20", 15, 20), ("P6_20_30_CONTROL", 20, 30)],
        "compression_ratio": [("LT_1.5", -math.inf, 1.5), ("1.5_2.5", 1.5, 2.5), ("2.5_4", 2.5, 4), ("GT_4", 4, math.inf)],
        "duration_hours": [("LT_12H", -math.inf, 12), ("12_24H", 12, 24), ("24_48H", 24, 48), ("GT_48H", 48, math.inf)],
    }
    result: list[dict[str, Any]] = []
    for dimension, groups in definitions.items():
        for group, lower, upper in groups:
            selected = []
            for episode, episode_signals in joined:
                raw = episode.get(dimension)
                value = raw * 100 if dimension == "minimum_percentile" and raw is not None else raw
                if value is not None and lower <= value < upper:
                    selected.append((episode, episode_signals))
            result.append(_group_metrics(dimension, group, selected))
    for variable in ("minimum_percentile", "compression_ratio", "duration_hours", "range_pct"):
        for horizon in ("1h", "4h", "12h", "24h", "72h"):
            pairs = []
            for episode, episode_signals in joined:
                for _, outcome in episode_signals:
                    x = episode.get(variable); y = outcome.get(f"return_{horizon}")
                    if x is not None and y is not None:
                        pairs.append((float(x), abs(float(y))))
            result.append({"dimension": f"correlation:{variable}", "group": f"absolute_move_{horizon}", "episodes": len(pairs), "spearman": spearman(pairs)})
    return result


def _group_metrics(dimension: str, group: str, selected: list[tuple[dict[str, Any], list[tuple[dict[str, Any], dict[str, Any]]]]]) -> dict[str, Any]:
    flattened=[(episode,signal,outcome) for episode,items in selected for signal,outcome in items]
    moves = {horizon: [abs(float(outcome[f"return_{horizon}"])) for _, _, outcome in flattened if outcome.get(f"return_{horizon}") is not None] for horizon in ("1h", "4h", "12h", "24h", "72h")}
    move72 = moves["72h"]
    false = sum(bool(outcome.get("false_breakout")) for _, _, outcome in flattened)
    row: dict[str, Any] = {
        "dimension": dimension, "group": group, "episodes": len(selected),
        "breakouts_up": sum(signal["direction"] == "UP" for _, signal, _ in flattened),
        "breakouts_down": sum(signal["direction"] == "DOWN" for _, signal, _ in flattened),
        "false_breakout_share": false / len(flattened) if flattened else None,
    }
    for horizon, values in moves.items():
        row[f"median_abs_move_{horizon}"] = median(values) if values else None
    row.update({
        "p75_move_72h": _percentile(move72, .75), "p90_move_72h": _percentile(move72, .90),
        "share_ge_5pct": _share(move72, 5), "share_ge_10pct": _share(move72, 10),
        "share_ge_20pct": _share(move72, 20), "share_ge_40pct": _share(move72, 40),
    })
    for metric in ("mfe_72h", "mae_72h"):
        values = [float(outcome[metric]) for _, _, outcome in flattened if outcome.get(metric) is not None]
        row[f"median_{metric}"] = median(values) if values else None
    min_to_breakout=[(signal["signal_time"]-episode["minimum_bb_width_time"])/60_000 for episode,signal,_ in flattened]
    to_max=[float(outcome["time_to_max_72h"]) for _,_,outcome in flattened if outcome.get("time_to_max_72h") is not None]
    row["median_minutes_minimum_to_breakout"] = median(min_to_breakout) if min_to_breakout else None
    row["median_minutes_ignition_to_max_72h"] = median(to_max) if to_max else None
    return row


def analyze_positive_pumps(
    path: str | Path, episodes: list[dict[str, Any]], signals: list[dict[str, Any]], cache: CachedMarketData
) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        return []
    with source.open(newline="", encoding="utf-8-sig") as handle:
        pumps = list(csv.DictReader(handle))
    result = []
    for pump in pumps:
        exchange = pump["exchange"].lower(); symbol = pump["symbol"].replace("-", "").upper()
        timestamp = _parse_time(pump["impulse_start_time"])
        relevant = [row for row in episodes if row["exchange"] == exchange and row["symbol"] == symbol and row["episode_start_time"] <= timestamp and (row["closed_at"] is None or timestamp <= row["closed_at"])]
        episode = max(relevant, key=lambda row: row["episode_start_time"], default=None)
        reason = "OTHER_WITH_EXPLANATION"
        signal = None
        if episode is None:
            with cache.store._connect() as connection:
                exists = connection.execute("SELECT 1 FROM ohlcv_cache WHERE source=? AND symbol=? LIMIT 1", (f"{exchange}-last-price", symbol)).fetchone()
            reason = "NO_SQUEEZE" if exists else "NOT_IN_UNIVERSE"
        else:
            matching = [row for row in signals if row["episode_id"] == episode["episode_id"] and row["signal_type"].startswith("IGNITION")]
            signal = min(matching, key=lambda row: row["signal_time"], default=None)
            if episode["minimum_percentile"] > .10: reason = "SQUEEZE_NOT_STRONG"
            elif episode["release_start_time"] is None: reason = "NO_RELEASE"
            elif signal is None: reason = "NO_RANGE_BREAKOUT"
            else: reason = "DETECTED"
        result.append({
            **pump, "normalized_symbol": symbol, "episode_id": episode.get("episode_id") if episode else None,
            "minimum_percentile": episode.get("minimum_percentile") if episode else None,
            "compression_ratio": episode.get("compression_ratio") if episode else None,
            "duration_hours": episode.get("duration_hours") if episode else None,
            "frozen_high": episode.get("frozen_high") if episode else None, "frozen_low": episode.get("frozen_low") if episode else None,
            "ignition_time": signal.get("signal_time") if signal else None, "confirmed_time": _confirmation_time(episode) if episode else None,
            "reason": reason,
        })
    return result


def spearman(pairs: list[tuple[float, float]]) -> float | None:
    if len(pairs) < 3:
        return None
    xs, ys = zip(*pairs); rx = _ranks(xs); ry = _ranks(ys)
    mean_x = sum(rx) / len(rx); mean_y = sum(ry) / len(ry)
    numerator = sum((x - mean_x) * (y - mean_y) for x, y in zip(rx, ry))
    denominator = math.sqrt(sum((x - mean_x) ** 2 for x in rx) * sum((y - mean_y) ** 2 for y in ry))
    return numerator / denominator if denominator else None


def _ranks(values: Iterable[float]) -> list[float]:
    values = list(values); sorted_indices = sorted(range(len(values)), key=values.__getitem__); ranks = [0.0] * len(values)
    index = 0
    while index < len(values):
        end = index
        while end + 1 < len(values) and values[sorted_indices[end + 1]] == values[sorted_indices[index]]: end += 1
        rank = (index + end + 2) / 2
        for offset in range(index, end + 1): ranks[sorted_indices[offset]] = rank
        index = end + 1
    return ranks


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields); writer.writeheader(); writer.writerows(rows)


def _directional_return(direction: str, entry: float, price: float) -> float:
    return ((price / entry - 1) if direction == "UP" else (entry / price - 1)) * 100


def _percentile(values: list[float], q: float) -> float | None:
    if not values: return None
    ordered = sorted(values); position = (len(ordered) - 1) * q; lower = int(position); upper = min(len(ordered) - 1, lower + 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _share(values: list[float], threshold: float) -> float | None: return sum(value >= threshold for value in values) / len(values) if values else None
def _hash(values: list[str]) -> str: return hashlib.sha256("\n".join(sorted(values)).encode()).hexdigest()
def _iso(value: int) -> str: return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()
def _parse_time(value: str) -> int: return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
def _confirmation_time(episode: dict[str, Any]) -> int | None: return episode.get("confirmed_up_time") or episode.get("confirmed_down_time")
def _max_gap_hours(values: list[int], start: int, end: int) -> float: return max((b - a for a, b in zip([start, *values], [*values, end])), default=end-start) / HOUR_MS
