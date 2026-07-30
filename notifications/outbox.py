from __future__ import annotations

from collections import defaultdict

from storage.repository import Repository
from notifications.telegram import TelegramClient, TelegramDeliveryError


HOUR_MS = 60 * 60 * 1000


def drain_outbox(repository: Repository, telegram: TelegramClient, now_ms: int,
                 *, early_batch_threshold: int = 3) -> tuple[int, int]:
    """Deliver due notifications with persistent exponential backoff.

    A message is marked sent only after Telegram returns `ok=true`.
    """
    sent = 0
    failed = 0
    due = repository.due_outbox(now_ms)
    batched = set()
    early_by_hour = defaultdict(list)
    for item in due:
        if item.signal_type == "EARLY":
            early_by_hour[item.candle_time_ms // HOUR_MS].append(item)
    for items in early_by_hour.values():
        if len(items) > early_batch_threshold:
            if not telegram.enabled:
                continue
            try:
                response = telegram.send(_format_early_batch(items))
            except TelegramDeliveryError as error:
                failed += len(items)
                for item in items:
                    _retry(repository, item, error, now_ms)
            else:
                message_id = _message_id(response)
                for item in items:
                    repository.mark_outbox_sent(item.notification_id, now_ms, message_id)
                    batched.add(item.notification_id)
                    sent += 1
    for item in due:
        if item.notification_id in batched:
            continue
        if not telegram.enabled:
            continue
        try:
            reply_to_message_id = None
            if item.signal_type == "CONFIRMED":
                reply_to_message_id = repository.early_message_id_for_event(item.event_id)
                if reply_to_message_id is None:
                    repository.retry_outbox(item.notification_id, "EARLY Telegram message is not sent yet", now_ms + 60_000)
                    failed += 1
                    continue
            response = telegram.send(item.payload, item.chart_path, reply_to_message_id=reply_to_message_id)
        except TelegramDeliveryError as error:
            failed += 1
            _retry(repository, item, error, now_ms)
        else:
            repository.mark_outbox_sent(item.notification_id, now_ms, _message_id(response))
            sent += 1
    return sent, failed


def _retry(repository: Repository, item, error: TelegramDeliveryError, now_ms: int) -> None:
    # 401/403 are retained for diagnosis, 429/5xx/network are retried with the same key.
    delay_ms = min(6 * 60 * 60 * 1000, 30_000 * (2 ** min(item.attempts, 10)))
    repository.retry_outbox(item.notification_id, str(error), now_ms + delay_ms)


def _message_id(response: dict | None) -> int | None:
    if not response:
        return None
    result = response.get("result")
    if isinstance(result, dict) and result.get("message_id") is not None:
        return int(result["message_id"])
    return None


def _format_early_batch(items) -> str:
    lines = [
        "EARLY batch - Impulse Simple",
        f"Total EARLY in this hour: {len(items)}",
        "",
    ]
    for item in sorted(items, key=lambda value: value.payload):
        symbol = item.event_id.split(":", 2)[1] if ":" in item.event_id else item.event_id
        lines.append(f"{symbol}: {item.payload.splitlines()[0]}")
    return "\n".join(lines)
