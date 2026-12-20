from datetime import date
from decimal import Decimal
import itertools
import os
from pathlib import Path
import uuid

import pytest

from geco_bot.team import lookups
from geco_bot.team.lookups import Ask, answer, find_account, find_product, resolve_period

AS_OF = date(2026, 12, 16)
TW = "10000000-0000-4000-8000-000000000002"
HF = "10000000-0000-4000-8000-000000000006"
KC = "10000000-0000-4000-8000-000000000001"
EVIDENCE = os.environ.get("LOOKUPS_EVIDENCE")
SQL_TEXT = "'; drop table products; --"
CHAT_IDS = itertools.count(-900000, -1)


def _run(db, sql, *params):
    with db.pool.connection() as conn:
        conn.execute(sql, params)


def _order(db, customer, status, when, currency, total, lines, version=1, order_version=None):
    order_id = str(uuid.uuid4())
    conversation = str(uuid.uuid4())
    _run(db, "insert into conversations (id, customer_id, telegram_chat_id) values (%s, %s, %s)", conversation, customer, next(CHAT_IDS))
    _run(
        db,
        "insert into orders (id, customer_id, conversation_id, status, source, version, currency, total, confirmed_at, created_at)"
        " values (%s, %s, %s, %s, 'text', %s, %s, %s, %s::timestamptz, %s::timestamptz)",
        order_id, customer, conversation, status, order_version or version, currency, total, when, when,
    )
    for number, line in enumerate(lines, 1):
        sku, qty, price = line[:3]
        line_version = line[3] if len(line) > 3 else version
        _run(
            db,
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
            " select %s, %s, %s, sku, %s, unit_code, %s, %s from products where sku = %s",
            order_id, line_version, number, qty, price, Decimal(qty) * Decimal(price), sku,
        )


@pytest.fixture
def seeded(db):
    _run(db, "delete from order_messages")
    _run(db, "delete from order_lines")
    _run(db, "delete from orders")
    _run(db, "update products set stock_qty = 3, min_stock = 15, cost = 20.00 where sku = 'DRY-OAT-1L'")
    _run(db, "update products set stock_qty = 4, cost = 6.00 where sku = 'DRY-EGG-30'")
    _run(db, "update products set active = false where sku = 'DRY-YOG-1K'")
    _order(db, TW, "fulfilled", "2026-11-05 10:00+08", "USD", "95.40", [("DRY-OAT-1L", 2, "28.50"), ("DRY-EGG-30", 4, "9.60")])
    _order(db, HF, "confirmed", "2026-11-12 09:00+08", "USD", "114.00", [("COF-ARB-1K", 5, "22.80")])
    _order(db, TW, "confirmed", "2026-11-25 09:00+08", "USD", "285.00", [("DRY-OAT-1L", 10, "28.50")])
    _order(db, TW, "confirmed", "2026-12-02 12:00+08", "USD", "210.00", [("DRY-OAT-1L", 4, "28.50"), ("DRY-EGG-30", 10, "9.60")])
    _order(db, HF, "confirmed", "2026-12-09 09:00+08", "USD", "122.56", [("COF-ARB-1K", 3, "22.80"), ("DRY-OAT-1L", 2, "27.08")])
    _order(db, HF, "confirmed", "2026-12-10 09:00+08", "USD", "27.08", [("DRY-OAT-1L", 50, "28.50", 1), ("DRY-OAT-1L", 1, "27.08", 2)], version=2)
    _order(db, KC, "confirmed", "2026-12-12 09:00+08", "PHP", "5000.00", [("DRY-EGG-30", 100, "50.00")])
    _order(db, HF, "confirmed", "2026-12-14 00:30+08", "USD", "22.80", [("COF-ARB-1K", 1, "22.80")])
    _order(db, TW, "confirmed", "2026-12-16 01:00+08", "USD", "19.20", [("DRY-EGG-30", 2, "9.60")])
    _order(db, TW, "cancelled", "2026-12-03 09:00+08", "USD", "999.00", [("DRY-OAT-1L", 7, "28.50")])
    _order(db, HF, "draft", "2026-12-04 09:00+08", "USD", "888.00", [("DRY-OAT-1L", 9, "28.50")])
    _run(db, "insert into offers (sku, discount_pct, starts_at, ends_at) values ('DRY-OAT-1L', 10, '2026-12-10 00:00+08', '2026-12-31 23:00+08')")
    _run(db, "insert into offers (sku, discount_pct, starts_at, ends_at) values ('DRY-OAT-1L', 50, '2026-11-01 00:00+08', '2026-11-30 23:00+08')")
    _run(db, "insert into offers (sku, discount_pct, starts_at, ends_at, active) values ('DRY-OAT-1L', 40, '2026-12-10 00:00+08', '2026-12-31 23:00+08', false)")
    _run(db, "insert into product_facts (sku, fact, value) values ('DRY-OAT-1L', 'halal', 'yes'), ('DRY-OAT-1L', 'gluten_free', 'unknown')")
    _run(db, "update customers set follow_ups_stopped_at = now() where id = %s", HF)
    _run(db, "insert into goals (kind) values ('opening')")
    _run(db, "insert into jobs (goal_id, agent, task, reason) select id, 'restock', 'restock', 'restock' from goals")
    _run(db, "insert into supplier_orders (job_id, supplier, status, decided_at, decided_by) select id, 'Dairy Co', 'sent', now(), gen_random_uuid() from jobs")
    _run(db, "insert into supplier_order_lines (supplier_order_id, sku, pack_size, drafted_packs, approved_packs) select id, 'DRY-OAT-1L', 12, 3, 3 from supplier_orders")
    return db


def ask(db, **fields):
    reply = answer(db, Ask(**fields), AS_OF)
    if EVIDENCE:
        with Path(EVIDENCE).open("a", encoding="utf-8") as handle:
            handle.write(f"### {fields}\n{reply.text}\nlinks: {reply.links}\nfollow_ups: {reply.follow_ups}\n\n")
    return reply.text


@pytest.mark.parametrize(
    ("period", "start", "end"),
    [
        ("today", date(2026, 12, 16), date(2026, 12, 16)),
        ("yesterday", date(2026, 12, 15), date(2026, 12, 15)),
        ("this_week", date(2026, 12, 14), date(2026, 12, 16)),
        ("last_week", date(2026, 12, 7), date(2026, 12, 13)),
        ("week_before_last", date(2026, 11, 30), date(2026, 12, 6)),
        ("this_month", date(2026, 12, 1), date(2026, 12, 16)),
        (None, date(2026, 12, 1), date(2026, 12, 16)),
        ("last_month", date(2026, 11, 1), date(2026, 11, 30)),
        ("same_month_last_year", date(2025, 12, 1), date(2025, 12, 31)),
        ("this_year", date(2026, 1, 1), date(2026, 12, 16)),
        ("last_year", date(2025, 1, 1), date(2025, 12, 31)),
        ("last_7_days", date(2026, 12, 10), date(2026, 12, 16)),
        ("last_30_days", date(2026, 11, 17), date(2026, 12, 16)),
        ("last_90_days", date(2026, 9, 18), date(2026, 12, 16)),
    ],
)
def test_named_periods(period, start, end):
    assert resolve_period(period, None, None, AS_OF)[:2] == (start, end)


def test_period_words():
    assert resolve_period("last_week", None, None, AS_OF)[2] == "From 7 to 13 December 2026 (last week)"
    assert resolve_period("last_month", None, None, AS_OF)[2] == "In November 2026 (last month)"
    assert resolve_period("this_month", None, None, AS_OF)[2] == "From 1 to 16 December 2026 (this month so far)"
    assert resolve_period("yesterday", None, None, AS_OF)[2] == "On 15 December 2026 (yesterday)"
    assert resolve_period("dates", "2026-11-03", "2026-11-10", AS_OF) == (date(2026, 11, 3), date(2026, 11, 10), "From 3 to 10 November 2026")


def test_sunday_week_runs_monday_to_sunday():
    sunday = date(2026, 12, 20)
    assert resolve_period("this_week", None, None, sunday)[:2] == (date(2026, 12, 14), sunday)
    assert resolve_period("last_week", None, None, sunday)[:2] == (date(2026, 12, 7), date(2026, 12, 13))


@pytest.mark.parametrize(
    ("start", "end", "question"),
    [
        ("banana", "2026-11-10", lookups.DATE_QUESTION),
        ("2026-11-03", "tomorrow", lookups.DATE_QUESTION),
        (None, "2026-11-10", lookups.DATE_QUESTION),
        (SQL_TEXT, SQL_TEXT, lookups.DATE_QUESTION),
        ("2026-11-10", "2026-11-03", "The start date is after the end date. Which days do you mean?"),
        ("2027-01-05", "2027-01-09", "Those days have not happened yet. Which days do you mean?"),
    ],
)
def test_bad_dates_ask_a_question(start, end, question):
    assert resolve_period("dates", start, end, AS_OF) == (None, None, question)


def test_end_after_as_of_is_cut_and_said():
    start, end, words = resolve_period("dates", "2026-12-10", "2027-01-31", AS_OF)
    assert (start, end) == (date(2026, 12, 10), AS_OF)
    assert words == "From 10 to 16 December 2026 (stopping at today, 16 December 2026, because later days have not happened yet)"


def test_start_only_runs_to_as_of():
    assert resolve_period("dates", "2026-11-01", None, AS_OF)[:2] == (date(2026, 11, 1), AS_OF)


def test_find_product_matches_in_order(seeded):
    assert find_product(seeded, "DRY-OAT-1L")[0]["sku"] == "DRY-OAT-1L"
    assert find_product(seeded, "oat milk 1l")[0]["sku"] == "DRY-OAT-1L"
    assert find_product(seeded, "free-range")[0]["sku"] == "DRY-EGG-30"
    assert find_product(seeded, "Oat Milk 1L")[0]["name"] == "Oat Milk 1L"


def test_find_product_several_and_none(seeded):
    assert find_product(seeded, "milk") == (None, 'Several products match "milk". Which one do you mean: Barista Almond Milk 1L, Oat Milk 1L, Barista Soy Milk 1L, Full Cream Fresh Milk 1L?')
    assert find_product(seeded, "cup")[1] == 'Several products match "cup". Which one do you mean: Kraft Double-Wall Hot Cup 12oz, Kraft Double-Wall Hot Cup 8oz, Clear PLA Cold Cup 16oz, Flat Strawless Cold Cup Lid 16oz, and 1 more?'
    assert find_product(seeded, "matcha latte") == (None, '"matcha latte" is not in our product list.')
    assert find_product(seeded, None) == (None, "Which product do you mean?")
    assert find_product(seeded, "x" * 200)[1] == f'"{"x" * 120}..." is not in our product list.'


def test_find_account_partial_and_several(seeded):
    assert find_account(seeded, "third wave")[0]["name"] == "Third Wave Roastery"
    assert find_account(seeded, "Harbo") == (None, 'Several Accounts match "Harbo". Which one do you mean: Harborfront Dining Co., Harbourline Hotel Manila?')
    assert find_account(seeded, "Nobody") == (None, '"Nobody" is not in our Accounts.')


def test_product_default_answer(seeded):
    assert ask(seeded, about="product", sku="Oat Milk 1L") == (
        "Here is what we have for Oat Milk 1L.\n"
        "- Stock: 3 x Carton of 12 in stock, minimum 15\n"
        "- Price: Café 28.50 USD, Restaurant Group 27.08 USD, Hotel Chain 25.65 USD\n"
        "- Offer: 10% off, 10 to 31 December 2026: Café 25.65 USD, Restaurant Group 24.37 USD, Hotel Chain 23.09 USD\n"
        "- Units sold: 17 x Carton of 12 in the last 30 days, 19 x Carton of 12 in the last 90 days"
    )


def test_product_single_figure_and_account_price(seeded):
    assert ask(seeded, about="product", sku="DRY-OAT-1L", details=["stock"]) == "Stock for Oat Milk 1L: 3 x Carton of 12 in stock, minimum 15."
    assert ask(seeded, about="product", sku="DRY-OAT-1L", details=["price"], account="third wave") == (
        "Here is what we have for Oat Milk 1L.\n"
        "- Price for Third Wave Roastery: Café 28.50 USD\n"
        "- Offer: 10% off, 10 to 31 December 2026: Café 25.65 USD"
    )


def test_product_cost_margin_and_missing_cost(seeded):
    assert ask(seeded, about="product", sku="DRY-OAT-1L", details=["cost_and_margin", "on_the_way", "facts"]) == (
        "Here is what we have for Oat Milk 1L.\n"
        "- Cost: 20.00 USD\n"
        "- Margin: Café 30%, Restaurant Group 26%, Hotel Chain 22%\n"
        "- On the way: 36 x Carton of 12\n"
        "- Halal: yes\n"
        "- Gluten free: not known\n"
        "- Contains nuts: not known"
    )
    assert ask(seeded, about="product", sku="COF-ARB-1K", details=["cost_and_margin"]) == "Cost for House Espresso Arabica Beans: not recorded, so the margin is not known."
    assert ask(seeded, about="product", sku="COF-ARB-1K", details=["on_the_way"]) == "On the way for House Espresso Arabica Beans: nothing ordered from suppliers."


def test_inactive_product_is_said_inactive(seeded):
    assert ask(seeded, about="product", sku="DRY-YOG-1K", details=["stock"]) == (
        "Here is what we have for Greek Strained Yogurt 1kg.\n- Status: Greek Strained Yogurt 1kg is inactive\n- Stock: 8 x Case of 6 in stock, minimum 0"
    )


def test_account_default_answer(seeded):
    assert ask(seeded, about="account", account="Third Wave Roastery") == (
        "Third Wave Roastery last ordered on 16 December 2026 (19.20 USD), and has 609.60 USD in 4 orders over the last 90 days.\n"
        "- Free-Range Large Eggs: 16 x Tray of 30 in the last 90 days\n"
        "- Oat Milk 1L: 16 x Carton of 12 in the last 90 days"
    )


def test_account_details(seeded):
    assert ask(seeded, about="account", account="harborfront", details=["tier", "last_order", "follow_ups"]) == (
        "Here is what we have for Harborfront Dining Co.\n"
        "- Tier: Restaurant Group\n"
        "- Last order: 14 December 2026 for 22.80 USD, 1 item\n"
        "- Last 90 days: 286.44 USD in 4 orders\n"
        "- Follow-ups: paused"
    )
    assert ask(seeded, about="account", account="Third Wave Roastery", details=["contact"]) == "Contact for Third Wave Roastery: see this Account's page for contact details."


def test_account_with_no_orders(seeded):
    assert ask(seeded, about="account", account="Morning Ritual Espresso") == "Morning Ritual Espresso has no orders on record.\n- Tier: Café"


def test_sales_total_never_adds_currencies(seeded):
    assert ask(seeded, about="sales", measure="sales", period="this_month") == "From 1 to 16 December 2026 (this month so far), we sold 5,000.00 PHP and 401.64 USD."
    assert ask(seeded, about="sales") == "From 1 to 16 December 2026 (this month so far), we sold 5,000.00 PHP and 401.64 USD."


def test_sales_leaves_out_cancelled_draft_and_old_versions(seeded):
    assert ask(seeded, about="sales", sku="DRY-OAT-1L", period="this_month") == "From 1 to 16 December 2026 (this month so far), we sold 195.24 USD for Oat Milk 1L."
    assert ask(seeded, about="sales", sku="DRY-OAT-1L", measure="units", period="this_month") == "From 1 to 16 December 2026 (this month so far), we sold 7 x Carton of 12 for Oat Milk 1L."
    assert ask(seeded, about="sales", measure="orders", period="this_month") == "From 1 to 16 December 2026 (this month so far), we had 6 orders."


def test_sales_follow_the_manila_date(seeded):
    assert ask(seeded, about="sales", period="this_week", group_by="day") == (
        "From 14 to 16 December 2026 (this week so far), here are the sales by day.\n- 14 December 2026: 22.80 USD\n- 16 December 2026: 19.20 USD"
    )
    assert ask(seeded, about="sales", period="today") == "On 16 December 2026 (today), we sold 19.20 USD."


def test_units_of_different_products_are_not_added(seeded):
    assert ask(seeded, about="sales", measure="units", period="this_month") == (
        "From 1 to 16 December 2026 (this month so far), these products are sold in different units, so I list them one by one instead of adding them.\n"
        "- Free-Range Large Eggs: 112 x Tray of 30\n- Oat Milk 1L: 7 x Carton of 12\n- House Espresso Arabica Beans: 4 x 1 kg Bag"
    )
    assert ask(seeded, about="sales", measure="units", category="dairy", period="this_month").startswith(
        "From 1 to 16 December 2026 (this month so far), these products are sold in different units, so I list them one by one instead of adding them for the dairy category."
    )


def test_sales_by_product_with_two_currencies(seeded):
    assert ask(seeded, about="sales", group_by="product", period="this_month") == (
        "From 1 to 16 December 2026 (this month so far), these are the highest products by sales, ranked within each currency.\n"
        "- Free-Range Large Eggs: 5,000.00 PHP\n- Oat Milk 1L: 195.24 USD\n- Free-Range Large Eggs: 115.20 USD\n- House Espresso Arabica Beans: 91.20 USD"
    )


def test_sales_ranking_limit_and_partial_note(seeded):
    assert ask(seeded, about="sales", group_by="product", period="last_month", limit=2) == (
        "In November 2026 (last month), these are the highest products by sales.\n"
        "- Oat Milk 1L: 342.00 USD\n- House Espresso Arabica Beans: 114.00 USD\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )
    assert ask(seeded, about="sales", group_by="product", period="last_month", limit=2, order="lowest").splitlines()[1] == "- Free-Range Large Eggs: 38.40 USD"


def test_sales_by_account_and_average_order(seeded):
    assert ask(seeded, about="sales", group_by="account", period="this_month") == (
        "From 1 to 16 December 2026 (this month so far), these are the highest Accounts by sales, ranked within each currency.\n"
        "- Kapé Corner: 5,000.00 PHP\n- Third Wave Roastery: 229.20 USD\n- Harborfront Dining Co.: 172.44 USD"
    )
    assert ask(seeded, about="sales", measure="average_order", account="Third Wave Roastery", period="this_month") == (
        "From 1 to 16 December 2026 (this month so far), the average order was 114.60 USD for Third Wave Roastery."
    )


def test_sales_by_month_and_week_with_dates(seeded):
    assert ask(seeded, about="sales", account="Third Wave Roastery", group_by="month", period="dates", start="2026-11-01", end="2027-03-31") == (
        "From 1 November to 16 December 2026 (stopping at today, 16 December 2026, because later days have not happened yet), here are the sales by month for Third Wave Roastery.\n"
        "- November 2026: 380.40 USD\n- December 2026: 229.20 USD\n"
        "- Note: the total for 1 November to 16 December 2026 may be partial: orders on record start in November 2026."
    )
    assert ask(seeded, about="sales", account="Third Wave Roastery", group_by="week", period="dates", start="2026-11-30", end="2026-12-16") == (
        "From 30 November to 16 December 2026, here are the sales by week for Third Wave Roastery.\n"
        "- 30 November to 6 December 2026: 210.00 USD\n- 14 to 20 December 2026: 19.20 USD"
    )


def test_sales_no_orders_in_period(seeded):
    assert ask(seeded, about="sales", period="last_year") == (
        "From 1 January to 31 December 2025 (last year), we had no sales.\n"
        "- Note: the total for 1 January to 31 December 2025 may be partial: orders on record start in November 2026."
    )


COMPARE_TW = (
    "In the first 16 days of December 2026, we sold 229.20 USD for Third Wave Roastery, up 133.80 USD (140%) compared with 95.40 USD in the first 16 days of November 2026.\n"
    "- Note: the total for 1 to 16 November 2026 may be partial: orders on record start in November 2026."
)


def test_comparison_of_an_unfinished_month(seeded):
    assert ask(seeded, about="sales", account="Third Wave Roastery", period="this_month", compare_to="last_month") == COMPARE_TW


def test_comparison_order_is_decided_by_dates(seeded):
    assert ask(seeded, about="sales", account="Third Wave Roastery", period="last_month", compare_to="this_month") == COMPARE_TW


def test_comparison_of_the_same_period_is_a_single_answer(seeded):
    assert ask(seeded, about="sales", period="last_week", compare_to="last_week") == ask(seeded, about="sales", period="last_week")
    assert ask(seeded, about="sales", period="dates", compare_to="dates", start="2026-12-07", end="2026-12-13") == (
        "From 7 to 13 December 2026, we sold 5,000.00 PHP and 149.64 USD."
    )


def test_comparison_of_an_unfinished_week_and_zero_earlier_figure(seeded):
    assert ask(seeded, about="sales", period="this_week", compare_to="last_week") == (
        "In the first 3 days (14 to 16 December 2026), we sold 42.00 USD, down 80.56 USD (66%) compared with 122.56 USD in the first 3 days (7 to 9 December 2026)."
    )
    assert ask(seeded, about="sales", account="Kapé Corner", period="this_month", compare_to="last_month").startswith(
        "In the first 16 days of December 2026, we sold 5,000.00 PHP for Kapé Corner, up 5,000.00 PHP compared with 0.00 PHP in the first 16 days of November 2026."
    )


def test_comparison_of_finished_periods_with_several_rows(seeded):
    assert ask(seeded, about="sales", group_by="product", period="last_month", compare_to="week_before_last") == (
        "Here is the comparison: 30 November to 6 December 2026 (the week before last) against November 2026 (last month).\n"
        "- Oat Milk 1L: 114.00 USD against 342.00 USD, down 228.00 USD (67%)\n"
        "- Free-Range Large Eggs: 96.00 USD against 38.40 USD, up 57.60 USD (150%)\n"
        "- House Espresso Arabica Beans: 0.00 USD against 114.00 USD, down 114.00 USD (100%)\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )


def test_ranking_by_cost_and_margin_leaves_out_unrecorded(seeded):
    assert ask(seeded, about="product_ranking", rank_by="cost") == (
        "These are the 2 products with the highest cost.\n- Oat Milk 1L: 20.00 USD\n- Free-Range Large Eggs: 6.00 USD\n- 37 products left out because no cost is recorded."
    )
    assert ask(seeded, about="product_ranking", rank_by="margin", order="lowest", limit=1) == (
        "The product with the lowest margin, using the Café tier price, is Oat Milk 1L: 30%.\n- 37 products left out because no margin is recorded."
    )


def test_ranking_by_price_stock_and_units(seeded):
    assert ask(seeded, about="product_ranking", rank_by="price", limit=2) == (
        "These are the 2 products with the highest price, using the Café tier price.\n- Extra Virgin Olive Oil 1L: 78.00 USD\n- Ceremonial Uji Matcha Powder: 68.00 USD"
    )
    assert ask(seeded, about="product_ranking", rank_by="stock", order="lowest", limit=2) == (
        "These are the 2 products with the lowest stock.\n- Oat Milk 1L: 3 x Carton of 12\n- Free-Range Large Eggs: 4 x Tray of 30"
    )
    assert ask(seeded, about="product_ranking", rank_by="units_sold", limit=2) == (
        "These are the 2 products with the highest units sold in the last 30 days.\n- Free-Range Large Eggs: 112 x Tray of 30\n- Oat Milk 1L: 17 x Carton of 12"
    )


def test_ranking_by_sales_uses_this_month(seeded):
    assert ask(seeded, about="product_ranking", rank_by="sales", limit=1) == (
        "From 1 to 16 December 2026 (this month so far), these are the highest products by sales, ranked within each currency.\n- Free-Range Large Eggs: 5,000.00 PHP\n- Oat Milk 1L: 195.24 USD\n- And 2 more."
    )


def test_missing_fields_get_a_question_or_a_default(seeded):
    assert ask(seeded, about="product") == "Which product do you mean?"
    assert ask(seeded, about="account") == "Which Account do you mean?"
    assert ask(seeded, about="product_ranking") == "What should I rank the products by: stock, price, cost, margin, units sold or sales?"
    assert ask(seeded, about="sales", period="dates") == lookups.DATE_QUESTION
    assert ask(seeded, about="topic", topic="low_stock").startswith("That is not a product")


def test_follow_ups_and_links(seeded):
    reply = answer(seeded, Ask(about="product", sku="DRY-OAT-1L"), AS_OF)
    assert reply.links == ["/inventory"]
    assert reply.follow_ups == ["How many Oat Milk 1L did we sell last month?", "What is the margin on Oat Milk 1L?"]
    assert all(len(q) <= 60 for q in reply.follow_ups)


@pytest.mark.parametrize("field", ["sku", "account", "category"])
def test_sql_characters_in_every_name_field(seeded, field):
    for kind in ({"about": "sales"}, {"about": "product"}, {"about": "account"}):
        reply = ask(seeded, **kind, **{field: SQL_TEXT})
        assert reply.startswith(("Which", '"', "Several")) or "not in" in reply or reply.startswith("From")
    assert ask(seeded, about="sales", **{field: "%%%"}).startswith("Which")
    with seeded.pool.connection() as conn:
        assert conn.execute("select count(*) as n from products").fetchone()["n"] == 40


def test_sql_characters_in_dates_and_unknown_names(seeded):
    assert ask(seeded, about="sales", period="dates", start=SQL_TEXT, end=SQL_TEXT) == lookups.DATE_QUESTION
    assert ask(seeded, about="product", sku=SQL_TEXT) == f'"{SQL_TEXT}" is not in our product list.'
    assert ask(seeded, about="sales", category=SQL_TEXT) == f'"{SQL_TEXT}" is not in our product categories.'


OAT = "DRY-OAT-1L"


def test_a_tier_price_of_zero_has_no_margin_and_the_rankings_still_work(seeded):
    _run(seeded, "update tier_prices set unit_price = 0 where sku = %s and tier_id = 1", OAT)
    assert ask(seeded, about="product", sku=OAT, details=["cost_and_margin"]) == (
        "Here is what we have for Oat Milk 1L.\n- Cost: 20.00 USD\n- Margin: Café not known, Restaurant Group 26%, Hotel Chain 22%"
    )
    assert ask(seeded, about="product_ranking", rank_by="margin", order="lowest", limit=1) == (
        "The product with the lowest margin, using the Café tier price, is Free-Range Large Eggs: 38%.\n- 38 products left out because no margin is recorded."
    )
    assert ask(seeded, about="product_ranking", rank_by="stock", order="lowest", limit=2).splitlines()[1] == "- Oat Milk 1L: 3 x Carton of 12"
    assert ask(seeded, about="product_ranking", rank_by="price", order="lowest", limit=1) == (
        "The product with the lowest price, using the Café tier price, is Oat Milk 1L: 0.00 USD."
    )


def test_an_offer_price_is_shown_only_when_the_bot_would_charge_it(seeded):
    _run(seeded, "update products set cost = 22.00 where sku = %s", OAT)
    assert ask(seeded, about="product", sku=OAT, details=["price"]).splitlines()[2] == "- Offer: 10% off, 10 to 31 December 2026: Café 25.65 USD, Restaurant Group 24.37 USD"
    _run(seeded, "update products set cost = 26.00 where sku = %s", OAT)
    assert ask(seeded, about="product", sku=OAT, details=["price"]) == "Price for Oat Milk 1L: Café 28.50 USD, Restaurant Group 27.08 USD, Hotel Chain 25.65 USD."
    _run(seeded, "update products set cost = null where sku = %s", OAT)
    assert "Offer" not in ask(seeded, about="product", sku=OAT, details=["price"])


def test_an_offer_for_accounts_with_few_orders_is_still_shown(seeded):
    _run(seeded, "update offers set min_completed_orders = 5 where discount_pct = 10")
    assert ask(seeded, about="product", sku=OAT, details=["price"], account="third wave").splitlines()[2] == (
        "- Offer: 10% off, 10 to 31 December 2026, for Accounts with at least 5 completed orders: Café 25.65 USD"
    )


def test_an_offer_is_shown_only_while_it_is_running(seeded):
    _run(seeded, "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, 8, '2026-11-10 00:00+08', '2026-12-16 00:00+08')", OAT)
    _run(seeded, "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, 9, '2026-12-17 00:00+08', '2026-12-31 00:00+08')", OAT)
    _run(seeded, "insert into offers (sku, discount_pct, starts_at, ends_at) values (%s, 11, '2026-12-15 00:00+08', '2026-12-20 00:00+08')", OAT)
    offers = [line for line in ask(seeded, about="product", sku=OAT, details=["price"]).splitlines() if line.startswith("- Offer")]
    assert offers == [
        "- Offer: 10% off, 10 to 31 December 2026: Café 25.65 USD, Restaurant Group 24.37 USD, Hotel Chain 23.09 USD",
        "- Offer: 11% off, 15 to 19 December 2026: Café 25.37 USD, Restaurant Group 24.10 USD, Hotel Chain 22.83 USD",
    ]


def test_units_sold_are_never_added_across_units(seeded):
    _order(seeded, TW, "confirmed", "2026-12-12 10:00+08", "USD", "85.50", [(OAT, 3, "28.50")])
    _run(seeded, "update order_lines set unit_code = 'BTL' where sku = %s and quantity = 3", OAT)
    assert ask(seeded, about="product", sku=OAT, details=["sales"]) == (
        "Units sold for Oat Milk 1L: 3 x Bottle and 17 x Carton of 12 in the last 30 days, 3 x Bottle and 19 x Carton of 12 in the last 90 days."
    )
    assert ask(seeded, about="product_ranking", rank_by="units_sold", limit=4) == (
        "These are the 3 products with the highest units sold in the last 30 days.\n- Free-Range Large Eggs: 112 x Tray of 30\n- Oat Milk 1L: 17 x Carton of 12\n"
        "- House Espresso Arabica Beans: 4 x 1 kg Bag\n- Oat Milk 1L: 3 x Bottle"
    )
    assert ask(seeded, about="product", sku="COF-ARB-1K", details=["sales"]).startswith("Units sold for House Espresso Arabica Beans: 4 x 1 kg Bag in the last 30 days")
    assert ask(seeded, about="product", sku="DRY-SOY-1L", details=["sales"]) == "Units sold for Barista Soy Milk 1L: 0 x Carton of 12 in the last 30 days, 0 x Carton of 12 in the last 90 days."


def test_a_ranking_never_ranks_one_currency_against_another(seeded):
    assert ask(seeded, about="sales", group_by="account", period="this_month", limit=1) == (
        "From 1 to 16 December 2026 (this month so far), these are the highest Accounts by sales, ranked within each currency.\n"
        "- Kapé Corner: 5,000.00 PHP\n- Third Wave Roastery: 229.20 USD\n- And 1 more."
    )
    assert ask(seeded, about="sales", group_by="account", period="this_month", limit=1, order="lowest").splitlines()[1:] == [
        "- Kapé Corner: 5,000.00 PHP", "- Harborfront Dining Co.: 172.44 USD", "- And 1 more."
    ]


def test_dates_that_run_past_today_are_compared_day_for_day(seeded):
    assert ask(seeded, about="sales", account="Third Wave Roastery", period="dates", start="2026-12-01", end="2026-12-31", compare_to="last_month") == COMPARE_TW


def test_compare_to_without_a_period_compares_this_month_so_far(seeded):
    assert ask(seeded, about="sales", account="Third Wave Roastery", compare_to="last_month") == COMPARE_TW


def test_on_the_way_for_an_inactive_product(seeded):
    yogurt = "Here is what we have for Greek Strained Yogurt 1kg.\n- Status: Greek Strained Yogurt 1kg is inactive\n- On the way: "
    assert ask(seeded, about="product", sku="DRY-YOG-1K", details=["on_the_way"]) == yogurt + "nothing ordered from suppliers"
    _run(seeded, "insert into supplier_order_lines (supplier_order_id, sku, pack_size, drafted_packs, approved_packs) select id, 'DRY-YOG-1K', 6, 2, 2 from supplier_orders")
    assert ask(seeded, about="product", sku="DRY-YOG-1K", details=["on_the_way"]) == yogurt + "12 x Case of 6"


def _resolves_to(found, sku, label):
    product, problem = found
    return (product is not None and product["sku"] == sku) or (problem.startswith("Several") and label in problem)


def test_every_seeded_alias_finds_its_own_product_or_asks_which_one(seeded):
    with seeded.pool.connection() as conn:
        products = conn.execute("select sku, name, aliases from products order by sku").fetchall()
    assert sum(len(p["aliases"]) for p in products) > 40
    for product in products:
        for alias in product["aliases"]:
            for text in (alias, f"{alias}?", alias.upper(), f"  {alias}  "):
                assert _resolves_to(find_product(seeded, text), product["sku"], product["name"]), (text, product["sku"])


def test_names_are_matched_after_one_normalising_step(seeded):
    assert find_product(seeded, "espresso beans")[0]["name"] == "House Espresso Arabica Beans"
    assert find_product(seeded, "Oat  Milk 1L?")[0]["sku"] == OAT
    assert find_product(seeded, "dry-oat-1l!")[0]["sku"] == OAT
    assert find_account(seeded, "third wave?")[0]["name"] == "Third Wave Roastery"
    assert ask(seeded, about="sales", category="Dairy?", period="last_year").startswith("From 1 January to 31 December 2025 (last year), we had no sales for the dairy category")
    assert find_product(seeded, "???") == (None, "Which product do you mean?")
    assert find_account(seeded, "  - ") == (None, "Which Account do you mean?")


def test_sales_single_winner_sentence_and_tie(seeded):
    assert ask(seeded, about="sales", group_by="product", period="last_month", limit=1) == (
        "In November 2026 (last month), the product with the highest sales was Oat Milk 1L: 342.00 USD.\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )
    assert ask(seeded, about="sales", group_by="category", period="last_month", limit=1, order="lowest") == (
        "In November 2026 (last month), the category with the lowest sales was coffee tea: 114.00 USD.\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )
    assert ask(seeded, about="sales", group_by="account", sku="DRY-OAT-1L", period="last_month", limit=1) == (
        "In November 2026 (last month), the Account with the highest sales for Oat Milk 1L was Third Wave Roastery: 342.00 USD.\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )
    _order(seeded, HF, "confirmed", "2026-11-20 09:00+08", "USD", "228.00", [("COF-ARB-1K", 10, "22.80")])
    assert ask(seeded, about="sales", group_by="product", period="last_month", limit=1) == (
        "In November 2026 (last month), these are tied for the highest sales.\n"
        "- House Espresso Arabica Beans: 342.00 USD\n"
        "- Oat Milk 1L: 342.00 USD\n"
        "- Note: the total for 1 to 30 November 2026 may be partial: orders on record start in November 2026."
    )


def test_sales_limit_five_omits_more_while_no_limit_keeps_it(seeded):
    _order(
        seeded,
        TW,
        "confirmed",
        "2026-11-08 09:00+08",
        "USD",
        "60.00",
        [("DRY-ALM-1L", 1, "20.00"), ("DRY-SOY-1L", 1, "20.00"), ("DRY-WHL-1L", 1, "20.00")],
    )
    limited = ask(seeded, about="sales", group_by="product", period="last_month", limit=5)
    unlimited = ask(seeded, about="sales", group_by="product", period="last_month")
    assert "And " not in limited
    assert "- And 1 more." in unlimited
    _order(
        seeded,
        TW,
        "confirmed",
        "2026-12-08 09:00+08",
        "USD",
        "60.00",
        [("DRY-ALM-1L", 1, "20.00"), ("DRY-SOY-1L", 1, "20.00"), ("DRY-WHL-1L", 1, "20.00")],
    )
    two_currencies = ask(seeded, about="sales", group_by="product", period="this_month", limit=2)
    assert "- And 4 more." in two_currencies


@pytest.mark.parametrize("group", ["account", "category", "product"])
def test_sales_mixed_units_with_limit_one_keeps_and_more(seeded, group):
    reply = ask(seeded, about="sales", measure="units", group_by=group, period="this_month", limit=1)
    assert "- And 2 more." in reply


def test_sales_clamped_limits_keep_and_more_while_limit_ten_omits_it(seeded):
    with seeded.pool.connection() as conn:
        skus = [r["sku"] for r in conn.execute("select sku from products where sku like 'DRY-%' or sku like 'COF-%' order by sku limit 12").fetchall()]
    for i, sku in enumerate(skus):
        _order(seeded, TW, "confirmed", "2026-11-10 09:00+08", "USD", "10.00", [(sku, 1, str(10 + i))])
    for limit in (0, -1, 100):
        reply = ask(seeded, about="sales", group_by="product", measure="orders", period="last_month", limit=limit)
        assert "- And " in reply and " more." in reply, (limit, reply)
    exact_ten = ask(seeded, about="sales", group_by="product", measure="orders", period="last_month", limit=10)
    assert "- And " not in exact_ten


def test_twelve_tied_products_cap_at_ten_and_say_two_more(seeded):
    with seeded.pool.connection() as conn:
        skus = [r["sku"] for r in conn.execute("select sku from products where active order by sku limit 12").fetchall()]
    _run(seeded, "update tier_prices set unit_price = 999.00 where tier_id = 1 and sku = any(%s)", skus)
    ranking_reply = ask(seeded, about="product_ranking", rank_by="price", limit=1)
    ranking_lines = ranking_reply.splitlines()
    assert ranking_lines[0] == "These are the 12 products with the highest price, using the Café tier price."
    assert len([line for line in ranking_lines if line.startswith("- ") and "999.00 USD" in line]) == 10
    assert ranking_lines[-1] == "- And 2 more."

    _run(seeded, "delete from order_lines")
    _run(seeded, "delete from orders")
    for sku in skus:
        _order(seeded, TW, "confirmed", "2026-12-11 09:00+08", "USD", "10.00", [(sku, 1, "10.00")])
    sales_reply = ask(seeded, about="sales", group_by="product", period="this_month", limit=1)
    sales_lines = sales_reply.splitlines()
    assert sales_lines[0] == "From 1 to 16 December 2026 (this month so far), these are tied for the highest sales."
    assert len([line for line in sales_lines if line.startswith("- ") and "10.00 USD" in line]) == 10
    assert sales_lines[11] == "- And 2 more."


def test_ranking_one_row_and_tie_with_limit_one(seeded):
    assert ask(seeded, about="product_ranking", rank_by="price", limit=1) == (
        "The product with the highest price, using the Café tier price, is Extra Virgin Olive Oil 1L: 78.00 USD."
    )
    _run(seeded, "update tier_prices set unit_price = 78.00 where tier_id = 1 and sku = 'COF-MAT-1K'")
    assert ask(seeded, about="product_ranking", rank_by="price", limit=1) == (
        "These are the 2 products with the highest price, using the Café tier price.\n"
        "- Ceremonial Uji Matcha Powder: 78.00 USD\n"
        "- Extra Virgin Olive Oil 1L: 78.00 USD"
    )


def test_no_sales_comparison_wording(seeded):
    reply = answer(seeded, Ask(about="sales", period="today", compare_to="yesterday"), date(2026, 12, 20)).text
    assert reply == "On 20 December 2026 (today), we had no sales. On 19 December 2026 (yesterday), we had none either."
