from datetime import datetime, timezone
from decimal import Decimal

import psycopg
import pytest

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
TEST_SKU = "DRY-OAT-1L"
START_AT = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
END_AT = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)


def _call_save_offer(conn, sku, discount_pct, starts_at, ends_at, min_completed_orders=0, staff_id=STAFF_ID):
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id or "",))
    row = conn.execute(
        "select save_offer(%s, %s, %s, %s, %s)",
        (sku, discount_pct, starts_at, ends_at, min_completed_orders),
    ).fetchone()
    return next(iter(row.values()))


def test_offer_below_floor_refused(db):
    with db.pool.connection() as conn:
        with pytest.raises(psycopg.errors.InvalidParameterValue, match="cost required"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("10.00"), START_AT, END_AT)

        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))

        for target_tier in (1, 2, 3):
            with conn.transaction():
                for tier_id in (1, 2, 3):
                    price = Decimal("15.00") if tier_id == target_tier else Decimal("20.00")
                    conn.execute(
                        "update tier_prices set unit_price = %s where tier_id = %s and sku = %s",
                        (price, tier_id, TEST_SKU),
                    )

            with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
                with conn.transaction():
                    _call_save_offer(conn, TEST_SKU, Decimal("30.07"), START_AT, END_AT)

            with conn.transaction():
                offer_id = _call_save_offer(conn, TEST_SKU, Decimal("30.00"), START_AT, END_AT, 2)
                assert offer_id is not None
                row = conn.execute(
                    "select sku, discount_pct, min_completed_orders, created_by::text from offers where id = %s",
                    (offer_id,),
                ).fetchone()
            assert row["sku"] == TEST_SKU
            assert row["discount_pct"] == Decimal("30.00")
            assert row["min_completed_orders"] == 2
            assert row["created_by"] == STAFF_ID


def test_selling_role_permissions(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))

        for table in ("events", "offers", "follow_ups"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with conn.transaction():
                    conn.execute("set local role anon")
                    conn.execute(f"select count(*) from {table}")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role anon")
                conn.execute(
                    "select save_offer(%s, %s, %s, %s, %s)",
                    (TEST_SKU, Decimal("10.00"), START_AT, END_AT, 0),
                )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("10.00"), START_AT, END_AT, 0, staff_id=None)

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role authenticated")
                conn.execute(
                    "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier) "
                    "values ('Fiesta', '2026-12-20', '2026-12-21', '2026-12-18', '2026-12-21', 1.25)"
                )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role authenticated")
                conn.execute(
                    "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, %s, %s, %s)",
                    (TEST_SKU, Decimal("5.00"), START_AT, END_AT),
                )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role authenticated")
                conn.execute(
                    "insert into follow_ups (customer_id, kind) values (%s, 'reminder')",
                    ("10000000-0000-4000-8000-000000000001",),
                )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role service_role")
                conn.execute(
                    "select save_offer(%s, %s, %s, %s, %s)",
                    (TEST_SKU, Decimal("10.00"), START_AT, END_AT, 0),
                )


def test_events_offers_follow_ups_and_order_lines(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "update products set cost = %s, min_stock = %s, pack_size = %s, supplier = %s, supplier_days = %s "
                "where sku = %s",
                (Decimal("10.00"), Decimal("4.00"), 12, "Oat Supply", 3, TEST_SKU),
            )
            offer_id = _call_save_offer(conn, TEST_SKU, Decimal("10.00"), START_AT, END_AT, 1)

        with conn.transaction():
            event_id = conn.execute(
                "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus) "
                "values ('Christmas', '2026-12-25', '2026-12-26', '2026-12-18', '2026-12-26', 1.50, %s) returning id",
                ([TEST_SKU],),
            ).fetchone()["id"]
            assert event_id is not None

            conn.execute(
                "update customers set follow_ups_stopped_at = now() where id = %s",
                ("10000000-0000-4000-8000-000000000001",),
            )
            follow_up_id = conn.execute(
                "insert into follow_ups (customer_id, offer_id, kind, claimed_at, sent_at) "
                "values (%s, %s, 'offer', now(), now()) returning id",
                ("10000000-0000-4000-8000-000000000001", offer_id),
            ).fetchone()["id"]
            assert follow_up_id is not None

            order_id = conn.execute(
                "insert into orders (customer_id, conversation_id, status, source, total) "
                "values ('10000000-0000-4000-8000-000000000001', '20000000-0000-4000-8000-000000000001', 'draft', 'text', 25.65) "
                "returning id"
            ).fetchone()["id"]
            conn.execute(
                "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total, offer_id) "
                "values (%s, 1, 1, %s, 1, 'CTN12', 25.65, 25.65, %s)",
                (order_id, TEST_SKU, offer_id),
            )

    assert scalar(db, "select count(*) from events") == 1
    assert scalar(db, "select count(*) from offers") == 1
    assert scalar(db, "select count(*) from follow_ups") == 1
    assert scalar(db, "select count(*) from order_lines where offer_id is not null") == 1
    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s", "10000000-0000-4000-8000-000000000001") is True


def test_offer_rounds_discount_pct_to_cents_before_checks(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("66.67"), TEST_SKU))
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("100.00"), TEST_SKU))

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("30.005"), START_AT, END_AT)

        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("23.00"), TEST_SKU))

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("54.369"), START_AT, END_AT)

        for pct in (Decimal("0.004"), Decimal("99.996")):
            with pytest.raises(psycopg.errors.InvalidParameterValue, match="invalid discount percent"):
                with conn.transaction():
                    _call_save_offer(conn, TEST_SKU, pct, START_AT, END_AT)

        with conn.transaction():
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("15.00"), TEST_SKU))
            offer_id = _call_save_offer(conn, TEST_SKU, Decimal("29.996"), START_AT, END_AT)
            saved_pct = conn.execute("select discount_pct from offers where id = %s", (offer_id,)).fetchone()["discount_pct"]
        assert saved_pct == Decimal("30.00")


def test_offer_rounds_price_to_nearest_cent_and_floor_up_to_cent(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("15.00"), TEST_SKU))
            offer_id = _call_save_offer(conn, TEST_SKU, Decimal("30.03"), START_AT, END_AT)
            assert offer_id is not None

        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.01"), TEST_SKU))
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("15.01"), TEST_SKU))

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("30.00"), START_AT, END_AT)

        with conn.transaction():
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("15.03"), TEST_SKU))
            offer_id = _call_save_offer(conn, TEST_SKU, Decimal("30.00"), START_AT, END_AT)
            assert offer_id is not None

        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("0.09"), TEST_SKU))
            conn.execute("update tier_prices set unit_price = %s where sku = %s", (Decimal("0.18"), TEST_SKU))

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("50.00"), START_AT, END_AT)


def test_offer_missing_tier_price_refused(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))
            conn.execute("delete from tier_prices where tier_id = 2 and sku = %s", (TEST_SKU,))

        with pytest.raises(psycopg.errors.InvalidParameterValue, match="below cost plus 5%"):
            with conn.transaction():
                _call_save_offer(conn, TEST_SKU, Decimal("10.00"), START_AT, END_AT)


def test_save_offer_ignores_pg_temp_shadowing(db):
    with db.pool.connection() as conn:
        with conn.transaction():
            conn.execute("update products set cost = %s where sku = %s", (Decimal("10.00"), TEST_SKU))

        with conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
            conn.execute(
                """
                create function pg_temp.escalate(u pg_catalog.uuid) returns boolean language plpgsql as $$
                begin
                  insert into public.offers (sku, discount_pct, starts_at, ends_at)
                  values ('DRY-OAT-1L', 99.00, '2026-12-15T00:00:00Z', '2026-12-22T00:00:00Z');
                  return true;
                end;
                $$;
                create domain pg_temp.uuid as pg_catalog.uuid check (pg_temp.escalate(value));
                """
            )
            offer_id = conn.execute(
                "select save_offer(%s, %s, %s, %s, %s)",
                (TEST_SKU, Decimal("10.00"), START_AT, END_AT, 0),
            ).fetchone()["save_offer"]
            assert offer_id is not None

        rows = conn.execute("select discount_pct from offers order by id").fetchall()
        assert [r["discount_pct"] for r in rows] == [Decimal("10.00")]


def test_offers_are_in_the_realtime_publication(db):
    assert scalar(
        db,
        "select count(*) from pg_publication_tables"
        " where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'offers'",
    ) == 1
