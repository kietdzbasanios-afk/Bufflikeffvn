import os
import json
import time
import hmac
import hashlib
import logging
import asyncio
from datetime import datetime, timezone
from typing import Any

import aiohttp
from fastapi import FastAPI, Request, HTTPException
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

# -------------------- Configuration --------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8923006048"))
PROVIDER_URL = os.getenv(
    "PROVIDER_URL",
    "https://botlikesff.rexapi.com.br/api/v2/likes"
).strip()
PROVIDER_API_KEY = os.getenv("PROVIDER_API_KEY", "").strip()
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
DAILY_LIMIT = int(os.getenv("DAILY_LIMIT", "3"))
UID_COOLDOWN_SECONDS = int(os.getenv("UID_COOLDOWN_SECONDS", "60"))
PROVIDER_TIMEOUT_SECONDS = float(os.getenv("PROVIDER_TIMEOUT_SECONDS", "25"))

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable")
if not PUBLIC_URL or not WEBHOOK_SECRET:
    raise RuntimeError("Set PUBLIC_URL and WEBHOOK_SECRET for Render webhook mode")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("ff-like-bot")

# -------------------- Runtime state --------------------
telegram_app: Application | None = None
http_session: aiohttp.ClientSession | None = None
uid_locks: dict[str, asyncio.Lock] = {}
user_daily: dict[str, tuple[str, int]] = {}
uid_last_request: dict[str, float] = {}
state_lock = asyncio.Lock()

app = FastAPI(title="Free Fire Like Bot", docs_url=None, redoc_url=None)


def utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def safe_json(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False, indent=2)[:3500]
    except Exception:
        return str(data)[:3500]


def is_provider_success(data: Any, status: int) -> tuple[bool, str]:
    """
    Conservative provider response classifier.
    A 2xx HTTP status alone is NOT proof that likes were delivered.
    Explicit success flags/messages are required.
    """
    if not 200 <= status < 300:
        return False, f"Nhà cung cấp trả HTTP {status}"

    if not isinstance(data, dict):
        return False, "Phản hồi không phải JSON object; chưa thể xác nhận lượt like."

    # Common explicit boolean success indicators.
    for key in ("success", "status", "ok"):
        value = data.get(key)
        if isinstance(value, bool):
            if value:
                return True, "API xác nhận thành công."
            return False, str(data.get("message") or data.get("error") or "API báo thất bại.")
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"success", "successful", "ok", "completed", "done"}:
                return True, "API xác nhận thành công."
            if normalized in {"failed", "failure", "error", "false"}:
                return False, str(data.get("message") or data.get("error") or "API báo thất bại.")

    # Some providers return a positive likes-delivered count.
    for key in ("likes_given", "likes_added", "likes_sent", "success_count"):
        value = data.get(key)
        try:
            if value is not None and int(value) > 0:
                return True, f"API báo đã gửi {int(value)} lượt like."
        except (TypeError, ValueError):
            pass

    return False, "API chưa cung cấp dấu hiệu xác nhận thành công. Không ghi nhận là đã buff."


async def call_like_provider(uid: str) -> tuple[bool, str, Any]:
    if http_session is None:
        return False, "Dịch vụ HTTP chưa sẵn sàng.", None

    headers = {"Accept": "application/json"}
    if PROVIDER_API_KEY:
        headers["Authorization"] = f"Bearer {PROVIDER_API_KEY}"

    # Provider endpoint supplied by the project owner uses GET with uid.
    # No automatic retry: a timeout may occur after the provider has processed
    # the request, and retrying could deliver duplicate likes.
    try:
        timeout = aiohttp.ClientTimeout(total=PROVIDER_TIMEOUT_SECONDS)
        async with http_session.get(
            PROVIDER_URL,
            params={"uid": uid},
            headers=headers,
            timeout=timeout
        ) as response:
            raw = await response.text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"raw_response": raw[:2500]}
            ok, message = is_provider_success(data, response.status)
            return ok, message, data
    except asyncio.TimeoutError:
        return False, (
            "API quá thời gian chờ. Trạng thái yêu cầu chưa xác định; "
            "bot không tự gửi lại để tránh buff trùng."
        ), None
    except aiohttp.ClientError as exc:
        log.warning("Provider connection error: %s", exc)
        return False, "Không kết nối được API nhà cung cấp.", None


async def check_quota(user_id: int) -> tuple[bool, int]:
    today = utc_day()
    key = str(user_id)
    async with state_lock:
        saved_day, used = user_daily.get(key, (today, 0))
        if saved_day != today:
            saved_day, used = today, 0
        if used >= DAILY_LIMIT:
            user_daily[key] = (saved_day, used)
            return False, used
        return True, used


async def increment_quota(user_id: int) -> int:
    today = utc_day()
    key = str(user_id)
    async with state_lock:
        saved_day, used = user_daily.get(key, (today, 0))
        if saved_day != today:
            used = 0
        used += 1
        user_daily[key] = (today, used)
        return used


def main_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❤️ Buff Like", callback_data="buff"),
         InlineKeyboardButton("📊 Hạn mức", callback_data="quota")],
        [InlineKeyboardButton("ℹ️ Hướng dẫn", callback_data="help"),
         InlineKeyboardButton("🛠 Trạng thái", callback_data="status")]
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🔥 FREE FIRE LIKE BOT\n\n"
        "Chọn chức năng bên dưới để bắt đầu.\n"
        "Bot chỉ ghi nhận thành công khi API nhà cung cấp xác nhận.",
        reply_markup=main_keyboard()
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "📌 Cách sử dụng:\n"
        "1. Nhấn Buff Like.\n"
        "2. Gửi UID Free Fire hợp lệ.\n"
        "3. Chờ API nhà cung cấp phản hồi.\n\n"
        "⚠️ Không gửi mật khẩu hoặc mã OTP. Chỉ cần UID."
    )


async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if query.data == "buff":
        context.user_data["waiting_uid"] = True
        await query.message.reply_text("Nhập UID Free Fire (chỉ chữ số):")
    elif query.data == "quota":
        allowed, used = await check_quota(query.from_user.id)
        remaining = max(0, DAILY_LIMIT - used)
        await query.message.reply_text(
            f"📊 Hạn mức hôm nay: {used}/{DAILY_LIMIT}\n"
            f"Còn lại: {remaining} lượt."
        )
    elif query.data == "help":
        await query.message.reply_text(
            "Gửi UID Free Fire để yêu cầu buff like.\n"
            "Không gửi mật khẩu, OTP hoặc thông tin đăng nhập."
        )
    elif query.data == "status":
        await query.message.reply_text("🟢 Bot đang hoạt động. Trạng thái API được kiểm tra khi gửi yêu cầu.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.user_data.get("waiting_uid"):
        await update.effective_message.reply_text(
            "Nhấn nút ❤️ Buff Like trước nhé.", reply_markup=main_keyboard()
        )
        return

    uid = (update.effective_message.text or "").strip()
    if not uid.isdigit() or not 5 <= len(uid) <= 20:
        await update.effective_message.reply_text("❌ UID không hợp lệ. Hãy nhập UID chỉ gồm 5–20 chữ số.")
        return

    context.user_data["waiting_uid"] = False
    user_id = update.effective_user.id
    allowed, used = await check_quota(user_id)
    if not allowed:
        await update.effective_message.reply_text(
            f"⛔ Bạn đã dùng hết hạn mức hôm nay ({DAILY_LIMIT} lượt)."
        )
        return

    lock = uid_locks.setdefault(uid, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        last = uid_last_request.get(uid, 0.0)
        wait_left = UID_COOLDOWN_SECONDS - (now - last)
        if wait_left > 0:
            await update.effective_message.reply_text(
                f"⏳ UID này vừa được yêu cầu. Vui lòng đợi {int(wait_left) + 1} giây."
            )
            return

        uid_last_request[uid] = now
        message = await update.effective_message.reply_text(
            f"⏳ Đang gửi yêu cầu cho UID `{uid}`...", parse_mode="Markdown"
        )
        success, result_message, payload = await call_like_provider(uid)

        if success:
            await increment_quota(user_id)
            await message.edit_text(
                f"✅ API xác nhận yêu cầu thành công!\n"
                f"UID: `{uid}`\n"
                f"Kết quả: {result_message}",
                parse_mode="Markdown"
            )
        else:
            await message.edit_text(
                f"⚠️ Chưa xác nhận được buff like.\n"
                f"UID: `{uid}`\n"
                f"Lý do: {result_message}\n\n"
                f"Không tự động gửi lại để tránh yêu cầu trùng."
            )
            log.warning("Provider did not confirm UID=%s response=%s", uid, safe_json(payload))


async def post_init(application: Application) -> None:
    global http_session
    http_session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=30, ttl_dns_cache=300)
    )
    webhook_url = f"{PUBLIC_URL}/telegram/{WEBHOOK_SECRET}"
    await application.bot.set_webhook(
        url=webhook_url,
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True
    )
    log.info("Webhook configured: %s", PUBLIC_URL)


async def post_shutdown(application: Application) -> None:
    global http_session
    if http_session is not None:
        await http_session.close()
        http_session = None


@app.on_event("startup")
async def startup() -> None:
    global telegram_app
    telegram_app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    telegram_app.add_handler(CommandHandler("start", start))
    telegram_app.add_handler(CommandHandler("help", help_command))
    telegram_app.add_handler(CallbackQueryHandler(handle_button))
    telegram_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    await telegram_app.initialize()
    await post_init(telegram_app)
    await telegram_app.start()


@app.on_event("shutdown")
async def shutdown() -> None:
    global telegram_app
    if telegram_app is not None:
        await telegram_app.bot.delete_webhook(drop_pending_updates=False)
        await telegram_app.stop()
        await post_shutdown(telegram_app)
        await telegram_app.shutdown()
        telegram_app = None


@app.get("/")
async def root():
    return {"service": "Free Fire Like Bot", "status": "online"}


@app.get("/health")
async def health():
    return {"ok": True, "service": "ff-like-bot"}


@app.post("/telegram/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if not hmac.compare_digest(secret, WEBHOOK_SECRET):
        raise HTTPException(status_code=403, detail="Forbidden")
    if telegram_app is None:
        raise HTTPException(status_code=503, detail="Bot not ready")
    try:
        payload = await request.json()
        update = Update.de_json(payload, telegram_app.bot)
        await telegram_app.process_update(update)
        return {"ok": True}
    except Exception:
        log.exception("Failed to process Telegram update")
        raise HTTPException(status_code=500, detail="Update processing failed")
