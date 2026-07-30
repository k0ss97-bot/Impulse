from __future__ import annotations

from collections.abc import Callable

from config.settings import Settings
from storage.models import ImpulseEvent
from storage.repository import Repository
from strategies.models import EventAction, FeatureSnapshot


HOUR_MS = 60 * 60 * 1000


class StateMachine:
    """The intentionally small event lifecycle mandated by the specification."""

    def __init__(self, repository: Repository, settings: Settings) -> None:
        self.repository = repository
        self.settings = settings

    def process(
        self, event: ImpulseEvent, snapshot: FeatureSnapshot, now_ms: int,
        delivery_builder: Callable[[EventAction], tuple[str, str | None]] | None = None,
        feature_context: dict[str, float | None] | None = None,
    ) -> list[EventAction]:
        feature_context = feature_context or {}
        self.repository.record_feature_snapshot(
            event.event_id, snapshot, oi_change_1h=feature_context.get("oi_change_1h"),
            oi_change_4h=feature_context.get("oi_change_4h"), funding=feature_context.get("funding"),
            btc_return_4h=feature_context.get("btc_return_4h"),
        )
        event = self.repository.get_event(event.event_id)
        if event.state in {"CONFIRMED", "EARLY_UNCONFIRMED", "EXPIRED_NO_BREAKOUT", "EXPIRED_SQUEEZE"}:
            return []

        if event.state == "EARLY":
            return self._confirm_next_bar(event, snapshot, now_ms, delivery_builder)

        if snapshot.candle_time_ms - event.squeeze_anchor_time_ms > self.settings.bollinger.squeeze_valid_hours * HOUR_MS:
            self.repository.update_event(
                event.event_id, now_ms, state="EXPIRED_SQUEEZE", close_reason="EXPIRED_SQUEEZE", closed=True
            )
            return []

        if event.state == "PREPARE" and event.prepare_time_ms is not None:
            if snapshot.candle_time_ms - event.prepare_time_ms >= self.settings.states.event_expiry_hours * HOUR_MS:
                self.repository.update_event(
                    event.event_id, now_ms, state="EXPIRED_NO_BREAKOUT", close_reason="EXPIRED_NO_BREAKOUT", closed=True
                )
                return []

        prepare_now = snapshot.features_count >= self.settings.states.prepare_min_features
        expansion_now = (
            snapshot.minimum_episode_bb_width is not None
            and snapshot.current_bb_width is not None
            and snapshot.previous_closed_4h_bb_width is not None
            and snapshot.current_bb_width >= snapshot.minimum_episode_bb_width * self.settings.bollinger.expansion_ratio
            and snapshot.current_bb_width > snapshot.previous_closed_4h_bb_width
        )
        early_now = (
            prepare_now and snapshot.breakout and expansion_now
            and snapshot.features_count >= self.settings.states.early_min_features
        )

        if event.state == "SQUEEZE_ACTIVE":
            if early_now:
                # The bar did qualify as PREPARE internally. Only EARLY is delivered to avoid duplicates.
                return self._transition_action(
                    event, "EARLY", snapshot, now_ms, "EARLY", delivery_builder,
                    {"prepare_time_ms": snapshot.candle_time_ms, "early_time_ms": snapshot.candle_time_ms,
                     "breakout_level": snapshot.base_high, "prepare_skipped_same_bar": 1}, True,
                )
            if prepare_now:
                return self._transition_action(
                    event, "PREPARE", snapshot, now_ms, "PREPARE", delivery_builder,
                    {"prepare_time_ms": snapshot.candle_time_ms}, False,
                )
            return []

        if event.state == "PREPARE" and event.prepare_time_ms is not None:
            within_prepare_window = (
                snapshot.candle_time_ms - event.prepare_time_ms <= self.settings.states.prepare_valid_hours * HOUR_MS
            )
            if early_now and within_prepare_window:
                return self._transition_action(
                    event, "EARLY", snapshot, now_ms, "EARLY", delivery_builder,
                    {"early_time_ms": snapshot.candle_time_ms, "breakout_level": snapshot.base_high}, False,
                )
        return []

    def _confirm_next_bar(
        self, event: ImpulseEvent, snapshot: FeatureSnapshot, now_ms: int,
        delivery_builder: Callable[[EventAction], tuple[str, str | None]] | None,
    ) -> list[EventAction]:
        if event.early_time_ms is None or snapshot.candle_time_ms < event.early_time_ms + HOUR_MS:
            return []
        if snapshot.candle_time_ms > event.early_time_ms + HOUR_MS:
            self.repository.update_event(
                event.event_id, now_ms, state="EARLY_UNCONFIRMED", close_reason="MISSING_CONFIRMATION_CANDLE", closed=True
            )
            return []
        confirmed = (
            event.breakout_level is not None
            and snapshot.close >= event.breakout_level
            and snapshot.sma5 is not None and snapshot.sma10 is not None and snapshot.sma30 is not None
            and snapshot.sma5 > snapshot.sma10 > snapshot.sma30
            and snapshot.macd is not None
        )
        # MACD's previous value is evaluated by the caller as a snapshot property addition is not desirable;
        # use repository history only for the one eligible next candle.
        previous_macd = self._previous_macd(event.event_id, event.early_time_ms)
        confirmed = confirmed and previous_macd is not None and snapshot.macd > previous_macd
        if confirmed:
            return self._transition_action(
                event, "CONFIRMED", snapshot, now_ms, "CONFIRMED", delivery_builder,
                {"confirmed_time_ms": snapshot.candle_time_ms, "close_reason": "CONFIRMED"}, False, closed=True,
            )
        self.repository.update_event(
            event.event_id, now_ms, state="EARLY_UNCONFIRMED", close_reason="EARLY_UNCONFIRMED", closed=True
        )
        return []

    def _previous_macd(self, event_id: str, candle_time_ms: int) -> float | None:
        # Kept as an explicit repository query to stay crash-safe across a restart between EARLY and CONFIRMED.
        with self.repository._connect() as conn:  # repository-owned DB; not external state
            row = conn.execute(
                "SELECT macd FROM feature_snapshots WHERE event_id=? AND candle_time_ms=?",
                (event_id, candle_time_ms),
            ).fetchone()
        return None if row is None else row["macd"]

    def _transition_action(
        self, event: ImpulseEvent, signal_type: str, snapshot: FeatureSnapshot, now_ms: int, state: str,
        delivery_builder: Callable[[EventAction], tuple[str, str | None]] | None,
        event_updates: dict[str, object], prepare_skipped_same_bar: bool, closed: bool = False,
    ) -> list[EventAction]:
        breakout_level = event.breakout_level if signal_type == "CONFIRMED" else snapshot.base_high
        extension = None
        label = None
        if breakout_level and signal_type != "PREPARE":
            extension = (snapshot.close / breakout_level - 1) * 100
            label = _extension_label(extension, self.settings)
        action = EventAction(
            signal_type=signal_type, event_id=event.event_id, candle_time_ms=snapshot.candle_time_ms,
            price=snapshot.close, breakout_level=breakout_level, extension_pct=extension,
            extension_label=label, features=snapshot, prepare_skipped_same_bar=prepare_skipped_same_bar,
        )
        payload, chart_path = delivery_builder(action) if delivery_builder is not None else (None, None)
        inserted = self.repository.transition_signal_and_enqueue(
            event_id=event.event_id, now_ms=now_ms, state=state, signal_type=signal_type,
            candle_time_ms=snapshot.candle_time_ms, price=snapshot.close, breakout_level=breakout_level,
            extension_pct=extension, extension_label=label, features_count=snapshot.features_count,
            event_updates=event_updates, payload=payload, chart_path=chart_path, closed=closed,
        )
        if not inserted:
            return []
        return [action]


def _extension_label(extension_pct: float, settings: Settings) -> str:
    if extension_pct <= settings.extension_labels.early_max_pct:
        return "ранний"
    if extension_pct <= settings.extension_labels.developing_max_pct:
        return "развивающийся"
    if extension_pct <= settings.extension_labels.late_max_pct:
        return "поздний"
    return "перегрет"
