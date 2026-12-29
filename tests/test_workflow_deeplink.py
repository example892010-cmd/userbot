import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aniflix_userbot.workflow import AutomationWorkflow


class WorkflowDeepLinkTests(unittest.TestCase):
    def test_prefers_labelled_bypassed_bot_link(self):
        message = SimpleNamespace(
            text=(
                "Original Link : https://arolinks.com/j42a37\n"
                "Bypassed Link: https://t.me/uvtuh_bot?start=BQADAQADdQ4AAtV0YUWk0zmQm9ZCRRYE"
            ),
            caption=None,
            entities=[],
            caption_entities=[],
            reply_markup=None,
        )
        selected = AutomationWorkflow._find_bypassed_link(
            [message], "https://arolinks.com/j42a37"
        )
        self.assertEqual(
            selected,
            "https://t.me/uvtuh_bot?start=BQADAQADdQ4AAtV0YUWk0zmQm9ZCRRYE",
        )

    def test_bot_start_link_is_opened_using_start_payload(self):
        class FakeClient:
            def __init__(self):
                self.sent = []

            async def get_users(self, username):
                self.username = username
                return SimpleNamespace(id=777, is_bot=True)

            async def send_message(self, chat_id, text):
                self.sent.append((chat_id, text))

        client = FakeClient()
        workflow = AutomationWorkflow(
            client,
            db=None,
            config=SimpleNamespace(
                source_idle_seconds=1,
                source_max_wait_seconds=10,
            ),
        )
        media = SimpleNamespace(id=55, document=object())
        async def run_test():
            patch_latest = patch("aniflix_userbot.workflow.latest_message_id", new=AsyncMock(return_value=8))
            patch_collect = patch("aniflix_userbot.workflow.collect_bot_messages", new=AsyncMock(return_value=[media]))
            patch_latest.start()
            patch_collect.start()
            try:
                return await workflow._collect_from_bypass_result(
                    "https://t.me/uvtuh_bot?start=payload_123"
                )
            finally:
                patch_collect.stop()
                patch_latest.stop()

        collected, chat_id = asyncio.run(run_test())
        self.assertEqual(client.username, "uvtuh_bot")
        self.assertEqual(client.sent, [(777, "/start payload_123")])
        self.assertEqual(collected, [media])
        self.assertEqual(chat_id, 777)


if __name__ == "__main__":
    unittest.main()
