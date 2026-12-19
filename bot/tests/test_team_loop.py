import asyncio
from datetime import datetime, timedelta
import threading
import time
from zoneinfo import ZoneInfo

from conftest import scalar
from geco_bot import curator
from geco_bot.config import load_settings
from geco_bot.main import OrderBot, build_app, process_follow_ups
from geco_bot.team import agents, runner, store
from test_team_sql import pause, staff_call
from test_team_store import (
    AS_OF,
    _approve_and_send_supplier_order,
    _draft_supplier_order,
    _seed_prototype,
)

MANILA = ZoneInfo("Asia/Manila")
BIZ_NOW = datetime(2026, 12, 16, 9, 0, tzinfo=MANILA)
AS_OF_NOW = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 9, 0, tzinfo=MANILA)
ALL_DAYS = (0, 1, 2, 3, 4, 5, 6)


def _clear_team(db) -> None:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "truncate table follow_ups, supplier_order_lines, supplier_orders, "
            "agent_actions, jobs, goals restart identity cascade"
        )


def _make_positive_chats(db, customer_ids: list[str]) -> None:
    with db.pool.connection() as conn, conn.transaction():
        for idx, cid in enumerate(customer_ids, start=1):
            conn.execute(
                "update conversations set telegram_chat_id = %s where customer_id = %s::uuid",
                (9000 + idx, cid),
            )


def _seed_due_receipt(db) -> str:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update orders set receipt_sent_at = now() where receipt_sent_at is null")
        cust = conn.execute(
            "insert into customers (name, kind, tier_id, telegram_user_id) "
            "values ('Receipt Cafe', 'cafe', 1, 777001) returning id::text as id"
        ).fetchone()
        conv = conn.execute(
            "insert into conversations (customer_id, telegram_chat_id) "
            "values (%s::uuid, 777001) returning id::text as id",
            (cust["id"],),
        ).fetchone()
        order = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at) "
            "values (%s::uuid, %s::uuid, 'confirmed', 'text', 10.00, now() - interval '10 minutes') "
            "returning id::text as id",
            (cust["id"], conv["id"]),
        ).fetchone()
    return order["id"]


def test_config_question_seconds_default(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://postgres@127.0.0.1/test")
    monkeypatch.delenv("QUESTION_SECONDS", raising=False)
    assert load_settings().question_seconds == 1.0
    monkeypatch.setenv("QUESTION_SECONDS", "0.5")
    assert load_settings().question_seconds == 0.5


def test_config_team_seconds_default(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://postgres@127.0.0.1/test")
    monkeypatch.delenv("TEAM_SECONDS", raising=False)
    settings = load_settings()
    assert settings.team_seconds == 5.0


def test_receipt_sent_while_fake_job_runs(db, reader, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    order_id = _seed_due_receipt(db)

    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")

    job_started = threading.Event()
    release_job = threading.Event()
    receipt_sent = asyncio.Event()
    sent_docs: list[dict] = []

    def slow_job(_db, as_of=None):
        job_started.set()
        release_job.wait(timeout=5.0)
        return {"job_id": 1}

    monkeypatch.setattr(runner, "run_next_job", slow_job)

    async def run_test():
        bot = OrderBot(db, reader, now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.02, team_seconds=0.02)

        async def fake_send_document(_self, **kwargs):
            sent_docs.append(kwargs)
            receipt_sent.set()

        monkeypatch.setattr(type(app.bot), "send_document", fake_send_document)
        await app.post_init(app)
        try:
            for _ in range(100):
                if job_started.is_set():
                    break
                await asyncio.sleep(0.02)
            assert job_started.is_set()
            await asyncio.wait_for(receipt_sent.wait(), timeout=2.0)
            assert len(sent_docs) == 1
            assert sent_docs[0]["chat_id"] == 777001
            assert scalar(db, "select receipt_sent_at is not null from orders where id = %s::uuid", order_id) is True
        finally:
            release_job.set()
            await app.post_shutdown(app)

    asyncio.run(run_test())


def test_stopped_bot_leaves_no_job_running(db, reader, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'running' where id = %s", (job_id,))

    monkeypatch.setattr(runner, "run_team_pass", lambda *_args, **_kwargs: {"answered": [], "opening_id": None, "job": None})

    async def run_test():
        bot = OrderBot(db, reader, now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.05, team_seconds=0.05)
        await app.post_init(app)
        await app.post_shutdown(app)

    asyncio.run(run_test())
    assert scalar(db, "select count(*) from jobs where status = 'running'") == 0
    assert scalar(db, "select status from jobs where id = %s", job_id) == "queued"


def test_restart_requeues_running_job_and_completes(db, reader, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'running' where id = %s", (job_id,))

    async def run_test():
        bot = OrderBot(db, reader, business_days=ALL_DAYS, now_fn=lambda: AS_OF_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.05, team_seconds=0.02)
        await app.post_init(app)
        try:
            for _ in range(100):
                if scalar(db, "select status from jobs where id = %s", job_id) == "completed":
                    break
                await asyncio.sleep(0.02)
        finally:
            await app.post_shutdown(app)

    asyncio.run(run_test())
    assert scalar(db, "select status from jobs where id = %s", job_id) == "completed"


def test_restart_does_not_duplicate_opening_or_draft(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, list(buyer_ids.values()))
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    first = runner.run_team_pass(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert first["opening_id"] is not None

    while runner.run_next_job(db, as_of=AS_OF) is not None:
        pass

    second = runner.run_team_pass(db, now=AS_OF_NOW + timedelta(hours=1), business_days=ALL_DAYS)
    assert second["opening_id"] is None
    assert scalar(db, "select count(*) from goals where kind = 'opening'") == 1
    assert scalar(db, "select count(*) from supplier_orders where status = 'waiting'") == 4


def test_paused_morning_adds_nothing(db):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, list(buyer_ids.values()))
    pause(db, True)

    result = runner.run_team_pass(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert result["opening_id"] is None
    assert result["job"] is None
    assert scalar(db, "select count(*) from goals where kind = 'opening'") == 0
    assert scalar(db, "select count(*) from jobs") == 0
    assert scalar(db, "select count(*) from supplier_orders") == 0
    assert scalar(db, "select count(*) from follow_ups") == 0


def test_morning_restock_draft_stays_waiting_until_approved(db, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    first = runner.run_team_pass(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    opening_id = first["opening_id"]
    assert opening_id is not None

    while runner.run_next_job(db, as_of=AS_OF) is not None:
        pass

    assert scalar(db, "select count(*) from supplier_orders where status = 'waiting'") == 4
    assert scalar(db, "select finished_at is null from goals where id = %s", opening_id) is True
    assert scalar(db, "select count(*) from goals where goal_id = %s and kind = 'finished'", opening_id) == 0


def test_morning_offer_followed_by_do_all_reaches_buyer_once(db, reader, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, [buyer_ids["B1"]])
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    opening_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert opening_id is not None

    while runner.run_next_job(db, as_of=AS_OF) is not None:
        pass

    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", buyer_ids["B1"]) == 1

    question_id = staff_call(db, "select create_goal('question', 'What should we prepare for?', 'What should we prepare for?')")
    q_result = runner.handle_goal(db, question_id, AS_OF)
    follow_up_targets = {item["target"] for item in q_result["reply_view"]["items"] if item["agent"] == "follow_up"}
    assert buyer_ids["B1"] not in follow_up_targets

    do_all_items = [item["item"] for item in q_result["reply_view"]["items"]]
    if do_all_items:
        goal_id = staff_call(db, "select create_goal('goal', 'Do all', null, %s::text[])", do_all_items)
        runner.handle_goal(db, goal_id, AS_OF)
        while runner.run_next_job(db, as_of=AS_OF) is not None:
            pass

    assert scalar(db, "select count(*) from follow_ups where customer_id = %s::uuid", buyer_ids["B1"]) == 1

    class FakeTgBot:
        def __init__(self):
            self.sent: list[dict] = []

        async def send_message(self, chat_id, text, **kwargs):
            self.sent.append({"chat_id": chat_id, "text": text, **kwargs})

    class FakeApp:
        def __init__(self):
            self.bot = FakeTgBot()

    fake_app = FakeApp()
    send_at = AS_OF_NOW + timedelta(days=1)
    bot = OrderBot(db, reader, now_fn=lambda: send_at)
    sent_count = asyncio.run(process_follow_ups(fake_app, db, bot, now=send_at))
    assert sent_count == 1
    assert len(fake_app.bot.sent) == 1


def test_buyer_without_positive_chat_excluded_from_opening(db):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, [buyer_ids["B1"]])

    opening_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert opening_id is not None
    opening = store.load_goal(db, opening_id)
    assert "Corner Cafe" in opening["reply"]
    assert "Sunrise Bakery" not in opening["reply"]

    jobs = store.load_goal_jobs(db, opening_id)
    follow_up_tasks = {j["task"] for j in jobs if j["agent"] == "follow_up"}
    assert follow_up_tasks == {f"follow_up:{buyer_ids['B1']}"}


def test_product_covered_by_stock_plus_on_the_way_gets_no_job(db):
    _seed_prototype(db)
    _clear_team(db)

    job_id = store.create_job(
        db,
        staff_call(db, "select create_goal('goal', 'Prior', null, array['Restock DRY-WHL-1L'])"),
        "restock",
        "restock:DRY-WHL-1L",
        "prior",
    )
    store.claim_next_job(db)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 0 where sku = 'DRY-WHL-1L'")
        order_id = _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 20}], "Dairy Co")
        _approve_and_send_supplier_order(conn, order_id, [{"sku": "DRY-WHL-1L", "packs": 20}])

    opening_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert opening_id is not None
    jobs = store.load_goal_jobs(db, opening_id)
    restock_tasks = {j["task"] for j in jobs if j["agent"] == "restock"}
    assert "restock:DRY-WHL-1L" not in restock_tasks


def test_team_pass_leaves_waiting_question_to_question_loop(db, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)

    goal_id = staff_call(db, "select create_goal('goal', 'Work', null, array['Restock DRY-WHL-1L'])")
    store.mark_goal_picked_up(db, goal_id)
    j1 = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    j2 = store.create_job(db, goal_id, "restock", "restock:DRY-CRM-1L", "low stock")
    q_id = staff_call(db, "select create_goal('question', 'What is running low?', 'What is running low?')")

    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    result = runner.run_team_pass(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert result["answered"] == []
    assert scalar(db, "select answered_at is null from goals where id = %s", q_id) is True
    assert scalar(db, "select status from jobs where id = %s", j1) == "completed"
    assert scalar(db, "select status from jobs where id = %s", j2) == "queued"

    assert runner.answer_next_question(db, now=AS_OF_NOW) == q_id
    assert scalar(db, "select answered_at is not null from goals where id = %s", q_id) is True


def test_opening_text_variants_and_finished_turn(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, [buyer_ids["B1"]])
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    opening_both = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    reply_both = store.load_goal(db, opening_both)["reply"]
    assert reply_both.startswith("Good morning. Restock: ")
    assert ". Follow-up will contact: Corner Cafe." in reply_both

    _clear_team(db)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 10000")
    opening_followup = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert store.load_goal(db, opening_followup)["reply"] == "Good morning. Follow-up will contact: Corner Cafe."
    runner.run_next_job(db, as_of=AS_OF)
    assert scalar(db, "select finished_at is not null from goals where id = %s", opening_followup) is True
    assert scalar(db, "select count(*) from goals where goal_id = %s and kind = 'finished'", opening_followup) == 1

    _clear_team(db)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update customers set follow_ups_stopped_at = now()")
    opening_none = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert store.load_goal(db, opening_none)["reply"] == "Good morning. Nothing needs doing today."
    assert scalar(db, "select finished_at is not null from goals where id = %s", opening_none) is True
    assert scalar(db, "select count(*) from jobs") == 0

    _clear_team(db)
    outside_hours = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 7, 0, tzinfo=MANILA)
    assert runner.create_opening_if_due(db, now=outside_hours, business_days=ALL_DAYS) is None
    assert runner.create_opening_if_due(db, now=AS_OF_NOW) is None


def test_shutdown_waits_for_running_pass_and_skips_new_job(db, reader, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")

    started = threading.Event()
    release = threading.Event()

    def slow_ai(*_args, **_kwargs):
        started.set()
        release.wait(timeout=5.0)
        raise RuntimeError("offline")

    monkeypatch.setattr(agents, "run_job", slow_ai)

    async def run_test():
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: AS_OF_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.05, team_seconds=0.02)
        await app.post_init(app)
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.02)
        assert started.is_set()

        shutdown_task = asyncio.create_task(app.post_shutdown(app))
        await asyncio.sleep(0.1)
        assert not shutdown_task.done()
        release.set()
        await asyncio.wait_for(shutdown_task, timeout=10.0)

    asyncio.run(run_test())
    assert scalar(db, "select status from jobs where id = %s", job_id) == "completed"
    assert scalar(db, "select count(*) from supplier_orders") == 1


def test_rerun_after_crash_completes_without_duplicate(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, [buyer_ids["B1"]])
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    goal_id = staff_call(db, "select create_goal('goal', 'Work', null, array['Restock DRY-WHL-1L'])")
    restock_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    follow_up_id = store.create_job(db, goal_id, "follow_up", f"follow_up:{buyer_ids['B1']}", "Quiet buyer")

    runner.run_next_job(db, as_of=AS_OF)
    runner.run_next_job(db, as_of=AS_OF)
    assert scalar(db, "select count(*) from supplier_orders") == 1
    assert scalar(db, "select count(*) from follow_ups") == 1

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'running' where id in (%s, %s)", (restock_id, follow_up_id))
    store.requeue_running_jobs(db)

    runner.run_next_job(db, as_of=AS_OF)
    runner.run_next_job(db, as_of=AS_OF)
    assert scalar(db, "select status from jobs where id = %s", restock_id) == "completed"
    assert scalar(db, "select status from jobs where id = %s", follow_up_id) == "completed", scalar(db, "select result from jobs where id = %s", follow_up_id)
    assert scalar(db, "select count(*) from supplier_orders") == 1
    assert scalar(db, "select count(*) from follow_ups") == 1


def test_queued_and_running_jobs_excluded_from_opening_and_plan(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, list(buyer_ids.values()))
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    day1_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert day1_id is not None
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'running' where goal_id = %s and task = 'restock:DRY-WHL-1L'", (day1_id,))

    q_id = staff_call(db, "select create_goal('question', 'What should we prepare for?', 'What should we prepare for?')")
    plan = runner.handle_goal(db, q_id, AS_OF)["reply_view"]
    assert plan["items"] == []

    day2_id = runner.create_opening_if_due(db, now=AS_OF_NOW + timedelta(days=1), business_days=ALL_DAYS)
    assert day2_id is not None
    assert store.load_goal(db, day2_id)["reply"] == "Good morning. Nothing needs doing today."
    assert store.load_goal_jobs(db, day2_id) == []


def test_pass_syncs_finished_turn_for_open_opening_after_approval(db, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    opening_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert opening_id is not None
    while runner.run_next_job(db, as_of=AS_OF) is not None:
        pass

    orders = store.load_goal_supplier_orders(db, opening_id)
    with db.pool.connection() as conn, conn.transaction():
        for order in orders:
            lines = [{"sku": line["sku"], "packs": line["drafted_packs"]} for line in store.load_supplier_order(db, order["id"])["lines"]]
            _approve_and_send_supplier_order(conn, order["id"], lines)

    runner.run_team_pass(db, now=AS_OF_NOW + timedelta(hours=1), business_days=ALL_DAYS)
    assert scalar(db, "select finished_at is not null from goals where id = %s", opening_id) is True
    assert scalar(db, "select count(*) from goals where goal_id = %s and kind = 'finished' and reply = 'All jobs finished.'", opening_id) == 1


def test_failed_waiting_question_gets_fixed_reply_and_no_retry(db, monkeypatch):
    from geco_bot.team import answers as team_answers

    _seed_prototype(db)
    _clear_team(db)
    q_id = staff_call(db, "select create_goal('question', 'What is running low?', 'What is running low?')")
    calls = {"n": 0}

    def boom(*_args, **_kwargs):
        calls["n"] += 1
        raise RuntimeError("transient error")

    monkeypatch.setattr(team_answers, "answer_question", boom)
    assert runner.answer_next_question(db, now=AS_OF_NOW) == q_id
    assert runner.answer_next_question(db, now=AS_OF_NOW) is None

    row = store.load_goal(db, q_id)
    assert calls["n"] == 1
    assert row["reply"] == "Sorry, I could not answer that. Please ask again."
    assert row["answered_at"] is not None
    assert row["finished_at"] is not None


def test_failed_receipt_task_still_stops_team_task_and_requeues(db, reader, monkeypatch):
    import contextlib

    _seed_prototype(db)
    _clear_team(db)
    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'running' where id = %s", (job_id,))

    monkeypatch.setattr(runner, "run_team_pass", lambda *_args, **_kwargs: {"answered": [], "opening_id": None, "job": None})

    async def run_test():
        bot = OrderBot(db, reader, now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=60.0)
        await app.post_init(app)
        team_task = app.bot_data["team_task"]
        old_receipt = app.bot_data.pop("receipt_task")
        old_receipt.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await old_receipt

        async def dead_receipt():
            raise RuntimeError("receipt boom")

        crashed = asyncio.create_task(dead_receipt())
        with contextlib.suppress(RuntimeError):
            await crashed
        app.bot_data["receipt_task"] = crashed

        try:
            await app.post_shutdown(app)
        except RuntimeError:
            pass
        assert team_task.done()
        assert "team_task" not in app.bot_data

    asyncio.run(run_test())
    assert scalar(db, "select status from jobs where id = %s", job_id) == "queued"


def test_do_all_from_stale_question_plan_skips_queued_work(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, list(buyer_ids.values()))
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    q_id = staff_call(db, "select create_goal('question', 'What should we prepare for?', 'What should we prepare for?')")
    plan = runner.handle_goal(db, q_id, AS_OF)["reply_view"]
    items = [item["item"] for item in plan["items"]]
    assert len(items) >= 2

    opening_id = runner.create_opening_if_due(db, now=AS_OF_NOW, business_days=ALL_DAYS)
    assert opening_id is not None
    opening_jobs = store.load_goal_jobs(db, opening_id)
    assert len(opening_jobs) >= 2
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from jobs where id = %s", (opening_jobs[0]["id"],))
    before_count = scalar(db, "select count(*) from jobs")

    goal_id = staff_call(db, "select create_goal('goal', 'Do all', null, %s::text[])", items)
    result = runner.handle_goal(db, goal_id, AS_OF)
    after_count = scalar(db, "select count(*) from jobs")
    duplicate_tasks = scalar(db, "select count(*) from (select task from jobs group by task having count(*) > 1) t")

    assert len(result["job_ids"]) == 1
    assert after_count == before_count + 1
    assert duplicate_tasks == 0


def test_shutdown_timeout_keeps_job_running_and_completed_cannot_fail(db, reader, monkeypatch):
    import geco_bot.main as gmain

    _seed_prototype(db)
    _clear_team(db)
    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")

    started = threading.Event()
    release = threading.Event()

    def slow_ai(*_args, **_kwargs):
        started.set()
        release.wait(timeout=10.0)
        raise RuntimeError("offline")

    monkeypatch.setattr(agents, "run_job", slow_ai)
    real_wait_for = asyncio.wait_for

    async def short_wait_for(aw, timeout):
        return await real_wait_for(aw, 0.2)

    monkeypatch.setattr(gmain.asyncio, "wait_for", short_wait_for)

    async def run_test():
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: AS_OF_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.05, team_seconds=0.02)
        await app.post_init(app)
        for _ in range(100):
            if started.is_set():
                break
            await asyncio.sleep(0.02)
        assert started.is_set()
        await app.post_shutdown(app)
        assert scalar(db, "select status from jobs where id = %s", job_id) == "running"
        assert await asyncio.to_thread(runner.run_next_job, db, AS_OF) is None
        release.set()
        await asyncio.sleep(0.3)

    asyncio.run(run_test())
    assert scalar(db, "select status from jobs where id = %s", job_id) == "completed"
    store.finish_job(db, job_id, "failed", {"error": "late"})
    assert scalar(db, "select status from jobs where id = %s", job_id) == "completed"


def test_restock_rerun_after_crash_writes_goal_turn_once(db, monkeypatch):
    _seed_prototype(db)
    _clear_team(db)
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    job_id = store.create_job(db, goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    runner.run_next_job(db, as_of=AS_OF)

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'queued', result = null where id = %s", (job_id,))
        conn.execute("delete from goals where goal_id = %s and kind = 'supplier_order'", (goal_id,))

    runner.run_next_job(db, as_of=AS_OF)
    assert scalar(db, "select status from jobs where id = %s", job_id) == "completed"
    assert scalar(db, "select count(*) from goals where goal_id = %s and kind = 'supplier_order'", goal_id) == 1

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update jobs set status = 'queued', result = null where id = %s", (job_id,))
    runner.run_next_job(db, as_of=AS_OF)
    assert scalar(db, "select count(*) from goals where goal_id = %s and kind = 'supplier_order'", goal_id) == 1


def test_partial_goal_failure_keeps_work_started_reply(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _clear_team(db)
    _make_positive_chats(db, list(buyer_ids.values()))
    monkeypatch.setattr(agents, "run_job", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("offline")))

    q_id = staff_call(db, "select create_goal('question', 'What should we prepare for?', 'What should we prepare for?')")
    plan = runner.handle_goal(db, q_id, AS_OF)["reply_view"]
    items = [item["item"] for item in plan["items"]]
    assert len(items) >= 2

    goal_id = staff_call(db, "select create_goal('goal', 'Do all', null, %s::text[])", items)
    real_create_job = store.create_job
    calls = {"n": 0}

    def flaky_create_job(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("db blip")
        return real_create_job(*args, **kwargs)

    monkeypatch.setattr(store, "create_job", flaky_create_job)
    runner.run_team_pass(db, now=AS_OF_NOW, business_days=())

    row = store.load_goal(db, goal_id)
    assert len(store.load_goal_jobs(db, goal_id)) == 1
    assert row["reply"] == "Work started (1 job(s) queued)."
    assert row["finished_at"] is None


def test_shutdown_waits_for_running_curation(db, reader, monkeypatch):
    import geco_bot.main as gmain

    monkeypatch.setattr(gmain, "CURATION_SHUTDOWN_TIMEOUT_SECONDS", 0.4, raising=False)
    monkeypatch.setattr(runner, "run_team_pass", lambda *_args, **_kwargs: {"answered": [], "opening_id": None, "job": None})

    customer = db.customer_by_telegram_id(-100001)
    conv_id = db.conversation_id(customer.id, 555)

    def seed_question(question: str, answer_text: str) -> int:
        qid = db.open_question(conv_id, question, "policy", food_safety=False)
        with db.pool.connection() as conn, conn.transaction():
            conn.execute(
                "update open_questions set answer = %s, answered_at = now(), answer_sent_at = null where id = %s",
                (answer_text, qid),
            )
        return qid

    qid_short = seed_question("When do you deliver?", "We deliver Monday to Saturday.")

    async def run_short():
        started = asyncio.Event()

        async def short_adk(_prompt: str, _model: str) -> curator.CuratorOutput:
            started.set()
            await asyncio.sleep(0.05)
            return curator.CuratorOutput(
                topic="delivery",
                wordings=["Delivery schedule"],
                conflicts_with=[],
                one_buyer=False,
                food_safety=False,
            )

        monkeypatch.setattr(curator, "_run_curator_adk", short_adk)
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.02, team_seconds=60.0)

        async def fake_send_message(_self, **_kwargs):
            return None

        monkeypatch.setattr(type(app.bot), "send_message", fake_send_message)
        await app.post_init(app)
        try:
            await asyncio.wait_for(started.wait(), timeout=2.0)
        finally:
            t0 = time.monotonic()
            await app.post_shutdown(app)
            elapsed = time.monotonic() - t0
        assert elapsed < 0.4

    asyncio.run(run_short())
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid_short}") == 1
    assert scalar(db, "select status from knowledge_entries where source = %s", f"staff_answer:{qid_short}") == "unconfirmed"

    qid_long = seed_question("What are your pickup hours?", "Pickup is 9am to 4pm.")

    async def run_long():
        started = asyncio.Event()

        async def long_adk(_prompt: str, _model: str) -> curator.CuratorOutput:
            started.set()
            await asyncio.sleep(5.0)
            return curator.CuratorOutput(
                topic="pickup",
                wordings=["Pickup hours"],
                conflicts_with=[],
                one_buyer=False,
                food_safety=False,
            )

        monkeypatch.setattr(curator, "_run_curator_adk", long_adk)
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=0.02, team_seconds=60.0)

        async def fake_send_message(_self, **_kwargs):
            return None

        monkeypatch.setattr(type(app.bot), "send_message", fake_send_message)
        await app.post_init(app)
        try:
            await asyncio.wait_for(started.wait(), timeout=2.0)
        finally:
            t0 = time.monotonic()
            await app.post_shutdown(app)
            elapsed = time.monotonic() - t0
        assert elapsed < 1.0

    asyncio.run(run_long())
    assert scalar(db, "select count(*) from knowledge_entries where source = %s", f"staff_answer:{qid_long}") == 0
