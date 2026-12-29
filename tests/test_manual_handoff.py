import asyncio
import unittest
from types import SimpleNamespace

from aniflix_userbot.workflow import AutomationWorkflow


class FakeDB:
    def get_setting(self, key):
        return None


class ManualHandoffTests(unittest.TestCase):
    def make_workflow(self, *, maximum=10):
        config = SimpleNamespace(max_files_per_job=maximum)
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

    def test_done_releases_collection_and_preserves_saved_messages_order(self):
        workflow = self.make_workflow()
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=12, document=object()))
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=10, video=object()))

        async def collect():
            self.assertTrue(workflow.finish_manual_files())
            return await workflow._wait_for_manual_files()

        files = asyncio.run(collect())
        self.assertEqual([m.id for m in files], [10, 12])

    def test_done_is_rejected_when_no_collection_is_active(self):
        workflow = self.make_workflow()
        workflow.manual_file_queue = None
        self.assertFalse(workflow.finish_manual_files())

    def test_duplicate_done_does_not_add_extra_sentinels(self):
        workflow = self.make_workflow()
        self.assertTrue(workflow.finish_manual_files())
        self.assertFalse(workflow.finish_manual_files())
        self.assertEqual(workflow.manual_file_queue.qsize(), 1)

    def test_cancel_stops_manual_wait(self):
        workflow = self.make_workflow()

        async def collect():
            workflow.request_cancel()
            await workflow._wait_for_manual_files()

        with self.assertRaisesRegex(Exception, "cancelled"):
            asyncio.run(collect())

    def test_file_limit_is_enforced_after_done(self):
        workflow = self.make_workflow(maximum=1)
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=10, document=object()))
        workflow.manual_file_queue.put_nowait(SimpleNamespace(id=11, document=object()))
        workflow.finish_manual_files()
        with self.assertRaisesRegex(Exception, "configured limit"):
            asyncio.run(workflow._wait_for_manual_files())


if __name__ == "__main__":
    unittest.main()
