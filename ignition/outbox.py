from __future__ import annotations

from notifications.telegram import TelegramClient, TelegramDeliveryError

from ignition.repository import IgnitionRepository


def drain_ignition_outbox(repository: IgnitionRepository, telegram: TelegramClient, now_ms: int) -> tuple[int, int]:
    sent = failed = 0
    for item in repository.due_outbox(now_ms):
        try:
            response = telegram.send(item["payload"], item["chart_path"])
            message_id = None
            if isinstance(response, dict):
                message_id = (response.get("result") or {}).get("message_id")
            repository.mark_outbox_sent(item["notification_id"], now_ms, message_id)
            sent += 1
        except TelegramDeliveryError as error:
            attempts = int(item["attempts"]) + 1
            delay = retry_delay_ms(error.status_code, attempts)
            repository.retry_outbox(item["notification_id"], str(error), now_ms + delay)
            failed += 1
    return sent, failed


def retry_delay_ms(status_code: int | None, attempts: int) -> int:
    if status_code in {401, 403}:
        return 24 * 60 * 60_000
    if status_code == 429:
        return min(60 * 60_000, 60_000 * (2 ** min(attempts, 5)))
    return min(6 * 60 * 60_000, 30_000 * (2 ** min(attempts, 8)))
