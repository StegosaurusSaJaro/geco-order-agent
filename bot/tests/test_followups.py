import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
from telegram.error import TimedOut
from telegram.ext import CallbackQueryHandler

from conftest import scalar
from geco_bot import followups, main
from geco_bot.main import Reply
from geco_bot.team import calc, store

CAFE = -100001
CAFE2 = -100002
CHAT = 555
CHAT2 = 666
OAT = "DRY-OAT-1L"
BIZ_NOW = datetime(2026, 12, 16, 10, 0, tzinfo=ZoneInfo("Asia/Manila"))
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


class TimeoutBot:
    def __init__(self, cause: Exception, delivered: bool):
        self.calls = []
        self.send_calls = 0
        self.cause = cause
        self.delivered = delivered
        self.timeouts_left = 1

    async def send_message(self, chat_id, text, **kwargs):
        self.send_calls += 1
        if self.timeouts_left > 0:
            self.timeouts_left -= 1
            if self.delivered:
                self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
            raise TimedOut() from self.cause
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})


def timeout_app(cause: Exception, delivered: bool):
    return SimpleNamespace(bot=TimeoutBot(cause, delivered))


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


def _mark_sent(db, follow_up_id: int, sent_at: datetime) -> None:
    with db.pool.connection() as conn:
        conn.execute("update follow_ups set sent_at = %s where id = %s", (sent_at, follow_up_id))


def _age_seeded_orders(db, customer_id: str, before: datetime) -> None:
    with db.pool.connection() as conn:
        conn.execute(
            "update orders set confirmed_at = least(confirmed_at, %s), created_at = least(created_at, %s)"
            " where customer_id = %s::uuid",
            (before, before, customer_id),
        )


def _insert_confirmed_order(db, customer_id: str, conv_id: str, at: datetime) -> None:
    with db.pool.connection() as conn:
        conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at, created_at)"
            " values (%s::uuid, %s::uuid, 'confirmed', 'text', 28.50, %s, %s)",
            (customer_id, conv_id, at, at),
        )


def test_stop_blocks_messages(db):
    c1 = db.customer_by_telegram_id(CAFE)
    c2 = db.customer_by_telegram_id(CAFE2)
    db.conversation_id(c1.id, CHAT)
    db.conversation_id(c2.id, CHAT2)

    f1 = store.insert_follow_up(db, c1.id, None, "reminder")
    f2 = store.insert_follow_up(db, c2.id, None, "reminder")

    assert db.stop_follow_ups(f1, CHAT) is True

    claimed = db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW)
    assert claimed is not None
    assert claimed["id"] == f2
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW) is None
    assert scalar(db, "select claimed_at is null from follow_ups where id = %s", f1) is True


def test_buyer_stop_after_a_staff_pause_becomes_the_buyers(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    follow_up_id = store.insert_follow_up(db, customer.id, None, "reminder")
    with db.pool.connection() as conn:
        conn.execute(
            "update customers set follow_ups_stopped_at = now(), follow_ups_stopped_by = 'staff' where id = %s::uuid",
            (customer.id,),
        )

    assert db.stop_follow_ups(follow_up_id, CHAT) is True

    assert scalar(db, "select follow_ups_stopped_by from customers where id = %s::uuid", customer.id) == "buyer"


def test_one_offer_a_week(db):
    customer = db.customer_by_telegram_id(CAFE)
    offer_id = _insert_offer(db, OAT, Decimal("10.00"), ends_at=BIZ_NOW + timedelta(days=30))
    f1 = store.insert_follow_up(db, customer.id, offer_id, "offer")

    claimed1 = db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW)
    assert claimed1 is not None
    assert claimed1["id"] == f1
    _mark_sent(db, f1, BIZ_NOW)

    f2 = store.insert_follow_up(db, customer.id, offer_id, "offer")
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW + timedelta(days=6)) is None

    claimed2 = db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW + timedelta(days=8))
    assert claimed2 is not None
    assert claimed2["id"] == f2


def test_two_reminders_day_1_and_day_3(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _age_seeded_orders(db, customer.id, BIZ_NOW - timedelta(days=1))

    r1 = store.insert_follow_up(db, customer.id, None, "reminder")
    claimed1 = db.claim_due_follow_up(BIZ_SETTINGS, now=BIZ_NOW)
    assert claimed1 is not None
    assert claimed1["id"] == r1
    _mark_sent(db, r1, BIZ_NOW)

    day2 = BIZ_NOW + timedelta(days=1)
    r2 = store.insert_follow_up(db, customer.id, None, "reminder")
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=day2) is None

    day3 = BIZ_NOW + timedelta(days=2)
    claimed2 = db.claim_due_follow_up(BIZ_SETTINGS, now=day3)
    assert claimed2 is not None
    assert claimed2["id"] == r2
    _mark_sent(db, r2, day3)

    day6 = BIZ_NOW + timedelta(days=5)
    r3 = store.insert_follow_up(db, customer.id, None, "reminder")
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=day6) is None

    _insert_confirmed_order(db, customer.id, conv_id, day6 + timedelta(hours=1))
    claimed3 = db.claim_due_follow_up(BIZ_SETTINGS, now=day6 + timedelta(hours=2))
    assert claimed3 is not None
    assert claimed3["id"] == r3


def test_business_hours_only(db):
    customer = db.customer_by_telegram_id(CAFE)
    r1 = store.insert_follow_up(db, customer.id, None, "reminder")
    tz = ZoneInfo("Asia/Manila")

    assert db.claim_due_follow_up(BIZ_SETTINGS, now=datetime(2026, 12, 16, 7, 59, tzinfo=tz)) is None
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=datetime(2026, 12, 16, 17, 0, tzinfo=tz)) is None
    assert db.claim_due_follow_up(BIZ_SETTINGS, now=datetime(2026, 12, 20, 10, 0, tzinfo=tz)) is None

    claimed = db.claim_due_follow_up(BIZ_SETTINGS, now=datetime(2026, 12, 16, 8, 0, tzinfo=tz))
    assert claimed is not None
    assert claimed["id"] == r1


def test_paused_sends_nothing(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    with db.pool.connection() as conn:
        conn.execute("update team_settings set agents_paused = true")
    fid = store.insert_follow_up(db, customer.id, None, "reminder")
    app = fake_app()

    sent = run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 0
    assert app.bot.calls == []
    assert scalar(db, "select claimed_at is null from follow_ups where id = %s", fid) is True


def test_offer_text_uses_catalog_and_price(db):
    customer = db.customer_by_telegram_id(CAFE)
    conv_id = db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    ends_at = datetime(2026, 12, 25, 12, 0, tzinfo=ZoneInfo("Asia/Manila"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"), ends_at=ends_at)
    fid = store.insert_follow_up(db, customer.id, offer_id, "offer")
    app = fake_app()

    sent = run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 1
    assert len(app.bot.calls) == 1
    call = app.bot.calls[0]
    assert call["chat_id"] == CHAT
    assert "Oat Milk 1L" in call["text"]
    assert "Carton of 12" in call["text"]
    assert "10%" in call["text"]
    assert "$25.65" in call["text"]
    assert "2026-12-25" in call["text"]
    buttons = [btn for row in call["reply_markup"].inline_keyboard for btn in row]
    assert any(
        btn.text == "Stop messages" and btn.callback_data == followups.stop_callback(fid)
        for btn in buttons
    )
    assert scalar(db, "select sent_at is not null from follow_ups where id = %s", fid) is True
    assert (
        scalar(
            db,
            "select count(*) from messages where conversation_id = %s::uuid and direction = 'out' and author = 'bot' and body = %s",
            conv_id,
            call["text"],
        )
        == 1
    )


def test_ended_offer_not_sent(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"), ends_at=BIZ_NOW - timedelta(hours=1))
    fid = store.insert_follow_up(db, customer.id, offer_id, "offer")
    app = fake_app()

    sent = run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 0
    assert app.bot.calls == []
    assert scalar(db, "select claimed_at is not null from follow_ups where id = %s", fid) is True
    assert scalar(db, "select sent_at is null from follow_ups where id = %s", fid) is True


def test_failed_send_retried_once_never_twice(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    fid = store.insert_follow_up(db, customer.id, None, "reminder")

    assert run(main.process_follow_ups(fake_app(fail_times=1), db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert scalar(db, "select claimed_at is null from follow_ups where id = %s", fid) is True

    assert run(main.process_follow_ups(fake_app(fail_times=1), db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert scalar(db, "select claimed_at is not null from follow_ups where id = %s", fid) is True

    assert run(main.process_follow_ups(fake_app(fail_times=0), db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert scalar(db, "select sent_at is null from follow_ups where id = %s", fid) is True

    fresh_id = store.insert_follow_up(db, customer.id, None, "reminder")
    assert run(main.process_follow_ups(fake_app(fail_times=1), db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert scalar(db, "select claimed_at is null from follow_ups where id = %s", fresh_id) is True

    ok_app = fake_app(fail_times=0)
    assert run(main.process_follow_ups(ok_app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1
    assert len(ok_app.bot.calls) == 1
    assert scalar(db, "select sent_at is not null from follow_ups where id = %s", fresh_id) is True


def test_timeout_after_delivery_not_resent(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    fid = store.insert_follow_up(db, customer.id, None, "reminder")
    app = timeout_app(httpx.ReadTimeout("read timed out"), delivered=True)

    run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))
    run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert len(app.bot.calls) == 1
    assert app.bot.send_calls == 1
    assert scalar(db, "select sent_at is not null from follow_ups where id = %s", fid) is True


def test_connect_timeout_still_retried_once(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    fid = store.insert_follow_up(db, customer.id, None, "reminder")
    app = timeout_app(httpx.ConnectTimeout("connect timed out"), delivered=False)

    assert run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 0
    assert scalar(db, "select claimed_at is null from follow_ups where id = %s", fid) is True

    assert run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1
    assert len(app.bot.calls) == 1
    assert scalar(db, "select sent_at is not null from follow_ups where id = %s", fid) is True


def test_stop_button_only_stops_own_chat(db, bot):
    c1 = db.customer_by_telegram_id(CAFE)
    c2 = db.customer_by_telegram_id(CAFE2)
    db.conversation_id(c1.id, CHAT)
    db.conversation_id(c2.id, CHAT2)
    f1 = store.insert_follow_up(db, c1.id, None, "reminder")

    assert run(bot.on_followup_stop(f1, CHAT2)) is None
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", c1.id) is True
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", c2.id) is True

    reply = run(bot.on_followup_stop(f1, CHAT))
    assert reply == Reply(followups.STOP_REPLY_TEXT)
    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s::uuid", c1.id) is True
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", c2.id) is True

    reply_again = run(bot.on_followup_stop(f1, CHAT))
    assert reply_again == Reply(followups.STOP_REPLY_TEXT)

    handlers = main.build_app("000000:TEST_TOKEN", bot).handlers[0]
    assert isinstance(handlers[2], CallbackQueryHandler)
    assert handlers[2].pattern.match("confirm:ord-1:abcd")
    stop_handler = handlers[-2]
    assert isinstance(stop_handler, CallbackQueryHandler)
    assert stop_handler.pattern.match(followups.stop_callback(f1))
    assert stop_handler.pattern.match(followups.STOP_CALLBACK) is None

    query = SimpleNamespace(
        data=followups.stop_callback(f1),
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=CHAT, reply_text=AsyncMock(), reply_document=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=CAFE), callback_query=query)
    run(stop_handler.callback(update, None))
    query.message.reply_text.assert_awaited_once_with(followups.STOP_REPLY_TEXT)


def test_stale_offer_skipped_does_not_block_team_plan(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    _set_cost(db, OAT, Decimal("18.00"))
    offer_id = _insert_offer(db, OAT, Decimal("10.00"), ends_at=BIZ_NOW - timedelta(hours=1))
    fid = store.insert_follow_up(db, customer.id, offer_id, "offer")

    sent = run(main.process_follow_ups(fake_app(), db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 0
    assert scalar(db, "select claimed_at is not null and sent_at is null from follow_ups where id = %s", fid) is True
    assert customer.id not in store.load_queued_follow_up_customers(db)
    assert customer.id not in store.load_team_inputs(db, BIZ_NOW.date()).queued_customer_ids


def test_undeliverable_chat_not_marked_sent_or_counted(db):
    with db.pool.connection() as conn:
        neg_cid = str(
            conn.execute(
                "insert into customers (name, kind, tier_id, telegram_user_id)"
                " values ('Negative Chat Buyer', 'cafe', 1, 900001) returning id::text"
            ).fetchone()["id"]
        )
        no_conv_id = str(
            conn.execute(
                "insert into customers (name, kind, tier_id, telegram_user_id)"
                " values ('No Chat Buyer', 'cafe', 1, 900002) returning id::text"
            ).fetchone()["id"]
        )
    neg_conv = db.conversation_id(neg_cid, -200001)
    for days_ago in (30, 25, 20):
        _insert_confirmed_order(db, neg_cid, neg_conv, BIZ_NOW - timedelta(days=days_ago))
    f1 = store.insert_follow_up(db, neg_cid, None, "reminder")
    f2 = store.insert_follow_up(db, no_conv_id, None, "reminder")
    app = fake_app()

    sent = run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 0
    assert app.bot.calls == []
    assert scalar(db, "select sent_at is null from follow_ups where id = %s", f1) is True
    assert scalar(db, "select sent_at is null from follow_ups where id = %s", f2) is True
    assert scalar(db, "select count(*) from messages where conversation_id = %s::uuid", neg_conv) == 0
    assert (
        scalar(
            db,
            "select count(*) from messages m join conversations c on c.id = m.conversation_id where c.customer_id = %s::uuid",
            no_conv_id,
        )
        == 0
    )

    inputs = store.load_team_inputs(db, BIZ_NOW.date())
    assert neg_cid not in inputs.queued_customer_ids
    assert no_conv_id not in inputs.queued_customer_ids
    suggestions = calc.follow_up_suggestions(
        inputs.buyers,
        inputs.offers,
        {p.sku: p for p in inputs.products},
        inputs.tier_prices,
        inputs.events,
        BIZ_NOW.date(),
    )
    assert neg_cid in {s.customer_id for s in suggestions}
    assert next(b for b in inputs.buyers if b.customer_id == no_conv_id).reminders_sent == 0


def test_two_chats_picks_positive_chat(db):
    customer = db.customer_by_telegram_id(CAFE)
    db.conversation_id(customer.id, CHAT)
    db.conversation_id(customer.id, -200001)
    store.insert_follow_up(db, customer.id, None, "reminder")
    app = fake_app()

    sent = run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW))

    assert sent == 1
    assert len(app.bot.calls) == 1
    assert app.bot.calls[0]["chat_id"] == CHAT


def test_stop_after_demo_switch_stops_message_owner_only(db, bot):
    sample_sql = (Path(__file__).resolve().parents[2] / "supabase" / "capstone_sample.sql").read_text(encoding="utf-8")
    with db.pool.connection() as conn:
        conn.execute(sample_sql)
    user = 900000001
    acc1 = "10000000-0000-4000-8000-000000000101"
    acc2 = "10000000-0000-4000-8000-000000000102"
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("select * from public.switch_demo_account(%s)", (user,))
    db.conversation_id(acc1, user)
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("select * from public.switch_demo_account(%s)", (user,))
    assert db.customer_by_telegram_id(user).id == acc2
    db.conversation_id(acc2, user)

    store.insert_follow_up(db, acc1, None, "reminder")
    app = fake_app()
    assert run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1
    callback_data = app.bot.calls[0]["reply_markup"].inline_keyboard[0][0].callback_data

    stop_handler = main.build_app("000000:TEST_TOKEN", bot).handlers[0][-2]
    assert stop_handler.pattern.match(callback_data)
    query = SimpleNamespace(
        data=callback_data,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=user, reply_text=AsyncMock(), reply_document=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=user), callback_query=query)
    run(stop_handler.callback(update, None))

    query.message.reply_text.assert_awaited_once_with(followups.STOP_REPLY_TEXT)
    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s::uuid", acc1) is True
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", acc2) is True


def test_stop_with_other_chat_followup_id_stops_nothing(db, bot):
    c1 = db.customer_by_telegram_id(CAFE)
    c2 = db.customer_by_telegram_id(CAFE2)
    db.conversation_id(c1.id, CHAT)
    db.conversation_id(c2.id, CHAT2)
    store.insert_follow_up(db, c1.id, None, "reminder")
    app = fake_app()
    assert run(main.process_follow_ups(app, db, BIZ_SETTINGS, now=BIZ_NOW)) == 1
    callback_data = app.bot.calls[0]["reply_markup"].inline_keyboard[0][0].callback_data

    stop_handler = main.build_app("000000:TEST_TOKEN", bot).handlers[0][-2]
    query = SimpleNamespace(
        data=callback_data,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=CHAT2, reply_text=AsyncMock(), reply_document=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=CAFE2), callback_query=query)
    run(stop_handler.callback(update, None))

    query.message.reply_text.assert_not_awaited()
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", c1.id) is True
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s::uuid", c2.id) is True
