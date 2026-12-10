"""Private, single-chat Telegram transport for Harness conversation turns."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .atomic_state import write_atomic_text
from .config import TelegramConfig


class TelegramBridge:
    def __init__(
        self,
        config: TelegramConfig,
        runtime_dir: Path,
        on_message: Callable[[str, str | None], Awaitable[str | None]],
        on_callback: Callable[[str, str | None, int | None], Awaitable[str]] | None = None,
    ) -> None:
        self.config = config
        self.runtime_dir = runtime_dir
        self.on_message = on_message
        self.on_callback = on_callback
        self.task: asyncio.Task[None] | None = None
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled and self.config.bot_token and self.config.chat_id)

    @property
    def offset_path(self) -> Path:
        bot_key = hashlib.sha256(self.config.bot_token.encode()).hexdigest()[:16]
        return self.runtime_dir / f"telegram-{bot_key}-offset.json"

    async def _call(self, client: httpx.AsyncClient, method: str, payload: dict) -> object:
        # The token is in the URL. Never include transport exceptions in UI or run events.
        response = await client.post(
            f"https://api.telegram.org/bot{self.config.bot_token}/{method}", json=payload
        )
        data = response.json()
        if not response.is_success or not isinstance(data, dict) or not data.get("ok"):
            raise RuntimeError("Telegram rejected the request.")
        return data.get("result")

    async def send_text(self, text: str) -> None:
        if not self.enabled:
            return
        async with httpx.AsyncClient(timeout=20) as client:
            for start in range(0, len(text), 3900):
                payload = {"chat_id": self.config.chat_id, "text": text[start:start + 3900],
                           "disable_web_page_preview": True}
                await self._send_payload(client, payload)

    async def _send_payload(self, client: httpx.AsyncClient, payload: dict) -> None:
        await self._send_method(client, "sendMessage", payload)

    async def _send_method(self, client: httpx.AsyncClient, method: str, payload: dict) -> None:
        for attempt in range(3):
            try:
                await self._call(client, method, payload)
                return
            except (httpx.HTTPError, ValueError, RuntimeError):
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)

    async def send_formatted(
        self, title: str, run_id: str, body: str, *,
        fields: tuple[tuple[str, str], ...] = (), force_reply: bool = False,
    ) -> None:
        if not self.enabled:
            return
        prefix = f"<b>DropLogic | {html.escape(title)}</b>\nRun: <code>{html.escape(run_id)}</code>\n\n"
        content = "\n".join(
            [*(f"{label}: {value}" for label, value in fields if value), body.strip()]
        ).strip() or " "
        # Limit the escaped payload itself. One '&' takes five HTML characters,
        # so slicing unescaped text by a fixed width can exceed Telegram's cap.
        limit = 3900 - len(prefix)
        chunks: list[str] = []
        part: list[str] = []
        part_length = 0
        for character in content:
            escaped = html.escape(character)
            if part and part_length + len(escaped) > limit:
                chunks.append("".join(part))
                part, part_length = [], 0
            part.append(escaped)
            part_length += len(escaped)
        if part:
            chunks.append("".join(part))
        async with httpx.AsyncClient(timeout=20) as client:
            for chunk in chunks:
                payload = {
                    "chat_id": self.config.chat_id,
                    "text": prefix + chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }
                if force_reply:
                    payload["reply_markup"] = {
                        "force_reply": True,
                        "input_field_placeholder": "Reply to continue",
                    }
                await self._send_payload(client, payload)

    async def send_menu(
        self, title: str, run_id: str, body: str, keyboard: list[list[dict[str, str]]],
        *, message_id: int | None = None,
    ) -> None:
        if not self.enabled:
            return
        message = (f"<b>DropLogic | {html.escape(title)}</b>\n"
                   f"Run: <code>{html.escape(run_id)}</code>\n\n{html.escape(body)}")
        if len(message) > 3900:
            raise ValueError("Telegram menu is too long.")
        payload = {"chat_id": self.config.chat_id, "text": message,
                   "parse_mode": "HTML", "reply_markup": {"inline_keyboard": keyboard},
                   "disable_web_page_preview": True}
        if message_id is not None:
            payload["message_id"] = message_id
        async with httpx.AsyncClient(timeout=20) as client:
            await self._send_method(client, "editMessageText" if message_id is not None else "sendMessage", payload)

    async def send_photo(self, run_id: str, image: bytes, *, caption: str = "Current matrix",
                         mime_type: str = "image/jpeg", title: str = "Matrix") -> None:
        if not self.enabled:
            return
        if not image or len(image) > 10_000_000:
            raise ValueError("The matrix image is empty or too large for Telegram.")
        message = (
            f"<b>DropLogic | {html.escape(title)}</b>\n"
            f"Run: <code>{html.escape(run_id)}</code>\n\n"
            f"{html.escape(caption[:700])}"
        )
        async with httpx.AsyncClient(timeout=30) as client:
            for attempt in range(3):
                try:
                    response = await client.post(
                        f"https://api.telegram.org/bot{self.config.bot_token}/sendPhoto",
                        data={"chat_id": self.config.chat_id, "caption": message, "parse_mode": "HTML"},
                        files={"photo": ("image.png" if mime_type == "image/png" else "image.jpg", image, mime_type)},
                    )
                    result = response.json()
                    if not response.is_success or not isinstance(result, dict) or not result.get("ok"):
                        raise RuntimeError("Telegram rejected the photo.")
                    return
                except (httpx.HTTPError, ValueError, RuntimeError):
                    if attempt == 2:
                        raise
                    await asyncio.sleep(2 ** attempt)

    async def test_connection(self) -> dict:
        if not self.config.bot_token or not self.config.chat_id:
            return {"ok": False, "message": "Enter a bot token and your private chat ID."}
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                await self._call(client, "getMe", {})
                await self._call(client, "sendMessage", {
                    "chat_id": self.config.chat_id,
                    "text": "DropLogic Telegram connection is ready.",
                })
        except (httpx.HTTPError, ValueError, RuntimeError):
            return {"ok": False, "message": "Telegram could not reach the configured private chat. Check the bot token and chat ID."}
        return {"ok": True, "message": "Test message delivered to Telegram."}

    def _read_offset(self) -> int | None:
        try:
            value = json.loads(self.offset_path.read_text(encoding="utf-8"))
            return int(value["offset"])
        except (OSError, ValueError, TypeError, KeyError):
            return None

    def _save_offset(self, offset: int) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        write_atomic_text(self.offset_path, json.dumps({"offset": offset}))

    @staticmethod
    def _message_run_id(message: dict) -> str | None:
        match = re.search(r"(?m)^Run: (?:<code>)?([^\s<]+)",
                          str(message.get("text") or message.get("caption") or ""))
        return match.group(1) if match else None

    async def _answer_callback(self, callback_id: str, text: str) -> None:
        async with httpx.AsyncClient(timeout=20) as client:
            await self._send_method(client, "answerCallbackQuery", {
                "callback_query_id": callback_id, "text": text[:200],
            })

    async def _handle_update(self, update: dict) -> str | None:
        query = update.get("callback_query")
        if isinstance(query, dict):
            message = query.get("message") or {}
            chat = message.get("chat") or {}
            sender = query.get("from") or {}
            if (str(chat.get("id")) != self.config.chat_id or chat.get("type") != "private"
                    or str(sender.get("id")) != self.config.chat_id):
                return None
            callback_id = str(query.get("id") or "")
            if not callback_id or self.on_callback is None:
                return None
            try:
                result = await self.on_callback(
                    str(query.get("data") or ""), self._message_run_id(message),
                    message.get("message_id") if isinstance(message.get("message_id"), int) else None,
                )
            except Exception:
                result = "The model could not be changed."
            try:
                await self._answer_callback(callback_id, result)
            except (httpx.HTTPError, ValueError, RuntimeError):
                self.last_error = "Telegram callback acknowledgement failed."
            return None
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if (str(chat.get("id")) != self.config.chat_id or chat.get("type") != "private"
                or str(sender.get("id")) != self.config.chat_id):
            return None
        text = str(message.get("text") or "").strip()
        if not text:
            return None
        replied = message.get("reply_to_message") or {}
        reply_run_id = self._message_run_id(replied)
        return await self.on_message(text, reply_run_id)

    async def _poll(self) -> None:
        offset = self._read_offset()
        fresh_since = int(time.time())
        if offset is None:
            offset = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(35, connect=10)) as client:
            try:
                await self._call(client, "setMyCommands", {"commands": [
                    {"command": "status", "description": "Run status and matrix image"},
                    {"command": "matrix", "description": "Current matrix image"},
                    {"command": "runs", "description": "Recent runs"},
                    {"command": "model", "description": "Change the dashboard model"},
                    {"command": "goal", "description": "View or set the active run goal"},
                    {"command": "new", "description": "Create a new run"},
                    {"command": "help", "description": "Show commands"},
                ]})
            except (httpx.HTTPError, ValueError, RuntimeError):
                pass
            while True:
                try:
                    updates = await self._call(client, "getUpdates", {
                        "offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]
                    })
                    if not isinstance(updates, list):
                        raise ValueError("Unexpected Telegram update format")
                    for update in updates:
                        if not isinstance(update, dict):
                            continue
                        update_id = int(update["update_id"])
                        if update_id < offset:
                            continue
                        message = update.get("message") or {}
                        is_old = bool(message) and int(message.get("date") or 0) < fresh_since
                        acknowledgement = None if is_old else await self._handle_update(update)
                        offset = update_id + 1
                        self._save_offset(offset)
                        if acknowledgement:
                            await self.send_text(acknowledgement)
                    self.last_error = ""
                except asyncio.CancelledError:
                    raise
                except (httpx.HTTPError, ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
                    self.last_error = "Telegram connection unavailable. Check bot settings and that no webhook is registered for this bot."
                    await asyncio.sleep(5)

    def start(self) -> None:
        if self.enabled and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self._poll())

    async def close(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
