import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Dict, Set

from telegram import Update
from telegram.error import Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    Application, ChatMemberHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
# Telegram API URLs contain the bot token; never log HTTP request URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("uono-team-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "6555319169"))
ADMIN_IDS: Set[int] = {OWNER_ID}
for raw_id in os.getenv("ADMIN_IDS", "9196676399,6234446989").split(","):
    raw_id = raw_id.strip()
    if raw_id.isdigit():
        ADMIN_IDS.add(int(raw_id))

TARGETS_FILE = Path(os.getenv("TARGETS_FILE", "/data/targets.json"))
TARGET_CHAT_IDS: Set[int] = set()
TARGET_NAMES: Dict[int, str] = {}
PENDING_POST: Dict[str, int] = {}
POST_LOCK = asyncio.Lock()


def is_admin(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


def load_targets() -> None:
    global TARGET_CHAT_IDS, TARGET_NAMES
    try:
        payload = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))
        TARGET_CHAT_IDS = {int(item["id"]) for item in payload if "id" in item}
        TARGET_NAMES = {int(item["id"]): str(item.get("name", item["id"])) for item in payload if "id" in item}
        logger.info("Loaded %s saved broadcast destinations", len(TARGET_CHAT_IDS))
    except FileNotFoundError:
        logger.info("No saved target list yet; will discover groups as bot is added")
    except Exception:
        logger.exception("Could not load saved target list; starting with empty list")
        TARGET_CHAT_IDS, TARGET_NAMES = set(), {}


def save_targets() -> None:
    try:
        TARGETS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = [{"id": chat_id, "name": TARGET_NAMES.get(chat_id, str(chat_id))}
                for chat_id in sorted(TARGET_CHAT_IDS)]
        temp = TARGETS_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(TARGETS_FILE)
    except Exception:
        logger.exception("Could not persist destination list; attach a Railway volume at /data")


async def deny(update: Update) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            "ACCESS DENIED — Owner/Admin accounts only."
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    await update.effective_message.reply_text(
        "UONO TEAM BROADCAST BOT — ONLINE\n"
        f"Role: {'OWNER' if update.effective_user.id == OWNER_ID else 'ADMIN'}\n"
        f"Auto-detected destinations: {len(TARGET_CHAT_IDS)}\n"
        "Send /post to prepare one message for all detected groups/channels.\n"
        "Automatic repeat posting is OFF."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    await update.effective_message.reply_text(
        "UONO TEAM — SIMPLE CONTROLS\n\n"
        "/post — create a broadcast (then send text or photo+caption)\n"
        "/confirm — send the prepared post to all auto-detected destinations\n"
        "/cancel — discard the draft\n"
        "/status — show bot and destination count\n\n"
        "Groups/channels are detected automatically when an authorized Owner/Admin adds the bot. "
        "No /register or /targets command is needed."
    )


async def post_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Send /post in the bot's private chat.")
        return
    if not TARGET_CHAT_IDS:
        await update.effective_message.reply_text(
            "I have not detected any destination groups/channels yet. "
            "Add this bot to your own group/channel using one of the authorized accounts. "
            "Telegram does not let bots list chats they were already in before tracking was enabled."
        )
        return
    PENDING_POST.clear()
    PENDING_POST["admin_id"] = update.effective_user.id
    PENDING_POST["source_chat_id"] = update.effective_chat.id
    await update.effective_message.reply_text(
        f"Ready for your post. Detected destinations: {len(TARGET_CHAT_IDS)}.\n"
        "Now send one text message or one photo with caption. Then use /confirm to send everywhere."
    )


async def receive_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or update.effective_chat.type != "private":
        return
    if PENDING_POST.get("admin_id") != update.effective_user.id:
        return
    message = update.effective_message
    if not message or not (message.text or message.photo or message.video or message.document):
        await message.reply_text("Send a text, photo, video, or document.")
        return
    PENDING_POST["message_id"] = message.message_id
    await message.reply_text(
        f"POST READY — {len(TARGET_CHAT_IDS)} destinations selected.\n"
        "Review your post above, then send /confirm to publish everywhere, or /cancel."
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    if PENDING_POST.get("admin_id") != update.effective_user.id:
        await update.effective_message.reply_text("You do not have an active draft.")
        return
    PENDING_POST.clear()
    await update.effective_message.reply_text("Draft cancelled. Nothing was sent.")


async def confirm_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Use /confirm in the bot's private chat.")
        return
    if PENDING_POST.get("admin_id") != update.effective_user.id or "message_id" not in PENDING_POST:
        await update.effective_message.reply_text("No prepared post found. Send /post first.")
        return
    if not TARGET_CHAT_IDS:
        await update.effective_message.reply_text("No detected destinations. Nothing was sent.")
        return

    async with POST_LOCK:
        source_chat_id = PENDING_POST["source_chat_id"]
        message_id = PENDING_POST["message_id"]
        targets = sorted(TARGET_CHAT_IDS)
        await update.effective_message.reply_text(
            f"Sending your post to {len(targets)} detected groups/channels..."
        )
        delivered, failed = [], []
        for chat_id in targets:
            try:
                await context.bot.copy_message(
                    chat_id=chat_id, from_chat_id=source_chat_id, message_id=message_id
                )
                delivered.append(chat_id)
            except RetryAfter as exc:
                await asyncio.sleep(float(exc.retry_after) + 1)
                try:
                    await context.bot.copy_message(
                        chat_id=chat_id, from_chat_id=source_chat_id, message_id=message_id
                    )
                    delivered.append(chat_id)
                except TelegramError as retry_error:
                    failed.append((chat_id, type(retry_error).__name__))
            except (Forbidden, NetworkError, TelegramError) as exc:
                failed.append((chat_id, type(exc).__name__))
            await asyncio.sleep(0.05)

        PENDING_POST.clear()
        report = [
            "BROADCAST REPORT",
            f"SUCCESS: {len(delivered)}",
            f"FAILED: {len(failed)}",
        ]
        if delivered:
            report.append("\nDelivered:")
            report.extend(f"• {TARGET_NAMES.get(cid, str(cid))} ({cid})" for cid in delivered)
        if failed:
            report.append("\nFailed:")
            report.extend(f"• {TARGET_NAMES.get(cid, str(cid))} ({cid}) — {reason}" for cid, reason in failed)
        await update.effective_message.reply_text("\n".join(report))


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update):
        await deny(update)
        return
    storage_ok = TARGETS_FILE.exists()
    await update.effective_message.reply_text(
        "UONO TEAM STATUS: ONLINE\n"
        f"Owner: {OWNER_ID}\n"
        f"Authorized accounts: {len(ADMIN_IDS)}\n"
        f"Auto-detected destinations: {len(TARGET_CHAT_IDS)}\n"
        f"Saved target file exists: {'YES' if storage_ok else 'NO'}\n"
        "Automatic repeat: OFF"
    )


async def handle_bot_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.my_chat_member
    if not change:
        return
    chat = change.chat
    if chat.type not in ("group", "supergroup", "channel"):
        return

    old_status = getattr(change.old_chat_member, "status", "")
    new_status = getattr(change.new_chat_member, "status", "")
    actor = change.from_user

    if new_status in ("left", "kicked"):
        TARGET_CHAT_IDS.discard(chat.id)
        TARGET_NAMES.pop(chat.id, None)
        save_targets()
        logger.info("Destination removed automatically: %s", chat.id)
        return

    added_now = old_status in ("left", "kicked") and new_status in ("member", "administrator")
    if not added_now:
        return
    if not actor or actor.id not in ADMIN_IDS:
        logger.warning("Ignoring auto-discovery: bot was added by an unapproved account to %s", chat.id)
        return

    if chat.type == "channel" and new_status != "administrator":
        logger.warning("Bot must be a channel admin to publish: %s", chat.id)
        return

    TARGET_CHAT_IDS.add(chat.id)
    TARGET_NAMES[chat.id] = chat.title or getattr(chat, "username", None) or str(chat.id)
    save_targets()
    logger.info("Auto-discovered destination: %s (%s)", TARGET_NAMES[chat.id], chat.id)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    logger.error("Unhandled bot error: %s", type(error).__name__ if error else "unknown")


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Set it in Railway Variables; never put it in source code.")
    load_targets()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("post", post_command))
    app.add_handler(CommandHandler("confirm", confirm_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, receive_post)
    )
    app.add_handler(ChatMemberHandler(handle_bot_membership, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_error_handler(error_handler)
    logger.info(
        "UONO TEAM started: authorized=%s, destinations=%s, auto_repeat=OFF",
        len(ADMIN_IDS), len(TARGET_CHAT_IDS)
    )
    app.run_polling(
        allowed_updates=["message", "my_chat_member"],
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    main()
