import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aniflix_userbot.anime_auto_post import (
    AnimeAutoPoster,
    BATCH_SIZE,
    build_renamed_filename,
    parse_file_name,
    resolve_channel_id,
    resolve_batch_file_info,
    parse_message_file_info,
    validate_rename_format,
)
from aniflix_userbot.database import Database


class FakeButton:
    def __init__(self, text):
        self.text = text


class FakeMessage:
    def __init__(self, message_id, *, sender=None, outgoing=False, text=None,
                 document=None, video=None, reply_markup=None, click_callback=None,
                 chat_id=900):
        self.id = message_id
        self.from_user = sender
        self.sender_chat = None
        self.outgoing = outgoing
        self.text = text
        self.caption = None
        self.document = document
        self.video = video
        self.photo = self.audio = self.animation = self.voice = self.video_note = None
        self.reply_markup = reply_markup
        self.chat = SimpleNamespace(id=chat_id)
        self._click_callback = click_callback

    async def click(self, x=None, y=None):
        self.clicked = (x, y)
        if self._click_callback:
            await self._click_callback()


class FakeClient:
    def __init__(self, bot_id=500, channel_id=-100123):
        self.bot = SimpleNamespace(id=bot_id, username="FileRenamerBot", is_bot=True)
        self.channel_id = channel_id
        self.histories = {bot_id: []}
        self.next_id = {bot_id: 1, channel_id: 1, 1: 1}
        self.events = []
        self.sent_to_me = []

    def _next(self, chat_id):
        value = self.next_id.get(chat_id, 1)
        self.next_id[chat_id] = value + 1
        return value

    async def get_users(self, username):
        return self.bot

    async def get_chat_history(self, chat_id, limit=100, offset_id=0):
        messages = sorted(self.histories.get(int(chat_id), []), key=lambda item: item.id, reverse=True)
        count = 0
        for message in messages:
            if offset_id and message.id >= offset_id:
                continue
            yield message
            count += 1
            if limit and count >= limit:
                break

    async def get_messages(self, chat_id, message_id):
        for message in self.histories.get(int(chat_id), []):
            if message.id == message_id:
                return message
        return None

    async def send_message(self, chat_id, text, **kwargs):
        self.events.append(("send", int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id, text, kwargs.get("reply_to_message_id")))
        if chat_id == "me":
            self.sent_to_me.append(text)
            return SimpleNamespace(id=len(self.sent_to_me))
        if int(chat_id) == self.bot.id and text != "/getlinkauto":
            menu = FakeMessage(
                self._next(self.bot.id),
                sender=self.bot,
                text="Select The Output File Type",
                reply_markup=SimpleNamespace(inline_keyboard=[[FakeButton("📁 Document"), FakeButton("🎥 Video")]]),
                chat_id=self.bot.id,
                click_callback=self._emit_renamed_document,
            )
            self.histories.setdefault(self.bot.id, []).append(menu)
        return SimpleNamespace(id=1)

    async def _emit_renamed_document(self):
        message = FakeMessage(
            self._next(self.bot.id), sender=self.bot,
            document=SimpleNamespace(file_name="renamed.mkv"), chat_id=self.bot.id,
        )
        self.histories[self.bot.id].append(message)

    async def forward_messages(self, chat_id, from_chat_id, message_ids):
        destination = int(chat_id)
        if destination == self.bot.id:
            if int(from_chat_id) == self.channel_id:
                self.events.append(("rename_input_forward", destination, tuple(message_ids)))
                intermediate = FakeMessage(
                    self._next(self.bot.id), sender=self.bot,
                    document=SimpleNamespace(file_name="intermediate.mkv"), chat_id=self.bot.id,
                )
                self.histories[self.bot.id].append(intermediate)
                return [SimpleNamespace(id=1)]
            self.events.append(("rename_return_forward", destination, tuple(message_ids)))
            prompt = FakeMessage(
                self._next(self.bot.id), sender=self.bot,
                text="Please send the new file name", chat_id=self.bot.id,
            )
            self.histories[self.bot.id].append(prompt)
            return [SimpleNamespace(id=1)]
        if destination == self.channel_id:
            self.events.append(("channel_forward", destination, tuple(message_ids)))
            return [SimpleNamespace(id=self._next(destination))]
        raise AssertionError(f"Unexpected forward destination: {destination}")


class AnimeAutoPostTests(unittest.TestCase):
    def test_parse_file_name_extracts_episode_quality_audio_and_title(self):
        info = parse_file_name(
            "@ANIFLIXANIMETAMIL Laid Off Cheat-Granting Mage S1 Ep4 [480p] [TAMIL].mkv"
        )
        self.assertEqual(info.title, "Laid Off Cheat-Granting Mage")
        self.assertEqual(info.season, "1")
        self.assertEqual(info.episode, "4")
        self.assertEqual(info.quality, "480p")
        self.assertEqual(info.audio, "Tamil")
        self.assertEqual(info.extension, "mkv")

    def test_three_qualities_share_the_same_episode_key(self):
        names = [
            "Show S1 Ep04 [480p] [TAMIL].mkv",
            "Show S1 Ep04 [720p] [TAMIL].mkv",
            "Show S1 Ep04 [1080p] [TAMIL].mkv",
        ]
        self.assertEqual(len({parse_file_name(name).group_key for name in names}), 1)

    def test_episode_and_season_numbers_ignore_leading_zeroes(self):
        names = [
            "Show S01 EP04 480p Tamil.mkv",
            "Show S1E4 720p Tamil.mkv",
            "Show Season 1 Episode 004 1080p Tamil.mkv",
        ]
        infos = resolve_batch_file_info([parse_file_name(name) for name in names])
        self.assertEqual({item.season for item in infos}, {"01"})
        self.assertEqual({item.episode for item in infos}, {"04"})

    def test_builds_filename_from_admin_template(self):
        template = "@ANIFLIX - {title} S{season} Ep{episode} [{quality}] [{audio}].{extension}"
        result = build_renamed_filename(
            "Show S1 Ep04 [720p] [TAMIL].mkv", template
        )
        self.assertEqual(result, "@ANIFLIX - Show S1 Ep04 [720p] [Tamil].mkv")

    def test_template_rejects_unknown_placeholders(self):
        with self.assertRaisesRegex(ValueError, "Unknown rename placeholder"):
            validate_rename_format("{title} {unknown}.mkv")

    def test_template_requires_title_or_filename(self):
        with self.assertRaisesRegex(ValueError, "must include"):
            validate_rename_format("ANIFLIX-{quality}.mkv")

    def test_varied_filename_styles_are_detected_as_same_episode(self):
        names = [
            "Naruto_Shippuden_Tamil_S19EP412_Tamil_480p_@Toonworld4all_Tamil.mkv",
            "@AnimeEmpireTamil - [S19 EP412] Naruto Shippuden [720P] Tamil.mkv",
            "Naruto Shippuden - Season 19 Episode 412 - 1080p - Tamil.mkv",
        ]
        infos = resolve_batch_file_info([parse_file_name(name) for name in names])
        self.assertEqual({item.title for item in infos}, {"Naruto Shippuden"})
        self.assertEqual({item.season for item in infos}, {"19"})
        self.assertEqual({item.episode for item in infos}, {"412"})
        self.assertEqual({item.quality for item in infos}, {"480p", "720p", "1080p"})

    def test_missing_metadata_is_filled_from_other_batch_files(self):
        names = [
            "Naruto Shippuden 480p.mkv",
            "Naruto Shippuden S19 EP412 720p Tamil.mkv",
            "Naruto Shippuden S19 EP412 1080p Tamil.mkv",
        ]
        infos = resolve_batch_file_info([parse_file_name(name) for name in names])
        self.assertEqual({item.episode for item in infos}, {"412"})
        self.assertEqual({item.season for item in infos}, {"19"})
        self.assertEqual(infos[0].audio, "Tamil")

    def test_caption_and_video_height_can_fill_missing_filename_metadata(self):
        message = FakeMessage(
            55,
            video=SimpleNamespace(file_name="anime_upload.mkv", height=1080),
            chat_id=-100123,
        )
        message.caption = "Naruto Shippuden S19 Episode 412 Tamil"
        info = parse_message_file_info(message, "anime_upload.mkv")
        self.assertEqual(info.title, "Naruto Shippuden")
        self.assertEqual(info.season, "19")
        self.assertEqual(info.episode, "412")
        self.assertEqual(info.audio, "Tamil")
        self.assertEqual(info.quality, "1080p")
        renamed = build_renamed_filename(
            "anime_upload.mkv",
            "{title} S{season} Ep{episode} [{quality}] [{audio}].{extension}",
            fallback_info=info,
        )
        self.assertEqual(renamed, "Naruto Shippuden S19 Ep412 [1080p] [Tamil].mkv")

    def test_rename_format_preserves_intentional_double_space(self):
        template = "@ANIFLIXANIMETAMIL -  {title} S{season} Ep{episode} [{quality}] [{audio}].{extension}"
        result = build_renamed_filename("Show S1 Ep4 480p Tamil.mkv", template)
        self.assertIn(" -  Show", result)

    def test_batch_detection_does_not_match_unrelated_similar_titles(self):
        names = [
            "Blue Show S1 EP4 480p.mkv",
            "Blue Lock S1 EP4 720p.mkv",
            "Blue Show S1 EP4 1080p.mkv",
        ]
        from aniflix_userbot.anime_auto_post import AnimeAutoPostError
        with self.assertRaisesRegex(AnimeAutoPostError, "different anime titles"):
            resolve_batch_file_info([parse_file_name(name) for name in names])

    def test_batch_detection_rejects_conflicting_episode_numbers(self):
        names = [
            "Naruto Shippuden S19 EP411 480p Tamil.mkv",
            "Naruto Shippuden S19 EP412 720p Tamil.mkv",
            "Naruto Shippuden S19 EP412 1080p Tamil.mkv",
        ]
        from aniflix_userbot.anime_auto_post import AnimeAutoPostError, resolve_batch_file_info
        with self.assertRaisesRegex(AnimeAutoPostError, "conflicting episode"):
            resolve_batch_file_info([parse_file_name(name) for name in names])

    def test_batch2_starts_only_for_configured_channel_and_collects_separately(self):
        async def run_test():
            client = FakeClient()
            with tempfile.TemporaryDirectory() as directory:
                db = Database(str(Path(directory) / "settings.sqlite3"))
                db.set_setting("anime_channel", str(client.channel_id))
                poster = AnimeAutoPoster(client, db, SimpleNamespace(bot_reply_timeout=1))
                processed = []

                async def record_batch(files, *, batch_id=1):
                    processed.append((batch_id, [item.id for item in files]))

                poster._run_batch_safely = record_batch
                rejected = await poster.start_batch2(client.channel_id - 1)
                self.assertIn("only inside", rejected)
                no_batch1 = await poster.start_batch2(client.channel_id)
                self.assertIn("Start Batch 1 first", no_batch1)
                batch1_partial = [
                    FakeMessage(i, document=SimpleNamespace(file_name=f"Show S1 Ep4 [{quality}].mkv"), chat_id=client.channel_id)
                    for i, quality in enumerate(("480p", "720p"), start=1)
                ]
                for item in batch1_partial:
                    await poster.handle_channel_message(item)
                accepted = await poster.start_batch2(client.channel_id)
                self.assertIn("Batch 2 collection started", accepted)
                files = [
                    FakeMessage(i, document=SimpleNamespace(file_name=f"Show S1 Ep4 [{quality}].mkv"), chat_id=client.channel_id)
                    for i, quality in enumerate(("480p", "720p", "1080p"), start=10)
                ]
                for item in files:
                    await poster.handle_channel_message(item)
                await asyncio.sleep(0)
                self.assertEqual(processed, [(2, [10, 11, 12])])
                db.close()

        asyncio.run(run_test())

    def test_private_channel_id_is_accepted(self):
        chat = SimpleNamespace(id=-10012345, type="ChatType.CHANNEL", username=None)
        self.assertEqual(resolve_channel_id(chat), -10012345)

    def test_user_private_chat_is_rejected(self):
        chat = SimpleNamespace(id=123, type="ChatType.PRIVATE", username=None)
        with self.assertRaisesRegex(ValueError, "not a Telegram channel"):
            resolve_channel_id(chat)

    def test_document_button_position_never_returns_video(self):
        from aniflix_userbot.anime_auto_post import _document_button_position
        message = SimpleNamespace(
            reply_markup=SimpleNamespace(
                inline_keyboard=[[FakeButton("🎥 Video"), FakeButton("⭐ 📁 Document")]]
            )
        )
        self.assertEqual(_document_button_position(message), (1, 0))

    def test_full_three_file_rename_and_forward_order(self):
        async def run_test():
            client = FakeClient()
            with tempfile.TemporaryDirectory() as directory:
                db = Database(str(Path(directory) / "settings.sqlite3"))
                db.set_setting("anime_channel", str(client.channel_id))
                db.set_setting("rename_bot", "@FileRenamerBot")
                db.set_setting("rename_bot_id", str(client.bot.id))
                db.set_setting("rename_format", "{title} S{season} Ep{episode} [{quality}] [{audio}].{extension}")
                poster = AnimeAutoPoster(client, db, SimpleNamespace(bot_reply_timeout=2))
                source_files = []
                for index, quality in enumerate(("480p", "720p", "1080p"), start=1):
                    source_files.append(FakeMessage(
                        index,
                        document=SimpleNamespace(file_name=f"Show S1 Ep04 [{quality}] [TAMIL].mkv"),
                        chat_id=client.channel_id,
                    ))

                await poster._process_batch(source_files)

                # The File Store trigger must precede all three renamed-file forwards.
                channel_actions = [event for event in client.events if event[0] in {"send", "channel_forward"} and event[1] == client.channel_id]
                self.assertEqual(channel_actions[0][2], "/getlinkauto")
                forwards = [event for event in client.events if event[0] == "channel_forward"]
                self.assertEqual(len(forwards), 3)
                self.assertEqual([event[2] for event in forwards], [(4,), (8,), (12,)])
                # Each source file and each intermediate Rename Bot file are forwarded separately.
                self.assertEqual(len([event for event in client.events if event[0] == "rename_input_forward"]), 3)
                self.assertEqual(len([event for event in client.events if event[0] == "rename_return_forward"]), 3)
                filename_replies = [event for event in client.events if event[0] == "send" and event[1] == client.bot.id and event[2] != "/getlinkauto"]
                self.assertEqual(len(filename_replies), 3)
                self.assertTrue(all(event[3] is not None for event in filename_replies), "Each new filename must reply to the Rename Bot's prompt")
                prompt_ids = {m.id for m in client.histories[client.bot.id] if _message_text_for_test(m).casefold().find("new file name") >= 0}
                self.assertEqual({event[3] for event in filename_replies}, prompt_ids)
                type_messages = [m for m in client.histories[client.bot.id] if _document_button_position_for_test(m)]
                self.assertEqual(len(type_messages), 3)
                self.assertTrue(all(getattr(m, "clicked", None) == (0, 0) for m in type_messages))
                db.close()

        asyncio.run(run_test())

    def test_batch2_can_collect_while_batch1_runs_but_processing_is_serial(self):
        async def run_test():
            client = FakeClient()
            with tempfile.TemporaryDirectory() as directory:
                db = Database(str(Path(directory) / "settings.sqlite3"))
                db.set_setting("anime_channel", str(client.channel_id))
                poster = AnimeAutoPoster(client, db, SimpleNamespace(bot_reply_timeout=1))
                first_started = asyncio.Event()
                release_first = asyncio.Event()
                started = []
                active = 0
                max_active = 0

                async def fake_process(files, *, batch_id=1):
                    nonlocal active, max_active
                    active += 1
                    max_active = max(max_active, active)
                    started.append(batch_id)
                    if batch_id == 1:
                        first_started.set()
                        await release_first.wait()
                    active -= 1

                poster._process_batch = fake_process
                batch1_files = [
                    FakeMessage(i, document=SimpleNamespace(file_name=f"Show S1 Ep4 [{quality}].mkv"), chat_id=client.channel_id)
                    for i, quality in enumerate(("480p", "720p", "1080p"), start=1)
                ]
                for item in batch1_files:
                    await poster.handle_channel_message(item)
                await asyncio.wait_for(first_started.wait(), timeout=1)

                self.assertIn("Batch 2 collection started", await poster.start_batch2(client.channel_id))
                batch2_files = [
                    FakeMessage(i, document=SimpleNamespace(file_name=f"Other S2 Ep8 [{quality}].mkv"), chat_id=client.channel_id)
                    for i, quality in enumerate(("480p", "720p", "1080p"), start=10)
                ]
                for item in batch2_files:
                    await poster.handle_channel_message(item)
                await asyncio.sleep(0.02)
                self.assertEqual(started, [1], "Batch 2 must wait for the shared Rename Bot chat")

                release_first.set()
                tasks = list(poster._tasks)
                if tasks:
                    await asyncio.gather(*tasks)
                self.assertEqual(started, [1, 2])
                self.assertEqual(max_active, 1)
                db.close()

        asyncio.run(run_test())

    def test_channel_trigger_starts_only_after_three_files_without_command(self):
        async def run_test():
            client = FakeClient()
            with tempfile.TemporaryDirectory() as directory:
                db = Database(str(Path(directory) / "settings.sqlite3"))
                db.set_setting("anime_channel", str(client.channel_id))
                poster = AnimeAutoPoster(client, db, SimpleNamespace(bot_reply_timeout=1))
                processed = []

                async def record_batch(files, *, batch_id=1):
                    processed.append((batch_id, [item.id for item in files]))

                poster._run_batch_safely = record_batch
                messages = [
                    FakeMessage(i, document=SimpleNamespace(file_name=f"Show S1 Ep1 [{quality}].mkv"), chat_id=client.channel_id)
                    for i, quality in enumerate(("480p", "720p", "1080p"), start=1)
                ]
                for message in messages[:2]:
                    await poster.handle_channel_message(message)
                await asyncio.sleep(0)
                self.assertEqual(processed, [])
                await poster.handle_channel_message(messages[2])
                await asyncio.sleep(0)
                self.assertEqual(processed, [(1, [1, 2, 3])])
                db.close()

        asyncio.run(run_test())


def _document_button_position_for_test(message):
    from aniflix_userbot.anime_auto_post import _document_button_position
    return _document_button_position(message) is not None


if __name__ == "__main__":
    unittest.main()


def _message_text_for_test(message):
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")
