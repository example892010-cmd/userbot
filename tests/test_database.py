import tempfile
import unittest
from pathlib import Path

from aniflix_userbot.database import Database


class DatabaseTests(unittest.TestCase):
    def test_settings_and_job_checkpoints_persist(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "test.sqlite3")
            db = Database(path)
            db.set_setting("bypass", "@BypassBot")
            self.assertEqual(db.get_setting("bypass"), "@BypassBot")
            job_id, created = db.create_job(-100123, 55, "https://old.example")
            self.assertTrue(created)
            duplicate_id, duplicate_created = db.create_job(-100123, 55, "https://old.example")
            self.assertEqual(job_id, duplicate_id)
            self.assertFalse(duplicate_created)
            db.add_job_file(job_id, -100888, 11)
            rows = db.get_job_files(job_id)
            self.assertEqual(len(rows), 1)
            db.mark_file_forwarded(rows[0]["id"], 99)
            self.assertEqual(db.get_job_files(job_id)[0]["forwarded_message_id"], 99)
            db.update_job(job_id, status="completed", step="done", new_url="https://short.example")
            db.close()

            db2 = Database(path)
            self.assertEqual(db2.get_setting("bypass"), "@BypassBot")
            job = db2.get_job(job_id)
            self.assertEqual(job["status"], "completed")
            self.assertEqual(job["new_url"], "https://short.example")
            db2.close()

    def test_waiting_files_job_is_retrievable_with_json_data(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Database(str(Path(temp) / "waiting.sqlite3"))
            job_id, created = db.create_job(12345, 77, "https://source.example")
            self.assertTrue(created)
            db.update_job(job_id, status="running", step="waiting_files", data={"files_after_id": 80})
            waiting = db.get_waiting_job()
            self.assertEqual(waiting["id"], job_id)
            self.assertEqual(waiting["step"], "waiting_files")
            self.assertEqual(waiting["data"]["files_after_id"], 80)
            db.update_job(job_id, step="forward")
            self.assertIsNone(db.get_waiting_job())
            db.close()


if __name__ == "__main__":
    unittest.main()
