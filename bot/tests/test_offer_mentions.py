import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace
from decimal import Decimal

import psycopg
import pytest

from conftest import answer, scalar
from geco_bot import main, orders
from geco_bot.db import Database

CAFE, CAFE2 = -100001, -100002
CHAT, CHAT2 = 555, 666
OAT, WHL, ALM, SOY = "DRY-OAT-1L", "DRY-WHL-1L", "DRY-ALM-1L", "DRY-SOY-1L"
EGG = "DRY-EGG-30"
LINE_START = "Also on offer for you:"
COST = Decimal("10.00")


def run(coro):
    return asyncio.run(coro)


def set_costs(db, skus, cost=COST):
    with db.pool.connection() as conn:
        conn.execute("update products set cost = %s where sku = any(%s)", (cost, list(skus)))


def add_offer(db, sku, pct="20.00", start=timedelta(days=-1), end=timedelta(days=5), minimum=0, active=True):
    with db.pool.connection() as conn:
        return conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)"
            " values (%s, %s, now() + %s, now() + %s, %s, %s) returning id",
            (sku, Decimal(pct), start, end, minimum, active),
        ).fetchone()["id"]


def egg_order(reader, monkeypatch, edit=False, sku=EGG, quantity=2):
    answer(reader, monkeypatch, intent="order", edit_draft=edit, reply="Got it.",
           lines=[{"sku": sku, "quantity": quantity, "unit": "TRAY30" if sku == EGG else "CTN12", "raw_text": f"{quantity} trays eggs" if sku == EGG else f"{quantity} ctn oat milk"}])


def send(bot, user=CAFE, chat=CHAT):
    return run(bot.on_text(user, chat, "order"))


def customer_id(db, user=CAFE):
    return db.customer_by_telegram_id(user).id


def mentions(db):
    return scalar(db, "select count(*) from offer_mentions")


def forget_history(db, user=CAFE):
    with db.pool.connection() as conn:
        conn.execute(
            "update orders set status = 'cancelled' where customer_id = %s::uuid and status in ('confirmed', 'fulfilled')",
            (customer_id(db, user),),
        )


def bought(db, user, sku):
    cid = customer_id(db, user)
    conv = db.conversation_id(cid, 999)
    with db.pool.connection() as conn:
        order = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at)"
            " values (%s::uuid, %s::uuid, 'confirmed', 'text', 28.50, now()) returning id",
            (cid, conv),
        ).fetchone()
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
            " select %s, 1, 1, sku, 1, unit_code, 28.50, 28.50 from products where sku = %s",
            (order["id"], sku),
        )


def test_new_order_and_edit_name_the_offer(bot, db, reader, monkeypatch):
    set_costs(db, [OAT, WHL])
    egg_order(reader, monkeypatch)
    first = send(bot)
    assert LINE_START not in first.text
    add_offer(db, OAT, "10.00")
    egg_order(reader, monkeypatch, edit=True, quantity=3)
    edited = send(bot)
    assert edited.order_id == first.order_id
    unit = scalar(db, "select u.name from products p join units_of_measure u on u.code = p.unit_code where p.sku = %s", OAT)
    assert f"Also on offer for you: Oat Milk 1L ({unit}), 10% off at $25.65 until " in edited.text
    add_offer(db, WHL, "20.00")
    egg_order(reader, monkeypatch, sku=EGG, quantity=1)
    other = send(bot, CAFE2, CHAT2)
    assert LINE_START in other.text
    assert other.text.index(LINE_START) < other.text.index("Tap Confirm to place it or Cancel to drop it.")
    assert other.text.endswith("\n\nTap Confirm to place it or Cancel to drop it.")


def test_printed_example_with_two_offers(bot, db, reader, monkeypatch):
    set_costs(db, [OAT, WHL, ALM])
    add_offer(db, OAT, "15.00")
    add_offer(db, WHL, "20.00")
    forget_history(db)
    egg_order(reader, monkeypatch)
    text = send(bot).text
    print(text)
    line = next(row for row in text.split("\n") if row.startswith(LINE_START))
    assert re.fullmatch(
        r"Also on offer for you: .+ \(.+\), 20% off at \$\d+\.\d\d until \d{4}-\d\d-\d\d; .+ \(.+\), 15% off at \$\d+\.\d\d until \d{4}-\d\d-\d\d\.",
        line,
    )


def test_mentioned_price_is_the_price_charged(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT, "10.00")
    egg_order(reader, monkeypatch)
    text = send(bot).text
    price = Decimal(re.search(r"10% off at \$(\d+\.\d\d)", text).group(1))
    egg_order(reader, monkeypatch, sku=OAT, quantity=1)
    ordered = send(bot)
    assert scalar(db, "select unit_price from order_lines where order_id = %s", ordered.order_id) == price


REFUSALS = {
    "inactive": dict(active=False),
    "before_start": dict(start=timedelta(days=1)),
    "after_end": dict(start=timedelta(days=-3), end=timedelta(days=-1)),
    "too_few_orders": dict(minimum=100),
}


@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_refused_offers_are_not_mentioned(bot, db, reader, monkeypatch, case):
    set_costs(db, [OAT])
    add_offer(db, OAT, **REFUSALS[case])
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_under_the_price_floor_is_not_mentioned(bot, db, reader, monkeypatch):
    set_costs(db, [OAT], Decimal("27.00"))
    add_offer(db, OAT, "20.00")
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_no_cost_is_not_mentioned(bot, db, reader, monkeypatch):
    with db.pool.connection() as conn:
        conn.execute("update products set cost = null where sku = %s", (OAT,))
    add_offer(db, OAT)
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_product_already_in_the_draft_is_not_mentioned(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    egg_order(reader, monkeypatch, sku=OAT)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


@pytest.mark.parametrize("change", [
    "update products set active = false where sku = 'DRY-OAT-1L'",
    "update products set stock_qty = 0 where sku = 'DRY-OAT-1L'",
    "delete from tier_prices where sku = 'DRY-OAT-1L' and tier_id = 1",
])
def test_unsellable_product_is_not_mentioned(bot, db, reader, monkeypatch, change):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    with db.pool.connection() as conn:
        conn.execute(change)
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_bought_before_goes_first_and_cap_is_two(bot, db, reader, monkeypatch):
    set_costs(db, [OAT, WHL, ALM, SOY])
    add_offer(db, OAT, "5.00")
    add_offer(db, WHL, "20.00")
    add_offer(db, ALM, "10.00")
    add_offer(db, SOY, "15.00")
    forget_history(db)
    bought(db, CAFE, OAT)
    egg_order(reader, monkeypatch)
    text = send(bot).text
    line = next(row for row in text.split("\n") if row.startswith(LINE_START))
    assert line.count("% off") == 2
    assert line.index("Oat Milk 1L") < line.index("Full Cream Fresh Milk 1L")
    assert "Almond" not in line and "Soy" not in line
    assert mentions(db) == 2


def test_not_repeated_on_edit_new_order_or_restart(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    egg_order(reader, monkeypatch)
    assert LINE_START in send(bot).text
    egg_order(reader, monkeypatch, edit=True, quantity=4)
    assert LINE_START not in send(bot).text
    egg_order(reader, monkeypatch, quantity=5)
    assert LINE_START not in send(bot).text
    fresh = Database(db.pool.conninfo)
    try:
        assert fresh.claim_offer_mentions(customer_id(db), 1, scalar(db, "select id::text from orders limit 1")) == []
    finally:
        fresh.close()
    assert mentions(db) == 1


@pytest.mark.parametrize("column", ["sent_at", "claimed_at"])
def test_offer_already_sent_by_follow_up_is_not_mentioned(bot, db, reader, monkeypatch, column):
    set_costs(db, [OAT])
    offer_id = add_offer(db, OAT)
    with db.pool.connection() as conn:
        conn.execute(
            f"insert into follow_ups (customer_id, offer_id, kind, {column}) values (%s::uuid, %s, 'offer', now())",
            (customer_id(db), offer_id),
        )
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_stopped_buyer_hears_nothing(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    with db.pool.connection() as conn:
        conn.execute("update customers set follow_ups_stopped_at = now(), follow_ups_stopped_by = 'buyer' where id = %s::uuid", (customer_id(db),))
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


def test_two_claims_at_once_give_one_mention(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    egg_order(reader, monkeypatch)
    draft = send(bot)
    cid = customer_id(db)
    with db.pool.connection() as conn:
        conn.execute("delete from offer_mentions")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: db.claim_offer_mentions(cid, 1, draft.order_id), range(2)))
    assert sum(len(r) for r in results) == 1
    assert mentions(db) == 1


def test_failing_claim_leaves_the_old_reply_and_the_saved_draft(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    egg_order(reader, monkeypatch)
    baseline = send(bot, CAFE2, CHAT2).text
    add_offer(db, OAT)

    def broken(*_args, **_kwargs):
        raise psycopg.errors.UndefinedTable("relation offer_mentions does not exist")

    monkeypatch.setattr(db, "claim_offer_mentions", broken)
    reply = send(bot)
    assert reply.text == baseline
    assert scalar(db, "select count(*) from order_lines where order_id = %s", reply.order_id) == 1
    assert reply.draft_token == orders.draft_token([{"sku": EGG, "quantity": Decimal("2"), "unit_code": "TRAY30",
                                                       "unit_price": scalar(db, "select unit_price from order_lines where order_id = %s", reply.order_id)}])


def test_confirm_token_still_matches(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    egg_order(reader, monkeypatch)
    draft = send(bot)
    assert LINE_START in draft.text
    done = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert "confirmed" in done.text
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "confirmed"


def test_nobody_but_the_bot_can_touch_the_table(db):
    cid = customer_id(db)
    offer_id = add_offer(db, OAT)
    with db.pool.connection() as conn:
        conn.execute("insert into offer_mentions (customer_id, offer_id) values (%s::uuid, %s)", (cid, offer_id))

    def as_role(role, sub, sql):
        with db.pool.connection() as conn:
            with conn.transaction():
                conn.execute(f"set local role {role}")
                conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (sub,))
                cur = conn.execute(sql)
                return cur.fetchall() if cur.description else cur.rowcount

    staff = "11111111-1111-1111-1111-111111111111"
    assert as_role("authenticated", staff, "select * from offer_mentions") == []
    writes = (
        f"insert into offer_mentions (customer_id, offer_id) values ('{cid}', {offer_id + 1})",
        "update offer_mentions set mentioned_at = now()",
        "delete from offer_mentions",
    )
    for sql in writes:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role("authenticated", staff, sql)
    for sub in ("",):
        for sql in ("select * from offer_mentions", *writes):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                as_role("anon", sub, sql)
    assert scalar(db, "select count(*) from offer_mentions") == 1
    assert scalar(db, "select relrowsecurity from pg_class where relname = 'offer_mentions'") is True


ALL_HOURS = SimpleNamespace(
    business_days=list(range(7)), business_start_hour=0, business_end_hour=24, business_timezone="UTC"
)
STAFF_ID = "00000000-0000-0000-0000-0000000000aa"


def queue_follow_up(db, offer_id):
    with db.pool.connection() as conn:
        return conn.execute(
            "insert into follow_ups (customer_id, offer_id, kind) values (%s::uuid, %s, 'offer') returning id",
            (customer_id(db), offer_id),
        ).fetchone()["id"]


def request_send_now(db, offer_id, status):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into send_now_requests (customer_id, requested_by, status, kind, offer_id)"
            " values (%s::uuid, %s::uuid, %s, 'offer', %s)",
            (customer_id(db), STAFF_ID, status, offer_id),
        )


def test_queued_follow_up_is_not_mentioned_and_still_goes_out_once(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    offer_id = add_offer(db, OAT)
    follow_up_id = queue_follow_up(db, offer_id)
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0
    assert db.claim_due_follow_up(ALL_HOURS)["id"] == follow_up_id
    assert db.claim_due_follow_up(ALL_HOURS) is None


@pytest.mark.parametrize("status", ["ready", "confirmed", "sending"])
def test_send_now_request_in_flight_is_not_mentioned(bot, db, reader, monkeypatch, status):
    set_costs(db, [OAT])
    offer_id = add_offer(db, OAT)
    request_send_now(db, offer_id, status)
    egg_order(reader, monkeypatch)
    assert LINE_START not in send(bot).text
    assert mentions(db) == 0


@pytest.mark.parametrize("status", ["refused", "failed"])
def test_refused_or_failed_send_now_request_does_not_block_the_mention(bot, db, reader, monkeypatch, status):
    set_costs(db, [OAT])
    offer_id = add_offer(db, OAT)
    request_send_now(db, offer_id, status)
    egg_order(reader, monkeypatch)
    assert LINE_START in send(bot).text
    assert mentions(db) == 1


def test_draft_too_long_for_the_line_has_no_line_and_the_next_small_order_gets_it(bot, db, reader, monkeypatch):
    set_costs(db, [OAT])
    add_offer(db, OAT)
    egg_order(reader, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(db, "claim_offer_mentions", lambda *_args: [])
        egg_order(reader, monkeypatch)
        baseline = send(bot, CAFE2, CHAT2).text
    long_note = "x" * (main.TELEGRAM_TEXT_LIMIT - main.telegram_length(baseline) - main.OFFER_LINE_ROOM + 1)
    with monkeypatch.context() as patch:
        patch.setattr(orders, "refused_text", lambda *_args: long_note)
        egg_order(reader, monkeypatch)
        big = send(bot)
    assert LINE_START not in big.text
    assert main.telegram_length(big.text) <= main.TELEGRAM_TEXT_LIMIT
    assert mentions(db) == 0
    assert big.text == baseline.replace("\n\nTap Confirm", "\n" + long_note + "\n\nTap Confirm")
    egg_order(reader, monkeypatch)
    assert LINE_START in send(bot).text
    assert mentions(db) == 1


def test_reply_length_counts_utf16_units():
    assert main.telegram_length("a😀") == 3
