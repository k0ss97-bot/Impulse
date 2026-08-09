from __future__ import annotations

import time
from datetime import datetime, timezone

from ignition.live import IgnitionLiveRunner


def due_frames(now_ms: int, delays: dict[str, int]) -> tuple[str, ...]:
    """Return due frames in mandatory senior-to-junior order."""
    stamp=datetime.fromtimestamp(now_ms/1000,timezone.utc)
    minute=int(stamp.strftime("%M")); second=int(stamp.strftime("%S"))
    epoch_minute=now_ms//60_000
    since_four=(epoch_minute%240)*60+second
    if delays["4h"] <= since_four < delays["4h"]+60:
        return ("4h", "15m", "5m")
    # Lower timeframes wait for every coincident senior boundary.
    if since_four < delays["4h"]:
        return ()
    since_fifteen=(epoch_minute%15)*60+second
    if delays["15m"] <= since_fifteen < delays["15m"]+60:
        return ("15m", "5m")
    if since_fifteen < delays["15m"]:
        return ()
    since_five=(epoch_minute%5)*60+second
    if delays["5m"] <= since_five < delays["5m"]+60:
        return ("5m",)
    return ()


def run_forever(runner: IgnitionLiveRunner) -> None:
    last_key=None
    while True:
        now=int(time.time()*1000); frames=due_frames(now,{"4h":runner.settings.schedule.scan_4h_delay_seconds,"15m":runner.settings.schedule.scan_15m_delay_seconds,"5m":runner.settings.schedule.scan_5m_delay_seconds})
        key=(now//60_000,frames)
        if frames and key!=last_key:
            print(f"[IGNITION] frames={','.join(frames)} diagnostics={runner.scan(frames,now)}",flush=True); last_key=key
        time.sleep(2)
