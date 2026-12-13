from contextlib import contextmanager

import pytest
from psycopg import errors

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
TOO_LONG = 1001
TASK_TOO_LONG = 61
CLAIM_TIMEOUT = "2s"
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


def add_job(db, goal_id: int, waits_for: int | None = None, task: str = "draft_order") -> int:
    with acting_as(db, "service_role") as conn:
        return conn.execute(
            "insert into jobs (goal_id, agent, task, reason, waits_for)"
            " values (%s, 'restock', %s, 'Stock is low', %s) returning id",
            (goal_id, task, waits_for),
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
        (("opening", "Hi", None), errors.InvalidParameterValue),
        ((None, "Hi", None), errors.InvalidParameterValue),
        (("question", None, None), errors.CheckViolation),
        (("question", "   ", None), errors.CheckViolation),
        (("question", "x" * TOO_LONG, None), errors.CheckViolation),
        (("question", "Hi", ["restock"]), errors.CheckViolation),
        (("goal", "Do all", None), errors.CheckViolation),
        (("goal", "Do all", []), errors.CheckViolation),
    ],
)
def test_create_goal_refuses_bad_input(db, arguments, error):
    kind, text, items = arguments
    with pytest.raises(error):
        staff_call(db, "select create_goal(%s, %s, null, %s::text[])", kind, text, items)
    assert scalar(db, "select count(*) from goals") == 0


def test_over_long_task_is_refused(db):
    goal_id = start_goal(db)
    with pytest.raises(errors.CheckViolation):
        add_job(db, goal_id, task="x" * TASK_TOO_LONG)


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
