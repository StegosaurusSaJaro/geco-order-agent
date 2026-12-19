import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import re
import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from conftest import scalar
from geco_bot import curator, main
from geco_bot.reader import Reader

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
    return SimpleNamespace(bot=FakeBot(fail_times=fail_times), bot_data={})


async def _process_and_wait(app, db, **kwargs):
    sent = await main.process_answers(app, db, **kwargs)
    pending = list(app.bot_data.get("pending_curations", ()))
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return sent


def insert_answered_question(db, question_text, answer_text, user_id=CAFE, chat_id=CHAT, food_safety=False):
    customer = db.customer_by_telegram_id(user_id)
    conv_id = db.conversation_id(customer.id, chat_id)
    qid = db.open_question(conv_id, question_text, "policy", food_safety=food_safety)
    if answer_text is not None:
        with db.pool.connection() as conn:
            conn.execute(
                "update open_questions set answer = %s, answered_at = now(), answer_sent_at = null where id = %s",
                (answer_text, qid),
            )
    return conv_id, qid


def test_price_answer_not_saved(db):
    assert curator.screen_answer("Delivery fee is ₱150.") is not None
    assert curator.screen_answer("Get 10% off on orders.") is not None
    assert curator.screen_answer("Only 20 left in stock.") is not None
    assert curator.screen_answer("Orders before 4:00 PM ship next day.") is None

    _, qid_price = insert_answered_question(db, "How much is delivery?", "Delivery fee is ₱150.")
    _, qid_ok = insert_answered_question(db, "When is cutoff?", "Orders before 4:00 PM ship next day.")
    calls = 0

    async def fake_ai(prompt: str, model: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "topic": "delivery",
            "wordings": ["Order cutoff time"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    app = fake_app()
    sent = run(_process_and_wait(app, db, ai_fn=fake_ai))
    sent += run(_process_and_wait(app, db, ai_fn=fake_ai))

    assert sent == 2
    assert calls == 1
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid_price}") == 0
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid_ok}") == 1


def test_saved_text_equals_staff_answer(db):
    staff_answer = "We deliver  Monday to Saturday.\n\t9am to 5pm 🚚 — café & Niño."
    _, qid = insert_answered_question(db, "When do you deliver?", staff_answer)

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery schedule", "When do you deliver?"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
            "answer": "Deliveries run Mon-Sat.",
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    with db.pool.connection() as conn:
        row = conn.execute(
            "select topic, answer, wordings, audience, source, status, check_again_on, approved_by"
            " from knowledge_entries where source = %s",
            (f"staff_answer:{qid}",),
        ).fetchone()
    expected_check_again = datetime.now(ZoneInfo(curator.TIMEZONE)).date() + timedelta(days=curator.CHECK_AGAIN_DAYS)
    assert row is not None
    assert row["answer"] == staff_answer
    assert row["topic"] == "delivery"
    assert row["audience"] == "buyers"
    assert row["status"] == "unconfirmed"
    assert row["approved_by"] is None
    assert row["check_again_on"] == expected_check_again
    assert set(row["wordings"].splitlines()) == {"Delivery schedule", "When do you deliver?"}


def test_product_fact_question_not_curated(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    qid = db.open_question(conv_id, "", "product_fact", sku=OAT, fact="gluten_free", food_safety=True)
    with db.pool.connection() as conn:
        conn.execute(
            "update open_questions set answer = 'no', answered_at = now(), answer_sent_at = null where id = %s",
            (qid,),
        )
    calls = 0

    async def fake_ai(prompt: str, model: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "topic": "allergens",
            "wordings": ["Gluten free oat milk"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": True,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    assert calls == 0
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0
    assert scalar(db, "select count(*) from product_facts") == 0


def test_food_safety_saved_unconfirmed(db):
    _, qid_flag = insert_answered_question(
        db,
        "How are chilled items handled?",
        "Kept at 2C to 4C.",
        food_safety=True,
    )
    _, qid_q_word = insert_answered_question(
        db,
        "Is this safe for my allergic child?",
        "Yes, it is safe.",
        food_safety=False,
    )
    _, qid_a_word = insert_answered_question(
        db,
        "How is this stored?",
        "All allergen items are stored in sealed bins.",
        food_safety=False,
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "storage",
            "wordings": ["Chilled handling", "Allergy safety", "Item storage"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    app = fake_app()
    sent = sum(run(_process_and_wait(app, db, ai_fn=fake_ai)) for _ in range(3))

    assert sent == 3
    expected_check_again = datetime.now(ZoneInfo(curator.TIMEZONE)).date() + timedelta(
        days=curator.FOOD_SAFETY_CHECK_AGAIN_DAYS
    )
    for qid in (qid_flag, qid_q_word, qid_a_word):
        with db.pool.connection() as conn:
            row = conn.execute(
                "select status, check_again_on, approved_by from knowledge_entries where source = %s",
                (f"staff_answer:{qid}",),
            ).fetchone()
        assert row["status"] == "unconfirmed"
        assert row["approved_by"] is None
        assert row["check_again_on"] == expected_check_again
    assert db.search_knowledge("allergic child") == []
    assert db.search_knowledge("sealed bins") == []


def test_ai_can_add_food_safety(db):
    _, qid = insert_answered_question(
        db,
        "How do you store fragile items?",
        "Stored on separate shelves.",
        food_safety=False,
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "storage",
            "wordings": ["Fragile item storage"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": True,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"


def test_ai_failure_waits_for_staff(db, monkeypatch):
    staff_answer = "Orders ship the next business morning."
    _, qid_err = insert_answered_question(db, "When do orders ship?", staff_answer)

    async def failing_ai(prompt: str, model: str) -> dict:
        raise RuntimeError("ai unavailable")

    app1 = fake_app()
    sent1 = run(_process_and_wait(app1, db, ai_fn=failing_ai))

    assert sent1 == 1
    assert app1.bot.calls == []
    with db.pool.connection() as conn:
        row1 = conn.execute(
            "select topic, answer, wordings, status from knowledge_entries where source = %s",
            (f"staff_answer:{qid_err}",),
        ).fetchone()
    assert row1 == {
        "topic": "general",
        "answer": staff_answer,
        "wordings": "When do orders ship?",
        "status": "unconfirmed",
    }

    _, qid_timeout = insert_answered_question(db, "What is the dispatch window?", staff_answer)
    monkeypatch.setattr(curator, "CURATION_TIMEOUT_SECONDS", 0.05)

    async def slow_ai(prompt: str, model: str) -> dict:
        await asyncio.sleep(0.2)
        return {
            "topic": "delivery",
            "wordings": ["Dispatch window"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    app2 = fake_app()
    sent2 = run(_process_and_wait(app2, db, ai_fn=slow_ai))

    assert sent2 == 1
    with db.pool.connection() as conn:
        row2 = conn.execute(
            "select topic, answer, wordings, status from knowledge_entries where source = %s",
            (f"staff_answer:{qid_timeout}",),
        ).fetchone()
    assert row2 == {
        "topic": "general",
        "answer": staff_answer,
        "wordings": "What is the dispatch window?",
        "status": "unconfirmed",
    }


def test_one_buyer_answer_not_saved(db):
    _, qid = insert_answered_question(
        db,
        "Can the driver call my guard when arriving?",
        "Yes, we noted that for your gate.",
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Call guard on arrival"],
            "conflicts_with": [],
            "one_buyer": True,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0


def test_conflict_saved_unconfirmed(db):
    with db.pool.connection() as conn:
        existing = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Delivery days', 'delivery', 'We deliver Monday to Friday.', 'Delivery days deliver Saturdays', 'buyers', 'staff', 'approved', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]

    _, qid = insert_answered_question(
        db,
        "Do you deliver on Saturdays?",
        "Yes, we now deliver Monday to Saturday.",
    )

    async def conflict_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Saturday delivery"],
            "conflicts_with": [existing],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=conflict_ai))
    assert sent == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": existing, "kind": "conflicts_with"}]

    _, qid_invented = insert_answered_question(
        db,
        "What are your office hours?",
        "Office is open Monday to Saturday.",
    )

    async def invented_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Office hours"],
            "conflicts_with": [999999],
            "one_buyer": False,
            "food_safety": False,
        }

    sent2 = run(_process_and_wait(fake_app(), db, ai_fn=invented_ai))
    assert sent2 == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid_invented}") == "unconfirmed"
    invented_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid_invented}")
    assert scalar(db, "select count(*) from knowledge_links where from_id = %s", invented_id) == 0


def test_conflict_with_entry_not_shown_to_model_ignored(db):
    with db.pool.connection() as conn:
        hidden = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Return window', 'returns', 'Returns within 7 days.', 'return exchange', 'staff', 'staff', 'approved', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "Do you deliver on Sundays?", "No Sunday deliveries.")
    prompts = []

    async def hidden_ai(prompt: str, model: str) -> dict:
        prompts.append(prompt)
        return {
            "topic": "delivery",
            "wordings": ["Sunday delivery"],
            "conflicts_with": [hidden],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=hidden_ai)) == 1
    assert f"id={hidden}" not in prompts[0]
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    assert scalar(db, "select count(*) from knowledge_links where from_id = %s", new_id) == 0


def test_wordings_screened(db):
    question = "When do you deliver?"
    _, qid = insert_answered_question(
        db,
        question,
        "We deliver Monday to Saturday.",
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": [
                "Delivery schedule",
                "delivery schedule",
                "",
                "x" * 121,
                "Delivery fee is ₱150.",
                "Get 10% off on orders.",
                "Only 20 left in stock.",
                "Shipping days",
                "Dispatch days",
                "Delivery days",
                "Weekly schedule",
                "Extra wording 6",
            ],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    wordings = scalar(db, "select wordings from knowledge_entries where source = %s", f"staff_answer:{qid}").splitlines()
    assert question in wordings
    assert len(wordings) <= 6
    assert all(len(w) <= 120 for w in wordings)
    assert all("₱150" not in w and "10% off" not in w and "20 left" not in w for w in wordings)

    _, qid_below_cap = insert_answered_question(
        db,
        "When is cutoff?",
        "Orders before 4:00 PM ship next day.",
    )

    async def small_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Cutoff time", "cutoff time", "", "   ", "Order cutoff"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent2 = run(_process_and_wait(fake_app(), db, ai_fn=small_ai))
    assert sent2 == 1
    small_wordings = scalar(
        db, "select wordings from knowledge_entries where source = %s", f"staff_answer:{qid_below_cap}"
    ).splitlines()
    assert small_wordings == ["When is cutoff?", "Cutoff time", "Order cutoff"]


def test_curated_once(db):
    _, qid = insert_answered_question(
        db,
        "When do you deliver?",
        "We deliver Monday to Saturday.",
    )
    calls = 0

    async def fake_ai(prompt: str, model: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "topic": "delivery",
            "wordings": ["Delivery schedule"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    app = fake_app()
    first = run(_process_and_wait(app, db, ai_fn=fake_ai))
    second = run(_process_and_wait(app, db, ai_fn=fake_ai))

    assert first == 1
    assert second == 0
    assert calls == 1
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 1

    _, qid2 = insert_answered_question(db, "Are you open Saturdays?", "Yes, Saturday 8am to 5pm.")
    with db.pool.connection() as conn:
        conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Are you open Saturdays?', 'delivery', 'Yes, Saturday 8am to 5pm.', 'Are you open Saturdays?', 'buyers', %s, 'approved', '2027-12-31')
            """,
            (f"staff_answer:{qid2}",),
        )
    third = run(_process_and_wait(app, db, ai_fn=fake_ai))
    assert third == 1
    assert calls == 1
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid2}") == 1


def test_curator_error_does_not_resend(db, monkeypatch):
    _, qid = insert_answered_question(
        db,
        "When do you deliver?",
        "We deliver Monday to Saturday.",
    )

    async def broken_curate(*args, **kwargs):
        raise RuntimeError("curator boom")

    monkeypatch.setattr(curator, "curate_answer", broken_curate)
    app = fake_app()

    first = run(_process_and_wait(app, db))
    second = run(_process_and_wait(app, db))

    assert first == 1
    assert second == 0
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_approved_answer_found_by_search(db):
    staff_answer = "Pickup is open Monday to Friday from 9am to 4pm."
    _, qid = insert_answered_question(
        db,
        "What are your warehouse pickup hours?",
        staff_answer,
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "pickup",
            "wordings": ["Warehouse pickup hours", "When can we pick up orders?"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))

    assert sent == 1
    assert db.search_knowledge("warehouse pickup hours") == []
    entry_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", ("00000000-0000-4000-8000-000000000001",))
        conn.execute("select confirm_answer(p_entry_id => %s)", (entry_id,))
    results = db.search_knowledge("warehouse pickup hours")
    assert any(r["answer"] == staff_answer for r in results)


def test_title_truncated_to_120_chars(db):
    long_question = "When do you deliver " + ("a" * 110) + "?"
    _, qid = insert_answered_question(db, long_question, "We deliver Monday to Saturday.")

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery schedule"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    title = scalar(db, "select title from knowledge_entries where source = %s", f"staff_answer:{qid}")
    assert len(title) == 120
    assert title == long_question[:120]


def test_screen_new_price_forms():
    for text in (
        "Delivery fee is P250.",
        "Total is P 1,200 per case.",
        "Price is 1200php.",
        "Delivery is 250 piso lang po.",
    ):
        assert curator.screen_answer(text) is not None


def test_screen_new_stock_and_discount_forms():
    for text in (
        "We still have 12 in stock.",
        "5 na lang po ang natitira, 5 na lang po.",
        "20 percent off for orders over a case.",
        "Half price this Friday.",
        "Get 10% less today.",
    ):
        assert curator.screen_answer(text) is not None


def test_question_screened_for_price(db):
    _, qid = insert_answered_question(db, "Can you do P250 each for 10kg rice?", "Yes, that works.")
    calls = 0

    async def fake_ai(prompt: str, model: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "topic": "pricing",
            "wordings": ["Rice price"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    assert calls == 0
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0


def test_food_safety_inflections():
    for text in (
        "Is it safe for my allergic child?",
        "When does it expire?",
        "When does this batch expires?",
        "Those are expired already?",
    ):
        assert curator.is_food_safety(text, "ok") is True


def test_min_order_not_refused_and_approved(db):
    for text in (
        "Minimum order is 5 packs.",
        "Minimum order is 10 pcs.",
        "Minimum of 3 boxes per order.",
    ):
        assert curator.screen_answer(text) is None

    _, qid = insert_answered_question(db, "What is the minimum order?", "Minimum order is 5 packs.")

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "ordering",
            "wordings": ["Minimum order"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"


def test_unclassified_number_saved_unconfirmed(db):
    _, qid = insert_answered_question(db, "How many branches do you have?", "We have 42 branches.")

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "general",
            "wordings": ["Branch count"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"


def test_ai_wording_food_safety_holds_unconfirmed(db):
    _, qid = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Is your pork halal?", "Do you have allergens?"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    expected_check_again = datetime.now(ZoneInfo(curator.TIMEZONE)).date() + timedelta(
        days=curator.FOOD_SAFETY_CHECK_AGAIN_DAYS
    )
    with db.pool.connection() as conn:
        row = conn.execute(
            "select status, check_again_on from knowledge_entries where source = %s",
            (f"staff_answer:{qid}",),
        ).fetchone()
    assert row["status"] == "unconfirmed"
    assert row["check_again_on"] == expected_check_again


def test_ai_topic_sanitized_and_fallback(db):
    _, qid_nul = insert_answered_question(db, "Is it halal?", "Ask the supplier.")

    async def nul_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "deli\x00very",
            "wordings": ["Halal status"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=nul_ai)) == 1

    _, qid_bad = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")

    async def bad_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "!!!",
            "wordings": ["Delivery days"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=bad_ai)) == 1
    assert scalar(db, "select topic from knowledge_entries where source = %s", f"staff_answer:{qid_nul}") == "delivery"
    assert scalar(db, "select topic from knowledge_entries where source = %s", f"staff_answer:{qid_bad}") == "general"
    assert curator._sanitize_topic("Delivery / Shipping Policy Over 30 Chars!") == "general"
    assert curator._sanitize_topic(" Food Safety ") == "food_safety"


def test_off_list_topic_saved_as_general(db):
    _, qid = insert_answered_question(db, "How can I pay?", "GCash, Maya or cash on delivery.")

    async def off_list_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "payments",
            "wordings": ["Payment options"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=off_list_ai)) == 1
    row_topic = scalar(db, "select topic from knowledge_entries where source = %s", f"staff_answer:{qid}")
    wordings = scalar(db, "select wordings from knowledge_entries where source = %s", f"staff_answer:{qid}")
    assert row_topic == "general"
    assert "Payment options" in wordings.splitlines()
    assert curator.CuratorOutput.model_validate(
        {"topic": "billing", "wordings": [], "one_buyer": False, "food_safety": False}
    ).topic == "general"


def test_sample_topics_on_fixed_list():
    sample = (Path(__file__).resolve().parents[2] / "supabase/capstone_sample.sql").read_text()
    block = sample[sample.index("insert into public.knowledge_entries") : sample.index("as v(title, topic")]
    topics = set(re.findall(r"^\s+\('(?:[^']|'')*', '([^']*)'", block, re.M))
    assert topics and topics <= set(curator.TOPICS)


def test_every_save_waits_for_staff(db):
    staff_answer = "We deliver Monday to Saturday."
    _, qid = insert_answered_question(db, "When do you deliver?", staff_answer)

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery schedule"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"
    assert db.search_knowledge("When do you deliver?") == []


def test_confirmed_save_is_reused(db):
    staff_answer = "Cutoff for same-day dispatch is 2pm — Café & Niño."
    _, qid = insert_answered_question(db, "What is the same-day dispatch cutoff?", staff_answer)

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Same-day dispatch cutoff"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
    assert sent == 1
    entry_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    assert db.search_knowledge("same-day dispatch cutoff") == []
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", ("00000000-0000-4000-8000-000000000001",))
        res = conn.execute("select confirm_answer(p_entry_id => %s)", (entry_id,)).fetchone()
    assert next(iter(res.values())) == "confirmed"
    results = db.search_knowledge("same-day dispatch cutoff")
    assert any(r["answer"] == staff_answer for r in results)


def test_verify2_phrasings_never_auto_approved(db):
    phrasings = (
        "Minimum 5 packs left.",
        "may 12 pa po",
        "1/2 off this week",
        "Use by the date on the pack",
        "Yes, it has sesame",
    )

    async def fake_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "general",
            "wordings": ["Buyer question"],
            "conflicts_with": [],
            "one_buyer": False,
            "food_safety": False,
        }

    for idx, phrase in enumerate(phrasings):
        _, qid = insert_answered_question(db, f"Question {idx}", phrase)
        sent = run(_process_and_wait(fake_app(), db, ai_fn=fake_ai))
        assert sent == 1
        with db.pool.connection() as conn:
            row = conn.execute(
                "select status from knowledge_entries where source = %s",
                (f"staff_answer:{qid}",),
            ).fetchone()
        assert row is None or row["status"] == "unconfirmed"


def test_receipt_not_delayed_by_curation(db, reader, monkeypatch):
    _, qid = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")
    curation_started = asyncio.Event()
    curation_started_at: float | None = None
    receipt_sent_at: float | None = None
    receipt_sent = asyncio.Event()

    async def slow_curate(*_args, **_kwargs):
        nonlocal curation_started_at
        curation_started_at = time.monotonic()
        with db.pool.connection() as conn, conn.transaction():
            conn.execute("update orders set receipt_sent_at = now() where receipt_sent_at is null")
            cust = conn.execute(
                "insert into customers (name, kind, tier_id, telegram_user_id) "
                "values ('Receipt Cafe', 'cafe', 1, 777002) returning id::text as id"
            ).fetchone()
            conv = conn.execute(
                "insert into conversations (customer_id, telegram_chat_id) "
                "values (%s::uuid, 777002) returning id::text as id",
                (cust["id"],),
            ).fetchone()
            conn.execute(
                "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at) "
                "values (%s::uuid, %s::uuid, 'confirmed', 'text', 10.00, now() - interval '10 minutes')",
                (cust["id"], conv["id"]),
            )
        curation_started.set()
        await asyncio.sleep(20)

    monkeypatch.setattr(curator, "curate_answer", slow_curate)
    monkeypatch.setattr(main, "CURATION_SHUTDOWN_TIMEOUT_SECONDS", 0.05, raising=False)

    async def run_test():
        nonlocal receipt_sent_at
        bot = main.OrderBot(db, reader, business_days=())
        app = main.build_app("123456:ABC", bot, poll_seconds=0.02, team_seconds=60.0)

        async def fake_send_document(_self, **kwargs):
            nonlocal receipt_sent_at
            receipt_sent_at = time.monotonic()
            receipt_sent.set()

        monkeypatch.setattr(type(app.bot), "send_document", fake_send_document)
        await app.post_init(app)
        try:
            await asyncio.wait_for(curation_started.wait(), timeout=2.0)
            await asyncio.wait_for(receipt_sent.wait(), timeout=2.0)
        finally:
            await app.post_shutdown(app)

    run(run_test())
    assert curation_started_at is not None
    assert receipt_sent_at is not None
    assert receipt_sent_at - curation_started_at < 2.0
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid) is True


def test_curation_error_does_not_touch_claim(db, monkeypatch):
    _, qid1 = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")

    async def broken_curate(*_args, **_kwargs):
        raise RuntimeError("curation boom")

    monkeypatch.setattr(curator, "curate_answer", broken_curate)
    app = fake_app()

    first = run(_process_and_wait(app, db))
    assert first == 1
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid1) is True

    _, qid2 = insert_answered_question(db, "What are your hours?", "8am to 5pm.")
    second = run(_process_and_wait(app, db))
    assert second == 1
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", qid2) is True


def test_no_double_curation(db):
    _, qid = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")
    calls = 0

    async def run_test():
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_ai(prompt: str, model: str) -> dict:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return {
                "topic": "delivery",
                "wordings": ["Delivery schedule"],
                "conflicts_with": [],
                "one_buyer": False,
                "food_safety": False,
            }

        app = fake_app()
        first = await main.process_answers(app, db, ai_fn=slow_ai)
        assert first == 1
        await asyncio.wait_for(started.wait(), timeout=2.0)

        with db.pool.connection() as conn, conn.transaction():
            conn.execute("update open_questions set answer_sent_at = null where id = %s", (qid,))

        second = await main.process_answers(app, db, ai_fn=slow_ai)
        assert second == 0
        assert app.bot.calls == []
        assert calls == 1

        release.set()
        pending = list(app.bot_data.get("pending_curations", ()))
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        third = await _process_and_wait(app, db, ai_fn=slow_ai)
        assert third == 1

    run(run_test())
    assert calls == 1
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 1


def test_related_entries_linked_from_shown_matches_only(db):
    with db.pool.connection() as conn:
        shown = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Delivery days', 'delivery', 'We deliver Monday to Saturday.', 'Delivery days deliver', 'buyers', 'staff', 'approved', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "What time do you deliver?", "Deliveries run 7am to 5pm.")

    async def related_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery hours"],
            "conflicts_with": [],
            "related_ids": [shown, 999999],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=related_ai)) == 1
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": shown, "kind": "related_to"}]


def test_conflict_entry_not_also_saved_as_related(db):
    with db.pool.connection() as conn:
        existing = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Delivery days', 'delivery', 'We deliver Monday to Saturday.', 'Delivery days deliver', 'buyers', 'staff', 'approved', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "What days do you deliver?", "We deliver Monday to Friday only.")

    async def both_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery days"],
            "conflicts_with": [existing],
            "related_ids": [existing],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=both_ai)) == 1
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": existing, "kind": "conflicts_with"}]


def add_staff_entry(db, question_text, answer_text, staff_id="00000000-0000-4000-8000-000000000001"):
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
        conn.execute("select add_staff_entry(%s, %s)", (question_text, answer_text))
    return scalar(db, "select max(id) from open_questions where conversation_id is null")


def payment_ai(prompt: str, model: str) -> dict:
    return {
        "topic": "payment",
        "wordings": ["Payment options"],
        "conflicts_with": [],
        "one_buyer": False,
        "food_safety": False,
    }


def test_staff_added_entry_is_curated_and_waits_for_staff(db):
    qid = add_staff_entry(db, " How can I pay? ", "GCash, Maya or cash on delivery.")
    app = fake_app()

    assert run(_process_and_wait(app, db, ai_fn=payment_ai)) == 0
    assert app.bot.calls == []
    with db.pool.connection() as conn:
        row = conn.execute(
            "select title, topic, status, approved_by from knowledge_entries where source = %s",
            (f"staff_answer:{qid}",),
        ).fetchone()
    assert dict(row) == {"title": "How can I pay?", "topic": "payment", "status": "unconfirmed", "approved_by": None}
    assert run(_process_and_wait(app, db, ai_fn=payment_ai)) == 0
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 1


def test_staff_added_entry_is_screened(db):
    qid = add_staff_entry(db, "How much is delivery?", "Delivery is ₱150 per drop.")

    assert run(_process_and_wait(fake_app(), db, ai_fn=payment_ai)) == 0
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0


def test_staff_added_entry_does_not_hold_up_buyer_answers(db):
    add_staff_entry(db, "How can I pay?", "GCash, Maya or cash on delivery.")
    _, buyer_qid = insert_answered_question(db, "When is cutoff?", "Orders before 4:00 PM ship next day.")
    app = fake_app()

    assert run(_process_and_wait(app, db, ai_fn=payment_ai)) == 1
    assert app.bot.calls == []
    assert scalar(db, "select answer_sent_at is not null from open_questions where id = %s", buyer_qid)


def test_sample_policies_are_filed_by_the_curator(db):
    sample = (Path(__file__).resolve().parents[2] / "supabase/capstone_sample.sql").read_text(encoding="utf-8")
    with db.pool.connection() as conn:
        conn.execute(sample)
    seeded = scalar(db, "select count(*) from open_questions where conversation_id is null")

    async def general_ai(prompt: str, model: str) -> dict:
        return {"topic": "general", "wordings": [], "conflicts_with": [], "one_buyer": False, "food_safety": False}

    app = fake_app()
    assert run(_process_and_wait(app, db, ai_fn=general_ai)) == 0
    assert scalar(db, "select count(*) from knowledge_entries where source like 'staff_answer:%%'") == 1
    while scalar(db, "select count(*) from open_questions where conversation_id is null and curated_at is null"):
        run(_process_and_wait(app, db, ai_fn=general_ai))
    assert seeded > 0
    assert scalar(db, "select count(*) from knowledge_entries where source like 'staff_answer:%%' and status = 'unconfirmed'") == seeded
    cold_chain_check = scalar(
        db, "select check_again_on from knowledge_entries where title = 'Cold chain and refrigerated transport'"
    )
    assert cold_chain_check == datetime.now(ZoneInfo(curator.TIMEZONE)).date() + timedelta(
        days=curator.FOOD_SAFETY_CHECK_AGAIN_DAYS
    )


def test_staff_added_entry_retried_after_ai_failure(db):
    qid = add_staff_entry(db, "How can I pay?", "GCash, Maya or cash on delivery.")
    app = fake_app()

    async def broken_ai(prompt: str, model: str) -> dict:
        raise RuntimeError("quota")

    run(_process_and_wait(app, db, ai_fn=broken_ai))
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0
    run(_process_and_wait(app, db, ai_fn=payment_ai))
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid}") == 0

    with db.pool.connection() as conn:
        conn.execute(
            "update open_questions set curation_claimed_at = now() - make_interval(secs => %s) where id = %s",
            (main.STAFF_ENTRY_RETRY_SECONDS + 1, qid),
        )
    run(_process_and_wait(app, db, ai_fn=payment_ai))
    assert scalar(db, "select topic from knowledge_entries where source = %s", f"staff_answer:{qid}") == "payment"
    assert scalar(db, "select curated_at is not null from open_questions where id = %s", qid)


def test_staff_added_entry_kept_when_model_says_one_buyer(db):
    qid = add_staff_entry(db, "Do you deliver to Jaro?", "Yes, Jaro is in our delivery area.")

    async def one_buyer_ai(prompt: str, model: str) -> dict:
        return {"topic": "delivery", "wordings": [], "conflicts_with": [], "one_buyer": True, "food_safety": False}

    run(_process_and_wait(fake_app(), db, ai_fn=one_buyer_ai))
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid}") == "unconfirmed"


def test_staff_entries_are_never_waiting_to_be_sent(db):
    add_staff_entry(db, "How can I pay?", "GCash, Maya or cash on delivery.")
    sample = (Path(__file__).resolve().parents[2] / "supabase/capstone_sample.sql").read_text(encoding="utf-8")
    with db.pool.connection() as conn:
        conn.execute(sample)
    assert scalar(db, "select count(*) from open_questions where answer is not null and answer_sent_at is null") == 0


def test_sample_skips_policies_already_seeded_directly(db):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into knowledge_entries (title, topic, answer, audience, source, status, check_again_on)"
            " values ('Tiered pricing and volume discounts', 'pricing', 'Tier prices apply.', 'buyers', 'sales_faq', 'approved', '2027-12-31')"
        )
        conn.execute((Path(__file__).resolve().parents[2] / "supabase/capstone_sample.sql").read_text(encoding="utf-8"))
    assert scalar(db, "select count(*) from open_questions where conversation_id is null") == 0


def test_waiting_answer_linked_as_related_and_hidden_from_search(db):
    with db.pool.connection() as conn:
        waiting_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Saturday delivery hours', 'delivery', 'Saturday deliveries run 8am to 2pm.', 'Saturday delivery hours', 'buyers', 'staff', 'unconfirmed', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "What time do you deliver on weekdays?", "Weekday deliveries run 7am to 5pm.")
    prompts = []

    async def related_ai(prompt: str, model: str) -> dict:
        prompts.append(prompt)
        return {
            "topic": "delivery",
            "wordings": ["Weekday delivery hours"],
            "conflicts_with": [],
            "related_ids": [waiting_id],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=related_ai)) == 1
    assert f"id={waiting_id}" in prompts[0]
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": waiting_id, "kind": "related_to"}]
    assert db.search_knowledge("Saturday delivery hours") == []


def test_waiting_answer_linked_as_conflict(db):
    with db.pool.connection() as conn:
        waiting_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Sunday delivery', 'delivery', 'We deliver on Sundays.', 'Sunday delivery', 'buyers', 'staff', 'unconfirmed', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "Do you deliver on Sundays?", "No deliveries on Sundays.")
    prompts = []

    async def conflict_ai(prompt: str, model: str) -> dict:
        prompts.append(prompt)
        return {
            "topic": "delivery",
            "wordings": ["Sunday delivery"],
            "conflicts_with": [waiting_id],
            "related_ids": [],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=conflict_ai)) == 1
    assert f"id={waiting_id}" in prompts[0]
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": waiting_id, "kind": "conflicts_with"}]


def test_waiting_answer_returned_as_conflict_and_related_saved_only_as_conflict(db):
    with db.pool.connection() as conn:
        waiting_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Sunday delivery', 'delivery', 'We deliver on Sundays.', 'Sunday delivery', 'buyers', 'staff', 'unconfirmed', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
    _, qid = insert_answered_question(db, "Do you deliver on Sundays?", "No deliveries on Sundays.")

    async def both_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Sunday delivery"],
            "conflicts_with": [waiting_id],
            "related_ids": [waiting_id],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=both_ai)) == 1
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": waiting_id, "kind": "conflicts_with"}]


def test_non_live_entries_never_candidates(db):
    manila_today = datetime.now(ZoneInfo(curator.TIMEZONE)).date()
    with db.pool.connection() as conn:
        live_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Live policy', 'delivery', 'Deliveries run Mon to Sat.', 'Live policy', 'buyers', 'staff', 'approved', %s)
            returning id
            """,
            (manila_today,),
        ).fetchone()["id"]
        undone_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Undone policy', 'delivery', 'Old undone.', 'Undone policy', 'buyers', 'staff', 'undone', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
        replaced_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, replaced_by, check_again_on)
            values
              ('Replaced policy', 'delivery', 'Old replaced.', 'Replaced policy', 'buyers', 'staff', 'approved', %s, '2027-12-31')
            returning id
            """,
            (live_id,),
        ).fetchone()["id"]
        staff_only_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Staff policy', 'general', 'Internal rule.', 'Staff policy', 'staff', 'staff', 'approved', '2027-12-31')
            returning id
            """
        ).fetchone()["id"]
        expired_id = conn.execute(
            """
            insert into knowledge_entries
              (title, topic, answer, wordings, audience, source, status, check_again_on)
            values
              ('Expired policy', 'delivery', 'Expired rule.', 'Expired policy', 'buyers', 'staff', 'approved', %s)
            returning id
            """,
            (manila_today - timedelta(days=1),),
        ).fetchone()["id"]

    _, qid = insert_answered_question(db, "When is delivery cutoff?", "Cutoff is 4pm.")
    prompts = []

    async def ai(prompt: str, model: str) -> dict:
        prompts.append(prompt)
        return {
            "topic": "delivery",
            "wordings": ["Delivery cutoff"],
            "conflicts_with": [undone_id, replaced_id, staff_only_id, expired_id],
            "related_ids": [live_id, undone_id, replaced_id, staff_only_id, expired_id],
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=ai)) == 1
    assert f"id={live_id}" in prompts[0]
    for hidden_id in (undone_id, replaced_id, staff_only_id, expired_id):
        assert f"id={hidden_id}" not in prompts[0]
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        links = conn.execute("select from_id, to_id, kind from knowledge_links").fetchall()
    assert [dict(link) for link in links] == [{"from_id": new_id, "to_id": live_id, "kind": "related_to"}]


def test_related_links_capped_at_three_conflicts_uncapped(db):
    entry_ids = []
    with db.pool.connection() as conn:
        for i in range(8):
            row = conn.execute(
                """
                insert into knowledge_entries
                  (title, topic, answer, wordings, audience, source, status, check_again_on)
                values
                  (%s, 'delivery', %s, %s, 'buyers', 'staff', 'unconfirmed', '2027-12-31')
                returning id
                """,
                (f"Policy {i}", f"Answer {i}", f"Policy {i}"),
            ).fetchone()
            entry_ids.append(row["id"])

    related_candidates = entry_ids[:4]
    conflict_candidates = entry_ids[4:]
    _, qid = insert_answered_question(db, "How does delivery work?", "Deliveries run Mon to Sat.")

    async def many_links_ai(prompt: str, model: str) -> dict:
        return {
            "topic": "delivery",
            "wordings": ["Delivery policy"],
            "conflicts_with": conflict_candidates,
            "related_ids": related_candidates,
            "one_buyer": False,
            "food_safety": False,
        }

    assert run(_process_and_wait(fake_app(), db, ai_fn=many_links_ai)) == 1
    new_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid}")
    with db.pool.connection() as conn:
        related_rows = conn.execute(
            "select to_id from knowledge_links where from_id = %s and kind = 'related_to' order by to_id",
            (new_id,),
        ).fetchall()
        conflict_rows = conn.execute(
            "select to_id from knowledge_links where from_id = %s and kind = 'conflicts_with' order by to_id",
            (new_id,),
        ).fetchall()
    assert [r["to_id"] for r in related_rows] == related_candidates[:3]
    assert [r["to_id"] for r in conflict_rows] == conflict_candidates


def test_live_buyer_entries_capped_at_sixty_newest_first(db):
    created_ids = []
    with db.pool.connection() as conn:
        for i in range(65):
            row = conn.execute(
                """
                insert into knowledge_entries
                  (title, topic, answer, wordings, audience, source, status, check_again_on)
                values
                  (%s, 'general', %s, %s, 'buyers', 'staff', 'unconfirmed', '2027-12-31')
                returning id
                """,
                (f"Entry {i}", f"Answer {i}", f"Entry {i}"),
            ).fetchone()
            created_ids.append(row["id"])

    entries = db.live_buyer_knowledge_entries()
    assert len(entries) == 60
    assert [e["id"] for e in entries] == list(reversed(created_ids[-60:]))


def test_concurrent_curations_run_sequentially_and_link(db, monkeypatch):
    _, qid1 = insert_answered_question(db, "When do you deliver?", "We deliver Monday to Saturday.")
    _, qid2 = insert_answered_question(db, "Do you deliver on Saturday?", "Yes, Saturday deliveries run 8am to 2pm.")
    monkeypatch.setattr(curator, "CURATION_TIMEOUT_SECONDS", 0.2)

    active = 0
    max_active = 0
    prompts: list[str] = []

    async def sequenced_ai(prompt: str, model: str) -> dict:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        prompts.append(prompt)
        try:
            await asyncio.sleep(0.15)
            if prompt.startswith("Buyer's question: When do you deliver?"):
                return {
                    "topic": "delivery",
                    "wordings": ["Delivery days"],
                    "conflicts_with": [],
                    "related_ids": [],
                    "one_buyer": False,
                    "food_safety": False,
                }
            first_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid1}")
            assert f"id={first_id}" in prompt
            return {
                "topic": "delivery",
                "wordings": ["Saturday delivery"],
                "conflicts_with": [],
                "related_ids": [first_id],
                "one_buyer": False,
                "food_safety": False,
            }
        finally:
            active -= 1

    app = fake_app()
    first = run(_process_and_wait(app, db, ai_fn=sequenced_ai))
    second = run(_process_and_wait(app, db, ai_fn=sequenced_ai))

    assert first == 1
    assert second == 1
    assert max_active == 1
    assert len(prompts) == 2
    first_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid1}")
    second_id = scalar(db, "select id from knowledge_entries where source = %s", f"staff_answer:{qid2}")
    assert scalar(db, "select topic from knowledge_entries where id = %s", second_id) == "delivery"
    with db.pool.connection() as conn:
        links = conn.execute(
            "select from_id, to_id, kind from knowledge_links where from_id = %s",
            (second_id,),
        ).fetchall()
    assert [dict(link) for link in links] == [{"from_id": second_id, "to_id": first_id, "kind": "related_to"}]


def test_waiting_answers_survive_shutdown_during_slow_curation(db, reader, monkeypatch):
    monkeypatch.setattr(curator, "CURATION_TIMEOUT_SECONDS", 0.15, raising=False)
    monkeypatch.setattr(main, "CURATION_SHUTDOWN_TIMEOUT_SECONDS", 0.22, raising=False)

    _, qid_slow = insert_answered_question(db, "How do I track my delivery?", "We send a tracking link once dispatched.")
    _, qid_fast_1 = insert_answered_question(db, "What are your pickup hours?", "Pickup is 9am to 4pm.")
    _, qid_fast_2 = insert_answered_question(db, "Do you accept GCash?", "Yes, we accept GCash and Maya.")
    staff_qid = add_staff_entry(db, "Can I pay cash on delivery?", "Yes, cash on delivery is available.")

    async def slow_ai(prompt: str, _model: str) -> dict:
        if "track my delivery" in prompt:
            await asyncio.sleep(0.5)
        else:
            await asyncio.sleep(0.08)
        return {
            "topic": "delivery",
            "wordings": ["Delivery info"],
            "conflicts_with": [],
            "related_ids": [],
            "one_buyer": False,
            "food_safety": False,
        }

    async def fast_ai(_prompt: str, _model: str) -> dict:
        return {
            "topic": "general",
            "wordings": ["General info"],
            "conflicts_with": [],
            "related_ids": [],
            "one_buyer": False,
            "food_safety": False,
        }

    async def run_scenario():
        bot = main.OrderBot(db, reader, business_days=())
        app = main.build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=60.0)
        monkeypatch.setattr(type(app.bot), "send_message", FakeBot.send_message)
        await app.post_init(app)
        try:
            await main.process_answers(app, db, ai_fn=slow_ai)
            await asyncio.sleep(0.02)
        finally:
            await app.post_shutdown(app)

        app_restarted = main.build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=60.0)
        monkeypatch.setattr(type(app_restarted.bot), "send_message", FakeBot.send_message)
        await app_restarted.post_init(app_restarted)
        try:
            while (
                scalar(db, "select count(*) from open_questions where answer is not null and answer_sent_at is null and conversation_id is not null")
                > 0
                or scalar(db, "select count(*) from open_questions where conversation_id is null and curated_at is null")
                > 0
            ):
                await _process_and_wait(app_restarted, db, ai_fn=fast_ai)
        finally:
            await app_restarted.post_shutdown(app_restarted)

    run(run_scenario())

    for qid in (qid_slow, qid_fast_1, qid_fast_2, staff_qid):
        assert db.has_knowledge_source(f"staff_answer:{qid}") is True
