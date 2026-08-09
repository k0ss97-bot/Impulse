from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path

from ignition.config import IgnitionSettings
from ignition.data import CachedMarketData
from ignition.indicators import FOUR_HOURS_MS, causal_bb_points, project_4h_candle, projected_4h_bb_width
from ignition.machine import IgnitionStateMachine
from ignition.models import IgnitionSignal, SqueezeEpisode
from ignition.repository import IgnitionRepository
from market.adapters import ExchangeAdapter, ExchangeInstrument, crypto_only
from market.models import Candle
from market.validators import validate_candles


HOUR_MS = 60 * 60 * 1000


@dataclass(frozen=True)
class ReplaySummary:
    run_id: str
    started_at_ms: int
    completed_at_ms: int
    period_start_ms: int
    period_end_ms: int
    symbols_total: int
    symbols_processed: int
    api_errors: int
    retries: int
    errors: tuple[dict[str, str], ...]
    config_hash: str
    code_commit: str
    universe_hash: str
    exchange_list: tuple[str, ...]


class IgnitionReplay:
    def __init__(
        self, settings: IgnitionSettings, repository: IgnitionRepository, market_data: CachedMarketData,
        adapters: dict[str, ExchangeAdapter],
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.market_data = market_data
        self.adapters = adapters
        self.config_hash = hashlib.sha256(
            json.dumps(asdict(settings), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.code_commit = _commit()
        self.machine = IgnitionStateMachine(settings, config_hash=self.config_hash, code_commit=self.code_commit)
        self._repository_lock = threading.RLock()

    def run(
        self, *, days: int | None = None, end_ms: int | None = None,
        exchanges: tuple[str, ...] | None = None, symbols: set[str] | None = None,
    ) -> ReplaySummary:
        started = int(time.time() * 1000)
        run_id = str(uuid.uuid4())
        end_ms = end_ms or started
        period_start = end_ms - (days or self.settings.replay.days) * 24 * HOUR_MS
        enabled = exchanges or self.settings.exchanges.enabled
        instruments: list[tuple[ExchangeAdapter, ExchangeInstrument]] = []
        for exchange in enabled:
            adapter = self.adapters[exchange]
            available = crypto_only(self.market_data.instruments(adapter))
            instruments.extend((adapter, item) for item in available if symbols is None or item.normalized_symbol in symbols)
        errors: list[dict[str, str]] = []
        processed = 0
        workers=max(1,min(16,int(os.environ.get("IGNITION_REPLAY_WORKERS","8"))))
        with ThreadPoolExecutor(max_workers=workers,thread_name_prefix="ignition-replay") as pool:
            futures={pool.submit(self._run_instrument,adapter,instrument,period_start,end_ms):(adapter,instrument) for adapter,instrument in instruments}
            for index,future in enumerate(as_completed(futures),start=1):
                adapter,instrument=futures[future]
                try:
                    future.result(); processed+=1; status="ok"
                except Exception as error:
                    errors.append({"exchange":adapter.name,"symbol":instrument.exchange_symbol,"error":str(error)}); status=f"error={error}"
                print(f"[IGNITION REPLAY] {index}/{len(instruments)} {adapter.name}:{instrument.exchange_symbol} {status}",flush=True)
        completed = int(time.time() * 1000)
        universe_hash = hashlib.sha256("\n".join(sorted(
            f"{adapter.name}:{instrument.normalized_symbol}" for adapter, instrument in instruments
        )).encode()).hexdigest()
        return ReplaySummary(
            run_id, started, completed, period_start, end_ms, len(instruments), processed,
            sum(adapter.api_errors for adapter in self.adapters.values()),
            sum(adapter.retries for adapter in self.adapters.values()), tuple(errors), self.config_hash,
            self.code_commit, universe_hash, tuple(enabled),
        )

    def _run_instrument(
        self, adapter: ExchangeAdapter, instrument: ExchangeInstrument, start_ms: int, end_ms: int
    ) -> None:
        four_hour = self.market_data.load(
            adapter, instrument, "4h", start_ms - 32 * 24 * HOUR_MS, end_ms, end_ms
        )
        points = causal_bb_points(four_hour, self.settings.bollinger)
        self._validate_history(four_hour, [], [], intraday_required=False)
        windows = candidate_windows(points, start_ms, end_ms, self.settings)
        fifteen: list[Candle] = []
        five: list[Candle] = []
        skipped_windows=0
        for window_start, window_end in windows:
            fifteen_start=window_start-self.settings.universe.min_closed_15m_bars*15*60_000
            five_start=window_start-self.settings.universe.min_closed_5m_bars*5*60_000
            fifteen_chunk=self.market_data.load(adapter, instrument, "15m", fifteen_start, window_end, end_ms)
            five_chunk=self.market_data.load(adapter, instrument, "5m", five_start, min(end_ms, window_end + 72 * HOUR_MS), end_ms)
            try:
                self._validate_intraday_chunk(fifteen_chunk,"15m",self.settings.universe.min_closed_15m_bars)
                self._validate_intraday_chunk(five_chunk,"5m",self.settings.universe.min_closed_5m_bars)
            except ValueError as error:
                skipped_windows+=1
                print(f"[IGNITION REPLAY] DATA_GAP {adapter.name}:{instrument.exchange_symbol} {window_start}-{window_end}: {error}",flush=True)
                continue
            fifteen.extend(fifteen_chunk); five.extend(five_chunk)
        if windows and skipped_windows==len(windows):
            raise ValueError("all candidate windows have insufficient or damaged intraday history")
        fifteen = sorted({item.start_ms: item for item in fifteen}.values(), key=lambda item: item.start_ms)
        five = sorted({item.start_ms: item for item in five}.values(), key=lambda item: item.start_ms)
        five_buckets: dict[int, list[Candle]] = {}
        for item in five:
            five_buckets.setdefault((item.start_ms // FOUR_HOURS_MS) * FOUR_HOURS_MS, []).append(item)
        prior_four_by_bucket = {
            bucket: [item for item in four_hour if item.start_ms < bucket][-(self.settings.bollinger.period - 1):]
            for bucket in five_buckets
        }
        events: dict[int, dict[str, list[int]]] = {}
        for index, candle in enumerate(four_hour):
            close_time = candle.start_ms + FOUR_HOURS_MS
            if start_ms <= close_time <= end_ms:
                events.setdefault(close_time, {"4h": [], "15m": [], "5m": []})["4h"].append(index)
        for index, candle in enumerate(fifteen):
            close_time = candle.start_ms + 15 * 60_000
            if start_ms <= close_time <= end_ms:
                events.setdefault(close_time, {"4h": [], "15m": [], "5m": []})["15m"].append(index)
        for index, candle in enumerate(five):
            close_time = candle.start_ms + 5 * 60_000
            if start_ms <= close_time <= end_ms:
                events.setdefault(close_time, {"4h": [], "15m": [], "5m": []})["5m"].append(index)

        episode: SqueezeEpisode | None = None
        reset_after_close = 0
        for at_ms in sorted(events):
            frame = events[at_ms]
            for index in frame["4h"]:
                point = points[index]
                before = _episode_fingerprint(episode)
                if episode is not None and episode.state == "EXPIRED":
                    if point is not None and point.percentile > self.settings.squeeze.reset_percentile_min / 100:
                        reset_after_close += 1
                    else:
                        reset_after_close = 0
                    if reset_after_close >= self.settings.squeeze.reset_required_bars:
                        episode = None
                transition = self.machine.process_closed_4h(
                    exchange=adapter.name, symbol=instrument.normalized_symbol,
                    points=points[: index + 1], episode=episode, now_ms=at_ms, armed=episode is None,
                )
                episode = transition.episode if transition.episode.episode_id else None
                if episode is not None and _episode_fingerprint(episode) != before:
                    with self._repository_lock:
                        self.repository.save_episode(episode, at_ms)
                        if point is not None:
                            self.repository.record_snapshot(
                                episode, at_ms, "4h", bb_width=point.width, bb_percentile=point.percentile,
                                price=four_hour[index].close,
                            )
            for index in frame["15m"]:
                if episode is None or episode.state == "EXPIRED":
                    continue
                state_before = episode.state
                expansion = self._projected_expansion(episode, prior_four_by_bucket, five_buckets, at_ms)
                transition = self.machine.process_closed_15m(episode, fifteen[index], expansion, at_ms)
                episode = transition.episode
                if transition.signals or episode.state != state_before:
                    with self._repository_lock:
                        self._persist(transition.signals, episode, at_ms)
                        self.repository.save_episode(episode, at_ms)
                        self.repository.record_snapshot(episode, at_ms, "15m", expansion_ratio=expansion, price=fifteen[index].close)
            for index in frame["5m"]:
                if episode is None or episode.state == "EXPIRED":
                    continue
                state_before = episode.state
                bucket_start = (five[index].start_ms // FOUR_HOURS_MS) * FOUR_HOURS_MS
                available_bucket = [
                    item for item in five_buckets[bucket_start]
                    if item.start_ms + 5 * 60_000 <= at_ms
                ]
                projected = project_4h_candle(available_bucket, bucket_start)
                width = projected_4h_bb_width(
                    prior_four_by_bucket[bucket_start], projected, self.settings.bollinger
                )
                transition = self.machine.process_closed_5m(episode, five[index], width, at_ms)
                episode = transition.episode
                expansion = width / episode.minimum_bb_width if episode.minimum_bb_width else None
                if transition.signals or episode.state != state_before:
                    with self._repository_lock:
                        self._persist(transition.signals, episode, at_ms)
                        self.repository.save_episode(episode, at_ms)
                        self.repository.record_snapshot(
                            episode, at_ms, "5m", projected_width=width, expansion_ratio=expansion, price=five[index].close,
                        )
        if episode is not None:
            with self._repository_lock:
                self.repository.save_episode(episode, end_ms)

    def _projected_expansion(
        self, episode: SqueezeEpisode, prior_four_by_bucket: dict[int, list[Candle]],
        five_buckets: dict[int, list[Candle]], at_ms: int,
    ) -> float | None:
        bucket_start = ((at_ms - 1) // FOUR_HOURS_MS) * FOUR_HOURS_MS
        available = [
            candle for candle in five_buckets.get(bucket_start, [])
            if candle.start_ms + 5 * 60_000 <= at_ms
        ]
        if not available:
            return None
        projected = project_4h_candle(available, bucket_start)
        try:
            width = projected_4h_bb_width(
                prior_four_by_bucket.get(bucket_start, []), projected, self.settings.bollinger
            )
        except ValueError:
            return None
        return width / episode.minimum_bb_width if episode.minimum_bb_width else None

    def _persist(self, signals: tuple[IgnitionSignal, ...], episode: SqueezeEpisode, now_ms: int) -> None:
        for signal in signals:
            # Replay and pre-approval live share transition rules; Telegram remains disconnected.
            self.repository.record_signal(signal, now_ms, payload=None)

    def _validate_history(self, four_hour: list[Candle], fifteen: list[Candle], five: list[Candle], *, intraday_required: bool) -> None:
        checks = [(four_hour, "4h", self.settings.universe.min_closed_4h_bars)]
        if intraday_required:
            checks.extend([
                (fifteen, "15m", self.settings.universe.min_closed_15m_bars),
                (five, "5m", self.settings.universe.min_closed_5m_bars),
            ])
        messages: list[str] = []
        for candles, interval, minimum in checks:
            errors = validate_candles(candles, interval, minimum)
            if errors:
                messages.append(f"{interval}={errors}")
        if messages:
            raise ValueError("; ".join(messages))

    @staticmethod
    def _validate_intraday_chunk(candles: list[Candle], interval: str, minimum: int) -> None:
        errors=validate_candles(candles,interval,minimum)
        if errors: raise ValueError(f"{interval}={errors}")


def candidate_windows(points: list, start_ms: int, end_ms: int, settings: IgnitionSettings) -> list[tuple[int, int]]:
    """Conservative 4H-only windows; reduces API traffic without deciding an IGNITION."""
    threshold=settings.squeeze.detection_percentile_max/100
    reset_threshold=settings.squeeze.reset_percentile_min/100
    valid=[point for point in points if point is not None]
    active_start=None; last_squeeze=None; reset=0; raw=[]
    for index, point in enumerate(valid):
        if point.time_ms < start_ms-4*FOUR_HOURS_MS: continue
        if active_start is None:
            recent=valid[max(0,index-settings.squeeze.window_bars+1):index+1]
            qualifying=[item for item in recent if item.percentile<=threshold]
            if len(qualifying)>=settings.squeeze.required_bars:
                active_start=qualifying[0].time_ms; last_squeeze=point.time_ms; reset=0
        else:
            if point.percentile<=threshold: last_squeeze=point.time_ms; reset=0
            elif point.percentile>reset_threshold: reset+=1
            else: reset=0
            timed_out=last_squeeze is not None and point.time_ms-last_squeeze>=settings.squeeze.expiry_hours*HOUR_MS
            if reset>=settings.squeeze.reset_required_bars or timed_out:
                raw.append((max(start_ms,active_start),min(end_ms,point.time_ms+FOUR_HOURS_MS)))
                active_start=None; last_squeeze=None; reset=0
    if active_start is not None: raw.append((max(start_ms,active_start),end_ms))
    merged=[]
    for left,right in raw:
        if right<=left: continue
        if merged and left<=merged[-1][1]+FOUR_HOURS_MS: merged[-1]=(merged[-1][0],max(merged[-1][1],right))
        else: merged.append((left,right))
    return merged


def _commit() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return "unknown"


def _episode_fingerprint(episode: SqueezeEpisode | None) -> tuple | None:
    if episode is None:
        return None
    return (
        episode.episode_id, episode.state, episode.last_squeeze_time, episode.minimum_bb_width,
        episode.minimum_percentile, episode.duration_4h_bars, episode.reset_bars,
        episode.closed_at, episode.close_reason,
    )
