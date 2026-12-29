import asyncio
import unittest
from types import SimpleNamespace

from aniflix_userbot.workflow import AutomationWorkflow


class FakeDB:
    def get_setting(self, key):
        return None


class ManualHandoffTests(unittest.TestCase):
    def make_workflow(self, *, idle=1, maximum=10):
        config = SimpleNamespace(
            manual_files_timeout=3,
            manual_files_idle_seconds=idle,
            max_files_per_job=maximum,
        )
        workflow = AutomationWorkflow(SimpleNamespace(), FakeDB(), config)
        workflow.manual_file_queue = asyncio.Queue()
        return workflow

    def test_add_manual_media_only_queues_media_while_waiting(self):
        workflow = self.make_workflow()
        photo = SimpleNamespace(id=5, photo=object())
        text = SimpleNamespace(id=6, text="not a file")
        self.assertTrue(workflow.add_manual_media(photo))
        self.assertFalse(workflow.add_manual_media(text))
        self.assertEqual(workflow.manual_file_queue.qsize(), 1)

    def test_wait_collects_files_in_saved_messages_order(self):
        workflow = self.make_workflow(idle=1)
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=12, document=object()))
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=10, video=object()))
        files = asyncio.run(workflow._wait_for_manual_files())
        self.assertEqual([m.id for m in files], [10, 12])

    def test_wait_times_out_if_owner_never_forwards_files(self):
        workflow = self.make_workflow()
        workflow.config.manual_files_timeout = 1
        with self.assertRaisesRegex(Exception, "Timed out waiting for files"):
            asyncio.run(workflow._wait_for_manual_files())

    def test_cancel_stops_manual_wait(self):
        workflow = self.make_workflow()
        async def run():
            workflow.request_cancel()
            await workflow._wait_for_manual_files()
        with self.assertRaisesRegex(Exception, "cancelled"):
            asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
