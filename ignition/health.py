from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from ignition.repository import IgnitionRepository


def health_report(repository: IgnitionRepository) -> dict[str, object]:
    with repository._connect() as connection:
        journal=connection.execute("PRAGMA journal_mode").fetchone()[0]
        busy=connection.execute("PRAGMA busy_timeout").fetchone()[0]
        active=connection.execute("SELECT COUNT(*) FROM squeeze_episodes WHERE state!='EXPIRED'").fetchone()[0]
        pending=connection.execute("SELECT COUNT(*) FROM ignition_outbox WHERE sent_at IS NULL").fetchone()[0]
        duplicates=connection.execute("SELECT COUNT(*) FROM (SELECT episode_id,direction,signal_type,COUNT(*) n FROM ignition_signals GROUP BY 1,2,3 HAVING n>1)").fetchone()[0]
        last=connection.execute("SELECT MAX(completed_at) FROM ignition_scan_runs").fetchone()[0]
    return {"ok": journal.lower()=="wal" and busy>=30_000 and duplicates==0,"database":str(repository.path.resolve()),"journal_mode":journal,"busy_timeout_ms":busy,"active_episodes":active,"pending_outbox":pending,"semantic_duplicates":duplicates,"last_completed_scan":last,"checked_at":int(time.time()*1000)}
