import asyncio
from decimal import Decimal

from conftest import answer, scalar
from geco_bot import main, onboarding
from geco_bot.orders import fill_placeholders

CAFE, RESTAURANT, HOTEL = -100001, -100003, -100006
CHAT = 555
OAT = "DRY-OAT-1L"


def run(coro):
    return asyncio.run(coro)


def oat_order(reader, monkeypatch, quantity=3):
    answer(reader, monkeypatch, intent="order", reply="Got it.",
           lines=[{"sku": OAT, "quantity": quantity, "unit": "CTN12", "raw_text": f"{quantity} ctn oat milk"}])


def test_price_comes_from_the_senders_tier(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch, quantity=1)
    prices = []
    for user in (CAFE, RESTAURANT, HOTEL):
        reply = run(bot.on_text(user, CHAT, "1 ctn oat milk"))
        prices.append(scalar(db, "select unit_price from order_lines where order_id = %s", reply.order_id))
    expected = [scalar(db, "select unit_price from tier_prices where tier_id = %s and sku = %s", t, OAT) for t in (1, 2, 3)]
    assert prices == expected
    assert prices[0] == Decimal("28.50") and prices[2] == Decimal("25.65")


def test_placeholders_filled_and_unknown_sku_removed():
    facts = {("price", OAT): "$28.50 per Carton of 12", ("stock", OAT): "120 x Carton of 12"}
    text = fill_placeholders("Oat milk is ${price:DRY-OAT-1L}, we have {stock:DRY-OAT-1L}. Kale is {price:VEG-KAL-1K}.", facts)
    assert "$28.50 per Carton of 12" in text and "$$" not in text
    assert "120 x Carton of 12" in text
    assert "{" not in text and "VEG-KAL" not in text


def test_price_question_answered_at_each_tier(bot, reader, monkeypatch):
    answer(reader, monkeypatch, intent="question", reply="Oat milk is {price:DRY-OAT-1L}.")
    assert "$28.50" in run(bot.on_text(CAFE, CHAT, "how much is oat milk")).text
    assert "$25.65" in run(bot.on_text(HOTEL, CHAT, "how much is oat milk")).text


def test_line_with_wrong_unit_is_dropped_and_named(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=[
        {"sku": "DRG-FLR-5K", "quantity": 2, "unit": "TRAY30", "raw_text": "2 trays flour"},
        {"sku": OAT, "quantity": 3, "unit": "CTN12", "raw_text": "3 ctn oat milk"},
    ])
    reply = run(bot.on_text(CAFE, CHAT, "2 trays flour + 3 ctn oat milk"))
    assert '"2 trays flour": we don\'t sell Unbleached Bread Flour by that. We sell it by the 5 kg Sack.' in reply.text
    assert "I couldn't match" not in reply.text
    assert scalar(db, "select count(*) from order_lines where order_id = %s", reply.order_id) == 1


def test_double_confirm_saves_once_and_deducts_once(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch, quantity=3)
    before = scalar(db, "select stock_qty from products where sku = %s", OAT)
    draft = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    first = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
    second = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert first.text == f"Order {draft.order_id[:8]} confirmed\n1 item · Total $85.50\nThank you!"
    assert second.text == main.ALREADY_HANDLED
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == before - 3
    assert scalar(db, "select count(*) from order_messages where order_id = %s", draft.order_id) == 6


def test_short_stock_is_marked_and_held_on_confirm(bot, db, reader, monkeypatch):
    answer(reader, monkeypatch, intent="order", reply="Got it.",
           lines=[{"sku": "DRY-EGG-30", "quantity": 8, "unit": "TRAY30", "raw_text": "8 trays eggs"}])
    draft = run(bot.on_text(CAFE, CHAT, "8 trays eggs"))
    assert "⚠️ Only 5 available" in draft.text
    held = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert held.text == main.CONFIRM_REPLIES["held"]
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "needs_review"
    assert scalar(db, "select review_reasons from orders where id = %s", draft.order_id) == ["stock"]
    assert scalar(db, "select stock_qty from products where sku = 'DRY-EGG-30'") == Decimal("5.00")


def test_cancel_works_once(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    draft = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    assert run(bot.on_button(CAFE, CHAT, "cancel", draft.order_id)).text == main.CANCELLED
    assert run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id)).text == main.ALREADY_HANDLED
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "cancelled"


def test_model_failure_gets_retry_reply_and_no_order(bot, db, reader, monkeypatch):
    calls = []

    async def failing(model, _prompt):
        calls.append(model)
        raise RuntimeError("503 UNAVAILABLE")

    monkeypatch.setattr(reader, "run_agent", failing)
    orders_before = scalar(db, "select count(*) from orders")
    reply = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    assert reply.text == main.READ_FAILED and reply.order_id is None
    assert calls == ["primary-model", "fallback-model"]
    assert scalar(db, "select count(*) from orders") == orders_before
    assert scalar(db, "select body from messages where author = 'bot' order by created_at desc limit 1") == main.READ_FAILED


def test_unknown_sender_stores_nothing(bot, db, reader, monkeypatch):
    oat_order(reader, monkeypatch)
    calls = []
    orig_read = reader.read

    async def spy_read(*args, **kwargs):
        calls.append(args)
        return await orig_read(*args, **kwargs)

    monkeypatch.setattr(reader, "read", spy_read)
    counts = "select (select count(*) from messages) + (select count(*) from conversations) + (select count(*) from orders)"
    before = scalar(db, counts)
    reply = run(bot.on_text(424242, CHAT, "3 ctn oat milk"))
    assert reply.text == onboarding.WELCOME
    assert scalar(db, counts) == before
    assert scalar(db, "select count(*) from signups where telegram_user_id = %s and status = 'collecting'", 424242) == 1
    assert calls == []

    group_reply = run(bot.on_text(424243, -9001, "3 ctn oat milk"))
    assert group_reply.text == onboarding.GROUP_SIGNUP_REPLY
    assert scalar(db, counts) == before
    assert scalar(db, "select count(*) from signups where telegram_user_id = %s", 424243) == 0
    assert calls == []


def test_refused_weight_order_saves_nothing_and_drops_ai_sentence(bot, db, reader, monkeypatch):
    orders_before = scalar(db, "select count(*) from orders")
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="I have added 5 kg asukal puti to your draft order.",
        lines=[
            {
                "sku": "DRG-SGR-5K",
                "quantity": 5,
                "unit": "SACK5KG",
                "buyer_unit": "weight",
                "raw_text": "5 kg asukal puti",
                "product_words": "caster sugar",
            }
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "5 kg asukal puti"))
    assert reply.order_id is None
    assert scalar(db, "select count(*) from orders") == orders_before
    assert '"5 kg asukal puti": we don\'t sell Fine Caster Sugar by that. We sell it by the 5 kg Sack.' in reply.text
    assert "I have added" not in reply.text


def test_allowed_container_equivalents_charged_and_bottle_oat_refused(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Added.",
        lines=[
            {
                "sku": OAT,
                "quantity": 3,
                "unit": "CTN12",
                "buyer_unit": "bottle",
                "raw_text": "3 bottles oatside",
                "product_words": "oat milk",
            },
            {
                "sku": OAT,
                "quantity": 3,
                "unit": "CTN12",
                "buyer_unit": "case",
                "raw_text": "3 cases oatside",
                "product_words": "oat milk",
            },
            {
                "sku": "DRG-SGR-5K",
                "quantity": 2,
                "unit": "SACK5KG",
                "buyer_unit": "bag",
                "raw_text": "2 bags asukal puti",
                "product_words": "caster sugar",
            },
            {
                "sku": "SAU-HNY-1L",
                "quantity": 5,
                "unit": "BTL",
                "buyer_unit": "bottle",
                "raw_text": "5 bottles honey",
            },
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "3 bottles oatside, 3 cases oatside, 2 bags asukal puti, 5 bottles honey"))
    assert reply.order_id is not None
    with db.pool.connection() as conn:
        saved = conn.execute(
            "select sku, quantity, unit_code from order_lines where order_id = %s order by line_no",
            (reply.order_id,),
        ).fetchall()
    assert saved == [
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": "SAU-HNY-1L", "quantity": Decimal("5.00"), "unit_code": "BTL"},
    ]
    assert '"3 bottles oatside": we don\'t sell Oat Milk 1L by that. We sell it by the Carton of 12.' in reply.text
    assert "Added." not in reply.text


def test_mixed_order_charges_carton_and_refuses_weight(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="I have added your items.",
        lines=[
            {
                "sku": OAT,
                "quantity": 3,
                "unit": "CTN12",
                "buyer_unit": "carton",
                "raw_text": "3 cartons oat",
            },
            {
                "sku": "DRG-SGR-5K",
                "quantity": 5,
                "unit": "SACK5KG",
                "buyer_unit": "weight",
                "raw_text": "5 kg sugar",
            },
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "3 cartons oat and 5 kg sugar"))
    assert reply.order_id is not None
    with db.pool.connection() as conn:
        saved = conn.execute(
            "select sku, quantity, unit_code from order_lines where order_id = %s order by line_no",
            (reply.order_id,),
        ).fetchall()
    assert saved == [{"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"}]
    assert '"5 kg sugar": we don\'t sell Fine Caster Sugar by that. We sell it by the 5 kg Sack.' in reply.text
    assert "I couldn't match" not in reply.text
    assert "I have added" not in reply.text


def test_many_refused_lines_capped_under_telegram_limit(bot, reader, monkeypatch):
    skus = list(reader.catalog_by_sku.values())
    good = [
        {"sku": p["sku"], "quantity": 1, "unit": p["unit_code"], "buyer_unit": "none", "raw_text": f"1 {p['name']}"}
        for p in skus[:5]
    ]
    refused = [
        {"sku": p["sku"], "quantity": 1, "unit": p["unit_code"], "buyer_unit": "part", "raw_text": f"1 part {p['name']}"}
        for p in skus[5:40]
    ]
    answer(reader, monkeypatch, intent="order", reply="Added.", lines=good + refused)
    reply = run(bot.on_text(CAFE, CHAT, "long mixed order"))
    assert len(reply.text) < 4096
    assert reply.text.count("We sell it by the ") == 5
    assert "And 30 more items we don't sell by the unit you asked for." in reply.text


def test_fractional_wrong_unit_refused_with_unit_sentence(bot, db, reader, monkeypatch):
    orders_before = scalar(db, "select count(*) from orders")
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Added.",
        lines=[
            {
                "sku": "DRY-EGG-30",
                "quantity": 0.5,
                "unit": "TRAY30",
                "buyer_unit": "part",
                "raw_text": "half egg",
            }
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "half egg"))
    assert reply.order_id is None
    assert scalar(db, "select count(*) from orders") == orders_before
    assert '"half egg": we don\'t sell Free-Range Large Eggs by that. We sell it by the Tray of 30.' in reply.text
    assert "whole units only" not in reply.text
