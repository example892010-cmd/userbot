import sys
import types
import unittest
from enum import Enum

from aniflix_userbot.links import extract_urls, parse_telegram_target, replace_url_in_text


class EntityType(Enum):
    TEXT_LINK = "text_link"
    URL = "url"
    BOLD = "bold"


class DummyEntity:
    def __init__(self, type, offset, length, url=None, user=None, language=None, custom_emoji_id=None):
        self.type = type
        self.offset = offset
        self.length = length
        self.url = url
        self.user = user
        self.language = language
        self.custom_emoji_id = custom_emoji_id


def install_fake_pyrogram_types():
    pyrogram_module = types.ModuleType("pyrogram")
    types_module = types.ModuleType("pyrogram.types")
    types_module.MessageEntity = DummyEntity
    pyrogram_module.types = types_module
    sys.modules.setdefault("pyrogram", pyrogram_module)
    sys.modules["pyrogram.types"] = types_module


class DummyMessage:
    def __init__(self, text="", entities=None, caption=None, caption_entities=None):
        self.text = text
        self.entities = entities or []
        self.caption = caption
        self.caption_entities = caption_entities or []


class LinkTests(unittest.TestCase):
    def test_extracts_plain_and_embedded_links(self):
        msg = DummyMessage(
            text="Get files here and https://example.com/a",
            entities=[DummyEntity(EntityType.TEXT_LINK, 0, 15, url="https://hidden.example/x")],
        )
        self.assertEqual(
            extract_urls(msg),
            ["https://hidden.example/x", "https://example.com/a"],
        )

    def test_extracts_inline_button_url(self):
        button = types.SimpleNamespace(url="https://button.example/result", text="Open result")
        msg = DummyMessage(text="Done")
        msg.reply_markup = types.SimpleNamespace(inline_keyboard=[[button]])
        self.assertEqual(extract_urls(msg), ["https://button.example/result"])

    def test_parse_bot_start_link(self):
        target = parse_telegram_target("https://t.me/SomeBot?start=abc_123")
        self.assertEqual(target.kind, "bot_start")
        self.assertEqual(target.username, "SomeBot")
        self.assertEqual(target.payload, "abc_123")

    def test_parse_public_message_link(self):
        target = parse_telegram_target("https://t.me/mychannel/987")
        self.assertEqual(target.kind, "message")
        self.assertEqual(target.username, "mychannel")
        self.assertEqual(target.message_id, 987)

    def test_parse_private_channel_message_link(self):
        target = parse_telegram_target("https://t.me/c/123456/88")
        self.assertEqual(target.kind, "message")
        self.assertEqual(target.chat_id, -100123456)
        self.assertEqual(target.message_id, 88)

    def test_extract_bare_tme_link(self):
        msg = DummyMessage(text="Open t.me/SomeBot?start=abc")
        self.assertEqual(extract_urls(msg), ["https://t.me/SomeBot?start=abc"])

    def test_parse_invite_link(self):
        target = parse_telegram_target("https://t.me/+inviteHash")
        self.assertEqual(target.kind, "invite")
        self.assertEqual(target.invite_hash, "inviteHash")

    def test_replace_hidden_url_without_changing_visible_text(self):
        install_fake_pyrogram_types()
        old_url = "https://old.example/abc"
        new_url = "https://new.example/xyz"
        visible = "Download files"
        entity = DummyEntity(EntityType.TEXT_LINK, 0, len(visible), url=old_url)
        updated_text, updated_entities = replace_url_in_text(visible, [entity], old_url, new_url)
        self.assertEqual(updated_text, visible)
        self.assertEqual(updated_entities[0].url, new_url)
        self.assertEqual(updated_entities[0].length, len(visible))

    def test_replace_visible_url_even_when_it_is_a_text_link(self):
        install_fake_pyrogram_types()
        old_url = "https://vplink.in/oLpew42a37"
        new_url = "https://vplink.in/oLpew"
        entity = DummyEntity(EntityType.TEXT_LINK, 0, len(old_url), url=old_url)
        updated_text, updated_entities = replace_url_in_text(old_url, [entity], old_url, new_url)
        self.assertEqual(updated_text, new_url)
        self.assertEqual(updated_entities[0].url, new_url)
        self.assertEqual(updated_entities[0].length, len(new_url))

    def test_replace_plain_url_and_adjust_entity_offsets(self):
        install_fake_pyrogram_types()
        old_url = "https://old.example/x"
        new_url = "https://short.example/longer"
        text = f"Download: {old_url} done"
        tail_offset = len(f"Download: {old_url}".encode("utf-16-le")) // 2
        bold = DummyEntity(EntityType.BOLD, tail_offset + 1, 4)
        updated_text, updated_entities = replace_url_in_text(text, [bold], old_url, new_url)
        self.assertIn(new_url, updated_text)
        delta = (len(new_url) - len(old_url))
        self.assertEqual(updated_entities[0].offset, bold.offset + delta)


if __name__ == "__main__":
    unittest.main()
