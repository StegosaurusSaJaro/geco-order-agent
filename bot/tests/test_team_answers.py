from datetime import date
from decimal import Decimal

import pytest

from conftest import scalar
from geco_bot.team import agents, answers, calc, runner, store
from test_team_sql import staff_call
from test_team_store import AS_OF, _seed_prototype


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
