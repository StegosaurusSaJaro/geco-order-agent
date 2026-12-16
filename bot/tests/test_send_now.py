import asyncio
import time
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import psycopg
import pytest
from telegram.error import BadRequest

from conftest import scalar
from geco_bot import followups, main, offers
from geco_bot.team import store

CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"
STAFF_ID = "00000000-0000-4000-8000-000000000001"
MANILA = ZoneInfo("Asia/Manila")
BIZ_NOW = datetime(2026, 12, 16, 10, 0, tzinfo=MANILA)
SUNDAY_2AM = datetime(2026, 12, 20, 2, 0, tzinfo=MANILA)
BIZ_SETTINGS = SimpleNamespace(
    business_days=(0, 1, 2, 3, 4, 5),
    business_start_hour=8,
    business_end_hour=17,
    business_timezone="Asia/Manila",
)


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
    return SimpleNamespace(bot=FakeBot(fail_times=fail_times))


def _set_cost(db, sku: str, cost: Decimal | None) -> None:
    with db.pool.connection() as conn:
        conn.execute("update products set cost = %s where sku = %s", (cost, sku))


def _insert_offer(
    db,
    sku: str,
    discount_pct: Decimal,
    *,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
    min_completed_orders: int = 0,
    active: bool = True,
) -> int:
    start = starts_at or (BIZ_NOW - timedelta(days=1))
    end = ends_at or (BIZ_NOW + timedelta(days=14))
    with db.pool.connection() as conn:
        row = conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active)"
            " values (%s, %s, %s, %s, %s, %s) returning id",
            (sku, discount_pct, start, end, min_completed_orders, active),
        ).fetchone()
    return row["id"]


def _insert_bought_order(db, customer_id: str, conv_id: str, sku: str, at: datetime) -> None:
    with db.pool.connection() as conn:
        row = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at, created_at)"
            " values (%s::uuid, %s::uuid, 'confirmed', 'text', 28.50, %s, %s) returning id",
            (customer_id, conv_id, at, at),
        ).fetchone()
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
            " select %s, 1, 1, sku, 1, unit_code, 28.50, 28.50 from products where sku = %s",
            (row["id"], sku),
        )


def _request_send_now(db, customer_id: str, staff_id: str = STAFF_ID) -> int:
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
            row = conn.execute("select request_send_now(%s::uuid) as id", (customer_id,)).fetchone()
            return row["id"]


def _confirm_send_now(db, req_id: int, staff_id: str = STAFF_ID) -> str:
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
            row = conn.execute("select confirm_send_now(%s) as status", (req_id,)).fetchone()
            return row["status"]


def _req_row(db, req_id: int) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("select * from send_now_requests where id = %s", (req_id,)).fetchone()


def test_send_now_outside_business_hours(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()

    run(main.process_send_now(app, db, BIZ_SETTINGS, now=SUNDAY_2AM))
    row = _req_row(db, req_id)
    assert row["status"] == "ready"
    assert row["kind"] == "reminder"
    assert row["text"] == followups.reminder_text()

    assert _confirm_send_now(db, req_id) == "confirmed"
    sent = run(main.process_send_now(app, db, BIZ_SETTINGS, now=SUNDAY_2AM))

    assert sent == 1
    assert len(app.bot.calls) == 1
    assert app.bot.calls[0]["text"] == followups.reminder_text()
    row = _req_row(db, req_id)
    assert row["status"] == "sent"
    assert row["follow_up_id"] is not None


def test_send_now_second_offer_same_week(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_bought_order(db, customer.id, conv_id, OAT, BIZ_NOW - timedelta(days=10))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))
    prior = store.insert_follow_up(db, customer.id, offer_id, "offer")
    with db.pool.connection() as conn:
        conn.execute(
            "update follow_ups set claimed_at = %s, sent_at = %s where id = %s",
            (BIZ_NOW - timedelta(days=2), BIZ_NOW - timedelta(days=2), prior),
        )

    req_id = _request_send_now(db, customer.id)
    app = fake_app()

    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    row = _req_row(db, req_id)
    assert row["status"] == "ready"
    assert row["kind"] == "offer"
    assert row["offer_id"] == offer_id

    assert _confirm_send_now(db, req_id) == "confirmed"
    sent = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 1
    assert _req_row(db, req_id)["status"] == "sent"


def test_send_now_while_paused(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    with db.pool.connection() as conn:
        conn.execute("update team_settings set agents_paused = true")
    req_id = _request_send_now(db, customer.id)
    app = fake_app()

    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _req_row(db, req_id)["status"] == "ready"
    assert _confirm_send_now(db, req_id) == "confirmed"
    sent = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 1
    assert len(app.bot.calls) == 1
    assert _req_row(db, req_id)["status"] == "sent"


def test_send_now_counts_for_automatic_loop(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_bought_order(db, customer.id, conv_id, OAT, BIZ_NOW - timedelta(days=10))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"
    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1

    store.insert_follow_up(db, customer.id, offer_id, "offer")
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW + timedelta(days=2)) is None


def test_send_now_refuses_stopped_buyer(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    with db.pool.connection() as conn:
        conn.execute("update customers set follow_ups_stopped_at = now() where id = %s::uuid", (customer.id,))

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This Buyer tapped Stop. The bot won't message them."
    assert app.bot.calls == []
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", customer.id) == 0


def test_send_now_refuses_unreachable_buyer(db):
    customer = db.customer_by_telegram_id(CAFE)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This Buyer has no chat the bot can reach yet."
    assert app.bot.calls == []
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", customer.id) == 0


def test_send_now_two_taps_send_once(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)

    id1 = _request_send_now(db, customer.id)
    id2 = _request_send_now(db, customer.id)
    assert id1 == id2

    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, id1) == "confirmed"
    assert _confirm_send_now(db, id1) == "confirmed"

    sent1 = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    sent2 = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert sent1 == 1
    assert sent2 == 0
    assert len(app.bot.calls) == 1
    assert _request_send_now(db, customer.id) == id1


def test_send_now_price_from_best_offer(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_bought_order(db, customer.id, conv_id, OAT, BIZ_NOW - timedelta(days=10))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))
    ctx = db.offer_for_follow_up(offer_id, customer.tier_id, customer.id, now=BIZ_NOW)
    expected = offers.best_offer(
        ctx["product"]["tier_price"],
        ctx["product"]["cost"],
        ctx["completed_orders"],
        [offers.Offer(**ctx["offer"])],
        now=BIZ_NOW,
    )

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert len(app.bot.calls) == 1
    assert f"${expected.unit_price:.2f}" in app.bot.calls[0]["text"]

    with db.pool.connection() as conn:
        conn.execute("update offers set active = false where id = %s", (offer_id,))
        conn.execute("delete from send_now_requests where id = %s", (req_id,))

    req2 = _request_send_now(db, customer.id)
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _req_row(db, req2)["kind"] == "reminder"
    assert _confirm_send_now(db, req2) == "confirmed"
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert app.bot.calls[1]["text"] == followups.reminder_text()


def test_send_now_offer_changed_before_send(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_bought_order(db, customer.id, conv_id, OAT, BIZ_NOW - timedelta(days=10))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"))

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _req_row(db, req_id)["status"] == "ready"
    assert _confirm_send_now(db, req_id) == "confirmed"

    with db.pool.connection() as conn:
        conn.execute("update offers set active = false where id = %s", (offer_id,))

    sent = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert sent == 0
    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "The offer changed. Open the preview again."
    assert app.bot.calls == []


def test_send_now_rpc_requires_staff(db):
    customer = db.customer_by_telegram_id(CAFE)
    with db.pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role anon")
                conn.execute("select request_send_now(%s::uuid)", (customer.id,))

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role anon")
                conn.execute("select confirm_send_now(1)")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role authenticated")
                conn.execute("select set_config('request.jwt.claim.sub', '', true)")
                conn.execute("select request_send_now(%s::uuid)", (customer.id,))

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role authenticated")
                conn.execute("select set_config('request.jwt.claim.sub', '', true)")
                conn.execute("select confirm_send_now(1)")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role anon")
                conn.execute(
                    "insert into send_now_requests (customer_id, requested_by, status)"
                    " values (%s::uuid, %s::uuid, 'preparing')",
                    (customer.id, STAFF_ID),
                )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role anon")
                conn.execute("update send_now_requests set status = 'confirmed'")


def test_send_now_does_not_block_loop(db, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    _request_send_now(db, customer.id)
    app = fake_app()

    real_load = store.load_team_inputs

    def slow_load(db_arg, as_of):
        time.sleep(2.0)
        return real_load(db_arg, as_of)

    monkeypatch.setattr(store, "load_team_inputs", slow_load)

    async def measure():
        max_gap = 0.0
        done = False

        async def watchdog():
            nonlocal max_gap
            last = time.monotonic()
            while not done:
                await asyncio.sleep(0.05)
                now_t = time.monotonic()
                max_gap = max(max_gap, now_t - last)
                last = now_t

        task = asyncio.create_task(watchdog())
        await asyncio.sleep(0.06)
        await main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)
        done = True
        await task
        return max_gap

    max_gap = run(measure())
    assert max_gap < 0.2


def test_send_now_stuck_sending_released(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    with db.pool.connection() as conn:
        conn.execute(
            "update send_now_requests set status = 'sending', confirmed_at = now() - interval '15 minutes' where id = %s",
            (req_id,),
        )

    sent = run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert sent == 0
    assert app.bot.calls == []
    row = _req_row(db, req_id)
    assert row["status"] == "failed"
    assert row["refusal"] == "The bot stopped while sending. Check the chat before sending again."


def test_send_now_mark_sent_error_marks_failed(db, monkeypatch):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    def broken_mark_sent(req_id_arg, follow_up_id_arg):
        raise RuntimeError("db blip")

    monkeypatch.setattr(db, "mark_send_now_sent", broken_mark_sent)
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    row = _req_row(db, req_id)
    assert row["status"] == "failed"
    assert row["follow_up_id"] is not None
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", customer.id) == 1


def test_send_now_timeout_keeps_stop_button(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    class TimeoutBot:
        def __init__(self):
            self.calls = []

        async def send_message(self, chat_id, text, **kwargs):
            self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
            raise TimeoutError("read timeout")

    timeout_app = SimpleNamespace(bot=TimeoutBot())
    sent = run(main.process_send_now(timeout_app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert sent == 0

    row = _req_row(db, req_id)
    assert row["status"] == "failed"
    assert row["refusal"] == "Telegram did not confirm the message. Check the chat before sending again."
    assert row["follow_up_id"] is not None
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", customer.id) == 1
    assert db.stop_follow_ups(row["follow_up_id"], CHAT) is True

    again = _request_send_now(db, customer.id)
    assert again == req_id
    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert app.bot.calls == []


def test_send_now_bad_request_removes_row(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    class BadBot:
        async def send_message(self, chat_id, text, **kwargs):
            raise BadRequest("chat not found")

    sent = run(main.process_send_now(SimpleNamespace(bot=BadBot()), db, BIZ_SETTINGS, now=BIZ_NOW))
    assert sent == 0
    row = _req_row(db, req_id)
    assert row["status"] == "failed"
    assert row["refusal"] == "Telegram did not accept the message."
    assert row["follow_up_id"] is None
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", customer.id) == 0


def test_send_now_offer_ending_today(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    _insert_bought_order(db, customer.id, conv_id, OAT, BIZ_NOW - timedelta(days=10))
    offer_id = _insert_offer(
        db,
        OAT,
        Decimal("10.00"),
        starts_at=BIZ_NOW - timedelta(hours=2),
        ends_at=BIZ_NOW + timedelta(hours=6),
    )

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    row = _req_row(db, req_id)
    assert row["status"] == "ready"
    assert row["kind"] == "offer"
    assert row["offer_id"] == offer_id

    assert _confirm_send_now(db, req_id) == "confirmed"
    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1
    assert _req_row(db, req_id)["status"] == "sent"


def test_send_now_refuses_unlinked_buyer(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    with db.pool.connection() as conn:
        conn.execute("update customers set telegram_user_id = null where id = %s::uuid", (customer.id,))

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This Buyer has no chat the bot can reach yet."
    assert app.bot.calls == []


def test_send_now_stale_preview_expires(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _req_row(db, req_id)["status"] == "ready"

    with db.pool.connection() as conn:
        conn.execute(
            "update send_now_requests set prepared_at = now() - interval '20 minutes' where id = %s",
            (req_id,),
        )
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This preview expired. Tap Send follow-up now again."

    req2 = _request_send_now(db, customer.id)
    assert req2 != req_id


def test_send_now_stop_after_preview_refused_at_claim(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    with db.pool.connection() as conn:
        conn.execute("update customers set follow_ups_stopped_at = now() where id = %s::uuid", (customer.id,))

    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This Buyer tapped Stop. The bot won't message them."
    assert app.bot.calls == []


def test_send_now_chat_gone_after_preview_refused_at_claim(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"

    with db.pool.connection() as conn:
        conn.execute("update conversations set telegram_chat_id = 0 where id = %s::uuid", (conv_id,))

    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    row = _req_row(db, req_id)
    assert row["status"] == "refused"
    assert row["refusal"] == "This Buyer has no chat the bot can reach yet."
    assert app.bot.calls == []


def test_send_now_message_carries_stop_button(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    assert _confirm_send_now(db, req_id) == "confirmed"
    assert run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1

    fu_id = _req_row(db, req_id)["follow_up_id"]
    markup = app.bot.calls[0]["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == f"followup:stop:{fu_id}"


def test_send_now_unbought_product_gets_reminder(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    sku = "DRY-UNBOUGHT-1L"
    with db.pool.connection() as conn:
        conn.execute(
            "insert into products (sku, name, category, unit_code, list_price, cost, stock_qty, active)"
            " select %s, 'Unbought Milk', category, unit_code, 30.00, 18.00, 50, true from products where sku = %s",
            (sku, OAT),
        )
        conn.execute(
            "insert into tier_prices (tier_id, sku, unit_price) values (%s, %s, 30.00)",
            (customer.tier_id, sku),
        )
    _insert_offer(db, sku, Decimal("10.00"))

    req_id = _request_send_now(db, customer.id)
    app = fake_app()
    run(main.process_send_now(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    row = _req_row(db, req_id)
    assert row["status"] == "ready"
    assert row["kind"] == "reminder"
    assert row["offer_id"] is None


def test_send_now_confirm_requires_ready(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    req_id = _request_send_now(db, customer.id)
    assert _confirm_send_now(db, req_id) == "preparing"
    assert _req_row(db, req_id)["status"] == "preparing"
