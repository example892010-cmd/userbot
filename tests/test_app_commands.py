import asyncio
import importlib.util
import sys
import types
import unittest
from types import SimpleNamespace

# app.py imports Pyrogram at module load; unit tests for this pure command
# helper do not need the Telegram client library installed.
if importlib.util.find_spec("pyrogram") is None:
    pyrogram_stub = types.ModuleType("pyrogram")
    pyrogram_stub.Client = object
    pyrogram_stub.filters = SimpleNamespace(private=None)
    pyrogram_stub.idle = None
    sys.modules["pyrogram"] = pyrogram_stub

from aniflix_userbot.app import _handle_done_command


class FakeWorkflow:
    def __init__(self, result=True):
        self.result = result
        self.calls = 0

    def finish_manual_files(self):
        self.calls += 1
        return self.result


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class DoneCommandTests(unittest.TestCase):
    def test_done_finishes_active_collection(self):
        workflow = FakeWorkflow(True)
        message = FakeMessage()
        asyncio.run(_handle_done_command(workflow, message))
        self.assertEqual(workflow.calls, 1)
        self.assertIn("File collection finished", message.replies[0])

    def test_done_without_active_collection_gives_helpful_reply(self):
        message = FakeMessage()
        asyncio.run(_handle_done_command(None, message))
        self.assertIn("no active file collection", message.replies[0].lower())

    def test_done_after_collection_already_finished_is_not_accepted(self):
        workflow = FakeWorkflow(False)
        message = FakeMessage()
        asyncio.run(_handle_done_command(workflow, message))
        self.assertIn("no active file collection", message.replies[0].lower())


if __name__ == "__main__":
    unittest.main()
