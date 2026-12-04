"""Send one explicitly confirmed real Instagram reply for manual integration testing."""
import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

from instagram_telegram import InstagramTelegramService


async def main():
    load_dotenv(Path(__file__).resolve().parent / ".env")
    sender_id = input("Instagram sender ID from an incoming webhook: ").strip()
    message = input("Reply text to send: ").strip()
    if not sender_id or not message:
        raise SystemExit("Sender ID and message are required")
    if input("Type SEND to deliver this real Instagram message: ").strip() != "SEND":
        raise SystemExit("Cancelled")
    bot = InstagramTelegramService(
        access_token=os.getenv("INSTAGRAM_ACCESS_TOKEN"),
        instagram_user_id=os.getenv("INSTAGRAM_USER_ID"),
        graph_version=os.getenv("GRAPH_API_VERSION", "v27.0"),
        bot_token=None, admin_chat_id=None,
        db_path=Path(__file__).resolve().parent / "messages.sqlite3",
    )
    try:
        result = await bot.send_instagram_reply(sender_id, message)
        print("Meta accepted the message. Message ID:", result.get("message_id", "not returned"))
    except Exception as exc:
        print("Delivery failed:", exc)


if __name__ == "__main__":
    asyncio.run(main())
