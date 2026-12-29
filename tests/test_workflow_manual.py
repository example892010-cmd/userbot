import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aniflix_userbot.database import Database
from aniflix_userbot.workflow import AutomationWorkflow


class FakeClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return SimpleNamespace(id=len(self.sent) + 100)


class ManualBypassWorkflowTests(unittest.TestCase):
    def test_bypass_link_is_sent_to_saved_messages_and_job_waits_for_files(self):
        async def run_test():
            with tempfile.TemporaryDirectory() as temp:
                db = Database(str(Path(temp) / "jobs.sqlite3"))
                client = FakeClient()
                config = SimpleNamespace(bot_idle_seconds=1, bot_reply_timeout=10)
                workflow = AutomationWorkflow(client, db, config)
                original = SimpleNamespace(
                    chat=SimpleNamespace(id=12345),
                    id=77,
                    text="Anime post https://short.example/file",
                    caption=None,
                    entities=[],
                    caption_entities=[],
                )
                bypass_bot = SimpleNamespace(id=900, username="bypass_bot")
                reply = SimpleNamespace(
                    id=5,
                    text="Original Link: https://short.example/file\nBypassed Link: https://t.me/delivery_bot?start=abc123",
                    caption=None,
                    entities=[],
                    caption_entities=[],
                    reply_markup=None,
                )

                async def fake_bot(_key):
                    return bypass_bot

                async def fake_latest(_client, _chat_id):
                    return 200

                workflow._bot = fake_bot
                with patch("aniflix_userbot.workflow.latest_message_id", new=fake_latest), patch(
                    "aniflix_userbot.workflow.send_to_bot_and_wait", new=fake_bypass_reply(reply)
                ):
                    await workflow.process_post(original)

                job = db.get_job(1)
                self.assertEqual(job["status"], "running")
                self.assertEqual(job["step"], "waiting_files")
                self.assertEqual(job["data"]["files_after_id"], 200)
                self.assertTrue(any("https://t.me/delivery_bot?start=abc123" in item[1] for item in client.sent))
                db.close()

        asyncio.run(run_test())


def fake_bypass_reply(reply):
    async def fake(*args, **kwargs):
        return [reply]
    return fake


if __name__ == "__main__":
    unittest.main()
