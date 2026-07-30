from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from market.models import Candle
from storage.repository import Repository


HOUR_MS = 60 * 60 * 1000


def build_replay_report(repository: Repository, candle_lookup: dict[str, list[Candle]], start_ms: int,
                        end_ms: int, output_dir: str | Path) -> dict:
    """Frequency is primary. MFE/MAE are outcome observations, never filters."""
    output = Path(output_dir); output.mkdir(parents=True, exist_ok=True)
    with repository._connect() as conn:
        signals = conn.execute(
            """SELECT s.*, e.symbol FROM signals s JOIN impulse_events e ON e.event_id=s.event_id
               WHERE s.candle_time_ms BETWEEN ? AND ? ORDER BY s.candle_time_ms""", (start_ms, end_ms)
        ).fetchall()
        event_rows = conn.execute(
            "SELECT state, COUNT(*) count FROM impulse_events GROUP BY state"
        ).fetchall()
    counts = Counter(row["signal_type"] for row in signals)
    early_rows = [row for row in signals if row["signal_type"] == "EARLY"]
    daily = Counter(_day(row["candle_time_ms"]) for row in signals)
    early_days = sorted({_day(row["candle_time_ms"]) for row in early_rows})
    days = max(1, (end_ms - start_ms) / (24 * HOUR_MS))
    outcomes = [_outcome(row, candle_lookup.get(row["symbol"], [])) for row in early_rows]
    report = {
        "period": {"start_utc": _iso(start_ms), "end_utc": _iso(end_ms), "days": days},
        "frequency": {
            "prepare_total": counts["PREPARE"], "early_total": counts["EARLY"], "confirmed_total": counts["CONFIRMED"],
            "prepare_per_day": counts["PREPARE"] / days, "early_per_day": counts["EARLY"] / days,
            "confirmed_per_day": counts["CONFIRMED"] / days, "median_signals_per_day": median(daily.values()) if daily else 0,
            "maximum_signals_per_day": max(daily.values(), default=0), "maximum_gap_without_early_days": _max_gap(early_days, start_ms, end_ms),
        },
        "symbols": dict(Counter(row["symbol"] for row in signals)),
        "event_states": {row["state"]: row["count"] for row in event_rows},
        "prepare_without_breakout": sum(row["count"] for row in event_rows if row["state"] == "EXPIRED_NO_BREAKOUT"),
        "early_without_confirmed": sum(row["count"] for row in event_rows if row["state"] == "EARLY_UNCONFIRMED"),
        "early_outcomes": outcomes,
    }
    (output / "replay_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_outcomes(output / "early_outcomes.csv", outcomes)
    return report


def _outcome(signal, candles: list[Candle]) -> dict:
    entry_time = int(signal["candle_time_ms"]); entry = float(signal["price"])
    after = [candle for candle in candles if candle.start_ms > entry_time]
    row = {"symbol": signal["symbol"], "signal_time_utc": _iso(entry_time), "entry_price": entry}
    for horizon in (1, 4, 12, 24, 48, 72):
        window = [candle for candle in after if candle.start_ms <= entry_time + horizon * HOUR_MS]
        exact = next((candle for candle in window if candle.start_ms == entry_time + horizon * HOUR_MS), None)
        row[f"return_{horizon}h_pct"] = (exact.close / entry - 1) * 100 if exact else None
        row[f"mfe_{horizon}h_pct"] = (max((candle.high for candle in window), default=entry) / entry - 1) * 100
        row[f"mae_{horizon}h_pct"] = (min((candle.low for candle in window), default=entry) / entry - 1) * 100
    return row


def _write_outcomes(path: Path, outcomes: list[dict]) -> None:
    if not outcomes:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(outcomes[0]))
        writer.writeheader(); writer.writerows(outcomes)


def _max_gap(days: list[str], start_ms: int, end_ms: int) -> int:
    start_day = datetime.fromtimestamp(start_ms / 1000, timezone.utc).date()
    end_day = datetime.fromtimestamp(end_ms / 1000, timezone.utc).date()
    signal_days = {datetime.strptime(day, "%Y-%m-%d").date() for day in days}
    longest = running = 0; day = start_day
    while day <= end_day:
        if day in signal_days:
            running = 0
        else:
            running += 1; longest = max(longest, running)
        day = day.fromordinal(day.toordinal() + 1)
    return longest


def _day(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()
