from __future__ import annotations

"""Single-writer scheduler: at a 4H boundary, 4H always completes before 1H."""

from datetime import datetime, timedelta, timezone
import argparse
import logging
import time

from config.settings import load_settings
from runner import ImpulseRunner


LOG = logging.getLogger("impulse_simple.orchestrator")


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


def next_cycle_at(now: datetime, scan_1h_delay_seconds: int, scan_4h_delay_seconds: int) -> datetime:
    """Return the next UTC close-processing time.

    Four-hour boundaries use the longer delay, then run_cycle serially executes
    the closed 4H candle before the closed 1H candle.
    """
    next_hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    delay = scan_4h_delay_seconds if next_hour.hour % 4 == 0 else scan_1h_delay_seconds
    return next_hour + timedelta(seconds=delay)


def run_forever(*, database: str = "data/impulse_simple.db") -> None:
    settings = load_settings()
    LOG.info("Bothost orchestrator started; database=%s", database)
    while True:
        cycle_started = datetime.now(timezone.utc)
        try:
            run_cycle(now_ms=int(cycle_started.timestamp() * 1000), database=database)
        except Exception:
            # Keep the container alive through a transient exchange/network failure.
            LOG.exception("orchestrator cycle failed")
        target = next_cycle_at(
            datetime.now(timezone.utc),
            settings.schedule.scan_1h_delay_seconds,
            settings.schedule.scan_4h_delay_seconds,
        )
        wait_seconds = max(1.0, (target - datetime.now(timezone.utc)).total_seconds())
        LOG.info("next cycle at %s", target.isoformat())
        time.sleep(wait_seconds)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", default="data/impulse_simple.db")
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.loop:
        run_forever(database=args.database)
    else:
        print(run_cycle(database=args.database))


if __name__ == "__main__":
    main()
