import threading
import time

import psycopg
import pytest

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
LOCK_WAIT_SECONDS = 10
BUYERS, STAFF = "buyers", "staff"
MANILA_TODAY = "(now() at time zone 'Asia/Manila')::date"
ZONES_AROUND_MANILA = ("Etc/GMT+12", "Pacific/Kiritimati")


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
        f" values (%s, 'delivery', %s, %s, %s, 'test', %s, {MANILA_TODAY} + %s::int) returning id",
        title, answer, wordings, audience, status, days_left,
    )


def found(db, question):
    return [row[0] for row in as_role(db, "service_role", "select id from search_knowledge(%s)", question)]


def replace_entry(db, old, new):
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", new, old)


def answer_fact(db, value):
    question = add_question(db, "product_fact", "DRY-OAT-1L", "contains_nuts", True)
    assert as_staff(db, "select answer_question(%s, %s)", question, value) == "answered"


def confirm_fact(db, seen):
    return as_staff(
        db, "select confirm_answer(p_sku => 'DRY-OAT-1L', p_fact => 'contains_nuts', p_value => %s)", seen,
    )


def saved_fact(db):
    with db.pool.connection() as conn:
        return tuple(conn.execute("select value, confirmed_by::text, confirmed_at from product_facts").fetchone().values())


def sign_in(conn):
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))


def wait_until_blocked(db, conn):
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while not scalar(db, "select cardinality(pg_blocking_pids(%s)) > 0", conn.info.backend_pid):
        assert time.monotonic() < deadline, "second connection never waited for the first"
        time.sleep(0.05)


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
    replace_entry(db, old, current)
    assert found(db, "delivery cutoff") == [current]


def test_confirm_and_undo_an_entry(db):
    old = add_entry(db, "Delivery fee")
    new = add_entry(db, "Delivery fee", status="unconfirmed")
    replace_entry(db, old, new)
    assert found(db, "delivery fee") == []
    assert as_staff(db, "select confirm_answer(p_entry_id => %s)", new) == "confirmed"
    assert as_staff(db, "select confirm_answer(p_entry_id => %s)", new) == "handled"
    assert found(db, "delivery fee") == [new]
    assert scalar(db, "select approved_by::text from knowledge_entries where id = %s", new) == STAFF_ID
    assert as_staff(db, "select undo_save(p_entry_id => %s)", new) == "undone"
    assert as_staff(db, "select undo_save(p_entry_id => %s)", new) == "handled"
    assert found(db, "delivery fee") == [old]


def test_undo_never_reaches_past_the_newest_entry(db):
    first, second, third = (add_entry(db, "Delivery cutoff") for _ in range(3))
    replace_entry(db, first, second)
    replace_entry(db, second, third)
    assert as_staff(db, "select undo_save(p_entry_id => %s)", second) == "handled"
    assert found(db, "delivery cutoff") == [third]
    assert as_staff(db, "select undo_save(p_entry_id => %s)", third) == "undone"
    assert found(db, "delivery cutoff") == [second]


@pytest.mark.parametrize("zone", ZONES_AROUND_MANILA)
def test_check_again_date_is_counted_in_manila(db, zone):
    add_entry(db, "Holiday hours", days_left=-1)
    last_day = add_entry(db, "Holiday hours", days_left=0)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("select set_config('timezone', %s, true)", (zone,))
        conn.execute("set local role service_role")
        rows = conn.execute("select id from search_knowledge('holiday hours')").fetchall()
    assert [row["id"] for row in rows] == [last_day]


def test_confirm_and_undo_a_fact(db):
    assert confirm_fact(db, "yes") == "handled"
    answer_fact(db, "yes")
    answer_fact(db, "no")
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        confirm_fact(db, "yes")
    assert as_staff(db, "select confirm_answer(p_sku => 'DRY-OAT-1L', p_fact => 'contains_nuts')") == "handled"
    assert saved_fact(db) == ("no", None, None)
    assert confirm_fact(db, "no") == "confirmed"
    assert confirm_fact(db, "no") == "handled"
    value, confirmed_by, confirmed_at = saved_fact(db)
    assert (value, confirmed_by) == ("no", STAFF_ID) and confirmed_at is not None
    assert as_staff(db, "select undo_save(p_sku => 'DRY-OAT-1L', p_fact => 'contains_nuts')") == "undone"
    assert saved_fact(db) == ("unknown", None, None)
    assert as_staff(db, "select undo_save(p_sku => 'DRY-OAT-1L', p_fact => 'contains_nuts')") == "handled"


def test_confirm_waits_for_a_changing_fact(db):
    answer_fact(db, "yes")
    question = add_question(db, "product_fact", "DRY-OAT-1L", "contains_nuts", True)
    outcome = []

    def confirm(conn):
        try:
            conn.execute("select confirm_answer(p_sku => 'DRY-OAT-1L', p_fact => 'contains_nuts', p_value => 'yes')")
            outcome.append("confirmed")
        except psycopg.errors.InvalidParameterValue:
            outcome.append("refused")

    with psycopg.connect(db.pool.conninfo) as first, psycopg.connect(db.pool.conninfo) as second:
        for conn in (first, second):
            sign_in(conn)
        first.execute("select answer_question(%s, 'no')", (question,))
        late = threading.Thread(target=confirm, args=(second,))
        late.start()
        wait_until_blocked(db, second)
        first.commit()
        late.join(LOCK_WAIT_SECONDS)

    assert outcome == ["refused"]
    assert saved_fact(db) == ("no", None, None)


@pytest.mark.parametrize("blank", ["", "  ", "\t\n", "\r\n"])
def test_blank_answer_leaves_the_question_open(db, blank):
    question = add_question(db)
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_staff(db, "select answer_question(%s, %s)", question, blank)
    assert as_staff(db, "select answer_question(%s, %s)", question, "\n Within 7 days.\t") == "answered"
    assert scalar(db, "select answer from open_questions where id = %s", question) == "Within 7 days."


def test_fact_answer_must_be_yes_or_no(db):
    question = add_question(db, "product_fact", "DRY-OAT-1L", "gluten_free", True)
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_staff(db, "select answer_question(%s, %s)", question, "maybe")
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
        sign_in(conn)
        results.append(conn.execute("select answer_question(%s, %s)", (question, text)).fetchone()[0])

    with psycopg.connect(db.pool.conninfo) as first, psycopg.connect(db.pool.conninfo) as second:
        answer(first, "First")
        late = threading.Thread(target=answer, args=(second, "Second"))
        late.start()
        wait_until_blocked(db, second)
        first.commit()
        late.join(LOCK_WAIT_SECONDS)
        second.commit()

    assert results == ["answered", "handled"]
    assert scalar(db, "select answer from open_questions where id = %s", question) == "First"


def test_staff_read_links_but_only_the_bot_writes_them(db):
    first, second = add_entry(db, "Delivery days"), add_entry(db, "Saturday delivery")
    as_role(db, "service_role", "insert into knowledge_links (from_id, to_id, kind) values (%s, %s, 'conflicts_with') returning from_id", second, first)
    assert as_role(db, "authenticated", "select to_id from knowledge_links where from_id = %s", second) == [(first,)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(db, "authenticated", "insert into knowledge_links (from_id, to_id, kind) values (%s, %s, 'conflicts_with')", first, second)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(db, "anon", "select * from knowledge_links")


def test_undo_removes_links_to_and_from_the_entry(db):
    kept, undone, other = add_entry(db, "Delivery days"), add_entry(db, "Saturday delivery"), add_entry(db, "Pickup")
    for from_id, to_id, kind in [(undone, kept, "conflicts_with"), (other, undone, "related_to"), (other, kept, "related_to")]:
        scalar(db, "insert into knowledge_links (from_id, to_id, kind) values (%s, %s, %s) returning from_id", from_id, to_id, kind)
    assert as_staff(db, "select undo_save(%s)", undone) == "undone"
    assert as_role(db, "service_role", "select from_id, to_id from knowledge_links") == [(other, kept)]


def test_staff_add_an_entry_for_the_curator(db):
    assert as_staff(db, "select add_staff_entry(%s, %s)", " How can I pay? ", " GCash or cash on delivery. ") == "added"
    row = as_role(
        db,
        "service_role",
        "select conversation_id, kind, question, answer, answered_by::text, answer_sent_at is not null, curated_at from open_questions",
    )
    assert row == [(None, "policy", "How can I pay?", "GCash or cash on delivery.", STAFF_ID, True, None)]


@pytest.mark.parametrize("question,answer", [("", "Yes."), ("How can I pay?", "  ")])
def test_staff_entry_needs_question_and_answer(db, question, answer):
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        as_staff(db, "select add_staff_entry(%s, %s)", question, answer)


QUESTION_LIMIT, ANSWER_LIMIT = 500, 4000
QUESTION_TOO_LONG = "The question can be at most 500 characters."
ANSWER_TOO_LONG = "The answer can be at most 4000 characters."


def staff_entry_count(db):
    return scalar(db, "select count(*) from open_questions where conversation_id is null")


def test_staff_entry_refuses_a_long_question(db):
    with pytest.raises(psycopg.errors.InvalidParameterValue, match=QUESTION_TOO_LONG):
        as_staff(db, "select add_staff_entry(%s, %s)", "q" * (QUESTION_LIMIT + 1), "Yes.")
    assert staff_entry_count(db) == 0


def test_staff_entry_refuses_a_long_answer(db):
    with pytest.raises(psycopg.errors.InvalidParameterValue, match=ANSWER_TOO_LONG):
        as_staff(db, "select add_staff_entry(%s, %s)", "How can I pay?", "a" * (ANSWER_LIMIT + 1))
    assert staff_entry_count(db) == 0


def test_staff_entry_accepts_the_exact_limits(db):
    assert as_staff(db, "select add_staff_entry(%s, %s)", "q" * QUESTION_LIMIT, "a" * ANSWER_LIMIT) == "added"
    assert staff_entry_count(db) == 1


def test_surrounding_spaces_do_not_count_toward_the_limits(db):
    assert as_staff(db, "select add_staff_entry(%s, %s)", f"  {'q' * QUESTION_LIMIT}  ", f"\n {'a' * ANSWER_LIMIT} \t") == "added"
    question = add_question(db)
    assert as_staff(db, "select answer_question(%s, %s)", question, f"  {'a' * ANSWER_LIMIT}  ") == "answered"


def test_long_answer_leaves_the_question_open(db):
    question = add_question(db)
    with pytest.raises(psycopg.errors.InvalidParameterValue, match=ANSWER_TOO_LONG):
        as_staff(db, "select answer_question(%s, %s)", question, "a" * (ANSWER_LIMIT + 1))
    assert scalar(db, "select answered_at is null from open_questions where id = %s", question) is True


def test_answer_of_exactly_the_limit_is_accepted(db):
    question = add_question(db)
    assert as_staff(db, "select answer_question(%s, %s)", question, "a" * ANSWER_LIMIT) == "answered"
    assert scalar(db, "select char_length(answer) from open_questions where id = %s", question) == ANSWER_LIMIT


def test_staff_entry_needs_sign_in_and_staff(db):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="sign-in required"):
        as_role(db, "authenticated", "select add_staff_entry('q', 'a')", staff_id="")
    for role in ("anon", "service_role"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
            as_role(db, role, "select add_staff_entry('q', 'a')")


def test_only_staff_entries_skip_a_conversation(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        scalar(db, "insert into open_questions (question, kind, food_safety) values ('q', 'policy', false) returning id")


def log_rows(db, entry_id):
    return as_role(db, "service_role", "select action, actor from knowledge_log where entry_id = %s order by id", entry_id)


def test_every_save_confirm_undo_and_replace_is_logged(db):
    curated = as_role(
        db,
        "service_role",
        "insert into knowledge_entries (title, topic, answer, audience, source, status, check_again_on)"
        " values ('Pickup', 'pickup', 'Pick up at the hub.', 'buyers', 'staff_answer:1', 'unconfirmed', '2027-12-31') returning id",
    )[0][0]
    older = add_entry(db, "Pickup hours")
    assert as_staff(db, "select confirm_answer(%s)", curated) == "confirmed"
    scalar(db, "update knowledge_entries set replaced_by = %s where id = %s returning id", curated, older)
    assert as_staff(db, "select undo_save(%s)", curated) == "undone"

    assert log_rows(db, curated) == [("save", "curator"), ("confirm", STAFF_ID), ("undo", STAFF_ID)]
    assert log_rows(db, older) == [("save", "system"), ("replace", "system"), ("replace", STAFF_ID)]
    details = as_role(db, "service_role", "select details from knowledge_log where entry_id = %s and action = 'replace' order by id", older)
    assert [row[0] for row in details] == [{"replaced_by": curated, "previous": None}, {"replaced_by": None, "previous": curated}]


def test_staff_read_the_log_but_cannot_write_it(db):
    entry = add_entry(db, "Delivery days")
    assert as_role(db, "authenticated", "select action from knowledge_log where entry_id = %s", entry) == [("save",)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(db, "authenticated", "insert into knowledge_log (entry_id, action, actor) values (%s, 'confirm', 'x')", entry)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(db, "anon", "select * from knowledge_log")
