import os, json, hmac, hashlib, logging
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import PlainTextResponse, JSONResponse
import httpx

from service import extract_codes, check_codes_text, stats_text, reload_index

# Telegram
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logger = logging.getLogger("combined-app")

# ==== ENV ====
# Telegram
TG_TOKEN = os.environ.get("BOT_TOKEN")  # Telegram bot token
TG_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "changeme")
TG_PATH = os.environ.get("TELEGRAM_WEBHOOK_PATH")  # optional override
# Facebook
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "changeme")
PAGE_ACCESS_TOKEN = os.environ.get("PAGE_ACCESS_TOKEN")
APP_SECRET = os.environ.get("APP_SECRET")  # optional
GRAPH_API_VERSION = os.environ.get("GRAPH_API_VERSION", "v20.0")
# Base URL (Render usually provides RENDER_EXTERNAL_URL automatically)
BASE_URL = os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("BASE_URL")

if not TG_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN for Telegram")
if not PAGE_ACCESS_TOKEN:
    raise RuntimeError("Missing PAGE_ACCESS_TOKEN for Messenger")

# ====== Build Telegram Application without web server (we host via FastAPI) ======
tg_app = Application.builder().token(TG_TOKEN).build()

async def tg_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Xin hãy nhập mã sản phẩm.")

async def tg_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Gửi mã trực tiếp hoặc dùng /check <ma>\n/stats xem số lượng mã\n/reload tải lại dữ liệu.")

async def tg_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(stats_text())

async def tg_reload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(reload_index())

async def tg_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Vui lòng dùng: /check <ma>")
        return
    await update.message.reply_text(check_codes_text([context.args[0]]))

async def tg_on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    codes = extract_codes(text)
    await update.message.reply_text(check_codes_text(codes))

def register_tg_handlers():
    tg_app.add_handler(CommandHandler("start", tg_start))
    tg_app.add_handler(CommandHandler("help", tg_help))
    tg_app.add_handler(CommandHandler("stats", tg_stats))
    tg_app.add_handler(CommandHandler("reload", tg_reload))
    tg_app.add_handler(CommandHandler("check", tg_check))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, tg_on_text))

register_tg_handlers()

app = FastAPI()

def verify_fb_signature(body: bytes, header: str) -> bool:
    if not APP_SECRET:
        return True
    if not header or not header.startswith("sha256="):
        return False
    sig = header.split("=", 1)[1]
    mac = hmac.new(APP_SECRET.encode("utf-8"), msg=body, digestmod=hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, sig)

async def fb_send_text(psid: str, text: str):
    url = f"https://graph.facebook.com/{GRAPH_API_VERSION}/me/messages"
    params = {"access_token": PAGE_ACCESS_TOKEN}
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.post(url, params=params, json={"recipient": {"id": psid}, "message": {"text": text}})
        if r.status_code >= 400:
            logger.error("Send API error %s: %s", r.status_code, r.text)

@app.on_event("startup")
async def on_startup():
    await tg_app.initialize()
    await tg_app.start()
    global BASE_URL
    if not BASE_URL:
        logger.warning("BASE_URL/RENDER_EXTERNAL_URL missing; Telegram webhook cannot be set automatically.")
    else:
        path = TG_PATH or f"telegram/{TG_TOKEN}"
        webhook_url = f"{BASE_URL.rstrip('/')}/{path}"
        await tg_app.bot.set_webhook(url=webhook_url, secret_token=TG_SECRET)
        logger.info("Telegram webhook set to %s", webhook_url)

@app.on_event("shutdown")
async def on_shutdown():
    try:
        await tg_app.stop()
    except Exception:
        pass
    try:
        await tg_app.shutdown()
    except Exception:
        pass

@app.get("/")
async def health():
    return {"ok": True, "service": "tg+fb", "telegram_webhook_path": TG_PATH or f"telegram/{TG_TOKEN}", "fb_webhook_path": "fb/webhook"}

# Telegram webhook endpoint
@app.post("/{token:path}")
async def telegram_webhook(token: str, request: Request):
    expected = TG_PATH or f"telegram/{TG_TOKEN}"
    if token != expected:
        raise HTTPException(status_code=404, detail="Not found")
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
    if secret != TG_SECRET:
        raise HTTPException(status_code=403, detail="Bad secret")
    data = await request.json()
    update = Update.de_json(data, bot=tg_app.bot)
    await tg_app.process_update(update)
    return JSONResponse({"ok": True})

# Facebook webhook verification (GET)
@app.get("/fb/webhook")
async def fb_verify(request: Request):
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge", "")
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return PlainTextResponse(challenge)
    raise HTTPException(status_code=403, detail="Verification failed")

# Facebook webhook events (POST)
@app.post("/fb/webhook")
async def fb_webhook(request: Request):
    raw = await request.body()
    sig = request.headers.get("X-Hub-Signature-256")
    if not verify_fb_signature(raw, sig):
        raise HTTPException(status_code=403, detail="Invalid signature")
    data = json.loads(raw.decode("utf-8"))
    for entry in data.get("entry", []):
        for event in entry.get("messaging", []):
            if "message" in event and "text" in event["message"]:
                sender = event["sender"]["id"]
                text = event["message"]["text"] or ""
                codes = extract_codes(text)
                await fb_send_text(sender, check_codes_text(codes))
            elif event.get("postback"):
                sender = event["sender"]["id"]
                await fb_send_text(sender, "Xin hãy nhập mã sản phẩm.")
    return JSONResponse({"status": "ok"})
