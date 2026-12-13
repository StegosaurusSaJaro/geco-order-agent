import threading

import psycopg
import pytest
from psycopg import errors

from conftest import scalar

STAFF_ID = "40000000-0000-4000-8000-000000000001"
CUSTOMER_1 = "10000000-0000-4000-8000-000000000001"
CUSTOMER_2 = "10000000-0000-4000-8000-000000000002"
CONV_1 = "20000000-0000-4000-8000-000000000001"
SKU_OAT = "DRY-OAT-1L"
SKU_ARABICA = "COF-ARB-1K"


def _insert_word_log(
    db,
    customer_id: str,
    word: str,
    question_kind: str = "did_you_mean",
    offered_skus: list[str] | None = None,
    message_id: str | None = None,
    order_id: str | None = None,
    quantity: float | None = None,
) -> int:
    return scalar(
        db,
        """
        insert into word_log (message_id, customer_id, order_id, word, quantity, question_kind, offered_skus)
        values (%s, %s, %s, %s, %s, %s, %s)
        returning id
        """,
        message_id,
        customer_id,
        order_id,
        word,
        quantity,
        question_kind,
        offered_skus or [],
    )


def _teach(db, log_id: int, sku: str) -> str:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role service_role")
        row = conn.execute("select teach_word(%s, %s)", (log_id, sku)).fetchone()
    return next(iter(row.values()))


def _review(db, log_id: int, decision: str, sku: str | None = None) -> str:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
        row = conn.execute("select review_word(%s, %s, %s)", (log_id, decision, sku)).fetchone()
    return next(iter(row.values()))


def test_approved_word_is_shared(db):
    log_id = _insert_word_log(db, CUSTOMER_1, "  Oatly  ", offered_skus=[SKU_OAT])

    result = _review(db, log_id, "approve", SKU_OAT)
    assert result == "approved"

    with db.pool.connection() as conn:
        alias = conn.execute(
            "select word, sku, customer_id, source, approved_by::text from learned_aliases where lower(btrim(word)) = 'oatly'"
        ).fetchone()
        log_row = conn.execute(
            "select status, chosen_sku, reviewed_by::text, reviewed_at from word_log where id = %s",
            (log_id,),
        ).fetchone()

    assert alias is not None
    assert alias["word"] == "oatly"
    assert alias["sku"] == SKU_OAT
    assert alias["customer_id"] is None
    assert alias["source"] == "staff"
    assert alias["approved_by"] == STAFF_ID

    assert log_row["status"] == "approved"
    assert log_row["chosen_sku"] == SKU_OAT
    assert log_row["reviewed_by"] == STAFF_ID
    assert log_row["reviewed_at"] is not None


def test_two_accounts_share_or_conflict(db):
    log_1 = _insert_word_log(db, CUSTOMER_1, "oatly", offered_skus=[SKU_OAT])
    assert _teach(db, log_1, SKU_OAT) == "taught"

    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'oatly' and customer_id is null",
        )
        == 0
    )
    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'oatly' and customer_id = %s and sku = %s",
            CUSTOMER_1,
            SKU_OAT,
        )
        == 1
    )

    log_2 = _insert_word_log(db, CUSTOMER_2, "  OATLY  ", offered_skus=[SKU_OAT])
    assert _teach(db, log_2, SKU_OAT) == "shared"

    with db.pool.connection() as conn:
        shared = conn.execute(
            "select sku, source from learned_aliases where lower(btrim(word)) = 'oatly' and customer_id is null"
        ).fetchone()
    assert shared == {"sku": SKU_OAT, "source": "auto"}

    conflict_1 = _insert_word_log(db, CUSTOMER_1, "kape", offered_skus=[SKU_ARABICA, SKU_OAT])
    conflict_2 = _insert_word_log(db, CUSTOMER_2, "KAPE", offered_skus=[SKU_ARABICA, SKU_OAT])

    assert _teach(db, conflict_1, SKU_ARABICA) == "taught"
    assert _teach(db, conflict_2, SKU_OAT) == "conflict"

    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'kape' and customer_id is null",
        )
        == 0
    )
    assert scalar(db, "select status from word_log where id = %s", conflict_2) == "taught"

    assert _review(db, conflict_2, "approve", SKU_ARABICA) == "approved"
    assert (
        scalar(
            db,
            "select sku from learned_aliases where lower(btrim(word)) = 'kape' and customer_id is null",
        )
        == SKU_ARABICA
    )


def test_not_sold_and_general_word_cannot_be_taught_or_approved(db):
    not_sold_id = _insert_word_log(db, CUSTOMER_1, "matcha", question_kind="not_sold", offered_skus=[SKU_OAT])
    general_id = _insert_word_log(db, CUSTOMER_1, "milk", question_kind="general_word", offered_skus=[SKU_OAT])

    with pytest.raises(errors.InvalidParameterValue):
        _teach(db, not_sold_id, SKU_OAT)

    with pytest.raises(errors.InvalidParameterValue):
        _teach(db, general_id, SKU_OAT)

    with pytest.raises(errors.InvalidParameterValue):
        _review(db, not_sold_id, "approve", SKU_OAT)

    with pytest.raises(errors.InvalidParameterValue):
        _review(db, general_id, "approve", SKU_OAT)

    assert _review(db, not_sold_id, "dismiss") == "dismissed"
    assert _review(db, general_id, "dismiss") == "dismissed"
    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) in ('matcha', 'milk')",
        )
        == 0
    )


def test_role_permissions(db):
    log_id = _insert_word_log(db, CUSTOMER_1, "barista oat", offered_skus=[SKU_OAT])

    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("set local role anon")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select count(*) from learned_aliases")

        with conn.transaction():
            conn.execute("set local role anon")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select count(*) from word_log")

        with conn.transaction():
            conn.execute("set local role anon")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select teach_word(%s, %s)", (log_id, SKU_OAT))

        with conn.transaction():
            conn.execute("set local role anon")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select review_word(%s, %s, %s)", (log_id, "dismiss", None))

        with conn.transaction():
            conn.execute("set local role authenticated")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select teach_word(%s, %s)", (log_id, SKU_OAT))

        with conn.transaction():
            conn.execute("set local role authenticated")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(
                    "insert into learned_aliases (word, sku, source) values ('x', %s, 'staff')",
                    (SKU_OAT,),
                )

        with conn.transaction():
            conn.execute("set local role authenticated")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("update word_log set status = 'dismissed' where id = %s", (log_id,))

        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', '', true)")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select review_word(%s, %s, %s)", (log_id, "dismiss", None))

        with conn.transaction():
            conn.execute("set local role service_role")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select review_word(%s, %s, %s)", (log_id, "dismiss", None))


def test_concurrent_teach_word_no_duplicates_or_conflicts(db):
    same_1 = _insert_word_log(db, CUSTOMER_1, "soy", offered_skus=[SKU_OAT])
    same_2 = _insert_word_log(db, CUSTOMER_2, "  SOY ", offered_skus=[SKU_OAT])
    barrier = threading.Barrier(2)
    results: list[str] = []

    def run_teach(log_id: int, sku: str) -> None:
        with psycopg.connect(db.pool.conninfo) as conn, conn.transaction():
            conn.execute("set local role service_role")
            barrier.wait(timeout=5)
            val = conn.execute("select teach_word(%s, %s)", (log_id, sku)).fetchone()[0]
            results.append(val)

    t1 = threading.Thread(target=run_teach, args=(same_1, SKU_OAT))
    t2 = threading.Thread(target=run_teach, args=(same_2, SKU_OAT))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(results) == ["shared", "taught"]
    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'soy' and customer_id is null",
        )
        == 1
    )

    diff_1 = _insert_word_log(db, CUSTOMER_1, "beans", offered_skus=[SKU_ARABICA, SKU_OAT])
    diff_2 = _insert_word_log(db, CUSTOMER_2, "beans", offered_skus=[SKU_ARABICA, SKU_OAT])
    barrier_diff = threading.Barrier(2)
    diff_results: list[str] = []

    def run_diff(log_id: int, sku: str) -> None:
        with psycopg.connect(db.pool.conninfo) as conn, conn.transaction():
            conn.execute("set local role service_role")
            barrier_diff.wait(timeout=5)
            val = conn.execute("select teach_word(%s, %s)", (log_id, sku)).fetchone()[0]
            diff_results.append(val)

    t3 = threading.Thread(target=run_diff, args=(diff_1, SKU_ARABICA))
    t4 = threading.Thread(target=run_diff, args=(diff_2, SKU_OAT))
    t3.start()
    t4.start()
    t3.join(timeout=10)
    t4.join(timeout=10)

    assert sorted(diff_results) == ["conflict", "taught"]
    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'beans' and customer_id is null",
        )
        == 0
    )


def test_delete_message_and_order_preserves_word_log_and_source_word_nullable(db):
    assert scalar(db, "select count(*) from order_lines where source_word is null") > 0

    msg_id = str(
        scalar(
            db,
            "insert into messages (conversation_id, direction, author, kind, body) values (%s, 'in', 'customer', 'text', 'oat') returning id",
            CONV_1,
        )
    )
    order_id = str(
        scalar(
            db,
            "insert into orders (customer_id, conversation_id, status, source, total) values (%s, %s, 'draft', 'text', 0) returning id",
            CUSTOMER_1,
            CONV_1,
        )
    )
    log_id = _insert_word_log(
        db,
        CUSTOMER_1,
        "oat",
        offered_skus=[SKU_OAT],
        message_id=msg_id,
        order_id=order_id,
        quantity=3,
    )

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from messages where id = %s", (msg_id,))
        conn.execute("delete from orders where id = %s", (order_id,))

    with db.pool.connection() as conn:
        row = conn.execute(
            "select message_id, order_id, word from word_log where id = %s",
            (log_id,),
        ).fetchone()
    assert row == {"message_id": None, "order_id": None, "word": "oat"}
