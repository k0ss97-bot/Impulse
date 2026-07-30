from __future__ import annotations

"""Single-writer scheduler: at a 4H boundary, 4H always completes before 1H."""

from datetime import datetime, timezone
import argparse
import time

from config.settings import load_settings
from runner import ImpulseRunner


def run_cycle(*, now_ms: int | None = None, database: str = "data/impulse_simple.db") -> dict:
    now_ms = now_ms or int(time.time() * 1000)
    moment = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    runner = ImpulseRunner(load_settings(), database)
    result: dict[str, object] = {"timeframe_order": []}
    if moment.hour % 4 == 0:
        result["timeframe_order"].append("4h")
        result["4h"] = runner.scan("4h", now_ms=now_ms)
    result["timeframe_order"].append("1h")
    result["1h"] = runner.scan("1h", now_ms=now_ms)
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="data/impulse_simple.db")
    args = parser.parse_args()
    print(run_cycle(database=args.database))


if __name__ == "__main__":
    main()
