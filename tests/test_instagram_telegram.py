import hashlib
import hmac
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from instagram_telegram import (
    IncomingInstagramMessage,
    InstagramTelegramService,
    parse_instagram_messages,
    verify_meta_signature,
)


def service(tmp_path):
    return InstagramTelegramService(
        access_token="test-access-token", instagram_user_id="business-id",
        graph_version="v27.0", bot_token="test-bot-token",
        admin_chat_id="1234", db_path=tmp_path / "messages.sqlite3",
    )


def test_parse_text_and_ignore_echo_and_unsupported():
    payload = {"entry": [{"messaging": [
        {"sender": {"id": "customer-1"}, "timestamp": 1700000000000,
         "message": {"mid": "mid-1", "text": "Hello"}},
        {"sender": {"id": "business-id"}, "message": {"mid": "echo", "text": "loop", "is_echo": True}},
        {"sender": {"id": "customer-2"}, "message": {"mid": "image", "attachments": [{"type": "image"}]}},
    ]}]}
    messages, ignored = parse_instagram_messages(payload, "business-id")
    assert len(messages) == 1
    assert (messages[0].sender_id, messages[0].message_id, messages[0].text) == ("customer-1", "mid-1", "Hello")
    assert ignored == 2


def test_meta_signature_verification():
    body, secret = b'{"entry":[]}', "app-secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_meta_signature(body, signature, secret)
    assert not verify_meta_signature(body, "sha256=bad", secret)
    assert not verify_meta_signature(body, signature, None)


@pytest.mark.asyncio
async def test_forwarding_persists_reply_mapping_and_deduplicates(tmp_path):
    bot = service(tmp_path)
    bot._telegram = AsyncMock(return_value={"message_id": 88})
    msg = IncomingInstagramMessage("customer", "ig-mid", "Hi", "2026-12-04T00:00:00+00:00")
    assert await bot.forward(msg) is True
    assert await bot.forward(msg) is False
    row = bot.store.get_by_telegram_message("1234", 88)
    assert row["instagram_sender_id"] == "customer"
    bot._telegram.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_telegram_forward_releases_duplicate_claim(tmp_path):
    bot = service(tmp_path)
    bot._telegram = AsyncMock(side_effect=RuntimeError("mock failure"))
    msg = IncomingInstagramMessage("customer", "retry-mid", "Hi", "now")
    with pytest.raises(RuntimeError):
        await bot.forward(msg)
    bot._telegram = AsyncMock(return_value={"message_id": 89})
    assert await bot.forward(msg) is True


@pytest.mark.asyncio
async def test_telegram_native_reply_uses_saved_instagram_mapping(tmp_path):
    bot = service(tmp_path)
    bot._telegram = AsyncMock(return_value={"message_id": 88})
    msg = IncomingInstagramMessage("customer-9", "ig-mid-9", "Question", "now")
    await bot.forward(msg)
    bot.send_instagram_reply = AsyncMock(return_value={"message_id": "sent-mid"})
    await bot.handle_update({"message": {
        "chat": {"id": 1234, "type": "private"}, "from": {"id": 1234},
        "text": "Answer", "reply_to_message": {"message_id": 88},
    }})
    bot.send_instagram_reply.assert_awaited_once_with("customer-9", "Answer")
    assert "Delivered" in bot._telegram.await_args_list[-1].args[1]["text"]


@pytest.mark.asyncio
async def test_unauthorized_telegram_user_cannot_send_instagram_reply(tmp_path):
    bot = service(tmp_path)
    bot._telegram = AsyncMock()
    bot.send_instagram_reply = AsyncMock()
    await bot.handle_update({"message": {
        "chat": {"id": 1234, "type": "private"}, "from": {"id": 9999},
        "text": "bad", "reply_to_message": {"message_id": 88},
    }})
    bot.send_instagram_reply.assert_not_awaited()


def test_authorization_and_send_request_construction(tmp_path):
    bot = service(tmp_path)
    assert bot.authorized("1234")
    assert not bot.authorized("9999")
    url, body, headers = bot.build_instagram_reply("customer", "Answer")
    assert url.endswith("/v27.0/business-id/messages")
    assert body == {"recipient": {"id": "customer"}, "messaging_type": "RESPONSE", "message": {"text": "Answer"}}
    assert headers["Authorization"] == "Bearer test-access-token"


@pytest.mark.asyncio
async def test_instagram_http_error_is_reported_without_token_leak(tmp_path):
    bot = service(tmp_path)
    response = httpx.Response(400, json={"error": {"message": "Outside window", "code": 10}})
    client = AsyncMock()
    client.post.return_value = response
    with patch("instagram_telegram.httpx.AsyncClient") as client_type:
        client_type.return_value.__aenter__.return_value = client
        with pytest.raises(RuntimeError, match="Outside window"):
            await bot.send_instagram_reply("customer", "Answer")
        args, kwargs = client.post.call_args
        assert args[0].endswith("/business-id/messages")
        assert kwargs["json"]["recipient"]["id"] == "customer"
        assert "access_token" not in kwargs["json"]
