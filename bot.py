import asyncio
import logging
import os
from typing import Dict, List

from telegram import InputMediaPhoto, Update
from telegram.error import Forbidden, NetworkError, RetryAfter, TelegramError
from telegram.ext import Application, ChatMemberHandler, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
# Never log HTTP request URLs: Telegram Bot API URLs contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("uono-team-bot")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_LINK = os.getenv("CHANNEL_LINK", "https://t.me/Aarohibuysell").strip()
PROMO_TEXT = os.getenv("PROMO_TEXT", chr(10).join(["MARKET'S BEST BUY SELL APP", "", "JOIN HERE", "https://t.me/Aarohibuysell", "", "TELEGRAM : @aarohibuysell"])).strip()
POSTER_URLS: List[str] = [
    item.strip()
    for item in os.getenv("POSTER_URLS", "").split(",")
    if item.strip()
][:4]

try:
    requested_interval = int(os.getenv("PROMO_INTERVAL_SECONDS", "900"))
except ValueError:
    requested_interval = 900

# Safety floor: prevent rapid repeated advertising.
PROMO_INTERVAL_SECONDS = max(900, min(requested_interval, 86400))
ACTIVE_TASKS: Dict[int, asyncio.Task] = {}
LAST_SEND_STATUS: Dict[int, str] = {}


def _status(member) -> str:
    return getattr(member, "status", "") or ""


def _is_group(chat) -> bool:
    return bool(chat and chat.type in ("group", "supergroup"))


async def _is_group_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=user_id)
        return _status(member) in ("creator", "administrator")
    except TelegramError:
        logger.warning("Could not verify the person who added/promoted the bot in chat %s", chat_id)
        return False


async def _send_promo(bot, chat_id: int) -> None:
    caption_text = PROMO_TEXT or "MARKET'S BEST BUY SELL APP"
    if CHANNEL_LINK and CHANNEL_LINK not in caption_text:
        caption_text = f"{caption_text}\n\nJOIN HERE\n{CHANNEL_LINK}"
    caption = caption_text[:1024]

    if len(POSTER_URLS) == 1:
        await bot.send_photo(chat_id=chat_id, photo=POSTER_URLS[0], caption=caption)
    elif len(POSTER_URLS) >= 2:
        media = [
            InputMediaPhoto(media=url, caption=caption if index == 0 else None)
            for index, url in enumerate(POSTER_URLS)
        ]
        await bot.send_media_group(chat_id=chat_id, media=media)
    else:
        await bot.send_message(chat_id=chat_id, text=caption)


async def _promotion_loop(bot, chat_id: int, title: str, wait_before_first: bool = False) -> None:
    logger.info("Promotion enabled for approved group %s (%s)", title, chat_id)
    try:
        if wait_before_first:
            await asyncio.sleep(PROMO_INTERVAL_SECONDS)
        while True:
            try:
                await _send_promo(bot, chat_id)
                LAST_SEND_STATUS[chat_id] = "SUCCESS"
                logger.info("Promotion sent to group %s (%s)", title, chat_id)
            except RetryAfter as exc:
                LAST_SEND_STATUS[chat_id] = f"RATE_LIMITED: retry after {int(exc.retry_after)} seconds"
                wait_seconds = max(1, int(exc.retry_after)) + 2
                logger.warning("Telegram rate limit for group %s; waiting %s seconds", chat_id, wait_seconds)
                await asyncio.sleep(wait_seconds)
            except Forbidden:
                LAST_SEND_STATUS[chat_id] = "FAILED: bot permission denied or bot removed"
                logger.warning("Bot no longer has permission in group %s; stopping", chat_id)
                return
            except NetworkError:
                LAST_SEND_STATUS[chat_id] = "FAILED: network error"
                logger.exception("Network error while sending to group %s", chat_id)
            except TelegramError as exc:
                LAST_SEND_STATUS[chat_id] = f"FAILED: {type(exc).__name__}"
                logger.exception("Telegram API error while sending to group %s", chat_id)

            await asyncio.sleep(PROMO_INTERVAL_SECONDS)
    except asyncio.CancelledError:
        logger.info("Promotion stopped for group %s", chat_id)
        raise
    finally:
        current = ACTIVE_TASKS.get(chat_id)
        if current is asyncio.current_task():
            ACTIVE_TASKS.pop(chat_id, None)


async def handle_private_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or chat.type != "private" or not message.photo:
        return

    file_id = message.photo[-1].file_id
    if file_id not in POSTER_URLS and len(POSTER_URLS) < 4:
        POSTER_URLS.append(file_id)
    logger.info("POSTER_FILE_ID_%s=%s", len(POSTER_URLS), file_id)
    await message.reply_text(
        f"Poster received successfully. Current poster count: {len(POSTER_URLS)}. "
        "Send the next poster here, or send /start to check bot status."
    )


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return

    if chat.type == "private":
        active_count = sum(1 for task in ACTIVE_TASKS.values() if not task.done())
        poster_state = f"{len(POSTER_URLS)} poster(s) configured" if POSTER_URLS else "NO posters configured yet; text-only test is possible"
        await message.reply_text(
            "UONO Team Bot is ONLINE and responding.\n"
            f"Active group promotion loops in this runtime: {active_count}.\n"
            f"Channel: {CHANNEL_LINK or 'NOT CONFIGURED'}\n"
            f"Media: {poster_state}.\n"
            f"Repeat interval: {PROMO_INTERVAL_SECONDS} seconds.\n\n"
            "To verify actual group delivery, send /start inside your own group. "
            "I will check my admin permission and report whether Telegram accepted the test promotion."
        )
        return

    if not _is_group(chat):
        await message.reply_text("Please use /start in a group or in this private chat.")
        return

    try:
        bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
    except TelegramError as exc:
        LAST_SEND_STATUS[chat.id] = f"FAILED: cannot check bot membership ({type(exc).__name__})"
        await message.reply_text("STATUS: FAILED — I could not verify my membership in this group.")
        return

    if _status(bot_member) not in ("member", "administrator"):
        LAST_SEND_STATUS[chat.id] = f"NOT ACTIVE: bot status is {_status(bot_member)}"
        await message.reply_text(
            "STATUS: NOT ACTIVE. The bot is not currently a member of this group. "
            "Add it to the group and send /start again."
        )
        return

    if chat.id in ACTIVE_TASKS and not ACTIVE_TASKS[chat.id].done():
        last = LAST_SEND_STATUS.get(chat.id, "No successful send recorded in this runtime yet")
        await message.reply_text(
            f"STATUS: PROMOTION LOOP ACTIVE in {chat.title or 'this group'}.\n"
            f"Last send status: {last}.\n"
            f"Configured repeat interval: {PROMO_INTERVAL_SECONDS} seconds."
        )
        return

    try:
        await _send_promo(context.bot, chat.id)
        LAST_SEND_STATUS[chat.id] = "SUCCESS: Telegram accepted the test promotion"
    except TelegramError as exc:
        LAST_SEND_STATUS[chat.id] = f"FAILED: {type(exc).__name__}"
        await message.reply_text(
            f"STATUS: FAILED — Telegram did not accept the test promotion ({type(exc).__name__}). "
            "Check bot permissions and the deployment logs."
        )
        return

    task = context.application.create_task(
        _promotion_loop(context.bot, chat.id, chat.title or str(chat.id), wait_before_first=True),
        name=f"uono-promo-{chat.id}",
    )
    ACTIVE_TASKS[chat.id] = task
    media_note = (
        f"{len(POSTER_URLS)} poster(s) sent."
        if POSTER_URLS else
        "No poster URLs are configured, so this test used the caption text only."
    )
    await message.reply_text(
        f"STATUS: SUCCESS — Telegram accepted the test promotion in {chat.title or 'this group'}.\n"
        f"{media_note}\n"
        f"Automatic repeat interval: {PROMO_INTERVAL_SECONDS} seconds."
    )


async def handle_bot_membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    change = update.my_chat_member
    if not change or not _is_group(change.chat):
        return

    chat_id = change.chat.id
    old_status = _status(change.old_chat_member)
    new_status = _status(change.new_chat_member)

    # Stop immediately if the bot is removed or restricted from participating.
    if new_status in ("left", "kicked", "restricted"):
        task = ACTIVE_TASKS.pop(chat_id, None)
        if task and not task.done():
            task.cancel()
        LAST_SEND_STATUS[chat_id] = "STOPPED: bot removed or restricted"
        return

    # Adding the bot as a normal member is sufficient if Telegram permits it to send.
    # The actual send is attempted and any permission failure is reported in logs/status.
    if new_status not in ("member", "administrator") or old_status in ("member", "administrator"):
        return

    actor = change.from_user
    if not actor or not await _is_group_admin(context.bot, chat_id, actor.id):
        logger.warning("Ignoring activation in group %s: adding/promoting admin could not be verified", chat_id)
        return

    if not CHANNEL_LINK:
        logger.warning("Group %s is approved, but CHANNEL_LINK is not configured; no messages will be sent", chat_id)
        return

    existing = ACTIVE_TASKS.get(chat_id)
    if existing and not existing.done():
        return

    task = context.application.create_task(
        _promotion_loop(context.bot, chat_id, change.chat.title or str(chat_id)),
        name=f"uono-promo-{chat_id}",
    )
    ACTIVE_TASKS[chat_id] = task


async def stop_tasks(application: Application) -> None:
    tasks = list(ACTIVE_TASKS.values())
    ACTIVE_TASKS.clear()
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Set it in Render Environment; do not put it in source code.")

    if not CHANNEL_LINK:
        logger.warning("CHANNEL_LINK is not configured yet. The bot will not start promotions until configured.")

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_stop(stop_tasks)
        .build()
    )
    application.add_handler(CommandHandler("start", handle_start))
    application.add_handler(MessageHandler(filters.PHOTO & filters.ChatType.PRIVATE, handle_private_photo))
    application.add_handler(
        ChatMemberHandler(handle_bot_membership, ChatMemberHandler.MY_CHAT_MEMBER)
    )

    logger.info(
        "UONO Team bot starting; repeat interval=%s seconds; poster_count=%s",
        PROMO_INTERVAL_SECONDS,
        len(POSTER_URLS),
    )
    application.run_polling(
        allowed_updates=["message", "my_chat_member"],
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    main()
