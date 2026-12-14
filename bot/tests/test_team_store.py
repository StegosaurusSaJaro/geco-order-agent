from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
import json
import uuid
from zoneinfo import ZoneInfo

from geco_bot.team import calc, store

TZ_MANILA = ZoneInfo("Asia/Manila")
AS_OF = date(2026, 12, 13)
WINDOW_START = date(2026, 11, 16)
STAFF_ID = "00000000-0000-4000-8000-000000000001"
WHOLESALE_CUSTOMER_ID = "90000000-0000-4000-8000-000000000001"
WHOLESALE_CONVERSATION_ID = "90000000-0000-4000-8000-000000000002"
TIER_CAFE = 1
TIER_RESTAURANT = 2
WEEKS_IN_WINDOW = 4
NOON_HOUR = 12
TELEGRAM_CHAT_BASE = -300000

PROTOTYPE_PRODUCTS = [
    ("DRY-OAT-1L", "Oat Milk", "dairy", "CTN12", Decimal("60"), Decimal("20"), 30, 10, 2, Decimal("19.00"), Decimal("28.50")),
    ("DRY-WHL-1L", "Fresh Milk", "dairy", "CTN12", Decimal("40"), Decimal("25"), 35, 10, 1, Decimal("15.00"), Decimal("21.60")),
    ("DRY-CRM-1L", "Whipping Cream", "dairy", "CTN12", Decimal("30"), Decimal("10"), 20, 6, 3, Decimal("30.00"), Decimal("42.00")),
    ("DRY-BTR-250", "Butter", "dairy", "CASE6", Decimal("90"), Decimal("15"), 40, 10, 3, Decimal("15.00"), Decimal("22.80")),
    ("COF-ARB-1K", "Arabica Beans", "coffee_tea", "BAG1KG", Decimal("25"), Decimal("20"), 30, 5, 4, Decimal("20.00"), Decimal("24.00")),
    ("COF-COC-1K", "Cocoa Powder", "coffee_tea", "BAG1KG", Decimal("12"), Decimal("10"), 20, 5, 10, Decimal("12.00"), Decimal("18.50")),
    ("PKG-CUP8-50", "8oz Cups", "packaging", "PACK50", Decimal("100"), Decimal("40"), 50, 20, 5, Decimal("4.00"), Decimal("6.50")),
    ("SAU-CAR-750", "Caramel Syrup", "sauces", "BTL", Decimal("22"), Decimal("12"), 10, 6, 4, Decimal("7.00"), Decimal("11.50")),
]

PROTOTYPE_EVENTS = [
    ("Christmas", date(2026, 12, 25), date(2026, 12, 26), date(2026, 12, 14), date(2026, 12, 24), Decimal("1.50"), ["DRY-CRM-1L", "DRY-BTR-250", "COF-COC-1K"]),
    ("Healthy January", date(2027, 1, 2), date(2027, 1, 31), date(2027, 1, 2), date(2027, 1, 31), Decimal("2.00"), ["DRY-OAT-1L"]),
]

PROTOTYPE_OFFERS = {
    "OFFER-CREAM": ("DRY-CRM-1L", Decimal("10.00"), date(2026, 12, 14), date(2026, 12, 24), 0),
    "OFFER-COCOA": ("COF-COC-1K", Decimal("10.00"), date(2026, 12, 14), date(2026, 12, 24), 0),
    "OFFER-CARAMEL": ("SAU-CAR-750", Decimal("10.00"), date(2026, 11, 1), date(2026, 11, 30), 0),
    "OFFER-BUTTER": ("DRY-BTR-250", Decimal("5.00"), date(2026, 12, 1), date(2026, 12, 31), 10),
    "OFFER-OAT": ("DRY-OAT-1L", Decimal("15.00"), date(2027, 1, 2), date(2027, 1, 31), 0),
    "OFFER-ARABICA": ("COF-ARB-1K", Decimal("15.00"), date(2026, 12, 1), date(2026, 12, 31), 0),
}

PROTOTYPE_BUYERS = [
    ("B1", "Corner Cafe", 12, 7, 14, ["DRY-CRM-1L", "DRY-BTR-250"], False, None, 0),
    ("B2", "Sunrise Bakery", 15, 7, 12, ["DRY-BTR-250", "COF-COC-1K"], False, None, 0),
    ("B3", "Grand Hotel", 3, 7, 30, ["DRY-CRM-1L", "DRY-WHL-1L"], False, None, 0),
    ("B4", "Juice Bar", 20, 7, 11, ["DRY-OAT-1L", "DRY-CRM-1L"], True, None, 0),
    ("B5", "Bistro", 10, 7, 16, ["DRY-BTR-250", "DRY-CRM-1L"], False, 3, 0),
    ("B6", "Tea House", 16, 7, 4, ["DRY-BTR-250", "SAU-CAR-750"], False, None, 0),
    ("B7", "Deli", 30, 14, 18, ["DRY-BTR-250"], False, 20, 2),
    ("B8", "Night Diner", 9, 7, 20, ["COF-ARB-1K", "DRY-WHL-1L"], False, None, 0),
]

EXPECTED_ORDERS = {
    "DRY-WHL-1L": 20,
    "DRY-CRM-1L": 12,
    "COF-ARB-1K": 25,
    "COF-COC-1K": 30,
}

EXPECTED_FOLLOW_UPS = {
    "Corner Cafe": ("DRY-CRM-1L", Decimal("10.00")),
    "Sunrise Bakery": ("DRY-BTR-250", Decimal("5.00")),
    "Tea House": (None, None),
    "Night Diner": (None, None),
}


def _manila_noon(day: date) -> datetime:
    return datetime.combine(day, time(NOON_HOUR, 0), tzinfo=TZ_MANILA)


def _manila_start(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=TZ_MANILA)


def _manila_end(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), tzinfo=TZ_MANILA)


def _insert_order(conn, customer_id: str, conversation_id: str, order_day: date, lines: list[tuple[str, int, str, Decimal]]):
    ts = _manila_noon(order_day)
    total = sum(price * qty for _, qty, _, price in lines)
    order_id = conn.execute(
        "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at, created_at, updated_at) "
        "values (%s, %s, 'confirmed', 'text', %s, %s, %s, %s) returning id",
        (customer_id, conversation_id, total, ts, ts, ts),
    ).fetchone()["id"]
    for idx, (sku, qty, unit_code, unit_price) in enumerate(lines, start=1):
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total) "
            "values (%s, 1, %s, %s, %s, %s, %s, %s)",
            (order_id, idx, sku, Decimal(qty), unit_code, unit_price, unit_price * qty),
        )
    return order_id


def _create_job(conn) -> int:
    goal_id = conn.execute(
        "insert into goals (kind, staff_text, picked_items) "
        "values ('goal', 'Prepare for next week', %s) returning id",
        (["restock"],),
    ).fetchone()["id"]
    return conn.execute(
        "insert into jobs (goal_id, agent, task, reason, status) "
        "values (%s, 'restock', 'draft_supplier_order', 'Low stock', 'running') returning id",
        (goal_id,),
    ).fetchone()["id"]


def _draft_supplier_order(conn, job_id: int, lines: list[dict], supplier: str | None = "Supplier Co") -> int:
    return conn.execute(
        "select draft_supplier_order(%s, %s::jsonb, %s)",
        (job_id, json.dumps(lines), supplier),
    ).fetchone()["draft_supplier_order"]


def _approve_and_send_supplier_order(conn, order_id: int, lines: list[dict]) -> None:
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
    conn.execute(
        "select review_supplier_order(%s, 'approve', %s::jsonb)",
        (order_id, json.dumps(lines)),
    )
    conn.execute("reset role")


def _reject_supplier_order(conn, order_id: int) -> None:
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
    conn.execute("select review_supplier_order(%s, 'reject', null)", (order_id,))
    conn.execute("reset role")


def _receive_supplier_order(conn, order_id: int, lines: list[dict]) -> None:
    conn.execute("set local role authenticated")
    conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
    conn.execute(
        "select receive_supplier_order(%s, %s::jsonb)",
        (order_id, json.dumps(lines)),
    )
    conn.execute("reset role")


def _seed_prototype(db):
    product_meta = {
        sku: (unit_code, price, weekly_sales)
        for sku, _, _, unit_code, _, _, weekly_sales, _, _, _, price in PROTOTYPE_PRODUCTS
    }
    buyer_ids = {}
    offer_ids = {}

    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "truncate table follow_ups, supplier_order_lines, supplier_orders, jobs, goals, "
            "order_lines, orders, conversations, customers, offers, events, tier_prices, products "
            "restart identity cascade"
        )

        for sku, name, category, unit_code, stock_qty, min_stock, _, pack_size, supplier_days, cost, price in PROTOTYPE_PRODUCTS:
            conn.execute(
                "insert into products (sku, name, category, unit_code, list_price, stock_qty, cost, min_stock, pack_size, supplier, supplier_days) "
                "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (sku, name, category, unit_code, price, stock_qty, cost, min_stock, pack_size, f"{name} Co", supplier_days),
            )
            conn.execute(
                "insert into tier_prices (tier_id, sku, unit_price) values (%s, %s, %s)",
                (TIER_CAFE, sku, price),
            )

        for name, starts_on, ends_on, rise_from, rise_to, multiplier, affected_skus in PROTOTYPE_EVENTS:
            conn.execute(
                "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus) "
                "values (%s, %s, %s, %s, %s, %s, %s)",
                (name, starts_on, ends_on, rise_from, rise_to, multiplier, affected_skus),
            )

        for code, (sku, discount_pct, starts_on, ends_on, min_orders) in PROTOTYPE_OFFERS.items():
            offer_ids[code] = conn.execute(
                "insert into offers (sku, discount_pct, starts_at, ends_at, min_completed_orders) "
                "values (%s, %s, %s, %s, %s) returning id",
                (sku, discount_pct, _manila_start(starts_on), _manila_end(ends_on), min_orders),
            ).fetchone()["id"]

        buyer_window_qty = {sku: 0 for sku in product_meta}

        for idx, (code, name, days_since_order, gap_days, completed_orders, buys, stopped, days_since_offer, reminders_sent) in enumerate(PROTOTYPE_BUYERS, start=1):
            customer_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"prototype-buyer-{code}"))
            conversation_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"prototype-conv-{code}"))
            buyer_ids[code] = customer_id
            stopped_at = _manila_noon(AS_OF - timedelta(days=5)) if stopped else None
            conn.execute(
                "insert into customers (id, name, kind, tier_id, telegram_user_id, follow_ups_stopped_at) "
                "values (%s, %s, 'cafe', %s, %s, %s)",
                (customer_id, name, TIER_CAFE, TELEGRAM_CHAT_BASE - idx, stopped_at),
            )
            conn.execute(
                "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
                (conversation_id, customer_id, TELEGRAM_CHAT_BASE - idx),
            )

            last_order_day = AS_OF - timedelta(days=days_since_order)
            lines = [(sku, 1, product_meta[sku][0], product_meta[sku][1]) for sku in buys]
            for order_index in range(completed_orders):
                order_day = last_order_day - timedelta(days=order_index * gap_days)
                _insert_order(conn, customer_id, conversation_id, order_day, lines)
                if WINDOW_START <= order_day <= AS_OF:
                    for sku in buys:
                        buyer_window_qty[sku] += 1

            for reminder_index in range(reminders_sent):
                reminder_day = last_order_day + timedelta(days=reminder_index + 1)
                sent_ts = _manila_noon(reminder_day)
                conn.execute(
                    "insert into follow_ups (customer_id, kind, claimed_at, sent_at, created_at) "
                    "values (%s, 'reminder', %s, %s, %s)",
                    (customer_id, sent_ts, sent_ts, sent_ts),
                )

            if days_since_offer is not None:
                offer_ts = _manila_noon(AS_OF - timedelta(days=days_since_offer))
                conn.execute(
                    "insert into follow_ups (customer_id, offer_id, kind, claimed_at, sent_at, created_at) "
                    "values (%s, %s, 'offer', %s, %s, %s)",
                    (customer_id, offer_ids["OFFER-BUTTER"], offer_ts, offer_ts, offer_ts),
                )

        conn.execute(
            "insert into customers (id, name, kind, tier_id) values (%s, 'Wholesale Counter', 'cafe', %s)",
            (WHOLESALE_CUSTOMER_ID, TIER_CAFE),
        )
        conn.execute(
            "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
            (WHOLESALE_CONVERSATION_ID, WHOLESALE_CUSTOMER_ID, TELEGRAM_CHAT_BASE - 99),
        )
        wholesale_lines = []
        for sku, (unit_code, price, weekly_sales) in product_meta.items():
            remaining = weekly_sales * WEEKS_IN_WINDOW - buyer_window_qty[sku]
            if remaining > 0:
                wholesale_lines.append((sku, remaining, unit_code, price))
        _insert_order(conn, WHOLESALE_CUSTOMER_ID, WHOLESALE_CONVERSATION_ID, AS_OF - timedelta(days=1), wholesale_lines)

    return buyer_ids, offer_ids


def _load_state(db):
    products = store.load_products(db, AS_OF)
    events = store.load_events(db)
    offers = store.load_offers(db)
    tier_prices = store.load_tier_prices(db)
    buyers = store.load_buyers(db, AS_OF)
    products_by_sku = {p.sku: p for p in products}
    return products, events, offers, tier_prices, buyers, products_by_sku


def test_prototype_match(db):
    _seed_prototype(db)
    products, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)

    orders = calc.order_suggestions(products, events, AS_OF)
    assert {o.sku: o.quantity for o in orders} == EXPECTED_ORDERS

    follow_ups = calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)
    actual_follow_ups = {f.name: (f.sku, f.discount_pct) for f in follow_ups}
    assert actual_follow_ups == EXPECTED_FOLLOW_UPS


def test_on_the_way_is_counted(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        cocoa_order = _draft_supplier_order(conn, job_id, [{"sku": "COF-COC-1K", "packs": 6}])
        milk_order = _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 1}])
        _approve_and_send_supplier_order(conn, cocoa_order, [{"sku": "COF-COC-1K", "packs": 6}])
        _approve_and_send_supplier_order(conn, milk_order, [{"sku": "DRY-WHL-1L", "packs": 1}])

    products, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)
    orders = {o.sku: o.quantity for o in calc.order_suggestions(products, events, AS_OF)}
    assert "COF-COC-1K" not in orders
    assert orders["DRY-WHL-1L"] == 10
    assert orders["DRY-CRM-1L"] == 12
    assert orders["COF-ARB-1K"] == 25

    follow_ups = {f.name: (f.sku, f.discount_pct) for f in calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert follow_ups["Sunrise Bakery"] == ("COF-COC-1K", Decimal("10.00"))


def test_waiting_draft_skipped(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 2}])

    products, events, _, _, _, _ = _load_state(db)
    orders = {o.sku: o.quantity for o in calc.order_suggestions(products, events, AS_OF)}
    assert "DRY-WHL-1L" not in orders
    assert orders == {
        "DRY-CRM-1L": 12,
        "COF-ARB-1K": 25,
        "COF-COC-1K": 30,
    }


def test_rejected_and_received_not_counted_on_the_way(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        rejected_id = _draft_supplier_order(conn, job_id, [{"sku": "COF-COC-1K", "packs": 6}])
        _reject_supplier_order(conn, rejected_id)

        received_id = _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 2}])
        _approve_and_send_supplier_order(conn, received_id, [{"sku": "DRY-WHL-1L", "packs": 2}])
        _receive_supplier_order(conn, received_id, [{"sku": "DRY-WHL-1L", "qty": 20}])

    products, events, _, _, _, _ = _load_state(db)
    by_sku = {p.sku: p for p in products}
    assert by_sku["COF-COC-1K"].on_the_way_qty == Decimal("0")
    assert by_sku["DRY-WHL-1L"].on_the_way_qty == Decimal("0")
    assert by_sku["DRY-WHL-1L"].stock_qty == Decimal("60")

    orders = {o.sku: o.quantity for o in calc.order_suggestions(products, events, AS_OF)}
    assert orders["COF-COC-1K"] == 30
    assert "DRY-WHL-1L" not in orders


def test_offer_allowed_on_one_tier_refused_on_another(db):
    _seed_prototype(db)
    cafe_buyer_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "tier-test-cafe"))
    cafe_conv_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "tier-test-cafe-conv"))
    rest_buyer_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "tier-test-rest"))
    rest_conv_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "tier-test-rest-conv"))

    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "insert into tier_prices (tier_id, sku, unit_price) values (%s, 'COF-ARB-1K', %s)",
            (TIER_RESTAURANT, Decimal("26.00")),
        )
        conn.execute(
            "insert into customers (id, name, kind, tier_id, telegram_user_id) values (%s, 'Tier Cafe', 'cafe', %s, %s)",
            (cafe_buyer_id, TIER_CAFE, TELEGRAM_CHAT_BASE - 50),
        )
        conn.execute(
            "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
            (cafe_conv_id, cafe_buyer_id, TELEGRAM_CHAT_BASE - 50),
        )
        conn.execute(
            "insert into customers (id, name, kind, tier_id, telegram_user_id) values (%s, 'Tier Rest', 'restaurant', %s, %s)",
            (rest_buyer_id, TIER_RESTAURANT, TELEGRAM_CHAT_BASE - 51),
        )
        conn.execute(
            "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
            (rest_conv_id, rest_buyer_id, TELEGRAM_CHAT_BASE - 51),
        )

        old_day = AS_OF - timedelta(days=15)
        recent_quiet_day = AS_OF - timedelta(days=10)
        _insert_order(conn, cafe_buyer_id, cafe_conv_id, old_day, [("COF-ARB-1K", 1, "BAG1KG", Decimal("24.00"))])
        _insert_order(conn, cafe_buyer_id, cafe_conv_id, recent_quiet_day, [("COF-ARB-1K", 1, "BAG1KG", Decimal("24.00"))])
        _insert_order(conn, rest_buyer_id, rest_conv_id, old_day, [("COF-ARB-1K", 1, "BAG1KG", Decimal("26.00"))])
        _insert_order(conn, rest_buyer_id, rest_conv_id, recent_quiet_day, [("COF-ARB-1K", 1, "BAG1KG", Decimal("26.00"))])

    _, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)
    follow_ups = {f.name: f for f in calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert follow_ups["Tier Cafe"].offer_id is None
    assert follow_ups["Tier Rest"].sku == "COF-ARB-1K"
    assert follow_ups["Tier Rest"].discount_pct == Decimal("15.00")


def test_stopped_two_reminders_and_recent_offer_excluded(db):
    _seed_prototype(db)
    _, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)

    follow_ups = calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)
    names = {f.name for f in follow_ups}
    assert "Juice Bar" not in names
    assert "Deli" not in names
    assert "Bistro" not in names
    assert "Grand Hotel" not in names


def test_unknown_cost_refuses_offer_and_unknown_supplier_days_exceeds_week(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set cost = null where sku = 'DRY-CRM-1L'")
        conn.execute("update products set supplier_days = null where sku = 'COF-COC-1K'")

    _, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)
    assert products_by_sku["DRY-CRM-1L"].cost is None
    assert products_by_sku["COF-COC-1K"].supplier_days is None

    follow_ups = {f.name: (f.sku, f.discount_pct) for f in calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert follow_ups["Corner Cafe"] == ("DRY-BTR-250", Decimal("5.00"))
    assert follow_ups["Sunrise Bakery"] == ("DRY-BTR-250", Decimal("5.00"))


def test_missed_work_before_and_after_draft(db):
    buyer_ids, _ = _seed_prototype(db)
    products, events, offers, tier_prices, buyers, products_by_sku = _load_state(db)

    needed_orders = calc.order_suggestions(products, events, AS_OF)
    needed_follow_ups = calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)

    drafted_before = store.load_team_inputs(db, AS_OF).drafted_skus
    assert drafted_before == set()
    missed_before = calc.missed_work(needed_orders, needed_follow_ups, drafted_before, set())
    assert len(missed_before) == 8
    assert {(m.kind, m.target) for m in missed_before} == {
        ("supplier_order", "DRY-WHL-1L"),
        ("supplier_order", "DRY-CRM-1L"),
        ("supplier_order", "COF-ARB-1K"),
        ("supplier_order", "COF-COC-1K"),
        ("follow_up", buyer_ids["B1"]),
        ("follow_up", buyer_ids["B2"]),
        ("follow_up", buyer_ids["B6"]),
        ("follow_up", buyer_ids["B8"]),
    }

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 2}])

    drafted_after = store.load_team_inputs(db, AS_OF).drafted_skus
    assert drafted_after == {"DRY-WHL-1L"}
    missed_after = calc.missed_work(needed_orders, needed_follow_ups, drafted_after, {buyer_ids["B1"]})
    assert len(missed_after) == 6
    assert ("supplier_order", "DRY-WHL-1L") not in {(m.kind, m.target) for m in missed_after}
    assert ("follow_up", buyer_ids["B1"]) not in {(m.kind, m.target) for m in missed_after}


def test_unlinked_buyer_without_telegram_excluded(db):
    _seed_prototype(db)
    unlinked_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "unlinked-buyer"))
    unlinked_conv_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "unlinked-conv"))

    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "insert into customers (id, name, kind, tier_id, telegram_user_id) "
            "values (%s, 'Walk-in Account', 'cafe', %s, null)",
            (unlinked_id, TIER_CAFE),
        )
        conn.execute(
            "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
            (unlinked_conv_id, unlinked_id, TELEGRAM_CHAT_BASE - 80),
        )
        _insert_order(conn, unlinked_id, unlinked_conv_id, AS_OF - timedelta(days=20), [("DRY-CRM-1L", 1, "CTN12", Decimal("42.00"))])
        _insert_order(conn, unlinked_id, unlinked_conv_id, AS_OF - timedelta(days=12), [("DRY-CRM-1L", 1, "CTN12", Decimal("42.00"))])

    buyers = store.load_buyers(db, AS_OF)
    assert unlinked_id not in {b.customer_id for b in buyers}

    _, events, offers, tier_prices, _, products_by_sku = _load_state(db)
    follow_ups = calc.follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)
    assert "Walk-in Account" not in {f.name for f in follow_ups}


def test_full_sent_order_removes_need_without_counting_as_drafted(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        order_id = _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 2}])
        _approve_and_send_supplier_order(conn, order_id, [{"sku": "DRY-WHL-1L", "packs": 2}])

    inputs = store.load_team_inputs(db, AS_OF)
    assert "DRY-WHL-1L" not in inputs.drafted_skus
    needed_orders = calc.order_suggestions(inputs.products, inputs.events, AS_OF)
    needed_follow_ups = calc.follow_up_suggestions(
        inputs.buyers, inputs.offers, {p.sku: p for p in inputs.products}, inputs.tier_prices, inputs.events, AS_OF
    )
    assert "DRY-WHL-1L" not in {o.sku for o in needed_orders}
    missed = calc.missed_work(needed_orders, needed_follow_ups, inputs.drafted_skus, inputs.sent_customer_ids)
    assert ("supplier_order", "DRY-WHL-1L") not in {(m.kind, m.target) for m in missed}


def test_store_has_no_load_drafted_skus():
    assert not hasattr(store, "load_drafted_skus")


def test_load_events_returns_frozenset_affected_skus(db):
    _seed_prototype(db)
    events = store.load_events(db)
    assert len(events) == len(PROTOTYPE_EVENTS)
    for event in events:
        assert isinstance(event, calc.EventWindow)
        assert isinstance(event.affected_skus, frozenset)


def test_min_orders_for_gap_not_redefined_in_store():
    store_source = Path(store.__file__).read_text(encoding="utf-8")
    assert "MIN_ORDERS_FOR_GAP =" not in store_source
    assert store.MIN_ORDERS_FOR_GAP is calc.MIN_ORDERS_FOR_GAP


def test_partial_on_the_way_still_missed_without_waiting_draft(db):
    _seed_prototype(db)

    with db.pool.connection() as conn, conn.transaction():
        job_id = _create_job(conn)
        order_id = _draft_supplier_order(conn, job_id, [{"sku": "DRY-WHL-1L", "packs": 1}])
        _approve_and_send_supplier_order(conn, order_id, [{"sku": "DRY-WHL-1L", "packs": 1}])

    inputs = store.load_team_inputs(db, AS_OF)
    needed_orders = calc.order_suggestions(inputs.products, inputs.events, AS_OF)
    assert any(o.sku == "DRY-WHL-1L" and o.quantity == 10 for o in needed_orders)
    assert "DRY-WHL-1L" not in inputs.drafted_skus

    missed = calc.missed_work(needed_orders, [], inputs.drafted_skus, set())
    assert ("supplier_order", "DRY-WHL-1L") in {(m.kind, m.target) for m in missed}


def test_same_day_orders_do_not_shorten_usual_gap(db):
    _seed_prototype(db)
    split_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "same-day-split"))
    split_conv_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "same-day-split-conv"))
    pair_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "same-day-pair"))
    pair_conv_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, "same-day-pair-conv"))

    with db.pool.connection() as conn, conn.transaction():
        for cid, conv_id, name, chat_offset in (
            (split_id, split_conv_id, "Split Weekly", 60),
            (pair_id, pair_conv_id, "Same Day Pair", 61),
        ):
            conn.execute(
                "insert into customers (id, name, kind, tier_id, telegram_user_id) "
                "values (%s, %s, 'cafe', %s, %s)",
                (cid, name, TIER_CAFE, TELEGRAM_CHAT_BASE - chat_offset),
            )
            conn.execute(
                "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)",
                (conv_id, cid, TELEGRAM_CHAT_BASE - chat_offset),
            )

        line = [("DRY-CRM-1L", 1, "CTN12", Decimal("42.00"))]
        for days in (27, 20, 13, 6):
            _insert_order(conn, split_id, split_conv_id, AS_OF - timedelta(days=days), line)

        extra_ts = datetime.combine(AS_OF - timedelta(days=6), time(NOON_HOUR, 5), tzinfo=TZ_MANILA)
        extra_order_id = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at, created_at, updated_at) "
            "values (%s, %s, 'confirmed', 'text', %s, %s, %s, %s) returning id",
            (split_id, split_conv_id, Decimal("42.00"), extra_ts, extra_ts, extra_ts),
        ).fetchone()["id"]
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total) "
            "values (%s, 1, 1, 'DRY-CRM-1L', 1, 'CTN12', 42.00, 42.00)",
            (extra_order_id,),
        )

        _insert_order(conn, pair_id, pair_conv_id, AS_OF - timedelta(days=1), line)
        pair_ts = datetime.combine(AS_OF - timedelta(days=1), time(NOON_HOUR, 5), tzinfo=TZ_MANILA)
        pair_order_id = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total, confirmed_at, created_at, updated_at) "
            "values (%s, %s, 'confirmed', 'text', %s, %s, %s, %s) returning id",
            (pair_id, pair_conv_id, Decimal("42.00"), pair_ts, pair_ts, pair_ts),
        ).fetchone()["id"]
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total) "
            "values (%s, 1, 1, 'DRY-CRM-1L', 1, 'CTN12', 42.00, 42.00)",
            (pair_order_id,),
        )

    by_id = {b.customer_id: b for b in store.load_buyers(db, AS_OF)}
    split_buyer = by_id[split_id]
    pair_buyer = by_id[pair_id]
    assert split_buyer.usual_gap_days == Decimal("7")
    assert not calc.is_quiet_buyer(split_buyer)
    assert pair_buyer.usual_gap_days is None
    assert not calc.is_quiet_buyer(pair_buyer)

    follow_up_ids = {f.customer_id for f in calc.follow_up_suggestions(list(by_id.values()), [], {}, {}, [], AS_OF)}
    assert split_id not in follow_up_ids
    assert pair_id not in follow_up_ids
