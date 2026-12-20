from dataclasses import dataclass
from datetime import date, datetime
import logging
import threading
from typing import Literal, NotRequired, TypedDict
from zoneinfo import ZoneInfo

from geco_bot.db import Database
from geco_bot.team import agents, answers, asks, batch, calc, changes, context, event_stock, snapshot, store

log = logging.getLogger(__name__)

MAX_ITEM_LEN = 200
MAX_TASK_LEN = 60
MAX_ACTION_LEN = 200
MAX_REASON_LEN = 300
MAX_PLAN_ITEMS = 20
ANSWERED = "answered"
FALLBACK = "fallback"
STUCK = "stuck"


class PlanItemView(TypedDict):
    item: str
    agent: Literal["restock", "follow_up"]
    task: str
    target: str
    reason: str
    ai_reason: str | None
    waits_for: str | None


class ReplyView(TypedDict):
    advice_only: bool
    items: list[PlanItemView]
    missed_work: list[dict[str, str]]
    refused_items: list[str]
    key: NotRequired[str]


class LookupReplyView(ReplyView):
    follow_ups: list[str]


def _default_as_of(as_of: date | None) -> date:
    return as_of if as_of is not None else datetime.now(calc.MANILA_TZ).date()


def _format_restock_item(suggestion: calc.OrderSuggestion) -> str:
    return f"Restock {suggestion.sku} ({suggestion.name}): {suggestion.packs} packs ({suggestion.quantity} units)"[:MAX_ITEM_LEN]


def _format_restock_reason(suggestion: calc.OrderSuggestion) -> str:
    return (
        f"Stock {suggestion.stock_qty}, on the way {suggestion.on_the_way_qty}, "
        f"expected sales {suggestion.expected_sales}, min {suggestion.min_stock}; "
        f"order {suggestion.packs} packs ({suggestion.quantity})"
    )[:MAX_REASON_LEN]


def _format_follow_up_item(suggestion: calc.FollowUpSuggestion) -> str:
    text = f"Follow up {suggestion.name} ({suggestion.customer_id}): {suggestion.discount_pct}% offer on {suggestion.sku}" if suggestion.offer_id is not None else f"Follow up {suggestion.name} ({suggestion.customer_id}): reminder"
    return text[:MAX_ITEM_LEN]


def _format_follow_up_reason(suggestion: calc.FollowUpSuggestion) -> str:
    text = f"Quiet buyer {suggestion.name}; offer #{suggestion.offer_id} ({suggestion.discount_pct}% off {suggestion.sku})" if suggestion.offer_id is not None else f"Quiet buyer {suggestion.name}; send reminder (no eligible offer)"
    return text[:MAX_REASON_LEN]


def _build_plan(inputs: store.TeamInputs, as_of: date) -> tuple[ReplyView, int]:
    orders = [s for s in calc.order_suggestions(inputs.products, inputs.events, as_of) if s.sku not in inputs.queued_restock_skus]
    follow_ups = store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
    missed = calc.missed_work(orders, follow_ups, inputs.drafted_skus, inputs.sent_customer_ids)
    all_items: list[PlanItemView] = []
    restock_item_by_sku: dict[str, str] = {}
    for suggestion in orders:
        item_text = _format_restock_item(suggestion)
        restock_item_by_sku[suggestion.sku] = item_text
        all_items.append(PlanItemView(item=item_text, agent="restock", task=f"restock:{suggestion.sku}"[:MAX_TASK_LEN], target=suggestion.sku, reason=_format_restock_reason(suggestion), ai_reason=None, waits_for=None))
    for suggestion in follow_ups:
        waits_for = restock_item_by_sku.get(suggestion.sku) if suggestion.sku is not None else None
        all_items.append(PlanItemView(item=_format_follow_up_item(suggestion), agent="follow_up", task=f"follow_up:{suggestion.customer_id}"[:MAX_TASK_LEN], target=suggestion.customer_id, reason=_format_follow_up_reason(suggestion), ai_reason=None, waits_for=waits_for))
    omitted = max(0, len(all_items) - MAX_PLAN_ITEMS)
    items = all_items[:MAX_PLAN_ITEMS]
    missed_work = [{"kind": m.kind, "target": m.target, "reason": m.reason} for m in missed]
    return ReplyView(advice_only=True, items=items, missed_work=missed_work, refused_items=[]), omitted


def build_plan_view(inputs: store.TeamInputs, as_of: date) -> ReplyView:
    plan_view, _ = _build_plan(inputs, as_of)
    return plan_view


def _validate_operations_output(output: object, fixed_plan: ReplyView) -> str | None:
    if not isinstance(output, agents.OperationsOutput):
        return "Output must be OperationsOutput"
    if fixed_plan["items"] and not output.items:
        return "Must select at least one item when items are needed"
    allowed_tasks = {item["task"] for item in fixed_plan["items"]}
    seen_tasks: set[str] = set()
    for item in output.items:
        if item.task in seen_tasks:
            return f"Duplicate task {item.task}"
        if item.task not in allowed_tasks:
            return f"Task {item.task} is not in the fixed plan"
        seen_tasks.add(item.task)
    return None


def _apply_operations_items(output: agents.OperationsOutput, fixed_plan: ReplyView) -> ReplyView:
    fixed_by_task = {item["task"]: item for item in fixed_plan["items"]}
    selected_items: list[PlanItemView] = []
    for ai_item in output.items:
        base_item = fixed_by_task[ai_item.task]
        ai_reason = ai_item.reason.strip()[:MAX_REASON_LEN] if ai_item.reason and ai_item.reason.strip() else None
        selected_items.append(
            PlanItemView(
                item=base_item["item"],
                agent=base_item["agent"],
                task=base_item["task"],
                target=base_item["target"],
                reason=base_item["reason"],
                ai_reason=ai_reason,
                waits_for=base_item["waits_for"],
            )
        )
    return ReplyView(advice_only=True, items=selected_items, missed_work=fixed_plan["missed_work"], refused_items=[])


@dataclass(frozen=True)
class QuestionContext:
    inputs: store.TeamInputs
    typed_confirmation: bool = False
    snap: snapshot.Snapshot | None = None
    briefing: context.BriefingData | None = None
    stock_check: event_stock.EventStockData | None = None


def _question_loader(goal: dict, as_of: date):
    def load(source) -> QuestionContext:
        inputs = store.load_team_inputs(source, as_of)
        if goal.get("suggested_question") in answers.QUESTION_TO_KEY:
            return QuestionContext(inputs)
        if changes.is_bare_confirmation(goal.get("staff_text")) and changes.has_pending_card(source):
            return QuestionContext(inputs, typed_confirmation=True)
        try:
            snap = snapshot.build_snapshot(source, as_of)
            briefing = context.load_briefing_data(source, as_of, inputs)
            stock_data = event_stock.load(source, as_of)
        except Exception:
            return QuestionContext(inputs)
        return QuestionContext(inputs, snap=snap, briefing=briefing, stock_check=stock_data)

    return load


def _answer_from_snapshot(
    db: Database,
    goal: dict,
    as_of: date,
    snap: snapshot.Snapshot,
    decision: context.ChatDecision,
    inputs: store.TeamInputs,
    briefing: context.BriefingData | None = None,
) -> tuple[str, dict] | context.ChatDecision:
    plan = answers.plan_figures(inputs, as_of)
    current = decision
    for attempt in range(answers.MAX_REPLY_RETRIES + 1):
        if current.answer != "reply":
            return current
        problem = answers.check_reply(current.reply, snap, plan)
        if problem is None and current.reply is not None:
            return answers.answer_from_snapshot(current.reply, current.links, snap)
        if attempt == answers.MAX_REPLY_RETRIES:
            break
        try:
            current = context.decide_chat(db, goal, as_of, failure_reason=problem, snapshot_text=snap.text, data=briefing)
        except Exception:
            break
    return answers.could_not_answer()


def _routed_reply(db: Database, goal: dict, as_of: date, loaded: QuestionContext) -> tuple[str, dict] | None:
    if loaded.snap is None or loaded.briefing is None or loaded.briefing.names is None:
        return None
    try:
        read = asks.read_message(db, goal, as_of, loaded.briefing)
        names, staff_text = loaded.briefing.names, goal.get("staff_text") or ""
        recent = " ".join(f"{m.get('staff_text') or ''} {m.get('reply') or ''}" for m in loaded.briefing.recent_messages)
        if read.answer == "records":
            return asks.answer_asks(db, read, as_of, staff_text, names=names, recent=recent)
        if read.answer == "event_stock":
            return event_stock.answer(loaded.stock_check, read.event_names, read.sku)
        if read.answer == "prepare":
            fixed_plan, omitted = _build_plan(loaded.inputs, as_of)
            return answers.answer_prepare(fixed_plan, omitted)
        if read.answer == "why_amount":
            return answers.answer_question(db, "why_amount", as_of, inputs=loaded.inputs, sku=read.sku, staff_text=staff_text)
        if read.answer in ("offer_recipients", "progress"):
            return answers.answer_question(db, read.answer, as_of, inputs=loaded.inputs)
        if read.answer == "change":
            return changes.answer_changes(db, goal["id"], read.change_requests)
        if read.answer == "point_to_button":
            return answers.point_to_button(read.button)
        if read.answer == "ask_what_meant":
            return asks.question_reply(read)
        if read.answer == "talk":
            return asks.talk_reply(read, names)
    except Exception:
        log.warning("Team chat read failed; using the snapshot path", exc_info=True)
    return None


def handle_goal(db: Database, goal_id: int, as_of: date | None = None, *, goal: dict | None = None) -> dict:
    effective_date = _default_as_of(as_of)
    if goal is None:
        goal = store.load_goal(db, goal_id)
    if goal is None:
        raise ValueError(f"Goal {goal_id} not found")
    store.mark_goal_picked_up(db, goal_id)
    kind = goal["kind"]
    if kind == "question":
        loaded = batch.read_together(db, _question_loader(goal, effective_date))
        inputs = loaded.inputs
        suggested_question = goal.get("suggested_question")
        if suggested_question in answers.QUESTION_TO_KEY:
            key = answers.QUESTION_TO_KEY[suggested_question]
            if key == "prepare":
                fixed_plan, fixed_omitted = _build_plan(inputs, effective_date)
                reply, reply_view = answers.answer_question(db, key, effective_date, inputs=inputs, plan_view=fixed_plan, omitted=fixed_omitted)
            elif key == "why_amount":
                reply, reply_view = answers.answer_question(db, key, effective_date, inputs=inputs, staff_text=goal.get("staff_text") or "")
            else:
                reply, reply_view = answers.answer_question(db, key, effective_date, inputs=inputs)
        elif loaded.typed_confirmation:
            reply, reply_view = changes.typed_confirmation_reply()
        elif (routed := _routed_reply(db, goal, effective_date, loaded)) is not None:
            reply, reply_view = routed
        else:
            try:
                snap = loaded.snap
                if snap is None or loaded.briefing is None:
                    raise RuntimeError("Business snapshot could not be loaded")
                decision = context.decide_chat(db, goal, effective_date, snapshot_text=snap.text, data=loaded.briefing)
            except Exception:
                reply, reply_view = answers.ai_failure_reply()
            else:
                if decision.answer == "reply":
                    settled = _answer_from_snapshot(db, goal, effective_date, snap, decision, inputs, loaded.briefing)
                    if isinstance(settled, context.ChatDecision):
                        decision = settled
                    else:
                        reply, reply_view = settled
                        decision = None
                if decision is None:
                    pass
                elif decision.answer == "prepare":
                    fixed_plan, fixed_omitted = _build_plan(inputs, effective_date)
                    output = agents.OperationsOutput(items=decision.items)
                    reason = _validate_operations_output(output, fixed_plan)
                    if reason is not None:
                        try:
                            retry_decision = context.decide_chat(db, goal, effective_date, failure_reason=reason, data=loaded.briefing)
                        except Exception:
                            plan_view = fixed_plan
                        else:
                            if retry_decision.answer == "prepare":
                                retry_output = agents.OperationsOutput(items=retry_decision.items)
                                plan_view = _apply_operations_items(retry_output, fixed_plan) if _validate_operations_output(retry_output, fixed_plan) is None else fixed_plan
                            else:
                                plan_view = fixed_plan
                    else:
                        plan_view = _apply_operations_items(output, fixed_plan)
                    reply, reply_view = answers.answer_prepare(plan_view, fixed_omitted)
                elif decision.answer == "event_stock":
                    reply, reply_view = event_stock.answer(loaded.stock_check, decision.event_names, decision.sku)
                elif decision.answer == "why_amount":
                    reply, reply_view = answers.answer_question(db, "why_amount", effective_date, inputs=inputs, sku=decision.sku, staff_text=goal.get("staff_text") or "")
                elif decision.answer in ("running_low", "gone_quiet", "offer_recipients", "saved_offers", "progress"):
                    reply, reply_view = answers.answer_question(db, decision.answer, effective_date, inputs=inputs)
                elif decision.answer == "change":
                    reply, reply_view = changes.answer_changes(db, goal_id, decision.change_requests)
                elif decision.answer == "point_to_button":
                    reply, reply_view = answers.point_to_button(decision.button)
                elif decision.answer == "ask_what_meant":
                    reply, reply_view = answers.ask_what_meant()
                else:
                    reply, reply_view = answers.cannot_help()
        if loaded.briefing is not None and reply_view.get("key") in asks.NO_ANSWER_KEYS:
            reply, reply_view = asks.not_in_records_reply()
        store.save_goal_reply(db, goal_id, reply, reply_view, finished=True, only_if_unanswered=True)
        return {"goal_id": goal_id, "reply": reply, "reply_view": reply_view, "job_ids": []}
    if kind == "goal":
        plan = store.load_latest_question_plan(db, before_goal_id=goal_id)
        if plan is None:
            inputs = store.load_team_inputs(db, effective_date)
            plan = build_plan_view(inputs, effective_date)
        plan_by_item = {item["item"]: item for item in plan["items"]}
        matched: list[PlanItemView] = []
        seen_items: set[str] = set()
        refused_items: list[str] = []
        for picked in goal.get("picked_items") or []:
            if picked not in plan_by_item:
                refused_items.append(picked)
            elif picked not in seen_items:
                matched.append(plan_by_item[picked])
                seen_items.add(picked)
        queued_restock_skus, queued_follow_up_customer_ids = store.load_active_job_targets(db)
        ordered_matched = [
            item
            for item in sorted(matched, key=lambda item: 0 if item["waits_for"] is None else 1)
            if not (
                (item["agent"] == "restock" and item["target"] in queued_restock_skus)
                or (item["agent"] == "follow_up" and item["target"] in queued_follow_up_customer_ids)
            )
        ]
        job_ids_by_item: dict[str, int] = {}
        job_ids: list[int] = []
        created_items: list[PlanItemView] = []
        for item in ordered_matched:
            waits_for_id = job_ids_by_item.get(item["waits_for"]) if item["waits_for"] is not None else None
            job_id = store.create_job(db, goal_id, item["agent"], item["task"][:MAX_TASK_LEN], item["reason"][:MAX_REASON_LEN], waits_for=waits_for_id)
            job_ids_by_item[item["item"]] = job_id
            job_ids.append(job_id)
            created_items.append(item)
        reply_view = ReplyView(advice_only=False, items=created_items, missed_work=[], refused_items=refused_items)
        reply = f"Work started ({len(job_ids)} job(s) queued)." if job_ids else "No matching plan items; no work started."
        if refused_items:
            reply += f" Refused: {', '.join(refused_items)}."
        store.save_goal_reply(db, goal_id, reply, reply_view, finished=len(job_ids) == 0)
        return {"goal_id": goal_id, "reply": reply, "reply_view": reply_view, "job_ids": job_ids}
    raise ValueError(f"Unsupported goal kind: {kind}")


def _record_action(db: Database, job: dict, status: str) -> None:
    store.record_agent_action(db, job["agent"], job["task"][:MAX_ACTION_LEN], job["reason"][:MAX_REASON_LEN], status)


def _validate_restock_output(output: object, sku: str, suggestion: calc.OrderSuggestion | None) -> str | None:
    if not isinstance(output, agents.RestockOutput):
        return "Output must be RestockOutput"
    if output.sku != sku:
        return f"SKU mismatch: expected {sku}, got {output.sku}"
    if suggestion is None:
        return f"No restock needed for {sku}"
    if output.action != "draft":
        return f"Restock needed for {sku}; expected action 'draft', got {output.action!r}"
    if output.packs != suggestion.packs:
        return f"Packs mismatch for {sku}: expected {suggestion.packs}, got {output.packs}"
    return None


def _run_restock_job(db: Database, job: dict, as_of: date) -> dict:
    sku = job["task"].split(":", 1)[1]
    existing_order = store.load_job_supplier_order(db, job["id"])
    if existing_order is not None:
        result = {"status": "completed", "sku": sku, "order_id": existing_order["id"]}
        store.finish_job(db, job["id"], "completed", result)
        _record_action(db, job, "completed")
        if not store.has_goal_turn(db, job["goal_id"], "supplier_order"):
            order = store.load_supplier_order(db, existing_order["id"])
            lines = order.get("lines", []) if order is not None else []
            matching_line = next((line for line in lines if line["sku"] == sku), None)
            packs = matching_line.get("drafted_packs", 0) if matching_line is not None else 0
            store.add_goal_turn(db, job["goal_id"], "supplier_order", f"Drafted supplier order #{existing_order['id']} for {sku} ({packs} packs).")
        return result
    inputs = store.load_team_inputs(db, as_of)
    suggestions = calc.order_suggestions(inputs.products, inputs.events, as_of)
    suggestion = next((s for s in suggestions if s.sku == sku), None)
    if suggestion is None:
        result = {"status": "skipped", "sku": sku}
        store.finish_job(db, job["id"], "completed", result)
        _record_action(db, job, "skipped")
        return result
    try:
        output = agents.run_job(db, "restock", as_of, job=job)
        validation_error = _validate_restock_output(output, sku, suggestion)
        if validation_error is not None:
            output = agents.run_job(db, "restock", as_of, job=job, failure_reason=validation_error)
            _validate_restock_output(output, sku, suggestion)
    except Exception:
        pass
    order_id = store.draft_supplier_order(db, job["id"], [{"sku": suggestion.sku, "packs": suggestion.packs}], suggestion.supplier)
    order = store.load_supplier_order(db, order_id)
    lines = order.get("lines", []) if order is not None else []
    matching_line = next((line for line in lines if line["sku"] == suggestion.sku), None)
    if (
        order is None or order.get("status") != "waiting" or order.get("job_id") != job["id"]
        or matching_line is None or matching_line.get("drafted_packs") != suggestion.packs
        or matching_line.get("drafted_packs", 0) * matching_line.get("pack_size", 0) != suggestion.quantity
    ):
        raise RuntimeError(f"Supplier order {order_id} verification failed for {suggestion.sku}")
    result = {
        "status": "completed",
        "sku": suggestion.sku,
        "order_id": order_id,
        "packs": suggestion.packs,
        "quantity": suggestion.quantity,
        "expected_sales": str(suggestion.expected_sales),
        "stock_qty": str(suggestion.stock_qty),
        "on_the_way_qty": str(suggestion.on_the_way_qty),
    }
    store.finish_job(db, job["id"], "completed", result)
    _record_action(db, job, "completed")
    if not store.has_goal_turn(db, job["goal_id"], "supplier_order"):
        store.add_goal_turn(db, job["goal_id"], "supplier_order", f"Drafted supplier order #{order_id} for {suggestion.sku} ({suggestion.packs} packs).")
    return result


def _extract_planned_offer_id(reason: str) -> int | None:
    return agents.extract_planned_offer_id(reason)


def _validate_follow_up_output(
    output: object,
    customer_id: str,
    planned_offer_id: int | None,
    buyer: calc.BuyerRecord,
    inputs: store.TeamInputs,
    products_by_sku: dict[str, calc.ProductStock],
    as_of: date,
) -> str | None:
    if not isinstance(output, agents.FollowUpOutput):
        return "Output must be FollowUpOutput"
    if output.customer_id != customer_id:
        return f"Customer mismatch: expected {customer_id}, got {output.customer_id}"
    if output.action != "queue":
        return f"Expected action 'queue', got {output.action!r}"
    if planned_offer_id is not None:
        if output.kind != "offer":
            return f"Kind mismatch: expected 'offer', got {output.kind!r}"
        if output.offer_id != planned_offer_id:
            return f"Offer mismatch: expected planned offer {planned_offer_id}, got {output.offer_id}"
        offer = next((o for o in inputs.offers if o.id == output.offer_id), None)
        if offer is None or not offer.active:
            return f"Offer {output.offer_id} is missing or inactive"
        problem = calc.offer_problem(buyer, offer, products_by_sku.get(offer.sku), inputs.tier_prices.get((buyer.tier_id, offer.sku)), inputs.events, as_of)
        if problem is not None:
            return f"Offer {output.offer_id} is invalid: {problem}"
        return None
    if output.kind != "reminder":
        return f"Kind mismatch: expected 'reminder', got {output.kind!r}"
    if output.offer_id is not None:
        return "Reminder kind must not have an offer_id"
    return None


def _run_follow_up_job(db: Database, job: dict, as_of: date) -> dict:
    customer_id = job["task"].split(":", 1)[1]
    inputs = store.load_team_inputs(db, as_of)
    buyer = next((b for b in inputs.buyers if b.customer_id == customer_id), None)
    if buyer is None:
        raise RuntimeError(f"Buyer {customer_id} not found")
    if customer_id in inputs.queued_customer_ids:
        existing_follow_up = store.load_queued_follow_up_for_job(db, customer_id, job["id"])
        if existing_follow_up is not None:
            result = {
                "status": "completed",
                "customer_id": customer_id,
                "follow_up_id": existing_follow_up["id"],
                "kind": existing_follow_up["kind"],
                "offer_id": existing_follow_up["offer_id"],
            }
            store.finish_job(db, job["id"], "completed", result)
            _record_action(db, job, "completed")
            return result
        raise RuntimeError(f"Buyer {customer_id} already has a queued follow-up")
    if not calc.is_quiet_buyer(buyer) or calc.buyer_problem(buyer) is not None:
        raise RuntimeError(f"Buyer {customer_id} is not eligible for follow-up")
    planned_offer_id = agents.extract_planned_offer_id(job["reason"])
    products_by_sku = {p.sku: p for p in inputs.products}
    if planned_offer_id is not None:
        offer = next((o for o in inputs.offers if o.id == planned_offer_id), None)
        if offer is None or not offer.active:
            raise RuntimeError(f"Planned offer {planned_offer_id} is missing or inactive")
        problem = calc.offer_problem(buyer, offer, products_by_sku.get(offer.sku), inputs.tier_prices.get((buyer.tier_id, offer.sku)), inputs.events, as_of)
        if problem is not None:
            raise RuntimeError(f"Planned offer {planned_offer_id} is invalid: {problem}")
        default_kind, default_offer_id = "offer", offer.id
    else:
        default_kind, default_offer_id = "reminder", None
    ai_output: agents.FollowUpOutput | None = None
    try:
        output = agents.run_job(db, "follow_up", as_of, job=job)
        validation_error = _validate_follow_up_output(output, customer_id, planned_offer_id, buyer, inputs, products_by_sku, as_of)
        if validation_error is not None:
            output = agents.run_job(db, "follow_up", as_of, job=job, failure_reason=validation_error)
            validation_error = _validate_follow_up_output(output, customer_id, planned_offer_id, buyer, inputs, products_by_sku, as_of)
        if validation_error is None:
            ai_output = output
    except Exception:
        ai_output = None
    if ai_output is not None:
        kind, offer_id = ai_output.kind, ai_output.offer_id
    else:
        kind, offer_id = default_kind, default_offer_id
    follow_up_id = store.insert_follow_up(db, customer_id, offer_id, kind)
    follow_up = store.load_follow_up(db, follow_up_id)
    if (
        follow_up is None or follow_up.get("sent_at") is not None
        or str(follow_up.get("customer_id")) != customer_id
        or follow_up.get("offer_id") != offer_id or follow_up.get("kind") != kind
    ):
        raise RuntimeError(f"Follow-up {follow_up_id} verification failed")
    result = {"status": "completed", "customer_id": customer_id, "follow_up_id": follow_up_id, "kind": kind, "offer_id": offer_id}
    store.finish_job(db, job["id"], "completed", result)
    _record_action(db, job, "completed")
    return result


def _fail_waiting_jobs(db: Database, failed_job: dict) -> None:
    goal_jobs = store.load_goal_jobs(db, failed_job["goal_id"])
    waiting_by_parent: dict[int, list[dict]] = {}
    for candidate in goal_jobs:
        if candidate["waits_for"] is not None and candidate["status"] not in ("completed", "failed"):
            waiting_by_parent.setdefault(candidate["waits_for"], []).append(candidate)
    frontier = [failed_job]
    while frontier:
        parent = frontier.pop(0)
        for waiting_job in waiting_by_parent.pop(parent["id"], []):
            reason = {"error": f"Waited for failed job #{parent['id']} ({parent['task']})"}
            store.finish_job(db, waiting_job["id"], "failed", reason)
            _record_action(db, waiting_job, "failed")
            frontier.append(waiting_job)


def run_next_job(db: Database, as_of: date | None = None) -> dict | None:
    effective_date = _default_as_of(as_of)
    job = store.claim_next_job(db)
    if job is None:
        return None
    try:
        if job["agent"] == "restock":
            result = _run_restock_job(db, job, effective_date)
        elif job["agent"] == "follow_up":
            result = _run_follow_up_job(db, job, effective_date)
        else:
            raise ValueError(f"Unknown agent {job['agent']}")
    except Exception as exc:
        result = {"error": str(exc)}
        store.finish_job(db, job["id"], "failed", result)
        _record_action(db, job, "failed")
        _fail_waiting_jobs(db, job)
    sync_goal_turns(db, job["goal_id"])
    return {"job_id": job["id"], "goal_id": job["goal_id"], "agent": job["agent"], "task": job["task"], "result": result}


def run_pending_jobs(db: Database, as_of: date | None = None) -> list[dict]:
    results = []
    while (result := run_next_job(db, as_of)) is not None:
        results.append(result)
    for goal_id in store.load_open_goal_ids(db):
        sync_goal_turns(db, goal_id)
    return results


def sync_goal_turns(db: Database, goal_id: int) -> str | None:
    jobs = store.load_goal_jobs(db, goal_id)
    if not jobs or any(j["status"] not in ("completed", "failed") for j in jobs):
        return None
    orders = store.load_goal_supplier_orders(db, goal_id)
    if any(o["status"] == "waiting" for o in orders):
        return None
    if store.has_goal_turn(db, goal_id, "finished"):
        return None
    store.add_goal_turn(db, goal_id, "finished", "All jobs finished.", finished=True)
    store.mark_goal_finished(db, goal_id)
    return "finished"


def _local_now(now: datetime | None, business_timezone: str) -> datetime:
    tz = ZoneInfo(business_timezone)
    if now is None:
        return datetime.now(tz)
    return now.replace(tzinfo=tz) if now.tzinfo is None else now.astimezone(tz)


def create_opening_if_due(
    db: Database,
    now: datetime | None = None,
    business_days: tuple[int, ...] = (0, 1, 2, 3, 4, 5),
    business_start_hour: int = 8,
    business_end_hour: int = 17,
    business_timezone: str = "Asia/Manila",
) -> int | None:
    current = _local_now(now, business_timezone)
    if current.weekday() not in business_days or not (business_start_hour <= current.hour < business_end_hour):
        return None
    if store.load_agents_paused(db):
        return None
    manila_now = current.astimezone(calc.MANILA_TZ)
    as_of = manila_now.date()
    if store.has_opening_for_day(db, as_of):
        return None
    inputs = store.load_team_inputs(db, as_of)
    orders = [s for s in calc.order_suggestions(inputs.products, inputs.events, as_of) if s.sku not in inputs.queued_restock_skus]
    follow_ups = store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
    jobs = [
        {
            "agent": "restock",
            "task": f"restock:{s.sku}"[:MAX_TASK_LEN],
            "reason": _format_restock_reason(s),
        }
        for s in orders
    ] + [
        {
            "agent": "follow_up",
            "task": f"follow_up:{s.customer_id}"[:MAX_TASK_LEN],
            "reason": _format_follow_up_reason(s),
        }
        for s in follow_ups
    ]
    parts = []
    if orders:
        parts.append(f"Restock: {', '.join(s.name for s in orders)}.")
    if follow_ups:
        parts.append(f"Follow-up will contact: {', '.join(s.name for s in follow_ups)}.")
    reply = f"Good morning. {' '.join(parts)}" if parts else "Good morning. Nothing needs doing today."
    return store.create_opening_goal(db, as_of, reply, jobs, created_at=manila_now)


def _sync_open_goals(db: Database) -> None:
    for goal_id in store.load_open_goal_ids(db):
        sync_goal_turns(db, goal_id)


def _handle_waiting_goal(db: Database, goal: dict, as_of: date) -> str:
    try:
        handle_goal(db, goal["id"], as_of=as_of, goal=goal)
        return ANSWERED
    except Exception:
        log.exception("Failed to handle waiting goal %s", goal["id"])
    try:
        store.mark_goal_picked_up(db, goal["id"])
        existing_jobs = store.load_goal_jobs(db, goal["id"]) if goal["kind"] == "goal" else []
        if existing_jobs:
            store.save_goal_reply(
                db,
                goal["id"],
                f"Work started ({len(existing_jobs)} job(s) queued).",
                ReplyView(advice_only=False, items=[], missed_work=[], refused_items=[]),
                finished=False,
            )
        else:
            store.save_goal_reply(
                db,
                goal["id"],
                "Sorry, I could not answer that. Please ask again.",
                answers.empty_advice_view(),
                finished=True,
                only_if_unanswered=goal["kind"] == "question",
            )
    except Exception:
        log.exception("Failed to save fallback reply for goal %s", goal["id"])
        return STUCK
    return FALLBACK


def answer_next_question(db: Database, now: datetime | None = None, business_timezone: str = "Asia/Manila") -> int | None:
    goal = store.load_next_waiting_question(db)
    if goal is None:
        return None
    as_of = _local_now(now, business_timezone).astimezone(calc.MANILA_TZ).date()
    outcome = _handle_waiting_goal(db, goal, as_of)
    return None if outcome == STUCK else goal["id"]


def run_team_pass(
    db: Database,
    now: datetime | None = None,
    business_days: tuple[int, ...] = (0, 1, 2, 3, 4, 5),
    business_start_hour: int = 8,
    business_end_hour: int = 17,
    business_timezone: str = "Asia/Manila",
    *,
    stop_event: threading.Event | None = None,
) -> dict:
    current = _local_now(now, business_timezone)
    as_of = current.astimezone(calc.MANILA_TZ).date()
    paused = store.load_agents_paused(db)
    answered: list[int] = []
    for goal in store.load_waiting_goals(db):
        if paused:
            continue
        if _handle_waiting_goal(db, goal, as_of) == ANSWERED:
            answered.append(goal["id"])
    if store.load_agents_paused(db) or (stop_event is not None and stop_event.is_set()):
        _sync_open_goals(db)
        return {"answered": answered, "opening_id": None, "job": None}
    opening_id = create_opening_if_due(
        db,
        now=current,
        business_days=business_days,
        business_start_hour=business_start_hour,
        business_end_hour=business_end_hour,
        business_timezone=business_timezone,
    )
    job = None if (stop_event is not None and stop_event.is_set()) else run_next_job(db, as_of=as_of)
    _sync_open_goals(db)
    return {"answered": answered, "opening_id": opening_id, "job": job}
