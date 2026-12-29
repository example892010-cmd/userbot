# ANIFLIX Telegram Userbot

A Telegram **personal-account** automation project controlled by a separate private bot. It does not replace or modify your existing ANIFLIX File Store bot.

## Render deployment — Free Web Service

This project supports a Render **Web Service** so it can run on Render's Free plan. The app exposes `/health` and a private, expiring HTTPS login page on Render's `PORT`. The login form is accessible only through a random owner-issued link. Set Render's optional Health Check Path to `/health`.

**Build Command**

```bash
pip install -r requirements.txt
```

**Start Command**

```bash
python main.py
```

The `.python-version` file pins Python to **3.11.11** for the Pyrogram 2.0.106 runtime. Do not change it to Python 3.14 for this build.

### Required environment variables

```env
API_ID=your_api_id
API_HASH=your_api_hash
CONTROL_BOT_TOKEN=your_botfather_token
OWNER_ID=your_numeric_telegram_user_id
SESSION_NAME=aniflix_userbot
DATABASE_PATH=data/userbot.sqlite3
SESSION_STRING=
```

### Keep the Free Web Service awake and preserve login/settings

Render Free Web Services can spin down after 15 minutes without inbound traffic. Add an UptimeRobot HTTP monitor for:

```text
https://YOUR-RENDER-SERVICE.onrender.com/health
```

Set the monitor interval to **5 minutes**. This helps keep the service awake. Render Free Web Services do not support persistent disks, and files on their local filesystem can be lost on restarts, redeploys or spin-downs. This project therefore supports automatic persistence through Render's API.

For that automatic persistence, also add these two environment variables:

```env
RENDER_API_KEY=your_render_api_key
RENDER_SERVICE_ID=srv-xxxxxxxxxxxxxxxxxxxx
```

- Create a Render API key in your Render account settings. Give it the minimum service permissions needed to update service environment variables and trigger deployments. Keep it private.
- Find the service ID in your Render service dashboard URL; it starts with `srv-`.
- After `/login` succeeds, the app saves the personal-account session string directly into the service's `SESSION_STRING` environment variable, then triggers a deployment. The session string is never sent to the Telegram control bot chat.
- When you save `/setbypass`, `/setfilestore` or `/setshortener`, each value is also mirrored to `ANIFLIX_BYPASS_BOT`, `ANIFLIX_FILESTORE_BOT` or `ANIFLIX_SHORTENER_BOT` in Render. They are restored into SQLite on the next start.
- Render's environment-variable update endpoint does not automatically deploy changes; the app explicitly triggers a deployment after saving the login session. Bot-setting mirrors do not trigger a deployment.

The webpage login requires `RENDER_API_KEY` and `RENDER_SERVICE_ID` so the verified session can be saved before the service redeploys. The SQLite database on Render Free remains ephemeral. For durable SQLite job history and session files without Render API mirroring, use a paid Render service with a persistent disk. A paid Background Worker can use the same Build and Start Commands; mount its disk at `/var/data` and set `SESSION_DIR=/var/data/sessions` and `DATABASE_PATH=/var/data/userbot.sqlite3`.

The SQLite database on the Free Web Service is ephemeral. Bot usernames are mirrored to Render environment variables when API persistence is enabled, but detailed job history/checkpoints are not durable across a fresh instance.

## Secure webpage login from your iPhone

1. Open [@BotFather](https://t.me/BotFather) and create your private control bot with `/newbot`.
2. Add its token to Render as `CONTROL_BOT_TOKEN`; set your numeric Telegram ID as `OWNER_ID`.
3. Add `RENDER_API_KEY` and `RENDER_SERVICE_ID` so the verified session can be saved to the service and redeployed.
4. Deploy the Render **Web Service**. Keep Build Command `pip install -r requirements.txt` and Start Command `python main.py`.
5. Open your control bot in a private chat, press **Start**, and send `/login`.
6. Open the private HTTPS link in Safari. Enter your phone number, then the Telegram OTP. If requested, enter your 2FA password on the same webpage.
7. After Telegram authorizes the account, the app saves `SESSION_STRING` to the Render service environment and starts a deployment.

The webpage link is random, private, and expires after 15 minutes. `/cancel` invalidates it. The page requires HTTPS, uses a CSRF check, limits failed code/password attempts, and does not write OTPs or 2FA passwords to logs or SQLite. OTP input accepts both spaced and unspaced digits (for example, `8 9 0 3 5` or `89035`).

**Important:** This is a custom webpage hosted by your Render service, not an official Telegram website. Open it only from the private link sent by your own control bot and verify that the address is your `*.onrender.com` HTTPS service. Never share the link, OTP, 2FA password, BotFather token, Render API key, or session string. A webpage does not bypass Telegram's own login/security checks; Telegram can still reject an authorization attempt.
## Configure the three automation bots

After personal-account login succeeds, open **Saved Messages** and send:

```text
/settings
/setbypass @YourBypassBot
/setfilestore @YourExistingFileStoreBot
/setshortener @YourShortenerBot
/testbots
/status
```

Settings are stored in SQLite and, when Render API persistence is enabled, also backed up to the service environment. `/testbots` resolves each username and sends `/start` to test whether the bot chat responds. Some bots do not reply to `/start`; these are reported as “account found, but no /start reply observed”, not as definitely broken.

Forward the original anime post (photo/caption + shortened URL or text/URL) into **Saved Messages** to start a job. The userbot follows this manual-bypass / automatic-store sequence:

1. Sends the source URL to the configured bypass bot.
2. Posts the returned **bypassed Telegram link** into Saved Messages. You tap it yourself; the userbot does not automatically open the deep link.
3. The destination bot sends the files. You forward all those files back into Saved Messages in the correct order.
4. The userbot detects the forwarded media batch, starts your existing File Store bot with `/getlink`, and forwards the files in message order.
5. It detects and presses the **GENERATE LINK** inline button shown by the File Store bot. It checks both a new reply and an edited version of the same button message for the generated URL.
6. Sends the generated URL to the configured shortener bot.
7. Replaces the old URL in the Saved Messages post while preserving visible link text and Telegram formatting.

Forward all files for one job together, in order, before starting another job. The userbot waits for a short quiet period after the last forwarded media message before it starts the File Store upload.

The original source-channel post is not edited. Telegram does not let a user edit another person's forwarded message in place. For a forwarded post in Saved Messages, the app creates a replacement and deletes the old Saved Messages copy only after the replacement has been created; the replacement cannot retain Telegram's original “Forwarded from” attribution.

## Integration limits

Each bot has its own command and response format. This build expects the bypass bot to return a clickable Telegram link and the File Store bot to accept `/getlink`, then show a button labelled with “Generate Link”. The user manually taps the bypass link and forwards the resulting media to Saved Messages. The userbot handles a generated URL returned in text, a URL entity, or an edited button message.

It does not scrape arbitrary third-party websites, solve CAPTCHA/human-verification flows, access invite-only or protected content without account access, or infer custom bot protocols from usernames. If one of your bots uses a different sequence or button label, that adapter needs to be customized.

## Control bot commands

- `/start` or `/help` — show login help
- `/login` — start personal-account login
- `/status` — show login status
- `/cancel` — cancel an unfinished login
- `/logout` — log out the personal Telegram account and delete its saved session; restart the Render service before logging in again

## Saved Messages commands

- `/start`, `/help` — instructions
- `/settings` — show configured bot usernames
- `/setbypass @username` — set bypass bot
- `/setfilestore @username` — set existing File Store bot
- `/setshortener @username` — set URL shortener bot
- `/testbots` — test all configured bots
- `/status` — recent job status
- `/cancel` — request cancellation at the next safe checkpoint

## Tests

```bash
python -m unittest discover -s tests -v
```

Tests cover SQLite settings/job checkpoints, URL handling, Telegram polling helpers, config validation, login input normalization, Render environment persistence request handling and the health endpoint. They do not simulate Telegram's live authorization servers or your three custom bot integrations; those require testing with your own Telegram account and bot chats.
