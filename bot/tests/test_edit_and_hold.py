import asyncio
from decimal import Decimal

from conftest import answer, scalar, with_line_defaults
from geco_bot import config, main

CAFE, HOTEL = -100001, -100006
CHAT = 555
OAT = "DRY-OAT-1L"
EGGS = "DRY-EGG-30"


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


def test_edit_replaces_lines_on_same_order(bot, db, reader, monkeypatch):
    capture_agent(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": OAT, "quantity": 3, "unit": "CTN12", "raw_text": "3 ctn oat milk"}],
    )
    draft = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    assert draft.order_id is not None

    calls = capture_agent(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated to 5 cartons.",
        lines=[{"sku": OAT, "quantity": 5, "unit": "CTN12", "raw_text": "5 ctn oat milk"}],
    )
    edited = run(bot.on_text(CAFE, CHAT, "make the oat milk 5"))

    assert edited.order_id == draft.order_id
    assert "5 ×" in edited.text and "$142.50" in edited.text
    assert scalar(db, "select count(*) from orders where conversation_id = (select id from conversations where telegram_chat_id = %s limit 1)", CHAT) == 1
    assert scalar(db, "select total from orders where id = %s", draft.order_id) == Decimal("142.50")
    assert scalar(db, "select count(*) from order_lines where order_id = %s and version = 1", draft.order_id) == 1
    assert scalar(db, "select quantity from order_lines where order_id = %s and version = 1", draft.order_id) == Decimal("5.00")
    prompt_text = "\n".join(p.text for p in calls[0][1] if p.text)
    assert "Current open draft order:" in prompt_text
    assert "DRY-OAT-1L | 3 | CTN12" in prompt_text


def test_question_with_draft_open_leaves_draft_unchanged(bot, db, reader, monkeypatch):
    capture_agent(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": OAT, "quantity": 3, "unit": "CTN12", "raw_text": "3 ctn oat milk"}],
    )
    draft = run(bot.on_text(CAFE, CHAT, "3 ctn oat milk"))
    total_before = scalar(db, "select total from orders where id = %s", draft.order_id)

    answer(reader, monkeypatch, intent="question", edit_draft=False, reply="Almond milk is {price:DRY-ALM-1L}.")
    reply = run(bot.on_text(CAFE, CHAT, "how much is almond milk?"))

    assert reply.order_id == draft.order_id
    assert "$" in reply.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"
    assert scalar(db, "select total from orders where id = %s", draft.order_id) == total_before
    assert scalar(db, "select quantity from order_lines where order_id = %s", draft.order_id) == Decimal("3.00")


def test_over_threshold_order_held_on_confirm_with_no_stock_deducted(bot, db, reader, monkeypatch):
    before = scalar(db, "select stock_qty from products where sku = %s", OAT)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": OAT, "quantity": 94, "unit": "CTN12", "raw_text": "94 ctn oat milk"}],
    )
    draft = run(bot.on_text(HOTEL, CHAT, "94 ctn oat milk"))
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"
    assert scalar(db, "select total from orders where id = %s", draft.order_id) == Decimal("2411.10")

    held = run(bot.on_button(HOTEL, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert held.text == main.CONFIRM_REPLIES["held"]
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "needs_review"
    assert scalar(db, "select review_reasons from orders where id = %s", draft.order_id) == ["total"]
    assert scalar(db, "select confirmed_at from orders where id = %s", draft.order_id) is None
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == before


def test_under_threshold_order_confirms(bot, db, reader, monkeypatch):
    before = scalar(db, "select stock_qty from products where sku = %s", OAT)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": OAT, "quantity": 77, "unit": "CTN12", "raw_text": "77 ctn oat milk"}],
    )
    draft = run(bot.on_text(HOTEL, CHAT, "77 ctn oat milk"))
    assert scalar(db, "select total from orders where id = %s", draft.order_id) == Decimal("1975.05")

    confirmed = run(bot.on_button(HOTEL, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert confirmed.text == f"Order {draft.order_id[:8]} confirmed\n1 item · Total $1,975.05\nThank you!"
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == before - 77

    customer = db.customer_by_telegram_id(HOTEL)
    conv_id = db.conversation_id(customer.id, CHAT)
    exact_1999 = db.create_draft(
        customer.id,
        conv_id,
        [{"sku": OAT, "quantity": Decimal("1"), "unit_code": "CTN12", "unit_price": Decimal("1999.00"), "line_total": Decimal("1999.00")}],
        Decimal("1999.00"),
    )
    assert db.confirm(exact_1999, customer.id, Decimal("2000")) == "confirmed"


def test_over_threshold_and_short_stock_carries_both_reasons(bot, db, reader, monkeypatch):
    oat_before = scalar(db, "select stock_qty from products where sku = %s", OAT)
    eggs_before = scalar(db, "select stock_qty from products where sku = %s", EGGS)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {"sku": OAT, "quantity": 94, "unit": "CTN12", "raw_text": "94 ctn oat milk"},
            {"sku": EGGS, "quantity": 8, "unit": "TRAY30", "raw_text": "8 trays eggs"},
        ],
    )
    draft = run(bot.on_text(HOTEL, CHAT, "94 ctn oat milk + 8 trays eggs"))
    held = run(bot.on_button(HOTEL, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert held.text == main.CONFIRM_REPLIES["held"]
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "needs_review"
    reasons = scalar(db, "select review_reasons from orders where id = %s", draft.order_id)
    assert set(reasons) == {"total", "stock"}
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == oat_before
    assert scalar(db, "select stock_qty from products where sku = %s", EGGS) == eggs_before


def test_double_confirm_on_held_order_returns_already_handled(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": OAT, "quantity": 94, "unit": "CTN12", "raw_text": "94 ctn oat milk"}],
    )
    draft = run(bot.on_text(HOTEL, CHAT, "94 ctn oat milk"))
    first = run(bot.on_button(HOTEL, CHAT, "confirm", draft.order_id, draft.draft_token))
    second = run(bot.on_button(HOTEL, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert first.text == main.CONFIRM_REPLIES["held"]
    assert second.text == main.ALREADY_HANDLED
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "needs_review"


def test_config_reads_review_threshold_usd(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda _path: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://example")
    monkeypatch.delenv("REVIEW_THRESHOLD_USD", raising=False)
    assert config.load_settings().review_threshold_usd == Decimal("2000")

    monkeypatch.setenv("REVIEW_THRESHOLD_USD", "1500")
    assert config.load_settings().review_threshold_usd == Decimal("1500")


def _seed_sugar_and_oat_draft(bot, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {"sku": "DRG-SGR-5K", "quantity": 2, "unit": "SACK5KG", "buyer_unit": "none", "raw_text": "2 sugar"},
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "none", "raw_text": "3 oat"},
        ],
    )
    return run(bot.on_text(CAFE, CHAT, "2 sugar and 3 oat"))


def _saved_lines(db, order_id: str):
    with db.pool.connection() as conn:
        return conn.execute(
            "select sku, quantity, unit_code from order_lines where order_id = %s and version = 1 order by line_no",
            (order_id,),
        ).fetchall()


def test_edit_with_merged_refused_line_keeps_draft_line_unchanged(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": OAT, "quantity": 6, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
            {"sku": "DRG-SGR-5K", "quantity": 2, "unit": "SACK5KG", "buyer_unit": "none", "raw_text": "2 sugar"},
        ],
    )
    edited = run(bot.on_text(CAFE, CHAT, "add 3 bottles oat"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert "Removed from your draft:" not in edited.text
    assert '"3 bottles oat": we don\'t sell Oat Milk 1L by that. We sell it by the Carton of 12.' in edited.text
    assert "Your draft is unchanged. To change anything else, send that part again." in edited.text
    assert "Updated." not in edited.text


def test_edit_with_separate_refused_line_keeps_draft_line_unchanged(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": "DRG-SGR-5K", "quantity": 2, "unit": "SACK5KG", "buyer_unit": "none", "raw_text": "2 sugar"},
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "none", "raw_text": "3 oat"},
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
        ],
    )
    edited = run(bot.on_text(CAFE, CHAT, "add 3 bottles oat"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert "Removed from your draft:" not in edited.text
    assert '"3 bottles oat": we don\'t sell Oat Milk 1L by that. We sell it by the Carton of 12.' in edited.text
    assert "Your draft is unchanged. To change anything else, send that part again." in edited.text
    assert "Updated." not in edited.text


def test_edit_with_only_refused_new_line_leaves_draft_unchanged(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Added 2 dozen itlog.",
        lines=[
            {"sku": EGGS, "quantity": 2, "unit": "TRAY30", "buyer_unit": "dozen", "raw_text": "2 dozen itlog", "product_words": "eggs"},
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "add 2 dozen itlog"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert '"2 dozen itlog": we don\'t sell Free-Range Large Eggs by that. We sell it by the Tray of 30.' in reply.text
    assert "Your draft is unchanged. To change anything else, send that part again." in reply.text
    assert "Added 2 dozen itlog." not in reply.text


def test_edit_returning_only_refused_oat_leaves_sugar_and_oat_unchanged(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "3 bottles oat"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert "Your draft is unchanged. To change anything else, send that part again." in reply.text
    assert "Removed from your draft" not in reply.text
    assert '"3 bottles oat": we don\'t sell Oat Milk 1L by that. We sell it by the Carton of 12.' in reply.text


def test_edit_with_duplicate_sku_in_draft_and_refused_line_keeps_all_lines(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "none", "raw_text": "3 oat"},
            {"sku": OAT, "quantity": 2, "unit": "CTN12", "buyer_unit": "none", "raw_text": "2 oat"},
            {"sku": "DRG-SGR-5K", "quantity": 2, "unit": "SACK5KG", "buyer_unit": "none", "raw_text": "2 sugar"},
        ],
    )
    draft = run(bot.on_text(CAFE, CHAT, "3 oat, 2 oat, 2 sugar"))
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "3 bottles oat"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
        {"sku": OAT, "quantity": Decimal("2.00"), "unit_code": "CTN12"},
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
    ]
    assert "Your draft is unchanged. To change anything else, send that part again." in reply.text


def test_mixed_edit_with_refused_line_leaves_draft_unchanged(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": "DRG-SGR-5K", "quantity": 4, "unit": "SACK5KG", "buyer_unit": "none", "raw_text": "4 sugar"},
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "none", "raw_text": "3 oat"},
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "4 sugar, 3 oat, 3 bottles oat"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert "Your draft is unchanged. To change anything else, send that part again." in reply.text


def test_refused_edit_after_draft_closed_creates_no_new_order(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    orders_before = scalar(db, "select count(*) from orders")
    output = reader.schema.model_validate(
        {
            "po_number": None,
            "intent": "order",
            "edit_draft": True,
            "reply": "Updated.",
            "lines": with_line_defaults(
                reader,
                [
                    {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
                ],
            ),
        }
    )

    async def fake_run_closing_draft(_model, _parts):
        db.cancel(draft.order_id, scalar(db, "select customer_id from orders where id = %s", draft.order_id))
        return output

    monkeypatch.setattr(reader, "run_agent", fake_run_closing_draft)
    reply = run(bot.on_text(CAFE, CHAT, "3 bottles oat"))
    assert scalar(db, "select count(*) from orders") == orders_before
    assert reply.order_id is None
    assert '"3 bottles oat": we don\'t sell Oat Milk 1L by that. We sell it by the Carton of 12.' in reply.text


def test_unknown_word_in_refused_edit_is_logged_and_asked(bot, db, reader, monkeypatch):
    draft = _seed_sugar_and_oat_draft(bot, reader, monkeypatch)
    answer(
        reader,
        monkeypatch,
        intent="order",
        edit_draft=True,
        reply="Updated.",
        lines=[
            {"sku": OAT, "quantity": 3, "unit": "CTN12", "buyer_unit": "bottle", "raw_text": "3 bottles oat"},
            {
                "sku": "NO_MATCH",
                "quantity": 1,
                "unit": "NO_MATCH",
                "raw_text": "1 box xyzzy",
                "product_words": "xyzzy",
                "customer_wants": "1 box xyzzy",
                "difference": "unknown",
                "difference_kind": "unclear",
                "question": "which_one",
                "suggestions": [OAT],
            },
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "3 bottles oat and 1 box xyzzy"))
    assert _saved_lines(db, draft.order_id) == [
        {"sku": "DRG-SGR-5K", "quantity": Decimal("2.00"), "unit_code": "SACK5KG"},
        {"sku": OAT, "quantity": Decimal("3.00"), "unit_code": "CTN12"},
    ]
    assert scalar(db, "select count(*) from word_log where order_id = %s and word = %s", draft.order_id, "xyzzy") == 1
    assert len(reply.follow_ups) == 1
    assert "Your draft is unchanged. To change anything else, send that part again." in reply.text
