import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telegram import Chat, Message, Update, User, Voice

from conftest import scalar, with_line_defaults
from geco_bot import learning, main, reader as reader_module
from geco_bot.main import Reply, build_app

CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"
SOY = "DRY-SOY-1L"
AUDIO = b"OggS\x00\x02voice-note"


def run(coro):
    return asyncio.run(coro)


def capture_agent(reader, monkeypatch, **fields):
    calls = []
    if "lines" in fields:
        fields["lines"] = with_line_defaults(reader, fields["lines"])
    output = reader.schema.model_validate({"po_number": None, "lines": [], "reply": "", **fields})

    async def fake_run(model, parts):
        calls.append((model, parts))
        return output

    monkeypatch.setattr(reader, "run_agent", fake_run)
    return calls


def oat_lines(quantity=3):
    return [{"sku": OAT, "quantity": quantity, "unit": "CTN12", "raw_text": f"{quantity} karton oat milk"}]


def send_voice(bot, duration_seconds, caption=None, audio=AUDIO):
    return run(
        bot.on_file(CAFE, CHAT, "voice", caption, None, "audio/ogg", audio, duration_seconds=duration_seconds)
    )


def test_voice_note_passes_audio_to_model_and_builds_voice_draft(bot, db, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = send_voice(bot, 12)
    assert reply.order_id is not None
    assert reply.draft_token is not None
    assert len(calls) == 1
    parts = calls[0][1]
    assert any(p.inline_data and p.inline_data.mime_type == "audio/ogg" and p.inline_data.data == AUDIO for p in parts)
    assert any(p.text and reader_module.VOICE_NOTE_PROMPT in p.text for p in parts)
    assert scalar(db, "select source::text from orders where id = %s", reply.order_id) == "voice"
    assert scalar(db, "select count(*) from messages where kind = 'voice' and file_mime = 'audio/ogg'") == 1


def test_voice_draft_reads_back_the_heard_order_before_confirm(bot, db, reader, monkeypatch):
    capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = send_voice(bot, 12)
    assert main.VOICE_DRAFT_HEADING in reply.text
    assert "Oat" in reply.text
    assert "Total:" in reply.text
    assert scalar(db, "select status::text from orders where id = %s", reply.order_id) == "draft"
    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", reply.order_id, reply.draft_token))
    assert confirmed.text.startswith(f"Order {reply.order_id[:8]} confirmed")
    assert scalar(db, "select status::text from orders where id = %s", reply.order_id) == "confirmed"


def soya_question(reader, monkeypatch, quantity=13):
    capture_agent(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{
            "sku": "NO_MATCH", "quantity": quantity, "unit": "CTN12", "raw_text": "trese karton soya",
            "product_words": "soya", "customer_wants": "soya", "question": "did_you_mean",
            "buyer_unit": "carton", "suggestions": [SOY],
        }],
    )


def tap_word(bot, db, order="desc"):
    log_id = scalar(db, f"select id from word_log order by id {order} limit 1")
    return run(bot.on_button(CAFE, CHAT, learning.WORD_CALLBACK, str(log_id), SOY))


def tap_last_word(bot, db):
    return tap_word(bot, db)


def test_word_tap_after_voice_note_reads_back_with_voice_heading(bot, db, reader, monkeypatch):
    soya_question(reader, monkeypatch)
    send_voice(bot, 10)
    tap = tap_last_word(bot, db)
    assert tap.order_id is not None
    assert main.VOICE_DRAFT_HEADING in tap.text


def test_tap_on_typed_question_uses_voice_heading_when_voice_amount_is_used(bot, db, reader, monkeypatch):
    soya_question(reader, monkeypatch, quantity=13)
    run(bot.on_text(CAFE, CHAT, "trese karton soya"))
    soya_question(reader, monkeypatch, quantity=30)
    send_voice(bot, 10)
    tap = tap_word(bot, db, order="asc")
    assert scalar(db, "select quantity from order_lines where order_id = %s", tap.order_id) == 30
    assert main.VOICE_DRAFT_HEADING in tap.text


def test_word_tap_after_text_keeps_plain_heading(bot, db, reader, monkeypatch):
    soya_question(reader, monkeypatch)
    run(bot.on_text(CAFE, CHAT, "trese karton soya"))
    tap = tap_last_word(bot, db)
    assert tap.order_id is not None
    assert main.VOICE_DRAFT_HEADING not in tap.text


def test_text_draft_keeps_plain_heading(bot, reader, monkeypatch):
    capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    assert main.VOICE_DRAFT_HEADING not in reply.text


def test_voice_caption_is_sent_as_the_message(bot, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    send_voice(bot, 12, caption="para sa kusina")
    texts = [p.text for p in calls[0][1] if p.text]
    assert any("para sa kusina" in t for t in texts)


def test_voice_note_at_the_cap_is_read(bot, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = send_voice(bot, main.VOICE_MAX_SECONDS)
    assert reply.order_id is not None
    assert len(calls) == 1


def test_voice_note_over_the_cap_is_refused_without_calling_the_model(bot, db, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = send_voice(bot, main.VOICE_MAX_SECONDS + 1)
    assert reply.text == main.VOICE_TOO_LONG
    assert reply.order_id is None
    assert calls == []
    assert scalar(db, "select count(*) from orders where source = 'voice'") == 0
    assert scalar(db, "select count(*) from messages where direction = 'out' and body = %s", main.VOICE_TOO_LONG) == 1


def test_voice_note_without_a_length_is_refused(bot, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = send_voice(bot, None)
    assert reply.text == main.VOICE_TOO_LONG
    assert calls == []


def test_voice_note_is_rate_limited_like_other_files(bot, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="chit-chat", reply="Hi")
    bot.flood_max_messages = 1
    send_voice(bot, 5)
    reply = send_voice(bot, 5)
    assert reply.text == main.FLAGGED_REPLY
    assert len(calls) == 1


def test_unknown_sender_voice_note_is_not_read(bot, reader, monkeypatch):
    calls = capture_agent(reader, monkeypatch, intent="order", lines=oat_lines(), reply="Got it.")
    reply = run(bot.on_file(999999, CHAT, "voice", None, None, "audio/ogg", AUDIO, duration_seconds=5))
    assert reply.order_id is None
    assert calls == []


def test_reader_returns_nothing_when_every_model_fails(reader, monkeypatch):
    async def broken(model, parts):
        raise RuntimeError("audio not supported")

    monkeypatch.setattr(reader, "run_agent", broken)
    assert run(reader.read("", [], file_bytes=AUDIO, file_mime="audio/ogg")) is None


class FakeOrderBot:
    def __init__(self):
        self.file_calls = []

    def db_customer(self, _user_id):
        return object()

    async def on_file(self, *args, **kwargs):
        self.file_calls.append((args, kwargs))
        return Reply("Draft order", order_id="ord-1", draft_token="tok")


class FakeTgFile:
    def __init__(self, voice):
        self.voice = voice

    async def download_as_bytearray(self):
        self.voice.downloads += 1
        return bytearray(AUDIO)


class FakeVoice:
    def __init__(self, duration, mime_type="audio/ogg"):
        self.duration = duration
        self.mime_type = mime_type
        self.downloads = 0
        self.fetches = 0

    async def get_file(self):
        self.fetches += 1
        return FakeTgFile(self)


class FakeMessage:
    def __init__(self, voice):
        self.chat_id = CHAT
        self.message_id = 77
        self.caption = None
        self.document = None
        self.photo = None
        self.voice = voice
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        self.replies.append((text, reply_markup))


def file_handler_for(fake_bot):
    fake_bot.db = SimpleNamespace(customer_by_telegram_id=fake_bot.db_customer)
    return build_app("000000:TEST_TOKEN", fake_bot).handlers[0][-1]


def test_voice_filter_routes_a_voice_note_to_the_file_handler():
    handler = file_handler_for(FakeOrderBot())
    user = User(id=42, first_name="Ana", is_bot=False)
    chat = Chat(id=CHAT, type="private")
    voice = Voice(file_id="v1", file_unique_id="u1", duration=9, mime_type="audio/ogg")
    update = Update(
        update_id=1,
        message=Message(message_id=10, date=datetime.now(timezone.utc), chat=chat, from_user=user, voice=voice),
    )
    assert handler.check_update(update)


def test_voice_handler_passes_kind_mime_and_length():
    fake_bot = FakeOrderBot()
    handler = file_handler_for(fake_bot)
    msg = FakeMessage(FakeVoice(9))
    update = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(id=42))
    run(handler.callback(update, None))
    args, kwargs = fake_bot.file_calls[0]
    assert args[2] == "voice"
    assert args[5] == "audio/ogg"
    assert args[6] == AUDIO
    assert kwargs["duration_seconds"] == 9
    assert msg.replies[0][1] is not None


def test_voice_handler_reads_a_timedelta_length():
    fake_bot = FakeOrderBot()
    handler = file_handler_for(fake_bot)
    msg = FakeMessage(FakeVoice(timedelta(seconds=75), mime_type=None))
    update = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(id=42))
    run(handler.callback(update, None))
    args, kwargs = fake_bot.file_calls[0]
    assert args[5] == "audio/ogg"
    assert kwargs["duration_seconds"] == 75


def test_voice_handler_skips_download_when_over_the_cap():
    fake_bot = FakeOrderBot()
    handler = file_handler_for(fake_bot)
    voice = FakeVoice(main.VOICE_MAX_SECONDS + 1)
    msg = FakeMessage(voice)
    update = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(id=42))
    run(handler.callback(update, None))
    args, kwargs = fake_bot.file_calls[0]
    assert voice.fetches == 0
    assert voice.downloads == 0
    assert args[6] == b""
    assert kwargs["duration_seconds"] == main.VOICE_MAX_SECONDS + 1
