# ANIFLIX Telegram Userbot

A standalone Telegram **user-account** automation project. It does not replace or modify your existing ANIFLIX File Store bot. The userbot talks to the three bot usernames you configure:

1. Bypass bot — accepts the source URL and returns a Telegram link or delivers files directly.
2. Existing File Store bot — receives files in order, then receives `/genlink`; the userbot looks for a **Generate Link** inline button if no URL is returned immediately.
3. URL shortener bot — accepts the generated File Store URL and returns a shortened URL.

The new URL is applied to the post forwarded into **Saved Messages**. The visible hyperlink text and Telegram formatting are retained. When the post is a forwarded copy, Telegram does not let the recipient edit the forwarded message in place, so the userbot creates a replacement post and deletes the old Saved Messages copy only after the replacement is successfully created. The source channel's original post is not modified.

## Important integration limits

Telegram bots each implement their own commands, response formats, buttons and file-delivery rules. A username alone does not disclose those protocols. This build supports common patterns:

- Bypass bot receives the URL as a message and returns a Telegram bot deep link (`t.me/BotName?start=payload`) or a Telegram message link (`t.me/channel/123`, `t.me/c/channelid/123`).
- A bot deep link is opened using `/start payload`; media messages delivered by that bot are collected in message order.
- A Telegram message link is retrieved if the logged-in account already has access. A linked album/media group is collected together.
- Media is forwarded in ascending message order to the configured File Store bot.
- By default, the userbot sends `/genlink` first, forwards the files in order, then detects a button containing “Generate Link” (excluding Cancel/Pause) and clicks it. If your File Store bot expects the command after files, set `GENLINK_BEFORE_FORWARD=false` in `.env`.
- The shortener's response must contain a URL as text or a Telegram text-link entity.

This is not a universal website scraper or downloader. Arbitrary web download pages, invite-only groups without a specific file/message, protected content, inaccessible channels, bot CAPTCHA/human-verification flows, and bot-specific multi-step menus need a dedicated adapter. The userbot does not bypass access controls or protected-content restrictions.

## Telegram constraint

A personal Telegram account cannot edit another person's forwarded message. For a forwarded post in Saved Messages, this app rebuilds the post, updates the URL entity/text, then deletes the old Saved Messages copy. This replacement cannot preserve Telegram's original “Forwarded from” attribution. It does preserve the media and caption/text entities. The original source post remains unchanged.

## Requirements

- Python 3.11
- Telegram API credentials from https://my.telegram.org
- Access to the three configured bots from the Telegram account being logged in

## Install and login

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Put your `API_ID` and `API_HASH` into `.env`.

For a local interactive login:

```bash
python main.py
```

Pyrogram prompts for the phone number, Telegram OTP and (if enabled) 2FA password, then saves a local session file. Keep that file private.

For a hosted/non-interactive server, generate a session string locally:

```bash
python generate_session.py
```

Copy the resulting string into `SESSION_STRING` in the server's secret environment variables. Never commit `.env`, a `.session` file, or the session string to GitHub, and never share your OTP/session string with anyone. A session string gives account-level access.

## Configure in Telegram

Open **Saved Messages** in the logged-in account and send commands:

```text
/settings
/setbypass @YourBypassBot
/setfilestore @YourExistingFileStoreBot
/setshortener @YourShortenerBot
/testbots
/status
```

`/testbots` resolves each username and sends `/start` to test whether the bot chat responds. Some bots do not reply to `/start`; those are reported as “account found, but no /start reply observed”, not as definitely broken.

Forward the original post (photo/caption/link or text/link) into **Saved Messages** to start a job. The bot processes only forwarded posts with a URL, preventing its own status/replacement messages from triggering another job.

## Runtime settings

See `.env.example`:

- `BOT_REPLY_TIMEOUT` — maximum wait for bypass/File Store/shortener output.
- `BOT_IDLE_SECONDS` — quiet period after the bot's latest response.
- `SOURCE_IDLE_SECONDS` / `SOURCE_MAX_WAIT_SECONDS` — collection window for media delivered after opening a Telegram bot deep link.
- `MAX_FILES_PER_JOB` — safety cap (default 1000).
- `GENLINK_BEFORE_FORWARD` — whether to send `/genlink` before forwarding files (default `true`). Set to `false` for bots that expect the command after the files.

Settings are persisted in `data/userbot.sqlite3`. Job and per-file forwarding checkpoints are stored there too. If the process stops partway through forwarding, check `/status` and the File Store bot chat before starting a new job. Telegram's forward operation and local SQLite update cannot be made transactionally atomic; a crash in the tiny interval between the remote forward and local checkpoint can cause one file to be forwarded twice if you manually restart the same batch. The app does not automatically replay an incomplete job for this reason.

## Run with Docker

```bash
docker build -t aniflix-userbot .
docker run --restart unless-stopped --env-file .env -v aniflix-data:/app/data aniflix-userbot
```

For a local session-file login, mount the session file or use `SESSION_STRING` as a secret environment variable.

## Commands

- `/start`, `/help` — instructions
- `/settings` — show configured usernames
- `/setbypass @username` — set bypass bot
- `/setfilestore @username` — set existing File Store bot
- `/setshortener @username` — set URL shortener bot
- `/testbots` — test bot chats
- `/status` — recent jobs
- `/cancel` — request cancellation at the next safe checkpoint

## Tests

Run:

```bash
python -m unittest discover -s tests -v
```

The included tests cover URL extraction, Telegram-link parsing, and persistence. They do not simulate live Telegram bot integrations; test with your own configured bots before enabling unattended processing.
