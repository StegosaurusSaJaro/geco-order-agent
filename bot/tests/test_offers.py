import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg

from conftest import answer, scalar
from geco_bot import learning, main, offers, orders

CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"
EGGS = "DRY-EGG-30"
BEANS = "COF-ARB-1K"

ONE_OAT = [{"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"}]
TWO_LINES = [
    {"sku": OAT, "quantity": 2, "unit": "CTN12", "raw_text": "2 ctn oat milk"},
    {"sku": EGGS, "quantity": 1, "unit": "TRAY30", "raw_text": "1 tray eggs"},
]


def run(coro):
    return asyncio.run(coro)


def _set_cost(db, sku: str, cost: Decimal | None) -> None:
    with db.pool.connection() as conn:
        conn.execute("update products set cost = %s where sku = %s", (cost, sku))


def _insert_offer(
    db,
    sku: str,
    discount_pct: Decimal,
    *,
    start_offset: timedelta = timedelta(days=-1),
    end_offset: timedelta = timedelta(days=2),
    min_completed_orders: int = 0,
    active: bool = True,
) -> int:
    with db.pool.connection() as conn:
        row = conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)"
            " values (%s, %s, now() + %s, now() + %s, %s, %s) returning id",
            (sku, discount_pct, start_offset, end_offset, min_completed_orders, active),
        ).fetchone()
    return row["id"]


def test_bigger_offer_wins(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    small_id = _insert_offer(db, OAT, Decimal("5.00"))
    big_id = _insert_offer(db, OAT, Decimal("10.00"))

    now = datetime.now(timezone.utc)
    result = offers.best_offer(
        tier_price=Decimal("28.50"),
        cost=Decimal("18.00"),
        completed_orders=0,
        offers=[
            offers.Offer(small_id, OAT, Decimal("5.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
            offers.Offer(big_id, OAT, Decimal("10.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
        ],
        now=now,
    )
    assert result.unit_price == Decimal("25.65")
    assert result.offer is not None and result.offer.id == big_id
    assert result.saving_per_unit == Decimal("2.85")

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    assert "$25.65" in draft.text
    assert "$28.50" in draft.text
    assert "$2.85" in draft.text
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("25.65")
    assert scalar(db, "select offer_id from order_lines where order_id = %s", draft.order_id) == big_id


def test_offer_below_floor_not_applied(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("25.00"))
    _insert_offer(db, OAT, Decimal("15.00"))

    now = datetime.now(timezone.utc)
    result = offers.best_offer(
        tier_price=Decimal("28.50"),
        cost=Decimal("25.00"),
        completed_orders=5,
        offers=[
            offers.Offer(1, OAT, Decimal("15.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
        ],
        now=now,
    )
    assert result.unit_price == Decimal("28.50")
    assert result.offer is None
    assert result.saving_per_unit == Decimal("0.00")

    null_cost = offers.best_offer(
        tier_price=Decimal("28.50"),
        cost=None,
        completed_orders=5,
        offers=[
            offers.Offer(1, OAT, Decimal("10.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
        ],
        now=now,
    )
    assert null_cost.unit_price == Decimal("28.50")
    assert null_cost.offer is None

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    assert "$28.50" in draft.text
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("28.50")
    assert scalar(db, "select offer_id from order_lines where order_id = %s", draft.order_id) is None


def test_next_offer_used_when_biggest_is_below_floor(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("25.00"))
    small_id = _insert_offer(db, OAT, Decimal("5.00"))
    big_id = _insert_offer(db, OAT, Decimal("15.00"))

    now = datetime.now(timezone.utc)
    result = offers.best_offer(
        tier_price=Decimal("28.50"),
        cost=Decimal("25.00"),
        completed_orders=0,
        offers=[
            offers.Offer(small_id, OAT, Decimal("5.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
            offers.Offer(big_id, OAT, Decimal("15.00"), now - timedelta(days=1), now + timedelta(days=1), 0, True),
        ],
        now=now,
    )
    assert result.unit_price == Decimal("27.08")
    assert result.offer is not None and result.offer.id == small_id
    assert result.saving_per_unit == Decimal("1.42")

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    assert "$27.08" in draft.text
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("27.08")
    assert scalar(db, "select offer_id from order_lines where order_id = %s", draft.order_id) == small_id


def test_offer_needs_completed_orders(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    customer = db.customer_by_telegram_id(CAFE)
    completed = scalar(
        db,
        "select count(*) from orders where customer_id = %s and status in ('confirmed', 'fulfilled')",
        customer.id,
    )
    _insert_offer(db, OAT, Decimal("10.00"), min_completed_orders=completed + 1)

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    under = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert scalar(db, "select unit_price from order_lines where order_id = %s", under.order_id) == Decimal("28.50")
    assert scalar(db, "select offer_id from order_lines where order_id = %s", under.order_id) is None

    run(bot.on_button(CAFE, CHAT, "cancel", under.order_id))

    with db.pool.connection() as conn:
        conn.execute("update offers set min_completed_orders = %s where sku = %s", (completed, OAT))

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    eligible = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert scalar(db, "select unit_price from order_lines where order_id = %s", eligible.order_id) == Decimal("25.65")


def test_inactive_or_future_offer_ignored():
    now = datetime.now(timezone.utc)
    inactive = offers.Offer(1, OAT, Decimal("10.00"), now - timedelta(days=1), now + timedelta(days=1), 0, False)
    future = offers.Offer(2, OAT, Decimal("15.00"), now + timedelta(hours=1), now + timedelta(days=2), 0, True)
    ended = offers.Offer(3, OAT, Decimal("20.00"), now - timedelta(days=2), now, 0, True)

    result = offers.best_offer(
        tier_price=Decimal("28.50"),
        cost=Decimal("18.00"),
        completed_orders=10,
        offers=[inactive, future, ended],
        now=now,
    )
    assert result.unit_price == Decimal("28.50")
    assert result.offer is None
    assert result.saving_per_unit == Decimal("0.00")


def test_ended_offer_makes_confirm_stale(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))
    stock_before = scalar(db, "select stock_qty from products where sku = %s", OAT)

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("25.65")

    with db.pool.connection() as conn:
        conn.execute(
            "update offers set starts_at = now() - interval '2 days', ends_at = now() - interval '1 second' where id = %s",
            (offer_id,),
        )

    stale_reply = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert stale_reply.text.startswith(main.STALE_DRAFT_REPLY)
    assert "$28.50" in stale_reply.text
    assert stale_reply.draft_token != draft.draft_token
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == stock_before

    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", stale_reply.order_id, stale_reply.draft_token))
    assert "confirmed" in confirmed.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"


def test_new_offer_makes_confirm_stale(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    stock_before = scalar(db, "select stock_qty from products where sku = %s", OAT)

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("28.50")

    _insert_offer(db, OAT, Decimal("10.00"))

    stale_reply = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert stale_reply.text.startswith(main.STALE_DRAFT_REPLY)
    assert "$25.65" in stale_reply.text
    assert stale_reply.draft_token != draft.draft_token
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == stock_before


def test_adding_a_line_keeps_offer_price(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    _set_cost(db, EGGS, Decimal("6.00"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))

    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    msg_id = db.save_message(conv_id, "in", "customer", "text", "2 ctn gatas")
    log_id = db.log_words(
        msg_id,
        customer.id,
        None,
        [{"word": "gatas", "quantity": Decimal("2"), "buyer_unit": "none", "question_kind": "did_you_mean", "offered_skus": [OAT]}],
    )[0]["id"]
    first = run(bot.on_button(CAFE, CHAT, "word", str(log_id), OAT))
    assert "$25.65" in first.text
    assert scalar(db, "select unit_price from order_lines where order_id = %s and sku = %s", first.order_id, OAT) == Decimal("25.65")

    msg_id_2 = db.save_message(conv_id, "in", "customer", "text", "1 tray itlog")
    log_id_2 = db.log_words(
        msg_id_2,
        customer.id,
        first.order_id,
        [{"word": "itlog", "quantity": Decimal("1"), "buyer_unit": "none", "question_kind": "did_you_mean", "offered_skus": [EGGS]}],
    )[0]["id"]
    second = run(bot.on_button(CAFE, CHAT, "word", str(log_id_2), EGGS))

    assert second.order_id == first.order_id
    assert "$25.65" in second.text
    assert scalar(db, "select unit_price from order_lines where order_id = %s and sku = %s", first.order_id, OAT) == Decimal("25.65")
    assert scalar(db, "select offer_id from order_lines where order_id = %s and sku = %s", first.order_id, OAT) == offer_id


def test_confirm_locks_products_in_sku_order(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    _set_cost(db, EGGS, Decimal("6.00"))
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=TWO_LINES)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and 1 tray eggs"))
    customer = db.customer_by_telegram_id(CAFE)

    with psycopg.connect(db.pool.conninfo) as holder:
        holder.execute("select 1 from products where sku = %s for update", (OAT,))
        locked = None
        try:
            with psycopg.connect(db.pool.conninfo) as probe:
                probe.execute("set lock_timeout = '50ms'")
                try:
                    probe.execute(
                        "select sku from products where sku = any(%s) order by sku for update",
                        ([OAT, EGGS],),
                    )
                except psycopg.errors.LockNotAvailable:
                    locked = True
        finally:
            holder.commit()
    assert locked is True

    executed_sql: list[str] = []
    orig_conn = db.pool.connection

    class RecordingConn:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            conn = self._inner.__enter__()
            orig_execute = conn.execute

            def wrapped_execute(sql, params=None, *args, **kwargs):
                if isinstance(sql, str):
                    executed_sql.append(" ".join(sql.lower().split()))
                return orig_execute(sql, params, *args, **kwargs) if params is not None else orig_execute(sql, *args, **kwargs)

            conn.execute = wrapped_execute
            return conn

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

    monkeypatch.setattr(db.pool, "connection", lambda: RecordingConn(orig_conn()))
    outcome = db.confirm(draft.order_id, customer.id, expected_token=draft.draft_token)
    assert outcome == "confirmed"
    assert any(
        "from products" in sql and "order by" in sql and "sku" in sql and "for update" in sql
        for sql in executed_sql
    )


def test_switched_off_product_rest_of_draft_confirms(bot, db, reader, monkeypatch):
    oat_before = scalar(db, "select stock_qty from products where sku = %s", OAT)
    eggs_before = scalar(db, "select stock_qty from products where sku = %s", EGGS)
    oat_name = scalar(db, "select name from products where sku = %s", OAT)
    eggs_name = scalar(db, "select name from products where sku = %s", EGGS)

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=TWO_LINES)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and 1 tray eggs"))

    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (EGGS,))

    stale_reply = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert stale_reply.text.startswith(main.STALE_DRAFT_REPLY)
    assert stale_reply.order_id == draft.order_id
    assert stale_reply.draft_token is not None
    assert oat_name in stale_reply.text
    assert eggs_name in stale_reply.text
    assert f". {eggs_name}" not in stale_reply.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"

    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", stale_reply.order_id, stale_reply.draft_token))
    assert "confirmed" in confirmed.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"
    assert scalar(db, "select stock_qty from products where sku = %s", OAT) == oat_before - Decimal("2.00")
    assert scalar(db, "select stock_qty from products where sku = %s", EGGS) == eggs_before


def test_reshown_draft_confirms_first_tap(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("25.65")

    with db.pool.connection() as conn:
        conn.execute(
            "update offers set starts_at = now() - interval '2 days', ends_at = now() - interval '1 second' where id = %s",
            (offer_id,),
        )

    answer(reader, monkeypatch, intent="chit-chat", reply="Hello!", lines=[])
    reshown = run(bot.on_text(CAFE, CHAT, "hello"))
    assert "$28.50" in reshown.text

    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", reshown.order_id, reshown.draft_token))
    assert "confirmed" in confirmed.text
    assert "$57.00" in confirmed.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"
    assert scalar(db, "select unit_price from order_lines where order_id = %s", draft.order_id) == Decimal("28.50")


def test_removed_product_named_as_no_longer_sold(bot, db, reader, monkeypatch):
    eggs_name = scalar(db, "select name from products where sku = %s", EGGS)
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=TWO_LINES)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk and 1 tray eggs"))

    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (EGGS,))

    stale_reply = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))

    assert orders.no_longer_sold_text([eggs_name]) in stale_reply.text
    assert "I couldn't match:" not in stale_reply.text
    assert "check the product names" not in stale_reply.text


def test_word_choice_names_removed_product(bot, db, reader, monkeypatch):
    soy = "DRY-SOY-1L"
    eggs_name = scalar(db, "select name from products where sku = %s", EGGS)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            *TWO_LINES,
            {
                "sku": "NO_MATCH",
                "quantity": 1,
                "unit": "CTN12",
                "raw_text": "1 ctn soya",
                "product_words": "soya",
                "customer_wants": "soya",
                "question": "did_you_mean",
                "buyer_unit": "carton",
                "suggestions": [soy],
            },
        ],
    )
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk, 1 tray eggs, 1 ctn soya"))
    log_id = scalar(db, "select id from word_log where order_id = %s limit 1", draft.order_id)

    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (EGGS,))

    reply = run(bot.on_button(CAFE, CHAT, learning.WORD_CALLBACK, str(log_id), soy))

    assert reply.order_id == draft.order_id
    assert orders.no_longer_sold_text([eggs_name]) in reply.text
    assert scalar(db, "select count(*) from order_lines where order_id = %s and sku = %s", draft.order_id, EGGS) == 0
    assert scalar(db, "select count(*) from order_lines where order_id = %s and sku = %s", draft.order_id, soy) == 1


def test_all_lines_removed_cancels_draft(bot, db, reader, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    eggs_name = scalar(db, "select name from products where sku = %s", EGGS)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[{"sku": EGGS, "quantity": 1, "unit": "TRAY30", "raw_text": "1 tray eggs"}],
    )
    draft = run(bot.on_text(CAFE, CHAT, "1 tray eggs"))

    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (EGGS,))

    answer(reader, monkeypatch, intent="chit-chat", reply="Hello!", lines=[])
    reminder = run(bot.on_text(CAFE, CHAT, "hello"))

    assert reminder.order_id is None
    assert reminder.draft_token is None
    assert main.OPEN_DRAFT_REMINDER not in reminder.text
    assert orders.no_longer_sold_text([eggs_name]) in reminder.text
    assert main.RESEND_ORDER_REPLY in reminder.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "cancelled"
    assert scalar(db, "select count(*) from orders where customer_id = %s and status = 'draft'", customer.id) == 0
    assert run(bot.on_button(CAFE, CHAT, "cancel", draft.order_id)).text == main.ALREADY_HANDLED


def test_render_uses_one_pricing_read(bot, db, reader, monkeypatch):
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_offer(db, OAT, Decimal("10.00"))

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))

    orig_price_and_stock = db.price_and_stock
    orig_reprice = db.reprice_draft
    after_reprice = False

    def tracked_reprice(order_id, customer_id, tier_id):
        nonlocal after_reprice
        result = orig_reprice(order_id, customer_id, tier_id)
        after_reprice = True
        return result

    def shifted_price_and_stock(tier_id, skus, conn=None, customer_id=None):
        products = orig_price_and_stock(tier_id, skus, conn=conn, customer_id=customer_id)
        if after_reprice and conn is None and OAT in products:
            products[OAT]["unit_price"] = Decimal("28.50")
            products[OAT]["offer_id"] = None
            products[OAT]["saving_per_unit"] = Decimal("0.00")
        return products

    monkeypatch.setattr(db, "reprice_draft", tracked_reprice)
    monkeypatch.setattr(db, "price_and_stock", shifted_price_and_stock)

    answer(reader, monkeypatch, intent="chit-chat", reply="Hello!", lines=[])
    reshown = run(bot.on_text(CAFE, CHAT, "hello"))

    assert "$25.65" in reshown.text
    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", reshown.order_id, reshown.draft_token))
    assert "confirmed" in confirmed.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"


def test_stale_confirm_all_unpriced_drops_stale_heading(bot, db, reader, monkeypatch):
    from geco_bot.main import RESEND_ORDER_REPLY, STALE_DRAFT_REPLY

    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=ONE_OAT)
    draft = run(bot.on_text(CAFE, CHAT, "2 ctn oat milk"))
    assert draft.order_id is not None
    oat_name = scalar(db, "select name from products where sku = %s", OAT)

    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (OAT,))

    try:
        reply = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
        assert reply.order_id is None
        assert STALE_DRAFT_REPLY not in reply.text
        assert orders.no_longer_sold_text([oat_name]) in reply.text
        assert RESEND_ORDER_REPLY in reply.text
        assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "cancelled"
    finally:
        with db.pool.connection() as conn:
            conn.execute("update products set active = true where sku = %s", (OAT,))
