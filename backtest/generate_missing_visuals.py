from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from config.settings import load_settings
from market.history_store import CandleStore
from notifications.charts import render_chart
from storage.repository import Repository
from backtest.visuals import _action


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--report-dir", required=True)
    args = parser.parse_args()
    settings = load_settings()
    repository = Repository(args.database)
    store = CandleStore(args.database)
    with repository._connect() as conn:
        rows = conn.execute(
            """SELECT f.*, e.symbol, e.event_id FROM feature_snapshots f
               JOIN impulse_events e ON e.event_id=f.event_id
               WHERE f.features_count=3 ORDER BY f.candle_time_ms, e.symbol"""
        ).fetchall()
    rows = random.Random(settings.backtest.random_seed).sample(rows, min(30, len(rows)))
    group_dir = Path(args.report_dir) / "charts" / "early_one_feature_short"
    manifest = []
    report = json.loads((Path(args.report_dir) / "replay_report.json").read_text(encoding="utf-8"))
    start_ms = int(__import__("datetime").datetime.fromisoformat(report["period"]["start_utc"]).timestamp() * 1000)
    end_ms = int(__import__("datetime").datetime.fromisoformat(report["period"]["end_utc"]).timestamp() * 1000)
    for row in rows:
        action = _action(row, "early_one_feature_short")
        symbol = row["symbol"]
        one_hour = store.get("bybit-last-price", symbol, "60", start_ms - 3 * 24 * 3_600_000, end_ms)
        four_hour = store.get("bybit-last-price", symbol, "240", start_ms - 35 * 24 * 3_600_000, end_ms)
        chart = render_chart(symbol, action, four_hour, one_hour, settings, group_dir)
        manifest.append({"event_id": action.event_id, "symbol": symbol, "signal_time_ms": action.candle_time_ms, "chart": chart})
    manifest_path = Path(args.report_dir) / "charts" / "visual_manifest.json"
    full = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    full["early_one_feature_short"] = manifest
    manifest_path.write_text(json.dumps(full, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"early_one_feature_short={len(manifest)}")


if __name__ == "__main__":
    main()
