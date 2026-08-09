from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from ignition.config import load_ignition_settings
from ignition.data import CachedMarketData, data_paths
from ignition.health import health_report
from ignition.live import IgnitionLiveRunner
from ignition.orchestrator import run_forever
from ignition.replay import IgnitionReplay
from ignition.reports import build_replay_artifacts
from ignition.repository import IgnitionRepository
from ignition.visuals import build_visual_report
from market.adapters import BingXAdapter, BybitAdapter


def dependencies():
    settings=load_ignition_settings(); paths=data_paths(); paths.root.mkdir(parents=True,exist_ok=True)
    repository=IgnitionRepository(paths.state_db); cache=CachedMarketData(paths.cache_db)
    adapters={"bybit":BybitAdapter(),"bingx":BingXAdapter()}
    return settings,paths,repository,cache,adapters


def main() -> None:
    parser=argparse.ArgumentParser(description="BB Squeeze Ignition v1 (signal-only)")
    sub=parser.add_subparsers(dest="command",required=True)
    replay=sub.add_parser("replay"); replay.add_argument("--days",type=int,default=90); replay.add_argument("--end-ms",type=int); replay.add_argument("--exchange",action="append"); replay.add_argument("--symbol",action="append"); replay.add_argument("--positive-pumps"); replay.add_argument("--no-api",action="store_true"); replay.add_argument("--no-charts",action="store_true")
    scan=sub.add_parser("scan-once"); scan.add_argument("--frame",action="append",choices=["4h","15m","5m"],required=True)
    sub.add_parser("orchestrator"); sub.add_parser("health")
    args=parser.parse_args(); settings,paths,repository,cache,adapters=dependencies()
    if args.command=="replay":
        repository=IgnitionRepository(paths.root/f"replay_state_{int(time.time()*1000)}.db")
    if getattr(args,"no_api",False): cache.allow_api=False
    if args.command=="health": print(json.dumps(health_report(repository),indent=2)); return
    if args.command=="scan-once": print(json.dumps(IgnitionLiveRunner(settings,repository,cache,adapters).scan(tuple(args.frame)),indent=2)); return
    if args.command=="orchestrator": run_forever(IgnitionLiveRunner(settings,repository,cache,adapters)); return
    engine=IgnitionReplay(settings,repository,cache,adapters)
    summary=engine.run(days=args.days,end_ms=args.end_ms,exchanges=tuple(args.exchange) if args.exchange else None,symbols={s.replace("-","").upper() for s in args.symbol} if args.symbol else None)
    output=paths.reports/summary.run_id
    report=build_replay_artifacts(settings,repository,cache,summary,output,positive_pumps=args.positive_pumps)
    if not args.no_charts:
        episodes=[dict(row) for row in repository.table_rows("squeeze_episodes")]; signals=[dict(row) for row in repository.table_rows("ignition_signals")]
        outcomes=[dict(row) for row in repository.table_rows("signal_outcomes")]
        build_visual_report(episodes,signals,cache,settings,output/"charts",outcomes)
    print(json.dumps(report,indent=2,ensure_ascii=False))


if __name__=="__main__": main()
