from __future__ import annotations

from storage.repository import Repository
from notifications.telegram import TelegramClient, TelegramDeliveryError


def drain_outbox(repository: Repository, telegram: TelegramClient, now_ms: int) -> tuple[int, int]:
    """Deliver due notifications with persistent exponential backoff.

    A message is marked sent only after Telegram returns `ok=true`.
    """
    sent = 0
    failed = 0
    for item in repository.due_outbox(now_ms):
        if not telegram.enabled:
            continue
        try:
            telegram.send(item.payload, item.chart_path)
        except TelegramDeliveryError as error:
            failed += 1
            # 401/403 are retained for diagnosis, 429/5xx/network are retried with the same key.
            delay_ms = min(6 * 60 * 60 * 1000, 30_000 * (2 ** min(item.attempts, 10)))
            repository.retry_outbox(item.notification_id, str(error), now_ms + delay_ms)
        else:
            repository.mark_outbox_sent(item.notification_id, now_ms)
            sent += 1
    return sent, failed
