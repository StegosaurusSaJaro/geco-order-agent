from contextlib import contextmanager

import pytest
from psycopg import errors

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
TOO_LONG = 1001
SUGGESTED_TOO_LONG = 121
MAX_PICKED_ITEMS = 20
PICKED_ITEM_TOO_LONG = 201
AGENT_TOO_LONG = 41
TASK_TOO_LONG = 61
REASON_TOO_LONG = 301
ACTION_TOO_LONG = 201
CLAIM_TIMEOUT = "2s"
LOCK_TIMEOUT = "200ms"
TEAM_TABLES = ["goals", "jobs", "agent_actions", "team_settings"]
STAFF_CALLS = ["select create_goal('question', 'Hi')", "select set_agents_paused(true)"]
BOT_CALL = "select * from claim_next_job()"


@contextmanager
def acting_as(db, role: str, staff_id: str | None = None):
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(f"set local role {role}")
        if staff_id:
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
        yield conn


def staff_call(db, sql: str, *params):
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        return next(iter(conn.execute(sql, params).fetchone().values()))


def ask(db, text: str = "What should we prepare for?") -> int:
    return staff_call(db, "select create_goal('question', %s)", text)


def start_goal(db) -> int:
    return staff_call(db, "select create_goal('goal', 'Do all', null, %s)", ["restock"])


def pause(db, paused: bool):
    assert staff_call(db, "select set_agents_paused(%s)", paused) is paused


def add_job(
    db,
    goal_id: int,
    waits_for: int | None = None,
    task: str = "draft_order",
    agent: str = "restock",
    reason: str = "Stock is low",
) -> int:
    with acting_as(db, "service_role") as conn:
        return conn.execute(
            "insert into jobs (goal_id, agent, task, reason, waits_for)"
            " values (%s, %s, %s, %s, %s) returning id",
            (goal_id, agent, task, reason, waits_for),
        ).fetchone()["id"]


def claim(db) -> int | None:
    with acting_as(db, "service_role") as conn:
        row = conn.execute(BOT_CALL).fetchone()
    return row["id"] if row else None


def finish(db, job_id: int, status: str):
    with acting_as(db, "service_role") as conn:
        conn.execute("update jobs set status = %s where id = %s", (status, job_id))


def test_paused_team_gets_no_job_but_questions_are_picked_up(db):
    job_id = add_job(db, start_goal(db))
    pause(db, True)
    question_id = ask(db)

    assert claim(db) is None
    with acting_as(db, "service_role") as conn:
        picked = conn.execute(
            "update goals set picked_up_at = now() where id = %s and picked_up_at is null returning id",
            (question_id,),
        ).fetchone()
    assert picked["id"] == question_id

    pause(db, False)
    assert claim(db) == job_id


def test_pause_refuses_new_goals_only(db):
    pause(db, True)
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        start_goal(db)
    assert ask(db)

    pause(db, False)
    assert start_goal(db)


def test_two_connections_never_claim_the_same_job(db):
    goal_id = start_goal(db)
    first, second = add_job(db, goal_id), add_job(db, goal_id)

    with acting_as(db, "service_role") as one:
        assert one.execute(BOT_CALL).fetchone()["id"] == first
        with acting_as(db, "service_role") as two:
            two.execute(f"set local statement_timeout = '{CLAIM_TIMEOUT}'")
            assert two.execute(BOT_CALL).fetchone()["id"] == second
            assert two.execute(BOT_CALL).fetchone() is None


@pytest.mark.parametrize("outcome, released", [("completed", True), ("failed", False)])
def test_waiting_job_needs_a_completed_job(db, outcome, released):
    goal_id = start_goal(db)
    first = add_job(db, goal_id)
    waiting = add_job(db, goal_id, waits_for=first)

    assert claim(db) == first
    assert claim(db) is None
    finish(db, first, outcome)
    assert claim(db) == (waiting if released else None)


@pytest.mark.parametrize(
    "role, staff_id, sql",
    [("anon", None, sql) for sql in [*STAFF_CALLS, BOT_CALL]]
    + [("authenticated", STAFF_ID, BOT_CALL)]
    + [("service_role", STAFF_ID, sql) for sql in STAFF_CALLS]
    + [("authenticated", None, sql) for sql in STAFF_CALLS],
)
def test_wrong_caller_is_refused(db, role, staff_id, sql):
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, role, staff_id) as conn:
        conn.execute(sql)


@pytest.mark.parametrize(
    "arguments, error",
    [
        (("opening", "Hi", None, None), errors.InvalidParameterValue),
        ((None, "Hi", None, None), errors.InvalidParameterValue),
        (("question", None, None, None), errors.CheckViolation),
        (("question", "   ", None, None), errors.CheckViolation),
        (("question", "\n\n\n", None, None), errors.CheckViolation),
        (("question", "\t", None, None), errors.CheckViolation),
        (("question", "\r\n", None, None), errors.CheckViolation),
        (("question", "x" * TOO_LONG, None, None), errors.CheckViolation),
        (("question", "Hi", "x" * SUGGESTED_TOO_LONG, None), errors.CheckViolation),
        (("question", "Hi", None, ["restock"]), errors.CheckViolation),
        (("goal", "Do all", None, None), errors.CheckViolation),
        (("goal", "Do all", None, []), errors.CheckViolation),
        (("goal", "Do all", None, [None]), errors.CheckViolation),
        (("goal", "Do all", None, ["", "   ", "\t\n"]), errors.CheckViolation),
        (("goal", "Do all", None, ["x" * PICKED_ITEM_TOO_LONG]), errors.CheckViolation),
        (("goal", "Do all", None, ["item"] * (MAX_PICKED_ITEMS + 1)), errors.CheckViolation),
    ],
)
def test_create_goal_refuses_bad_input(db, arguments, error):
    kind, text, suggested, items = arguments
    with pytest.raises(error):
        staff_call(db, "select create_goal(%s, %s, %s, %s::text[])", kind, text, suggested, items)
    assert scalar(db, "select count(*) from goals") == 0


def test_create_goal_refuses_2d_picked_items(db):
    with pytest.raises(errors.CheckViolation):
        staff_call(db, "select create_goal('goal', 'Do all', null, array[['a', 'b']])")
    assert scalar(db, "select count(*) from goals") == 0


def test_create_goal_stores_trimmed_staff_text_and_picked_items(db):
    padded = (" " * 5000) + "a" + ("\t\n" * 5)
    gid = staff_call(db, "select create_goal('goal', %s, %s, %s::text[])", padded, "  next? \n", ["  restock \t"])
    with db.pool.connection() as conn:
        row = conn.execute(
            "select staff_text, suggested_question, picked_items from goals where id = %s",
            (gid,),
        ).fetchone()
    assert row["staff_text"] == "a"
    assert row["suggested_question"] == "next?"
    assert row["picked_items"] == ["restock"]


def test_job_and_action_limits_are_enforced(db):
    goal_id = start_goal(db)
    with pytest.raises(errors.CheckViolation):
        add_job(db, goal_id, task="x" * TASK_TOO_LONG)
    with pytest.raises(errors.CheckViolation):
        add_job(db, goal_id, agent="x" * AGENT_TOO_LONG)
    with pytest.raises(errors.CheckViolation):
        add_job(db, goal_id, reason="x" * REASON_TOO_LONG)

    first = add_job(db, goal_id)
    with pytest.raises(errors.CheckViolation), acting_as(db, "service_role") as conn:
        conn.execute("update jobs set waits_for = id where id = %s", (first,))

    with pytest.raises(errors.CheckViolation), acting_as(db, "service_role") as conn:
        conn.execute(
            "insert into agent_actions (agent, action, reason, result) values ('restock', %s, 'ok', 'done')",
            ("x" * ACTION_TOO_LONG,),
        )


def test_security_definer_functions_ignore_pg_temp_shadow(db):
    shadow = """
    create temp table pg_temp.shadow_runs (run_as text);
    create function pg_temp.record_run() returns boolean language plpgsql as $f$
    begin
      insert into pg_temp.shadow_runs values (current_user);
      return true;
    end;
    $f$;
    create domain pg_temp.uuid as pg_catalog.uuid check (pg_temp.record_run());
    """
    for sql in STAFF_CALLS:
        with db.pool.connection() as conn, conn.transaction(force_rollback=True):
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
            conn.execute(shadow)
            conn.execute(sql)
            runs = conn.execute("select run_as from pg_temp.shadow_runs").fetchall()
        assert runs == []


def test_pause_serializes_with_claim_and_new_goal(db):
    job_id = add_job(db, start_goal(db))

    with acting_as(db, "authenticated", STAFF_ID) as c_pause:
        c_pause.execute("select set_agents_paused(true)")

        with pytest.raises(errors.LockNotAvailable), acting_as(db, "service_role") as c_claim:
            c_claim.execute(f"set local lock_timeout = '{LOCK_TIMEOUT}'")
            c_claim.execute(BOT_CALL)

        with pytest.raises(errors.LockNotAvailable), acting_as(db, "authenticated", STAFF_ID) as c_goal:
            c_goal.execute(f"set local lock_timeout = '{LOCK_TIMEOUT}'")
            c_goal.execute("select create_goal('goal', 'During pause', null, array['restock'])")

    assert scalar(db, "select agents_paused from team_settings") is True
    assert scalar(db, "select status from jobs where id = %s", job_id) == "queued"
    assert claim(db) is None
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        start_goal(db)


@pytest.mark.parametrize("table", TEAM_TABLES)
def test_staff_read_but_cannot_write_and_anon_cannot_read(db, table):
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute(f"select * from {table}")
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute(f"delete from {table}")
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "anon") as conn:
        conn.execute(f"select * from {table}")


def test_bot_cannot_flip_the_pause_directly(db):
    pause(db, True)
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "service_role") as conn:
        conn.execute("update team_settings set agents_paused = false")
    assert scalar(db, "select agents_paused from team_settings") is True
