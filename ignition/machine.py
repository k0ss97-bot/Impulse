from __future__ import annotations

from ignition.config import IgnitionSettings
from ignition.models import BBPoint, IgnitionSignal, SqueezeEpisode, Transition
from market.models import Candle


HOUR_MS = 60 * 60 * 1000


class IgnitionStateMachine:
    """The single state machine used by live scans and causal replay."""

    def __init__(self, settings: IgnitionSettings, *, config_hash: str = "", code_commit: str = "") -> None:
        self.settings = settings
        self.config_hash = config_hash
        self.code_commit = code_commit

    def process_closed_4h(
        self,
        *,
        exchange: str,
        symbol: str,
        points: list[BBPoint | None],
        episode: SqueezeEpisode | None,
        now_ms: int,
        armed: bool = True,
    ) -> Transition:
        valid = [(index, point) for index, point in enumerate(points) if point is not None]
        if not valid:
            if episode is not None:
                self._expire_if_needed(episode, now_ms)
            return Transition(episode) if episode is not None else Transition(_empty_episode(exchange, symbol))
        current_index, current = valid[-1]
        threshold = self.settings.squeeze.detection_percentile_max / 100
        reset_threshold = self.settings.squeeze.reset_percentile_min / 100
        recent = [point for point in points[max(0, current_index - self.settings.squeeze.window_bars + 1) : current_index + 1] if point is not None]
        qualifying = [point for point in recent if point.percentile <= threshold]

        created = False
        if episode is None and armed and len(qualifying) >= self.settings.squeeze.required_bars:
            start = qualifying[0].time_ms
            minimum = min(qualifying, key=lambda item: item.width)
            min_percentile = min(item.percentile for item in qualifying)
            duration_bars = sum(1 for _, point in valid if start <= point.time_ms <= current.time_ms and point.percentile <= threshold)
            episode = SqueezeEpisode(
                episode_id=f"{exchange}:{symbol}:{start}", exchange=exchange, symbol=symbol,
                episode_start_time=start, last_squeeze_time=current.time_ms,
                minimum_bb_width=minimum.width, minimum_bb_width_time=minimum.time_ms,
                minimum_percentile=min_percentile, median_bb_width_lookback=minimum.median_lookback,
                compression_ratio=minimum.median_lookback / minimum.width if minimum.width else 0.0,
                duration_4h_bars=duration_bars, duration_hours=(current.time_ms - start) / HOUR_MS + 4,
                config_hash=self.config_hash, code_commit=self.code_commit,
            )
            created = True

        if episode is None:
            return Transition(_empty_episode(exchange, symbol))
        if episode.state == "EXPIRED":
            return Transition(episode)

        if created:
            return Transition(episode)

        if current.percentile <= threshold and episode.release_start_time is None:
            is_new_squeeze_bar = current.time_ms > episode.last_squeeze_time
            episode.last_squeeze_time = current.time_ms
            episode.duration_4h_bars += int(is_new_squeeze_bar)
            episode.duration_hours = (current.time_ms - episode.episode_start_time) / HOUR_MS + 4
            episode.minimum_percentile = min(episode.minimum_percentile, current.percentile)
            if current.width < episode.minimum_bb_width:
                episode.minimum_bb_width = current.width
                episode.minimum_bb_width_time = current.time_ms
                episode.median_bb_width_lookback = current.median_lookback
            episode.compression_ratio = (
                episode.median_bb_width_lookback / episode.minimum_bb_width if episode.minimum_bb_width else 0.0
            )
            episode.reset_bars = 0
        elif current.percentile > reset_threshold and not episode.has_ignition:
            episode.reset_bars += 1
        else:
            episode.reset_bars = 0

        if episode.reset_bars >= self.settings.squeeze.reset_required_bars and not episode.has_ignition:
            self._close(episode, now_ms, "VOLATILITY_NORMALIZED")
        self._expire_if_needed(episode, now_ms)
        return Transition(episode)

    def process_closed_15m(
        self, episode: SqueezeEpisode, candle: Candle, expansion: float | None, now_ms: int
    ) -> Transition:
        if episode.state == "EXPIRED":
            return Transition(episode)
        if candle.start_ms < episode.episode_start_time:
            return Transition(episode)
        if episode.release_start_time is None:
            episode.update_range(candle.open, candle.high, candle.low, candle.close)
            return Transition(episode)
        signals: list[IgnitionSignal] = []
        if episode.ignition_up_time is not None and not episode.confirmation_checked_up:
            if candle.start_ms + 15 * 60_000 > episode.ignition_up_time:
                episode.confirmation_checked_up = True
                if candle.close > float(episode.frozen_high) and (expansion or 0) >= self.settings.release.confirmation_expansion_ratio:
                    episode.state = "CONFIRMED_UP"; episode.confirmed_up_time = now_ms
                    signals.append(self._signal(episode, "UP", "CONFIRMED_UP", candle, float(episode.frozen_high), expansion or 0, now_ms))
                elif float(episode.frozen_low) <= candle.close <= float(episode.frozen_high):
                    episode.state = "FALSE_BREAKOUT_UP"; episode.false_breakout_up_time = now_ms
                    signals.append(self._signal(episode, "UP", "FALSE_BREAKOUT_UP", candle, float(episode.frozen_high), expansion or 0, now_ms))
        if episode.ignition_down_time is not None and not episode.confirmation_checked_down:
            if candle.start_ms + 15 * 60_000 > episode.ignition_down_time:
                episode.confirmation_checked_down = True
                if candle.close < float(episode.frozen_low) and (expansion or 0) >= self.settings.release.confirmation_expansion_ratio:
                    episode.state = "CONFIRMED_DOWN"; episode.confirmed_down_time = now_ms
                    signals.append(self._signal(episode, "DOWN", "CONFIRMED_DOWN", candle, float(episode.frozen_low), expansion or 0, now_ms))
                elif float(episode.frozen_low) <= candle.close <= float(episode.frozen_high):
                    episode.state = "FALSE_BREAKOUT_DOWN"; episode.false_breakout_down_time = now_ms
                    signals.append(self._signal(episode, "DOWN", "FALSE_BREAKOUT_DOWN", candle, float(episode.frozen_low), expansion or 0, now_ms))
        self._close_after_confirmation(episode, now_ms)
        return Transition(episode, tuple(signals))

    def process_closed_5m(
        self, episode: SqueezeEpisode, candle: Candle, projected_width: float, now_ms: int
    ) -> Transition:
        if episode.state in {"EXPIRED", "CONFIRMED_UP", "CONFIRMED_DOWN"} or episode.squeeze_high is None or episode.squeeze_low is None:
            return Transition(episode)
        ratio = projected_width / episode.minimum_bb_width if episode.minimum_bb_width else 0.0
        rising = episode.previous_projected_width is not None and projected_width > episode.previous_projected_width
        episode.previous_projected_width = projected_width
        if episode.release_start_time is None and ratio >= self.settings.release.started_expansion_ratio and rising:
            episode.release_start_time = now_ms
            episode.frozen_high = episode.squeeze_high
            episode.frozen_low = episode.squeeze_low
            episode.state = "RELEASE_STARTED"

        signals: list[IgnitionSignal] = []
        if episode.release_start_time is not None and episode.squeeze_class in {"STRONG", "EXTREME"}:
            buffer = self.settings.breakout.buffer_pct / 100
            if ratio >= self.settings.release.ignition_expansion_ratio:
                if episode.ignition_up_time is None and candle.close > float(episode.frozen_high) * (1 + buffer):
                    episode.ignition_up_time = now_ms; episode.state = "IGNITION_UP"
                    signals.append(self._signal(episode, "UP", "IGNITION_UP", candle, float(episode.frozen_high), ratio, now_ms))
                if episode.ignition_down_time is None and candle.close < float(episode.frozen_low) * (1 - buffer):
                    episode.ignition_down_time = now_ms; episode.state = "IGNITION_DOWN"
                    signals.append(self._signal(episode, "DOWN", "IGNITION_DOWN", candle, float(episode.frozen_low), ratio, now_ms))
        self._expire_if_needed(episode, now_ms)
        self._close_after_confirmation(episode, now_ms)
        return Transition(episode, tuple(signals))

    def _signal(self, episode: SqueezeEpisode, direction: str, signal_type: str, candle: Candle, boundary: float, ratio: float, signal_time: int) -> IgnitionSignal:
        breakout = ((candle.close / boundary - 1) * 100) if direction == "UP" else ((boundary / candle.close - 1) * 100)
        return IgnitionSignal(
            signal_id=f"{episode.episode_id}:{direction}:{signal_type}", episode_id=episode.episode_id,
            exchange=episode.exchange, symbol=episode.symbol, direction=direction, signal_type=signal_type,
            signal_time=signal_time, signal_price=candle.close, boundary_price=boundary,
            breakout_pct=breakout, expansion_ratio=ratio, squeeze_class=episode.squeeze_class,
            minimum_percentile=episode.minimum_percentile, compression_ratio=episode.compression_ratio,
            duration_hours=episode.duration_hours,
        )

    def _expire_if_needed(self, episode: SqueezeEpisode, now_ms: int) -> None:
        if not episode.has_ignition and now_ms - episode.last_squeeze_time >= self.settings.squeeze.expiry_hours * HOUR_MS:
            self._close(episode, now_ms, "NO_BREAKOUT_TIMEOUT")
        elif episode.has_ignition and not (episode.confirmed_up_time or episode.confirmed_down_time) and now_ms - episode.last_squeeze_time >= self.settings.squeeze.expiry_hours * HOUR_MS:
            self._close(episode, now_ms, "POST_BREAKOUT_TIMEOUT")

    def _close_after_confirmation(self, episode: SqueezeEpisode, now_ms: int) -> None:
        confirmed = max(episode.confirmed_up_time or 0, episode.confirmed_down_time or 0)
        if confirmed and now_ms - confirmed >= self.settings.squeeze.episode_close_after_confirmed_hours * HOUR_MS:
            self._close(episode, now_ms, "CONFIRMED_HOLD_COMPLETE")

    @staticmethod
    def _close(episode: SqueezeEpisode, now_ms: int, reason: str) -> None:
        episode.state = "EXPIRED"; episode.closed_at = now_ms; episode.close_reason = reason


def _empty_episode(exchange: str, symbol: str) -> SqueezeEpisode:
    """Sentinel used only to keep Transition non-optional; callers discard empty IDs."""
    return SqueezeEpisode(
        episode_id="", exchange=exchange, symbol=symbol, episode_start_time=0, last_squeeze_time=0,
        minimum_bb_width=0, minimum_bb_width_time=0, minimum_percentile=1,
        median_bb_width_lookback=0, compression_ratio=0, duration_4h_bars=0, duration_hours=0,
        state="NONE",
    )
