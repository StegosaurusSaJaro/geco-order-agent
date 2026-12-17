import asyncio
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

from conftest import scalar
from geco_bot import followups, main
from geco_bot.team import store

CAFE = -100001
CAFE2 = -100002
CHAT = 555
CHAT2 = 666
OAT = "DRY-OAT-1L"
ALMOND = "DRY-ALM-1L"
OLD_OAT_PRICE = Decimal("20.00")
OLD_ALMOND_PRICE = Decimal("25.00")


def run(coro):
    return asyncio.run(coro)


def _past_order(db, customer, lines, status="confirmed"):
    conv = db.conversation_id(customer.id, CHAT)
    with db.pool.connection() as conn, conn.transaction():
        order_id = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at)"
            " values (%s, %s, %s, 'text', 0, now()) returning id::text",
            (customer.id, conv, status),
        ).fetchone()["id"]
        for line_no, (sku, quantity, price) in enumerate(lines, start=1):
            conn.execute(
                "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
                " select %s, 1, %s, sku, %s, unit_code, %s, %s * %s from products where sku = %s",
                (order_id, line_no, quantity, price, price, quantity, sku),
            )
    return order_id


def _drafts(db, customer):
    with db.pool.connection() as conn:
        return conn.execute(
            "select id::text from orders where customer_id = %s and status = 'draft'", (customer.id,)
        ).fetchall()


def _draft_lines(db, order_id):
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select sku, quantity, unit_code, unit_price, offer_id from order_lines"
            " where order_id = %s order by line_no",
            (order_id,),
        ).fetchall()
    return rows


def _tier_price(db, customer, sku):
    return scalar(db, "select unit_price from tier_prices where sku = %s and tier_id = %s", sku, customer.tier_id)


def _stock(db):
    with db.pool.connection() as conn:
        return conn.execute("select sku, stock_qty from products order by sku").fetchall()


def _setup(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    follow_up_id = store.insert_follow_up(db, customer.id, None, "reminder")
    return customer, follow_up_id


def test_reminder_has_button_and_offer_does_not(db):
    reminder = followups.follow_up_markup("reminder", 7).inline_keyboard[0]
    assert [b.callback_data for b in reminder] == [followups.stop_callback(7), followups.reorder_callback(7)]
    assert reminder[1].text == followups.REORDER_BUTTON_TEXT
    offer = followups.follow_up_markup("offer", 7).inline_keyboard[0]
    assert [b.callback_data for b in offer] == [followups.stop_callback(7)]


def test_draft_uses_todays_price_and_exact_quantities(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE), (ALMOND, Decimal("2"), OLD_ALMOND_PRICE)])

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    (draft,) = _drafts(db, customer)
    assert reply.order_id == draft["id"]
    assert reply.draft_token
    assert followups.REORDER_HEADING in reply.text
    lines = _draft_lines(db, draft["id"])
    assert [(r["sku"], r["quantity"], r["unit_code"]) for r in lines] == [
        (OAT, Decimal("3"), "CTN12"),
        (ALMOND, Decimal("2"), "CTN12"),
    ]
    assert lines[0]["unit_price"] == _tier_price(db, customer, OAT) != OLD_OAT_PRICE
    assert lines[1]["unit_price"] == _tier_price(db, customer, ALMOND) != OLD_ALMOND_PRICE
    assert scalar(db, "select total from orders where id = %s::uuid", draft["id"]) == sum(
        r["unit_price"] * r["quantity"] for r in lines
    )


def test_offer_valid_now_is_applied(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])
    with db.pool.connection() as conn:
        conn.execute("update products set cost = 18.00 where sku = %s", (OAT,))
        offer_id = conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)"
            " values (%s, 10, now() - interval '1 day', now() + interval '2 days', 0, true) returning id",
            (OAT,),
        ).fetchone()["id"]

    run(bot.on_followup_reorder(CAFE, CHAT, fid))

    (draft,) = _drafts(db, customer)
    (line,) = _draft_lines(db, draft["id"])
    assert line["offer_id"] == offer_id
    assert line["unit_price"] == (_tier_price(db, customer, OAT) * Decimal("0.90")).quantize(Decimal("0.01"))


def test_inactive_product_is_left_out_and_named(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE), (ALMOND, Decimal("2"), OLD_ALMOND_PRICE)])
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (ALMOND,))
    almond_name = scalar(db, "select name from products where sku = %s", ALMOND)

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    (draft,) = _drafts(db, customer)
    assert [r["sku"] for r in _draft_lines(db, draft["id"])] == [OAT]
    assert f"We no longer sell {almond_name}" in reply.text


def test_nothing_still_sold_makes_no_draft(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(ALMOND, Decimal("2"), OLD_ALMOND_PRICE)])
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (ALMOND,))

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    assert followups.REORDER_NOTHING_SOLD_TEXT in reply.text
    assert reply.order_id is None
    assert _drafts(db, customer) == []


def test_no_earlier_order(bot, db):
    customer, fid = _setup(db)
    with db.pool.connection() as conn:
        conn.execute("update orders set status = 'cancelled' where customer_id = %s", (customer.id,))

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    assert reply.text == followups.REORDER_NO_ORDER_TEXT
    assert _drafts(db, customer) == []


def test_open_draft_is_shown_unchanged(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])
    conv = db.conversation_id(customer.id, CHAT)
    existing = db.create_draft(
        customer.id,
        conv,
        [{"sku": ALMOND, "quantity": Decimal("5"), "unit_code": "CTN12",
          "unit_price": _tier_price(db, customer, ALMOND), "line_total": _tier_price(db, customer, ALMOND) * 5}],
        _tier_price(db, customer, ALMOND) * 5,
    )

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    assert _drafts(db, customer) == [{"id": existing}]
    assert [(r["sku"], r["quantity"]) for r in _draft_lines(db, existing)] == [(ALMOND, Decimal("5"))]
    assert reply.order_id == existing
    assert main.OPEN_DRAFT_REMINDER in reply.text


def test_two_taps_make_one_draft(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])

    first = run(bot.on_followup_reorder(CAFE, CHAT, fid))
    second = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    (draft,) = _drafts(db, customer)
    assert first.order_id == second.order_id == draft["id"]
    assert len(_draft_lines(db, draft["id"])) == 1


def test_another_accounts_button_is_refused(bot, db):
    customer, fid = _setup(db)
    other = db.customer_by_telegram_id(CAFE2)
    db.conversation_id(other.id, CHAT2)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])
    _past_order(db, other, [(ALMOND, Decimal("2"), OLD_ALMOND_PRICE)])

    assert run(bot.on_followup_reorder(CAFE2, CHAT2, fid)) is None
    assert run(bot.on_followup_reorder(CAFE, CHAT2, fid)) is None
    assert _drafts(db, customer) == []
    assert _drafts(db, other) == []


def test_offer_follow_up_is_refused(bot, db):
    customer, _ = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])
    with db.pool.connection() as conn:
        offer_id = conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)"
            " values (%s, 10, now(), now() + interval '2 days', 0, true) returning id",
            (OAT,),
        ).fetchone()["id"]
    offer_fid = store.insert_follow_up(db, customer.id, offer_id, "offer")

    assert run(bot.on_followup_reorder(CAFE, CHAT, offer_fid)) is None
    assert _drafts(db, customer) == []


def test_no_stock_moves_before_confirm(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE), (ALMOND, Decimal("2"), OLD_ALMOND_PRICE)])
    before = _stock(db)

    reply = run(bot.on_followup_reorder(CAFE, CHAT, fid))

    after = _stock(db)
    assert after == before
    assert scalar(db, "select status::text from orders where id = %s::uuid", reply.order_id) == "draft"


def test_handler_replies_with_confirm_button(bot, db):
    customer, fid = _setup(db)
    _past_order(db, customer, [(OAT, Decimal("3"), OLD_OAT_PRICE)])
    handler = next(
        h for h in main.build_app("000000:TEST_TOKEN", bot).handlers[0]
        if getattr(h, "pattern", None) is not None and h.pattern.match(followups.reorder_callback(fid))
    )
    assert handler.pattern.match(followups.REORDER_CALLBACK) is None
    query = SimpleNamespace(
        data=followups.reorder_callback(fid),
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=CHAT, reply_text=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=CAFE), callback_query=query)

    run(handler.callback(update, None))

    query.edit_message_reply_markup.assert_not_awaited()
    kwargs = query.message.reply_text.await_args.kwargs
    assert kwargs["reply_markup"].inline_keyboard[0][0].callback_data.startswith("confirm:")
