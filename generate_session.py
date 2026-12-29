"""Run locally to generate a Pyrogram user session string. Never share it."""
import asyncio
import os
from dotenv import load_dotenv
from pyrogram import Client


async def main() -> None:
    load_dotenv()
    api_id = os.getenv("API_ID", "").strip()
    api_hash = os.getenv("API_HASH", "").strip()
    if not api_id or not api_hash:
        raise SystemExit("Set API_ID and API_HASH in .env first")
    client = Client(
        "aniflix_session_generator",
        api_id=int(api_id),
        api_hash=api_hash,
        in_memory=True,
    )
    await client.start()  # Prompts for phone number, Telegram OTP and 2FA password if enabled.
    try:
        session = await client.export_session_string()
        print("\nSESSION_STRING (keep this secret; do not send it to anyone):\n")
        print(session)
    finally:
        await client.stop()


if __name__ == "__main__":
    asyncio.run(main())
