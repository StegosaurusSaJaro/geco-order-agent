import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from telegram import Chat, Document, Message, PhotoSize, Update, User, Voice

from conftest import answer, scalar
from geco_bot import main, onboarding
from geco_bot.main import build_app

CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"
AUDIO = b"OggS\x00\x02voice-note"
SPOKEN = "3 ctn oat milk"
STRANGER = 424242


def run(coro):
    return asyncio.run(coro)


def oat_order(reader, monkeypatch, quantity=3):
    answer(reader, monkeypatch, intent="order", reply="Got it.",
           lines=[{"sku": OAT, "quantity": quantity, "unit": "CTN12", "raw_text": SPOKEN}])


def fake_transcript(reader, monkeypatch, text=SPOKEN, fail=False):
    calls = []

    async def fake_run(model, parts):
        calls.append((model, parts))
        if fail:
            raise RuntimeError("transcribe failed")
        return text

    monkeypatch.setattr(reader, "run_transcript", fake_run)
    return calls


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
        self.fetches = 0
        self.downloads = 0

    async def get_file(self):
        self.fetches += 1
        return FakeTgFile(self)


class FakeMessage:
    def __init__(self, text=None, voice=None, chat_id=CHAT):
        self.chat_id = chat_id
        self.message_id = 77
        self.text = text
        self.voice = voice
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        self.replies.append((text, reply_markup))


def handler_for(bot, index):
    return build_app("000000:TEST_TOKEN", bot).handlers[0][index]


def voice_handler(bot):
    app = build_app("000000:TEST_TOKEN", bot)
    return next(h for h in app.handlers[0] if h.callback.__name__ == "voice_handler")


def text_handler(bot):
    return handler_for(bot, 0)


def update_for(msg, user_id=CAFE):
    user = SimpleNamespace(id=user_id, first_name="Ana", last_name=None, username=None)
    return SimpleNamespace(effective_message=msg, effective_user=user)


def send_voice(bot, duration, user_id=CAFE, mime_type="audio/ogg"):
    voice = FakeVoice(duration, mime_type)
    msg = FakeMessage(voice=voice)
    run(voice_handler(bot).callback(update_for(msg, user_id), None))
    return msg, voice


def send_text(bot, text, user_id=CAFE):
    msg = FakeMessage(text=text)
    run(text_handler(bot).callback(update_for(msg, user_id), None))
    return msg


def real_update(**fields):
    user = User(id=42, first_name="Ana", is_bot=False)
    chat = Chat(id=CHAT, type="private")
    message = Message(message_id=10, date=datetime.now(timezone.utc), chat=chat, from_user=user, **fields)
    return Update(update_id=1, message=message)


def routed_to(bot, update):
    app = build_app("000000:TEST_TOKEN", bot)
    for handler in app.handlers[0]:
        if handler.check_update(update):
            return handler.callback.__name__
    return None


def test_real_updates_route_to_their_own_handlers(bot):
    voice = Voice(file_id="v1", file_unique_id="u1", duration=9, mime_type="audio/ogg")
    doc = Document(file_id="d1", file_unique_id="u2", file_name="po.pdf")
    photo = (PhotoSize(file_id="p1", file_unique_id="u3", width=10, height=10),)
    assert routed_to(bot, real_update(voice=voice)) == "voice_handler"
    assert routed_to(bot, real_update(text="hi")) == "text_handler"
    assert routed_to(bot, real_update(document=doc)) == "file_handler"
    assert routed_to(bot, real_update(photo=photo)) == "file_handler"


def test_voice_at_the_cap_is_transcribed_and_answered(bot, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    calls = fake_transcript(reader, monkeypatch)
    msg, voice = send_voice(bot, main.VOICE_MAX_SECONDS)
    assert voice.fetches == 1
    assert len(calls) == 1
    parts = calls[0][1]
    assert any(p.inline_data and p.inline_data.mime_type == "audio/ogg" and p.inline_data.data == AUDIO for p in parts)
    assert msg.replies[0][1] is not None


def test_voice_over_the_cap_is_refused_before_download_and_model(bot, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    calls = fake_transcript(reader, monkeypatch)
    msg, voice = send_voice(bot, main.VOICE_MAX_SECONDS + 1)
    assert msg.replies == [(main.VOICE_TOO_LONG, None)]
    assert voice.fetches == 0 and voice.downloads == 0
    assert calls == []


def test_voice_without_a_length_is_refused_before_download_and_model(bot, reader, monkeypatch):
    calls = fake_transcript(reader, monkeypatch)
    msg, voice = send_voice(bot, None)
    assert msg.replies == [(main.VOICE_TOO_LONG, None)]
    assert voice.fetches == 0 and calls == []


def test_voice_length_as_timedelta_is_read(bot, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    fake_transcript(reader, monkeypatch)
    msg, voice = send_voice(bot, timedelta(seconds=61))
    assert msg.replies == [(main.VOICE_TOO_LONG, None)]
    msg, voice = send_voice(bot, timedelta(seconds=60))
    assert voice.fetches == 1


def test_transcript_reaches_on_text_unchanged_with_the_buyers_ids(bot, reader, monkeypatch):
    fake_transcript(reader, monkeypatch, text="  3 ctn oat milk please  ")
    seen = []

    async def spy(*args, **kwargs):
        seen.append((args, kwargs))
        return main.Reply("ok")

    monkeypatch.setattr(bot, "on_text", spy)
    send_voice(bot, 5)
    args, kwargs = seen[0]
    assert args == (CAFE, CHAT, "3 ctn oat milk please", 77)
    assert kwargs == {"first_name": "Ana", "last_name": None, "username": None}


def test_voice_reply_equals_typing_the_same_words(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    fake_transcript(reader, monkeypatch)
    typed = send_text(bot, SPOKEN)
    spoken, _ = send_voice(bot, 8)
    assert [t for t, _ in spoken.replies][1:] == [t for t, _ in typed.replies][1:]
    typed_markup = typed.replies[0][1].to_dict()
    spoken_markup = spoken.replies[0][1].to_dict()
    assert [b["text"] for r in spoken_markup["inline_keyboard"] for b in r] == [
        b["text"] for r in typed_markup["inline_keyboard"] for b in r
    ]
    assert main.orders.DRAFT_HEADING in spoken.replies[0][0]
    assert scalar(db, "select count(*) from messages where direction = 'in' and body = %s", SPOKEN) == 2


def test_follow_up_questions_come_back_the_same_way(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=[{
        "sku": "NO_MATCH", "quantity": 3, "unit": "CTN12", "raw_text": "trese karton soya",
        "product_words": "soya", "customer_wants": "soya", "question": "did_you_mean",
        "buyer_unit": "carton", "suggestions": ["DRY-SOY-1L"],
    }])
    fake_transcript(reader, monkeypatch, text="trese karton soya")
    typed = send_text(bot, "trese karton soya")
    spoken, _ = send_voice(bot, 8)
    assert len(spoken.replies) == len(typed.replies) > 1
    assert [t for t, _ in spoken.replies] == [t for t, _ in typed.replies]
    assert all((s is None) == (t is None) for (_, s), (_, t) in zip(spoken.replies, typed.replies))


def test_empty_transcript_gets_the_type_it_reply_and_no_order(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    fake_transcript(reader, monkeypatch, text="   ")
    before = scalar(db, "select count(*) from orders")
    msg, _ = send_voice(bot, 5)
    assert msg.replies == [(main.VOICE_NO_TEXT, None)]
    assert scalar(db, "select count(*) from orders") == before


def test_failed_transcribe_gets_the_type_it_reply_and_no_order(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    calls = fake_transcript(reader, monkeypatch, fail=True)
    before = scalar(db, "select count(*) from orders")
    msg, _ = send_voice(bot, 5)
    assert msg.replies == [(main.VOICE_NO_TEXT, None)]
    assert [m for m, _ in calls] == ["primary-model", "fallback-model"]
    assert scalar(db, "select count(*) from orders") == before


def test_group_stranger_voice_gets_the_group_reply_with_no_download_or_model(bot, reader, monkeypatch):
    calls = fake_transcript(reader, monkeypatch)
    voice = FakeVoice(5)
    msg = FakeMessage(voice=voice, chat_id=-5001)
    run(voice_handler(bot).callback(update_for(msg, STRANGER), None))
    assert msg.replies == [(onboarding.GROUP_SIGNUP_REPLY, None)]
    assert voice.fetches == 0 and voice.downloads == 0 and calls == []


def test_private_stranger_voice_is_asked_to_type_with_no_download_or_model(bot, db, reader, monkeypatch):
    calls = fake_transcript(reader, monkeypatch)
    msg, voice = send_voice(bot, 5, user_id=STRANGER)
    assert msg.replies == [(main.VOICE_SIGN_UP_FIRST, None)]
    assert voice.fetches == 0 and voice.downloads == 0 and calls == []
    assert scalar(db, "select count(*) from signups where telegram_user_id = %s", STRANGER) == 0


def test_voice_notes_past_the_flood_limit_get_the_typed_reply_with_no_download_or_model(bot, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    calls = fake_transcript(reader, monkeypatch)
    voices = []
    for _ in range(bot.flood_max_messages + 4):
        msg, voice = send_voice(bot, 5)
        voices.append((msg, voice))
    past = voices[bot.flood_max_messages:]
    assert all(m.replies == [(main.FLAGGED_REPLY, None)] for m, _ in past)
    assert all(v.fetches == 0 and v.downloads == 0 for _, v in past)
    assert len(calls) == bot.flood_max_messages


def test_blank_failed_and_too_long_notes_count_toward_the_flood_limit(bot, reader, monkeypatch):
    calls = fake_transcript(reader, monkeypatch, text="")
    for _ in range(3):
        send_voice(bot, 5)
    for _ in range(3):
        send_voice(bot, main.VOICE_MAX_SECONDS + 1)
    fake_transcript(reader, monkeypatch, fail=True)
    for _ in range(2):
        send_voice(bot, 5)
    msg, voice = send_voice(bot, 5)
    assert msg.replies == [(main.FLAGGED_REPLY, None)]
    assert voice.fetches == 0


def test_voice_and_typed_messages_share_one_flood_count(bot, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    fake_transcript(reader, monkeypatch)
    for number in range(bot.flood_max_messages - 2):
        send_text(bot, f"hello {number}")
    for _ in range(2):
        msg, _ = send_voice(bot, 5)
        assert msg.replies[0][0] != main.FLAGGED_REPLY
    msg, voice = send_voice(bot, 5)
    assert msg.replies == [(main.FLAGGED_REPLY, None)] and voice.fetches == 0


def test_long_transcript_is_cut_to_the_telegram_limit(bot, reader, monkeypatch):
    fake_transcript(reader, monkeypatch, text="a " * 5000)
    seen = []

    async def spy(*args, **kwargs):
        seen.append(args[2])
        return main.Reply("ok")

    monkeypatch.setattr(bot, "on_text", spy)
    send_voice(bot, 5)
    assert len(seen[0]) <= main.TELEGRAM_TEXT_LIMIT == 4096


def test_nul_in_a_transcript_is_stripped(reader, monkeypatch):
    fake_transcript(reader, monkeypatch, text="3 ctn\x00 oat milk")
    assert run(reader.transcribe(AUDIO, "audio/ogg")) == "3 ctn oat milk"
