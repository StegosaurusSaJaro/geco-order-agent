from datetime import date
from decimal import Decimal
import re

import pytest

from conftest import REPO, scalar
from geco_bot.team import agents, answers, calc, context, runner, snapshot, store
from test_team_sql import staff_call
from test_team_store import AS_OF, _seed_prototype

SAMPLE_SQL_FILES = (REPO / "supabase/capstone_sample.sql", REPO / "supabase/capstone_orders.sql")
SAMPLE_DAY = date(2026, 12, 22)
SAMPLE_SKU = "COF-ARB-1K"


def _load_sample_files(db):
    with db.pool.connection() as conn:
        for path in SAMPLE_SQL_FILES:
            conn.execute(path.read_text(encoding="utf-8"))


def _insert_question_turn(db, staff_text: str, reply: str) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "insert into goals (kind, staff_text, reply, reply_view, answered_at, finished_at) "
            "values ('question', %s, %s, %s::jsonb, now(), now()) returning id",
            (staff_text, reply, '{"advice_only": true, "items": [], "missed_work": [], "refused_items": []}'),
        ).fetchone()
    return row["id"]


def test_database_beats_chat_running_low(db):
    _seed_prototype(db)
    _insert_question_turn(db, "What is running low?", "Fresh Milk DRY-WHL-1L stock is 999 right now.")

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 17 where sku = 'DRY-WHL-1L'")

    question_text = answers.SUGGESTED_QUESTIONS["running_low"]
    goal_id = staff_call(db, "select create_goal('question', %s, %s)", question_text, question_text)
    result = runner.handle_goal(db, goal_id, AS_OF)

    assert "17" in result["reply"] or "30" in result["reply"]
    assert "999" not in result["reply"]


@pytest.mark.parametrize("text", list(answers.SUGGESTED_QUESTIONS.values()))
def test_suggested_question_makes_no_ai_call(db, monkeypatch, text):
    _seed_prototype(db)

    def fail_invoke(*args, **kwargs):
        raise AssertionError("AI must not be called")

    async def fail_adk(*args, **kwargs):
        raise AssertionError("AI must not be called")

    monkeypatch.setattr(agents, "invoke_llm", fail_invoke)
    monkeypatch.setattr(agents, "_run_adk", fail_adk)

    goal_id = staff_call(db, "select create_goal('question', %s, %s)", text, text)
    result = runner.handle_goal(db, goal_id, AS_OF)

    assert result["reply"]
    assert result["reply_view"]["advice_only"] is True
    assert scalar(db, "select count(*) from jobs") == 0


def test_why_amount_needs_one_product(db):
    _seed_prototype(db)
    inputs = store.load_team_inputs(db, AS_OF)

    reply, reply_view = answers.answer_why_amount(inputs, AS_OF, staff_text="Why this many Whipping Cream?")
    assert "Whipping Cream" in reply or "DRY-CRM-1L" in reply
    assert "30" in reply
    assert "10" in reply
    assert "6" in reply
    assert "2" in reply
    assert reply_view["advice_only"] is True

    unknown_reply, _ = answers.answer_why_amount(inputs, AS_OF, staff_text="Why this many Unicorn Dust?")
    assert "Unicorn Dust" not in unknown_reply
    assert "?" in unknown_reply or "which" in unknown_reply.lower()

    ambiguous_reply, _ = answers.answer_why_amount(inputs, AS_OF, staff_text="Why this many milk?")
    assert "?" in ambiguous_reply or "which" in ambiguous_reply.lower()


def test_suggested_prepare_keeps_do_all_working(db):
    _seed_prototype(db)
    question_text = answers.SUGGESTED_QUESTIONS["prepare"]
    question_id = staff_call(db, "select create_goal('question', %s, %s)", question_text, question_text)
    question_result = runner.handle_goal(db, question_id, AS_OF)

    crm_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )

    goal_id = staff_call(db, "select create_goal('goal', %s, null, %s::text[])", "Do all", [crm_item])
    goal_result = runner.handle_goal(db, goal_id, AS_OF)

    assert goal_result["reply_view"]["advice_only"] is False
    assert len(goal_result["job_ids"]) == 1
    with db.pool.connection() as conn:
        job = conn.execute("select agent, task from jobs where id = %s", (goal_result["job_ids"][0],)).fetchone()
    assert job["agent"] == "restock"
    assert job["task"] == "restock:DRY-CRM-1L"


def test_advice_tap_keeps_plan_for_do_all(db):
    _seed_prototype(db)
    prepare_text = answers.SUGGESTED_QUESTIONS["prepare"]
    prepare_id = staff_call(db, "select create_goal('question', %s, %s)", prepare_text, prepare_text)
    prepare_result = runner.handle_goal(db, prepare_id, AS_OF)
    assert prepare_result["reply_view"]["key"] == "prepare"

    crm_item = next(
        item["item"]
        for item in prepare_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )

    progress_text = answers.SUGGESTED_QUESTIONS["progress"]
    progress_id = staff_call(db, "select create_goal('question', %s, %s)", progress_text, progress_text)
    progress_result = runner.handle_goal(db, progress_id, AS_OF)
    assert progress_result["reply_view"]["key"] == "progress"
    assert progress_result["reply_view"]["items"] == []

    goal_id = staff_call(db, "select create_goal('goal', %s, null, %s::text[])", "Do all", [crm_item])
    goal_result = runner.handle_goal(db, goal_id, AS_OF)

    assert goal_result["reply_view"]["advice_only"] is False
    assert len(goal_result["job_ids"]) == 1
    with db.pool.connection() as conn:
        job = conn.execute("select agent, task from jobs where id = %s", (goal_result["job_ids"][0],)).fetchone()
    assert job["agent"] == "restock"
    assert job["task"] == "restock:DRY-CRM-1L"


def test_why_amount_longer_name_wins():
    products = [
        calc.ProductStock(
            sku="DRY-OAT-1L",
            name="Oat Milk",
            stock_qty=Decimal("60"),
            min_stock=Decimal("20"),
            pack_size=12,
            supplier="Dairy Co",
            supplier_days=2,
            cost=Decimal("19.00"),
            on_the_way_qty=Decimal("0"),
            has_waiting_draft=False,
            sales_28d=Decimal("40"),
            weekly_sales=Decimal("10"),
        ),
        calc.ProductStock(
            sku="DRY-OAT-BAR",
            name="Oat Milk Barista",
            stock_qty=Decimal("5"),
            min_stock=Decimal("20"),
            pack_size=12,
            supplier="Dairy Co",
            supplier_days=2,
            cost=Decimal("22.00"),
            on_the_way_qty=Decimal("0"),
            has_waiting_draft=False,
            sales_28d=Decimal("40"),
            weekly_sales=Decimal("10"),
        ),
    ]
    inputs = store.TeamInputs(
        products=products,
        events=[],
        offers=[],
        tier_prices={},
        buyers=[],
        drafted_skus=set(),
        sent_customer_ids=set(),
    )

    reply, reply_view = answers.answer_why_amount(inputs, date(2026, 12, 13), staff_text="Why this many Oat Milk Barista?")
    assert "DRY-OAT-BAR" in reply
    assert "Oat Milk Barista" in reply
    assert reply_view["advice_only"] is True

    ambiguous_reply, _ = answers.answer_why_amount(inputs, date(2026, 12, 13), staff_text="Why this many Oat Milk and Oat Milk Barista?")
    assert "?" in ambiguous_reply or "which" in ambiguous_reply.lower()


def _make_reachable(db, customer_ids: list[str], start_chat_id: int = 300001) -> None:
    with db.pool.connection() as conn, conn.transaction():
        for offset, customer_id in enumerate(customer_ids):
            conn.execute(
                "update conversations set telegram_chat_id = %s where customer_id = %s::uuid",
                (start_chat_id + offset, customer_id),
            )


def test_default_plan_skips_unreachable_buyers(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    inputs = store.load_team_inputs(db, AS_OF)
    plan_view, _ = answers._build_default_plan(inputs, AS_OF)
    follow_up_targets = {item["target"] for item in plan_view["items"] if item["agent"] == "follow_up"}
    missed_follow_up_targets = {m["target"] for m in plan_view["missed_work"] if m["kind"] == "follow_up"}

    assert follow_up_targets == {buyer_ids["B1"]}
    assert missed_follow_up_targets == {buyer_ids["B1"]}


def test_offer_recipients_skips_unreachable_buyers(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    inputs = store.load_team_inputs(db, AS_OF)
    reply, _ = answers.answer_offer_recipients(inputs, AS_OF)

    assert "Corner Cafe" in reply
    for unreachable_name in ("Sunrise Bakery", "Tea House", "Night Diner"):
        assert unreachable_name not in reply


def _scripted_model(monkeypatch, decisions):
    prompts = []
    queue = list(decisions)

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        prompts.append(prompt)
        return queue.pop(0)

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    return prompts


def _ask(db, text):
    goal_id = staff_call(db, "select create_goal('question', %s)", text)
    return runner.handle_goal(db, goal_id, AS_OF)


def _reply(text, links=None):
    return context.ChatDecision(answer="reply", reply=text, links=links or [])


GOOD_REPLY = "Oat Milk has stock 60 and a minimum of 20."


def test_good_reply_is_shown_with_snapshot_in_prompt(db, monkeypatch):
    _seed_prototype(db)
    prompts = _scripted_model(monkeypatch, [_reply(GOOD_REPLY, ["/inventory"])])

    result = _ask(db, "how much oat milk do we have?")

    assert result["reply"] == GOOD_REPLY
    assert "Advice only" not in result["reply"]
    assert result["reply_view"]["links"] == [{"label": "Inventory", "href": "/inventory"}]
    assert snapshot.build_snapshot(db, AS_OF).text in prompts[0]
    assert len(prompts) == 1


def test_reply_with_number_not_in_snapshot_is_retried_with_reason(db, monkeypatch):
    _seed_prototype(db)
    prompts = _scripted_model(monkeypatch, [_reply("Oat Milk has stock 7777."), _reply(GOOD_REPLY)])

    result = _ask(db, "how much oat milk do we have?")

    assert result["reply"] == GOOD_REPLY
    assert len(prompts) == answers.MAX_REPLY_RETRIES + 1
    assert "Previous check failed" in prompts[1]
    assert "7777" in prompts[1]


def test_second_failure_gets_the_honest_line(db, monkeypatch):
    _seed_prototype(db)
    prompts = _scripted_model(monkeypatch, [_reply("Oat Milk has stock 7777."), _reply("Oat Milk has stock 8888.")])

    result = _ask(db, "how much oat milk do we have?")

    assert result["reply"] == answers.HONEST_REPLY
    assert "7777" not in result["reply"] and "8888" not in result["reply"]
    assert result["reply_view"]["key"] == "could_not_answer"
    assert result["reply_view"]["links"] == []
    assert len(prompts) == answers.MAX_REPLY_RETRIES + 1


@pytest.mark.parametrize(
    "bad_reply, named",
    [
        ("We also sell Coconut Milk with stock 60.", "Coconut"),
        ("The top Account is Maple Diner with 60 units.", "Maple"),
        ("Stock for DRY-XYZ-9L is 60.", "DRY-XYZ-9L"),
    ],
)
def test_reply_naming_unknown_product_or_account_is_refused(db, monkeypatch, bad_reply, named):
    _seed_prototype(db)
    prompts = _scripted_model(monkeypatch, [_reply(bad_reply), _reply(bad_reply)])

    result = _ask(db, "who is our top account?")

    assert result["reply"] == answers.HONEST_REPLY
    assert named in prompts[1]


def test_reply_naming_known_account_and_product_passes(db):
    _seed_prototype(db)
    snap = snapshot.build_snapshot(db, AS_OF)

    assert answers.check_reply("Corner Cafe orders Whipping Cream and Butter. Oat Milk is DRY-OAT-1L.", snap) is None


def test_thousands_separator_cannot_hide_a_number(db):
    _seed_prototype(db)
    snap = snapshot.build_snapshot(db, AS_OF)

    assert answers.check_reply("Oat Milk sold 6,000 units.", snap) is not None


def test_four_page_links_keep_three_and_unknown_route_is_dropped(db, monkeypatch):
    _seed_prototype(db)
    links = ["/nope", "/inventory", "/orders", "/offers", "/reports"]
    _scripted_model(monkeypatch, [_reply(GOOD_REPLY, links)])

    result = _ask(db, "where do I see this?")

    assert [item["href"] for item in result["reply_view"]["links"]] == ["/inventory", "/orders", "/offers"]
    assert len(result["reply_view"]["links"]) == answers.MAX_PAGE_LINKS


def test_every_page_link_route_exists_in_the_dashboard():
    app = REPO / "dashboard/app"
    for href in answers.PAGE_LINKS:
        assert (app / href.lstrip("/") / "page.tsx").is_file(), href


def test_event_question_is_answered_from_snapshot_events(db, monkeypatch):
    _seed_prototype(db)

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        assert "Christmas | dates 2026-12-25 to 2026-12-26" in prompt
        return _reply("Christmas runs from 2026-12-25 to 2026-12-26. Whipping Cream and Butter are affected.")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)

    result = _ask(db, "any upcoming holidays we need to prepare for?")

    assert "Christmas" in result["reply"]
    assert result["reply_view"]["advice_only"] is True


def test_change_request_gets_an_answer_and_changes_nothing(db, monkeypatch):
    _seed_prototype(db)
    _scripted_model(
        monkeypatch,
        [_reply("I cannot change that from chat. The minimum for Oat Milk is 20 now.", ["/inventory"])],
    )
    before = scalar(db, "select min_stock from products where sku = 'DRY-OAT-1L'")
    jobs_before = scalar(db, "select count(*) from jobs")

    result = _ask(db, "set oat milk minimum to 10")

    assert "20" in result["reply"]
    assert result["reply_view"]["links"] == [{"label": "Inventory", "href": "/inventory"}]
    assert scalar(db, "select min_stock from products where sku = 'DRY-OAT-1L'") == before
    assert scalar(db, "select count(*) from jobs") == jobs_before
    assert scalar(db, "select count(*) from supplier_orders") == 0


def test_reply_does_not_start_with_advice_only_text():
    for reply in (
        answers.point_to_button("Approve")[0],
        answers.ask_what_meant()[0],
        answers.cannot_help()[0],
        answers.ai_failure_reply()[0],
        answers.answer_prepare({"items": []})[0],
    ):
        assert "Advice only" not in reply


@pytest.mark.parametrize(
    "bad_reply",
    [
        "Oat Milk stock is seven thousand units.",
        "Oat Milk stock is 2 thousand units.",
        "Oat Milk costs about forty pesos a carton.",
        "Oat Milk stock is one hundred and five units.",
        "Maple Diner is our top Account with 60 units.",
        "Our top Account is Corner Bakery with 60 units.",
        "Oat Milk costs 5 for the Café tier.",
        "Christmas runs from 2026-12-31 to 2026-12-31.",
        "Oat Milk costs 28,5 for the Café tier and 60,5 units are in stock.",
        "Arabica Beans cost .",
        "Oat Milk minimum, stock 60.",
        "Oat Milk stock is two dozen.",
        "Oat Milk stock is seventy score.",
        "Oat Milk stock is a gross.",
        "Oat Milk stock is a couple.",
        "Oat Milk stock is 2k.",
        "Oat Milk stock is half of 60.",
        "Oat Milk stock is a third of 60.",
        "Oat Milk stock is \u00bd.",
        "Oat Milk stock is 1/2.",
        "Oat Milk discount ends 2027-02-01.",
        "Christmas runs from 2026-12-31 to 2026-12-25.",
        "Christmas runs from December 31.",
        "Oat Milk stock is 1 000.",
        "Oat Milk stock is 1.000.",
        "Oat Milk stock: ",
        "Oat Milk cost:",
        "Oat Milk discount ends FEBRUARY 20.",
        "Oat Milk discount ends february 20.",
        "Oat Milk discount ends 20 feb.",
        "Oat Milk discount ends 15 dec.",
        "We have 2026 units in stock.",
        "Total is 2027.",
        "Oat Milk stock is 60M.",
        "Oat Milk cost is 19m.",
        "Fresh Milk stock is 2B.",
        "Oat Milk stock is 60zz.",
        "Oat Milk stock is 5kg.",
        "Oat Milk stock is 1\u00a0000.",
        "Oat Milk stock is 1\u202f000.",
        "Oat Milk cost: **",
        "Oat Milk stock is a quarter of 60.",
    ],
)
def test_check_refuses_made_up_or_misplaced_values(db, bad_reply):
    _seed_prototype(db)
    snap = snapshot.build_snapshot(db, AS_OF)

    assert answers.check_reply(bad_reply, snap) is not None


@pytest.mark.parametrize(
    "good_reply",
    [
        "Oat Milk has stock 60 and a minimum of 20.",
        "The stock of Oat Milk is sixty and the minimum is twenty.",
        "Christmas runs from 2026-12-25 to 2026-12-26.",
        "We have no cost recorded for Arabica Beans.",
        "Corner Cafe orders Whipping Cream and Butter.",
        "Account Corner Cafe buys Whipping Cream. Yes, Hotel Chain prices are shown on the Inventory page.",
        "Oat Milk is out of stock.",
        "Oat Milk is the one with stock 60.",
        "Oat Milk stock: 60.",
        "Oat Milk: Stock: 60, Minimum: 20.",
        "Fresh Milk stock, 40.",
        "Fresh Milk is at 40, above the minimum.",
        "Oat Milk is above its minimum.",
        "Arabica Beans cost: not recorded.",
        "Christmas runs from December 25 to 26 December.",
        "Nothing is on the way from suppliers.",
        "Currently Oat Milk stock is 60.",
        "Based on the snapshot, Oat Milk stock is 60.",
        "Items running low: Oat Milk.",
        "Both Oat Milk and Fresh Milk are listed.",
        "Oat Milk stock is 60 and the minimum is 20.",
        "Christmas runs from Dec 25 to Dec 26.",
        "Christmas runs from DECEMBER 25 to 26 dec.",
        "Oat Milk cost: USD 19.",
        "Oat Milk cost: **19**.",
        "Oat Milk stock, currently 60.",
        "Oat Milk: low stock, restock needed.",
        "Oat Milk stock is 60, and 20 may be the minimum.",
        "Arabica Beans come in a 1 kg Bag, so 20kg is not a pack.",
        "Cocoa Powder sold 89 in the last 90 days, which is a quarter, and 81 in the last 30 days.",
        "Cocoa Powder sold 89 over the last quarter.",
    ],
)
def test_check_accepts_what_the_snapshot_holds(db, good_reply):
    _seed_prototype(db)
    snap = snapshot.build_snapshot(db, AS_OF)

    assert answers.check_reply(good_reply, snap) is None


def test_missing_value_is_written_as_not_recorded(db):
    _seed_prototype(db)
    db_text = snapshot.build_snapshot(db, AS_OF).text

    assert "not recorded" in db_text
    assert " none |" not in db_text.split("## Accounts")[0]


def test_plan_figures_the_model_was_shown_are_allowed(db):
    _seed_prototype(db)
    snap = snapshot.build_snapshot(db, AS_OF)
    inputs = store.load_team_inputs(db, AS_OF)
    plan = answers.plan_figures(inputs, AS_OF)
    reply = "Fresh Milk: expected sales 35, so order 2 packs."

    assert answers.check_reply(reply, snap) is not None
    assert answers.check_reply(reply, snap, plan) is None
    assert answers.check_reply("Oat Milk: expected sales 35.", snap, plan) is not None


def test_retry_that_switches_to_a_button_answer_is_kept(db, monkeypatch):
    _seed_prototype(db)
    _scripted_model(
        monkeypatch,
        [_reply("Approved order 999999."), context.ChatDecision(answer="point_to_button", button="Approve")],
    )

    result = _ask(db, "approve it")

    assert result["reply_view"]["key"] == "point_to_button"
    assert "Approve" in result["reply"]


def test_year_in_a_month_label_is_not_an_amount_on_the_last_year_snapshot(db):
    _load_sample_files(db)
    snap = snapshot.build_snapshot(db, SAMPLE_DAY)
    line = next(line for line in snap.text.splitlines() if line.startswith(f"SKU {SAMPLE_SKU} |"))
    name = line.split(" | ")[1]
    december = re.search(r"sold December 2025 (\S+)", line).group(1)

    assert answers.check_reply(f"{name} sold {december} in December 2025.", snap) is None
    assert answers.check_reply(f"In December 2025 {name} sold {december}.", snap) is None
    assert answers.check_reply("We have 2026 units in stock.", snap) is not None
    assert answers.check_reply(f"{name} sold 2025 units.", snap) is not None


@pytest.mark.parametrize(
    "template, named",
    [
        ("{name} sold 183 in March 2024.", "March 2024"),
        ("{name} sold 183 in December 2024.", "December 2024"),
        ("{name} sold Dec 7777 units.", "December 7777"),
        ("April 2025 units of {name} are in stock.", "April 2025"),
    ],
)
def test_month_and_year_the_snapshot_does_not_hold_is_refused(db, template, named):
    _load_sample_files(db)
    snap = snapshot.build_snapshot(db, SAMPLE_DAY)
    name = next(line for line in snap.text.splitlines() if line.startswith(f"SKU {SAMPLE_SKU} |")).split(" | ")[1]

    reason = answers.check_reply(template.format(name=name), snap)

    assert reason is not None
    assert "months that are not in the snapshot" in reason
    assert f"months that are not in the snapshot: {named}" in reason


def test_month_and_year_the_snapshot_holds_is_accepted_in_full_or_short_form(db):
    _load_sample_files(db)
    snap = snapshot.build_snapshot(db, SAMPLE_DAY)
    line = next(line for line in snap.text.splitlines() if line.startswith(f"SKU {SAMPLE_SKU} |"))
    name = line.split(" | ")[1]
    december = re.search(r"sold December 2025 (\S+)", line).group(1)
    november = re.search(r"sold November 2026 (\S+)", line).group(1)
    change = re.search(r"change (\S+)", line).group(1)

    assert answers.check_reply(f"{name} sold {december} in December 2025 and {november} in November 2026, a change of {change}.", snap) is None
    assert answers.check_reply(f"{name} sold {december} in Dec 2025.", snap) is None
    assert answers.check_reply(f"{name} sold {december} in DECEMBER 2025.", snap) is None


def test_year_alone_is_still_refused_as_an_amount(db):
    _load_sample_files(db)
    snap = snapshot.build_snapshot(db, SAMPLE_DAY)

    assert answers.check_reply("We have 2026 units in stock.", snap) is not None


BULLET_DAY = date(2026, 12, 19)


def _bullet_snapshot(db):
    _load_sample_files(db)
    return snapshot.build_snapshot(db, BULLET_DAY)


def _sales(snap, name):
    line = next(line for line in snap.text.splitlines() if line.startswith(f"{name} ("))
    match = re.search(r"\((.+?)\) \| total (\S+) (\S+) \| orders (\d+) \| Accounts that ordered (\d+)", line)
    return {"label": match.group(1), "total": match.group(2), "currency": match.group(3), "orders": match.group(4), "accounts": match.group(5)}


def _product(snap, sku):
    line = next(line for line in snap.text.splitlines() if line.startswith(f"SKU {sku} |"))
    fields = line.split(" | ")
    return {
        "name": fields[1],
        "stock": re.search(r"stock (\S+)", line).group(1),
        "minimum": re.search(r"minimum stock (\S+)", line).group(1),
    }


def test_bulleted_answer_with_true_figures_is_accepted(db):
    snap = _bullet_snapshot(db)
    month = _sales(snap, "this month so far")
    last = _sales(snap, "last month")
    year_ago = _sales(snap, "same month last year")
    reply = (
        f"Our records show {month['total']} {month['currency']} sold so far this month, ahead of last month.\n"
        f"- This month so far (December {BULLET_DAY.year}): {month['total']} {month['currency']} from {month['orders']} orders.\n"
        f"- Last month (November 2026): {last['total']} {last['currency']} from {last['orders']} orders and {last['accounts']} Accounts that ordered.\n"
        f"- Same month last year (December 2025): {year_ago['total']} {year_ago['currency']} from {year_ago['orders']} orders.\n"
        "Please see the Reports page."
    )

    assert answers.check_reply(reply, snap) is None


def test_bullets_about_stock_are_accepted(db):
    snap = _bullet_snapshot(db)
    cream = _product(snap, "DRY-CRM-1L")
    reply = (
        "Items with low stock:\n"
        f"- {cream['name']}: stock {cream['stock']} against a minimum stock of {cream['minimum']}.\n"
        "Please check items under their minimum stock."
    )

    assert answers.check_reply(reply, snap) is None


def test_a_bare_value_word_is_still_refused(db):
    snap = _bullet_snapshot(db)
    cream = _product(snap, "DRY-CRM-1L")["name"]

    assert answers.check_reply(f"{cream} stock.", snap) is not None
    assert answers.check_reply(f"{cream} cost.", snap) is not None
    assert answers.check_reply(f"- {cream} minimum.", snap) is not None


def test_a_total_on_another_periods_line_is_refused(db):
    snap = _bullet_snapshot(db)
    month = _sales(snap, "this month so far")
    last = _sales(snap, "last month")
    year_ago = _sales(snap, "same month last year")
    year = _sales(snap, "this year so far")

    wrong_month = answers.check_reply(f"- This month so far (December 2026): {last['total']} {last['currency']}.", snap)
    wrong_label = answers.check_reply(f"- In December 2026 we sold {last['total']} {last['currency']}.", snap)
    wrong_year = answers.check_reply(f"- Last year (2025): {year['total']} {year['currency']}.", snap)
    wrong_count = answers.check_reply(f"- Last month (November 2026): {year_ago['orders']} orders.", snap)
    right_total = answers.check_reply(f"- Last month (November 2026): {last['total']} {last['currency']}.", snap)

    assert wrong_month is not None and "this month so far" in wrong_month and last["total"] in wrong_month
    assert wrong_label is not None
    assert wrong_year is not None and "last year" in wrong_year
    assert wrong_count is not None
    assert right_total is None
    assert last["total"] != month["total"]


def test_a_figure_from_another_products_line_is_refused(db):
    snap = _bullet_snapshot(db)
    cream = _product(snap, "DRY-CRM-1L")
    butter = _product(snap, "DRY-BTR-250")
    assert cream["stock"] != butter["stock"]

    assert answers.check_reply(f"- {cream['name']}: stock {cream['stock']}.", snap) is None
    assert answers.check_reply(f"- {cream['name']}: stock {butter['stock']}.", snap) is not None


def test_a_figure_from_another_accounts_line_is_refused(db):
    snap = _bullet_snapshot(db)
    lines = [line for line in snap.text.split("## Accounts\n")[1].split("\n\n")[0].splitlines() if "90 day total" in line]
    first, second = lines[0].split(" | "), lines[1].split(" | ")
    total_one = first[4].removeprefix("90 day total ")
    total_two = second[4].removeprefix("90 day total ")
    assert total_one != total_two

    assert answers.check_reply(f"- {first[0]}: 90 day total {total_one}.", snap) is None
    assert answers.check_reply(f"- {first[0]}: 90 day total {total_two}.", snap) is not None


def test_an_invented_name_in_a_bullet_is_refused(db):
    snap = _bullet_snapshot(db)

    assert answers.check_reply("- Zorblax Ground Coffee: stock 3.", snap) is not None
    assert answers.check_reply("- Whipping Cream 35% 1L: stock 987654.", snap) is not None


def test_today_counts_are_accepted_and_a_wrong_count_is_refused(db):
    snap = _bullet_snapshot(db)
    held = re.search(r"orders held for review (\d+)", snap.text).group(1)
    wrong = str(int(held) + 1000)

    assert answers.check_reply(f"Today there are {held} orders held for review.", snap) is None
    assert answers.check_reply(f"Today there are {wrong} orders held for review.", snap) is not None


ONE_ACCOUNT = "Bistro Verde Group"
DOTTED_ACCOUNT = "Harborfront Dining Co."
THREE_ACCOUNTS = f"{ONE_ACCOUNT}, Harbourline Hotel Manila, {DOTTED_ACCOUNT}"


def _snapshot_with_today(db, *lines, rename=None):
    snap = _bullet_snapshot(db)
    text = re.sub(r"## Today\n.*?\n\n", "## Today\n" + "\n".join(lines) + "\n\n", snap.text, count=1, flags=re.S)
    if rename:
        text = text.replace(*rename)
    numbers = snap.numbers | answers.extract_numbers("\n".join(lines))
    return snapshot.Snapshot(text=text, numbers=numbers, skus=snap.skus, product_names=snap.product_names, account_names=snap.account_names)


def _today(db, questions=("open Buyer questions 2", ONE_ACCOUNT), held=("orders held for review 3", THREE_ACCOUNTS)):
    return _snapshot_with_today(
        db,
        "supplier orders waiting for Staff 0",
        f"{questions[0]} | Accounts {questions[1]}",
        f"{held[0]} | Accounts {held[1]}",
        "answers waiting to be confirmed 20",
    )


@pytest.mark.parametrize("count", ["1", "3"])
@pytest.mark.parametrize(
    "template",
    [
        "There are {count} open Buyer questions in our records, from {name}.",
        "Please review the {count} open Buyer questions from {name} first.",
    ],
)
def test_a_today_count_that_lists_one_account_is_accepted_in_a_sentence_naming_it(db, count, template):
    snap = _today(db, questions=(f"open Buyer questions {count}", ONE_ACCOUNT))

    assert answers.check_reply(template.format(count=count, name=ONE_ACCOUNT), snap) is None


@pytest.mark.parametrize("name", [DOTTED_ACCOUNT, "Salt, Pepper and Co.", "Fish and Chips"])
def test_a_today_count_for_one_account_works_when_the_name_has_a_dot_a_comma_or_and(db, name):
    snap = _snapshot_with_today(
        db,
        f"open Buyer questions 2 | Accounts {name}",
        rename=("Saffron & Salt Kitchens", name),
    )

    assert answers.check_reply(f"There are 2 open Buyer questions from {name}", snap) is None
    assert answers.check_reply(f"There are 2 open Buyer questions from {name}.", snap) is None
    assert answers.check_reply(f"There are 2 orders held for review from {name}", snap) is not None
    assert answers.check_reply(f"There is $2 open from {name}", snap) is not None
    assert answers.check_reply(f"There are 2 kg from {name}", snap) is not None
    assert answers.check_reply(f"There are 2 open Buyer questions from {name}, 2 in total", snap) is not None


@pytest.mark.parametrize("count", ["1", "2", "3"])
@pytest.mark.parametrize(
    "phrase",
    ["{n} open Buyer questions", "{n} open questions", "{n} Buyer questions", "**{n}** open Buyer questions", "{n} open buyer questions"],
)
def test_the_ordinary_ways_to_say_open_questions_are_accepted(db, count, phrase):
    snap = _today(db, questions=(f"open Buyer questions {count}", ONE_ACCOUNT))
    word = {"1": "one", "2": "two", "3": "three"}[count]
    noun = "question" if count == "1" else "questions"
    for number in (count, word):
        text = phrase.format(n=number).replace("questions", noun)
        assert answers.check_reply(f"{ONE_ACCOUNT} has {text}.", snap) is None
        assert answers.check_reply(f"There are {text}, from {ONE_ACCOUNT}.", snap) is None


@pytest.mark.parametrize("count", ["1", "2", "3"])
@pytest.mark.parametrize(
    "phrase",
    ["{n} orders held for review", "{n} held orders", "{n} orders on hold", "{n} orders held", "**{n}** orders held for review"],
)
def test_the_ordinary_ways_to_say_held_orders_are_accepted(db, count, phrase):
    snap = _today(db, held=(f"orders held for review {count}", ONE_ACCOUNT))
    word = {"1": "one", "2": "two", "3": "three"}[count]
    noun = "order" if count == "1" else "orders"
    for number in (count, word):
        text = phrase.format(n=number).replace("orders", noun)
        assert answers.check_reply(f"{ONE_ACCOUNT} has {text}.", snap) is None


def test_bullets_that_give_the_count_and_the_account_are_accepted(db):
    snap = _today(db, questions=("open Buyer questions 3", ONE_ACCOUNT), held=("orders held for review 1", ONE_ACCOUNT))

    assert answers.check_reply(f"- **{ONE_ACCOUNT}**: 3 open Buyer questions\n- **{ONE_ACCOUNT}**: 1 order held for review", snap) is None
    assert answers.check_reply(f"* {ONE_ACCOUNT} - 3 open questions\n* {ONE_ACCOUNT} - 1 held order", snap) is None


def test_a_count_of_one_today_line_is_refused_as_the_count_of_another_line(db):
    snap = _today(db, questions=("open Buyer questions 2", ONE_ACCOUNT), held=("orders held for review 3", ONE_ACCOUNT))

    assert answers.check_reply(f"{ONE_ACCOUNT} has 3 open Buyer questions.", snap) is not None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 2 orders held for review.", snap) is not None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 3 open Buyer questions and 2 orders held for review.", snap) is not None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 2 open Buyer questions and 3 orders held for review.", snap) is None


def test_a_one_account_count_is_refused_when_the_other_line_lists_several(db):
    snap = _today(
        db,
        questions=("open Buyer questions 1", ONE_ACCOUNT),
        held=("orders held for review 5", f"{ONE_ACCOUNT}, {DOTTED_ACCOUNT}"),
    )

    assert answers.check_reply(f"{ONE_ACCOUNT} has 1 order held for review.", snap) is not None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 5 orders held for review.", snap) is not None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 1 open Buyer question.", snap) is None


@pytest.mark.parametrize(
    "reply",
    [
        "{name} has $3 open.",
        "{name} wants 3 kg.",
        "{name} order #3 is held.",
        "{name} owes $3.",
        "{name} has 3 open Buyer questions, and 3 is also the order number.",
        "{name} has 3 open Buyer questions and 3 open questions.",
        "{name} has 3 orders held for review.",
    ],
)
def test_a_count_is_refused_when_the_sentence_says_it_counts_something_else(db, reply):
    snap = _today(db, questions=("open Buyer questions 3", ONE_ACCOUNT))

    assert answers.check_reply(reply.format(name=ONE_ACCOUNT), snap) is not None


def test_a_count_is_accepted_only_once_in_a_sentence(db):
    snap = _today(db, questions=("open Buyer questions 3", ONE_ACCOUNT))

    assert answers.check_reply(f"{ONE_ACCOUNT} has 3 open Buyer questions.", snap) is None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 3 open Buyer questions, 3 in total.", snap) is not None


def test_names_left_out_of_a_today_line_never_count_as_one_account(db):
    snap = _today(db, questions=("open Buyer questions 7", f"{ONE_ACCOUNT} and 2 more"))

    assert answers.check_reply(f"{ONE_ACCOUNT} has 7 open Buyer questions.", snap) is not None


def test_a_wrong_count_for_the_one_account_is_refused(db):
    snap = _today(db)

    assert answers.check_reply(f"There are 3 open Buyer questions from {ONE_ACCOUNT}.", snap) is not None


def test_one_account_given_the_count_of_several_is_refused(db):
    snap = _today(db)

    assert answers.check_reply(f"{ONE_ACCOUNT} has 3 orders held for review.", snap) is not None
    assert answers.check_reply("There are 3 orders held for review, from Bistro Verde Group, Harbourline Hotel Manila and Harborfront Dining Co.", snap) is None


def test_answers_waiting_to_be_confirmed_given_to_an_account_is_refused(db):
    snap = _today(db)

    assert answers.check_reply(f"{ONE_ACCOUNT} has 20 answers waiting to be confirmed.", snap) is not None


def test_one_order_held_for_review_is_accepted_for_its_account_and_not_for_another(db):
    snap = _today(db, held=("orders held for review 1", DOTTED_ACCOUNT))

    assert answers.check_reply(f"{DOTTED_ACCOUNT} has 1 order held for review.", snap) is None
    assert answers.check_reply(f"{ONE_ACCOUNT} has 1 order held for review.", snap) is not None


def test_a_year_label_is_accepted_only_when_the_snapshot_holds_it(db):
    snap = _bullet_snapshot(db)
    year = _sales(snap, "this year so far")
    last = _sales(snap, "last year")

    assert answers.check_reply(f"- This year so far (2026): {year['total']} {year['currency']}.", snap) is None
    assert answers.check_reply(f"- In 2025 we sold {last['total']} {last['currency']}.", snap) is None
    assert answers.check_reply(f"- In 2019 we sold {last['total']} {last['currency']}.", snap) is not None
    assert answers.check_reply("We have 2026 units in stock.", snap) is not None


def test_a_period_total_beside_an_event_name_is_accepted_and_another_periods_is_refused(db):
    snap = _bullet_snapshot(db)
    last = _sales(snap, "last month")
    held = re.search(r"orders held for review (\d+)", snap.text).group(1)

    today = "Our records show that today we have 0 USD in sales and 0 orders, with Christmas starting on 2026-12-20."
    wrong = f"Our records show that today we have {last['total']} USD in sales, with Christmas starting on 2026-12-20."
    held_with_event = f"Today there are {held} orders held for review, and Christmas starts on 2026-12-20."

    assert answers.check_reply(today, snap) is None
    assert answers.check_reply(held_with_event, snap) is None
    assert answers.check_reply(wrong, snap) is not None


def test_an_amount_from_an_account_line_is_refused_in_a_period_sentence(db):
    snap = _bullet_snapshot(db)
    last = _sales(snap, "last month")
    account_line = next(line for line in snap.text.split("## Accounts\n")[1].split("\n\n")[0].splitlines() if "90 day total" in line)
    account_total = account_line.split(" | ")[4].removeprefix("90 day total ")
    assert account_total != last["total"]

    assert answers.check_reply(f"- Last month (November 2026): {last['total']} {last['currency']}.", snap) is None
    assert answers.check_reply(f"- Last month (November 2026): {account_total} {last['currency']}.", snap) is not None


def test_a_four_digit_figure_is_not_read_as_a_year_label_unless_it_looks_like_one(db):
    _load_sample_files(db)
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = 2050 where sku = 'DRY-CRM-1L'")
    snap = snapshot.build_snapshot(db, BULLET_DAY)
    cream = _product(snap, "DRY-CRM-1L")["name"]
    sales = _sales(snap, "last year")

    assert answers.check_reply(f"{cream} was ordered for 2050 units.", snap) is None
    assert answers.check_reply(f"{cream} is enough for 2026 units.", snap) is not None
    assert answers.check_reply(f"We sold for 2025 {sales['currency']}.", snap) is not None
    assert answers.check_reply(f"- In 2025 we sold {sales['total']} {sales['currency']}.", snap) is None
    assert answers.check_reply("- In 2019 we sold 3 units.", snap) is not None


def test_new_openers_are_allowed_but_an_invented_name_after_one_is_refused(db):
    snap = _bullet_snapshot(db)
    held = re.search(r"orders held for review (\d+)", snap.text).group(1)

    for opener in ("Orders", "Sales", "Supplier", "Open", "Stock", "Restock", "Review", "Check", "Confirm", "Approve", "Answers", "Last", "Compared", "Only"):
        assert "that are not in the snapshot: " + opener not in (answers.check_reply(f"{opener} are fine.", snap) or "")
    assert answers.check_reply(f"Orders held for review: {held}.", snap) is None
    for opener in ("Orders", "Sales", "Supplier", "Open", "Stock", "Restock", "Review", "Check", "Confirm", "Approve", "Answers", "Last", "Compared", "Only"):
        problem = answers.check_reply(f"{opener} Zorblax are fine.", snap)
        assert problem is not None and "Zorblax" in problem


def test_partial_reason_can_be_repeated_by_the_ai(db):
    snap = _bullet_snapshot(db)

    year = "This is a partial total: no orders on record for January 2026 to May 2026."
    last = "Our records show a partial total: orders on record start in December 2025."
    assert answers.check_reply(year, snap) is None
    assert answers.check_reply(last, snap) is None
    assert answers.check_reply("This is a partial total: no orders on record for January 2024 to May 2024.", snap) is not None


def _tidy(db, reply):
    snap = _bullet_snapshot(db)
    assert answers.check_reply(reply, snap) is None
    return snap, answers.answer_from_snapshot(reply, [], snap)[0]


def test_tidy_adds_commas_and_two_decimals_to_amounts_before_a_currency(db):
    snap = _bullet_snapshot(db)
    month = _sales(snap, "this month so far")
    reply = f"We have sold {month['total']} {month['currency']} so far."
    _, tidied = _tidy(db, reply)
    expected = f"{Decimal(month['total']):,.2f} {month['currency']}"

    assert expected in tidied
    assert answers.tidy_reply("5906.3 USD", snap) == "5,906.30 USD"
    assert answers.tidy_reply("5,906.30 USD", snap) == "5,906.30 USD"
    assert answers.tidy_reply("5906.3 EUR and 12 units", snap) == "5906.3 EUR and 12 units"
    assert answers.tidy_reply("5906.3 USD", None) == "5906.3 USD"


def test_tidy_writes_dates_in_words_and_cleans_separators(db):
    snap = _bullet_snapshot(db)

    assert answers.tidy_reply("Christmas starts on 2026-12-20 to 2026-12-26.", snap) == "Christmas starts on 20 December 2026 to 26 December 2026."
    assert answers.tidy_reply("Harborfront Dining Co.. has orders | 3", snap) == "Harborfront Dining Co. has orders, 3"
    assert answers.tidy_reply("The 5 products", snap) == "The 5 products"


def test_tidy_never_changes_a_checked_figure(db):
    snap = _bullet_snapshot(db)
    month = _sales(snap, "this month so far")
    last = _sales(snap, "last month")
    reply = (
        f"We have sold {month['total']} {month['currency']} so far in December 2026, from {month['orders']} orders.\n"
        f"- Last month came to {last['total']} {last['currency']} from {last['orders']} orders.\n"
        "- Christmas starts on 2026-12-20."
    )
    _, tidied = _tidy(db, reply)
    catalog = answers._build_catalog(snap)

    assert answers.reply_numbers(tidied, catalog) == answers.reply_numbers(reply, catalog)
    assert answers.reply_dates(tidied) == [(None, "12", "20")] or answers.reply_dates(tidied) == [("2026", "12", "20")]
    assert "20 December 2026" in tidied and "|" not in tidied


def test_a_tidied_reply_in_the_history_does_not_fail_the_next_answer(db):
    snap = _bullet_snapshot(db)
    month = _sales(snap, "this month so far")
    reply = f"We have sold {month['total']} {month['currency']} so far. Christmas starts on 2026-12-20."
    _, tidied = _tidy(db, reply)

    assert answers.check_reply(tidied, snap) is None
    assert answers.check_reply(f"We said: {tidied}", snap) is None


def test_a_product_and_an_event_in_one_sentence_use_only_their_own_lines(db):
    _load_sample_files(db)
    snap = snapshot.build_snapshot(db, BULLET_DAY)
    product = _product(snap, "COF-ARB-1K")
    name = product["name"]
    cream = _product(snap, "DRY-CRM-1L")
    assert cream["stock"] != product["stock"]

    assert answers.check_reply(f"For Christmas, {name} has stock {product['stock']} and a minimum stock of {product['minimum']}.", snap) is None
    assert answers.check_reply(f"For Christmas, {name} has stock {cream['stock']}.", snap) is not None
    assert answers.check_reply(f"For Christmas, {name} has expected sales of 41.", snap) is not None
    assert answers.check_reply(f"For New Year, {name} has expected sales of 78.", snap) is not None


def test_a_month_that_only_a_partial_reason_names_carries_no_sales_figure(db):
    snap = _bullet_snapshot(db)
    year = _sales(snap, "this year so far")
    total = f"{year['total']} {year['currency']}"

    for reply in (
        f"In May 2026 we sold {total}.",
        f"May 2026 had {year['orders']} orders.",
        f"January 2026 came to {total} from {year['orders']} orders.",
        f"- In January 2026 there were {year['accounts']} Accounts that ordered.",
    ):
        assert answers.check_reply(reply, snap) is not None, reply
    for reply in (
        "This is a partial total: no orders on record for January 2026 to May 2026.",
        f"We have sold {total} so far this year, with no orders on record for January 2026 to May 2026.",
        "Our records have no orders from January 2026 to May 2026.",
        f"This year so far we have {year['orders']} orders, and there were none from January 2026 to May 2026.",
    ):
        assert answers.check_reply(reply, snap) is None, reply


def test_a_year_is_a_label_at_the_start_or_before_total_and_sales(db):
    snap = _bullet_snapshot(db)
    year = _sales(snap, "this year so far")
    last = _sales(snap, "last year")

    for reply in (
        f"The 2026 total is {year['total']} {year['currency']}.",
        f"- 2025: {last['total']} {last['currency']}, {last['orders']} orders",
        f"2026 sales: {year['total']} {year['currency']}.",
        f"Our records show:\n- 2026: {year['total']} {year['currency']}\n- 2025: {last['total']} {last['currency']}",
    ):
        assert answers.check_reply(reply, snap) is None, reply
    for reply in (
        "We have 2026 units in stock.",
        f"The 2025 total is {year['total']} {year['currency']}.",
        f"- 2026: {last['total']} {last['currency']}",
        f"2025 sales: {year['total']} {year['currency']}.",
    ):
        assert answers.check_reply(reply, snap) is not None, reply


def test_other_wordings_of_a_period_take_that_periods_total(db):
    snap = _bullet_snapshot(db)
    month, last_month = _sales(snap, "this month so far"), _sales(snap, "last month")
    year, last_year = _sales(snap, "this year so far"), _sales(snap, "last year")
    cases = (
        ("Month to date we sold", month, last_month),
        ("The month so far we sold", month, last_month),
        ("The current month total is", month, last_month),
        ("The year so far we sold", year, last_year),
        ("This calendar year we sold", year, last_year),
        ("Last calendar year we sold", last_year, year),
    )

    for start, true, wrong in cases:
        assert answers.check_reply(f"{start} {true['total']} {true['currency']}.", snap) is None, start
        assert answers.check_reply(f"{start} {wrong['total']} {wrong['currency']}.", snap) is not None, start


def test_tidy_leaves_an_impossible_date_as_it_is(db):
    snap = _bullet_snapshot(db)

    assert answers.tidy_reply("Last order 2026-13-40.", snap) == "Last order 2026-13-40."
    assert answers.tidy_reply("Last order 2026-00-05.", snap) == "Last order 2026-00-05."
    assert answers.tidy_reply("Last order 2026-02-30 and 2026-12-20.", snap) == "Last order 2026-02-30 and 20 December 2026."


def test_a_stock_heading_before_bullets_is_not_a_blank_value(db):
    snap = _bullet_snapshot(db)
    cream = _product(snap, "DRY-CRM-1L")

    assert answers.check_reply(f"Stock:\n- {cream['name']}: stock {cream['stock']}.", snap) is None


def test_two_thousand_twenty_six_so_far_is_a_year_label(db):
    snap = _bullet_snapshot(db)
    year = _sales(snap, "this year so far")

    assert answers.check_reply(f"2026 so far we have sold {year['total']} {year['currency']}.", snap) is None
