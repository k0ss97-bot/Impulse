from __future__ import annotations

import json
import mimetypes
import os
import ssl
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TelegramDeliveryError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class TelegramClient:
    """A minimal Telegram API adapter; the bot token is read only from the environment."""

    def __init__(self, token: str | None = None, chat_id: str | None = None,
                 thread_id: str | None = None, timeout_seconds: int = 20) -> None:
        self.token = token if token is not None else os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id if chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", "")
        self.thread_id = thread_id if thread_id is not None else os.getenv("TELEGRAM_THREAD_ID", "")
        self.timeout_seconds = timeout_seconds
        self.ssl_context = ssl.create_default_context()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def get_me(self) -> dict:
        return self._post_json("getMe", {})

    def send(self, text: str, chart_path: str | None = None, reply_to_message_id: int | None = None) -> dict | None:
        if not self.enabled:
            return None
        if chart_path and Path(chart_path).is_file():
            return self._post_multipart("sendPhoto", text, Path(chart_path), reply_to_message_id=reply_to_message_id)
        return self._post_json("sendMessage", self._message_payload(text, reply_to_message_id=reply_to_message_id))

    def send_test_message(self) -> None:
        self.send("🧪 Impulse Simple: проверка Telegram-доставки.")

    def _message_payload(self, text: str, reply_to_message_id: int | None = None) -> dict:
        payload: dict[str, str | bool] = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if self.thread_id:
            payload["message_thread_id"] = self.thread_id
        if reply_to_message_id is not None:
            payload["reply_to_message_id"] = reply_to_message_id
            payload["allow_sending_without_reply"] = False
        return payload

    def _post_json(self, method: str, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        request = Request(
            f"https://api.telegram.org/bot{self.token}/{method}", data=body,
            headers={"Content-Type": "application/json"}, method="POST"
        )
        return self._request(request)

    def _post_multipart(
        self, method: str, caption: str, chart_path: Path, reply_to_message_id: int | None = None
    ) -> dict:
        boundary = f"----impulse-simple-{uuid.uuid4().hex}"
        fields = {"chat_id": self.chat_id, "caption": caption}
        if self.thread_id:
            fields["message_thread_id"] = self.thread_id
        if reply_to_message_id is not None:
            fields["reply_to_message_id"] = str(reply_to_message_id)
            fields["allow_sending_without_reply"] = "false"
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.extend([
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                str(value).encode("utf-8"), b"\r\n",
            ])
        mime = mimetypes.guess_type(chart_path.name)[0] or "application/octet-stream"
        chunks.extend([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="photo"; filename="{chart_path.name}"\r\n'.encode(),
            f"Content-Type: {mime}\r\n\r\n".encode(), chart_path.read_bytes(), b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ])
        request = Request(
            f"https://api.telegram.org/bot{self.token}/{method}", data=b"".join(chunks),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST"
        )
        return self._request(request)

    def _request(self, request: Request) -> dict:
        try:
            with urlopen(request, timeout=self.timeout_seconds, context=self.ssl_context) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:300]
            raise TelegramDeliveryError(f"Telegram HTTP {error.code}: {detail}", error.code) from error
        except URLError as error:
            raise TelegramDeliveryError(f"Telegram network error: {error.reason}") from error
        if payload.get("ok") is not True:
            error_code = payload.get("error_code")
            raise TelegramDeliveryError(f"Telegram API error: {payload.get('description', 'unknown')}", error_code)
        return payload
