# telegram_daily_scroll_bot_channel.py
import os
import sqlite3
import logging
from datetime import datetime, date
from typing import Optional, List, Dict

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, InputMediaVideo
)
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, filters,
    ContextTypes, CallbackQueryHandler
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# -------- CONFIG via env vars --------
# Set these in your shell before running:
#   export BOT_TOKEN="123456:ABC..."
#   export CHANNEL_NAME="BFC 24/7 Football News"        # optional: exact channel title or @username
#   export CHANNEL_ID="-1001234567890"                 # optional: numeric channel id (HIGHLY recommended)
#   export DAILY_DIGEST_TARGET_CHAT="-1001234567890"   # optional: where to send scheduled digest
BOT_TOKEN = os.environ.get("8105244536:AAFyIZ8PPjH_PKeAYEKeOvjHxlrq9HAuP9c") or "REPLACE_WITH_TOKEN"
CHANNEL_NAME = os.environ.get("BFC 24/7 Football News")        # e.g., "BFC 24/7 Football News" or "@BFCc"
CHANNEL_ID_ENV = os.environ.get("1001234567890")        # e.g., "-1001234567890"
DAILY_DIGEST_TARGET_CHAT = os.environ.get("DAILY_DIGEST_TARGET_CHAT")

DB_PATH = "posts.db"

# ---- Logging ----
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ---- DB helpers ----
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        message_id INTEGER,
        sender TEXT,
        text TEXT,
        media_type TEXT,
        file_id TEXT,
        created_at TEXT
    )
    """)
    conn.commit()
    conn.close()

def save_post(chat_id: int, message_id: int, sender: str, text: Optional[str], media_type: Optional[str], file_id: Optional[str], created_at: Optional[str]=None):
    created_at = created_at or datetime.utcnow().isoformat()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO posts (chat_id, message_id, sender, text, media_type, file_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (chat_id, message_id, sender, text, media_type, file_id, created_at)
    )
    conn.commit()
    conn.close()

def get_posts_by_day(day: date) -> List[Dict]:
    start = datetime(day.year, day.month, day.day)
    end = datetime(day.year, day.month, day.day, 23, 59, 59, 999999)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        "SELECT id, chat_id, message_id, sender, text, media_type, file_id, created_at FROM posts WHERE created_at BETWEEN ? AND ? ORDER BY created_at ASC",
        (start.isoformat(), end.isoformat())
    )
    rows = cur.fetchall()
    conn.close()
    posts = []
    for r in rows:
        posts.append({
            "id": r[0],
            "chat_id": r[1],
            "message_id": r[2],
            "sender": r[3],
            "text": r[4],
            "media_type": r[5],
            "file_id": r[6],
            "created_at": r[7],
        })
    return posts

# ---- Bot handlers ----
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Hi — I collect posts from your configured channel and let you browse daily posts smoothly.\n\n"
        "Use /daily [YYYY-MM-DD] to view a day (defaults to today)."
    )

def channel_matches(msg_chat) -> bool:
    """Return True if the incoming channel matches the configured CHANNEL_NAME or CHANNEL_ID (if set)."""
    # Try CHANNEL_ID first (most reliable)
    if CHANNEL_ID_ENV:
        try:
            target_id = int(CHANNEL_ID_ENV)
            if msg_chat.id == target_id:
                return True
            # Some people supply channel id without -100; handle that:
            if str(msg_chat.id).endswith(str(target_id).lstrip("-")):
                # best-effort match; fallback
                return True
        except Exception:
            pass

    # Then try name / username matching
    if CHANNEL_NAME:
        if getattr(msg_chat, "title", None) == CHANNEL_NAME:
            return True
        username = getattr(msg_chat, "username", None)
        if username:
            if username == CHANNEL_NAME.lstrip("@"):
                return True
            if ("@" + username) == CHANNEL_NAME:
                return True
    return False

async def save_incoming_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Saves channel posts only when they come from the configured channel.
    """
    msg = update.effective_message  # works for message and channel_post
    if not msg:
        return

    if msg.chat.type == "channel":
        if not channel_matches(msg.chat):
            logger.debug("Ignoring channel post from %s (not matching configured channel)", msg.chat.title or msg.chat.id)
            return
    else:
        logger.debug("Ignoring non-channel message in chat type %s", msg.chat.type)
        return

    # For channel posts from the channel, `from_user` is usually None; use sender_chat/title
    sender = msg.from_user.full_name if msg.from_user else (msg.sender_chat.title if msg.sender_chat else "channel")
    text = msg.text or (msg.caption if msg.caption else None)
    media_type = None
    file_id = None

    if msg.photo:
        media_type = "photo"
        file_id = msg.photo[-1].file_id
    elif msg.video:
        media_type = "video"
        file_id = msg.video.file_id
    elif msg.document:
        media_type = "document"
        file_id = msg.document.file_id

    save_post(msg.chat.id, msg.message_id, sender, text, media_type, file_id, msg.date.isoformat())
    logger.info("Saved channel post from %s in %s at %s", sender, msg.chat.title or msg.chat.id, msg.date.isoformat())

async def daily_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    argu = context.args
    if argu:
        try:
            day = datetime.fromisoformat(argu[0]).date()
        except Exception:
            await update.message.reply_text("Date format invalid. Use YYYY-MM-DD.")
            return
    else:
        day = date.today()

    posts = get_posts_by_day(day)
    if not posts:
        await update.message.reply_text(f"No posts found for {day.isoformat()}.")
        return

    await send_post_for_browse(update.effective_chat.id, update, context, posts, index=0, show_sender=True)

def build_nav_keyboard(day: date, index: int, n: int):
    keyboard = []
    buttons = []
    if index > 0:
        buttons.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"nav|{day.isoformat()}|{index-1}"))
    buttons.append(InlineKeyboardButton(f"{index+1}/{n}", callback_data="noop"))
    if index < n-1:
        buttons.append(InlineKeyboardButton("Next ➡️", callback_data=f"nav|{day.isoformat()}|{index+1}"))
    keyboard.append(buttons)
    keyboard.append([InlineKeyboardButton("Open day list 📜", callback_data=f"list|{day.isoformat()}")])
    return InlineKeyboardMarkup(keyboard)

async def send_post_for_browse(chat_id: int, update_obj: Optional[Update], context: ContextTypes.DEFAULT_TYPE, posts: List[Dict], index: int, show_sender: bool=False):
    post = posts[index]
    n = len(posts)
    day = datetime.fromisoformat(post["created_at"]).date()

    text_header = f"{post['sender']} • {post['created_at']}\n\n" if show_sender else ""
    caption = (post["text"] or "") or ""

    keyboard = build_nav_keyboard(day, index, n)

    # Edit if callback_query exists; otherwise send new
    if update_obj and update_obj.callback_query:
        try:
            if post["media_type"] == "photo" and post["file_id"]:
                media = InputMediaPhoto(media=post["file_id"], caption=text_header + caption)
                await update_obj.callback_query.edit_message_media(media=media, reply_markup=keyboard)
            elif post["media_type"] == "video" and post["file_id"]:
                media = InputMediaVideo(media=post["file_id"], caption=text_header + caption)
                await update_obj.callback_query.edit_message_media(media=media, reply_markup=keyboard)
            else:
                await update_obj.callback_query.edit_message_text(text_header + (caption or "(no text)"), reply_markup=keyboard)
            await update_obj.callback_query.answer()
        except Exception as e:
            logger.exception("Failed to edit message: %s", e)
            await context.bot.send_message(chat_id=chat_id, text=text_header + (caption or "(no text)"), reply_markup=keyboard)
    else:
        # send fresh message
        if post["media_type"] == "photo" and post["file_id"]:
            await context.bot.send_photo(chat_id=chat_id, photo=post["file_id"], caption=text_header + caption, reply_markup=keyboard)
        elif post["media_type"] == "video" and post["file_id"]:
            await context.bot.send_video(chat_id=chat_id, video=post["file_id"], caption=text_header + caption, reply_markup=keyboard)
        else:
            await context.bot.send_message(chat_id=chat_id, text=text_header + (caption or "(no text)"), reply_markup=keyboard)

async def callback_nav(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query:
        return
    data = query.data
    if data == "noop":
        await query.answer()
        return

    if data.startswith("nav|"):
        try:
            _, day_s, idx_s = data.split("|")
            idx = int(idx_s)
            day = datetime.fromisoformat(day_s).date()
        except Exception:
            await query.answer("Invalid navigation info.")
            return
        posts = get_posts_by_day(day)
        if not posts:
            await query.edit_message_text(f"No posts for {day.isoformat()}.")
            return
        idx = max(0, min(idx, len(posts)-1))
        await send_post_for_browse(query.message.chat_id, update, context, posts, idx)
    elif data.startswith("list|"):
        _, day_s = data.split("|")
        try:
            day = datetime.fromisoformat(day_s).date()
        except Exception:
            await query.answer("Invalid date.")
            return
        posts = get_posts_by_day(day)
        if not posts:
            await query.edit_message_text(f"No posts for {day.isoformat()}.")
            return
        text_lines = [f"{i+1}. {p['sender']} — {p['created_at']} — {('has media' if p['media_type'] else 'text')}" for i,p in enumerate(posts)]
        text = f"Posts for {day.isoformat()}:\n\n" + "\n".join(text_lines)
        kb = []
        for i,p in enumerate(posts):
            kb.append([InlineKeyboardButton(f"{i+1}", callback_data=f"nav|{day.isoformat()}|{i}")])
        kb.append([InlineKeyboardButton("Close", callback_data="noop")])
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await query.answer()

async def send_daily_digest(context: ContextTypes.DEFAULT_TYPE):
    if not DAILY_DIGEST_TARGET_CHAT:
        logger.info("DAILY_DIGEST_TARGET_CHAT not configured; skipping digest")
        return
    day = date.today()
    posts = get_posts_by_day(day)
    if not posts:
        await context.bot.send_message(chat_id=DAILY_DIGEST_TARGET_CHAT, text=f"No posts for {day.isoformat()}.")
        return
    # Send first post with navigation keyboard to target chat (no Update required)
    await send_post_for_browse(int(DAILY_DIGEST_TARGET_CHAT), None, context, posts, index=0, show_sender=True)

def main():
    init_db()
    application = ApplicationBuilder().token(BOT_TOKEN).concurrent_updates(True).build()

    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("daily", daily_cmd))
    # Save channel posts (we use a general message handler; save_incoming_message inspects chat type)
    application.add_handler(MessageHandler(filters.ALL & (~filters.COMMAND), save_incoming_message))
    application.add_handler(CallbackQueryHandler(callback_nav))

    # scheduler: optional daily digest at 23:59 server time
    scheduler = AsyncIOScheduler()
    scheduler.add_job(lambda: application.create_task(send_daily_digest(application.bot)), "cron", hour=23, minute=59)
    scheduler.start()

    logger.info("Bot starting...")
    application.run_polling()

if __name__ == "__main__":
    main()
