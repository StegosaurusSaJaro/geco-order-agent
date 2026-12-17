from types import SimpleNamespace

import psycopg
import pytest

from conftest import scalar
from geco_bot import answers

STAFF_ID = "00000000-0000-4000-8000-000000000001"
MANILA_TODAY = "(now() at time zone 'Asia/Manila')::date"


def as_role(db, role, sql, *params, staff_id=STAFF_ID):
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(f"set local role {role}")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
        return [tuple(row.values()) for row in conn.execute(sql, params).fetchall()]


def as_staff(db, sql, *params):
    return as_role(db, "authenticated", sql, *params)[0][0]


def add_entry(db, title, answer="Ask the team.", status="approved", wordings=""):
    return scalar(
        db,
        "insert into knowledge_entries (title, topic, answer, wordings, audience, source, status, check_again_on)"
        f" values (%s, 'delivery', %s, %s, 'buyers', 'test', %s, {MANILA_TODAY} + 30) returning id",
        title,
        answer,
        wordings,
        status,
    )


def add_conflict(db, from_id, to_id):
    as_role(
        db,
        "service_role",
        "insert into knowledge_links (from_id, to_id, kind) values (%s, %s, 'conflicts_with') returning from_id",
        from_id,
        to_id,
    )


def entry_status(db, entry_id):
    return scalar(db, "select status from knowledge_entries where id = %s", entry_id)


def conflict_count(db):
    return scalar(db, "select count(*) from knowledge_links where kind = 'conflicts_with'")


def log_rows(db, entry_id):
    return as_role(
        db,
        "service_role",
        "select action, actor, details from knowledge_log where entry_id = %s order by id",
        entry_id,
    )


@pytest.mark.parametrize("keep_status", ["unconfirmed", "approved"])
def test_keep_this_one_confirms_kept_and_stops_other(db, keep_status):
    kept = add_entry(db, "Delivery days", answer="Tue to Sat", status=keep_status)
    other = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    older = add_entry(db, "Delivery days", answer="Weekdays", status="approved")
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", other, older)
    add_conflict(db, kept, other)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", kept, other) == "settled"

    assert entry_status(db, kept) == "approved"
    assert entry_status(db, other) == "undone"
    assert scalar(db, "select replaced_by from knowledge_entries where id = %s", older) == other
    assert conflict_count(db) == 0

    kept_logs = log_rows(db, kept)
    assert any(
        action == "confirm" and actor == STAFF_ID and details == {"settled_with": other, "mode": "keep"}
        for action, actor, details in kept_logs
    )
    other_logs = log_rows(db, other)
    assert any(
        action == "undo"
        and actor == STAFF_ID
        and isinstance(details, dict)
        and details.get("settled_with") == kept
        and details.get("mode") == "keep"
        for action, actor, details in other_logs
    )


def test_still_correct_confirms_kept_and_stops_other(db):
    kept = add_entry(db, "Delivery cutoff", answer="2pm for next day", status="approved")
    other = add_entry(db, "Saturday cutoff", answer="12pm on Saturday", status="unconfirmed")
    add_conflict(db, other, kept)

    assert as_staff(db, "select settle_answers(%s, %s, 'still_correct')", kept, other) == "settled"

    assert entry_status(db, kept) == "approved"
    assert entry_status(db, other) == "undone"
    assert conflict_count(db) == 0

    kept_logs = log_rows(db, kept)
    assert kept_logs[-1] == ("confirm", STAFF_ID, {"settled_with": other, "mode": "still_correct"})
    other_logs = log_rows(db, other)
    assert other_logs[-1] == (
        "undo",
        STAFF_ID,
        {"previous_status": "unconfirmed", "settled_with": kept, "mode": "still_correct"},
    )


@pytest.mark.parametrize("role", ["anon", "service_role"])
def test_non_staff_cannot_settle_answers(db, role):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        as_role(db, role, "select settle_answers(1, 2, 'keep')")


def test_signed_out_caller_cannot_settle_answers(db):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="sign-in required"):
        as_role(db, "authenticated", "select settle_answers(1, 2, 'keep')", staff_id="")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"p_keep_status": "unconfirmed"},
        {"p_other_status": "unconfirmed"},
        {"p_keep_answer": "Stale answer"},
        {"p_other_answer": "Stale other answer"},
    ],
)
def test_settle_refuses_stale_expected_values(db, kwargs):
    kept = add_entry(db, "Delivery days", answer="Tue to Sat", status="approved")
    other = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    add_conflict(db, kept, other)
    before_logs = scalar(db, "select count(*) from knowledge_log")

    col = next(iter(kwargs))
    with pytest.raises(psycopg.errors.InvalidParameterValue, match="changed since the page loaded"):
        as_staff(db, f"select settle_answers(%s, %s, 'keep', {col} => %s)", kept, other, kwargs[col])

    assert entry_status(db, kept) == "approved"
    assert entry_status(db, other) == "approved"
    assert conflict_count(db) == 1
    assert scalar(db, "select count(*) from knowledge_log") == before_logs


def test_settle_refuses_stopped_or_replaced_entry(db):
    kept = add_entry(db, "Delivery days", answer="Tue to Sat", status="approved")
    stopped = add_entry(db, "Delivery days", answer="Mon to Fri", status="undone")
    add_conflict(db, kept, stopped)
    before_logs = scalar(db, "select count(*) from knowledge_log")

    with pytest.raises(psycopg.errors.InvalidParameterValue, match="no longer active"):
        as_staff(db, "select settle_answers(%s, %s, 'keep')", kept, stopped)

    assert entry_status(db, kept) == "approved"
    assert entry_status(db, stopped) == "undone"
    assert conflict_count(db) == 1
    assert scalar(db, "select count(*) from knowledge_log") == before_logs

    active = add_entry(db, "Delivery days", answer="Wed to Sun", status="approved")
    replacement = add_entry(db, "Delivery days", answer="Thu to Sun", status="approved")
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", replacement, active)
    add_conflict(db, kept, active)

    with pytest.raises(psycopg.errors.InvalidParameterValue, match="changed since the page loaded"):
        as_staff(db, "select settle_answers(%s, %s, 'keep')", kept, active)

    assert conflict_count(db) == 2


@pytest.mark.parametrize("mode", ["keep", "still_correct"])
def test_settling_same_pair_twice_is_idempotent(db, mode):
    kept = add_entry(db, "Delivery days", answer="Tue to Sat", status="approved")
    other = add_entry(db, "Delivery days", answer="Mon to Fri", status="unconfirmed")
    add_conflict(db, kept, other)

    sql = (
        "select settle_answers(%s, %s, %s,"
        " p_keep_status => 'approved',"
        " p_other_status => 'unconfirmed',"
        " p_keep_answer => 'Tue to Sat',"
        " p_other_answer => 'Mon to Fri')"
    )
    assert as_staff(db, sql, kept, other, mode) == "settled"
    assert entry_status(db, kept) == "approved"
    assert entry_status(db, other) == "undone"
    logs_after_first = scalar(db, "select count(*) from knowledge_log")

    assert as_staff(db, sql, kept, other, mode) == "handled"
    assert entry_status(db, kept) == "approved"
    assert entry_status(db, other) == "undone"
    assert scalar(db, "select count(*) from knowledge_log") == logs_after_first


def test_bot_lookup_uses_kept_answer_and_skips_stopped_one(db, reader):
    kept = add_entry(db, "Delivery days", answer="Deliveries run Tuesday to Saturday.", status="unconfirmed")
    other = add_entry(db, "Delivery days", answer="Deliveries run Monday to Friday.", status="approved")
    add_conflict(db, kept, other)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", kept, other) == "settled"

    search_ids = [row[0] for row in as_role(db, "service_role", "select id from search_knowledge('delivery days')")]
    assert search_ids == [kept]

    assert db.approved_knowledge_entry(kept)["answer"] == "Deliveries run Tuesday to Saturday."
    assert db.approved_knowledge_entry(other) is None

    customer_id = scalar(db, "select id::text from customers limit 1")
    conversation_id = db.conversation_id(customer_id, 8002)

    kept_outcome = answers.resolve_answer(
        db,
        reader.catalog_by_sku,
        conversation_id,
        "What are your delivery days?",
        SimpleNamespace(answer_id=kept, intent="question"),
    )
    assert kept_outcome.text == "Deliveries run Tuesday to Saturday."

    other_outcome = answers.resolve_answer(
        db,
        reader.catalog_by_sku,
        conversation_id,
        "What are your delivery days?",
        SimpleNamespace(answer_id=other, intent="question"),
    )
    assert other_outcome.text == answers.UNKNOWN_REPLY


def test_undo_kept_after_settle_does_not_revive_older_replaced_by_other(db):
    kept = add_entry(db, "Delivery days", answer="Tue to Sat", status="unconfirmed")
    other = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    older = add_entry(db, "Delivery days", answer="Weekdays only", status="approved")
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", other, older)
    add_conflict(db, kept, other)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", kept, other) == "settled"
    assert scalar(db, "select replaced_by from knowledge_entries where id = %s", older) == other

    assert as_staff(db, "select undo_save(%s)", kept) == "undone"
    assert scalar(db, "select replaced_by from knowledge_entries where id = %s", older) == other
    assert as_role(db, "service_role", "select id from search_knowledge('delivery days')") == []
    assert db.approved_knowledge_entry(older) is None


def test_unconfirmed_with_two_conflicts_stays_unconfirmed_until_last_settled(db):
    old1 = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    old2 = add_entry(db, "Delivery days", answer="Mon to Sat", status="approved")
    new = add_entry(db, "Delivery days", answer="Tue to Sat", status="unconfirmed")
    add_conflict(db, new, old1)
    add_conflict(db, new, old2)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", new, old1) == "settled"
    assert entry_status(db, new) == "unconfirmed"
    assert entry_status(db, old1) == "undone"
    assert entry_status(db, old2) == "approved"
    assert conflict_count(db) == 1
    assert [r[0] for r in as_role(db, "service_role", "select id from search_knowledge('delivery days')")] == [old2]

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", new, old2) == "settled"
    assert entry_status(db, new) == "approved"
    assert entry_status(db, old2) == "undone"
    assert conflict_count(db) == 0
    assert [r[0] for r in as_role(db, "service_role", "select id from search_knowledge('delivery days')")] == [new]


def test_three_way_conflict_settled_in_two_steps_approves_final_answer(db):
    a = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    b = add_entry(db, "Delivery days", answer="Mon to Sat", status="approved")
    c = add_entry(db, "Delivery days", answer="Tue to Sat", status="unconfirmed")
    add_conflict(db, a, b)
    add_conflict(db, c, b)
    add_conflict(db, c, a)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", a, b) == "settled"
    assert entry_status(db, b) == "undone"
    assert conflict_count(db) == 1

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", c, a) == "settled"
    assert entry_status(db, a) == "undone"
    assert entry_status(db, c) == "approved"
    assert conflict_count(db) == 0
    assert [r[0] for r in as_role(db, "service_role", "select id from search_knowledge('delivery days')")] == [c]


def test_no_confirm_log_while_unconfirmed_after_partial_settle(db):
    old1 = add_entry(db, "Delivery days", answer="Mon to Fri", status="approved")
    old2 = add_entry(db, "Delivery days", answer="Mon to Sat", status="approved")
    new = add_entry(db, "Delivery days", answer="Tue to Sat", status="unconfirmed")
    add_conflict(db, new, old1)
    add_conflict(db, new, old2)

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", new, old1) == "settled"
    assert entry_status(db, new) == "unconfirmed"
    assert [row for row in log_rows(db, new) if row[0] == "confirm"] == []

    assert as_staff(db, "select settle_answers(%s, %s, 'keep')", new, old2) == "settled"
    assert entry_status(db, new) == "approved"
    assert [row for row in log_rows(db, new) if row[0] == "confirm"] == [
        ("confirm", STAFF_ID, {"settled_with": old2, "mode": "keep"})
    ]
