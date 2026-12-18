from dataclasses import replace

from conftest import scalar
from geco_bot.team import calc, runner, store
from test_team_sql import pause, staff_call
from test_team_store import (
    AS_OF,
    EXPECTED_FOLLOW_UPS,
    EXPECTED_ORDERS,
    _approve_and_send_supplier_order,
    _create_job,
    _draft_supplier_order,
    _load_state,
    _seed_prototype,
)


def _ask_and_handle(db, text: str = "What should we prepare for?") -> tuple[int, dict]:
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


def test_question_creates_no_jobs(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])
    goal_id, _ = _ask_and_handle(db)

    row = _goal_row(db, goal_id)
    assert row["answered_at"] is not None
    assert "advice" not in row["reply"].lower()

    reply_view = row["reply_view"]
    assert set(reply_view.keys()) == set(runner.ReplyView.__annotations__.keys())
    assert reply_view["advice_only"] is True
    assert reply_view["refused_items"] == []

    items = reply_view["items"]
    assert len(items) == len(EXPECTED_ORDERS) + len(EXPECTED_FOLLOW_UPS)
    for item in items:
        assert set(item.keys()) == set(runner.PlanItemView.__annotations__.keys())
        assert item["item"]
        assert item["agent"]
        assert item["task"]
        assert item["target"]
        assert item["reason"]

    restock_targets = {item["target"] for item in items if item["agent"] == "restock"}
    follow_up_targets = {item["target"] for item in items if item["agent"] == "follow_up"}
    assert restock_targets == set(EXPECTED_ORDERS.keys())
    assert follow_up_targets == {buyer_ids["B1"], buyer_ids["B2"], buyer_ids["B6"], buyer_ids["B8"]}
    assert scalar(db, "select count(*) from jobs") == 0


def test_unticked_item_creates_no_job(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])
    _, question_result = _ask_and_handle(db)
    plan_items = question_result["reply_view"]["items"]

    restock_item = next(item for item in plan_items if item["agent"] == "restock")
    follow_up_item = next(item for item in plan_items if item["agent"] == "follow_up")
    unknown_item = "unknown:not-in-plan"

    goal_id, _ = _start_and_handle_goal(
        db,
        [restock_item["item"], follow_up_item["item"], unknown_item],
    )

    row = _goal_row(db, goal_id)
    assert unknown_item in row["reply_view"]["refused_items"]

    with db.pool.connection() as conn:
        jobs = conn.execute(
            "select agent, task, reason, status from jobs where goal_id = %s order by id",
            (goal_id,),
        ).fetchall()

    assert len(jobs) == 2
    assert {(j["agent"], j["task"]) for j in jobs} == {
        (restock_item["agent"], restock_item["task"]),
        (follow_up_item["agent"], follow_up_item["task"]),
    }
    assert all(j["reason"] for j in jobs)


def test_restock_job_drafts_whole_packs(db):
    _seed_prototype(db)
    with db.pool.connection() as conn, conn.transaction():
        existing_job_id = _create_job(conn)
        _draft_supplier_order(conn, existing_job_id, [{"sku": "DRY-WHL-1L", "packs": 2}])

    products, events, _, _, _, _ = _load_state(db)
    expected = calc.order_suggestions(products, events, AS_OF)
    assert {o.sku for o in expected} == {"DRY-CRM-1L", "COF-ARB-1K", "COF-COC-1K"}

    _, question_result = _ask_and_handle(db)
    restock_items = [
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock"
    ]
    goal_id, _ = _start_and_handle_goal(db, restock_items)
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        drafted_rows = conn.execute(
            "select sol.sku, sol.drafted_packs, sol.pack_size, so.status, j.goal_id, j.result"
            " from supplier_order_lines sol"
            " join supplier_orders so on so.id = sol.supplier_order_id"
            " join jobs j on j.id = so.job_id"
            " where so.status = 'waiting'"
            " order by sol.sku"
        ).fetchall()

    whl_rows = [r for r in drafted_rows if r["sku"] == "DRY-WHL-1L"]
    assert len(whl_rows) == 1
    assert whl_rows[0]["goal_id"] != goal_id

    goal_drafts = {
        r["sku"]: (r["drafted_packs"], r["drafted_packs"] * r["pack_size"])
        for r in drafted_rows
        if r["goal_id"] == goal_id
    }
    assert goal_drafts == {o.sku: (o.packs, o.quantity) for o in expected}

    goal_results = {
        r["sku"]: r["result"]
        for r in drafted_rows
        if r["goal_id"] == goal_id
    }
    assert {
        sku: (res["expected_sales"], res["stock_qty"], res["on_the_way_qty"])
        for sku, res in goal_results.items()
    } == {
        o.sku: (str(o.expected_sales), str(o.stock_qty), str(o.on_the_way_qty))
        for o in expected
    }


def test_follow_up_job_queues_but_does_not_send(db):
    buyer_ids, offer_ids = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])
    _, question_result = _ask_and_handle(db)
    follow_up_items = [
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "follow_up"
    ]
    _start_and_handle_goal(db, follow_up_items)
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        queued = conn.execute(
            "select c.name, f.customer_id::text as customer_id, f.offer_id, f.kind, f.claimed_at, f.sent_at"
            " from follow_ups f"
            " join customers c on c.id = f.customer_id"
            " where f.sent_at is null"
            " order by c.name"
        ).fetchall()

    assert len(queued) == len(EXPECTED_FOLLOW_UPS)
    assert all(r["claimed_at"] is None and r["sent_at"] is None for r in queued)
    assert {r["name"]: (r["offer_id"], r["kind"]) for r in queued} == {
        "Corner Cafe": (offer_ids["OFFER-CREAM"], "offer"),
        "Sunrise Bakery": (offer_ids["OFFER-BUTTER"], "offer"),
        "Tea House": (None, "reminder"),
        "Night Diner": (None, "reminder"),
    }

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("delete from follow_ups where sent_at is null")

    _, second_question = _ask_and_handle(db)
    b1_item = next(
        item["item"]
        for item in second_question["reply_view"]["items"]
        if item["agent"] == "follow_up" and item["target"] == buyer_ids["B1"]
    )
    second_goal_id, _ = _start_and_handle_goal(db, [b1_item])

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update offers set active = false where id = %s", (offer_ids["OFFER-CREAM"],))

    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        job = conn.execute("select status from jobs where goal_id = %s", (second_goal_id,)).fetchone()
        unsent_b1 = conn.execute(
            "select count(*) as cnt from follow_ups where customer_id = %s and sent_at is null",
            (buyer_ids["B1"],),
        ).fetchone()["cnt"]

    assert job["status"] == "failed"
    assert unsent_b1 == 0


def test_pause_stops_jobs_and_messages(db):
    _seed_prototype(db)
    _, question_result = _ask_and_handle(db)
    picked = [item["item"] for item in question_result["reply_view"]["items"]]
    goal_id, _ = _start_and_handle_goal(db, picked)

    pause(db, True)
    results = runner.run_pending_jobs(db, AS_OF)

    assert results == []
    with db.pool.connection() as conn:
        statuses = {
            r["status"]
            for r in conn.execute("select status from jobs where goal_id = %s", (goal_id,)).fetchall()
        }
    assert statuses == {"queued"}
    assert scalar(db, "select count(*) from supplier_orders") == 0
    assert scalar(db, "select count(*) from follow_ups where sent_at is null") == 0


def test_turns_added(db):
    _seed_prototype(db)
    _, question_result = _ask_and_handle(db)
    restock_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-WHL-1L"
    )
    goal_id, _ = _start_and_handle_goal(db, [restock_item])
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        turns_before = [
            r["kind"]
            for r in conn.execute(
                "select kind from goals where goal_id = %s order by id",
                (goal_id,),
            ).fetchall()
        ]
        order = conn.execute(
            "select so.id, sol.sku, sol.drafted_packs"
            " from supplier_orders so"
            " join supplier_order_lines sol on sol.supplier_order_id = so.id"
            " join jobs j on j.id = so.job_id"
            " where j.goal_id = %s",
            (goal_id,),
        ).fetchone()

    assert "supplier_order" in turns_before
    assert "finished" not in turns_before

    with db.pool.connection() as conn, conn.transaction():
        _approve_and_send_supplier_order(
            conn,
            order["id"],
            [{"sku": order["sku"], "packs": order["drafted_packs"]}],
        )

    runner.sync_goal_turns(db, goal_id)

    with db.pool.connection() as conn:
        turns_after = [
            r["kind"]
            for r in conn.execute(
                "select kind from goals where goal_id = %s order by id",
                (goal_id,),
            ).fetchall()
        ]
    assert "finished" in turns_after


def test_every_action_recorded(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])
    _, question_result = _ask_and_handle(db)
    plan_items = question_result["reply_view"]["items"]
    restock_item = next(item["item"] for item in plan_items if item["agent"] == "restock")
    follow_up_item = next(item["item"] for item in plan_items if item["agent"] == "follow_up")

    goal_id, _ = _start_and_handle_goal(db, [restock_item, follow_up_item])
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        jobs = conn.execute(
            "select agent, status from jobs where goal_id = %s order by id",
            (goal_id,),
        ).fetchall()
        actions = conn.execute(
            "select agent, action, reason, result from agent_actions order by id"
        ).fetchall()

    assert len(jobs) == 2
    assert len(actions) == len(jobs)
    for action in actions:
        assert action["reason"].strip()
        assert action["result"]
    assert {a["agent"] for a in actions} == {j["agent"] for j in jobs}


def test_sync_goal_turns_clears_resolved_missed_work(db):
    _seed_prototype(db)
    question_id, question_result = _ask_and_handle(db)
    assert any(
        m["kind"] == "supplier_order" and m["target"] == "DRY-WHL-1L"
        for m in question_result["reply_view"]["missed_work"]
    )
    restock_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-WHL-1L"
    )
    goal_id, _ = _start_and_handle_goal(db, [restock_item])
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        order = conn.execute(
            "select so.id, sol.sku, sol.drafted_packs"
            " from supplier_orders so"
            " join supplier_order_lines sol on sol.supplier_order_id = so.id"
            " join jobs j on j.id = so.job_id"
            " where j.goal_id = %s",
            (goal_id,),
        ).fetchone()

    with db.pool.connection() as conn, conn.transaction():
        _approve_and_send_supplier_order(
            conn,
            order["id"],
            [{"sku": order["sku"], "packs": order["drafted_packs"]}],
        )

    runner.sync_goal_turns(db, goal_id)

    goal_row = _goal_row(db, goal_id)
    question_row = _goal_row(db, question_id)
    assert not any(
        m["kind"] == "supplier_order" and m["target"] == "DRY-WHL-1L"
        for m in goal_row["reply_view"]["missed_work"]
    )
    assert any(
        m["kind"] == "supplier_order" and m["target"] == "DRY-WHL-1L"
        for m in question_row["reply_view"]["missed_work"]
    )


def test_failed_restock_fails_waiting_follow_up_and_finishes_goal(db, monkeypatch):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])
    _, question_result = _ask_and_handle(db)
    plan_items = question_result["reply_view"]["items"]
    restock_item = next(
        item
        for item in plan_items
        if item["agent"] == "restock" and item["target"] == "DRY-CRM-1L"
    )
    follow_up_item = next(
        item
        for item in plan_items
        if item["agent"] == "follow_up" and item["waits_for"] == restock_item["item"]
    )
    goal_id, _ = _start_and_handle_goal(db, [restock_item["item"], follow_up_item["item"]])

    real_draft = runner.store.draft_supplier_order

    def pause_and_draft(database, job_id, lines, supplier):
        pause(database, True)
        return real_draft(database, job_id, lines, supplier)

    monkeypatch.setattr(runner.store, "draft_supplier_order", pause_and_draft)
    runner.run_next_job(db, AS_OF)

    pause(db, False)
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        jobs = conn.execute(
            "select id, agent, task, status, result from jobs where goal_id = %s order by id",
            (goal_id,),
        ).fetchall()
        turns = conn.execute(
            "select kind from goals where goal_id = %s order by id",
            (goal_id,),
        ).fetchall()

    restock_job = next(j for j in jobs if j["agent"] == "restock")
    follow_up_job = next(j for j in jobs if j["agent"] == "follow_up")
    assert restock_job["status"] == "failed"
    assert follow_up_job["status"] == "failed"
    error_text = (follow_up_job["result"] or {}).get("error", "")
    assert error_text
    assert str(restock_job["id"]) in error_text or restock_job["task"] in error_text
    assert any(t["kind"] == "finished" for t in turns)
    assert _goal_row(db, goal_id)["finished_at"] is not None


def test_unsent_follow_up_excluded_from_plan_and_blocks_duplicate_job(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])
    _, first_question = _ask_and_handle(db)
    b1_item = next(
        item["item"]
        for item in first_question["reply_view"]["items"]
        if item["agent"] == "follow_up" and item["target"] == buyer_ids["B1"]
    )
    first_goal_id, _ = _start_and_handle_goal(db, [b1_item])
    runner.run_pending_jobs(db, AS_OF)

    second_goal_id, _ = _start_and_handle_goal(db, [b1_item])
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        first_job = conn.execute("select status from jobs where goal_id = %s", (first_goal_id,)).fetchone()
        second_job = conn.execute("select status from jobs where goal_id = %s", (second_goal_id,)).fetchone()
        unsent_b1 = conn.execute(
            "select count(*) as cnt from follow_ups where customer_id = %s and sent_at is null",
            (buyer_ids["B1"],),
        ).fetchone()["cnt"]

    assert first_job["status"] == "completed"
    assert second_job["status"] == "failed"
    assert unsent_b1 == 1

    _, second_question = _ask_and_handle(db)
    second_plan = second_question["reply_view"]
    assert not any(item["target"] == buyer_ids["B1"] for item in second_plan["items"])
    assert not any(m["target"] == buyer_ids["B1"] for m in second_plan["missed_work"])


def test_plan_limits_items_to_max_plan_items_with_restock_first(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids[code] for code in ("B1", "B2", "B6", "B8")])
    with db.pool.connection() as conn, conn.transaction():
        for idx in range(1, 21):
            sku = f"EXTRA-LOW-{idx:02d}"
            conn.execute(
                "insert into products (sku, name, category, unit_code, list_price, stock_qty, cost, min_stock, pack_size, supplier, supplier_days) "
                "values (%s, %s, 'dairy', 'CTN12', 10.00, 0, 5.00, 10, 5, 'Extra Co', 2)",
                (sku, f"Extra Product {idx:02d}"),
            )

    _, question_result = _ask_and_handle(db)
    plan = question_result["reply_view"]
    assert len(plan["items"]) == runner.MAX_PLAN_ITEMS == 20
    assert all(item["agent"] == "restock" for item in plan["items"])
    omitted = len(EXPECTED_ORDERS) + 20 + len(EXPECTED_FOLLOW_UPS) - runner.MAX_PLAN_ITEMS
    assert f"{omitted} more left out" in question_result["reply"]

    picked = [item["item"] for item in plan["items"]]
    goal_id, goal_result = _start_and_handle_goal(db, picked)
    assert len(goal_result["job_ids"]) == 20
    assert goal_result["reply_view"]["refused_items"] == []
    assert scalar(db, "select count(*) from jobs where goal_id = %s", goal_id) == 20


def test_run_pending_jobs_finishes_goal_after_supplier_order_sent(db):
    _seed_prototype(db)
    _, question_result = _ask_and_handle(db)
    restock_item = next(
        item["item"]
        for item in question_result["reply_view"]["items"]
        if item["agent"] == "restock" and item["target"] == "DRY-WHL-1L"
    )
    goal_id, _ = _start_and_handle_goal(db, [restock_item])
    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        order = conn.execute(
            "select so.id, sol.sku, sol.drafted_packs"
            " from supplier_orders so"
            " join supplier_order_lines sol on sol.supplier_order_id = so.id"
            " join jobs j on j.id = so.job_id"
            " where j.goal_id = %s",
            (goal_id,),
        ).fetchone()

    with db.pool.connection() as conn, conn.transaction():
        _approve_and_send_supplier_order(
            conn,
            order["id"],
            [{"sku": order["sku"], "packs": order["drafted_packs"]}],
        )

    runner.run_pending_jobs(db, AS_OF)

    with db.pool.connection() as conn:
        turns = [
            r["kind"]
            for r in conn.execute(
                "select kind from goals where goal_id = %s order by id",
                (goal_id,),
            ).fetchall()
        ]
    assert "finished" in turns
    assert _goal_row(db, goal_id)["finished_at"] is not None


def _make_reachable(db, customer_ids: list[str], start_chat_id: int = 300001) -> None:
    with db.pool.connection() as conn, conn.transaction():
        for offset, customer_id in enumerate(customer_ids):
            conn.execute(
                "update conversations set telegram_chat_id = %s where customer_id = %s::uuid",
                (start_chat_id + offset, customer_id),
            )


def test_plan_leaves_out_unreachable_buyer(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    _, question_result = _ask_and_handle(db)
    reply_view = question_result["reply_view"]
    follow_up_targets = {item["target"] for item in reply_view["items"] if item["agent"] == "follow_up"}
    missed_follow_up_targets = {m["target"] for m in reply_view["missed_work"] if m["kind"] == "follow_up"}

    assert follow_up_targets == {buyer_ids["B1"]}
    assert missed_follow_up_targets == {buyer_ids["B1"]}
    for unreachable in ("B2", "B6", "B8"):
        assert buyer_ids[unreachable] not in follow_up_targets
        assert buyer_ids[unreachable] not in missed_follow_up_targets


def test_do_all_queues_no_unreachable_follow_up(db):
    buyer_ids, _ = _seed_prototype(db)
    _make_reachable(db, [buyer_ids["B1"]])

    inputs = store.load_team_inputs(db, AS_OF)
    unfiltered_plan = runner.build_plan_view(replace(inputs, deliverable_customer_ids=None), AS_OF)
    all_items = [item["item"] for item in unfiltered_plan["items"]]

    goal_id, _ = _start_and_handle_goal(db, all_items, text="Do all")
    with db.pool.connection() as conn:
        follow_up_tasks = {
            row["task"]
            for row in conn.execute(
                "select task from jobs where goal_id = %s and agent = 'follow_up'",
                (goal_id,),
            ).fetchall()
        }

    assert follow_up_tasks == {f"follow_up:{buyer_ids['B1']}"}


def test_plan_without_deliverable_set_unchanged(db):
    buyer_ids, _ = _seed_prototype(db)
    inputs = store.load_team_inputs(db, AS_OF)
    plan = runner.build_plan_view(replace(inputs, deliverable_customer_ids=None), AS_OF)
    follow_up_targets = {item["target"] for item in plan["items"] if item["agent"] == "follow_up"}
    assert follow_up_targets == {buyer_ids["B1"], buyer_ids["B2"], buyer_ids["B6"], buyer_ids["B8"]}
