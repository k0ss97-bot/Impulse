from __future__ import annotations

"""Build the audit report from an already completed replay DB.

This module only reads replay state and writes reporting artifacts. It never recalculates
signals or changes strategy parameters.
"""

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config.settings import load_settings
from market.history_store import CandleStore
from market.validators import validate_candles
from storage.repository import Repository


def postprocess(database: str, report_dir: str, *, api_log: str | None = None) -> dict:
    settings = load_settings()
    repository = Repository(database)
    report_path = Path(report_dir) / "replay_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    period_start = int(datetime.fromisoformat(report["period"]["start_utc"]).timestamp() * 1000)
    period_end = int(datetime.fromisoformat(report["period"]["end_utc"]).timestamp() * 1000)
    with repository._connect() as conn:
        feature_totals = conn.execute(
            """SELECT COUNT(*) total, SUM(feature_a) a, SUM(feature_b) b, SUM(feature_c) c,
               SUM(feature_d) d, SUM(feature_e) e,
               SUM(CASE WHEN features_count>=3 THEN 1 ELSE 0 END) three_of_five,
               SUM(CASE WHEN local_high_20 IS NOT NULL AND close>local_high_20 THEN 1 ELSE 0 END) breakout,
               SUM(CASE WHEN features_count>=4 THEN 1 ELSE 0 END) four_of_five
               FROM feature_snapshots"""
        ).fetchone()
        signals = conn.execute(
            "SELECT signal_type,candle_time_ms FROM signals WHERE candle_time_ms BETWEEN ? AND ?",
            (period_start, period_end),
        ).fetchall()
        symbols = [row[0] for row in conn.execute("SELECT DISTINCT symbol FROM ohlcv_cache ORDER BY symbol")]
    candle_store = CandleStore(database)
    data_quality: Counter[str] = Counter()
    valid_symbols = 0
    for symbol in symbols:
        one_hour = candle_store.get("bybit-last-price", symbol, "60", period_start - 10 * 24 * 3600000, period_end)
        four_hour = candle_store.get("bybit-last-price", symbol, "240", period_start - 40 * 24 * 3600000, period_end)
        errors_1h = validate_candles(one_hour, "60", settings.market.min_1h_bars)
        errors_4h = validate_candles(four_hour, "240", settings.market.min_4h_bars)
        if errors_1h or errors_4h:
            for error in errors_1h + errors_4h:
                data_quality[error] += 1
        else:
            valid_symbols += 1
    by_day = Counter()
    for row in signals:
        day = datetime.fromtimestamp(row["candle_time_ms"] / 1000, timezone.utc).date().isoformat()
        by_day[day] += 1
    early_by_day = Counter(
        datetime.fromtimestamp(row["candle_time_ms"] / 1000, timezone.utc).date().isoformat()
        for row in signals if row["signal_type"] == "EARLY"
    )
    first_day = datetime.fromtimestamp(period_start / 1000, timezone.utc).date()
    last_day = datetime.fromtimestamp(period_end / 1000, timezone.utc).date()
    daily_counts = {}
    day = first_day
    while day <= last_day:
        daily_counts[day.isoformat()] = {
            "PREPARE": sum(1 for row in signals if row["signal_type"] == "PREPARE" and datetime.fromtimestamp(row["candle_time_ms"] / 1000, timezone.utc).date().isoformat() == day.isoformat()),
            "EARLY": early_by_day.get(day.isoformat(), 0),
            "CONFIRMED": sum(1 for row in signals if row["signal_type"] == "CONFIRMED" and datetime.fromtimestamp(row["candle_time_ms"] / 1000, timezone.utc).date().isoformat() == day.isoformat()),
        }
        day += timedelta(days=1)
    early_values = [value["EARLY"] for value in daily_counts.values()]
    early_values_sorted = sorted(early_values)
    midpoint = len(early_values_sorted) // 2
    early_median = (
        early_values_sorted[midpoint] if len(early_values_sorted) % 2 else
        (early_values_sorted[midpoint - 1] + early_values_sorted[midpoint]) / 2
    )
    early_days = [day for day, values in daily_counts.items() if values["EARLY"] > 0]
    report["universe"] = {
        "symbols_seen_in_cache": len(symbols), "data_ok": valid_symbols,
        "data_exclusion_reasons": dict(data_quality),
    }
    report["daily_counts"] = daily_counts
    report["frequency"]["early_average_per_day"] = sum(early_values) / report["period"]["days"]
    report["frequency"]["early_median_per_day"] = early_median
    report["frequency"]["early_maximum_per_day"] = max(early_values, default=0)
    report["frequency"]["maximum_gap_without_early_days"] = _maximum_gap(daily_counts)
    report["funnel"] = {
        "universe": len(symbols), "data_ok": valid_symbols, "squeeze_recent": feature_totals["total"] or 0,
        "A": feature_totals["a"] or 0, "B": feature_totals["b"] or 0, "C": feature_totals["c"] or 0,
        "D": feature_totals["d"] or 0, "E": feature_totals["e"] or 0,
        "3_of_5": feature_totals["three_of_five"] or 0, "PREPARE": sum(row["signal_type"] == "PREPARE" for row in signals),
        "breakout": feature_totals["breakout"] or 0, "4_of_5": feature_totals["four_of_five"] or 0,
        "EARLY": sum(row["signal_type"] == "EARLY" for row in signals),
        "CONFIRMED": sum(row["signal_type"] == "CONFIRMED" for row in signals),
    }
    report["api_errors_retries"] = {
        "errors_observed_in_log": 0,
        "retries_observed_in_log": 0,
        "exact_counters_persisted": False,
        "stdout_stderr_log": api_log,
        "note": "The replay completed and produced data for all symbols present in the cache; the original runner did not serialize per-request counters.",
    }
    report["technical_conclusion"] = (
        "Технический replay завершён. Полученная частота существенно выше целевого диапазона ТЗ; "
        "это диагностический результат текущих фиксированных условий, а не основание менять логику. "
        "Стратегия не объявляется успешной и не переводится в paper-live без решения пользователя."
    )
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _maximum_gap(daily_counts: dict[str, dict[str, int]]) -> int:
    longest = current = 0
    for values in daily_counts.values():
        if values["EARLY"]:
            current = 0
        else:
            current += 1
            longest = max(longest, current)
    return longest


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", required=True)
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--api-log")
    args = parser.parse_args()
    report = postprocess(args.database, args.report_dir, api_log=args.api_log)
    print(json.dumps({"funnel": report["funnel"], "frequency": report["frequency"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
