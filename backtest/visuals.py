from __future__ import annotations

import json
import random
from pathlib import Path

from config.settings import Settings
from market.models import Candle
from notifications.charts import render_chart
from storage.repository import Repository
from strategies.models import EventAction, FeatureSnapshot


def generate_visual_samples(
    repository: Repository, candle_lookup_1h: dict[str, list[Candle]], candle_lookup_4h: dict[str, list[Candle]],
    settings: Settings, output_dir: str | Path
) -> dict[str, list[dict]]:
    """Create the reproducible review sets requested by the specification.

    Missing matplotlib does not change signal state; the manifest remains available for review.
    """
    output = Path(output_dir); output.mkdir(parents=True, exist_ok=True)
    rng = random.Random(settings.backtest.random_seed)
    with repository._connect() as conn:
        signals = conn.execute(
            """SELECT s.*, e.symbol, e.squeeze_anchor_time_ms, f.* FROM signals s
               JOIN impulse_events e ON e.event_id=s.event_id
               JOIN feature_snapshots f ON f.event_id=s.event_id AND f.candle_time_ms=s.candle_time_ms
               ORDER BY s.candle_time_ms"""
        ).fetchall()
        failed = conn.execute(
            """SELECT e.event_id, e.symbol, e.squeeze_anchor_time_ms, f.* FROM impulse_events e
               JOIN feature_snapshots f ON f.event_id=e.event_id
               WHERE e.state='EXPIRED_NO_BREAKOUT' AND f.candle_time_ms=(
                   SELECT MAX(candle_time_ms) FROM feature_snapshots f2 WHERE f2.event_id=e.event_id
               )"""
        ).fetchall()
        one_feature_short = conn.execute(
            """SELECT f.*, e.symbol, e.event_id FROM feature_snapshots f
               JOIN impulse_events e ON e.event_id=f.event_id
               WHERE f.features_count=3 ORDER BY f.candle_time_ms, e.symbol"""
        ).fetchall()
    by_type = {name: [row for row in signals if row["signal_type"] == name] for name in ("PREPARE", "EARLY", "CONFIRMED")}
    selections = {
        "prepare_random": _sample(rng, by_type["PREPARE"], 30),
        "early_random": _sample(rng, by_type["EARLY"], 30),
        "confirmed_all": by_type["CONFIRMED"],
        "prepare_no_breakout": _sample(rng, failed, 20),
        "early_one_feature_short": _sample(rng, one_feature_short, 30),
        "early_highest_mfe": sorted(by_type["EARLY"], key=lambda row: _mfe(row, candle_lookup_1h), reverse=True)[:20],
        "early_highest_mae": sorted(by_type["EARLY"], key=lambda row: _mae(row, candle_lookup_1h))[:20],
    }
    manifest: dict[str, list[dict]] = {}
    for group, rows in selections.items():
        manifest[group] = []
        for row in rows:
            action = _action(row, group)
            symbol = row["symbol"]
            chart = render_chart(symbol, action, candle_lookup_4h.get(symbol, []), candle_lookup_1h.get(symbol, []),
                                 settings, output / group)
            manifest[group].append({
                "event_id": action.event_id, "symbol": symbol, "signal_time_ms": action.candle_time_ms,
                "chart": chart,
            })
    (output / "visual_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _sample(rng: random.Random, rows: list, limit: int) -> list:
    return list(rows) if len(rows) <= limit else rng.sample(rows, limit)


def _mfe(row, candle_lookup: dict[str, list[Candle]], horizon_hours: int = 72) -> float:
    entry = row["price"]
    candles = [
        candle for candle in candle_lookup.get(row["symbol"], [])
        if row["candle_time_ms"] < candle.start_ms <= row["candle_time_ms"] + horizon_hours * 3_600_000
    ]
    return (max((candle.high for candle in candles), default=entry) / entry - 1) * 100


def _mae(row, candle_lookup: dict[str, list[Candle]], horizon_hours: int = 72) -> float:
    entry = row["price"]
    candles = [
        candle for candle in candle_lookup.get(row["symbol"], [])
        if row["candle_time_ms"] < candle.start_ms <= row["candle_time_ms"] + horizon_hours * 3_600_000
    ]
    return (min((candle.low for candle in candles), default=entry) / entry - 1) * 100


def _action(row, group: str) -> EventAction:
    feature = FeatureSnapshot(
        candle_time_ms=row["candle_time_ms"], close=row["close"], sma5=row["sma5"], sma10=row["sma10"],
        sma30=row["sma30"], macd=row["macd"], macd_signal=row["macd_signal"],
        macd_histogram=row["macd_histogram"], rsi=row["rsi"], local_high_20=row["local_high_20"],
        distance_to_high_pct=row["distance_to_high_pct"], feature_a=bool(row["feature_a"]),
        feature_b=bool(row["feature_b"]), feature_c=bool(row["feature_c"]), feature_d=bool(row["feature_d"]),
        feature_e=bool(row["feature_e"]), volume_ratio=row["volume_ratio"],
    )
    signal_type = row["signal_type"] if "signal_type" in row.keys() else "PREPARE"
    return EventAction(
        signal_type=signal_type, event_id=row["event_id"], candle_time_ms=row["candle_time_ms"],
        price=row["price"] if "price" in row.keys() else row["close"],
        breakout_level=row["breakout_level"] if "breakout_level" in row.keys() else feature.local_high_20,
        extension_pct=row["extension_pct"] if "extension_pct" in row.keys() else None,
        extension_label=row["extension_label"] if "extension_label" in row.keys() else None,
        features=feature,
    )
