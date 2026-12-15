import pytest

from conftest import scalar
from geco_bot.team import agents, answers, runner, store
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
