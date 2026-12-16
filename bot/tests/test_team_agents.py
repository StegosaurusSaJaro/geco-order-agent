import asyncio
from pydantic import ValidationError
import pytest

from conftest import scalar
from geco_bot.team import agents, answers, context, runner, store
from test_team_sql import staff_call
from test_team_store import AS_OF, EXPECTED_FOLLOW_UPS, EXPECTED_ORDERS, _seed_prototype


def _ask_and_handle(db, text: str = "What should we prepare for?") -> tuple[int, dict]:
    goal_id = staff_call(db, "select create_goal('question', %s)", text)
    result = runner.handle_goal(db, goal_id, AS_OF)
    return goal_id, result


def _make_reachable(db, customer_ids: list[str], start_chat_id: int = 300001) -> None:
    with db.pool.connection() as conn, conn.transaction():
        for offset, customer_id in enumerate(customer_ids):
            conn.execute(
                "update conversations set telegram_chat_id = %s where customer_id = %s::uuid",
                (start_chat_id + offset, customer_id),
            )


def _ask_and_handle_suggested(db, text: str = "What should we prepare for?") -> tuple[int, dict]:
    goal_id = staff_call(db, "select create_goal('question', %s, %s)", text, text)
    result = runner.handle_goal(db, goal_id, AS_OF)
    return goal_id, result


def _start_and_handle_goal(db, picked_items: list[str], text: str = "Prepare for next week") -> tuple[int, dict]:
    goal_id = staff_call(
        db,
        "select create_goal('goal', %s, null, %s::text[])",
        text,
        picked_items,
    )
    result = runner.handle_goal(db, goal_id, AS_OF)
    return goal_id, result


def _goal_row(db, goal_id: int) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("select * from goals where id = %s", (goal_id,)).fetchone()


def _job_row(db, job_id: int) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("select * from jobs where id = %s", (job_id,)).fetchone()


def _write_sentinel_instructions(directory) -> dict[str, str]:
    sentinels = {
        "company.md": "SENTINEL_COMPANY_RULE",
        "operations.md": "SENTINEL_OPERATIONS_ONLY",
        "restock.md": "SENTINEL_RESTOCK_ONLY",
        "follow_up.md": "SENTINEL_FOLLOW_UP_ONLY",
    }
    for filename, content in sentinels.items():
        (directory / filename).write_text(content, encoding="utf-8")
    return sentinels


def test_each_job_gets_company_and_its_own_file_only(db, tmp_path, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    sentinels = _write_sentinel_instructions(tmp_path)
    loaded = agents.load_instructions(tmp_path)

    captured: list[tuple[str, str]] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        captured.append((agent_name, instruction))
        if agent_name == "operations":
            return agents.OperationsOutput(items=[], summary="ok")
        if agent_name == "restock":
            return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=2, reason="low stock")
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="offer",
            offer_id=offer_ids["OFFER-CREAM"],
            reason="quiet buyer",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)

    agents.run_job(db, "operations", AS_OF, instructions=loaded)
    agents.run_job(
        db,
        "restock",
        AS_OF,
        job={"id": 1, "goal_id": 1, "agent": "restock", "task": "restock:DRY-CRM-1L", "reason": "low stock"},
        instructions=loaded,
    )
    agents.run_job(
        db,
        "follow_up",
        AS_OF,
        job={
            "id": 2,
            "goal_id": 1,
            "agent": "follow_up",
            "task": f"follow_up:{buyer_ids['B1']}",
            "reason": f"offer #{offer_ids['OFFER-CREAM']}",
        },
        instructions=loaded,
    )

    by_agent = dict(captured)
    assert set(by_agent.keys()) == {"operations", "restock", "follow_up"}

    other_files = {
        "operations": ("restock.md", "follow_up.md"),
        "restock": ("operations.md", "follow_up.md"),
        "follow_up": ("operations.md", "restock.md"),
    }
    for agent_name, forbidden in other_files.items():
        instruction = by_agent[agent_name]
        assert sentinels["company.md"] in instruction
        assert sentinels[f"{agent_name}.md"] in instruction
        for other in forbidden:
            assert sentinels[other] not in instruction


def test_typed_question_gets_company_and_operations_only(db, tmp_path, monkeypatch):
    _seed_prototype(db)
    sentinels = _write_sentinel_instructions(tmp_path)
    loaded = agents.load_instructions(tmp_path)
    monkeypatch.setattr(agents, "INSTRUCTIONS", loaded)

    captured: list[tuple[str, str, type]] = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        captured.append((agent_name, instruction, schema))
        return context.ChatDecision(answer="running_low")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    _, result = _ask_and_handle(db, "anything running low?")

    assert result["reply_view"]["key"] == "running_low"
    assert len(captured) == 1
    agent_name, instruction, schema = captured[0]
    assert agent_name == "operations"
    assert schema is context.ChatDecision
    assert sentinels["company.md"] in instruction
    assert sentinels["operations.md"] in instruction
    assert sentinels["restock.md"] not in instruction
    assert sentinels["follow_up.md"] not in instruction


def test_restock_cannot_message_a_buyer(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        if agent_name == "operations":
            return context.ChatDecision(
                answer="prepare",
                items=[agents.OperationsPlanItem(task="restock:DRY-CRM-1L", reason="low stock")],
            )
        out = agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=2, reason="low stock")
        out.__dict__["customer_id"] = buyer_ids["B1"]
        out.__dict__["follow_up"] = {"customer_id": buyer_ids["B1"], "kind": "reminder"}
        return out

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    _, question_result = _ask_and_handle(db)
    crm_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )
    goal_id, _ = _start_and_handle_goal(db, [crm_item])
    runner.run_next_job(db, AS_OF)

    assert scalar(db, "select count(*) from supplier_orders") == 1
    assert scalar(db, "select count(*) from follow_ups where sent_at is null") == 0


def test_follow_up_cannot_draft_supplier_order(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        if agent_name == "operations":
            return context.ChatDecision(
                answer="prepare",
                items=[agents.OperationsPlanItem(task=f"follow_up:{buyer_ids['B1']}", reason="quiet buyer")],
            )
        out = agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="offer",
            offer_id=offer_ids["OFFER-CREAM"],
            reason="quiet buyer",
        )
        out.__dict__["sku"] = "DRY-CRM-1L"
        out.__dict__["packs"] = 2
        return out

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    _, question_result = _ask_and_handle(db)
    b1_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "follow_up" and item["target"] == buyer_ids["B1"]
    )
    _start_and_handle_goal(db, [b1_item])
    runner.run_next_job(db, AS_OF)

    assert scalar(db, "select count(*) from follow_ups where sent_at is null") == 1
    assert scalar(db, "select count(*) from supplier_orders") == 0


@pytest.mark.parametrize("target_file", agents.INSTRUCTION_FILES)
@pytest.mark.parametrize("mode", ["missing", "empty", "whitespace"])
def test_missing_or_empty_file_stops_with_its_name(tmp_path, target_file, mode):
    for filename in agents.INSTRUCTION_FILES:
        if filename == target_file:
            if mode == "empty":
                (tmp_path / filename).write_text("", encoding="utf-8")
            elif mode == "whitespace":
                (tmp_path / filename).write_text("   \n\t  ", encoding="utf-8")
        else:
            (tmp_path / filename).write_text(f"Content for {filename}", encoding="utf-8")

    with pytest.raises((RuntimeError, FileNotFoundError, ValueError)) as exc_info:
        agents.load_instructions(tmp_path)

    assert target_file in str(exc_info.value)


def test_ai_cannot_add_items_or_change_amounts(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])

    def fake_ops_invented(agent_name, model, instruction, prompt, schema):
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task="restock:INVENTED-SKU", reason="made up product")],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_ops_invented)
    question_id, question_result = _ask_and_handle(db)
    tasks = {item["task"] for item in question_result["reply_view"]["items"]}
    assert "restock:INVENTED-SKU" not in tasks
    assert len(tasks) == len(EXPECTED_ORDERS) + len(EXPECTED_FOLLOW_UPS)
    assert _goal_row(db, question_id)["answered_at"] is not None

    crm_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )
    b1_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "follow_up" and item["target"] == buyer_ids["B1"]
    )
    goal_id, goal_result = _start_and_handle_goal(db, [crm_item, b1_item])
    restock_job_id, follow_up_job_id = goal_result["job_ids"]

    def fake_restock_wrong_packs(agent_name, model, instruction, prompt, schema):
        return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=99, reason="changed amount")

    monkeypatch.setattr(agents, "invoke_llm", fake_restock_wrong_packs)
    runner.run_next_job(db, AS_OF)
    assert _job_row(db, restock_job_id)["status"] == "completed"
    assert _job_row(db, restock_job_id)["result"]["quantity"] == EXPECTED_ORDERS["DRY-CRM-1L"]
    assert scalar(db, "select count(*) from supplier_orders where job_id = %s", restock_job_id) == 1

    def fake_follow_up_bad_offer(agent_name, model, instruction, prompt, schema):
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="offer",
            offer_id=offer_ids["OFFER-CARAMEL"],
            reason="expired offer",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_follow_up_bad_offer)
    runner.run_next_job(db, AS_OF)
    assert _job_row(db, follow_up_job_id)["status"] == "completed"
    assert _job_row(db, follow_up_job_id)["result"]["offer_id"] == offer_ids["OFFER-CREAM"]
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s and offer_id = %s and sent_at is null", buyer_ids["B1"], offer_ids["OFFER-CREAM"]) == 1

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from follow_ups where sent_at is null")
        conn.execute("delete from supplier_order_lines")
        conn.execute("delete from supplier_orders")

    goal_id_2, goal_result_2 = _start_and_handle_goal(db, [crm_item, b1_item])
    restock_job_id_2, follow_up_job_id_2 = goal_result_2["job_ids"]

    def fake_restock_wrong_sku(agent_name, model, instruction, prompt, schema):
        return agents.RestockOutput(action="draft", sku="DRY-OAT-1L", packs=2, reason="wrong sku")

    monkeypatch.setattr(agents, "invoke_llm", fake_restock_wrong_sku)
    runner.run_next_job(db, AS_OF)
    assert _job_row(db, restock_job_id_2)["status"] == "completed"
    assert _job_row(db, restock_job_id_2)["result"]["sku"] == "DRY-CRM-1L"
    assert scalar(db, "select count(*) from supplier_orders where job_id = %s", restock_job_id_2) == 1

    def fake_follow_up_unknown_buyer(agent_name, model, instruction, prompt, schema):
        return agents.FollowUpOutput(
            action="queue",
            customer_id="00000000-0000-4000-8000-999999999999",
            kind="reminder",
            offer_id=None,
            reason="unknown buyer",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_follow_up_unknown_buyer)
    runner.run_next_job(db, AS_OF)
    assert _job_row(db, follow_up_job_id_2)["status"] == "completed"
    assert _job_row(db, follow_up_job_id_2)["result"]["customer_id"] == buyer_ids["B1"]
    assert _job_row(db, follow_up_job_id_2)["result"]["offer_id"] == offer_ids["OFFER-CREAM"]
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s and offer_id = %s and sent_at is null", buyer_ids["B1"], offer_ids["OFFER-CREAM"]) == 1


def test_failed_check_goes_back_once(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])

    ops_prompts: list[str] = []

    def fake_ops_recover(agent_name, model, instruction, prompt, schema):
        ops_prompts.append(prompt)
        if len(ops_prompts) == 1:
            return context.ChatDecision(
                answer="prepare",
                items=[agents.OperationsPlanItem(task="restock:INVENTED-SKU", reason="made up")],
            )
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task="restock:DRY-CRM-1L", reason="low stock")],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_ops_recover)
    _, recovered_result = _ask_and_handle(db)
    assert len(ops_prompts) == 2
    assert ops_prompts[1] != ops_prompts[0]
    assert "Previous check failed:" in ops_prompts[1]
    assert {i["task"] for i in recovered_result["reply_view"]["items"]} == {"restock:DRY-CRM-1L"}

    ops_calls_fail = 0

    def fake_ops_always_bad(agent_name, model, instruction, prompt, schema):
        nonlocal ops_calls_fail
        ops_calls_fail += 1
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task="restock:INVENTED-SKU", reason="still made up")],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_ops_always_bad)
    _, fallback_result = _ask_and_handle(db)
    assert ops_calls_fail == 2
    assert len(fallback_result["reply_view"]["items"]) == len(EXPECTED_ORDERS) + len(EXPECTED_FOLLOW_UPS)

    def fake_invoke_down(agent_name, model, instruction, prompt, schema):
        raise RuntimeError("model down")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke_down)
    _, down_result = _ask_and_handle(db)
    for question_text in answers.SUGGESTED_QUESTIONS.values():
        assert question_text in down_result["reply"]
    assert scalar(db, "select count(*) from jobs") == 0

    _, suggested_result = _ask_and_handle_suggested(db)
    crm_item = next(
        item["item"]
        for item in suggested_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )
    b1_item = next(
        item["item"]
        for item in suggested_result["reply_view"]["items"]
        if item["agent"] == "follow_up" and item["target"] == buyer_ids["B1"]
    )

    _, g1 = _start_and_handle_goal(db, [crm_item])
    restock_job_1 = g1["job_ids"][0]
    restock_prompts_1: list[str] = []

    def fake_restock_recover(agent_name, model, instruction, prompt, schema):
        restock_prompts_1.append(prompt)
        if len(restock_prompts_1) == 1:
            return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=99, reason="too many")
        return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=2, reason="fixed")

    monkeypatch.setattr(agents, "invoke_llm", fake_restock_recover)
    runner.run_next_job(db, AS_OF)
    assert len(restock_prompts_1) == 2
    assert restock_prompts_1[1] != restock_prompts_1[0]
    assert _job_row(db, restock_job_1)["status"] == "completed"

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from supplier_order_lines")
        conn.execute("delete from supplier_orders")

    _, g2 = _start_and_handle_goal(db, [crm_item])
    restock_job_2 = g2["job_ids"][0]
    restock_calls_2 = 0

    def fake_restock_always_bad(agent_name, model, instruction, prompt, schema):
        nonlocal restock_calls_2
        restock_calls_2 += 1
        return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=99, reason="still wrong")

    monkeypatch.setattr(agents, "invoke_llm", fake_restock_always_bad)
    runner.run_next_job(db, AS_OF)
    assert restock_calls_2 == 2
    assert _job_row(db, restock_job_2)["status"] == "completed"
    assert _job_row(db, restock_job_2)["result"]["quantity"] == EXPECTED_ORDERS["DRY-CRM-1L"]

    _, g3 = _start_and_handle_goal(db, [b1_item])
    follow_up_job_1 = g3["job_ids"][0]
    follow_up_prompts_1: list[str] = []

    def fake_follow_up_recover(agent_name, model, instruction, prompt, schema):
        follow_up_prompts_1.append(prompt)
        if len(follow_up_prompts_1) == 1:
            return agents.FollowUpOutput(
                action="queue",
                customer_id=buyer_ids["B1"],
                kind="offer",
                offer_id=offer_ids["OFFER-CARAMEL"],
                reason="bad offer",
            )
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="offer",
            offer_id=offer_ids["OFFER-CREAM"],
            reason="valid offer",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_follow_up_recover)
    runner.run_next_job(db, AS_OF)
    assert len(follow_up_prompts_1) == 2
    assert follow_up_prompts_1[1] != follow_up_prompts_1[0]
    assert _job_row(db, follow_up_job_1)["status"] == "completed"

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from follow_ups where sent_at is null")

    _, g4 = _start_and_handle_goal(db, [b1_item])
    follow_up_job_2 = g4["job_ids"][0]
    follow_up_calls_2 = 0

    def fake_follow_up_always_bad(agent_name, model, instruction, prompt, schema):
        nonlocal follow_up_calls_2
        follow_up_calls_2 += 1
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="offer",
            offer_id=offer_ids["OFFER-CARAMEL"],
            reason="still bad",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_follow_up_always_bad)
    runner.run_next_job(db, AS_OF)
    assert follow_up_calls_2 == 2
    assert _job_row(db, follow_up_job_2)["status"] == "completed"
    assert _job_row(db, follow_up_job_2)["result"]["offer_id"] == offer_ids["OFFER-CREAM"]


def test_ai_failure_falls_back_to_fixed_rules(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])

    def fake_invoke_down(agent_name, model, instruction, prompt, schema):
        raise RuntimeError("model down")

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke_down)

    question_id, question_result = _ask_and_handle(db)
    for question_text in answers.SUGGESTED_QUESTIONS.values():
        assert question_text in question_result["reply"]
    assert scalar(db, "select count(*) from jobs") == 0

    _, suggested_result = _ask_and_handle_suggested(db)
    items = suggested_result["reply_view"]["items"]
    assert len(items) == len(EXPECTED_ORDERS) + len(EXPECTED_FOLLOW_UPS)
    assert {i["target"] for i in items if i["agent"] == "restock"} == set(EXPECTED_ORDERS.keys())
    assert {i["target"] for i in items if i["agent"] == "follow_up"} == {
        buyer_ids["B1"],
        buyer_ids["B2"],
        buyer_ids["B6"],
        buyer_ids["B8"],
    }

    crm_item = next(i["item"] for i in items if i["agent"] == "restock" and i["target"] == "DRY-CRM-1L")
    b1_item = next(i["item"] for i in items if i["agent"] == "follow_up" and i["target"] == buyer_ids["B1"])

    _, goal_result = _start_and_handle_goal(db, [crm_item, b1_item])
    restock_job_id, follow_up_job_id = goal_result["job_ids"]

    runner.run_next_job(db, AS_OF)
    runner.run_next_job(db, AS_OF)

    assert _job_row(db, restock_job_id)["status"] == "completed"
    assert _job_row(db, follow_up_job_id)["status"] == "completed"
    assert scalar(db, "select count(*) from supplier_orders where job_id = %s", restock_job_id) == 1
    assert scalar(
        db,
        "select count(*) from follow_ups where customer_id = %s and offer_id = %s and sent_at is null",
        buyer_ids["B1"],
        offer_ids["OFFER-CREAM"],
    ) == 1


def test_jobs_reason_keeps_code_offer_id_when_ai_rewrites_reason(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])
    cream_id = offer_ids["OFFER-CREAM"]

    def fake_ops(agent_name, model, instruction, prompt, schema):
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task=f"follow_up:{buyer_ids['B1']}", reason="Better than offer #999 from last year")],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_ops)
    _, question_result = _ask_and_handle(db)
    b1_plan = next(i for i in question_result["reply_view"]["items"] if i["target"] == buyer_ids["B1"])
    assert f"offer #{cream_id}" in b1_plan["reason"]
    assert b1_plan["ai_reason"] == "Better than offer #999 from last year"

    _, goal_result = _start_and_handle_goal(db, [b1_plan["item"]])
    job_id = goal_result["job_ids"][0]
    assert f"offer #{cream_id}" in _job_row(db, job_id)["reason"]

    def fake_down(agent_name, model, instruction, prompt, schema):
        raise RuntimeError("model down")

    monkeypatch.setattr(agents, "invoke_llm", fake_down)
    runner.run_next_job(db, AS_OF)
    assert _job_row(db, job_id)["status"] == "completed"
    assert scalar(
        db,
        "select count(*) from follow_ups where customer_id = %s and kind = 'offer' and offer_id = %s and sent_at is null",
        buyer_ids["B1"],
        cream_id,
    ) == 1


def test_follow_up_cannot_swap_planned_kind_or_offer(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    def fake_down(agent_name, model, instruction, prompt, schema):
        raise RuntimeError("model down")

    monkeypatch.setattr(agents, "invoke_llm", fake_down)
    _, down_result = _ask_and_handle(db)
    for question_text in answers.SUGGESTED_QUESTIONS.values():
        assert question_text in down_result["reply"]
    assert scalar(db, "select count(*) from jobs") == 0

    _, suggested_result = _ask_and_handle_suggested(db)
    plan_items = suggested_result["reply_view"]["items"]
    b1_item = next(i["item"] for i in plan_items if i["target"] == buyer_ids["B1"])
    _, goal_result = _start_and_handle_goal(db, [b1_item])
    job_id = goal_result["job_ids"][0]

    calls = 0

    def fake_swap_to_reminder(agent_name, model, instruction, prompt, schema):
        nonlocal calls
        calls += 1
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="reminder",
            offer_id=None,
            reason="just remind",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_swap_to_reminder)
    runner.run_next_job(db, AS_OF)
    assert calls == 2
    assert _job_row(db, job_id)["status"] == "completed"
    assert _job_row(db, job_id)["result"]["kind"] == "offer"
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s and kind = 'offer' and sent_at is null", buyer_ids["B1"]) == 1


def test_operations_prompt_includes_staff_question_text(db, monkeypatch):
    _seed_prototype(db)
    seen_prompts: list[str] = []

    def fake_ops(agent_name, model, instruction, prompt, schema):
        seen_prompts.append(prompt)
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task="restock:DRY-CRM-1L", reason="ok")],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_ops)
    _, result = _ask_and_handle(db, "Only restock the cream, please. ZZQUESTION")
    assert len(seen_prompts) == 1
    assert "ZZQUESTION" in seen_prompts[0]
    assert result["reply_view"]["key"] != "ai_failure_reply"
    assert result["reply_view"]["key"] == "prepare"


def test_no_skip_in_instructions_or_schemas():
    for filename in ("restock.md", "follow_up.md"):
        content = (agents.INSTRUCTIONS_DIR / filename).read_text(encoding="utf-8")
        assert '"skip"' not in content

    with pytest.raises(ValidationError):
        agents.RestockOutput(action="skip", sku="DRY-CRM-1L", packs=2, reason="no")
    with pytest.raises(ValidationError):
        agents.FollowUpOutput(action="skip", customer_id="B1", kind="reminder", offer_id=None, reason="no")


def test_operations_plan_cap_prompt_limit_note_and_empty_rejection(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn, conn.transaction():
        for n in range(20):
            conn.execute(
                "insert into products (sku, name, category, unit_code, list_price, stock_qty, cost, min_stock, pack_size, supplier, supplier_days)"
                " select %s, %s, category, unit_code, list_price, 0, cost, 10, pack_size, supplier, supplier_days from products where sku = 'DRY-CRM-1L'",
                (f"ZZ-{n:02d}", f"Extra {n:02d}"),
            )

    offered_counts: list[int] = []

    def fake_pick_offered(agent_name, model, instruction, prompt, schema):
        plan_section = prompt.split("Plan items:")[1].split("Missed work:")[0]
        offered = [line.split(" | ")[0][2:] for line in plan_section.splitlines() if line.startswith("- ")]
        offered_counts.append(len(offered))
        return context.ChatDecision(
            answer="prepare",
            items=[agents.OperationsPlanItem(task=t, reason="needed") for t in offered],
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_pick_offered)
    _, chosen = _ask_and_handle(db)
    assert offered_counts == [runner.MAX_PLAN_ITEMS]
    assert "more left out; limit 20" in chosen["reply"]

    empty_prompts: list[str] = []

    def fake_empty(agent_name, model, instruction, prompt, schema):
        empty_prompts.append(prompt)
        return context.ChatDecision(answer="prepare", items=[])

    monkeypatch.setattr(agents, "invoke_llm", fake_empty)
    _, fallback = _ask_and_handle(db)
    assert len(empty_prompts) == 2
    assert "Previous check failed: Must select at least one item when items are needed" in empty_prompts[1]
    assert len(fallback["reply_view"]["items"]) == runner.MAX_PLAN_ITEMS
    assert "more left out; limit 20" in fallback["reply"]


def test_invoke_llm_timeout_falls_back_to_fixed_rules(db, monkeypatch):
    _seed_prototype(db)
    monkeypatch.setattr(agents, "LLM_TIMEOUT_SECONDS", 0.05)

    async def never_answers(*args, **kwargs):
        await asyncio.sleep(10)

    monkeypatch.setattr(agents, "_run_adk", never_answers)

    with pytest.raises(TimeoutError):
        agents.invoke_llm("restock", "gemini-3.5-flash-lite", "rules", "prompt", agents.RestockOutput)

    _, question_result = _ask_and_handle(db)
    for question_text in answers.SUGGESTED_QUESTIONS.values():
        assert question_text in question_result["reply"]
    assert scalar(db, "select count(*) from jobs") == 0


def test_bad_answer_twice_falls_back_to_step15_and_refill_skips(db, monkeypatch):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    def fake_down(agent_name, model, instruction, prompt, schema):
        raise RuntimeError("model down")

    monkeypatch.setattr(agents, "invoke_llm", fake_down)
    _, question_result = _ask_and_handle(db)
    for question_text in answers.SUGGESTED_QUESTIONS.values():
        assert question_text in question_result["reply"]
    assert scalar(db, "select count(*) from jobs") == 0

    _, suggested_result = _ask_and_handle_suggested(db)
    plan_items = suggested_result["reply_view"]["items"]
    crm_item = next(i["item"] for i in plan_items if i["target"] == "DRY-CRM-1L")
    other_restock = next(i for i in plan_items if i["agent"] == "restock" and i["target"] != "DRY-CRM-1L")
    other_sku = other_restock["target"]
    b1_item = next(i["item"] for i in plan_items if i["target"] == buyer_ids["B1"])

    _, goal_result = _start_and_handle_goal(db, [crm_item, other_restock["item"], b1_item])
    crm_job_id, other_job_id, b1_job_id = goal_result["job_ids"]

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 100000 where sku = %s", (other_sku,))

    restock_calls = 0

    def fake_bad_restock(agent_name, model, instruction, prompt, schema):
        nonlocal restock_calls
        restock_calls += 1
        return agents.RestockOutput(action="draft", sku="DRY-CRM-1L", packs=999, reason="wrong packs")

    monkeypatch.setattr(agents, "invoke_llm", fake_bad_restock)
    runner.run_next_job(db, AS_OF)
    crm_row = _job_row(db, crm_job_id)
    assert restock_calls == 2
    assert crm_row["status"] == "completed"
    assert crm_row["result"]["quantity"] == EXPECTED_ORDERS["DRY-CRM-1L"]

    refill_calls = 0

    def fake_draft_when_refilled(agent_name, model, instruction, prompt, schema):
        nonlocal refill_calls
        refill_calls += 1
        return agents.RestockOutput(action="draft", sku=other_sku, packs=2, reason="still drafting")

    monkeypatch.setattr(agents, "invoke_llm", fake_draft_when_refilled)
    runner.run_next_job(db, AS_OF)
    other_row = _job_row(db, other_job_id)
    assert refill_calls == 0
    assert other_row["status"] == "completed"
    assert other_row["result"] == {"status": "skipped", "sku": other_sku}
    assert scalar(db, "select count(*) from supplier_orders where job_id = %s", other_job_id) == 0

    follow_up_prompts: list[str] = []

    def fake_bad_follow_up(agent_name, model, instruction, prompt, schema):
        follow_up_prompts.append(prompt)
        return agents.FollowUpOutput(
            action="queue",
            customer_id=buyer_ids["B1"],
            kind="reminder",
            offer_id=None,
            reason="wrong kind",
        )

    monkeypatch.setattr(agents, "invoke_llm", fake_bad_follow_up)
    runner.run_next_job(db, AS_OF)
    b1_row = _job_row(db, b1_job_id)
    assert len(follow_up_prompts) == 2
    assert f"offer_id={offer_ids['OFFER-CREAM']}" in follow_up_prompts[0]
    assert "Planned kind: offer" in follow_up_prompts[0]
    assert b1_row["status"] == "completed"
    assert b1_row["result"]["kind"] == "offer"
    assert b1_row["result"]["offer_id"] == offer_ids["OFFER-CREAM"]
    assert scalar(db, "select count(*) from follow_ups where customer_id = %s and offer_id = %s and sent_at is null", buyer_ids["B1"], offer_ids["OFFER-CREAM"]) == 1


def test_operations_prompt_skips_unreachable_and_queued_buyers(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"], buyer_ids["B2"]])
    goal_id = staff_call(
        db,
        "select create_goal('goal', %s, null, %s::text[])",
        "Follow up Sunrise Bakery",
        [f"Follow up Sunrise Bakery ({buyer_ids['B2']}): reminder"],
    )
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "insert into jobs (goal_id, agent, task, reason, status) values (%s, 'follow_up', %s, 'already queued', 'queued')",
            (goal_id, f"follow_up:{buyer_ids['B2']}"),
        )

    inputs = store.load_team_inputs(db, AS_OF)
    prompt = agents._build_operations_prompt(inputs, AS_OF, None, None)

    assert f"follow_up:{buyer_ids['B1']}" in prompt
    for skipped in ("B2", "B6", "B8"):
        assert f"follow_up:{buyer_ids[skipped]}" not in prompt
