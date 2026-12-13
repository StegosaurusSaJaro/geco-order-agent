import threading
import time

import psycopg
import pytest

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
LOCK_WAIT_SECONDS = 10
BUYERS, STAFF = "buyers", "staff"


def as_role(db, role, sql, *params, staff_id=STAFF_ID):
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(f"set local role {role}")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
        return [tuple(row.values()) for row in conn.execute(sql, params).fetchall()]


def as_staff(db, sql, *params):
    return as_role(db, "authenticated", sql, *params)[0][0]


def add_entry(db, title, answer="Ask the team.", wordings="", audience=BUYERS, status="approved", days_left=30):
    return scalar(
        db,
        "insert into knowledge_entries (title, topic, answer, wordings, audience, source, status, check_again_on)"
        " values (%s, 'delivery', %s, %s, %s, 'test', %s, current_date + %s::int) returning id",
        title, answer, wordings, audience, status, days_left,
    )


def found(db, question):
    return [row[0] for row in as_role(db, "service_role", "select id from search_knowledge(%s)", question)]


def add_question(db, kind="policy", sku=None, fact=None, food_safety=False):
    conversation = db.conversation_id(scalar(db, "select id::text from customers limit 1"), 8001)
    return scalar(
        db,
        "insert into open_questions (conversation_id, question, kind, sku, fact, food_safety)"
        " values (%s, 'A question', %s, %s, %s, %s) returning id",
        conversation, kind, sku, fact, food_safety,
    )


def test_search_uses_wordings_and_typos(db):
    delivery = add_entry(db, "Which days do you deliver?", wordings="anong araw kayo nagde-deliver")
    returns = add_entry(db, "Can I return unopened items?", wordings="pwede ba isauli")
    assert found(db, "do you delivr on sunday")[0] == delivery
    assert found(db, "pwede po ba isauli") == [returns]
    assert found(db, "soy sauce") == []
    assert found(db, "po ba ang") == []


def test_search_returns_at_most_three(db):
    for _ in range(4):
        add_entry(db, "Delivery fee")
    assert len(found(db, "delivery fee")) == 3


def test_hidden_entries_never_reach_a_buyer(db):
    title = "Next day delivery cutoff"
    add_entry(db, title, audience=STAFF)
    add_entry(db, title, days_left=-1)
    add_entry(db, title, status="unconfirmed")
    add_entry(db, title, status="undone")
    old = add_entry(db, title)
    current = add_entry(db, title, days_left=0)
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", current, old)
    assert found(db, "delivery cutoff") == [current]


def test_confirm_and_undo_an_entry(db):
    old = add_entry(db, "Delivery fee")
    new = add_entry(db, "Delivery fee", status="unconfirmed")
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", new, old)
    assert found(db, "delivery fee") == []
    assert as_staff(db, "select confirm_answer(p_entry_id => %s)", new) == "confirmed"
    assert as_staff(db, "select confirm_answer(p_entry_id => %s)", new) == "handled"
    assert found(db, "delivery fee") == [new]
    assert scalar(db, "select approved_by::text from knowledge_entries where id = %s", new) == STAFF_ID
    assert as_staff(db, "select undo_save(p_entry_id => %s)", new) == "undone"
    assert as_staff(db, "select undo_save(p_entry_id => %s)", new) == "handled"
    assert found(db, "delivery fee") == [old]


def test_fact_answer_must_be_yes_or_no(db):
    question = add_question(db, "product_fact", "DRY-OAT-1L", "gluten_free", True)
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_staff(db, "select answer_question(%s, %s)", question, "maybe")
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_staff(db, "select answer_question(%s, %s)", question, "  ")
    assert scalar(db, "select count(*) from product_facts") == 0
    assert as_staff(db, "select answer_question(%s, %s)", question, " Yes ") == "answered"
    assert scalar(db, "select value from product_facts where confirmed_at is null") == "yes"


def test_policy_answer_is_recorded_only(db):
    question = add_question(db)
    assert as_staff(db, "select answer_question(%s, %s)", question, "Within 7 days.") == "answered"
    assert scalar(db, "select answer from open_questions where answered_by = %s", STAFF_ID) == "Within 7 days."
    assert scalar(db, "select count(*) from knowledge_entries") == 0


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_only_the_bot_searches(db, role):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(db, role, "select * from search_knowledge('delivery')")


@pytest.mark.parametrize("role", ["anon", "service_role"])
@pytest.mark.parametrize("call", ["answer_question(1, 'yes')", "confirm_answer(1)", "undo_save(1)"])
def test_only_staff_change_answers(db, role, call):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        as_role(db, role, f"select {call}")


@pytest.mark.parametrize("call", ["answer_question(1, 'yes')", "confirm_answer(1)", "undo_save(1)"])
def test_staff_functions_need_a_sign_in(db, call):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="sign-in required"):
        as_role(db, "authenticated", f"select {call}", staff_id="")


def test_two_staff_answer_at_once(db):
    question = add_question(db)
    results = []

    def answer(conn, text):
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
        results.append(conn.execute("select answer_question(%s, %s)", (question, text)).fetchone()[0])

    with psycopg.connect(db.pool.conninfo) as first, psycopg.connect(db.pool.conninfo) as second:
        answer(first, "First")
        late = threading.Thread(target=answer, args=(second, "Second"))
        late.start()
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while not scalar(db, "select cardinality(pg_blocking_pids(%s)) > 0", second.info.backend_pid):
            assert time.monotonic() < deadline, "second answer never waited for the first"
            time.sleep(0.05)
        first.commit()
        late.join(LOCK_WAIT_SECONDS)
        second.commit()

    assert results == ["answered", "handled"]
    assert scalar(db, "select answer from open_questions where id = %s", question) == "First"
