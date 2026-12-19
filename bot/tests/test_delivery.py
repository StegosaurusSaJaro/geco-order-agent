import asyncio
import itertools
from decimal import Decimal
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from telegram.error import TimedOut

from conftest import answer, scalar
from geco_bot import delivery
from geco_bot.receipt import order_ref

CAFE = -100001
HOTEL = -100006
CHAT = 777
OTHER_CHAT = 888
THIRD_CHAT = 999
OAT = "DRY-OAT-1L"
ASK_NUMBERS = itertools.count(1)
OUT = "out_for_delivery"
DELIVERED = "delivered"


def run(coro):
    return asyncio.run(coro)


class FakeBot:
    def __init__(self, fail_times: int = 0):
        self.calls = []
        self.fail_times = fail_times

    async def send_message(self, **kwargs):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("telegram error")
        self.calls.append(kwargs)


def fake_app(fail_times: int = 0):
    return SimpleNamespace(bot=FakeBot(fail_times=fail_times))


def make_draft(db, user_id: int = CAFE, chat_id: int = CHAT) -> str:
    customer = db.customer_by_telegram_id(user_id)
    conv_id = db.conversation_id(customer.id, chat_id)
    lines = [
        {
            "sku": OAT,
            "quantity": Decimal("2"),
            "unit_code": "CTN12",
            "unit_price": Decimal("25.65"),
            "line_total": Decimal("51.30"),
        }
    ]
    return db.create_draft(customer.id, conv_id, lines, Decimal("51.30"))


def make_confirmed(db, user_id: int = CAFE, chat_id: int = CHAT) -> str:
    order_id = make_draft(db, user_id, chat_id)
    customer = db.customer_by_telegram_id(user_id)
    assert db.confirm(order_id, customer.id, Decimal("2000")) == "confirmed"
    return order_id


def step(db, order_id: str | None, name: str | None, role: str = "authenticated") -> str:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(f"set local role {role}")
        row = conn.execute("select public.set_delivery_step(%s, %s) as result", (order_id, name)).fetchone()
    return row["result"]


def status(db, order_id: str) -> str:
    return scalar(db, "select status::text from orders where id = %s", order_id)


def sent_texts(db, order_id: str) -> list[str]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select m.body from messages m join order_messages om on om.message_id = m.id"
            " where om.order_id = %s and m.direction = 'out' and m.author = 'bot' order by m.created_at, m.id",
            (order_id,),
        ).fetchall()
    return [row["body"] for row in rows]


def test_confirmed_goes_out_then_delivered_with_one_message_each(db):
    order_id = make_confirmed(db)
    ref = order_ref({"id": order_id, "po_number": None})
    app = fake_app()

    assert step(db, order_id, OUT) == OUT
    assert status(db, order_id) == "confirmed"
    assert scalar(db, "select out_for_delivery_at is not null from orders where id = %s", order_id) is True
    assert run(delivery.process_delivery_notices(app, db)) == 1
    assert run(delivery.process_delivery_notices(app, db)) == 0

    assert step(db, order_id, DELIVERED) == DELIVERED
    assert status(db, order_id) == "fulfilled"
    assert scalar(db, "select delivered_at is not null from orders where id = %s", order_id) is True
    assert run(delivery.process_delivery_notices(app, db)) == 1
    assert run(delivery.process_delivery_notices(app, db)) == 0

    assert [call["text"] for call in app.bot.calls] == [
        f"Order #{ref} is out for delivery.",
        f"Order #{ref} has been delivered.",
    ]
    assert all(call["chat_id"] == CHAT for call in app.bot.calls)
    assert sent_texts(db, order_id) == [call["text"] for call in app.bot.calls]


def test_both_steps_before_the_loop_still_send_each_message_once(db):
    order_id = make_confirmed(db)
    app = fake_app()
    assert step(db, order_id, OUT) == OUT
    assert step(db, order_id, DELIVERED) == DELIVERED

    assert run(delivery.process_delivery_notices(app, db)) == 2
    assert run(delivery.process_delivery_notices(app, db)) == 0
    assert len(app.bot.calls) == 2


def test_refused_moves_return_why_and_change_nothing(db):
    draft_id = make_draft(db, chat_id=OTHER_CHAT)
    cancelled_id = make_draft(db, chat_id=THIRD_CHAT)
    customer = db.customer_by_telegram_id(CAFE)
    assert db.cancel(cancelled_id, customer.id)
    confirmed_id = make_confirmed(db)
    out_twice_id = make_confirmed(db)
    delivered_twice_id = make_confirmed(db)
    assert step(db, out_twice_id, OUT) == OUT
    assert step(db, delivered_twice_id, OUT) == OUT
    assert step(db, delivered_twice_id, DELIVERED) == DELIVERED

    cases = [
        (draft_id, OUT, "not_confirmed", "draft"),
        (draft_id, DELIVERED, "not_confirmed", "draft"),
        (cancelled_id, OUT, "not_confirmed", "cancelled"),
        (cancelled_id, DELIVERED, "not_confirmed", "cancelled"),
        (confirmed_id, DELIVERED, "not_out", "confirmed"),
        (out_twice_id, OUT, "already_out", "confirmed"),
        (delivered_twice_id, DELIVERED, "already_delivered", "fulfilled"),
        (delivered_twice_id, OUT, "already_delivered", "fulfilled"),
        ("00000000-0000-0000-0000-000000000000", OUT, "not_found", None),
    ]
    for order_id, name, reason, expected_status in cases:
        assert step(db, order_id, name) == reason
        if expected_status:
            assert status(db, order_id) == expected_status
    assert scalar(db, "select out_for_delivery_at is null and delivered_at is null from orders where id = %s", confirmed_id)
    assert scalar(db, "select delivered_at is null from orders where id = %s", out_twice_id)


def test_held_order_cannot_go_out_before_approval(db):
    customer = db.customer_by_telegram_id(HOTEL)
    conv_id = db.conversation_id(customer.id, CHAT)
    lines = [
        {
            "sku": OAT,
            "quantity": Decimal("94"),
            "unit_code": "CTN12",
            "unit_price": Decimal("25.65"),
            "line_total": Decimal("2411.10"),
        }
    ]
    order_id = db.create_draft(customer.id, conv_id, lines, Decimal("2411.10"))
    assert db.confirm(order_id, customer.id, Decimal("2000")) == "held"
    assert step(db, order_id, OUT) == "not_confirmed"


def test_invalid_step_raises_and_anon_cannot_call(db):
    order_id = make_confirmed(db)
    with pytest.raises(Exception, match="invalid delivery step"):
        step(db, order_id, "shipped")
    with pytest.raises(Exception, match="permission denied"):
        step(db, order_id, OUT, role="anon")


def test_null_step_and_order_id_raise_without_changing_order(db):
    order_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    app = fake_app()
    assert run(delivery.process_delivery_notices(app, db)) == 1

    with pytest.raises(psycopg.errors.InvalidParameterValue, match="invalid delivery step"):
        step(db, order_id, None)

    assert status(db, order_id) == "confirmed"
    assert scalar(db, "select delivered_at is null from orders where id = %s", order_id) is True
    assert run(delivery.process_delivery_notices(app, db)) == 0
    assert len(app.bot.calls) == 1
    assert len(sent_texts(db, order_id)) == 1

    with pytest.raises(psycopg.errors.InvalidParameterValue, match="order id required"):
        step(db, None, OUT)


def test_failed_send_is_retried_on_the_next_loop(db):
    order_id = make_confirmed(db)
    other_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    assert step(db, other_id, OUT) == OUT
    app = fake_app(fail_times=1)

    assert run(delivery.process_delivery_notices(app, db)) == 1
    assert len(app.bot.calls) == 1
    failed_column = scalar(
        db,
        "select count(*) from orders where out_for_delivery_notice_sent_at is null and out_for_delivery_at is not null",
    )
    assert failed_column == 1
    assert [len(sent_texts(db, oid)) for oid in (order_id, other_id)].count(0) == 1

    assert run(delivery.process_delivery_notices(app, db)) == 1
    assert len(app.bot.calls) == 2
    assert run(delivery.process_delivery_notices(app, db)) == 0
    assert len(sent_texts(db, order_id)) == 1
    assert len(sent_texts(db, other_id)) == 1


def test_already_fulfilled_orders_get_no_message(db):
    order_id = make_confirmed(db)
    with db.pool.connection() as conn:
        conn.execute("update orders set status = 'fulfilled' where id = %s", (order_id,))
    app = fake_app()

    assert run(delivery.process_delivery_notices(app, db)) == 0
    assert app.bot.calls == []


def ask_where(bot, reader, monkeypatch, user_id: int = CAFE, chat_id: int = CHAT):
    asked = next(ASK_NUMBERS)
    answer(reader, monkeypatch, intent="order-status", reply="Your order arrives tomorrow at noon.")
    return run(bot.on_text(user_id, chat_id, f"Where's my order? ask {asked}"))


def test_where_is_my_order_for_each_state(bot, db, reader, monkeypatch):
    order_id = make_draft(db, chat_id=CHAT)
    ref = order_ref({"id": order_id, "po_number": None})

    with db.pool.connection() as conn:
        conn.execute("update orders set status = 'needs_review' where id = %s", (order_id,))
    expected = {
        "needs_review": f"Order #{ref} is waiting for our team to check it.",
        "confirmed": f"Order #{ref} is confirmed and has not gone out for delivery yet.",
        "out": f"Order #{ref} is out for delivery.",
        "fulfilled": f"Order #{ref} has been delivered.",
    }
    reply = ask_where(bot, reader, monkeypatch)
    assert reply.text == expected["needs_review"]

    with db.pool.connection() as conn:
        conn.execute("update orders set status = 'confirmed' where id = %s", (order_id,))
    assert ask_where(bot, reader, monkeypatch).text == expected["confirmed"]

    assert step(db, order_id, OUT) == OUT
    assert ask_where(bot, reader, monkeypatch).text == expected["out"]

    assert step(db, order_id, DELIVERED) == DELIVERED
    assert ask_where(bot, reader, monkeypatch).text == expected["fulfilled"]


def test_where_is_my_order_with_only_a_draft_shows_the_draft_with_checkout(bot, db, reader, monkeypatch):
    make_draft(db)
    reply = ask_where(bot, reader, monkeypatch)
    assert reply.draft_token
    assert "57.00" in reply.text


def test_where_is_my_order_with_a_draft_adds_the_placed_orders_status(bot, db, reader, monkeypatch):
    placed_id = make_confirmed(db, chat_id=OTHER_CHAT)
    assert step(db, placed_id, OUT) == OUT
    make_draft(db)
    ref = order_ref({"id": placed_id, "po_number": None})
    reply = ask_where(bot, reader, monkeypatch)
    assert reply.draft_token
    assert reply.order_id
    assert reply.text.startswith(f"Order #{ref} is out for delivery.")
    assert "57.00" in reply.text


def test_where_is_my_order_ignores_a_newer_cancelled_draft(bot, db, reader, monkeypatch):
    placed_id = make_confirmed(db, chat_id=OTHER_CHAT)
    assert step(db, placed_id, OUT) == OUT
    cancelled_id = make_draft(db, chat_id=THIRD_CHAT)
    assert db.cancel(cancelled_id, db.customer_by_telegram_id(CAFE).id)
    ref = order_ref({"id": placed_id, "po_number": None})
    assert ask_where(bot, reader, monkeypatch).text == f"Order #{ref} is out for delivery."


def test_a_newer_order_waiting_for_review_is_the_one_reported(bot, db, reader, monkeypatch):
    placed_id = make_confirmed(db, chat_id=OTHER_CHAT)
    held_id = make_draft(db, chat_id=THIRD_CHAT)
    with db.pool.connection() as conn:
        conn.execute("update orders set status = 'needs_review' where id = %s", (held_id,))
    ref = order_ref({"id": held_id, "po_number": None})
    assert ask_where(bot, reader, monkeypatch).text == f"Order #{ref} is waiting for our team to check it."
    assert placed_id != held_id


def test_where_is_my_order_with_no_orders(bot, db, reader, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    with db.pool.connection() as conn:
        conn.execute("delete from order_messages where order_id in (select id from orders where customer_id = %s)", (customer.id,))
        conn.execute("delete from order_lines where order_id in (select id from orders where customer_id = %s)", (customer.id,))
        conn.execute("delete from orders where customer_id = %s", (customer.id,))
    assert ask_where(bot, reader, monkeypatch).text == delivery.NO_ORDER_TEXT


def test_where_is_my_order_never_shows_another_accounts_order(bot, db, reader, monkeypatch):
    hotel_order = make_confirmed(db, user_id=HOTEL, chat_id=OTHER_CHAT)
    assert step(db, hotel_order, OUT) == OUT

    cafe_order = make_confirmed(db, user_id=CAFE, chat_id=CHAT)
    cafe_ref = order_ref({"id": cafe_order, "po_number": None})
    hotel_ref = order_ref({"id": hotel_order, "po_number": None})
    text = ask_where(bot, reader, monkeypatch, user_id=CAFE, chat_id=CHAT).text
    assert text == f"Order #{cafe_ref} is confirmed and has not gone out for delivery yet."
    assert hotel_ref not in text


class ScriptedBot:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def send_message(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome


def scripted_app(*outcomes):
    return SimpleNamespace(bot=ScriptedBot(outcomes))


def test_delivered_order_still_gets_its_receipt(db):
    order_id = make_confirmed(db)
    with db.pool.connection() as conn:
        conn.execute("update orders set receipt_sent_at = null where id = %s", (order_id,))
    assert step(db, order_id, OUT) == OUT
    assert step(db, order_id, DELIVERED) == DELIVERED
    claimed = set()
    while (claimed_id := db.claim_due_receipt_order()) is not None:
        claimed.add(claimed_id)
    assert order_id in claimed


def test_timeout_after_the_message_reached_the_buyer_is_not_resent(db):
    order_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    app = scripted_app(TimedOut("Timed out"))
    run(delivery.process_delivery_notices(app, db))
    run(delivery.process_delivery_notices(app, db))
    assert len(app.bot.calls) == 1
    assert len(sent_texts(db, order_id)) == 1


def test_timeout_before_the_message_left_is_retried(db):
    order_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    timeout = TimedOut("Timed out")
    timeout.__cause__ = httpx.ConnectTimeout("connect")
    app = scripted_app(timeout)
    run(delivery.process_delivery_notices(app, db))
    run(delivery.process_delivery_notices(app, db))
    assert len(app.bot.calls) == 2
    assert len(sent_texts(db, order_id)) == 1


def test_failed_save_after_the_send_does_not_resend(db, monkeypatch):
    order_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    app = fake_app()
    real_save = db.save_message
    saves = []

    def failing_save(*args, **kwargs):
        saves.append(args)
        raise RuntimeError("save failed")

    monkeypatch.setattr(db, "save_message", failing_save)
    run(delivery.process_delivery_notices(app, db))
    monkeypatch.setattr(db, "save_message", real_save)
    run(delivery.process_delivery_notices(app, db))
    assert len(saves) == 1
    assert len(app.bot.calls) == 1


def test_a_send_that_always_fails_is_tried_twice_then_dropped(db):
    order_id = make_confirmed(db)
    assert step(db, order_id, OUT) == OUT
    app = fake_app(fail_times=100)
    for _ in range(6):
        run(delivery.process_delivery_notices(app, db))
    assert app.bot.fail_times == 98


def test_out_for_delivery_is_sent_before_delivered_even_after_a_failed_send(db):
    order_id = make_confirmed(db)
    ref = order_ref({"id": order_id, "po_number": None})
    assert step(db, order_id, OUT) == OUT
    assert step(db, order_id, DELIVERED) == DELIVERED
    app = scripted_app(RuntimeError("telegram error"))
    for _ in range(3):
        run(delivery.process_delivery_notices(app, db))
    assert [call["text"] for call in app.bot.calls if call["text"]][-2:] == [
        f"Order #{ref} is out for delivery.",
        f"Order #{ref} has been delivered.",
    ]
    assert sent_texts(db, order_id) == [
        f"Order #{ref} is out for delivery.",
        f"Order #{ref} has been delivered.",
    ]
