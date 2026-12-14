import asyncio
import re
from decimal import Decimal

from conftest import answer, scalar, with_line_defaults

CAFE = -100001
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
