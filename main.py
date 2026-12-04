
import os
import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import PlainTextResponse
from instagram_telegram import InstagramTelegramService, parse_instagram_messages, verify_meta_signature


# ==========================================
# 1. ENVIRONMENT VARIABLES
# ==========================================

BASE_DIR = Path(__file__).resolve().parent
# This project stores its credentials in .env. Prefer that file over stale
# Windows/PyCharm process variables so the webhook verifier uses the value
# the operator just edited.
load_dotenv(BASE_DIR / ".env", override=True)

ACCESS_TOKEN = os.getenv("INSTAGRAM_ACCESS_TOKEN")
INSTAGRAM_USER_ID = os.getenv("INSTAGRAM_USER_ID")

APP_ID = os.getenv("META_APP_ID")
APP_SECRET = os.getenv("META_APP_SECRET")

VERIFY_TOKEN = os.getenv("INSTAGRAM_VERIFY_TOKEN")

GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v27.0")
GRAPH_URL = f"https://graph.facebook.com/{GRAPH_VERSION}"
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_ADMIN_CHAT_ID = os.getenv("TELEGRAM_ADMIN_CHAT_ID")
DB_PATH = Path(os.getenv("MESSAGE_DB_PATH", str(BASE_DIR / "messages.sqlite3")))

messaging = InstagramTelegramService(
    access_token=ACCESS_TOKEN,
    instagram_user_id=INSTAGRAM_USER_ID,
    graph_version=GRAPH_VERSION,
    bot_token=TELEGRAM_BOT_TOKEN,
    admin_chat_id=TELEGRAM_ADMIN_CHAT_ID,
    db_path=DB_PATH,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await messaging.start()
    try:
        yield
    finally:
        await messaging.stop()


# ==========================================
# 2. FASTAPI APPLICATION
# ==========================================

app = FastAPI(
    title="Instagram API Testing",
    description="Instagram Graph API and Webhook testing",
    version="1.0.0",
    lifespan=lifespan,
)


# ==========================================
# 3. COMMON GRAPH API REQUEST
# ==========================================

async def graph_request(endpoint: str, params: dict):

    async with httpx.AsyncClient(timeout=20) as client:

        response = await client.get(
            f"{GRAPH_URL}/{endpoint}",
            params=params
        )

    try:
        data = response.json()

    except ValueError:
        raise HTTPException(
            status_code=502,
            detail="Meta returned an invalid response"
        )

    if response.is_error or "error" in data:

        error = data.get("error", {})

        raise HTTPException(
            status_code=response.status_code,
            detail={
                "message": error.get("message", "Meta API error"),
                "code": error.get("code"),
                "type": error.get("type")
            }
        )

    return data


# ==========================================
# 4. CHECK SERVER
# ==========================================

@app.get("/")
async def root():

    return {
        "status": "online",
        "message": "Instagram API testing server is running"
    }


# ==========================================
# 5. CHECK ACCESS TOKEN
# ==========================================


@app.get("/instagram/check-token")
async def check_token():

    if not ACCESS_TOKEN:
        raise HTTPException(
            status_code=500,
            detail="INSTAGRAM_ACCESS_TOKEN is missing"
        )

    data = await graph_request(
        INSTAGRAM_USER_ID,
        {
            "fields": "id,username",
            "access_token": ACCESS_TOKEN
        }
    )

    return {
        "token_works": True,
        "instagram_account": data
    }

# ==========================================
# 6. CHECK PERMISSIONS
# ==========================================

@app.get("/instagram/permissions")
async def check_permissions():

    if not ACCESS_TOKEN:
        raise HTTPException(
            status_code=500,
            detail="INSTAGRAM_ACCESS_TOKEN is missing"
        )

    data = await graph_request(
        "me/permissions",
        {
            "access_token": ACCESS_TOKEN
        }
    )

    return {
        "permissions": data.get("data", [])
    }

# ==========================================
# 7. GET INSTAGRAM PROFILE
# ==========================================

@app.get("/instagram/profile")
async def get_instagram_profile():

    if not ACCESS_TOKEN or not INSTAGRAM_USER_ID:

        raise HTTPException(
            status_code=500,
            detail="Missing INSTAGRAM_ACCESS_TOKEN or INSTAGRAM_USER_ID in .env"
        )

    data = await graph_request(
        INSTAGRAM_USER_ID,
        {
            "fields": "id,username,media_count",
            "access_token": ACCESS_TOKEN
        }
    )

    return {
        "success": True,
        "profile": data
    }


# ==========================================
# 8. WEBHOOK VERIFICATION
# ==========================================

@app.get("/webhook/instagram")
async def verify_webhook(request: Request):

    params = request.query_params

    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if (
        mode == "subscribe"
        and VERIFY_TOKEN
        and token == VERIFY_TOKEN
        and challenge
    ):

        return PlainTextResponse(challenge)

    raise HTTPException(
        status_code=403,
        detail="Webhook verification failed"
    )


# ==========================================
# 9. RECEIVE INSTAGRAM WEBHOOK EVENTS
# ==========================================


# ==========================================
# 9. RECEIVE INSTAGRAM WEBHOOK EVENTS
# ==========================================

@app.post("/webhook/instagram")
async def receive_webhook(request: Request):
    data = await request.json()

    print("INSTAGRAM WEBHOOK:", data)

    messages, ignored = parse_instagram_messages(
        data,
        INSTAGRAM_USER_ID or ""
    )

    forwarded = 0

    if messages and not messaging.configured:
        raise HTTPException(
            status_code=503,
            detail="Telegram bot is not configured"
        )

    for message in messages:
        try:
            forwarded += int(await messaging.forward(message))
        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Could not forward Instagram message to Telegram"
            ) from None

    return {
        "status": "received",
        "success": True,
        "forwarded": forwarded,
        "ignored": ignored
    }

@app.get("/instagram/media")
async def get_instagram_media():

    if not ACCESS_TOKEN or not INSTAGRAM_USER_ID:
        raise HTTPException(status_code=500, detail="Missing credentials")

    data = await graph_request(
        f"{INSTAGRAM_USER_ID}/media",
        {
            "fields": "id,caption,media_type,media_url,permalink,timestamp,thumbnail_url",
            "limit": 20,
            "access_token": ACCESS_TOKEN
        }
    )

    return {
        "success": True,
        "media": data.get("data", [])
    }




@app.get("/instagram/stories")
async def get_instagram_stories():

    if not ACCESS_TOKEN or not INSTAGRAM_USER_ID:
        raise HTTPException(status_code=500, detail="Missing credentials")

    data = await graph_request(
        f"{INSTAGRAM_USER_ID}/stories",
        {
            "fields": "id,media_type,media_url,timestamp",
            "access_token": ACCESS_TOKEN
        }
    )

    return {
        "success": True,
        "stories": data.get("data", [])
    }

async def get_instagram_username(sender_id: str):
    data = await graph_request(
        sender_id,
        {
            "fields": "name,username,profile_pic",
            "access_token": ACCESS_TOKEN
        }
    )

    return data


@app.get("/instagram/user/{sender_id}")
async def get_instagram_user(sender_id: str):
    return await get_instagram_username(sender_id)
