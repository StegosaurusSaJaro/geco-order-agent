import threading
from decimal import Decimal

import pytest
from conftest import scalar
from geco_bot import orders
from geco_bot.learning import NO_MATCH, resolve_output
from psycopg import errors

STAFF_ID = "40000000-0000-4000-8000-000000000001"
CUSTOMER_1 = "10000000-0000-4000-8000-000000000001"
CUSTOMER_2 = "10000000-0000-4000-8000-000000000002"
CUSTOMER_3 = "10000000-0000-4000-8000-000000000003"
SKU_OAT = "DRY-OAT-1L"
SKU_ALMOND = "DRY-ALM-1L"
SKU_SOY = "DRY-SOY-1L"
SKU_ARABICA = "COF-ARB-1K"
SKU_EGGS = "DRY-EGG-30"


def _line(sku: str, qty: int = 1, unit_code: str = "CTN12", unit_price: Decimal = Decimal("28.50")) -> dict:
    return {
        "sku": sku,
        "quantity": Decimal(qty),
        "unit_code": unit_code,
        "unit_price": unit_price,
        "line_total": unit_price * qty,
    }


def _insert_word_log(db, customer_id: str, word: str, offered_skus: list[str]) -> int:
    return scalar(
        db,
        "insert into word_log (customer_id, word, question_kind, offered_skus)"
        " values (%s, %s, 'did_you_mean', %s) returning id",
        customer_id,
        word,
        offered_skus,
    )


def _teach(db, customer_id: str, word: str, sku: str, offered_skus: list[str] | None = None) -> str:
    log_id = _insert_word_log(db, customer_id, word, offered_skus or [sku])
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role service_role")
        row = conn.execute("select teach_word(%s, %s)", (log_id, sku)).fetchone()
    return next(iter(row.values()))


def _review_approve(db, log_id: int, sku: str) -> str:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
        row = conn.execute("select review_word(%s, 'approve', %s)", (log_id, sku)).fetchone()
    return next(iter(row.values()))


def _swap_order(db, customer_id: str, chat_id: int, initial_lines: list[dict], new_lines: list[dict]) -> str:
    conv_id = db.conversation_id(customer_id, chat_id)
    order_id = db.create_draft(customer_id, conv_id, initial_lines, sum((l["line_total"] for l in initial_lines), Decimal(0)))
    draft = db.open_draft(customer_id, conv_id)
    token = orders.draft_token(draft["lines"])
    status = db.replace_draft_lines(
        order_id,
        customer_id,
        new_lines,
        sum((l["line_total"] for l in new_lines), Decimal(0)),
        token,
    )
    assert status == "updated"
    return order_id


def test_two_corrections_stop_the_word(db):
    assert _teach(db, CUSTOMER_1, "mylk", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "mylk", SKU_ALMOND, [SKU_OAT, SKU_ALMOND]) == "conflict"
    assert _teach(db, CUSTOMER_2, "mylk", SKU_OAT, [SKU_OAT, SKU_ALMOND]) == "shared"
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"

    _swap_order(db, CUSTOMER_1, -3001, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_1, -3002, [_line(SKU_OAT)], [_line(SKU_SOY)])

    assert "oatie" not in db.known_words(CUSTOMER_1)
    assert db.known_words(CUSTOMER_2)["oatie"] == SKU_OAT


def test_one_correction_keeps_the_word(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    _swap_order(db, CUSTOMER_1, -3003, [_line(SKU_OAT)], [_line(SKU_ALMOND)])

    assert db.known_words(CUSTOMER_1)["oatie"] == SKU_OAT
    assert scalar(db, "select count(*) from word_corrections where word = 'oatie' and customer_id = %s", CUSTOMER_1) == 1


def test_same_order_counts_once(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    conv_id = db.conversation_id(CUSTOMER_1, -3004)
    order_id = db.create_draft(CUSTOMER_1, conv_id, [_line(SKU_OAT)], Decimal("28.50"))

    for new_sku in (SKU_ALMOND, SKU_SOY, SKU_ARABICA):
        draft = db.open_draft(CUSTOMER_1, conv_id)
        token = orders.draft_token(draft["lines"])
        assert db.replace_draft_lines(order_id, CUSTOMER_1, [_line(new_sku)], Decimal("28.50"), token) == "updated"
        if new_sku != SKU_ARABICA:
            draft = db.open_draft(CUSTOMER_1, conv_id)
            token = orders.draft_token(draft["lines"])
            assert db.replace_draft_lines(order_id, CUSTOMER_1, [_line(SKU_OAT)], Decimal("28.50"), token) == "updated"

    assert scalar(db, "select count(*) from word_corrections where word = 'oatie' and customer_id = %s", CUSTOMER_1) == 1
    assert db.known_words(CUSTOMER_1)["oatie"] == SKU_OAT


def test_quantity_change_is_not_a_correction(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    _swap_order(
        db,
        CUSTOMER_1,
        -3005,
        [_line(SKU_OAT, qty=1, unit_code="CTN12")],
        [_line(SKU_OAT, qty=3, unit_code="BTL")],
    )
    assert scalar(db, "select count(*) from word_corrections") == 0


def test_remove_only_is_not_a_correction(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    _swap_order(
        db,
        CUSTOMER_1,
        -3006,
        [_line(SKU_OAT), _line(SKU_EGGS, unit_code="TRAY30", unit_price=Decimal("9.60"))],
        [_line(SKU_EGGS, unit_code="TRAY30", unit_price=Decimal("9.60"))],
    )
    assert scalar(db, "select count(*) from word_corrections") == 0


def test_add_only_is_not_a_correction(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    _swap_order(
        db,
        CUSTOMER_1,
        -3007,
        [_line(SKU_OAT)],
        [_line(SKU_OAT), _line(SKU_ALMOND)],
    )
    assert scalar(db, "select count(*) from word_corrections") == 0


def test_one_account_cannot_stop_shared_word(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"

    _swap_order(db, CUSTOMER_1, -3008, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_1, -3009, [_line(SKU_OAT)], [_line(SKU_SOY)])

    assert "oatie" not in db.known_words(CUSTOMER_1)
    assert db.known_words(CUSTOMER_3)["oatie"] == SKU_OAT
    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        is None
    )


def test_two_accounts_stop_shared_word(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"

    _swap_order(db, CUSTOMER_1, -3010, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_2, -3011, [_line(SKU_OAT)], [_line(SKU_SOY)])

    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        is not None
    )
    assert "oatie" not in db.known_words(CUSTOMER_3)


def test_teach_word_does_not_reshare_stopped_word(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"
    _swap_order(db, CUSTOMER_1, -3012, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_2, -3013, [_line(SKU_OAT)], [_line(SKU_SOY)])

    stopped_at = scalar(
        db,
        "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
    )
    assert stopped_at is not None

    log_3 = _insert_word_log(db, CUSTOMER_3, "oatie", [SKU_OAT])
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role service_role")
        r3 = next(iter(conn.execute("select teach_word(%s, %s)", (log_3, SKU_OAT)).fetchone().values()))
    log_4 = _insert_word_log(db, "10000000-0000-4000-8000-000000000004", "oatie", [SKU_OAT])
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role service_role")
        r4 = next(iter(conn.execute("select teach_word(%s, %s)", (log_4, SKU_OAT)).fetchone().values()))

    assert r3 == "taught"
    assert r4 == "taught"
    assert scalar(db, "select status from word_log where id = %s", log_3) == "taught"
    assert scalar(db, "select status from word_log where id = %s", log_4) == "taught"
    assert (
        scalar(
            db,
            "select sku from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id = %s",
            CUSTOMER_3,
        )
        == SKU_OAT
    )
    assert (
        scalar(
            db,
            "select sku from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id = %s",
            "10000000-0000-4000-8000-000000000004",
        )
        == SKU_OAT
    )

    assert (
        scalar(
            db,
            "select count(*) from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        == 1
    )
    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        == stopped_at
    )
    assert "oatie" not in db.known_words("10000000-0000-4000-8000-000000000005")


def test_staff_approve_clears_stop(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"
    _swap_order(db, CUSTOMER_1, -3014, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_1, -3019, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _swap_order(db, CUSTOMER_2, -3015, [_line(SKU_OAT)], [_line(SKU_SOY)])

    assert "oatie" not in db.known_words(CUSTOMER_3)
    old_taught_at = scalar(
        db,
        "select taught_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
    )

    approve_log = _insert_word_log(db, CUSTOMER_3, "oatie", [SKU_OAT])
    assert _review_approve(db, approve_log, SKU_OAT) == "approved"

    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        is None
    )
    assert (
        scalar(
            db,
            "select taught_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        > old_taught_at
    )
    assert db.known_words(CUSTOMER_3)["oatie"] == SKU_OAT

    re_log = _insert_word_log(db, CUSTOMER_1, "oatie", [SKU_OAT])
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role service_role")
        re_res = next(iter(conn.execute("select teach_word(%s, %s)", (re_log, SKU_OAT)).fetchone().values()))
    assert re_res == "taught"
    assert scalar(db, "select status from word_log where id = %s", re_log) == "taught"
    assert db.known_words(CUSTOMER_1)["oatie"] == SKU_OAT


def test_stopped_word_asked_again(db, reader, monkeypatch):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    _swap_order(db, CUSTOMER_1, -3016, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_1, -3017, [_line(SKU_OAT)], [_line(SKU_SOY)])

    known = db.known_words(CUSTOMER_1)
    assert "oatie" not in known

    output = reader.schema.model_validate(
        {
            "intent": "order",
            "po_number": None,
            "reply": "",
            "lines": [
                {
                    "raw_text": "1 oatie",
                    "sku": NO_MATCH,
                    "quantity": 1,
                    "unit": NO_MATCH,
                    "product_words": "oatie",
                    "customer_wants": "oatie",
                    "closest_product": SKU_ALMOND,
                    "difference": "",
                    "difference_kind": "same_words",
                    "question": "did_you_mean",
                    "buyer_unit": "none",
                    "suggestions": [SKU_ALMOND, SKU_OAT],
                }
            ],
        }
    )
    resolved = resolve_output(output, known_words=known, catalog_by_sku=reader.catalog_by_sku)
    assert resolved.lines[0].sku == NO_MATCH
    assert resolved.lines[0].question == "did_you_mean"

    assert _teach(db, CUSTOMER_1, "oatie", SKU_ALMOND, [SKU_ALMOND, SKU_OAT]) == "taught"
    assert db.known_words(CUSTOMER_1)["oatie"] == SKU_ALMOND


def test_correction_row_kept(db):
    assert _teach(db, CUSTOMER_1, "  Oatie  ", SKU_OAT) == "taught"
    order_id = _swap_order(db, CUSTOMER_1, -3018, [_line(SKU_OAT)], [_line(SKU_ALMOND), _line(SKU_SOY)])

    with db.pool.connection() as conn:
        row = conn.execute(
            "select word, removed_sku, added_sku, customer_id::text, order_id::text, created_at"
            " from word_corrections where word = 'oatie' and customer_id = %s and order_id = %s",
            (CUSTOMER_1, order_id),
        ).fetchone()

    assert row is not None
    assert row["word"] == "oatie"
    assert row["removed_sku"] == SKU_OAT
    assert row["added_sku"] == SKU_ALMOND
    assert row["customer_id"] == CUSTOMER_1
    assert row["order_id"] == order_id
    assert row["created_at"] is not None


def test_only_removed_products_words_charged(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_1, "almondie", SKU_ALMOND) == "taught"

    _swap_order(db, CUSTOMER_1, -3020, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _swap_order(db, CUSTOMER_1, -3021, [_line(SKU_OAT)], [_line(SKU_ARABICA)])

    assert scalar(db, "select count(*) from word_corrections where word = 'oatie' and customer_id = %s", CUSTOMER_1) == 2
    assert scalar(db, "select count(*) from word_corrections where word = 'almondie' and customer_id = %s", CUSTOMER_1) == 0
    known = db.known_words(CUSTOMER_1)
    assert "oatie" not in known
    assert known["almondie"] == SKU_ALMOND


def test_concurrent_edits_record_every_stop(db):
    errors = []
    for i in range(6):
        word = f"cw{i}"
        assert _teach(db, CUSTOMER_1, word, SKU_OAT) == "taught"
        assert _teach(db, CUSTOMER_2, word, SKU_OAT) == "shared"
        prep = []
        for cid, chat, new_sku in ((CUSTOMER_1, -3100 - i * 2, SKU_ALMOND), (CUSTOMER_2, -3101 - i * 2, SKU_SOY)):
            conv_id = db.conversation_id(cid, chat)
            oid = db.create_draft(cid, conv_id, [_line(SKU_OAT)], Decimal("28.50"))
            tok = orders.draft_token(db.open_draft(cid, conv_id)["lines"])
            prep.append((oid, cid, [_line(new_sku)], tok))
        barrier = threading.Barrier(2)

        def run(args):
            oid, cid, new_lines, tok = args
            barrier.wait()
            try:
                assert db.replace_draft_lines(oid, cid, new_lines, Decimal("28.50"), tok) == "updated"
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=run, args=(p,)) for p in prep]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert (
            scalar(
                db,
                "select stopped_at from learned_aliases where lower(btrim(word)) = %s and customer_id is null",
                word,
            )
            is not None
        )

    assert not errors
    assert scalar(db, "select count(*) from word_corrections where word like 'cw%%'") == 42


def test_other_sku_corrections_do_not_stop_shared(db):
    assert _teach(db, CUSTOMER_1, "w1", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "w1", SKU_OAT) == "shared"
    assert _teach(db, CUSTOMER_3, "w1", SKU_ALMOND, [SKU_OAT, SKU_ALMOND]) == "conflict"
    assert _teach(db, "10000000-0000-4000-8000-000000000004", "w1", SKU_ALMOND, [SKU_OAT, SKU_ALMOND]) == "conflict"

    _swap_order(db, CUSTOMER_3, -3022, [_line(SKU_ALMOND)], [_line(SKU_SOY)])
    _swap_order(db, "10000000-0000-4000-8000-000000000004", -3023, [_line(SKU_ALMOND)], [_line(SKU_SOY)])

    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'w1' and customer_id is null",
        )
        is None
    )
    assert db.known_words("10000000-0000-4000-8000-000000000005")["w1"] == SKU_OAT


def test_stopped_word_not_revived_by_auto_share(db):
    assert _teach(db, CUSTOMER_1, "w2", SKU_OAT) == "taught"
    _swap_order(db, CUSTOMER_1, -3024, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_1, -3025, [_line(SKU_OAT)], [_line(SKU_SOY)])
    assert "w2" not in db.known_words(CUSTOMER_1)

    assert _teach(db, CUSTOMER_2, "w2", SKU_OAT) == "taught"
    assert "w2" not in db.known_words(CUSTOMER_1)

    assert _teach(db, CUSTOMER_3, "w2", SKU_OAT) == "shared"
    assert "w2" not in db.known_words(CUSTOMER_1)


def test_personal_row_beats_shared(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"
    assert _teach(db, CUSTOMER_3, "oatie", SKU_ALMOND, [SKU_OAT, SKU_ALMOND]) == "conflict"

    _swap_order(db, CUSTOMER_3, -3026, [_line(SKU_ALMOND)], [_line(SKU_SOY)])

    assert (
        scalar(
            db,
            "select removed_sku from word_corrections where word = 'oatie' and customer_id = %s",
            CUSTOMER_3,
        )
        == SKU_ALMOND
    )
    assert db.known_words(CUSTOMER_3)["oatie"] == SKU_ALMOND


def test_old_corrections_do_not_count_after_reshare(db):
    assert _teach(db, CUSTOMER_1, "oatie", SKU_OAT) == "taught"
    assert _teach(db, CUSTOMER_2, "oatie", SKU_OAT) == "shared"
    _swap_order(db, CUSTOMER_1, -3027, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _swap_order(db, CUSTOMER_2, -3028, [_line(SKU_OAT)], [_line(SKU_SOY)])
    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        is not None
    )

    approve_log = _insert_word_log(db, CUSTOMER_3, "oatie", [SKU_OAT])
    assert _review_approve(db, approve_log, SKU_OAT) == "approved"

    _swap_order(db, CUSTOMER_3, -3029, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    assert (
        scalar(
            db,
            "select stopped_at from learned_aliases where lower(btrim(word)) = 'oatie' and customer_id is null",
        )
        is None
    )


CUSTOMER_4 = "10000000-0000-4000-8000-000000000004"


def _assert_word_accounts_matches(db, word: str) -> None:
    with db.pool.connection() as conn, conn.transaction():
        customer_ids = [
            r["id"]
            for r in conn.execute("select id::text as id from customers order by id").fetchall()
        ]
        conn.execute("set local role authenticated")
        rows = conn.execute(
            "select word, customer_id::text as customer_id, sku from public.word_accounts(%s)",
            ([word],),
        ).fetchall()
    from_sql = {r["customer_id"]: r["sku"] for r in rows}
    assert all(r["word"] == word for r in rows)
    for cid in customer_ids:
        assert from_sql.get(cid) == db.known_words(cid).get(word)


def test_word_accounts_matches_known_words(db):
    assert _teach(db, CUSTOMER_1, "d1", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "d1")
    _swap_order(db, CUSTOMER_1, -4001, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "d1")
    _swap_order(db, CUSTOMER_1, -4002, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "d1")

    assert _teach(db, CUSTOMER_1, "d2", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "d2")
    assert _teach(db, CUSTOMER_2, "d2", SKU_OAT) == "shared"
    _assert_word_accounts_matches(db, "d2")
    _swap_order(db, CUSTOMER_1, -4011, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "d2")
    _swap_order(db, CUSTOMER_1, -4012, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "d2")
    _swap_order(db, CUSTOMER_2, -4013, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "d2")
    _swap_order(db, CUSTOMER_2, -4014, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "d2")

    assert _teach(db, CUSTOMER_1, "d3", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "d3")
    assert _teach(db, CUSTOMER_2, "d3", SKU_OAT) == "shared"
    _assert_word_accounts_matches(db, "d3")
    _swap_order(db, CUSTOMER_1, -4021, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "d3")
    _swap_order(db, CUSTOMER_2, -4022, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "d3")

    assert _teach(db, CUSTOMER_1, "a1", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "a1")
    assert _teach(db, CUSTOMER_2, "a1", SKU_OAT) == "shared"
    _assert_word_accounts_matches(db, "a1")
    _swap_order(db, CUSTOMER_3, -4031, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "a1")
    _swap_order(db, CUSTOMER_3, -4032, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "a1")
    assert _review_approve(db, _insert_word_log(db, CUSTOMER_3, "a1", [SKU_OAT]), SKU_OAT) == "approved"
    _assert_word_accounts_matches(db, "a1")

    assert _teach(db, CUSTOMER_1, "a2", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "a2")
    assert _teach(db, CUSTOMER_2, "a2", SKU_OAT) == "shared"
    _assert_word_accounts_matches(db, "a2")
    _swap_order(db, CUSTOMER_1, -4041, [_line(SKU_OAT)], [_line(SKU_ALMOND)])
    _assert_word_accounts_matches(db, "a2")
    _swap_order(db, CUSTOMER_1, -4042, [_line(SKU_OAT)], [_line(SKU_SOY)])
    _assert_word_accounts_matches(db, "a2")
    assert _review_approve(db, _insert_word_log(db, CUSTOMER_4, "a2", [SKU_OAT]), SKU_OAT) == "approved"
    _assert_word_accounts_matches(db, "a2")
    assert _teach(db, CUSTOMER_1, "a2", SKU_OAT) == "taught"
    _assert_word_accounts_matches(db, "a2")


def test_word_accounts_grants(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("set local role anon")
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute("select * from public.word_accounts(array['oatie'])")

        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select * from public.word_accounts(array['oatie'])").fetchall()
