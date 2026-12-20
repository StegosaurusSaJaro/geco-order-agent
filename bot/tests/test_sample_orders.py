from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
import re

from conftest import REPO, scalar
from geco_bot.db import LINE_VERSION
from geco_bot.team import calc, store
from geco_bot.team.snapshot import build_snapshot

SAMPLE_SQL = REPO / "supabase/capstone_sample.sql"
ORDERS_SQL = REPO / "supabase/capstone_orders.sql"
DEMO_ACCOUNT_1_ID = "10000000-0000-4000-8000-000000000101"
DEMO_ACCOUNT_2_ID = "10000000-0000-4000-8000-000000000102"
DEMO_CHAT = 9101
DEMO_CHAT_2 = 9102
DEMO_DAY = date(2026, 12, 22)
HOTEL_PEER_SKU = "COF-ARB-1K"
BUSINESS_OPEN_HOUR = 8
BUSINESS_CLOSE_HOUR = 17
BUSINESS_TIME_ZONE = "Asia/Manila"
FIRST_ORDER_DAY = datetime(2025, 12, 1, tzinfo=timezone.utc)
LAST_ORDER_DAY = datetime(2026, 12, 20, tzinfo=timezone.utc)
DECEMBER_FIRST = date(2026, 12, 1)
DECEMBER_LAST_ORDER = date(2026, 12, 19)
NOVEMBER_LAST_ORDER = date(2026, 11, 30)
ACTIVE_IDS = tuple(f"10000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3, 5, 6, 7))
QUIET_IDS = (
    "10000000-0000-4000-8000-000000000004",
    "10000000-0000-4000-8000-000000000008",
    DEMO_ACCOUNT_1_ID,
    DEMO_ACCOUNT_2_ID,
)
SAMPLE_PO_PREFIX = "SAMPLE-%"
BUYERS_WITH_ORDERS = 10
HOLD_FACTOR = 3
LIVE_DEMO_QUANTITY = 3
DEMO_TELEGRAM_USER_ID = 900000001
STOCK_FLOOR = 1000
CHRISTMAS_SKUS = ("DRY-CRM-1L", "DRY-BTR-250", "DRG-CHOC-1K", "COF-ARB-1K", "SAU-CAR-750", "PKG-CUP12-50")
CHRISTMAS_RISE = Decimal("1.45")
CHRISTMAS_RISE_DAYS = (date(2025, 12, 15), date(2025, 12, 31))
SOLD_FIELDS = re.compile(r"^SKU (\S+) \|.*?(sold 30 days \S+ \| sold 90 days \S+)", re.M)
LINE_STATE_SQL = (
    "select ol.order_id::text || '/' || ol.line_no as key, ol.sku, ol.quantity, ol.unit_price, ol.line_total,"
    " (o.created_at at time zone 'Asia/Manila')::date as day"
    " from order_lines ol join orders o on o.id = ol.order_id where o.po_number like %s"
)


def _load(db, path):
    with db.pool.connection() as conn:
        conn.execute(path.read_text(encoding="utf-8"))


def _load_all(db):
    _load(db, SAMPLE_SQL)
    _load(db, ORDERS_SQL)


def _rows(db, sql, *params):
    with db.pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def _mark_seed_orders_sent(db):
    with db.pool.connection() as conn:
        conn.execute("update orders set receipt_sent_at = now() where receipt_sent_at is null")


def _sample_counts(db):
    return (
        scalar(db, "select count(*) from orders where po_number like %s", SAMPLE_PO_PREFIX),
        scalar(db, "select count(*) from order_lines ol join orders o on o.id = ol.order_id where o.po_number like %s", SAMPLE_PO_PREFIX),
        scalar(db, "select count(*) from conversations"),
    )


def _older_copy():
    text = ORDERS_SQL.read_text(encoding="utf-8")
    older = text.replace("1.45::numeric", "1::numeric")
    older = re.sub(r"on conflict \(id\) do update set total = excluded.total\s+where [^;]*;", "on conflict (id) do nothing;", older)
    older = re.sub(r"on conflict \(order_id, version, line_no\) do update set [^;]*;", "on conflict do nothing;", older)
    assert older != text
    assert "do update" not in older
    return older


def _earlier_copy():
    text = ORDERS_SQL.read_text(encoding="utf-8")
    earlier = text.replace(DECEMBER_LAST_ORDER.isoformat(), NOVEMBER_LAST_ORDER.isoformat())
    assert earlier != text
    return earlier


def _order_days(db):
    rows = _rows(
        db,
        "select customer_id::text as customer, count(*) as orders,"
        " min((created_at at time zone 'Asia/Manila')::date) as first_day,"
        " max((created_at at time zone 'Asia/Manila')::date) as last_day,"
        " count(*) filter (where (created_at at time zone 'Asia/Manila')::date >= %s) as in_december"
        " from orders where po_number like %s group by customer_id",
        DECEMBER_FIRST,
        SAMPLE_PO_PREFIX,
    )
    return {row["customer"]: row for row in rows}


def _line_state(db):
    return {row["key"]: row for row in _rows(db, LINE_STATE_SQL, SAMPLE_PO_PREFIX)}


def _order_totals(db):
    return {
        row["id"]: row["total"]
        for row in _rows(db, "select id::text as id, total from orders where po_number like %s", SAMPLE_PO_PREFIX)
    }


def _sold_figures(db):
    text = build_snapshot(db, DEMO_DAY).text
    return dict(SOLD_FIELDS.findall(text))


def _draft_of(db, sku, quantity, customer_id=DEMO_ACCOUNT_1_ID, chat_id=DEMO_CHAT):
    row = _rows(
        db,
        "select p.unit_code, tp.unit_price from products p"
        " join tier_prices tp on tp.sku = p.sku"
        " join customers c on c.tier_id = tp.tier_id"
        " where p.sku = %s and c.id = %s",
        sku,
        customer_id,
    )[0]
    qty = Decimal(quantity)
    line_total = qty * row["unit_price"]
    line = {"sku": sku, "quantity": qty, "unit_code": row["unit_code"], "unit_price": row["unit_price"], "line_total": line_total}
    conversation_id = db.conversation_id(customer_id, chat_id)
    return db.create_draft(customer_id, conversation_id, [line], line_total)


def _demo_sku(db):
    return scalar(
        db,
        "select ol.sku from order_lines ol join orders o on o.id = ol.order_id"
        " where o.customer_id = %s and o.po_number like %s order by ol.sku limit 1",
        DEMO_ACCOUNT_1_ID,
        SAMPLE_PO_PREFIX,
    )


def test_no_receipt_left_to_send(db):
    _mark_seed_orders_sent(db)
    _load_all(db)

    assert scalar(db, "select count(*) from orders where po_number like %s", SAMPLE_PO_PREFIX) > 0
    assert db.claim_due_receipt_order() is None


def test_load_twice_adds_nothing(db):
    _load_all(db)
    first = _sample_counts(db)
    assert first[0] > 0

    _load(db, ORDERS_SQL)

    assert _sample_counts(db) == first


def test_load_twice_changes_no_line_or_total(db):
    _load_all(db)
    lines, totals = _line_state(db), _order_totals(db)

    _load(db, ORDERS_SQL)

    assert _line_state(db) == lines
    assert _order_totals(db) == totals


def test_christmas_products_rise_in_the_last_half_of_december_2025(db):
    _load(db, SAMPLE_SQL)
    with db.pool.connection() as conn:
        conn.execute(_older_copy())
    older_lines, older_totals = _line_state(db), _order_totals(db)
    older_sold = _sold_figures(db)

    _load(db, ORDERS_SQL)
    new_lines, new_totals = _line_state(db), _order_totals(db)

    assert older_lines.keys() == new_lines.keys()
    assert older_totals.keys() == new_totals.keys()
    risen = 0
    for key, before in older_lines.items():
        after = new_lines[key]
        raised = before["sku"] in CHRISTMAS_SKUS and CHRISTMAS_RISE_DAYS[0] <= before["day"] <= CHRISTMAS_RISE_DAYS[1]
        expected = (before["quantity"] * CHRISTMAS_RISE).quantize(Decimal(1), rounding=ROUND_HALF_UP) if raised else before["quantity"]
        assert after["quantity"] == expected
        assert after["line_total"] == after["unit_price"] * after["quantity"]
        assert (after["sku"], after["unit_price"], after["day"]) == (before["sku"], before["unit_price"], before["day"])
        risen += raised and after["quantity"] != before["quantity"]
    assert risen > 0
    for order_id, total in new_totals.items():
        assert total == sum(line["line_total"] for key, line in new_lines.items() if key.startswith(order_id + "/"))
    assert [i for i in new_totals if new_totals[i] != older_totals[i]]
    assert _sold_figures(db) == older_sold
    assert older_sold


def test_only_catalog_products_and_units(db):
    _load_all(db)

    assert scalar(db, "select count(*) from order_lines ol join orders o on o.id = ol.order_id where o.po_number like %s", SAMPLE_PO_PREFIX) > 0
    stray_lines = scalar(
        db,
        "select count(*) from order_lines ol"
        " join orders o on o.id = ol.order_id"
        " join customers c on c.id = o.customer_id"
        " where o.po_number like %s and not exists ("
        "   select 1 from products p"
        "   join tier_prices tp on tp.sku = p.sku and tp.tier_id = c.tier_id"
        "   where p.sku = ol.sku and p.active and p.unit_code = ol.unit_code"
        "     and tp.unit_price = ol.unit_price and ol.line_total = ol.unit_price * ol.quantity"
        "     and ol.quantity = trunc(ol.quantity) and ol.quantity > 0 and ol.version = %s"
        " )",
        SAMPLE_PO_PREFIX,
        LINE_VERSION,
    )
    wrong_totals = scalar(
        db,
        "select count(*) from orders o where o.po_number like %s and o.total is distinct from"
        " (select sum(ol.line_total) from order_lines ol where ol.order_id = o.id)",
        SAMPLE_PO_PREFIX,
    )
    assert stray_lines == 0
    assert wrong_totals == 0


def test_demo_order_not_held(db):
    _load_all(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = %s", (STOCK_FLOOR,))
    sku = _demo_sku(db)

    usual = _draft_of(db, sku, LIVE_DEMO_QUANTITY)
    assert db.confirm(usual, DEMO_ACCOUNT_1_ID) == "confirmed"

    own_median = scalar(
        db,
        "select percentile_cont(0.5) within group (order by q)::numeric from ("
        " select sum(ol.quantity) as q from order_lines ol join orders o on o.id = ol.order_id"
        " where o.customer_id = %s and o.status in ('confirmed', 'fulfilled') and o.id <> %s"
        " and ol.sku = %s and ol.version = %s group by o.id) h",
        DEMO_ACCOUNT_1_ID,
        usual,
        sku,
        LINE_VERSION,
    )
    big = _draft_of(db, sku, own_median * HOLD_FACTOR + 1)
    assert db.confirm(big, DEMO_ACCOUNT_1_ID) == "held"
    assert scalar(db, "select review_reasons from orders where id = %s", big) == ["quantity"]


def test_hotel_demo_order_at_peer_median_not_held(db):
    _load_all(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = %s", (STOCK_FLOOR,))
    peer_median = scalar(
        db,
        "select percentile_cont(0.5) within group (order by q)::numeric from ("
        " select sum(ol.quantity) as q from orders o"
        " join customers c on c.id = o.customer_id"
        " join order_lines ol on ol.order_id = o.id and ol.version = %s"
        " where c.kind = 'hotel' and o.status in ('confirmed', 'fulfilled')"
        " and coalesce(o.po_number, '') not like %s and ol.sku = %s group by o.id) h",
        LINE_VERSION,
        SAMPLE_PO_PREFIX,
        HOTEL_PEER_SKU,
    )
    assert peer_median is not None

    draft = _draft_of(db, HOTEL_PEER_SKU, peer_median, DEMO_ACCOUNT_2_ID, DEMO_CHAT_2)

    assert db.confirm(draft, DEMO_ACCOUNT_2_ID) == "confirmed"
    assert scalar(db, "select review_reasons from orders where id = %s", draft) == []


def test_order_times_inside_business_hours(db):
    _load_all(db)

    outside = scalar(
        db,
        "select count(*) from orders o, lateral ("
        " select (o.created_at at time zone %s) as created, (o.confirmed_at at time zone %s) as confirmed) t"
        " where o.po_number like %s and not ("
        " extract(isodow from t.created) between 1 and 5"
        " and t.created::time >= make_time(%s, 0, 0) and t.created::time < make_time(%s, 0, 0)"
        " and t.confirmed::time >= make_time(%s, 0, 0) and t.confirmed::time < make_time(%s, 0, 0)"
        " and t.confirmed::date = t.created::date)",
        BUSINESS_TIME_ZONE,
        BUSINESS_TIME_ZONE,
        SAMPLE_PO_PREFIX,
        BUSINESS_OPEN_HOUR,
        BUSINESS_CLOSE_HOUR,
        BUSINESS_OPEN_HOUR,
        BUSINESS_CLOSE_HOUR,
    )
    assert scalar(db, "select count(*) from orders where po_number like %s", SAMPLE_PO_PREFIX) > 0
    assert outside == 0


def test_demo_accounts_quiet_on_demo_day(db):
    _load_all(db)

    for account_id in (DEMO_ACCOUNT_1_ID, DEMO_ACCOUNT_2_ID):
        with db.pool.connection() as conn:
            linked = conn.execute(
                "select customer_id::text from public.switch_demo_account(%s)", (DEMO_TELEGRAM_USER_ID,)
            ).fetchone()
        assert linked["customer_id"] == account_id
        buyers = {b.customer_id: b for b in store.load_team_inputs(db, DEMO_DAY).buyers}
        assert calc.is_quiet_buyer(buyers[account_id])


def test_only_confirmed_or_fulfilled_in_date_range(db):
    _load_all(db)

    statuses = {
        row["status"]
        for row in _rows(db, "select distinct status::text as status from orders where po_number like %s", SAMPLE_PO_PREFIX)
    }
    assert statuses <= {"confirmed", "fulfilled"}
    assert statuses
    bounds = _rows(
        db,
        "select min(created_at) as first, max(created_at) as last, count(distinct customer_id) as buyers,"
        " bool_and(confirmed_at > created_at and receipt_sent_at is not null) as dated,"
        " count(*) filter (where created_at < '2026-01-01') as december_2025,"
        " count(*) filter (where created_at >= '2026-06-01') as since_june"
        " from orders where po_number like %s",
        SAMPLE_PO_PREFIX,
    )[0]
    assert bounds["first"] >= FIRST_ORDER_DAY
    assert bounds["last"] < LAST_ORDER_DAY
    assert bounds["buyers"] == BUYERS_WITH_ORDERS
    assert bounds["dated"]
    assert bounds["december_2025"] > 0
    assert bounds["since_june"] > 0


def test_active_accounts_order_in_december_and_quiet_ones_stop_in_november(db):
    _load_all(db)

    days = _order_days(db)
    for account_id in ACTIVE_IDS:
        assert days[account_id]["in_december"] >= 2
        assert DECEMBER_FIRST <= days[account_id]["last_day"] <= DECEMBER_LAST_ORDER
    for account_id in QUIET_IDS:
        assert days[account_id]["in_december"] == 0
        assert days[account_id]["last_day"] <= NOVEMBER_LAST_ORDER


def test_stopped_accounts_look_the_same_on_demo_day_with_december_orders(db):
    _load(db, SAMPLE_SQL)
    with db.pool.connection() as conn:
        conn.execute(_earlier_copy())
    earlier = {b.customer_id: b for b in store.load_team_inputs(db, DEMO_DAY).buyers}

    _load(db, ORDERS_SQL)

    later = {b.customer_id: b for b in store.load_team_inputs(db, DEMO_DAY).buyers}
    for account_id in QUIET_IDS:
        if account_id in earlier:
            assert later[account_id] == earlier[account_id]


def test_december_load_adds_only_december_orders(db):
    _load(db, SAMPLE_SQL)
    with db.pool.connection() as conn:
        conn.execute(_earlier_copy())
    before_lines, before_totals = _line_state(db), _order_totals(db)
    before_orders = _rows(db, "select * from orders where po_number like %s order by id", SAMPLE_PO_PREFIX)
    before_conversations = scalar(db, "select count(*) from conversations")

    _load(db, ORDERS_SQL)

    after_lines, after_totals = _line_state(db), _order_totals(db)
    assert before_totals and len(after_totals) > len(before_totals)
    assert {k: v for k, v in after_lines.items() if k in before_lines} == before_lines
    assert {k: v for k, v in after_totals.items() if k in before_totals} == before_totals
    after_orders = {row["id"]: row for row in _rows(db, "select * from orders where po_number like %s", SAMPLE_PO_PREFIX)}
    for row in before_orders:
        assert after_orders[row["id"]] == row
    added_days = _rows(
        db,
        "select distinct (created_at at time zone 'Asia/Manila')::date as day from orders"
        " where po_number like %s and id::text <> all(%s)",
        SAMPLE_PO_PREFIX,
        [str(row["id"]) for row in before_orders],
    )
    assert added_days
    assert all(DECEMBER_FIRST <= row["day"] <= DECEMBER_LAST_ORDER for row in added_days)
    assert scalar(db, "select count(*) from conversations") == before_conversations


def test_december_orders_change_no_stock_and_send_no_receipt(db):
    _load(db, SAMPLE_SQL)
    stock_before = _rows(db, "select sku, stock_qty from products order by sku")
    _mark_seed_orders_sent(db)

    _load(db, ORDERS_SQL)

    assert _rows(db, "select sku, stock_qty from products order by sku") == stock_before
    assert scalar(db, "select count(*) from orders where po_number like %s and receipt_sent_at is null", SAMPLE_PO_PREFIX) == 0
    assert db.claim_due_receipt_order() is None
