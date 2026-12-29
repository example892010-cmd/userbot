ANIFLIX Userbot — Render login patch

Changed files:
- .env.example
- aniflix_userbot/config.py
- aniflix_userbot/app.py
- aniflix_userbot/render_api.py (new)
- tests/test_render_api.py (new)

First deploy setup:
1. Keep Python version at 3.11.11, build command `pip install -r requirements.txt`, start command `python main.py`.
2. Add CONTROL_BOT_TOKEN and OWNER_ID. Leave SESSION_STRING blank.
3. Add RENDER_API_KEY and RENDER_SERVICE_ID.
4. The control bot will start. Open its private chat and send /login.
5. Send your phone number, the Telegram OTP, and your 2FA password only if Telegram asks for it. Secret messages are deleted from the control chat when Telegram permits.
6. After authorization, the code updates only the service's SESSION_STRING variable, then requests a deploy-only restart so the account starts from the saved session.

Render API key permissions (in the same workspace as the service):
- Services → Environment variables and secret files → Write
- Deploys → Run

SESSION_STRING must be a direct environment variable on this Web Service, not a
variable inherited only from an Environment Group. The Render API endpoint used
by this patch updates the direct service variable only.

The code does not write OTPs, 2FA passwords, or session strings to logs or SQLite. The session string is stored in the Render service environment. The user's existing bot-processing workflow and command handlers are retained.
