import asyncio
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from conftest import answer, scalar
from geco_bot import answers, main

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
    expected = "I don't have that information right now. Please contact your account team for this one."

    bot_inside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    inside = run(bot_inside.on_text(CAFE, CHAT, "What is your return policy?"))
    assert inside.text == expected

    bot_outside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 19, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    outside = run(bot_outside.on_text(CAFE, CHAT, "What is your delivery schedule?"))
    assert outside.text == expected

    bot_weekend = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 12, 19, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    weekend = run(bot_weekend.on_text(CAFE, CHAT, "Are you open Sundays?"))
    assert weekend.text == expected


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


def test_staff_answer_claimed_once_without_sending(bot, db, reader, monkeypatch):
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
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True
    assert scalar(db, "select count(*) from messages where conversation_id = %s and direction = 'out'", conv_id) == 0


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


def test_poll_loop_claims_due_answer(bot, db, monkeypatch):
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

    assert sent_calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_reply_at_business_hour_edges(db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ignored")
    expected = "I don't have that information right now. Please contact your account team for this one."

    bot_open = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    at_open = run(bot_open.on_text(CAFE, CHAT, "What is your return policy?"))
    assert at_open.text == expected

    bot_close = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 17, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    at_close = run(bot_close.on_text(CAFE, CHAT, "What is your delivery schedule?"))
    assert at_close.text == expected


def test_no_late_unknown_policy_reply_same_in_and_out_of_hours(db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ignored")
    expected = "I don't have that information right now. Please contact your account team for this one."

    bot_inside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    inside = run(bot_inside.on_text(CAFE, CHAT, "What is your return policy?"))
    assert inside.text == expected
    assert scalar(db, "select count(*) from open_questions where kind = 'policy'") == 1

    bot_outside = main.OrderBot(
        db,
        reader,
        now_fn=lambda: datetime(2026, 12, 14, 19, 0, tzinfo=ZoneInfo("Asia/Manila")),
    )
    outside = run(bot_outside.on_text(CAFE, CHAT, "What is your return policy?"))
    assert outside.text == expected
    assert scalar(db, "select count(*) from open_questions where kind = 'policy'") == 1


def test_no_late_unknown_product_fact_typed_and_none_button(bot, db, reader, monkeypatch):
    expected = "I don't have that information right now. Please contact your account team for this one."

    answer(reader, monkeypatch, intent="question", fact_name="gluten_free", fact_sku=OAT)
    typed_reply = run(bot.on_text(CAFE, CHAT, "Is Oat Milk 1L gluten free?"))
    assert typed_reply.text == expected
    assert (
        scalar(
            db,
            "select count(*) from open_questions where kind = 'product_fact' and sku = %s and fact = 'gluten_free'",
            OAT,
        )
        == 1
    )

    answer(
        reader,
        monkeypatch,
        intent="question",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT],
    )
    run(bot.on_text(CAFE, CHAT, "Is milk gluten free?"))
    none_reply = run(bot.on_button(CAFE, CHAT, "fact", "gluten_free", "none"))
    assert none_reply.text == expected
    assert (
        scalar(
            db,
            "select count(*) from open_questions where kind = 'product_fact' and sku is null and fact = 'gluten_free'",
        )
        == 1
    )


def test_no_late_policy_answer_curates_without_sending(bot, db):
    conv_id, qid = insert_answered_question(db, "When is cutoff?", "Orders before 4:00 PM ship next day.")
    app = SimpleNamespace(bot=FakeBot(), bot_data={})

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Order cutoff time"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    async def run_and_wait():
        handled = await main.process_answers(app, db, ai_fn=fake_ai)
        pending = list(app.bot_data.get("pending_curations", ()))
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        return handled

    handled = run(run_and_wait())

    assert handled == 1
    assert app.bot.send_calls == 0
    assert app.bot.calls == []
    assert scalar(db, "select count(*) from messages where conversation_id = %s and direction = 'out'", conv_id) == 0
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"


def test_no_late_product_fact_answer_stays_unconfirmed_without_sending(bot, db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    qid = db.open_question(conv_id, "", "product_fact", sku=OAT, fact="gluten_free", food_safety=True)
    with db.pool.connection() as conn:
        conn.execute(
            "update open_questions set answer = 'no', answered_at = now(), answer_sent_at = null where id = %s",
            (qid,),
        )
    app = SimpleNamespace(bot=FakeBot(), bot_data={})

    handled = run(main.process_answers(app, db))

    assert handled == 1
    assert app.bot.send_calls == 0
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True
    assert db.product_fact(OAT, "gluten_free") is None
    assert (
        scalar(
            db,
            "select count(*) from product_facts where sku = %s and fact = 'gluten_free' and confirmed_at is not null",
            OAT,
        )
        == 0
    )


def test_reader_prompt_holds_the_wide_question_and_off_topic_lines(reader):
    wide_question = "- question: the sender asks anything a customer may ask this wholesaler:"
    wide_off_topic = "When unsure between question and off-topic, choose question."
    assert wide_question in reader.instruction
    assert wide_off_topic in reader.instruction
    assert "opening hours, this bot, or reaching a person on our team." in reader.instruction
    assert "opening hours or this bot." not in reader.instruction
    assert "- question: the sender asks about a product, its price or whether it is in stock." not in reader.instruction
    assert "- off-topic: a genuine request unrelated to ordering from this wholesaler." not in reader.instruction


def test_service_question_with_no_saved_answer_opens_a_staff_question(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="Our office is downtown.")
    reply = run(bot.on_text(CAFE, CHAT, "where is your office?"))
    assert reply.text == answers.UNKNOWN_REPLY
    assert scalar(db, "select count(*) from open_questions where kind = 'policy'") == 1


def test_off_topic_opens_no_staff_question(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="off-topic", reply="I can only help with orders and products.")
    reply = run(bot.on_text(CAFE, CHAT, "what is the weather in Manila?"))
    assert reply.text == "I can only help with orders and products."
    assert scalar(db, "select count(*) from open_questions") == 0


def test_file_with_no_caption_read_as_a_question_gives_staff_a_labelled_question(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="ok")
    run(bot.on_file(CAFE, CHAT, "photo", None, None, "image/jpeg", b"\xff\xd8\xff"))
    with db.pool.connection() as conn:
        rows = conn.execute("select question from open_questions").fetchall()
    assert [r["question"] for r in rows] == ["(Photo or file sent with no message)"]
