from datetime import date
from decimal import Decimal
import re

from conftest import REPO, scalar
from geco_bot.team import snapshot
from geco_bot.team.snapshot import MAX_SNAPSHOT_CHARS, build_snapshot, normalize_number

SAMPLE_SQL = REPO / "supabase/capstone_sample.sql"
ORDERS_SQL = REPO / "supabase/capstone_orders.sql"
AS_OF = date(2026, 12, 15)
LATER_AS_OF = date(2027, 7, 3)
DEMO_ACCOUNT_1_ID = "10000000-0000-4000-8000-000000000101"
DEMO_ACCOUNT_2_ID = "10000000-0000-4000-8000-000000000102"
SOLD_SQL_WINDOW = (
    "select coalesce(sum(ol.quantity), 0) as qty from order_lines ol"
    " join orders o on o.id = ol.order_id and o.version = ol.version"
    " where ol.sku = %s and o.status in ('confirmed', 'fulfilled')"
    " and coalesce(o.confirmed_at, o.created_at) >= (%s::date - %s) at time zone 'Asia/Manila'"
    " and coalesce(o.confirmed_at, o.created_at) < (%s::date + 1) at time zone 'Asia/Manila'"
)
FIXTURE_TELEGRAM_ID = 987654321
FIXTURE_PHONE = "+63917555019"
FIXTURE_CONTACT = "Zed Contactperson"
TEST_SKU_COUNT = 3
SMALL_LIMIT = 6000
DIRTY_NAME = "Bad|Name\nwith\x07control"


def _load(db):
    with db.pool.connection() as conn:
        conn.execute(SAMPLE_SQL.read_text(encoding="utf-8"))
        conn.execute(ORDERS_SQL.read_text(encoding="utf-8"))


def _rows(db, sql, *params):
    with db.pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def _section(text, title):
    match = re.search(rf"^## {title}\n(.*?)(?=\n\n## |\n\n[^#]|\Z)", text, re.S | re.M)
    assert match is not None
    return match.group(1).splitlines()


def _sold(db, sku, as_of, days):
    return Decimal(scalar(db, SOLD_SQL_WINDOW, sku, as_of, days - 1, as_of))


def _line_for(lines, marker):
    matches = [line for line in lines if marker in line]
    assert len(matches) == 1
    return matches[0]


def test_every_product_and_account_once(db):
    _load(db)
    snap = build_snapshot(db, AS_OF)

    product_lines = _section(snap.text, "Products")
    skus = [r["sku"] for r in _rows(db, "select sku from products")]
    assert len(product_lines) == len(skus)
    for sku in skus:
        assert sum(1 for line in product_lines if line.startswith(f"SKU {sku} |")) == 1
    account_lines = _section(snap.text, "Accounts")
    names = [r["name"] for r in _rows(db, "select name from customers")]
    assert len(account_lines) == len(names)
    for name in names:
        assert sum(1 for line in account_lines if line.startswith(f"{name} |")) == 1


def test_units_sold_match_sql(db):
    _load(db)
    snap = build_snapshot(db, AS_OF)
    product_lines = _section(snap.text, "Products")
    skus = [r["sku"] for r in _rows(db, "select ol.sku from order_lines ol group by ol.sku order by sum(ol.quantity) desc limit %s", TEST_SKU_COUNT)]

    assert len(skus) == TEST_SKU_COUNT
    for sku in skus:
        line = _line_for(product_lines, f"SKU {sku} |")
        for days in (30, 90):
            expected = _sold(db, sku, AS_OF, days)
            assert f"sold {days} days {normalize_number(str(expected))}" in line
    assert any(_sold(db, sku, AS_OF, 90) > 0 for sku in skus)


def test_account_totals_and_top_product_match_sql(db):
    _load(db)
    snap = build_snapshot(db, AS_OF)
    account_lines = _section(snap.text, "Accounts")

    for customer_id in (DEMO_ACCOUNT_1_ID, DEMO_ACCOUNT_2_ID):
        name = scalar(db, "select name from customers where id = %s", customer_id)
        line = _line_for(account_lines, f"{name} |")
        total = scalar(
            db,
            "select coalesce(sum(o.total), 0) from orders o where o.customer_id = %s and o.status in ('confirmed', 'fulfilled')"
            " and coalesce(o.confirmed_at, o.created_at) >= (%s::date - 89) at time zone 'Asia/Manila'"
            " and coalesce(o.confirmed_at, o.created_at) < (%s::date + 1) at time zone 'Asia/Manila'",
            customer_id,
            AS_OF,
            AS_OF,
        )
        top = _rows(
            db,
            "select p.name, sum(ol.quantity) as qty from order_lines ol join orders o on o.id = ol.order_id and o.version = ol.version"
            " join products p on p.sku = ol.sku where o.customer_id = %s and o.status in ('confirmed', 'fulfilled')"
            " and coalesce(o.confirmed_at, o.created_at) >= (%s::date - 89) at time zone 'Asia/Manila'"
            " and coalesce(o.confirmed_at, o.created_at) < (%s::date + 1) at time zone 'Asia/Manila'"
            " group by p.sku, p.name order by qty desc, p.sku",
            customer_id,
            AS_OF,
            AS_OF,
        )
        assert f"90 day total {normalize_number(str(total))}" in line
        assert total > 0
        assert f"top products 90 days {top[0]['name']} {normalize_number(str(top[0]['qty']))}" in line


def test_numbers_cover_text_and_match_forms(db):
    _load(db)
    snap = build_snapshot(db, AS_OF)

    for raw in re.findall(r"(?<![\d.])\d+(?:\.\d+)?", snap.text):
        assert normalize_number(raw) in snap.numbers
    assert normalize_number("12") == normalize_number("12.0") == normalize_number("12.00") == "12"
    assert snapshot.extract_numbers("12 and 12.0 and 12.00") == frozenset({"12"})
    assert normalize_number("100") == "100"
    assert normalize_number("0.00") == "0"


def test_no_buyer_contact_details(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "update customers set telegram_user_id = %s, phone = %s, contact_name = %s where id = %s",
            (FIXTURE_TELEGRAM_ID, FIXTURE_PHONE, FIXTURE_CONTACT, DEMO_ACCOUNT_1_ID),
        )
    snap = build_snapshot(db, AS_OF)

    assert str(FIXTURE_TELEGRAM_ID) not in snap.text
    assert FIXTURE_PHONE not in snap.text
    assert "917555019" not in snap.text
    assert FIXTURE_CONTACT not in snap.text
    assert "@" not in snap.text
    name = scalar(db, "select name from customers where id = %s", DEMO_ACCOUNT_1_ID)
    assert "Telegram linked yes" in _line_for(_section(snap.text, "Accounts"), f"{name} |")


def test_dirty_names_are_cleaned(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update customers set name = %s where id = %s", (DIRTY_NAME, DEMO_ACCOUNT_1_ID))
        conn.execute("update products set name = %s where sku = (select min(sku) from products)", (DIRTY_NAME,))
    snap = build_snapshot(db, AS_OF)

    assert "BadName with control" in snap.text
    assert "Bad|Name" not in snap.text
    assert "\x07" not in snap.text
    assert "badname with control" in snap.account_names
    assert "badname with control" in snap.product_names
    for line in snap.text.splitlines():
        assert line.count("|") == line.count(" | ")


def test_cut_drops_recent_orders_first(db, monkeypatch):
    _load(db)
    full = build_snapshot(db, AS_OF)
    assert "Cut to fit" not in full.text
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_CHARS", len(full.text) - 1)

    snap = build_snapshot(db, AS_OF)

    assert snap.text.splitlines()[-1].startswith("Cut to fit:")
    assert "recent orders" in snap.text.splitlines()[-1]
    assert "Accounts with" not in snap.text.splitlines()[-1]
    assert len(_section(snap.text, "Accounts")) == len(_section(full.text, "Accounts"))
    assert len(_section(snap.text, "Products")) == len(_section(full.text, "Products"))
    assert snap.skus == full.skus


def test_cut_then_trims_accounts_and_keeps_every_product(db, monkeypatch):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into customers (name, kind, tier_id) select 'Extra Account ' || g, 'cafe', 1 from generate_series(1, 60) g"
        )
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_CHARS", SMALL_LIMIT)
    full_products = len(_rows(db, "select sku from products"))

    snap = build_snapshot(db, AS_OF)

    lines = snap.text.splitlines()
    assert lines[-1].startswith("Cut to fit:")
    assert "recent orders" in lines[-1] and "Accounts" in lines[-1]
    assert len(_section(snap.text, "Products")) == full_products
    assert len(snap.skus) == full_products
    assert len(_section(snap.text, "Accounts")) == snapshot.KEPT_ACCOUNT_COUNT
    assert len(snap.account_names) == snapshot.KEPT_ACCOUNT_COUNT
    assert snapshot.extract_numbers(snap.text) == snap.numbers


def test_as_of_sets_the_windows(db):
    _load(db)
    sku = scalar(db, "select ol.sku from order_lines ol group by ol.sku order by sum(ol.quantity) desc limit 1")
    assert _sold(db, sku, AS_OF, 30) > 0

    later = build_snapshot(db, LATER_AS_OF)

    line = _line_for(_section(later.text, "Products"), f"SKU {sku} |")
    assert "sold 30 days 0 |" in line
    assert "sold 90 days 0 |" in line


def test_sample_snapshot_size(db):
    _load(db)
    snap = build_snapshot(db, AS_OF)

    print(f"snapshot length {len(snap.text)} of {MAX_SNAPSHOT_CHARS}")
    assert len(snap.text) < MAX_SNAPSHOT_CHARS
    assert "Cut to fit" not in snap.text
    assert [s for s in ("Products", "Accounts", "Offers", "Events", "Supplier orders", "Recent orders") if f"## {s}" not in snap.text] == []
    assert len(_section(snap.text, "Recent orders")) <= snapshot.RECENT_ORDER_COUNT
