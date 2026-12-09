import asyncio
import logging
import os
from typing import Dict, Set

from telegram import Update
from telegram.error import Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
# Telegram API request URLs contain the bot token. Never log them.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("uono-team-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
try:
    OWNER_ID = int(os.getenv("OWNER_ID", "6555319169").strip())
except ValueError:
    OWNER_ID = 6555319169

ADMIN_IDS: Set[int] = {OWNER_ID}
for value in os.getenv("ADMIN_IDS", "9196676399,6234446989").split(","):
    value = value.strip()
    if value.isdigit():
        ADMIN_IDS.add(int(value))

TARGET_CHAT_IDS: Set[int] = set()
for value in os.getenv("TARGET_CHAT_IDS", "").split(","):
    value = value.strip()
    if value.lstrip("-").isdigit():
        TARGET_CHAT_IDS.add(int(value))

# Runtime names are populated when the bot is added or /register is used.
TARGET_NAMES: Dict[int, str] = {}
PENDING_BROADCAST: Dict[str, int] = {}
BROADCAST_LOCK = asyncio.Lock()


def is_authorized(update: Update) -> bool:
    user = update.effective_user
    return bool(user and user.id in ADMIN_IDS)


def chat_label(chat_id: int) -> str:
    return TARGET_NAMES.get(chat_id, str(chat_id))


async def deny(update: Update) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(
            "ACCESS DENIED. This command is only for the configured Owner and Admins."
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    await update.effective_message.reply_text(
        "UONO TEAM Broadcast Bot is ONLINE.\n"
        f"Role: {'OWNER' if update.effective_user.id == OWNER_ID else 'ADMIN'}\n"
        f"Registered destinations: {len(TARGET_CHAT_IDS)}\n"
        f"Owner ID: {OWNER_ID}\n"
        "Use /help to see broadcast commands."
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    await update.effective_message.reply_text(
        "UONO TEAM — ADMIN COMMANDS\n\n"
        "/broadcast — start a new broadcast draft\n"
        "Then send one photo with caption or one text message.\n"
        "/confirm — send the prepared post to all registered destinations\n"
        "/cancel — cancel the current draft\n"
        "/targets — list registered groups/channels\n"
        "/register — register this group/channel (Owner/Admin only)\n"
        "/unregister — remove this group/channel from broadcasts\n"
        "/status — show bot and destination status\n"
        "/help — show this help\n\n"
        "The bot does not send automatic repeating promotions."
    )


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text(
            "For safety, start /broadcast in the bot's private chat."
        )
        return
    if not TARGET_CHAT_IDS:
        await update.effective_message.reply_text(
            "No destinations are registered yet. Add the bot to your own groups/channels "
            "with posting permission, then use /register there. Check /targets."
        )
        return
    PENDING_BROADCAST["admin_id"] = update.effective_user.id
    PENDING_BROADCAST.pop("message_id", None)
    PENDING_BROADCAST.pop("chat_id", None)
    await update.effective_message.reply_text(
        f"Draft started. Destinations: {len(TARGET_CHAT_IDS)}.\n"
        "Now send ONE photo with caption, or ONE text message. "
        "I will prepare it and wait for /confirm. Use /cancel to stop."
    )


async def collect_broadcast_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        return
    if update.effective_chat.type != "private":
        return
    if PENDING_BROADCAST.get("admin_id") != update.effective_user.id:
        if PENDING_BROADCAST.get("admin_id") is not None:
            await update.effective_message.reply_text(
                "Another Admin currently owns the active draft. Wait until it is confirmed or cancelled."
            )
        return
    message = update.effective_message
    if not (message.text or message.photo or message.video or message.document):
        await message.reply_text("Please send a text, photo, video, or document post.")
        return
    PENDING_BROADCAST["chat_id"] = update.effective_chat.id
    PENDING_BROADCAST["message_id"] = message.message_id
    await message.reply_text(
        "POST RECEIVED — DRAFT READY.\n"
        f"Destinations: {len(TARGET_CHAT_IDS)}\n"
        "Review the content above. Send /confirm to broadcast everywhere, or /cancel to discard."
    )


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    if PENDING_BROADCAST.get("admin_id") != update.effective_user.id:
        await update.effective_message.reply_text("You do not own an active draft.")
        return
    PENDING_BROADCAST.clear()
    await update.effective_message.reply_text("Draft cancelled. Nothing was sent.")


async def confirm_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    if update.effective_chat.type != "private":
        await update.effective_message.reply_text("Use /confirm in the bot's private chat.")
        return
    if PENDING_BROADCAST.get("admin_id") != update.effective_user.id:
        await update.effective_message.reply_text("No draft belonging to you is waiting for confirmation.")
        return
    source_chat_id = PENDING_BROADCAST.get("chat_id")
    message_id = PENDING_BROADCAST.get("message_id")
    if not source_chat_id or not message_id:
        await update.effective_message.reply_text("No post content received yet. Send the post first.")
        return
    if not TARGET_CHAT_IDS:
        PENDING_BROADCAST.clear()
        await update.effective_message.reply_text("No registered destinations. Nothing was sent.")
        return

    async with BROADCAST_LOCK:
        destinations = sorted(TARGET_CHAT_IDS)
        await update.effective_message.reply_text(
            f"Broadcast started for {len(destinations)} registered destinations. "
            "I will report each result."
        )
        succeeded = []
        failed = []
        for chat_id in destinations:
            try:
                await context.bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=source_chat_id,
                    message_id=message_id,
                )
                succeeded.append(chat_id)
                logger.info("Broadcast delivered to destination %s", chat_id)
            except RetryAfter as exc:
                await asyncio.sleep(float(exc.retry_after) + 1)
                try:
                    await context.bot.copy_message(
                        chat_id=chat_id,
                        from_chat_id=source_chat_id,
                        message_id=message_id,
                    )
                    succeeded.append(chat_id)
                except TelegramError as retry_exc:
                    failed.append((chat_id, type(retry_exc).__name__))
            except (Forbidden, NetworkError, TelegramError) as exc:
                failed.append((chat_id, type(exc).__name__))
                logger.warning("Broadcast failed for destination %s: %s", chat_id, type(exc).__name__)
            await asyncio.sleep(0.05)

        PENDING_BROADCAST.clear()
        summary = [
            "BROADCAST FINISHED",
            f"SUCCESS: {len(succeeded)}",
            f"FAILED: {len(failed)}",
        ]
        if succeeded:
            summary.append("\nDelivered:")
            summary.extend(f"• {chat_label(chat_id)} ({chat_id})" for chat_id in succeeded)
        if failed:
            summary.append("\nFailed:")
            summary.extend(f"• {chat_label(chat_id)} ({chat_id}) — {reason}" for chat_id, reason in failed)
        await update.effective_message.reply_text("\n".join(summary))


async def targets_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    if not TARGET_CHAT_IDS:
        await update.effective_message.reply_text("No registered destinations.")
        return
    lines = [f"Registered destinations: {len(TARGET_CHAT_IDS)}"]
    lines.extend(f"• {chat_label(chat_id)} — {chat_id}" for chat_id in sorted(TARGET_CHAT_IDS))
    ids_line = ",".join(str(chat_id) for chat_id in sorted(TARGET_CHAT_IDS))
    lines.append("\\nRailway variable TARGET_CHAT_IDS (copy this value to preserve destinations after redeploy):")
    lines.append(ids_line)
    await update.effective_message.reply_text("\\n".join(lines))


async def register_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return

    chats = []
    if context.args:
        for identifier in context.args:
            try:
                chats.append(await context.bot.get_chat(identifier))
            except TelegramError as exc:
                await update.effective_message.reply_text(
                    f"Could not find {identifier}: {type(exc).__name__}"
                )
    else:
        chat = update.effective_chat
        if chat and chat.type in ("group", "supergroup", "channel"):
            chats.append(chat)
        else:
            await update.effective_message.reply_text(
                "Use /register inside a group, or send /register @channelusername in private chat. "
                "You can provide multiple public channel usernames separated by spaces."
            )
            return

    registered = []
    failed = []
    for chat in chats:
        try:
            bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
            status = getattr(bot_member, "status", "")
            if chat.type == "channel" and status != "administrator":
                raise PermissionError("Bot must be a channel administrator with post permission.")
            if chat.type in ("group", "supergroup") and status not in ("member", "administrator"):
                raise PermissionError("Bot must be a group member.")
            if chat.type not in ("group", "supergroup", "channel"):
                raise PermissionError("Only groups, supergroups, and channels can be registered.")
            TARGET_CHAT_IDS.add(chat.id)
            TARGET_NAMES[chat.id] = chat.title or getattr(chat, "username", None) or str(chat.id)
            registered.append(f"• {TARGET_NAMES[chat.id]} — {chat.id}")
        except PermissionError as exc:
            failed.append(f"• {chat.title or chat.id}: {exc}")
        except TelegramError as exc:
            failed.append(f"• {chat.title or chat.id}: Telegram check failed ({type(exc).__name__})")

    response = [f"Registered: {len(registered)}", *registered, f"Failed: {len(failed)}", *failed]
    response.append("Use /targets to export all IDs for Railway persistence.")
    await update.effective_message.reply_text("\\n".join(response))


async def unregister_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    chats = []
    if context.args:
        for identifier in context.args:
            try:
                chats.append(await context.bot.get_chat(identifier))
            except TelegramError:
                await update.effective_message.reply_text(f"Could not find {identifier}.")
    else:
        chat = update.effective_chat
        if chat:
            chats.append(chat)
    removed = []
    for chat in chats:
        if chat.id in TARGET_CHAT_IDS:
            TARGET_CHAT_IDS.discard(chat.id)
            TARGET_NAMES.pop(chat.id, None)
            removed.append(f"• {chat.title or chat.id} — {chat.id}")
    await update.effective_message.reply_text(
        "Removed destinations:\\n" + ("\\n".join(removed) if removed else "None")
    )

async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    await update.effective_message.reply_text(
        "UONO TEAM STATUS: ONLINE\n"
        f"Owner ID: {OWNER_ID}\n"
        f"Authorized accounts: {len(ADMIN_IDS)}\n"
        f"Registered destinations: {len(TARGET_CHAT_IDS)}\n"
        f"Pending draft: {'YES' if PENDING_BROADCAST.get('admin_id') == update.effective_user.id else 'NO'}\n"
        "Automatic repeat promotion: OFF"
    )


async def register_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup", "channel"):
        await update.effective_message.reply_text(
            "Use /register inside the group or channel you want to include."
        )
        return
    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
        status = getattr(bot_member, "status", "")
        if chat.type == "channel" and status != "administrator":
            raise PermissionError("Bot must be a channel administrator.")
        if chat.type != "channel" and status not in ("member", "administrator"):
            raise PermissionError("Bot must be a group member.")
        TARGET_CHAT_IDS.add(chat.id)
        TARGET_NAMES[chat.id] = chat.title or str(chat.id)
        await update.effective_message.reply_text(
            f"REGISTERED: {chat.title or chat.id}\n"
            f"Destination ID: {chat.id}\n"
            f"Total destinations: {len(TARGET_CHAT_IDS)}"
        )
    except PermissionError as exc:
        await update.effective_message.reply_text(f"NOT REGISTERED: {exc}")
    except TelegramError as exc:
        await update.effective_message.reply_text(
            f"NOT REGISTERED: Telegram permission check failed ({type(exc).__name__})."
        )


async def unregister_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update):
        await deny(update)
        return
    chat = update.effective_chat
    if not chat or chat.id not in TARGET_CHAT_IDS:
        await update.effective_message.reply_text("This chat is not in the broadcast list.")
        return
    TARGET_CHAT_IDS.discard(chat.id)
    TARGET_NAMES.pop(chat.id, None)
    await update.effective_message.reply_text(
        f"REMOVED: {chat.title or chat.id}. It will no longer receive broadcasts."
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
        logger.info("Removed destination %s because bot left or was removed", chat.id)
        return

    # Only the configured Owner/Admin accounts can register a destination by adding the bot.
    if (
        new_status in ("member", "administrator")
        and old_status in ("left", "kicked")
        and actor
        and actor.id in ADMIN_IDS
    ):
        TARGET_CHAT_IDS.add(chat.id)
        TARGET_NAMES[chat.id] = chat.title or str(chat.id)
        logger.info("Registered destination %s by authorized account", chat.id)


async def main_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    logger.error("Unhandled bot error: %s", type(error).__name__ if error else "unknown")


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Set it in Railway Variables; never put it in source code.")

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("broadcast", broadcast_command))
    application.add_handler(CommandHandler("confirm", confirm_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CommandHandler("targets", targets_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("register", register_command))
    application.add_handler(CommandHandler("unregister", unregister_command))
    application.add_handler(
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, collect_broadcast_content)
    )
    application.add_handler(
        ChatMemberHandler(handle_bot_membership, ChatMemberHandler.MY_CHAT_MEMBER)
    )
    application.add_error_handler(main_error_handler)

    logger.info(
        "UONO TEAM broadcast bot starting; authorized_accounts=%s; configured_destinations=%s; automatic_repeat=OFF",
        len(ADMIN_IDS),
        len(TARGET_CHAT_IDS),
    )
    application.run_polling(
        allowed_updates=["message", "channel_post", "my_chat_member"],
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    main()
