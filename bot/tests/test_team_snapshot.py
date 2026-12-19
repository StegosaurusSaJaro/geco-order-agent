from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
import itertools
import re
import uuid

from conftest import REPO, scalar
from geco_bot.team import answers, calc, snapshot, store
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
    " and coalesce(o.confirmed_at, o.created_at) >= ((%s::date - %s)::timestamp at time zone 'Asia/Manila')"
    " and coalesce(o.confirmed_at, o.created_at) < ((%s::date + 1)::timestamp at time zone 'Asia/Manila')"
)
DEMO_DAY = date(2026, 12, 22)
WRONG_CHANGE_START = 301
CHRISTMAS_SKUS = ("DRY-CRM-1L", "DRY-BTR-250", "DRG-CHOC-1K", "COF-ARB-1K", "SAU-CAR-750", "PKG-CUP12-50")
SOLD_SQL_MONTH = (
    "select coalesce(sum(ol.quantity), 0) as qty from order_lines ol"
    " join orders o on o.id = ol.order_id and o.version = ol.version"
    " where ol.sku = %s and o.status in ('confirmed', 'fulfilled')"
    " and (coalesce(o.confirmed_at, o.created_at) at time zone 'Asia/Manila')::date >= make_date(%s, %s, 1)"
    " and (coalesce(o.confirmed_at, o.created_at) at time zone 'Asia/Manila')::date < make_date(%s, %s, 1) + interval '1 month'"
)
FIXTURE_TELEGRAM_ID = 987654321
FIXTURE_PHONE = "+63917555019"
FIXTURE_CONTACT = "Zed Contactperson"
TEST_SKU_COUNT = 3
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


def _sold_month(db, sku, year, month):
    return Decimal(scalar(db, SOLD_SQL_MONTH, sku, year, month, year, month))


def _expected_change(last_year, last_month):
    if last_month == 0:
        return "change n/a"
    percent = ((last_year - last_month) / last_month * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return f"change {'-' if percent < 0 else '+'}{abs(percent)}%"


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
            " and coalesce(o.confirmed_at, o.created_at) >= ((%s::date - 89)::timestamp at time zone 'Asia/Manila')"
            " and coalesce(o.confirmed_at, o.created_at) < ((%s::date + 1)::timestamp at time zone 'Asia/Manila')",
            customer_id,
            AS_OF,
            AS_OF,
        )
        top = _rows(
            db,
            "select p.name, sum(ol.quantity) as qty from order_lines ol join orders o on o.id = ol.order_id and o.version = ol.version"
            " join products p on p.sku = ol.sku where o.customer_id = %s and o.status in ('confirmed', 'fulfilled')"
            " and coalesce(o.confirmed_at, o.created_at) >= ((%s::date - 89)::timestamp at time zone 'Asia/Manila')"
            " and coalesce(o.confirmed_at, o.created_at) < ((%s::date + 1)::timestamp at time zone 'Asia/Manila')"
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

    for match in re.finditer(r"\d+", snap.text):
        run = normalize_number(match.group())
        after = snap.text[match.end() : match.end() + 2]
        before = snap.text[max(match.start() - 2, 0) : match.start()]
        is_fraction = re.fullmatch(r"\d\.", before) is not None
        starts_decimal = re.fullmatch(r"\.\d", after) is not None
        assert is_fraction or run in snap.numbers or (starts_decimal and any(n.startswith(run + ".") for n in snap.numbers))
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

    assert snap.text.splitlines()[-1] == f"Cut to fit: {len(_section(full.text, 'Recent orders'))} recent orders."
    assert len(_section(snap.text, "Accounts")) == len(_section(full.text, "Accounts"))
    assert len(_section(snap.text, "Products")) == len(_section(full.text, "Products"))
    assert snap.skus == full.skus


def test_cut_then_trims_accounts_and_keeps_every_product(db, monkeypatch):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into customers (name, kind, tier_id) select 'Extra Account ' || g, 'cafe', 1 from generate_series(1, 60) g"
        )
    full = build_snapshot(db, AS_OF)
    recent_chars = sum(len(line) + 1 for line in _section(full.text, "Recent orders"))
    account_chars = sum(len(line) + 1 for line in _section(full.text, "Accounts"))
    limit = len(full.text) - recent_chars - account_chars // 2
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_CHARS", limit)
    full_products = len(_rows(db, "select sku from products"))

    snap = build_snapshot(db, AS_OF)

    lines = snap.text.splitlines()
    assert lines[-1].startswith("Cut to fit:")
    assert "recent orders" in lines[-1] and "Accounts" in lines[-1]
    assert len(_section(snap.text, "Products")) == full_products
    assert len(snap.skus) == full_products
    kept = len(_section(snap.text, "Accounts"))
    assert 0 < kept < len(_rows(db, "select id from customers"))
    assert len(snap.account_names) == kept
    assert len(snap.text) <= limit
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


def test_christmas_products_show_last_december_above_last_month_with_change(db):
    _load(db)
    snap = build_snapshot(db, DEMO_DAY)
    product_lines = _section(snap.text, "Products")

    for sku in CHRISTMAS_SKUS:
        line = _line_for(product_lines, f"SKU {sku} |")
        december = _sold_month(db, sku, 2025, 12)
        november = _sold_month(db, sku, 2026, 11)
        assert december > 0
        assert november > 0
        fields = line.split(" | ")
        index = fields.index(f"sold December 2025 {normalize_number(str(december))}")
        assert fields[index + 1] == f"sold November 2026 {normalize_number(str(november))}"
        assert fields[index + 2] == _expected_change(december, november)
        assert fields[index - 1].startswith("sold 90 days ")
        assert fields[index + 3].startswith("on the way ")


def test_other_products_show_their_own_december_and_november(db):
    _load(db)
    snap = build_snapshot(db, DEMO_DAY)
    others = [
        r["sku"]
        for r in _rows(db, "select ol.sku from order_lines ol group by ol.sku order by ol.sku")
        if r["sku"] not in CHRISTMAS_SKUS
    ]
    checked = 0

    for sku in others:
        december = _sold_month(db, sku, 2025, 12)
        november = _sold_month(db, sku, 2026, 11)
        line = _line_for(_section(snap.text, "Products"), f"SKU {sku} |")
        assert f"sold December 2025 {normalize_number(str(december))} | sold November 2026 {normalize_number(str(november))} | {_expected_change(december, november)} |" in line
        checked += december > 0
    assert checked > 0


def test_change_is_not_available_when_last_full_month_sold_nothing(db):
    _load(db)
    snap = build_snapshot(db, LATER_AS_OF)
    line = _line_for(_section(snap.text, "Products"), f"SKU {CHRISTMAS_SKUS[0]} |")

    assert f"sold July 2026 {normalize_number(str(_sold_month(db, CHRISTMAS_SKUS[0], 2026, 7)))} | sold June 2027 0 | change n/a |" in line
    assert "change +" not in line and "change -" not in line


def test_as_of_decides_which_months_show(db):
    _load(db)
    sku = CHRISTMAS_SKUS[0]

    july = _line_for(_section(build_snapshot(db, date(2026, 7, 10)).text, "Products"), f"SKU {sku} |")
    june = normalize_number(str(_sold_month(db, sku, 2026, 6)))
    assert june != "0"
    assert f"sold July 2025 0 | sold June 2026 {june} | change -100% |" in july

    january = _line_for(_section(build_snapshot(db, date(2027, 1, 5)).text, "Products"), f"SKU {sku} |")
    december = _sold_month(db, sku, 2026, 12)
    assert f"sold January 2026 0 | sold December 2026 {normalize_number(str(december))} |" in january


def test_snapshot_size_on_the_demo_day(db):
    _load(db)
    snap = build_snapshot(db, DEMO_DAY)

    print(f"snapshot length {len(snap.text)} of {MAX_SNAPSHOT_CHARS}")
    assert len(snap.text) < MAX_SNAPSHOT_CHARS
    assert "Cut to fit" not in snap.text


def test_reply_check_accepts_the_last_year_figures_and_refuses_an_invented_change(db):
    _load(db)
    snap = build_snapshot(db, DEMO_DAY)
    sku = CHRISTMAS_SKUS[3]
    line = _line_for(_section(snap.text, "Products"), f"SKU {sku} |")
    name = line.split(" | ")[1]
    december = normalize_number(str(_sold_month(db, sku, 2025, 12)))
    november = normalize_number(str(_sold_month(db, sku, 2026, 11)))
    change = next(f for f in line.split(" | ") if f.startswith("change "))
    wrong = next(str(n) for n in itertools.count(WRONG_CHANGE_START) if str(n) not in snap.numbers)

    good = f"{name} sold {december} in December 2025 and {november} in November 2026, a change of {change.removeprefix('change ')}."
    bad = good.replace(change.removeprefix("change "), f"+{wrong}%")

    assert answers.check_reply(good, snap) is None
    assert wrong in (answers.check_reply(bad, snap) or "")


MANILA = timezone(timedelta(hours=8))
SUPPLIER_NAME = "Direct Co"
FIRST_SKU = "DRY-OAT-1L"
SECOND_SKU = "DRY-WHL-1L"
THIRD_SKU = "DRY-ALM-1L"
FOURTH_SKU = "DRY-SOY-1L"
FIFTH_SKU = "DRY-CRM-1L"
SIXTH_SKU = "DRY-BTR-250"
SEVENTH_SKU = "DRY-EGG-30"
KAPE = "10000000-0000-4000-8000-000000000001"
BISTRO = "10000000-0000-4000-8000-000000000004"
CRESTVIEW = "10000000-0000-4000-8000-000000000008"
HEADINGS = ["Today", "Sales totals", "Products", "Accounts", "Offers", "Events", "Event stock check", "Supplier orders", "Recent orders"]


def at(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=MANILA)


def _clear_orders(db):
    with db.pool.connection() as conn:
        conn.execute("truncate orders, order_lines cascade")


def _conversation(conn, customer_id):
    found = conn.execute("select id from conversations where customer_id = %s limit 1", (customer_id,)).fetchone()
    if found:
        return found["id"]
    return conn.execute(
        "insert into conversations (customer_id, telegram_chat_id) values (%s, 1) returning id", (customer_id,)
    ).fetchone()["id"]


def _order(db, customer_id, status, when, total, lines=(), version=1, old_lines=(), created=None):
    order_id = uuid.uuid4()
    confirmed = when if status in ("confirmed", "fulfilled") else None
    with db.pool.connection() as conn:
        conversation_id = _conversation(conn, customer_id)
        conn.execute(
            "insert into orders (id, customer_id, conversation_id, status, source, version, currency, total, confirmed_at, created_at)"
            " values (%s, %s, %s, %s, 'text', %s, 'USD', %s, %s, %s)",
            (order_id, customer_id, conversation_id, status, version, Decimal(total), confirmed, created or when),
        )
        for line_version, group in ((1, old_lines), (version, lines)):
            for index, (sku, quantity) in enumerate(group, start=1):
                unit = conn.execute("select unit_code from products where sku = %s", (sku,)).fetchone()["unit_code"]
                conn.execute(
                    "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
                    " values (%s, %s, %s, %s, %s, %s, 1, 1)",
                    (order_id, line_version, index, sku, Decimal(quantity), unit),
                )
    return order_id


def _supplier_order(db, status, lines, supplier=SUPPLIER_NAME, decided=None):
    with db.pool.connection() as conn:
        goal_id = conn.execute("insert into goals (kind, staff_text) values ('question', 'Restock') returning id").fetchone()["id"]
        job_id = conn.execute(
            "insert into jobs (goal_id, agent, task, reason, status) values (%s, 'restock', 'draft_supplier_order', 'Low stock', 'completed') returning id",
            (goal_id,),
        ).fetchone()["id"]
        decided_by = uuid.uuid4() if status != "waiting" else None
        received = (decided, decided_by) if status == "received" else (None, None)
        order_id = conn.execute(
            "insert into supplier_orders (job_id, supplier, status, decided_at, decided_by, received_at, received_by)"
            " values (%s, %s, %s, %s, %s, %s, %s) returning id",
            (job_id, supplier, status, decided, decided_by, *received),
        ).fetchone()["id"]
        for sku, pack_size, drafted, approved in lines:
            conn.execute(
                "insert into supplier_order_lines (supplier_order_id, sku, pack_size, drafted_packs, approved_packs) values (%s, %s, %s, %s, %s)",
                (order_id, sku, pack_size, drafted, approved),
            )
    return order_id


def _product_line(snap, sku):
    return _line_for(_section(snap.text, "Products"), f"SKU {sku} |")


def test_sold_windows_edges_statuses_and_versions(db):
    _clear_orders(db)
    sold_30_and_90 = [
        (at(2026, 12, 15, 23, 59), "confirmed", 1),
        (at(2026, 11, 16, 0, 0), "confirmed", 4),
        (at(2026, 12, 10), "fulfilled", 256),
    ]
    sold_90_only = [(at(2026, 11, 15, 23, 59), "confirmed", 8), (at(2026, 9, 17, 0, 0), "confirmed", 16)]
    left_out = [
        (at(2026, 12, 16, 0, 0), "confirmed", 2),
        (at(2026, 9, 16, 23, 59), "confirmed", 32),
        (at(2026, 12, 10), "cancelled", 64),
        (at(2026, 12, 10), "draft", 128),
        (at(2026, 12, 10), "needs_review", 2048),
        (at(2026, 12, 10), "expired", 4096),
    ]
    for when, status, quantity in sold_30_and_90 + sold_90_only + left_out:
        _order(db, KAPE, status, when, 10, lines=[(FIRST_SKU, quantity)])
    _order(db, KAPE, "confirmed", at(2026, 12, 10), 10, lines=[(FIRST_SKU, 1024)], version=2, old_lines=[(FIRST_SKU, 512)])

    snap = build_snapshot(db, AS_OF)

    line = _product_line(snap, FIRST_SKU)
    assert " | sold 30 days 1285 | sold 90 days 1309 | " in line
    assert " | sold 30 days 0 | sold 90 days 0 | " in _product_line(snap, SECOND_SKU)


def test_tier_prices_and_unit_per_product(db):
    with db.pool.connection() as conn:
        conn.execute("update tier_prices set unit_price = 10.5 where tier_id = 1 and sku = %s", (FIRST_SKU,))
        conn.execute("update tier_prices set unit_price = 20.25 where tier_id = 2 and sku = %s", (FIRST_SKU,))
        conn.execute("update tier_prices set unit_price = 30 where tier_id = 3 and sku = %s", (FIRST_SKU,))
        conn.execute("delete from tier_prices where tier_id = 3 and sku = %s", (SECOND_SKU,))
        conn.execute("update tier_prices set unit_price = 7.75 where tier_id = 1 and sku = %s", (SECOND_SKU,))
    snap = build_snapshot(db, AS_OF)

    first = _product_line(snap, FIRST_SKU)
    assert " | unit Carton of 12 | " in first
    assert " | Café price 10.5 | Restaurant Group price 20.25 | Hotel Chain price 30 | " in first
    second = _product_line(snap, SECOND_SKU)
    assert " | Café price 7.75 | " in second
    assert " | Hotel Chain price not recorded | " in second


def test_stock_minimum_cost_and_inactive_flag(db):
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 7.5, min_stock = 3, cost = 4.25 where sku = %s", (FIRST_SKU,))
        conn.execute("update products set stock_qty = 9, min_stock = 2, cost = 1.5, active = false where sku = %s", (SECOND_SKU,))
    snap = build_snapshot(db, AS_OF)

    active = _product_line(snap, FIRST_SKU)
    assert " | stock 7.5 | minimum stock 3 | cost 4.25 | " in active
    assert "inactive" not in active
    inactive = _product_line(snap, SECOND_SKU)
    assert " | stock 9 | minimum stock 2 | cost 1.5 | " in inactive
    assert inactive.endswith(" | inactive")
    assert snap.skus >= {FIRST_SKU, SECOND_SKU}


def test_on_the_way_counts_approved_packs_of_sent_orders_only(db):
    for sku in (FIRST_SKU, SECOND_SKU):
        with db.pool.connection() as conn:
            conn.execute("update products set supplier = %s, supplier_days = 4 where sku = %s", (SUPPLIER_NAME, sku))
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (SECOND_SKU,))
    decided = at(2026, 12, 14)
    _supplier_order(db, "sent", [(FIRST_SKU, 12, 9, 2), (SECOND_SKU, 6, 5, 3)], decided=decided)
    _supplier_order(db, "sent", [(FIRST_SKU, 12, 7, None), (SECOND_SKU, 6, 8, None)], decided=decided)
    _supplier_order(db, "waiting", [(FIRST_SKU, 12, 6, 5), (SECOND_SKU, 6, 6, 4)])
    _supplier_order(db, "received", [(FIRST_SKU, 12, 4, 6), (SECOND_SKU, 6, 4, 6)], decided=decided)

    snap = build_snapshot(db, AS_OF)

    assert _product_line(snap, FIRST_SKU).endswith(" | on the way 24")
    assert _product_line(snap, SECOND_SKU).endswith(" | on the way 18 | inactive")
    assert _product_line(snap, THIRD_SKU).endswith(" | on the way 0")


def test_account_line_figures(db):
    _clear_orders(db)
    with db.pool.connection() as conn:
        conn.execute("update customers set follow_ups_stopped_at = now() where id = %s", (BISTRO,))
    skus = [FIRST_SKU, SECOND_SKU, THIRD_SKU, FOURTH_SKU, FIFTH_SKU, SIXTH_SKU]
    quantities = [10, 7, 7, 4, 2, 1]
    _order(db, BISTRO, "confirmed", at(2026, 12, 15, 23, 59), 100, lines=list(zip(skus, quantities)))
    _order(db, BISTRO, "fulfilled", at(2026, 9, 17, 0, 0), 5, lines=[(SEVENTH_SKU, 1)])
    _order(db, BISTRO, "cancelled", at(2026, 12, 10), 1000, lines=[(SIXTH_SKU, 50)])
    _order(db, BISTRO, "draft", at(2026, 12, 11), 2000, lines=[(SIXTH_SKU, 60)])
    _order(db, BISTRO, "confirmed", at(2026, 12, 16, 0, 0), 10000, lines=[(SIXTH_SKU, 70)])
    _order(db, BISTRO, "confirmed", at(2026, 9, 16, 23, 59), 20, lines=[(SIXTH_SKU, 80)])
    _order(db, CRESTVIEW, "confirmed", at(2026, 6, 1), 40, lines=[(SIXTH_SKU, 1)])
    names = {sku: scalar(db, "select name from products where sku = %s", sku) for sku in skus}

    snap = build_snapshot(db, AS_OF)

    lines = _section(snap.text, "Accounts")
    top = f"{names[FIRST_SKU]} 10, {names[THIRD_SKU]} 7, {names[SECOND_SKU]} 7, {names[FOURTH_SKU]} 4, {names[FIFTH_SKU]} 2"
    assert _line_for(lines, "Bistro Verde Group |") == (
        f"Bistro Verde Group | tier Restaurant Group | Telegram linked yes | last order 2026-12-15 | 90 day total 105 | top products 90 days {top} | follow-ups paused"
    )
    assert _line_for(lines, "Crestview Grand Hotels |") == (
        "Crestview Grand Hotels | tier Hotel Chain | Telegram linked yes | last order 2026-06-01 | 90 day total 0 | top products 90 days none | follow-ups on"
    )
    assert _line_for(lines, "Kapé Corner |") == (
        "Kapé Corner | tier Café | Telegram linked no | last order not recorded | 90 day total 0 | top products 90 days none | follow-ups on"
    )


def test_recent_orders_newest_first_without_drafts_and_after_as_of(db):
    _clear_orders(db)
    statuses = itertools.cycle(["confirmed", "needs_review", "cancelled"])
    owners = itertools.cycle([("Kapé Corner", KAPE), ("Bistro Verde Group", BISTRO)])
    expected = []
    for index in range(1, 23):
        status = next(statuses)
        name, customer_id = next(owners)
        when = at(2026, 11, 20) + timedelta(days=index)
        _order(db, customer_id, status, when, 100 + index)
        expected.append(f"{name} | status {status} | total {100 + index} USD | date {when.date()}")
    confirmed_late = at(2026, 12, 14)
    _order(db, KAPE, "confirmed", confirmed_late, 777, created=at(2026, 12, 12))
    expected.append(f"Kapé Corner | status confirmed | total 777 USD | date {confirmed_late.date()}")
    _order(db, KAPE, "draft", at(2026, 12, 14), 999)
    _order(db, KAPE, "confirmed", at(2026, 12, 16, 0, 0), 998)

    snap = build_snapshot(db, AS_OF)

    assert _section(snap.text, "Recent orders") == list(reversed(expected))[: snapshot.RECENT_ORDER_COUNT]
    assert len(_section(snap.text, "Recent orders")) == 20
    earlier = build_snapshot(db, date(2026, 12, 1))
    assert all(line.split(" | date ")[1] <= "2026-12-01" for line in _section(earlier.text, "Recent orders"))
    assert len(_section(earlier.text, "Recent orders")) == 11


def test_offers_show_current_and_future_only(db):
    first_name = scalar(db, "select name from products where sku = %s", FIRST_SKU)
    second_name = scalar(db, "select name from products where sku = %s", SECOND_SKU)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders, active) values"
            " (%s, 5, %s, %s, 0, true),"
            " (%s, 12.5, %s, %s, 3, false),"
            " (%s, 8, %s, %s, 1, true)",
            (
                THIRD_SKU, at(2026, 12, 1, 0), at(2026, 12, 14, 23, 59),
                FIRST_SKU, at(2026, 12, 20, 0), at(2027, 1, 5, 9),
                SECOND_SKU, at(2026, 12, 10, 0), at(2026, 12, 15, 23, 0),
            ),
        )

    snap = build_snapshot(db, AS_OF)

    assert _section(snap.text, "Offers") == [
        f"{second_name} (SKU {SECOND_SKU}) | discount 8% | tiers Café, Restaurant Group, Hotel Chain | valid 2026-12-10 to 2026-12-15 | minimum completed orders 1 | active",
        f"{first_name} (SKU {FIRST_SKU}) | discount 12.5% | tiers Café, Restaurant Group, Hotel Chain | valid 2026-12-20 to 2027-01-05 | minimum completed orders 3 | inactive",
    ]


def test_events_lines(db):
    first_name = scalar(db, "select name from products where sku = %s", FIRST_SKU)
    second_name = scalar(db, "select name from products where sku = %s", SECOND_SKU)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus) values"
            " ('Holiday Rush', '2026-12-24', '2026-12-26', '2026-12-10', '2026-12-23', 1.75, %s),"
            " ('Slow Week', '2027-01-04', '2027-01-08', '2027-01-01', '2027-01-03', 0.5, '{}')",
            ([FIRST_SKU, SECOND_SKU],),
        )

    snap = build_snapshot(db, AS_OF)

    assert _section(snap.text, "Events") == [
        f"Holiday Rush | dates 2026-12-24 to 2026-12-26 | products {first_name}, {second_name} | sales rise x1.75 from 2026-12-10 to 2026-12-23",
        "Slow Week | dates 2027-01-04 to 2027-01-08 | products none | sales rise x0.5 from 2027-01-01 to 2027-01-03",
    ]


def test_supplier_orders_open_only_with_units_and_longest_lead_time(db):
    first_name = scalar(db, "select name from products where sku = %s", FIRST_SKU)
    second_name = scalar(db, "select name from products where sku = %s", SECOND_SKU)
    third_name = scalar(db, "select name from products where sku = %s", THIRD_SKU)
    with db.pool.connection() as conn:
        conn.execute("update products set supplier_days = 5 where sku = %s", (FIRST_SKU,))
        conn.execute("update products set supplier_days = 9 where sku = %s", (SECOND_SKU,))
    decided = datetime(2026, 12, 14, 7, 30, tzinfo=MANILA)
    _supplier_order(db, "sent", [(FIRST_SKU, 6, 2, 3), (SECOND_SKU, 10, 2, None)], decided=decided)
    _supplier_order(db, "waiting", [(THIRD_SKU, 4, 5, None)])
    _supplier_order(db, "sent", [(THIRD_SKU, 4, 5, 2)], decided=decided)
    _supplier_order(db, "rejected", [(FIRST_SKU, 6, 2, None)], decided=decided)
    _supplier_order(db, "received", [(FIRST_SKU, 6, 2, 2)], decided=decided)

    snap = build_snapshot(db, AS_OF)

    assert _section(snap.text, "Supplier orders") == [
        f"supplier {SUPPLIER_NAME} | status sent | products {first_name} 18, {second_name} 20 | expected about 2026-12-23 (from supplier lead time)",
        f"supplier {SUPPLIER_NAME} | status waiting | products {third_name} 20 | expected date not known",
        f"supplier {SUPPLIER_NAME} | status sent | products {third_name} 8 | expected date not known",
    ]


def test_cut_keeps_the_highest_totals_and_as_many_as_fit(db, monkeypatch):
    _clear_orders(db)
    with db.pool.connection() as conn:
        conn.execute("insert into customers (name, kind, tier_id) select 'Extra Account ' || g, 'cafe', 1 from generate_series(1, 60) g")
    ids = {row["name"]: row["id"] for row in _rows(db, "select id, name from customers")}
    for step in range(1, 31):
        _order(db, ids[f"Extra Account {step * 2}"], "confirmed", at(2026, 12, 1), 10 * step, lines=[(FIRST_SKU, 1)])
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_CHARS", 10**9)
    full = build_snapshot(db, AS_OF)
    recent_text = "\n".join(_section(full.text, "Recent orders"))
    account_lines = _section(full.text, "Accounts")
    limit = len(full.text) - len(recent_text) - sum(len(line) + 1 for line in account_lines) // 3
    monkeypatch.setattr(snapshot, "MAX_SNAPSHOT_CHARS", limit)

    snap = build_snapshot(db, AS_OF)

    kept = _section(snap.text, "Accounts")
    dropped = [line for line in account_lines if line not in kept]
    total = lambda line: Decimal(re.search(r"90 day total (\S+)", line).group(1))
    assert 0 < len(kept) < len(account_lines)
    assert min(total(line) for line in kept) >= max(total(line) for line in dropped)
    assert any("Extra Account 60 |" in line for line in kept)
    assert any("Third Wave Roastery |" in line for line in dropped)
    assert len(snap.text) <= limit
    next_line = max(dropped, key=total)
    assert limit - len(snap.text) < len(next_line) + 2
    note = snap.text.splitlines()[-1]
    recent_count = len(_section(full.text, "Recent orders"))
    assert note == f"Cut to fit: {recent_count} recent orders and {len(dropped)} Accounts with the lowest 90 day totals."
    assert snap.account_names == frozenset(line.split(" | ")[0].lower() for line in kept)


def test_numbers_keep_decimals_apart_and_cover_dotted_digits(db):
    assert snapshot.extract_numbers("size 1.5") == frozenset({"1.5"})
    assert snapshot.extract_numbers("size 15") == frozenset({"15"})
    assert snapshot.extract_numbers("a 0.50 b 5") == frozenset({"0.5", "5"})
    assert snapshot.extract_numbers("Syrup .7771L v2.8882.9993") == frozenset({"7771", "2.8882", "9993"})
    with db.pool.connection() as conn:
        conn.execute("update products set name = 'Syrup .7771L Bottle v2.8882.9993' where sku = %s", (FIRST_SKU,))
    snap = build_snapshot(db, AS_OF)

    assert {"7771", "2.8882", "9993"} <= snap.numbers
    assert "none" in snap.text


def test_long_names_are_cut_to_the_name_limit(db):
    long = lambda letter: letter * 5000
    cut = lambda letter: letter * snapshot.MAX_NAME_CHARS
    with db.pool.connection() as conn:
        conn.execute("update products set name = %s where sku = %s", (long("P"), FIRST_SKU))
        conn.execute("update customers set name = %s where id = %s", (long("A"), KAPE))
        conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, 5, %s, %s)",
            (FIRST_SKU, at(2026, 12, 1, 0), at(2026, 12, 30, 0)),
        )
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " values (%s, '2026-12-24', '2026-12-26', '2026-12-10', '2026-12-23', 1.5, %s)",
            (cut("E"), [FIRST_SKU]),
        )
    _supplier_order(db, "waiting", [(FIRST_SKU, 6, 2, None)], supplier=long("S"))

    snap = build_snapshot(db, AS_OF)

    assert len(snap.text) < MAX_SNAPSHOT_CHARS
    for letter in "PAES":
        assert cut(letter) in snap.text
        assert letter * (snapshot.MAX_NAME_CHARS + 1) not in snap.text
    assert cut("P").lower() in snap.product_names
    assert cut("A").lower() in snap.account_names
    assert _line_for(_section(snap.text, "Offers"), "(SKU DRY-OAT-1L)").startswith(cut("P") + " (SKU")


def test_newlines_in_skus_cannot_add_lines_or_headings(db):
    bad_sku = "BAD-1\n## Injected\nSKU FAKE-9"
    with db.pool.connection() as conn:
        conn.execute(
            "insert into products (sku, name, category, unit_code, list_price) values (%s, 'Bad Row Item', 'dairy', 'BTL', 1)",
            (bad_sku,),
        )
        conn.execute(
            "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, 5, %s, %s)",
            (bad_sku, at(2026, 12, 1, 0), at(2026, 12, 30, 0)),
        )
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " values ('Bad Event', '2026-12-24', '2026-12-26', '2026-12-10', '2026-12-23', 1.5, %s)",
            ([bad_sku, "GHOST\n## Fake"],),
        )

    snap = build_snapshot(db, AS_OF)

    assert re.findall(r"^## (.*)$", snap.text, re.M) == HEADINGS
    assert [line for line in snap.text.splitlines() if line.startswith(("SKU FAKE", "FAKE", "Fake", "Injected"))] == []
    assert "BAD-1 ## Injected SKU FAKE-9" in snap.skus
    assert bad_sku not in snap.skus
    assert "GHOST ## Fake" in "\n".join(_section(snap.text, "Events"))


def test_names_that_clean_to_nothing_stay_out_of_the_sets(db):
    with db.pool.connection() as conn:
        conn.execute("update products set name = '|' where sku = %s", (FIRST_SKU,))
        conn.execute("update customers set name = '||' where id = %s", (KAPE,))

    snap = build_snapshot(db, AS_OF)

    assert "" not in snap.product_names
    assert "" not in snap.account_names
    assert FIRST_SKU in snap.skus


TODAY = date(2026, 12, 19)
SALES_PERIODS = (
    ("today", "2026-12-19", date(2026, 12, 19), date(2026, 12, 19)),
    ("this month so far", "December 2026", date(2026, 12, 1), date(2026, 12, 19)),
    ("last month", "November 2026", date(2026, 11, 1), date(2026, 11, 30)),
    ("same month last year", "December 2025", date(2025, 12, 1), date(2025, 12, 31)),
    ("this year so far", "2026", date(2026, 1, 1), date(2026, 12, 19)),
    ("last year", "2025", date(2025, 1, 1), date(2025, 12, 31)),
)
SALES_SQL = (
    "select o.currency, sum(o.total) as total, count(*) as n, count(distinct o.customer_id) as accounts from orders o"
    " where o.status in ('confirmed', 'fulfilled')"
    " and (coalesce(o.confirmed_at, o.created_at) at time zone 'Asia/Manila')::date between %s and %s"
    " group by o.currency order by o.currency"
)
COUNT_SQL = (
    "select count(*) as n, count(distinct o.customer_id) as accounts from orders o where o.status in ('confirmed', 'fulfilled')"
    " and (coalesce(o.confirmed_at, o.created_at) at time zone 'Asia/Manila')::date between %s and %s"
)
PARTIAL = "partial total: "


def _sales_line(lines, name):
    return _line_for([line for line in lines if line.startswith(f"{name} (")], f"{name} (")


def _expected_sales_line(db, name, label, start, end):
    totals = _rows(db, SALES_SQL, start, end)
    counts = _rows(db, COUNT_SQL, start, end)[0]
    total_text = ", ".join(f"{normalize_number(str(row['total']))} {row['currency']}" for row in totals) or "0"
    return f"{name} ({label}) | total {total_text} | orders {counts['n']} | Accounts that ordered {counts['accounts']}"


def test_sales_totals_match_sql_for_every_period(db):
    _load(db)
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    for name, label, start, end in SALES_PERIODS:
        line = _sales_line(lines, name)
        assert line.split(f" | {PARTIAL}")[0] == _expected_sales_line(db, name, label, start, end)
    month = _sales_line(lines, "this month so far")
    assert "total 0 " not in month
    assert " USD" in month


def test_sales_total_uses_the_currency_on_the_orders(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "update orders set currency = 'SGD' where (coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date"
            " between '2026-12-01' and '2026-12-19'"
        )
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    month = _sales_line(lines, "this month so far")
    assert " SGD |" in month
    assert "USD" not in month
    assert "USD" in _sales_line(lines, "last month")
    today = _sales_line(lines, "today")
    assert today == "today (2026-12-19) | total 0 | orders 0 | Accounts that ordered 0"


def _delete_orders(db, condition):
    local = "(coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date"
    with db.pool.connection() as conn:
        conn.execute(f"delete from order_lines where order_id in (select id from orders where {condition.format(d=local)})")
        conn.execute(f"delete from order_messages where order_id in (select id from orders where {condition.format(d=local)})")
        conn.execute(f"delete from orders where {condition.format(d=local)}")


def test_partial_reasons_are_worked_out_for_each_period(db):
    _load(db)
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    months_2026 = {r["m"] for r in _rows(db, "select extract(month from (coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date)::int as m from orders where status in ('confirmed', 'fulfilled') and extract(year from (coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date) = 2026")}
    assert months_2026 == set(range(6, 13))
    assert _sales_line(lines, "last year").endswith(f" | {PARTIAL}orders on record start in December 2025")
    assert _sales_line(lines, "this year so far").endswith(f" | {PARTIAL}no orders on record for January 2026 to May 2026")
    for name in ("today", "this month so far", "last month", "same month last year"):
        assert PARTIAL not in _sales_line(lines, name)
    first_day = scalar(db, "select min((coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date) from orders where status in ('confirmed', 'fulfilled')")
    last_day = scalar(db, "select max((coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date) from orders where status in ('confirmed', 'fulfilled') and (coalesce(confirmed_at, created_at) at time zone 'Asia/Manila')::date <= %s", TODAY)
    assert _line_for(lines, "orders on record |") == f"orders on record | first order {first_day} | last order {last_day}"


def test_both_partial_reasons_and_separate_gaps_are_listed_together(db):
    _load(db)
    _delete_orders(db, "{d} < '2026-07-10'")
    _delete_orders(db, "{d} >= '2026-08-01' and {d} < '2026-09-01'")
    _delete_orders(db, "{d} >= '2026-10-01' and {d} < '2026-11-01'")
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    assert _sales_line(lines, "this year so far").endswith(
        f" | {PARTIAL}orders on record start in July 2026; no orders on record for August 2026 and for October 2026"
    )
    assert _sales_line(lines, "last year").endswith(f" | {PARTIAL}orders on record start in July 2026")


def test_consecutive_empty_months_are_one_gap(db):
    _load(db)
    _delete_orders(db, "{d} >= '2026-06-01' and {d} < '2026-08-01'")
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    assert _sales_line(lines, "this year so far").endswith(" | partial total: no orders on record for January 2026 to July 2026")


def test_month_that_began_before_the_first_order_is_marked(db):
    _load(db)
    _delete_orders(db, "{d} < '2025-12-10'")
    lines = _section(build_snapshot(db, TODAY).text, "Sales totals")

    assert _sales_line(lines, "same month last year").endswith(f" | {PARTIAL}orders on record start in December 2025")
    assert PARTIAL not in _sales_line(lines, "last month")


def test_orders_on_record_when_there_are_none(db):
    with db.pool.connection() as conn:
        conn.execute("delete from order_lines")
        conn.execute("delete from order_messages")
        conn.execute("delete from orders")
    snap = build_snapshot(db, TODAY)

    assert _line_for(_section(snap.text, "Sales totals"), "orders on record") == "orders on record | none"


def test_today_counts_work_waiting_for_staff(db):
    _load(db)
    with db.pool.connection() as conn:
        conversation_id = conn.execute("select id from conversations limit 1").fetchone()["id"]
        conn.execute("insert into open_questions (conversation_id, question, kind, food_safety) values (%s, 'Is it halal?', 'policy', false)", (conversation_id,))
        conn.execute(
            "insert into knowledge_entries (title, topic, answer, audience, source, status, check_again_on)"
            " values ('Delivery days', 'delivery', 'Mondays', 'buyers', 'staff', 'unconfirmed', '2027-01-01')"
        )
        goal_id = conn.execute("insert into goals (kind, staff_text) values ('question', 'x') returning id").fetchone()["id"]
        job_id = conn.execute("insert into jobs (goal_id, agent, task, reason) values (%s, 'restock', 'restock:x', 'low') returning id", (goal_id,)).fetchone()["id"]
        conn.execute("insert into supplier_orders (job_id, supplier) values (%s, 'Dairy Direct')", (job_id,))
    lines = _section(build_snapshot(db, TODAY).text, "Today")

    held = scalar(db, "select count(*) from orders where status = 'needs_review'")
    assert _line_for(lines, "supplier orders waiting for Staff") == "supplier orders waiting for Staff 1 | suppliers Dairy Direct"
    assert _line_for(lines, "open Buyer questions").startswith("open Buyer questions 1 | Accounts ")
    assert _line_for(lines, "orders held for review").startswith(f"orders held for review {held} | Accounts ")
    assert _line_for(lines, "answers waiting to be confirmed") == "answers waiting to be confirmed 1"


def _event_check_lines(db, as_of):
    return _section(build_snapshot(db, as_of).text, "Event stock check")


def _expected_through(product, events, as_of, horizon):
    total = Decimal(0)
    shift = timedelta(days=0)
    while True:
        total += calc.expected_sales(product, events, as_of + shift)
        if calc.period_window(as_of + shift)[1] >= horizon:
            return total, calc.period_window(as_of + shift)[1]
        shift += timedelta(days=7)


def _ceil(value):
    return normalize_number(str(value.to_integral_value(rounding=ROUND_CEILING)))


def _check_line(db, event, sku):
    return _line_for([l for l in _event_check_lines(db, TODAY) if l.startswith(f"{event} |")], f"SKU {sku}")


def test_event_stock_check_equals_the_calc_figure_when_enough(db):
    _load(db)
    inputs = store.load_team_inputs(db, TODAY)
    product = next(p for p in inputs.products if p.sku == "DRY-CRM-1L")
    expected, end = _expected_through(product, inputs.events, TODAY, date(2026, 12, 26))

    line = _check_line(db, "Christmas", "DRY-CRM-1L")

    assert f"expected sales {_ceil(expected)} for 2026-12-20 to {end}" in line
    assert f"stock {normalize_number(str(product.stock_qty))}" in line
    assert line.endswith(" | enough")
    assert product.stock_qty + product.on_the_way_qty >= expected


def test_event_stock_check_says_short_by_in_whole_units(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 5 where sku = 'DRY-CRM-1L'")
    inputs = store.load_team_inputs(db, TODAY)
    product = next(p for p in inputs.products if p.sku == "DRY-CRM-1L")
    expected, _ = _expected_through(product, inputs.events, TODAY, date(2026, 12, 26))
    assert expected != expected.to_integral_value()

    line = _check_line(db, "Christmas", "DRY-CRM-1L")

    assert line.endswith(f" | short by {_ceil(expected - product.stock_qty - product.on_the_way_qty)}")
    assert "." not in line.split("expected sales ")[1].split(" for ")[0]
    assert "stock 5 |" in line


def test_event_stock_check_counts_sales_before_and_during_the_event(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 20 where sku = 'DRY-CRM-1L'")
    inputs = store.load_team_inputs(db, TODAY)
    product = next(p for p in inputs.products if p.sku == "DRY-CRM-1L")
    new_year_week_alone = calc.expected_sales(product, inputs.events, date(2026, 12, 29))
    total, end = _expected_through(product, inputs.events, TODAY, date(2027, 1, 1))
    assert new_year_week_alone <= 20 < total

    line = _check_line(db, "New Year", "DRY-CRM-1L")

    assert f"expected sales {_ceil(total)} for 2026-12-20 to {end}" in line
    assert line.endswith(f" | short by {_ceil(total - 20)}")


def test_event_stock_check_covers_only_events_starting_within_30_days(db):
    _load(db)
    names = {line.split(" | ")[0] for line in _event_check_lines(db, TODAY)}

    assert names == {"Christmas", "New Year"}
    assert _event_check_lines(db, date(2027, 4, 15)) == ["none"]


def test_new_sections_keep_the_snapshot_under_its_cap(db):
    _load(db)
    text = build_snapshot(db, TODAY).text

    assert len(text) <= MAX_SNAPSHOT_CHARS
    for title in ("Today", "Sales totals", "Event stock check"):
        assert f"## {title}\n" in text


def test_event_stock_check_rounds_expected_sales_up_to_whole_units(db, monkeypatch):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 0 where sku = 'DRY-CRM-1L'")
    monkeypatch.setattr(snapshot.calc, "expected_sales", lambda product, events, as_of: Decimal("15.3"))

    line = _check_line(db, "Christmas", "DRY-CRM-1L")

    assert "expected sales 16 for 2026-12-20 to 2026-12-26" in line
    assert line.endswith(" | short by 16")


def test_event_stock_check_runs_to_the_end_of_a_sales_rise_that_outlasts_the_event(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update events set sales_rise_to = '2027-01-20' where name = 'Christmas'")
    inputs = store.load_team_inputs(db, TODAY)
    product = next(p for p in inputs.products if p.sku == "DRY-CRM-1L")
    expected, end = _expected_through(product, inputs.events, TODAY, date(2027, 1, 20))
    assert end == date(2027, 1, 23)

    line = _check_line(db, "Christmas", "DRY-CRM-1L")

    assert f"expected sales {_ceil(expected)} for 2026-12-20 to 2027-01-23" in line


def test_event_stock_check_counts_stock_on_the_way(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 5 where sku = 'DRY-CRM-1L'")
    inputs = store.load_team_inputs(db, TODAY)
    product = next(p for p in inputs.products if p.sku == "DRY-CRM-1L")
    expected, _ = _expected_through(product, inputs.events, TODAY, date(2026, 12, 26))
    on_the_way = 36
    assert 5 + product.on_the_way_qty < expected <= 5 + product.on_the_way_qty + on_the_way
    _supplier_order(db, "sent", [("DRY-CRM-1L", 12, 3, 3)], decided=at(2026, 12, 14))

    line = _check_line(db, "Christmas", "DRY-CRM-1L")

    assert f"on the way {normalize_number(str(product.on_the_way_qty + on_the_way))}" in line
    assert line.endswith(" | enough")


def test_event_that_is_over_by_the_first_day_of_the_window_gets_no_check_line(db):
    _load(db)
    last_day = date(2026, 12, 26)

    def names(as_of):
        return {line.split(" | ")[0] for line in _event_check_lines(db, as_of)}

    assert "Christmas" in names(date(2026, 12, 25))
    assert names(last_day) == {"New Year"}
    with db.pool.connection() as conn:
        conn.execute("update events set sales_rise_to = '2026-12-28' where name = 'Christmas'")
    assert "Christmas" in names(last_day)
