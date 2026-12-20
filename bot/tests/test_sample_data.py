import re
from datetime import date, datetime, timezone
from decimal import Decimal

from conftest import REPO, scalar
from geco_bot.team import calc, snapshot, store

SAMPLE_SQL = REPO / "supabase/capstone_sample.sql"
DEMO_ACCOUNT_1_ID = "10000000-0000-4000-8000-000000000101"
DEMO_ACCOUNT_2_ID = "10000000-0000-4000-8000-000000000102"
DEMO_TELEGRAM_USER_ID = 900000001
DEMO_LEARNED_WORD = "oatie milk"
OAT_MILK_SKU = "DRY-OAT-1L"
MIN_KNOWLEDGE_ENTRIES = 20
MAX_KNOWLEDGE_ENTRIES = 30
STAFF_ID = "00000000-0000-4000-8000-000000000001"
TEST_OFFER_START = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
TEST_OFFER_END = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
DEMO_DAY = date(2026, 12, 22)
NEW_EVENTS = {
    "New Year": (
        date(2026, 12, 31), date(2027, 1, 1), date(2026, 12, 30), date(2027, 1, 1), Decimal("1.30"),
        {"DRY-CRM-1L", "DRY-BTR-250", "DRG-CHOC-1K", "COF-ARB-1K", "PKG-CUP12-50"},
    ),
    "Chinese New Year": (
        date(2027, 2, 6), date(2027, 2, 7), date(2027, 1, 30), date(2027, 2, 7), Decimal("1.20"),
        {"COF-EAR-1K", "COF-CHA-1K", "DRG-SGR-5K", "DRG-BRS-5K", "PKG-BAG-50"},
    ),
    "Valentine's Day": (
        date(2027, 2, 14), date(2027, 2, 14), date(2027, 2, 8), date(2027, 2, 14), Decimal("1.30"),
        {"DRG-CHOC-1K", "DRY-CRM-1L", "SAU-CHO-2L", "PKG-CUP12-50", "PKG-BOX-50"},
    ),
    "Holy Week": (
        date(2027, 3, 25), date(2027, 3, 28), date(2027, 3, 22), date(2027, 3, 28), Decimal("0.70"),
        {"DRY-OAT-1L", "DRY-WHL-1L", "COF-ARB-1K", "PKG-CUP8-50", "PKG-CUP12-50", "PKG-LID-50"},
    ),
}
TRACKED_TABLES = (
    "products",
    "events",
    "offers",
    "product_facts",
    "knowledge_entries",
    "open_questions",
    "customers",
    "learned_aliases",
)


def _load_sample(db):
    sql = SAMPLE_SQL.read_text(encoding="utf-8")
    with db.pool.connection() as conn:
        conn.execute(sql)


def _table_counts(db):
    return {table: scalar(db, f"select count(*) from {table}") for table in TRACKED_TABLES}


def test_sample_sql_idempotent(db):
    _load_sample(db)
    first_counts = _table_counts(db)

    _load_sample(db)
    second_counts = _table_counts(db)

    assert second_counts == first_counts


def test_demo_account_switch_preserves_learned_word(db):
    _load_sample(db)

    with db.pool.connection() as conn:
        with conn.transaction():
            linked = conn.execute(
                "select customer_id::text from public.switch_demo_account(%s)",
                (DEMO_TELEGRAM_USER_ID,),
            ).fetchone()
    assert linked["customer_id"] == DEMO_ACCOUNT_1_ID
    assert db.customer_by_telegram_id(DEMO_TELEGRAM_USER_ID).id == DEMO_ACCOUNT_1_ID
    assert db.known_words(DEMO_ACCOUNT_1_ID)[DEMO_LEARNED_WORD] == OAT_MILK_SKU

    with db.pool.connection() as conn:
        with conn.transaction():
            switched = conn.execute(
                "select customer_id::text from public.switch_demo_account(%s)",
                (DEMO_TELEGRAM_USER_ID,),
            ).fetchone()
    assert switched["customer_id"] == DEMO_ACCOUNT_2_ID
    assert db.customer_by_telegram_id(DEMO_TELEGRAM_USER_ID).id == DEMO_ACCOUNT_2_ID
    assert db.known_words(DEMO_ACCOUNT_1_ID)[DEMO_LEARNED_WORD] == OAT_MILK_SKU
    assert DEMO_LEARNED_WORD not in db.known_words(DEMO_ACCOUNT_2_ID)

    with db.pool.connection() as conn:
        with conn.transaction():
            switched_back = conn.execute(
                "select customer_id::text from public.switch_demo_account(%s)",
                (DEMO_TELEGRAM_USER_ID,),
            ).fetchone()
    assert switched_back["customer_id"] == DEMO_ACCOUNT_1_ID
    assert db.customer_by_telegram_id(DEMO_TELEGRAM_USER_ID).id == DEMO_ACCOUNT_1_ID
    assert db.known_words(DEMO_ACCOUNT_1_ID)[DEMO_LEARNED_WORD] == OAT_MILK_SKU


def test_sample_data_demo_requirements(db):
    _load_sample(db)

    low_stock_count = scalar(
        db,
        "select count(*) from products where min_stock is not null and stock_qty < min_stock",
    )
    assert low_stock_count >= 1

    assert scalar(db, "select count(*) from events where name = 'Christmas'") == 1

    assert (
        scalar(
            db,
            "select value from product_facts where sku = %s and fact = 'gluten_free'",
            OAT_MILK_SKU,
        )
        == "unknown"
    )

    knowledge_count = scalar(db, "select count(*) from knowledge_entries") + scalar(
        db, "select count(*) from open_questions where conversation_id is null"
    )
    assert MIN_KNOWLEDGE_ENTRIES <= knowledge_count <= MAX_KNOWLEDGE_ENTRIES

    with db.pool.connection() as conn:
        offers = conn.execute("select sku, discount_pct from offers where active = true").fetchall()
        assert len(offers) >= 1
        allowed_offers = 0
        for offer in offers:
            with conn.transaction() as tx:
                conn.execute("set local role authenticated")
                conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
                offer_id = conn.execute(
                    "select save_offer(%s, %s, %s, %s, %s) as id",
                    (offer["sku"], offer["discount_pct"], TEST_OFFER_START, TEST_OFFER_END, 0),
                ).fetchone()["id"]
                assert offer_id is not None
                allowed_offers += 1
                tx.force_rollback = True
        assert allowed_offers >= 1


def test_rerun_preserves_staff_confirmed_product_fact(db):
    _load_sample(db)
    conversation_id = db.conversation_id(DEMO_ACCOUNT_1_ID, 8001)
    question_id = scalar(
        db,
        "insert into open_questions (conversation_id, question, kind, sku, fact, food_safety)"
        " values (%s, %s, 'product_fact', %s, 'gluten_free', true) returning id",
        conversation_id,
        "Is oat milk gluten free?",
        OAT_MILK_SKU,
    )

    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
            assert conn.execute("select answer_question(%s, %s) as res", (question_id, "no")).fetchone()["res"] == "answered"
            assert (
                conn.execute(
                    "select confirm_answer(p_sku => %s, p_fact => 'gluten_free', p_value => %s) as res",
                    (OAT_MILK_SKU, "no"),
                ).fetchone()["res"]
                == "confirmed"
            )

    _load_sample(db)

    with db.pool.connection() as conn:
        row = conn.execute(
            "select value, confirmed_at from product_facts where sku = %s and fact = 'gluten_free'",
            (OAT_MILK_SKU,),
        ).fetchone()
    assert row["value"] == "no"
    assert row["confirmed_at"] is not None


def test_rerun_does_not_revive_retired_offer(db):
    _load_sample(db)

    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update offers set active = false where sku = 'COF-ARB-1K' and active")
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
            offer_id = conn.execute(
                "select save_offer(%s, %s, %s, %s, %s) as id",
                ("COF-ARB-1K", Decimal("5.00"), TEST_OFFER_START, TEST_OFFER_END, 0),
            ).fetchone()["id"]
            assert offer_id is not None

    _load_sample(db)

    with db.pool.connection() as conn:
        active_offers = conn.execute(
            "select discount_pct from offers where sku = 'COF-ARB-1K' and active",
        ).fetchall()
    assert len(active_offers) == 1
    assert active_offers[0]["discount_pct"] == Decimal("5.00")


def test_rerun_preserves_buyer_taught_word(db):
    _load_sample(db)
    log_id = scalar(
        db,
        "insert into word_log (customer_id, word, question_kind, offered_skus)"
        " values (%s, %s, 'did_you_mean', %s) returning id",
        DEMO_ACCOUNT_1_ID,
        DEMO_LEARNED_WORD,
        [OAT_MILK_SKU, "DRY-SOY-1L"],
    )

    with db.pool.connection() as conn:
        with conn.transaction():
            assert (
                conn.execute("select teach_word(%s, %s) as res", (log_id, "DRY-SOY-1L")).fetchone()["res"]
                == "taught"
            )

    _load_sample(db)

    assert db.known_words(DEMO_ACCOUNT_1_ID)[DEMO_LEARNED_WORD] == "DRY-SOY-1L"
    assert scalar(db, "select chosen_sku from word_log where id = %s", log_id) == "DRY-SOY-1L"


def test_knowledge_entries_avoid_volatile_numbers_and_terms(db):
    _load_sample(db)
    pattern = re.compile(
        r"\$\s*\d|\d\s*\$|\b(?:usd|php|pesos?|dollars?)\s*\d|\d\s*(?:usd|php|pesos?|dollars?)\b|%|\b(?:expire|minutes|discount)\b",
        re.IGNORECASE,
    )

    with db.pool.connection() as conn:
        rows = conn.execute(
            "select title, answer from knowledge_entries"
            " union all select question, answer from open_questions where conversation_id is null"
        ).fetchall()

    offenders = [
        (row["title"], pattern.findall(row["answer"]))
        for row in rows
        if pattern.search(row["answer"])
    ]
    assert offenders == []


def _events_by_name(db):
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus from events"
        ).fetchall()
    return rows


def test_four_more_sample_events(db):
    _load_sample(db)
    _load_sample(db)

    rows = _events_by_name(db)
    for name, (starts, ends, rise_from, rise_to, multiplier, skus) in NEW_EVENTS.items():
        matches = [r for r in rows if r["name"] == name]
        assert len(matches) == 1, name
        row = matches[0]
        assert (row["starts_on"], row["ends_on"]) == (starts, ends)
        assert (row["sales_rise_from"], row["sales_rise_to"]) == (rise_from, rise_to)
        assert row["multiplier"] == multiplier
        assert set(row["affected_skus"]) == skus
        assert len(row["affected_skus"]) == len(skus)
    assert len([r for r in rows if r["name"] == "Christmas"]) == 1


def test_every_event_sku_is_an_active_product(db):
    _load_sample(db)

    rows = _events_by_name(db)
    assert len(rows) >= len(NEW_EVENTS) + 1
    with db.pool.connection() as conn:
        active = {r["sku"] for r in conn.execute("select sku from products where active").fetchall()}
    for row in rows:
        assert set(row["affected_skus"]) <= active, row["name"]


def test_restock_list_on_demo_day_ignores_new_events(db):
    _load_sample(db)

    products = store.load_products(db, DEMO_DAY)
    events = store.load_events(db)
    old_only = [e for e in events if e.name not in NEW_EVENTS]
    assert len(events) == len(old_only) + len(NEW_EVENTS)
    assert len(old_only) >= 1

    with_new = calc.order_suggestions(products, events, DEMO_DAY)
    without_new = calc.order_suggestions(products, old_only, DEMO_DAY)
    assert calc.period_window(DEMO_DAY) == (date(2026, 12, 23), date(2026, 12, 29))
    assert len(without_new) >= 1
    assert with_new == without_new


def test_team_snapshot_lists_all_five_events(db):
    _load_sample(db)

    snap = snapshot.build_snapshot(db, DEMO_DAY)
    section = re.search(r"^## Events\n(.*?)(?=\n\n## |\Z)", snap.text, re.S | re.M)
    assert section is not None
    lines = section.group(1).splitlines()
    assert len(lines) == 5
    for name in ("Christmas", *NEW_EVENTS):
        assert sum(1 for line in lines if line.startswith(f"{name} | dates ")) == 1, name
