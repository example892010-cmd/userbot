import asyncio
import unittest
from types import SimpleNamespace

from unittest.mock import patch

from aniflix_userbot.telegram_ops import collect_bot_messages, safe_telegram_call


class FakeClient:
    def __init__(self, messages):
        self.messages = sorted(messages, key=lambda m: m.id, reverse=True)

    async def get_chat_history(self, chat_id, limit=100, offset_id=0):
        returned = 0
        for message in self.messages:
            if offset_id and message.id >= offset_id:
                continue
            yield message
            returned += 1
            if limit and returned >= limit:
                break


class TelegramOpsTests(unittest.TestCase):
    def test_safe_telegram_call_retries_flood_wait(self):
        class FloodWait(Exception):
            value = 1

        calls = {"count": 0}

        async def operation():
            calls["count"] += 1
            if calls["count"] == 1:
                raise FloodWait("wait")
            return "ok"

        async def no_sleep(_seconds):
            return None

        async def run_test():
            with patch("aniflix_userbot.telegram_ops.asyncio.sleep", new=no_sleep):
                return await safe_telegram_call(operation)

        self.assertEqual(asyncio.run(run_test()), "ok")
        self.assertEqual(calls["count"], 2)

    def test_collects_more_than_one_history_page_in_order(self):
        messages = [
            SimpleNamespace(
                id=i,
                from_user=SimpleNamespace(id=500),
                outgoing=False,
                document=object(),
                photo=None,
                video=None,
                audio=None,
                animation=None,
                voice=None,
                video_note=None,
                text=None,
                caption=None,
                entities=[],
                caption_entities=[],
            )
            for i in range(2, 152)
        ]
        client = FakeClient(messages)
        result = asyncio.run(
            collect_bot_messages(
                client,
                chat_id=500,
                bot_user_id=500,
                after_id=1,
                idle_seconds=1,
                max_wait_seconds=4,
                stop_after_media_idle=True,
            )
        )
        self.assertEqual(len(result), 150)
        self.assertEqual([m.id for m in result], list(range(2, 152)))

    def test_collects_forwarded_channel_media_from_bot_chat(self):
        forwarded = SimpleNamespace(
            id=2,
            from_user=None,
            sender_chat=SimpleNamespace(id=-100123),
            outgoing=False,
            document=object(),
            photo=None,
            video=None,
            audio=None,
            animation=None,
            voice=None,
            video_note=None,
            text=None,
            caption=None,
            entities=[],
            caption_entities=[],
        )
        client = FakeClient([forwarded])

        async def no_sleep(_seconds):
            return None

        async def run_test():
            with patch("aniflix_userbot.telegram_ops.asyncio.sleep", new=no_sleep):
                return await collect_bot_messages(
                    client, chat_id=500, bot_user_id=500, after_id=1,
                    idle_seconds=1, max_wait_seconds=3, stop_after_media_idle=True,
                )

        result = asyncio.run(run_test())
        self.assertEqual([m.id for m in result], [2])


if __name__ == "__main__":
    unittest.main()
