from __future__ import annotations

import hashlib
import json
import subprocess
import time
from dataclasses import asdict

from ignition.config import IgnitionSettings
from ignition.context import indicator_context
from ignition.data import CachedMarketData
from ignition.formatters import format_signal
from ignition.indicators import FOUR_HOURS_MS, causal_bb_points, project_4h_candle, projected_4h_bb_width
from ignition.machine import IgnitionStateMachine
from ignition.models import IgnitionSignal, SqueezeEpisode
from ignition.repository import IgnitionRepository
from market.adapters import ExchangeAdapter, ExchangeInstrument, crypto_only
from market.validators import timeframe_ms, validate_candles


HOUR_MS = 3_600_000


class IgnitionLiveRunner:
    """Single-writer scanner. A shared boundary is always processed 4H, then 15M, then 5M."""

    def __init__(self, settings: IgnitionSettings, repository: IgnitionRepository, market: CachedMarketData, adapters: dict[str, ExchangeAdapter]) -> None:
        self.settings=settings; self.repository=repository; self.market=market; self.adapters=adapters
        config_hash = hashlib.sha256(json.dumps(asdict(settings), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        try: commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        except Exception: commit="unknown"
        self.machine=IgnitionStateMachine(settings, config_hash=config_hash, code_commit=commit)
        self._universe: dict[tuple[str, str], ExchangeInstrument] = {}
        self._universe_at=0

    def refresh_universe(self, now_ms: int) -> None:
        if self._universe and now_ms-self._universe_at < self.settings.schedule.universe_refresh_minutes*60_000: return
        fresh={}
        for name in self.settings.exchanges.enabled:
            for item in crypto_only(self.market.instruments(self.adapters[name])): fresh[(name, item.normalized_symbol)] = item
        self._universe=fresh; self._universe_at=now_ms

    def scan(self, frames: tuple[str, ...], now_ms: int | None=None) -> dict[str, int | float]:
        now_ms=now_ms or int(time.time()*1000); self.refresh_universe(now_ms)
        ordered=tuple(frame for frame in ("4h", "15m", "5m") if frame in frames)
        diagnostics={"symbols_total": 0, "symbols_processed": 0, "api_errors": 0, "retries": 0, "signals_new": 0, "elapsed_seconds": 0.0}
        started=time.monotonic()
        for frame in ordered:
            keys=list(self._universe) if frame=="4h" else self.repository.active_candidates()
            diagnostics["symbols_total"] += len(keys)
            for key in keys:
                instrument=self._universe.get(key)
                if instrument is None: continue
                try:
                    diagnostics["signals_new"] += self._scan_instrument(frame, self.adapters[key[0]], instrument, now_ms)
                    diagnostics["symbols_processed"] += 1
                except Exception as error:
                    diagnostics["api_errors"] += 1
                    print(f"WARNING {frame} {key[0]}:{key[1]} failed: {error}", flush=True)
        diagnostics["retries"] = sum(adapter.retries for adapter in self.adapters.values())
        diagnostics["api_errors"] += sum(adapter.api_errors for adapter in self.adapters.values())
        diagnostics["elapsed_seconds"] = round(time.monotonic()-started, 3)
        return diagnostics

    def _scan_instrument(self, frame: str, adapter: ExchangeAdapter, instrument: ExchangeInstrument, now_ms: int) -> int:
        span=timeframe_ms(frame); last_start=(now_ms//span)*span-span
        cursor=self.repository.get_cursor(adapter.name, instrument.normalized_symbol, frame)
        warmup={"4h": max(240, self.settings.bollinger.percentile_lookback_4h_bars+20), "15m": self.settings.universe.min_closed_15m_bars, "5m": self.settings.universe.min_closed_5m_bars}[frame]
        start=(cursor+span) if cursor is not None else last_start-(warmup-1)*span
        candles=self.market.load(adapter, instrument, frame, start-(warmup-1)*span, last_start, now_ms)
        if len(candles)<warmup: raise ValueError(f"need_at_least_{warmup}_closed_{frame}_bars")
        pending=[c for c in candles if c.start_ms>=start]
        new=0
        if frame=="4h":
            points=causal_bb_points(candles, self.settings.bollinger)
            by_time={c.start_ms:i for i,c in enumerate(candles)}
            for candle in pending:
                index=by_time[candle.start_ms]; closed_at=candle.start_ms+span
                episode=self.repository.latest_episode(adapter.name, instrument.normalized_symbol)
                armed=True
                if episode is not None and episode.state=="EXPIRED":
                    point=points[index]
                    if point and point.percentile>self.settings.squeeze.reset_percentile_min/100: episode.reset_bars+=1
                    else: episode.reset_bars=0
                    self.repository.save_episode(episode, closed_at)
                    armed=episode.reset_bars>=self.settings.squeeze.reset_required_bars
                    episode=None
                transition=self.machine.process_closed_4h(exchange=adapter.name,symbol=instrument.normalized_symbol,points=points[:index+1],episode=episode,now_ms=closed_at,armed=armed)
                episode=transition.episode if transition.episode.episode_id else None
                if episode:
                    self.repository.save_episode(episode,closed_at); point=points[index]
                    if point: self.repository.record_snapshot(episode,closed_at,"4h",bb_width=point.width,bb_percentile=point.percentile,price=candle.close)
                self.repository.set_cursor(adapter.name,instrument.normalized_symbol,frame,candle.start_ms)
        else:
            for candle in pending:
                closed_at=candle.start_ms+span; episode=self.repository.active_episode(adapter.name,instrument.normalized_symbol)
                if episode is None: break
                if frame=="15m":
                    expansion=self._expansion(adapter,instrument,closed_at,episode)
                    transition=self.machine.process_closed_15m(episode,candle,expansion,closed_at)
                    self.repository.record_snapshot(episode,closed_at,"15m",expansion_ratio=expansion,price=candle.close)
                else:
                    bucket=(candle.start_ms//FOUR_HOURS_MS)*FOUR_HOURS_MS
                    five=self.market.load(adapter,instrument,"5m",bucket,candle.start_ms,closed_at)
                    projected=project_4h_candle(five,bucket)
                    four=self.market.load(adapter,instrument,"4h",bucket-24*FOUR_HOURS_MS,bucket-FOUR_HOURS_MS,closed_at)
                    width=projected_4h_bb_width(four,projected,self.settings.bollinger)
                    transition=self.machine.process_closed_5m(episode,candle,width,closed_at)
                    expansion=width/episode.minimum_bb_width if episode.minimum_bb_width else None
                    self.repository.record_snapshot(episode,closed_at,"5m",projected_width=width,expansion_ratio=expansion,price=candle.close)
                self.repository.save_episode(transition.episode,closed_at)
                new += self._persist(transition.signals,transition.episode,closed_at,adapter,instrument)
                self.repository.set_cursor(adapter.name,instrument.normalized_symbol,frame,candle.start_ms)
        return new

    def _expansion(self, adapter: ExchangeAdapter, instrument: ExchangeInstrument, at_ms: int, episode: SqueezeEpisode) -> float | None:
        bucket=((at_ms-1)//FOUR_HOURS_MS)*FOUR_HOURS_MS
        five=self.market.load(adapter,instrument,"5m",bucket,at_ms-5*60_000,at_ms)
        if not five: return None
        projected=project_4h_candle(five,bucket)
        four=self.market.load(adapter,instrument,"4h",bucket-24*FOUR_HOURS_MS,bucket-FOUR_HOURS_MS,at_ms)
        width=projected_4h_bb_width(four,projected,self.settings.bollinger)
        return width/episode.minimum_bb_width if episode.minimum_bb_width else None

    def _persist(self, signals: tuple[IgnitionSignal,...], episode: SqueezeEpisode, now_ms: int, adapter: ExchangeAdapter, instrument: ExchangeInstrument) -> int:
        created=0
        for signal in signals:
            payload=None
            if self.settings.notifications.live_enabled:
                fifteen=self.market.load(adapter,instrument,"15m",now_ms-96*15*60_000,now_ms-15*60_000,now_ms)
                ticker=adapter.tickers().get(instrument.exchange_symbol)
                payload=format_signal(signal,episode,indicator_context(fifteen,ticker,None))
            created += int(self.repository.record_signal(signal,now_ms,payload=payload))
        return created
