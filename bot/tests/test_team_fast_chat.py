import asyncio
from datetime import datetime
import threading
from zoneinfo import ZoneInfo

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from conftest import scalar
from geco_bot.main import OrderBot, build_app
from geco_bot.team import agents, batch, context, runner, snapshot, store
from test_team_sql import pause, staff_call
from test_team_store import AS_OF, _seed_prototype

MANILA = ZoneInfo("Asia/Manila")
BIZ_NOW = datetime(2026, 12, 16, 9, 0, tzinfo=MANILA)
AS_OF_NOW = datetime(AS_OF.year, AS_OF.month, AS_OF.day, 9, 0, tzinfo=MANILA)
MAX_TRIPS_BEFORE_AI = 10
TRIPS_BEFORE_EVENT_STOCK = 9
TYPED_QUESTION = "How are Whipping Cream sales this month?"
POLL_ROUNDS = 150
POLL_SECONDS = 0.02


class TripCounter:
    def __init__(self, monkeypatch):
        self.total = 0
        real_execute = psycopg.Cursor.execute
        real_pipeline = psycopg.Connection.pipeline
        real_connection = ConnectionPool.connection
        counter = self

        def execute(cursor, *args, **kwargs):
            if cursor.connection.pgconn.pipeline_status == 0:
                counter.total += 1
            return real_execute(cursor, *args, **kwargs)

        def pipeline(connection):
            counter.total += 1
            return real_pipeline(connection)

        def connection(pool, *args, **kwargs):
            counter.total += 1
            return real_connection(pool, *args, **kwargs)

        monkeypatch.setattr(psycopg.Cursor, "execute", execute)
        monkeypatch.setattr(psycopg.Connection, "pipeline", pipeline)
        monkeypatch.setattr(ConnectionPool, "connection", connection)


def _ask(db, text: str = TYPED_QUESTION) -> int:
    return staff_call(db, "select create_goal('question', %s)", text)


def _cannot_help(*_args, **_kwargs):
    return context.ChatDecision(answer="cannot_help")


def test_typed_question_reaches_the_ai_in_a_few_trips(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    counter = TripCounter(monkeypatch)
    trips_at_call: list[int] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        trips_at_call.append(counter.total)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    runner.handle_goal(db, goal_id, AS_OF)

    assert len(trips_at_call) == 1
    assert trips_at_call[0] <= MAX_TRIPS_BEFORE_AI, f"{trips_at_call[0]} trips before the AI call"


def test_the_event_stock_reads_add_no_trip(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    counter = TripCounter(monkeypatch)
    trips_at_call: list[int] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        trips_at_call.append(counter.total)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    runner.handle_goal(db, goal_id, AS_OF)

    assert trips_at_call == [TRIPS_BEFORE_EVENT_STOCK]


def test_retry_reloads_nothing(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    counter = TripCounter(monkeypatch)
    trips_at_call: list[int] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        trips_at_call.append(counter.total)
        if len(trips_at_call) == 1:
            return context.ChatDecision(answer="reply", reply="Whipping Cream sold 987654 units.")
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    runner.handle_goal(db, goal_id, AS_OF)

    assert len(trips_at_call) == 2
    assert trips_at_call[1] == trips_at_call[0]


def test_prompt_matches_what_the_old_path_built(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    goal = store.load_goal(db, goal_id)
    expected = context.build_briefing(db, goal, AS_OF, snapshot_text=snapshot.build_snapshot(db, AS_OF).text)
    prompts: list[str] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        prompts.append(prompt)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    runner.handle_goal(db, goal_id, AS_OF)

    assert prompts == [expected]


def test_team_pass_does_not_answer_questions(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    monkeypatch.setattr(agents, "invoke_llm", _cannot_help)

    result = runner.run_team_pass(db, now=AS_OF_NOW, business_days=())

    assert result["answered"] == []
    assert scalar(db, "select answered_at is null from goals where id = %s", goal_id) is True


def test_questions_are_answered_oldest_first_one_at_a_time(db, monkeypatch):
    _seed_prototype(db)
    first_id = _ask(db, "How is Fresh Milk doing?")
    second_id = _ask(db, "How is Butter doing?")
    monkeypatch.setattr(agents, "invoke_llm", _cannot_help)

    assert runner.answer_next_question(db, now=AS_OF_NOW) == first_id
    assert scalar(db, "select answered_at is null from goals where id = %s", second_id) is True
    assert runner.answer_next_question(db, now=AS_OF_NOW) == second_id
    assert runner.answer_next_question(db, now=AS_OF_NOW) is None


def test_question_is_answered_while_agents_are_paused(db, monkeypatch):
    _seed_prototype(db)
    pause(db, True)
    goal_id = _ask(db)
    monkeypatch.setattr(agents, "invoke_llm", _cannot_help)

    assert runner.answer_next_question(db, now=AS_OF_NOW) == goal_id
    assert scalar(db, "select reply is not null from goals where id = %s", goal_id) is True


def test_question_left_half_answered_is_answered_once_after_restart(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    store.mark_goal_picked_up(db, goal_id)
    calls: list[str] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        calls.append(prompt)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)

    assert runner.answer_next_question(db, now=AS_OF_NOW) == goal_id
    assert runner.answer_next_question(db, now=AS_OF_NOW) is None
    assert len(calls) == 1
    assert scalar(db, "select reply is not null from goals where id = %s", goal_id) is True


def test_reply_is_saved_once(db):
    _seed_prototype(db)
    goal_id = _ask(db)
    view = {"advice_only": True, "items": [], "missed_work": [], "refused_items": []}

    store.save_goal_reply(db, goal_id, "First", view, finished=True, only_if_unanswered=True)
    store.save_goal_reply(db, goal_id, "Second", view, finished=True, only_if_unanswered=True)

    assert scalar(db, "select reply from goals where id = %s", goal_id) == "First"


def test_failed_answer_saves_the_sorry_reply(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)

    def explode(*_args, **_kwargs):
        raise RuntimeError("database blip")

    monkeypatch.setattr(store, "load_team_inputs", explode)

    assert runner.answer_next_question(db, now=AS_OF_NOW) == goal_id
    assert scalar(db, "select reply from goals where id = %s", goal_id) == "Sorry, I could not answer that. Please ask again."
    assert runner.answer_next_question(db, now=AS_OF_NOW) is None


def test_question_answered_while_a_job_is_running(db, reader, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("truncate table follow_ups, supplier_order_lines, supplier_orders, agent_actions, jobs, goals restart identity cascade")
    job_goal_id = staff_call(db, "select create_goal('goal', 'Restock', null, array['Restock DRY-WHL-1L'])")
    store.create_job(db, job_goal_id, "restock", "restock:DRY-WHL-1L", "low stock")
    job_started = threading.Event()
    release_job = threading.Event()

    def slow_job(_db, as_of=None):
        job_started.set()
        release_job.wait(timeout=10.0)
        return {"job_id": 1}

    monkeypatch.setattr(runner, "run_next_job", slow_job)
    monkeypatch.setattr(agents, "invoke_llm", _cannot_help)

    async def run_test():
        bot = OrderBot(db, reader, now_fn=lambda: BIZ_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=0.02, question_seconds=0.02)
        await app.post_init(app)
        try:
            for _ in range(POLL_ROUNDS):
                if job_started.is_set():
                    break
                await asyncio.sleep(POLL_SECONDS)
            assert job_started.is_set()
            goal_id = _ask(db)
            for _ in range(POLL_ROUNDS):
                if scalar(db, "select answered_at is not null from goals where id = %s", goal_id):
                    break
                await asyncio.sleep(POLL_SECONDS)
            assert scalar(db, "select answered_at is not null from goals where id = %s", goal_id) is True
            assert not release_job.is_set()
        finally:
            release_job.set()
            await app.post_shutdown(app)

    asyncio.run(run_test())


def test_question_not_answered_twice_when_both_loops_run(db, reader, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    prompts: list[str] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        prompts.append(prompt)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)

    async def run_test():
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: AS_OF_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=0.02, question_seconds=0.02)
        await app.post_init(app)
        try:
            for _ in range(POLL_ROUNDS):
                if scalar(db, "select answered_at is not null from goals where id = %s", goal_id):
                    break
                await asyncio.sleep(POLL_SECONDS)
            for _ in range(POLL_ROUNDS // 10):
                await asyncio.sleep(POLL_SECONDS)
        finally:
            await app.post_shutdown(app)

    asyncio.run(run_test())
    assert len(prompts) == 1
    assert scalar(db, "select count(*) from goals where kind = 'question' and reply is not null") == 1


def test_shutdown_waits_for_the_running_answer(db, reader, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    started = threading.Event()
    release = threading.Event()

    def slow_invoke(agent_name, model, instruction, prompt, schema):
        started.set()
        release.wait(timeout=10.0)
        return context.ChatDecision(answer="cannot_help")

    monkeypatch.setattr(agents, "invoke_llm", slow_invoke)

    async def run_test():
        bot = OrderBot(db, reader, business_days=(), now_fn=lambda: AS_OF_NOW)
        app = build_app("123456:ABC", bot, poll_seconds=60.0, team_seconds=60.0, question_seconds=0.02)
        await app.post_init(app)
        for _ in range(POLL_ROUNDS):
            if started.is_set():
                break
            await asyncio.sleep(POLL_SECONDS)
        assert started.is_set()
        threading.Timer(0.3, release.set).start()
        await app.post_shutdown(app)
        assert scalar(db, "select answered_at is not null from goals where id = %s", goal_id) is True

    asyncio.run(run_test())


def test_a_loader_that_writes_through_read_together_is_refused(db):
    _seed_prototype(db)
    before = scalar(db, "select stock_qty from products where sku = 'DRY-WHL-1L'")

    def writing_loader(source):
        with source.pool.connection() as conn:
            conn.execute("update products set stock_qty = 0 where sku = 'DRY-WHL-1L'")
            return conn.execute("select count(*) as n from products").fetchone()["n"]

    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        batch.read_together(db, writing_loader)

    assert scalar(db, "select stock_qty from products where sku = 'DRY-WHL-1L'") == before


def test_a_fallback_reply_never_replaces_a_saved_one(db, monkeypatch):
    _seed_prototype(db)
    goal_id = _ask(db)
    goal = store.load_goal(db, goal_id)
    view = {"advice_only": True, "items": [], "missed_work": [], "refused_items": []}

    def save_then_fail(_db, saved_goal_id, as_of=None, *, goal=None):
        store.save_goal_reply(db, saved_goal_id, "Saved answer", view, finished=True, only_if_unanswered=True)
        raise RuntimeError("late failure")

    monkeypatch.setattr(runner, "handle_goal", save_then_fail)

    assert runner._handle_waiting_goal(db, goal, AS_OF) == runner.FALLBACK
    assert scalar(db, "select reply from goals where id = %s", goal_id) == "Saved answer"
