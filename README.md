# UONO Team Telegram Promotion Bot

A Telegram Bot API background worker for groups where an administrator explicitly adds and promotes the bot.

## Behaviour
- No group commands are required.
- The bot starts a promotion loop only after it is made a **group administrator** by a group administrator.
- It stops when removed or demoted.
- It sends the configured channel link and one poster, or a 2–4 image album.
- A hard minimum interval of **15 minutes (900 seconds)** is enforced in code. A 20-second repeat loop is intentionally not supported.
- It only handles group and supergroup membership updates.

## Render environment variables
Set these in the Render service's Environment page; never commit the bot token.

| Key | Required | Description |
|---|---|---|
| `BOT_TOKEN` | Yes | Token from @BotFather |
| `CHANNEL_LINK` | Yes for promotions | Defaults to `https://t.me/Aarohibuysell` |
| `POSTER_URLS` | No | Comma-separated direct image URLs or Telegram file_ids (1–4). Uploaded chat images are not automatically public URLs; add public image URLs or Telegram file_ids here. |
| `PROMO_TEXT` | No | Caption text |
| `PROMO_INTERVAL_SECONDS` | No | Requested interval; values below 900 are raised to 900 |

## Add to a group
1. Add @Uonopayteam3Bot to a group you own or have permission to promote in.
2. Promote it to **Administrator**. That explicit admin promotion is the activation signal; no command or group username is needed.
3. Make sure the environment variables above are saved and the worker is running.
4. To stop promotion, demote or remove the bot.

## Important operational note
Active groups are held in worker memory in this first version. After a worker restart/redeploy, remove and re-add/promote the bot in each intended group to activate it again. Persistent group storage can be added later if needed.

## Local run
```bash
pip install -r requirements.txt
export BOT_TOKEN="..."
export CHANNEL_LINK="https://t.me/yourchannel"
export POSTER_URLS="https://example.com/poster1.jpg,https://example.com/poster2.jpg"
python bot.py
```
