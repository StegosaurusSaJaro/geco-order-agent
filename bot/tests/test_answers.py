import asyncio
import re
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram.ext import CallbackQueryHandler

from conftest import answer, scalar, with_line_defaults
from geco_bot import main

CAFE = -100001
OTHER_CAFE = -100002
CHAT = 555
OAT = "DRY-OAT-1L"
ALMOND = "DRY-ALM-1L"
STAFF_ID = "40000000-0000-4000-8000-000000000001"


def run(coro):
    return asyncio.run(coro)


def insert_knowledge(db, *, title, topic, answer_text, wordings="", status="approved", audience="buyers", check_again_on="2027-12-31"):
    with db.pool.connection() as conn:
        row = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, approved_by, check_again_on)
            values (%s, %s, %s, %s, %s, 'staff', %s, %s, %s)
            returning id
            """,
            (title, topic, answer_text, wordings, audience, status, STAFF_ID if status == "approved" else None, check_again_on),
        ).fetchone()
    return row["id"]


def test_unknown_fact_asks_staff(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into product_facts (sku, fact, value, confirmed_at) values (%s, %s, %s, now())",
            (OAT, "gluten_free", "unknown"),
        )
    answer(reader, monkeypatch, intent="question", fact_sku=OAT, fact_name="gluten_free", reply="No")

    reply = run(bot.on_text(CAFE, CHAT, "Is oat milk gluten free?"))

    lower = reply.text.lower()
    assert re.search(r"\bno\b", lower) is None
    assert "not gluten free" not in lower
    assert "not gluten-free" not in lower
    assert "team" in lower and "check" in lower
    with db.pool.connection() as conn:
        row = conn.execute(
            "select kind, sku, fact, food_safety from open_questions order by id desc limit 1"
        ).fetchone()
    assert row == {"kind": "product_fact", "sku": OAT, "fact": "gluten_free", "food_safety": True}


def test_unconfirmed_fact_is_not_used(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into product_facts (sku, fact, value, confirmed_at) values (%s, %s, %s, null)",
            (OAT, "gluten_free", "no"),
        )
    assert db.product_fact(OAT, "gluten_free") is None
    answer(reader, monkeypatch, intent="question", fact_sku=OAT, fact_name="gluten_free", reply="No")

    reply = run(bot.on_text(CAFE, CHAT, "Is oat milk gluten free?"))

    lower = reply.text.lower()
    assert re.search(r"\bno\b", lower) is None
    assert "not gluten free" not in lower
    assert "not gluten-free" not in lower
    assert "team" in lower and "check" in lower
    with db.pool.connection() as conn:
        row = conn.execute(
            "select kind, sku, fact, food_safety from open_questions order by id desc limit 1"
        ).fetchone()
    assert row == {"kind": "product_fact", "sku": OAT, "fact": "gluten_free", "food_safety": True}


def test_saved_entry_is_sent_word_for_word(bot, db, reader, monkeypatch):
    saved_answer = "Orders placed before 2pm ship next business day."
    entry_id = insert_knowledge(
        db,
        title="Delivery cutoff",
        topic="delivery",
        answer_text=saved_answer,
        wordings="cutoff time next day delivery",
        status="approved",
    )
    answer(reader, monkeypatch, intent="question", answer_id=entry_id, reply="AI paraphrased reply")

    reply = run(bot.on_text(CAFE, CHAT, "When is the delivery cutoff?"))

    assert reply.text == saved_answer
    assert "AI paraphrased reply" not in reply.text


def test_unapproved_entry_is_not_used(bot, db, reader, monkeypatch):
    unapproved_answer = "UNAPPROVED_SECRET_ANSWER_123"
    entry_id = insert_knowledge(
        db,
        title="Minimum order",
        topic="ordering",
        answer_text=unapproved_answer,
        wordings="minimum order value",
        status="unconfirmed",
    )
    assert db.search_knowledge("minimum order value") == []
    answer(reader, monkeypatch, intent="question", answer_id=entry_id, reply="Let me check with the team.")

    reply = run(bot.on_text(CAFE, CHAT, "What is the minimum order?"))

    assert unapproved_answer not in reply.text


def test_unclear_product_shows_buttons(bot, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="question",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
    )

    reply = run(bot.on_text(CAFE, CHAT, "Is your milk gluten free?"))

    assert reply.reply_markup is not None
    buttons = [btn for row in reply.reply_markup.inline_keyboard for btn in row]
    labels = [btn.text for btn in buttons]
    assert any("Oat Milk 1L" in label for label in labels)
    assert any("Barista Almond Milk 1L" in label for label in labels)
    assert labels[-1] == "None of these"
    assert all("×" not in label and not re.search(r"\b\d+\s*[x×]", label) for label in labels)
    assert "×" not in reply.text
    assert re.search(r"\b\d+\b", reply.text) is None


def test_one_ai_call(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into product_facts (sku, fact, value, confirmed_by, confirmed_at) values (%s, %s, %s, %s, now())",
            (OAT, "gluten_free", "yes", STAFF_ID),
        )
    calls = 0
    output = reader.schema.model_validate(
        {
            "intent": "order",
            "po_number": None,
            "lines": with_line_defaults(
                reader,
                [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}],
            ),
            "fact_sku": OAT,
            "fact_name": "gluten_free",
            "reply": "",
        }
    )

    async def counting_run(_model, _prompt):
        nonlocal calls
        calls += 1
        return output

    monkeypatch.setattr(reader, "run_agent", counting_run)

    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, also is it gluten free?"))

    assert calls == 1
    assert reply.order_id is not None
    qty = scalar(db, "select quantity from order_lines where order_id = %s and sku = %s", reply.order_id, OAT)
    assert qty == Decimal("2.00")
    lower = reply.text.lower()
    assert "gluten" in lower
    assert re.search(r"\bno\b", lower) is None
    assert "team" not in lower


def _tap_fact(bot, data, user_id=CAFE):
    handlers = main.build_app("123:test-token", bot).handlers[0]
    query = SimpleNamespace(
        data=data,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=CHAT, reply_text=AsyncMock(), reply_document=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=user_id), callback_query=query)
    matched = [h for h in handlers if isinstance(h, CallbackQueryHandler) and h.pattern.match(data)]
    for handler in matched:
        run(handler.callback(update, None))
    return matched, query


def test_food_safety_never_sends_ai_reply(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="question",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[],
        reply="No, it is not gluten free.",
    )
    reply_unmatched = run(bot.on_text(CAFE, CHAT, "is milk gluten free?"))
    assert "not gluten free" not in reply_unmatched.text.lower()
    assert "team" in reply_unmatched.text.lower() and "check" in reply_unmatched.text.lower()
    row = scalar(
        db,
        "select jsonb_build_object('kind', kind, 'sku', sku, 'fact', fact, 'food_safety', food_safety)"
        " from open_questions order by id desc limit 1",
    )
    assert row == {"kind": "product_fact", "sku": None, "fact": "gluten_free", "food_safety": True}

    answer(
        reader,
        monkeypatch,
        intent="question",
        answer_id=999999,
        fact_name="gluten_free",
        fact_sku=OAT,
        reply="No, it is not gluten free.",
    )
    reply_refused_id = run(bot.on_text(CAFE, CHAT, "is oat milk gluten free?"))
    assert "not gluten free" not in reply_refused_id.text.lower()
    assert "team" in reply_refused_id.text.lower() and "check" in reply_refused_id.text.lower()

    answer(
        reader,
        monkeypatch,
        intent="order",
        lines=with_line_defaults(reader, [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]),
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
        reply="No, it is not gluten free.",
    )
    reply_order = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, is milk gluten free?"))
    assert "not gluten free" not in reply_order.text.lower()
    assert reply_order.order_id is not None
    assert len(reply_order.follow_ups) == 1
    assert reply_order.follow_ups[0].reply_markup is not None

    answer(
        reader,
        monkeypatch,
        intent="question",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
        reply="No, it is not gluten free.",
    )
    reply_draft = run(bot.on_text(CAFE, CHAT, "is milk gluten free?"))
    assert "not gluten free" not in reply_draft.text.lower()
    assert reply_draft.order_id is not None
    assert len(reply_draft.follow_ups) == 1


def test_fact_button_tap_answers_or_asks_staff(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into product_facts (sku, fact, value, confirmed_by, confirmed_at) values (%s, %s, %s, %s, now())",
            (OAT, "gluten_free", "yes", STAFF_ID),
        )
    answer(
        reader,
        monkeypatch,
        intent="question",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
    )
    run(bot.on_text(CAFE, CHAT, "Is your milk gluten free?"))

    matched, stranger_query = _tap_fact(bot, f"fact:gluten_free:{OAT}", user_id=OTHER_CAFE)
    assert len(matched) == 1
    stranger_query.edit_message_reply_markup.assert_not_awaited()
    stranger_query.message.reply_text.assert_not_awaited()

    matched, oat_query = _tap_fact(bot, f"fact:gluten_free:{OAT}", user_id=CAFE)
    assert len(matched) == 1
    assert oat_query.message.reply_text.await_args.args[0] == "Oat Milk 1L is gluten free."

    _, almond_query = _tap_fact(bot, f"fact:gluten_free:{ALMOND}", user_id=CAFE)
    almond_text = almond_query.message.reply_text.await_args.args[0].lower()
    assert "team" in almond_text and "check" in almond_text
    row_almond = scalar(
        db,
        "select jsonb_build_object('kind', kind, 'sku', sku, 'fact', fact, 'food_safety', food_safety)"
        " from open_questions order by id desc limit 1",
    )
    assert row_almond == {"kind": "product_fact", "sku": ALMOND, "fact": "gluten_free", "food_safety": True}

    _, none_query = _tap_fact(bot, "fact:gluten_free:none", user_id=CAFE)
    none_text = none_query.message.reply_text.await_args.args[0].lower()
    assert "team" in none_text and "check" in none_text
    row_none = scalar(
        db,
        "select jsonb_build_object('kind', kind, 'sku', sku, 'fact', fact, 'food_safety', food_safety)"
        " from open_questions order by id desc limit 1",
    )
    assert row_none == {"kind": "product_fact", "sku": None, "fact": "gluten_free", "food_safety": True}


def test_unclear_product_keeps_price_list_and_draft_reminder(bot, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="price-list",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
        reply="No",
    )
    reply_prices = run(bot.on_text(CAFE, CHAT, "Send price list, also is milk gluten free?"))
    assert "Oat Milk 1L" in reply_prices.text
    assert "$" in reply_prices.text
    assert re.search(r"\bno\b", reply_prices.text.lower()) is None
    assert len(reply_prices.follow_ups) == 1
    assert reply_prices.follow_ups[0].reply_markup is not None

    answer(
        reader,
        monkeypatch,
        intent="order",
        lines=with_line_defaults(reader, [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]),
        reply="Drafted.",
    )
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    answer(
        reader,
        monkeypatch,
        intent="follow-up",
        fact_name="gluten_free",
        fact_sku="NO_MATCH",
        fact_suggestions=[OAT, ALMOND],
        reply="No",
    )
    reply_followup = run(bot.on_text(CAFE, CHAT, "What is in my order, and is milk gluten free?"))
    assert reply_followup.order_id is not None
    assert reply_followup.draft_token is not None
    assert "Tap Confirm" in reply_followup.text
    assert len(reply_followup.follow_ups) == 1
    assert reply_followup.follow_ups[0].reply_markup is not None


def test_search_knowledge_failure_does_not_drop_order(bot, db, reader, monkeypatch):
    def broken_search(_text):
        raise RuntimeError("simulated search_knowledge outage")

    monkeypatch.setattr(db, "search_knowledge", broken_search)
    answer(
        reader,
        monkeypatch,
        intent="order",
        lines=with_line_defaults(reader, [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]),
        reply="Got it.",
    )

    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    assert reply.order_id is not None
    qty = scalar(db, "select quantity from order_lines where order_id = %s and sku = %s", reply.order_id, OAT)
    assert qty == Decimal("2.00")


def test_stale_draft_edit_keeps_resolved_answer(bot, db, reader, monkeypatch):
    saved_answer = "Orders placed before 2pm ship next business day."
    entry_id = insert_knowledge(
        db,
        title="Delivery cutoff",
        topic="delivery",
        answer_text=saved_answer,
        wordings="cutoff time",
        status="approved",
    )
    answer(
        reader,
        monkeypatch,
        intent="order",
        lines=with_line_defaults(reader, [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]),
        reply="Drafted.",
    )
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    monkeypatch.setattr(db, "replace_draft_lines", lambda *_args, **_kwargs: "stale")
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        lines=with_line_defaults(reader, [{"sku": OAT, "quantity": 5, "unit": "CTN12", "raw_text": "5 ctn oat milk"}]),
        answer_id=entry_id,
        reply="AI reply",
    )

    reply = run(bot.on_text(CAFE, CHAT, "make it 5 ctn oat milk, when is cutoff?"))

    assert saved_answer in reply.text
    assert main.STALE_EDIT_NOT_SAVED in reply.text
