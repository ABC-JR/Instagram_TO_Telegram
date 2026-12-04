"""Instagram webhook, Telegram long polling, and durable message routing."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


@dataclass(frozen=True)
class IncomingInstagramMessage:
    sender_id: str
    message_id: str
    text: str
    timestamp: str

def parse_instagram_messages(
    payload: dict[str, Any],
    instagram_user_id: str
) -> tuple[list[IncomingInstagramMessage], int]:

    messages: list[IncomingInstagramMessage] = []
    ignored = 0

    for entry in payload.get("entry", []):
        for event in entry.get("messaging", []):

            message = event.get("message")
            sender = event.get("sender", {})

            if not isinstance(message, dict) or not isinstance(sender, dict):
                ignored += 1
                continue

            sender_id = str(sender.get("id", ""))

            if message.get("is_echo") or sender_id == str(instagram_user_id):
                ignored += 1
                continue

            message_id = message.get("mid")

            if not sender_id or not message_id:
                ignored += 1
                continue

            # Обычный текст
            text = message.get("text", "")

            # Вложения: Reel, фото, видео и другие типы
            attachments = message.get("attachments", [])

            if attachments:
                attachment_text = []

                for attachment in attachments:
                    attachment_type = attachment.get("type", "unknown")
                    attachment_payload = attachment.get("payload", {})

                    if attachment_type == "ig_reel":
                        reel_url = attachment_payload.get("url", "")
                        attachment_text.append(
                            f"🎬 Instagram Reel:\n{reel_url}"
                        )

                    elif attachment_type == "image":
                        attachment_text.append("🖼 Клиент отправил фотографию")

                    elif attachment_type == "video":
                        attachment_text.append("🎥 Клиент отправил видео")

                    else:
                        attachment_text.append(
                            f"📎 Вложение: {attachment_type}"
                        )

                if attachment_text:
                    text = (
                        text + "\n\n" if text else ""
                    ) + "\n\n".join(attachment_text)

            if not isinstance(text, str) or not text.strip():
                ignored += 1
                continue

            timestamp = event.get("timestamp")

            if isinstance(timestamp, (int, float)):
                timestamp = datetime.fromtimestamp(
                    timestamp / 1000,
                    timezone.utc
                ).isoformat()
            else:
                timestamp = datetime.now(timezone.utc).isoformat()

            messages.append(
                IncomingInstagramMessage(
                    sender_id,
                    str(message_id),
                    text,
                    timestamp
                )
            )

    return messages, ignored

def verify_meta_signature(raw_body: bytes, signature: str | None, app_secret: str | None) -> bool:
    if not signature or not app_secret or not signature.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature[7:])


class MessageStore:
    """SQLite inbox mapping. Pending records are retried after failed Telegram delivery."""
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS instagram_messages (
                instagram_message_id TEXT PRIMARY KEY,
                telegram_message_id INTEGER,
                telegram_chat_id TEXT NOT NULL,
                instagram_sender_id TEXT NOT NULL,
                message_timestamp TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )""")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def claim(self, msg: IncomingInstagramMessage, chat_id: str) -> bool:
        with self._connect() as db:
            cur = db.execute("INSERT OR IGNORE INTO instagram_messages "
                "(instagram_message_id, telegram_chat_id, instagram_sender_id, message_timestamp) VALUES (?, ?, ?, ?)",
                (msg.message_id, str(chat_id), msg.sender_id, msg.timestamp))
            return cur.rowcount == 1

    def set_telegram_message(self, instagram_message_id: str, telegram_message_id: int) -> None:
        with self._connect() as db:
            db.execute("UPDATE instagram_messages SET telegram_message_id=?, status='sent' WHERE instagram_message_id=?",
                       (telegram_message_id, instagram_message_id))

    def release(self, instagram_message_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM instagram_messages WHERE instagram_message_id=? AND status='pending'", (instagram_message_id,))

    def get_by_telegram_message(self, chat_id: str, message_id: int):
        with self._connect() as db:
            return db.execute("SELECT * FROM instagram_messages WHERE telegram_chat_id=? AND telegram_message_id=? AND status='sent'",
                              (str(chat_id), message_id)).fetchone()


class InstagramTelegramService:
    def __init__(self, *, access_token: str | None, instagram_user_id: str | None,
                 graph_version: str, bot_token: str | None, admin_chat_id: str | None,
                 db_path: str | Path):
        self.access_token = access_token
        self.instagram_user_id = instagram_user_id
        self.graph_version = graph_version
        self.bot_token = bot_token
        self.admin_chat_id = str(admin_chat_id) if admin_chat_id else None
        self.store = MessageStore(db_path)
        self.telegram_base = f"https://api.telegram.org/bot{bot_token}" if bot_token else None
        self._poll_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._forward_lock = asyncio.Lock()
        self._offset = 0
        self._http: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self.bot_token and self.admin_chat_id)

    def authorized(self, chat_id: Any) -> bool:
        return bool(self.admin_chat_id and str(chat_id) == self.admin_chat_id)

    async def _telegram(self, method: str, data: dict[str, Any]) -> dict[str, Any]:
        assert self.telegram_base and self._http
        response = await self._http.post(f"{self.telegram_base}/{method}", json=data)
        try:
            result = response.json()
        except ValueError:
            raise RuntimeError("Telegram returned an invalid response") from None
        if response.is_error or not result.get("ok"):
            description = result.get("description", "Telegram API error") if isinstance(result, dict) else "Telegram API error"
            raise RuntimeError(f"Telegram API error: {description}")
        return result["result"]

    async def forward(self, msg: IncomingInstagramMessage) -> bool:
        async with self._forward_lock:
            return await self._forward_once(msg)

    async def get_instagram_username(self, sender_id: str) -> str | None:
        if not self.access_token:
            return None

        url = f"https://graph.facebook.com/{self.graph_version}/{sender_id}"

        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    url,
                    params={
                        "fields": "username",
                        "access_token": self.access_token
                    }
                )

            data = response.json()

            if response.is_error or "error" in data:
                return None

            return data.get("username")

        except Exception:
            return None

    async def _forward_once(self, msg: IncomingInstagramMessage) -> bool:
        if not self.configured:
            raise RuntimeError("Telegram bot token or admin chat ID is not configured")
        if not self.store.claim(msg, self.admin_chat_id):
            # A pending row indicates a prior send failed; a sent row is a duplicate.
            with self.store._connect() as db:
                state = db.execute("SELECT status FROM instagram_messages WHERE instagram_message_id=?", (msg.message_id,)).fetchone()
            if state and state["status"] == "sent":
                return False
        text = ("📩 New Instagram message\n\n"
                f"Instagram sender ID: {msg.sender_id}\n\n"
                f"Message:\n{msg.text}\n\n"
                "Reply to this Telegram message to answer the customer.")

        username = await self.get_instagram_username(msg.sender_id)

        instagram_name = f"@{username}" if username else "Unknown"

        text = (
            "📩 New Instagram message\n\n"
            f"👤 Instagram: {instagram_name}\n"
            f"🆔 Sender ID: {msg.sender_id}\n\n"
            f"Message:\n{msg.text}\n\n"
            "Reply to this Telegram message to answer the customer."
        )
        try:
            result = await self._telegram("sendMessage", {"chat_id": self.admin_chat_id, "text": text})
            self.store.set_telegram_message(msg.message_id, int(result["message_id"]))
            return True
        except Exception:
            self.store.release(msg.message_id)
            raise

    def build_instagram_reply(self, sender_id: str, text: str) -> tuple[str, dict[str, Any], dict[str, str]]:
        if not self.instagram_user_id or not self.access_token:
            raise RuntimeError("Instagram credentials are not configured")
        url = f"https://graph.facebook.com/{self.graph_version}/{self.instagram_user_id}/messages"
        payload = {"recipient": {"id": sender_id}, "messaging_type": "RESPONSE", "message": {"text": text}}
        return url, payload, {"Authorization": f"Bearer {self.access_token}"}

    async def send_instagram_reply(self, sender_id: str, text: str) -> dict[str, Any]:
        url, payload, headers = self.build_instagram_reply(sender_id, text)
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(url, json=payload, headers=headers)
        try:
            data = response.json()
        except ValueError:
            raise RuntimeError("Meta returned an invalid response") from None
        if response.is_error or "error" in data:
            error = data.get("error", {}) if isinstance(data, dict) else {}
            message = error.get("message", "Instagram API error")
            code = error.get("code")
            if code in (10, 100) or error.get("error_subcode"):
                message += " Check the messaging window, recipient ID, permissions, token type, and conversation routing."
            raise RuntimeError(message)
        return data

    async def handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message") or update.get("edited_message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat", {})
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        sender = message.get("from", {})
        sender_id = sender.get("id") if isinstance(sender, dict) else None
        if not self.authorized(chat_id) or not self.authorized(sender_id) or (isinstance(chat, dict) and chat.get("type") != "private"):
            if chat_id is not None:
                await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Unauthorized chat."})
            return
        text = message.get("text", "")
        if text.startswith("/start"):
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Instagram Direct is connected. Reply to a forwarded customer message to respond. Use /help for commands."})
            return
        if text.startswith("/help"):
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Commands: /start, /help, /status. To answer a customer, use Telegram Reply on their forwarded Instagram message."})
            return
        if text.startswith("/status"):
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Bot configured and authorized." if self.configured and self.access_token else "Configuration incomplete; check server environment variables."})
            return
        reply_to = message.get("reply_to_message")
        if not isinstance(reply_to, dict):
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Reply directly to a forwarded Instagram message to send your response."})
            return
        original = self.store.get_by_telegram_message(str(chat_id), int(reply_to.get("message_id", -1)))
        if not original:
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "I couldn't find the Instagram conversation for that message. It may be an old or unsupported message."})
            return
        if not text.strip():
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": "Please send a text reply."})
            return
        try:
            result = await self.send_instagram_reply(original["instagram_sender_id"], text.strip())
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": f"✅ Delivered to Instagram (message ID: {result.get('message_id', 'accepted')})."})
        except Exception as exc:
            await self._telegram("sendMessage", {"chat_id": chat_id, "text": f"❌ Instagram delivery failed: {exc}"})

    async def _poll(self) -> None:
        assert self._http
        while not self._stop.is_set():
            try:
                response = await self._http.get(f"{self.telegram_base}/getUpdates", params={"timeout": 25, "offset": self._offset, "allowed_updates": '["message"]'}, timeout=35)
                data = response.json()
                if response.is_error or not data.get("ok"):
                    await asyncio.sleep(3)
                    continue
                for update in data.get("result", []):
                    self._offset = max(self._offset, int(update["update_id"]) + 1)
                    try:
                        await self.handle_update(update)
                    except Exception:
                        # Don't log bodies, Telegram token, or customer content.
                        continue
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(3)

    async def start(self) -> None:
        if not self.configured:
            return
        self._stop.clear()
        self._http = httpx.AsyncClient(timeout=35)
        self._poll_task = asyncio.create_task(self._poll(), name="telegram-long-poll")

    async def stop(self) -> None:
        self._stop.set()
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        if self._http:
            await self._http.aclose()
            self._http = None
