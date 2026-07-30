from __future__ import annotations

import argparse
import os
import shutil
import time
from datetime import datetime, timedelta, timezone

from config.settings import load_settings
from market.bybit_client import BybitClient
from notifications.telegram import TelegramClient, TelegramDeliveryError
from storage.repository import Repository


def health_check(repository: Repository, now_ms: int | None = None) -> tuple[bool, list[str]]:
    now_ms = now_ms or int(time.time() * 1000)
    messages: list[str] = []
    last_1h = repository.latest_scan_at("1h")
    last_4h = repository.latest_scan_at("4h")
    if last_1h is None or now_ms - last_1h > 90 * 60 * 1000:
        messages.append("critical: latest 1H scan is older than 90 minutes")
    if last_4h is None or now_ms - last_4h > 5 * 60 * 60 * 1000:
        messages.append("critical: latest 4H scan is older than 5 hours")
    try:
        BybitClient(max_retries=0).get_linear_instruments()
    except Exception as error:
        messages.append(f"critical: Bybit API unavailable ({error})")
    telegram = TelegramClient()
    if telegram.enabled:
        try:
            telegram.get_me()
        except TelegramDeliveryError as error:
            messages.append(f"critical: Telegram getMe failed ({error})")
    free = shutil.disk_usage(repository.path.parent).free
    if free < 512 * 1024 * 1024:
        messages.append("critical: less than 512 MiB free disk space")
    return not messages, messages


def daily_report(repository: Repository, now_ms: int | None = None) -> tuple[str, str]:
    now_ms = now_ms or int(time.time() * 1000)
    end = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    start = end - timedelta(days=1)
    start_ms = int(start.timestamp() * 1000)
    with repository._connect() as conn:
        cycles = conn.execute(
            "SELECT timeframe, COUNT(*) count, MAX(universe_size) instruments, SUM(errors_count) errors FROM scan_runs WHERE started_at_ms>=? GROUP BY timeframe",
            (start_ms,),
        ).fetchall()
        signals = conn.execute(
            "SELECT signal_type, COUNT(*) count FROM signals WHERE candle_time_ms>=? GROUP BY signal_type", (start_ms,)
        ).fetchall()
    cycle_map = {row["timeframe"]: row for row in cycles}
    signal_map = {row["signal_type"]: row["count"] for row in signals}
    diagnostics = repository.diagnostics_since(start_ms)
    report_day = end.strftime("%Y-%m-%d")
    text = (
        "🩺 Impulse Simple — отчёт за сутки\n\n"
        f"Циклов 1H: {_cycle_count(cycle_map, '1h')}/24\n"
        f"Циклов 4H: {_cycle_count(cycle_map, '4h')}/6\n"
        f"Инструментов: {max((row['instruments'] or 0 for row in cycles), default=0)}\n"
        f"Ошибок данных: {sum((row['errors'] or 0 for row in cycles))}\n\n"
        f"PREPARE: {signal_map.get('PREPARE', 0)}\nEARLY: {signal_map.get('EARLY', 0)}\nCONFIRMED: {signal_map.get('CONFIRMED', 0)}\n\n"
        "Максимальный этап без сигнала:\n"
        f"• squeeze_recent: {diagnostics.get('squeeze_recent', 0)}\n"
        f"• 3/5 признаков: {diagnostics.get('features_3_of_5', 0)}\n"
        f"• пробоев: {diagnostics.get('breakout_detected', 0)}\n"
        f"• 4/5 признаков: {diagnostics.get('features_4_of_5', 0)}\n\n"
        f"Последний успешный 1H-цикл: {_utc(repository.latest_scan_at('1h'))}"
    )
    return report_day, text


def _utc(milliseconds: int | None) -> str:
    return "нет данных" if milliseconds is None else datetime.fromtimestamp(milliseconds / 1000, timezone.utc).strftime("%H:%M UTC")


def _cycle_count(cycle_map, timeframe: str) -> int:
    row = cycle_map.get(timeframe)
    return int(row["count"]) if row is not None else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Impulse Simple technical health and daily report")
    parser.add_argument("--database", default="data/impulse_simple.db")
    parser.add_argument("--daily-report", action="store_true")
    parser.add_argument("--send", action="store_true", help="Send health output to TELEGRAM_ADMIN_CHAT_ID if configured")
    args = parser.parse_args()
    repository = Repository(args.database)
    now_ms = int(time.time() * 1000)
    if args.daily_report:
        day, text = daily_report(repository, now_ms)
        newly_queued = repository.queue_daily_health(day, text, now_ms)
        print(text)
        if args.send and newly_queued:
            admin = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "")
            client = TelegramClient(chat_id=admin, thread_id="") if admin else TelegramClient()
            client.send(text)
            repository.mark_daily_health_sent(day, now_ms)
        return
    ok, messages = health_check(repository, now_ms)
    output = "OK" if ok else "\n".join(messages)
    print(output)
    if not ok and args.send:
        admin = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "")
        client = TelegramClient(chat_id=admin, thread_id="") if admin else TelegramClient()
        client.send("🚨 Impulse Simple health alert\n" + output)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
