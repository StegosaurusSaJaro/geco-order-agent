import asyncio
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
from telegram.error import TimedOut

from conftest import answer, scalar
from geco_bot import main

CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self, fail_times: int = 0):
        self.calls = []
        self.send_calls = 0
        self.fail_times = fail_times

    async def send_message(self, chat_id, text, **kwargs):
        self.send_calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("telegram error")
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})


def fake_app(fail_times: int = 0):
    return SimpleNamespace(bot=FakeBot(fail_times=fail_times))


class TimeoutBot:
    def __init__(self, cause: Exception, delivered: bool):
        self.calls = []
        self.send_calls = 0
        self.cause = cause
        self.delivered = delivered
        self.timeouts_left = 1

    async def send_message(self, chat_id, text, **kwargs):
        self.send_calls += 1
        if self.timeouts_left > 0:
            self.timeouts_left -= 1
            if self.delivered:
                self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
            raise TimedOut() from self.cause
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})


def timeout_app(cause: Exception, delivered: bool):
    return SimpleNamespace(bot=TimeoutBot(cause, delivered))


def insert_answered_question(db, question_text, answer_text, user_id=CAFE, chat_id=CHAT):
    customer = db.customer_by_telegram_id(user_id)
    conv_id = db.conversation_id(customer.id, chat_id)
    qid = db.open_question(conv_id, question_text, "policy", food_safety=False)
    if answer_text is not None:
        with db.pool.connection() as conn:
            conn.execute(
                "update open_questions set answer = %s, answered_at = now(), answer_sent_at = null where id = %s",
                (answer_text, qid),
            )
    return conv_id, qid


def test_unanswered_question_opens_one_row(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="We ship in 2 days.")

    reply1 = run(bot.on_text(CAFE, CHAT, "What is your return policy?"))

    assert "We ship in 2 days." not in reply1.text
    assert "team" in reply1.text.lower()
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select kind, food_safety, question, answer from open_questions"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0] == {
        "kind": "policy",
        "food_safety": False,
        "question": "What is your return policy?",
        "answer": None,
    }

    reply2 = run(bot.on_text(CAFE, CHAT, "What is your return policy?"))
    assert "We ship in 2 days." not in reply2.text
    assert scalar(db, "select count(*) from open_questions") == 1


def test_reply_says_when_team_is_back(db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ignored")

    bot_inside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    inside = run(bot_inside.on_text(CAFE, CHAT, "What is your return policy?"))
    assert "soon" in inside.text.lower()

    bot_outside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 19, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    outside = run(bot_outside.on_text(CAFE, CHAT, "What is your delivery schedule?"))
    assert "soon" not in outside.text.lower()
    assert "tomorrow" in outside.text.lower()
    assert "08:00" in outside.text or "8:00" in outside.text

    bot_weekend = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 12, 19, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    weekend = run(bot_weekend.on_text(CAFE, CHAT, "Are you open Sundays?"))
    assert "soon" not in weekend.text.lower()
    assert "monday" in weekend.text.lower()


def test_order_still_drafted_beside_question(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="question",
        lines=[{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}],
        reply="I will check.",
    )

    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, also what is your return policy?"))

    assert reply.order_id is not None
    assert scalar(db, "select quantity from order_lines where order_id = %s and sku = %s", reply.order_id, OAT) == Decimal("2.00")
    assert scalar(db, "select count(*) from open_questions where kind = 'policy'") == 1
    assert "team" in reply.text.lower()

    answer(reader, monkeypatch, intent="chit-chat", reply="You are welcome.")
    next_reply = run(bot.on_text(CAFE, CHAT, "Thanks"))
    assert next_reply.text is not None


def test_staff_answer_sent_word_for_word_once(bot, db, reader, monkeypatch):
    conv_id, qid = insert_answered_question(
        db,
        "What is your return policy?",
        "Returns are accepted within 7 days.",
    )
    app = fake_app()

    first = run(main.process_answers(app, db))
    second = run(main.process_answers(app, db))

    assert first == 1
    assert second == 0
    assert len(app.bot.calls) == 1
    assert app.bot.calls[0]["chat_id"] == CHAT
    assert "Returns are accepted within 7 days." in app.bot.calls[0]["text"]
    assert app.bot.calls[0]["text"] != "Returns are accepted within 7 days."
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True
    assert (
        scalar(
            db,
            "select count(*) from messages where conversation_id = %s and direction = 'out' and author = 'bot' and body = %s",
            conv_id,
            app.bot.calls[0]["text"],
        )
        == 1
    )


def test_failed_send_retried_once_never_twice(bot, db, reader, monkeypatch):
    _, qid1 = insert_answered_question(db, "Question 1?", "Answer 1.")
    app1 = fake_app(fail_times=1)

    first = run(main.process_answers(app1, db))
    assert first == 0
    assert app1.bot.calls == []
    assert scalar(db, "select answer_sent_at from open_questions where id = %s", qid1) is None

    second = run(main.process_answers(app1, db))
    assert second == 1
    assert len(app1.bot.calls) == 1
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid1) is True

    third = run(main.process_answers(app1, db))
    assert third == 0
    assert len(app1.bot.calls) == 1

    _, qid2 = insert_answered_question(db, "Question 2?", "Answer 2.")
    app2 = fake_app(fail_times=5)

    r1 = run(main.process_answers(app2, db))
    assert r1 == 0
    assert scalar(db, "select answer_sent_at from open_questions where id = %s", qid2) is None

    r2 = run(main.process_answers(app2, db))
    assert r2 == 0
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid2) is True

    calls_before_r3 = app2.bot.send_calls
    r3 = run(main.process_answers(app2, db))
    assert r3 == 0
    assert app2.bot.send_calls == calls_before_r3


def test_answer_timeout_after_delivery_not_resent(bot, db, reader, monkeypatch):
    _, qid = insert_answered_question(db, "Question 1?", "Answer 1.")
    app = timeout_app(httpx.ReadTimeout("read timed out"), delivered=True)

    run(main.process_answers(app, db))
    run(main.process_answers(app, db))

    assert len(app.bot.calls) == 1
    assert app.bot.send_calls == 1
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_answer_pool_timeout_still_retried_once(bot, db, reader, monkeypatch):
    _, qid = insert_answered_question(db, "Question 1?", "Answer 1.")
    app = timeout_app(httpx.PoolTimeout("pool timed out"), delivered=False)

    assert run(main.process_answers(app, db)) == 0
    assert scalar(db, "select answer_sent_at from open_questions where id = %s", qid) is None

    assert run(main.process_answers(app, db)) == 1
    assert len(app.bot.calls) == 1


def test_unanswered_row_not_sent(bot, db, reader, monkeypatch):
    _, qid = insert_answered_question(db, "Still open?", None)
    app = fake_app()

    sent = run(main.process_answers(app, db))

    assert sent == 0
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at from open_questions where id = %s", qid) is None


def test_fact_taps_open_separate_rows_per_sku(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)

    first = db.open_question(conv_id, "", "product_fact", sku="DRY-ALM-1L", fact="gluten_free", food_safety=True)
    second = db.open_question(conv_id, "", "product_fact", sku=None, fact="gluten_free", food_safety=True)
    repeat = db.open_question(conv_id, "", "product_fact", sku="DRY-ALM-1L", fact="gluten_free", food_safety=True)

    assert first != second
    assert repeat == first
    assert scalar(db, "select count(*) from open_questions where conversation_id = %s", conv_id) == 2


def test_file_caption_questions_open_separate_rows(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ok")

    run(bot.on_file(CAFE, CHAT, "photo", "Do you deliver on Sunday?", None, "image/jpeg", b"\xff\xd8\xff"))
    run(bot.on_file(CAFE, CHAT, "photo", "What is your return policy?", None, "image/jpeg", b"\xff\xd8\xff"))

    with db.pool.connection() as conn:
        rows = conn.execute("select question from open_questions order by id").fetchall()
    assert [r["question"] for r in rows] == ["Do you deliver on Sunday?", "What is your return policy?"]


def test_save_message_failure_after_send_sends_once(bot, db, monkeypatch):
    _, qid = insert_answered_question(db, "Question?", "Answer.")
    original = db.save_message
    state = {"calls": 0}

    def flaky(*args, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("db blip")
        return original(*args, **kwargs)

    monkeypatch.setattr(db, "save_message", flaky)
    app = fake_app()

    first = run(main.process_answers(app, db))
    second = run(main.process_answers(app, db))

    assert first == 1
    assert second == 0
    assert len(app.bot.calls) == 1
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_fact_answer_names_product(bot, db, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    q_sku = db.open_question(conv_id, "", "product_fact", sku=OAT, fact="gluten_free", food_safety=True)
    q_no_sku = db.open_question(conv_id, "", "product_fact", sku=None, fact="gluten_free", food_safety=True)
    with db.pool.connection() as conn:
        conn.execute("update open_questions set answer = 'no', answered_at = now() where id = %s", (q_sku,))
        conn.execute("update open_questions set answer = 'maybe', answered_at = now() where id = %s", (q_no_sku,))

    app = fake_app()
    sent = run(main.process_answers(app, db))

    assert sent == 2
    oat_name = next(p["name"] for p in db.catalog() if p["sku"] == OAT)
    assert app.bot.calls[0]["text"] == f"About {oat_name}, gluten free:\nno"
    assert app.bot.calls[1]["text"] == "Here is the answer to your question:\nmaybe"

    q_missing = db.open_question(conv_id, "", "product_fact", sku=OAT, fact="halal", food_safety=True)
    with db.pool.connection() as conn:
        conn.execute("update open_questions set answer = 'yes', answered_at = now() where id = %s", (q_missing,))
    monkeypatch.setattr(db, "catalog", lambda: [])
    app2 = fake_app()
    assert run(main.process_answers(app2, db)) == 1
    assert app2.bot.calls[0]["text"] == "Here is the answer to your question:\nyes"


def test_catalog_failure_retries_fact_answer_once(bot, db, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    qid = db.open_question(conv_id, "", "product_fact", sku=OAT, fact="gluten_free", food_safety=True)
    with db.pool.connection() as conn:
        conn.execute("update open_questions set answer = 'no', answered_at = now() where id = %s", (qid,))

    original = db.catalog
    state = {"calls": 0}

    def flaky():
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("catalog blip")
        return original()

    monkeypatch.setattr(db, "catalog", flaky)
    app = fake_app()

    first = run(main.process_answers(app, db))
    second = run(main.process_answers(app, db))
    third = run(main.process_answers(app, db))

    assert first == 0
    assert second == 1
    assert third == 0
    assert len(app.bot.calls) == 1
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_poll_loop_sends_due_answer(bot, db, monkeypatch):
    _, qid = insert_answered_question(db, "When do you deliver?", "Mon-Sat.")
    app = main.build_app("123:TEST", bot, poll_seconds=0.01)
    sent_calls = []

    async def fake_send(_self, chat_id, text, **kwargs):
        sent_calls.append({"chat_id": chat_id, "text": text, **kwargs})

    async def stop_sleep(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(type(app.bot), "send_message", fake_send)
    monkeypatch.setattr(main.asyncio, "sleep", stop_sleep)

    async def drive_one_pass():
        await app.post_init(app)
        try:
            await app.bot_data["receipt_task"]
        except asyncio.CancelledError:
            pass

    run(drive_one_pass())

    assert len(sent_calls) == 1
    assert sent_calls[0]["chat_id"] == CHAT
    assert "Mon-Sat." in sent_calls[0]["text"]
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_reply_at_business_hour_edges(db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ignored")

    bot_open = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    at_open = run(bot_open.on_text(CAFE, CHAT, "What is your return policy?"))
    assert "soon" in at_open.text.lower()

    bot_close = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 17, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    at_close = run(bot_close.on_text(CAFE, CHAT, "What is your delivery schedule?"))
    assert "soon" not in at_close.text.lower()
    assert "tomorrow" in at_close.text.lower()
