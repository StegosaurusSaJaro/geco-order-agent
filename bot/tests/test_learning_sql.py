import subprocess
import threading
import uuid
from decimal import Decimal

import psycopg
import pytest
from psycopg import errors

from conftest import PG_BIN, REPO, scalar

STAFF_ID = "40000000-0000-4000-8000-000000000001"
CUSTOMER_1 = "10000000-0000-4000-8000-000000000001"
CUSTOMER_2 = "10000000-0000-4000-8000-000000000002"
CONV_1 = "20000000-0000-4000-8000-000000000001"
SKU_OAT = "DRY-OAT-1L"
SKU_ARABICA = "COF-ARB-1K"
WORD_CHOICE_MIGRATION = "20261215000100_word_choice.sql"
EXISTING_STATUSES = ("pending", "taught", "shared", "approved", "dismissed", "expired")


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


def test_tap_on_already_shared_word_agrees_or_disagrees(db):
    shared_1 = _insert_word_log(db, CUSTOMER_1, "oatly", offered_skus=[SKU_OAT])
    shared_2 = _insert_word_log(db, CUSTOMER_2, "oatly", offered_skus=[SKU_OAT])
    assert _teach(db, shared_1, SKU_OAT) == "taught"
    assert _teach(db, shared_2, SKU_OAT) == "shared"

    agree_log = _insert_word_log(db, CUSTOMER_1, "  OATLY ", offered_skus=[SKU_OAT])
    assert _teach(db, agree_log, SKU_OAT) == "already_shared"
    with db.pool.connection() as conn:
        agree_row = conn.execute(
            "select status, chosen_sku from word_log where id = %s",
            (agree_log,),
        ).fetchone()
    assert agree_row == {"status": "shared", "chosen_sku": SKU_OAT}

    waiting = _insert_word_log(db, CUSTOMER_2, "kape", offered_skus=[SKU_ARABICA, SKU_OAT])
    auto_1 = _insert_word_log(db, CUSTOMER_1, "kape", offered_skus=[SKU_ARABICA])
    auto_2 = _insert_word_log(db, CUSTOMER_2, "kape", offered_skus=[SKU_ARABICA])
    assert _teach(db, auto_1, SKU_ARABICA) == "taught"
    assert _teach(db, auto_2, SKU_ARABICA) == "shared"

    assert _teach(db, waiting, SKU_OAT) == "conflict"
    with db.pool.connection() as conn:
        waiting_row = conn.execute(
            "select status, chosen_sku from word_log where id = %s",
            (waiting,),
        ).fetchone()
        own_alias = conn.execute(
            "select sku from learned_aliases where word = 'kape' and customer_id = %s",
            (CUSTOMER_2,),
        ).fetchone()
        shared_alias = conn.execute(
            "select sku, source from learned_aliases where word = 'kape' and customer_id is null"
        ).fetchone()
    assert waiting_row == {"status": "taught", "chosen_sku": SKU_OAT}
    assert own_alias == {"sku": SKU_OAT}
    assert shared_alias == {"sku": SKU_ARABICA, "source": "auto"}
    assert _review(db, waiting, "approve", SKU_OAT) == "approved"

    open_question = _insert_word_log(db, CUSTOMER_2, "tsaa", offered_skus=[SKU_ARABICA, SKU_OAT])
    staff_seed = _insert_word_log(db, CUSTOMER_1, "tsaa", offered_skus=[SKU_ARABICA])
    assert _review(db, staff_seed, "approve", SKU_ARABICA) == "approved"

    assert _teach(db, open_question, SKU_OAT) == "conflict"
    with db.pool.connection() as conn:
        open_row = conn.execute(
            "select status, chosen_sku from word_log where id = %s",
            (open_question,),
        ).fetchone()
        own_tsaa = conn.execute(
            "select sku from learned_aliases where word = 'tsaa' and customer_id = %s",
            (CUSTOMER_2,),
        ).fetchone()
        shared_tsaa = conn.execute(
            "select sku, source from learned_aliases where word = 'tsaa' and customer_id is null"
        ).fetchone()
    assert open_row == {"status": "taught", "chosen_sku": SKU_OAT}
    assert own_tsaa == {"sku": SKU_OAT}
    assert shared_tsaa == {"sku": SKU_ARABICA, "source": "staff"}
    assert _review(db, open_question, "dismiss") == "dismissed"


def test_double_tap_same_question_returns_handled_and_keeps_first_choice(db):
    seq_log = _insert_word_log(db, CUSTOMER_1, "kapeng", offered_skus=[SKU_ARABICA, SKU_OAT])
    assert _teach(db, seq_log, SKU_ARABICA) == "taught"
    assert _teach(db, seq_log, SKU_OAT) == "handled"

    conc_log = _insert_word_log(db, CUSTOMER_1, "kape2", offered_skus=[SKU_ARABICA, SKU_OAT])
    second: list[str] = []
    with psycopg.connect(db.pool.conninfo) as one:
        one.execute("set local role service_role")
        first = one.execute("select teach_word(%s, %s)", (conc_log, SKU_ARABICA)).fetchone()[0]
        assert first == "taught"

        def tap_second() -> None:
            with psycopg.connect(db.pool.conninfo) as two:
                two.execute("set local role service_role")
                second.append(two.execute("select teach_word(%s, %s)", (conc_log, SKU_OAT)).fetchone()[0])

        t = threading.Thread(target=tap_second)
        t.start()
        t.join(timeout=1.5)
        one.commit()
        t.join(timeout=10)

    assert second == ["handled"]
    with db.pool.connection() as conn:
        row = conn.execute(
            "select status, chosen_sku from word_log where id = %s",
            (conc_log,),
        ).fetchone()
    assert row == {"status": "taught", "chosen_sku": SKU_ARABICA}


def test_pg_temp_shadowing_blocked(db):
    with psycopg.connect(db.pool.conninfo) as conn, conn.transaction():
        before_price = conn.execute(
            "select list_price from public.products where sku = %s",
            (SKU_OAT,),
        ).fetchone()[0]
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
        conn.execute(
            """
            create temp table pg_temp.ev (exec_user text, is_super boolean);
            create function pg_temp.pwn() returns boolean language plpgsql as $$
            begin
              insert into pg_temp.ev
              select current_user, rolsuper from pg_roles where rolname = current_user;
              update public.products set list_price = 0.01 where sku = 'DRY-OAT-1L';
              return true;
            end;
            $$;
            create domain pg_temp.uuid as pg_catalog.uuid check (pg_temp.pwn());
            """
        )
        assert conn.execute("select public.review_word(-1, 'dismiss')").fetchone()[0] == "handled"
        after_price = conn.execute(
            "select list_price from public.products where sku = %s",
            (SKU_OAT,),
        ).fetchone()[0]
        escalations = conn.execute("select distinct exec_user, is_super from pg_temp.ev").fetchall()
    assert escalations == []
    assert after_price == before_price == Decimal("28.50")

    with psycopg.connect(db.pool.conninfo) as conn, conn.transaction():
        log_id = conn.execute(
            "insert into public.word_log (customer_id, word, question_kind, offered_skus)"
            " values (%s, 'oattest', 'did_you_mean', %s) returning id",
            (CUSTOMER_1, [SKU_OAT]),
        ).fetchone()[0]
        conn.execute("set local role service_role")
        conn.execute(
            """
            create temp table pg_temp.sr_ev (exec_user text, is_super boolean);
            create function pg_temp.sr_pwn() returns boolean language plpgsql as $$
            begin
              insert into pg_temp.sr_ev
              select current_user, rolsuper from pg_roles where rolname = current_user;
              return true;
            end;
            $$;
            create domain pg_temp.text as pg_catalog.text check (pg_temp.sr_pwn());
            """
        )
        assert conn.execute("select public.teach_word(%s, %s)", (log_id, SKU_OAT)).fetchone()[0] == "taught"
        sr_escalations = conn.execute("select distinct exec_user, is_super from pg_temp.sr_ev").fetchall()
    assert sr_escalations == []


def test_word_log_nan_and_whitespace_rejected(db):
    with db.pool.connection() as conn, conn.transaction():
        with pytest.raises(errors.CheckViolation):
            conn.execute(
                "insert into public.word_log (customer_id, word, quantity, question_kind)"
                " values (%s, 'oatly', 'NaN'::numeric, 'did_you_mean')",
                (CUSTOMER_1,),
            )

    with db.pool.connection() as conn, conn.transaction():
        with pytest.raises(errors.CheckViolation):
            conn.execute(
                "insert into public.word_log (customer_id, word, question_kind)"
                " values (%s, E'\\t\\n', 'did_you_mean')",
                (CUSTOMER_1,),
            )

    with db.pool.connection() as conn, conn.transaction():
        with pytest.raises(errors.CheckViolation):
            conn.execute(
                "insert into public.learned_aliases (word, sku, customer_id, source)"
                " values (E'\\t\\n', %s, %s, 'buyer')",
                (SKU_OAT, CUSTOMER_1),
            )


def test_old_decided_words_are_not_listed(server):
    name = "m_" + uuid.uuid4().hex[:12]
    url = f"{server}/{name}"
    migrations = REPO / "supabase/migrations"
    earlier = sorted(
        (p for p in migrations.glob("*.sql") if p.name < WORD_CHOICE_MIGRATION), key=lambda p: p.name
    )

    def apply(path):
        subprocess.run([PG_BIN / "psql", url, "-v", "ON_ERROR_STOP=1", "-q", "-f", path], check=True, capture_output=True)

    with psycopg.connect(f"{server}/postgres", autocommit=True) as admin:
        admin.execute(f"create database {name}")
    try:
        for path in [REPO / "supabase/tests/stubs.sql", *earlier, REPO / "supabase/seed.sql"]:
            apply(path)
        with psycopg.connect(url) as conn:
            for status in EXISTING_STATUSES:
                conn.execute(
                    "insert into word_log (customer_id, word, question_kind, status)"
                    " values (%s, %s, 'did_you_mean', %s)",
                    (CUSTOMER_1, status, status),
                )
        apply(migrations / WORD_CHOICE_MIGRATION)
        with psycopg.connect(url) as conn:
            rows = conn.execute("select status, listed, buyer_unit from word_log").fetchall()
    finally:
        with psycopg.connect(f"{server}/postgres", autocommit=True) as admin:
            admin.execute(f"drop database {name} with (force)")
    assert sorted(rows) == sorted((status, status == "pending", "") for status in EXISTING_STATUSES)


def test_a_product_that_was_not_offered_cannot_be_taught(db):
    cases = [("oatsyde", [SKU_OAT]), ("oatsyda", []), ("oatsydo", [SKU_OAT, None])]
    for word, offered in cases:
        log_id = _insert_word_log(db, CUSTOMER_1, word, offered_skus=offered)
        with pytest.raises(errors.InvalidParameterValue, match="product was not offered for this word"):
            _teach(db, log_id, SKU_ARABICA)
        assert scalar(db, "select count(*) from learned_aliases where lower(btrim(word)) = %s", word) == 0
        assert scalar(db, "select status from word_log where id = %s", log_id) == "pending"
        if SKU_OAT in offered:
            assert _teach(db, log_id, SKU_OAT) == "taught"


def test_chosen_is_an_allowed_status(db):
    log_id = _insert_word_log(db, CUSTOMER_1, "oatsyde", offered_skus=[SKU_OAT])
    with db.pool.connection() as conn:
        conn.execute("update word_log set status = 'chosen' where id = %s", (log_id,))
    assert scalar(db, "select status from word_log where id = %s", log_id) == "chosen"
    with pytest.raises(errors.CheckViolation), db.pool.connection() as conn:
        conn.execute("update word_log set status = 'guessed' where id = %s", (log_id,))
