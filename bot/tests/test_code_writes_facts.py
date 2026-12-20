import asyncio
from decimal import Decimal

import pytest

from conftest import answer, scalar
from test_offers import _insert_offer, _set_cost
from test_voice import fake_transcript, send_voice
from geco_bot import orders

CAFE, HOTEL = -100001, -100006
CHAT = 555
OAT = "DRY-OAT-1L"
MILKS = ["DRY-OAT-1L", "DRY-WHL-1L", "DRY-ALM-1L", "DRY-SOY-1L"]
LID = "PKG-LID-50"
WRONG_STOCK_SENTENCE = "Here are our milk options: 98 x Carton of 12, 117 x Carton of 12, 60 x Carton of 12"
OAT_LINE = [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]


def run(coro):
    return asyncio.run(coro)


def ask(reader, monkeypatch, kind, skus, reply="ignored", **fields):
    answer(reader, monkeypatch, intent="question", product_question=kind, product_skus=skus, reply=reply, **fields)


def staff_questions(db):
    return scalar(db, "select count(*) from open_questions")


def test_milk_options_are_listed_by_code_not_sent_to_staff(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "range", MILKS, reply="I don't have that information right now.")
    reply = run(bot.on_text(CAFE, CHAT, "Show me the milk options you have"))
    assert "I don't have that information" not in reply.text
    for name in ("Oat Milk 1L", "Full Cream Fresh Milk 1L", "Barista Almond Milk 1L", "Barista Soy Milk 1L"):
        assert name in reply.text
    assert "DAIRY" in reply.text
    assert "Oat Milk 1L — $28.50 / " in reply.text
    assert staff_questions(db) == 0


def test_the_sentence_the_ai_wrote_about_stock_is_ignored(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "range", MILKS, reply=WRONG_STOCK_SENTENCE)
    reply = run(bot.on_text(CAFE, CHAT, "can you give me all theilk options you have?"))
    assert "98 x" not in reply.text and "117 x" not in reply.text
    assert "Oat Milk 1L" in reply.text and "Barista Soy Milk 1L" in reply.text
    assert staff_questions(db) == 0


def test_order_with_no_lines_never_says_it_added(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="I have added 1 pack of Sip-Through Hot Cup Lid (8/12oz) to your order.",
        lines=[],
    )
    before = scalar(db, "select count(*) from orders")
    reply = run(bot.on_text(CAFE, CHAT, "Give me a packet of slip through hot cuplet."))
    assert reply.text == orders.NOTHING_ADDED
    assert reply.order_id is None
    assert scalar(db, "select count(*) from orders") == before


def test_follow_up_with_no_draft_and_no_order(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute("set session_replication_role = replica")
        conn.execute("delete from orders where customer_id = %s", (db.customer_by_telegram_id(CAFE).id,))
    answer(reader, monkeypatch, intent="follow-up", reply="Here is your current open draft order.")
    reply = run(bot.on_text(CAFE, CHAT, "Show me my draft"))
    assert reply.text == "You have no open draft order. Tell me what you need and I'll start one."


def test_follow_up_with_an_earlier_order_names_its_status(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Added.", lines=OAT_LINE)
    placed = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    run(bot.on_button(CAFE, CHAT, "confirm", placed.order_id, placed.draft_token))
    status = scalar(db, "select status::text from orders where id = %s", placed.order_id)
    answer(reader, monkeypatch, intent="follow-up", reply="Here is your draft.")
    reply = run(bot.on_text(CAFE, CHAT, "show me my draft"))
    word = orders.ORDER_STATUS_WORDS[status]
    assert reply.text == (
        f"You have no open draft order. Your latest order, #{placed.order_id[:8]}, is {word}."
        " Tell me what you need and I'll start one."
    )


def test_follow_up_with_a_draft_shows_the_draft_only(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Added.", lines=OAT_LINE)
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    answer(reader, monkeypatch, intent="follow-up", reply="Sure, anything else?")
    reply = run(bot.on_text(CAFE, CHAT, "what is in my draft"))
    assert reply.text.startswith("Draft order")
    assert "Sure, anything else?" not in reply.text


def test_order_text_has_no_ai_sentence(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Lovely, I have added your oat milk!", lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert reply.text.startswith("Draft order")
    assert "Lovely" not in reply.text


def test_draft_edit_that_adds_nothing_keeps_the_ai_sentence_out(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Added.", lines=OAT_LINE)
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    answer(reader, monkeypatch, intent="order", edit_draft=True, reply="Done, I changed your draft.", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "change it"))
    assert "Done, I changed" not in reply.text
    assert reply.text.startswith(CURRENT_HEADING)


def test_price_question_shows_price_without_stock(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "price", [OAT], reply="Oat milk is {price:DRY-OAT-1L}.")
    reply = run(bot.on_text(CAFE, CHAT, "how much is oat milk"))
    assert reply.text == "Oat Milk 1L — $28.50 / Carton of 12"
    assert "{" not in reply.text


def test_stock_question_uses_the_products_own_unit(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "stock", [OAT])
    reply = run(bot.on_text(CAFE, CHAT, "do you have oat milk"))
    assert reply.text.startswith("Oat Milk 1L — $28.50 / Carton of 12 — ")
    stock = scalar(db, "select stock_qty from products where sku = %s", OAT)
    assert f"{orders.amount(stock)} x Carton of 12 in stock" in reply.text


def test_stock_at_zero_says_out_of_stock(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 0 where sku = %s", (OAT,))
    ask(reader, monkeypatch, "stock", [OAT])
    reply = run(bot.on_text(CAFE, CHAT, "do you have oat milk"))
    assert reply.text.endswith("— Out of stock")


def test_nothing_fitting_says_so_and_skips_staff(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "range", [])
    reply = run(bot.on_text(CAFE, CHAT, "do you sell dragon fruit"))
    assert reply.text == orders.NO_PRODUCT_MATCH
    assert staff_questions(db) == 0


def test_a_running_offer_price_shows(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_offer(db, OAT, Decimal("10.00"))
    ask(reader, monkeypatch, "price", [OAT])
    reply = run(bot.on_text(CAFE, CHAT, "how much is oat milk"))
    customer = db.customer_by_telegram_id(CAFE)
    offer_price = db.price_and_stock(customer.tier_id, [OAT], customer_id=customer.id)[OAT]["unit_price"]
    assert offer_price < Decimal("28.50")
    assert reply.text == f"Oat Milk 1L — {orders.money(offer_price)} / Carton of 12"


def test_an_inactive_product_is_skipped(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = 'DRY-SOY-1L'")
    ask(reader, monkeypatch, "range", MILKS)
    reply = run(bot.on_text(CAFE, CHAT, "milk options"))
    assert "Barista Soy Milk 1L" not in reply.text
    assert "Oat Milk 1L" in reply.text


def test_each_buyer_sees_their_own_tier_price(bot, reader, monkeypatch):
    ask(reader, monkeypatch, "price", [OAT])
    assert "$28.50" in run(bot.on_text(CAFE, CHAT, "price of oat milk")).text
    assert "$25.65" in run(bot.on_text(HOTEL, CHAT, "price of oat milk")).text


def test_a_question_outside_products_still_goes_to_staff(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="We ship in 2 days.")
    reply = run(bot.on_text(CAFE, CHAT, "What is your return policy?"))
    assert reply.text == "I don't have that information right now. Please contact your account team for this one."
    assert staff_questions(db) == 1


def test_a_saved_answer_beats_the_product_list(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        entry_id = conn.execute(
            "insert into knowledge_entries (title, topic, answer, audience, source, status, check_again_on)"
            " values ('Milk', 'milk', 'All our milk is chilled.', 'buyers', 'staff', 'approved', current_date + 30)"
            " returning id"
        ).fetchone()["id"]
    ask(reader, monkeypatch, "range", MILKS, answer_id=entry_id)
    reply = run(bot.on_text(CAFE, CHAT, "is the milk chilled"))
    assert reply.text == "All our milk is chilled."


def test_order_beside_a_product_question_stays_an_order(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "price", [OAT], lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, how much is it?"))
    assert reply.order_id is not None
    assert "Oat Milk 1L — $28.50 / Carton of 12" in reply.text
    assert "Draft order" in reply.text
    assert staff_questions(db) == 0


def test_file_order_has_no_ai_sentence(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="I have added everything!", lines=OAT_LINE)
    reply = run(bot.on_file(CAFE, CHAT, "file", None, "po.pdf", "application/pdf", b"%PDF-1.4 test"))
    assert reply.order_id is not None
    assert reply.text.startswith("Draft order")


def test_file_with_no_lines_adds_nothing(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="I have added everything!", lines=[])
    reply = run(bot.on_file(CAFE, CHAT, "file", None, "po.pdf", "application/pdf", b"%PDF-1.4 test"))
    assert reply.text == orders.NOTHING_ADDED


def test_voice_order_has_no_ai_sentence(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Voice order added!", lines=OAT_LINE)
    fake_transcript(reader, monkeypatch)
    msg, _voice = send_voice(bot, 5)
    assert msg.replies[0][0].startswith("Draft order")
    assert "Voice order added" not in msg.replies[0][0]


def test_voice_product_question_is_answered_by_code(bot, db, reader, monkeypatch):
    ask(reader, monkeypatch, "price", [OAT], reply="It costs $1.")
    fake_transcript(reader, monkeypatch, text="how much is oat milk")
    msg, _voice = send_voice(bot, 5)
    assert msg.replies[0][0] == "Oat Milk 1L — $28.50 / Carton of 12"


def test_chit_chat_keeps_the_ai_sentence(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="chit-chat", reply="Hello there! {price:DRY-OAT-1L}")
    reply = run(bot.on_text(CAFE, CHAT, "hi"))
    assert reply.text == "Hello there!"


@pytest.mark.parametrize("intent", ["abuse", "spam", "off-topic", "injection"])
def test_screened_intents_keep_the_ai_sentence(bot, reader, monkeypatch, intent):
    answer(reader, monkeypatch, intent=intent, reply="I can only help with orders and products.")
    reply = run(bot.on_text(CAFE, CHAT, "something else"))
    assert reply.text == "I can only help with orders and products."


def test_product_text_groups_by_category_and_skips_unpriced():
    products = {
        "A": {"name": "Alpha", "category": "dairy", "unit_price": Decimal("1.50"), "unit_name": "Box", "stock_qty": Decimal("3")},
        "B": {"name": "Beta", "category": "packaging", "unit_price": Decimal("2.00"), "unit_name": "Pack", "stock_qty": Decimal("0")},
    }
    text = orders.product_text("range", ["A", "B", "C"], products)
    assert text == "DAIRY\nAlpha — $1.50 / Box\n\nPACKAGING\nBeta — $2.00 / Pack"
    assert orders.product_text("stock", ["B"], products) == "Beta — $2.00 / Pack — Out of stock"


LID_LINE = "Sip-Through Hot Cup Lid (8/12oz) — $4.20 / Pack of 50"


def saved_answer(db):
    with db.pool.connection() as conn:
        return conn.execute(
            "insert into knowledge_entries (title, topic, answer, audience, source, status, check_again_on)"
            " values ('Milk', 'milk', 'All our milk is chilled.', 'buyers', 'staff', 'approved', current_date + 30)"
            " returning id"
        ).fetchone()["id"]


def open_draft(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="x", lines=OAT_LINE)
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))


def test_order_intent_with_a_price_question_shows_the_price_above_the_draft(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", product_question="price", product_skus=[LID], reply="x", lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, how much is the lid?"))
    assert reply.text.startswith(LID_LINE)
    assert "Oat Milk 1L" in reply.text
    assert reply.order_id


def test_order_intent_without_lines_answers_the_price_question_instead_of_nothing_added(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", product_question="price", product_skus=[LID], reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "how much is the lid?"))
    assert reply.text == LID_LINE
    assert orders.NOTHING_ADDED not in reply.text


def test_follow_up_with_a_product_question_answers_it(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="follow-up", product_question="price", product_skus=[LID], reply="x")
    reply = run(bot.on_text(CAFE, CHAT, "how much is the lid?"))
    assert reply.text == LID_LINE


def test_order_intent_with_no_catalog_sku_never_says_nothing_matched_above_a_draft(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", product_question="price", product_skus=[], reply="x", lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and the price of a unicorn"))
    assert orders.NO_PRODUCT_MATCH not in reply.text
    assert reply.text.startswith("Draft order")


def test_saved_answer_beats_the_product_text_on_an_order_intent(bot, db, reader, monkeypatch):
    answer(
        reader, monkeypatch, intent="order", product_question="price", product_skus=[LID],
        answer_id=saved_answer(db), reply="x", lines=OAT_LINE,
    )
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, is the milk chilled?"))
    assert reply.text.startswith("All our milk is chilled.")
    assert LID_LINE not in reply.text


def test_saved_answer_is_not_followed_by_nothing_added(bot, db, reader, monkeypatch):
    unknown = [{"sku": "NO_MATCH", "raw_text": "zzz", "quantity": 1, "unit": "CTN12"}]
    answer(reader, monkeypatch, intent="question", answer_id=saved_answer(db), reply="x", lines=unknown)
    reply = run(bot.on_text(CAFE, CHAT, "is the milk chilled, and zzz"))
    assert reply.text.startswith("All our milk is chilled.")
    assert orders.NOTHING_ADDED not in reply.text
    assert "Not included yet" in reply.text


def test_saved_answer_on_a_follow_up_has_no_open_draft_text(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="follow-up", answer_id=saved_answer(db), reply="x")
    reply = run(bot.on_text(CAFE, CHAT, "is the milk chilled"))
    assert reply.text == "All our milk is chilled."


def test_product_text_on_a_follow_up_has_no_open_draft_text(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="follow-up", product_question="price", product_skus=[LID], reply="x")
    reply = run(bot.on_text(CAFE, CHAT, "price of the lid"))
    assert "no open draft" not in reply.text


def test_order_with_nothing_added_and_an_open_draft_shows_the_draft_unchanged(bot, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    answer(reader, monkeypatch, intent="order", reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "add something"))
    assert reply.text.startswith(CURRENT_HEADING)
    assert "Oat Milk 1L" in reply.text
    assert reply.order_id and reply.draft_token
    assert orders.NOTHING_ADDED not in reply.text


def test_edit_with_no_lines_and_an_open_draft_shows_the_draft_unchanged(bot, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    answer(reader, monkeypatch, intent="order", edit_draft=True, reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "clear my draft"))
    assert reply.text.startswith(CURRENT_HEADING)
    assert "Oat Milk 1L" in reply.text


def test_unknown_words_with_an_open_draft_keep_nothing_added(bot, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    unknown = [{"sku": "NO_MATCH", "raw_text": "zzz", "quantity": 1, "unit": "CTN12"}]
    answer(reader, monkeypatch, intent="order", reply="x", lines=unknown)
    reply = run(bot.on_text(CAFE, CHAT, "add zzz"))
    assert reply.text.startswith(orders.NOTHING_ADDED)
    assert "Not included yet" in reply.text


def test_a_reply_that_is_only_placeholders_becomes_the_help_line(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="chit-chat", reply="{price:DRY-OAT-1L}")
    reply = run(bot.on_text(CAFE, CHAT, "hi"))
    assert reply.text == "I can help with orders and products. What do you need?"


def test_an_empty_ai_sentence_becomes_the_help_line(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="chit-chat", reply="")
    reply = run(bot.on_text(CAFE, CHAT, "hi"))
    assert reply.text == "I can help with orders and products. What do you need?"


def test_stripping_a_placeholder_leaves_no_double_space():
    assert orders.strip_placeholders("Sure {stock:DRY-OAT-1L} left") == "Sure left"


SOY = "DRY-SOY-1L"
WHL = "DRY-WHL-1L"
CURRENT_HEADING = "Here is your draft:"


def switch_off(db, sku):
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (sku,))


def remove_price(db, sku):
    customer = db.customer_by_telegram_id(CAFE)
    with db.pool.connection() as conn:
        conn.execute("delete from tier_prices where sku = %s and tier_id = %s", (sku, customer.tier_id))


def test_order_with_a_switched_off_sku_and_lines_shows_no_product_text(bot, db, reader, monkeypatch):
    switch_off(db, SOY)
    answer(reader, monkeypatch, intent="order", product_question="price", product_skus=[SOY], reply="x", lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and price of soy milk"))
    assert orders.NO_PRODUCT_MATCH not in reply.text
    assert reply.text.startswith("Draft order")


def test_order_with_an_unpriced_sku_and_lines_shows_no_product_text(bot, db, reader, monkeypatch):
    remove_price(db, SOY)
    answer(reader, monkeypatch, intent="order", product_question="price", product_skus=[SOY], reply="x", lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and price of soy milk"))
    assert orders.NO_PRODUCT_MATCH not in reply.text
    assert reply.text.startswith("Draft order")


def test_follow_up_with_a_switched_off_sku_and_draft_shows_no_product_text(bot, db, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    switch_off(db, SOY)
    answer(reader, monkeypatch, intent="follow-up", product_question="price", product_skus=[SOY], reply="x")
    reply = run(bot.on_text(CAFE, CHAT, "price of soy milk"))
    assert orders.NO_PRODUCT_MATCH not in reply.text
    assert "Oat Milk 1L" in reply.text


def test_question_with_a_switched_off_sku_keeps_the_no_match_text(bot, db, reader, monkeypatch):
    switch_off(db, SOY)
    answer(reader, monkeypatch, intent="question", product_question="price", product_skus=[SOY], reply="x",
           lines=OAT_LINE)
    reply = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and price of soy milk"))
    assert reply.text.startswith(orders.NO_PRODUCT_MATCH)
    assert reply.order_id is not None


def test_question_with_an_unpriced_sku_keeps_the_no_match_text(bot, db, reader, monkeypatch):
    remove_price(db, SOY)
    answer(reader, monkeypatch, intent="question", product_question="price", product_skus=[SOY], reply="x")
    reply = run(bot.on_text(CAFE, CHAT, "price of soy milk"))
    assert reply.text == orders.NO_PRODUCT_MATCH


def test_current_draft_heading_is_shown_when_the_same_reply_removes_a_line(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="x",
           lines=OAT_LINE + [{"sku": WHL, "quantity": 3, "unit": "CTN12", "raw_text": "3 ctn whole milk"}])
    run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and 3 ctn whole milk"))
    switch_off(db, WHL)
    answer(reader, monkeypatch, intent="order", reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "add something else"))
    assert reply.text.startswith(CURRENT_HEADING)
    assert "unchanged" not in reply.text.lower()
    assert "We no longer sell" in reply.text


def test_current_draft_heading_is_shown_when_a_tier_price_was_raised(bot, db, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    customer = db.customer_by_telegram_id(CAFE)
    with db.pool.connection() as conn:
        conn.execute(
            "update tier_prices set unit_price = unit_price + 5 where sku = %s and tier_id = %s", (OAT, customer.tier_id)
        )
    answer(reader, monkeypatch, intent="order", reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "add something"))
    assert reply.text.startswith(CURRENT_HEADING)
    assert "unchanged" not in reply.text.lower()
    assert "33.50" in reply.text


def test_current_draft_heading_is_shown_when_nothing_changes(bot, reader, monkeypatch):
    open_draft(bot, reader, monkeypatch)
    answer(reader, monkeypatch, intent="order", reply="x", lines=[])
    reply = run(bot.on_text(CAFE, CHAT, "add something"))
    assert reply.text.startswith(CURRENT_HEADING)
