from collections import Counter
from datetime import date, datetime
import re

from geco_bot.db import Database
from geco_bot.team import calc, store

SUGGESTED_QUESTIONS = {
    "running_low": "What is running low?",
    "gone_quiet": "Who has gone quiet?",
    "offer_recipients": "Who gets the Offer?",
    "why_amount": "Why this many?",
    "saved_offers": "Which Offers are saved?",
    "prepare": "What should we prepare for?",
    "progress": "How is it going?",
}

QUESTION_TO_KEY = {text: key for key, text in SUGGESTED_QUESTIONS.items()}

MAX_PLAN_ITEMS = 20

_WHICH_PRODUCT_REPLY = (
    "Advice only (no work started): Which product do you mean? "
    "Please name an exact product or SKU from the catalog."
)


def empty_advice_view() -> dict:
    return {
        "advice_only": True,
        "items": [],
        "missed_work": [],
        "refused_items": [],
    }


def _format_date(dt: datetime) -> str:
    if dt.tzinfo is not None:
        return dt.astimezone(calc.MANILA_TZ).date().isoformat()
    return dt.date().isoformat()


def _match_product(
    products: list[calc.ProductStock],
    sku: str | None,
    staff_text: str,
) -> calc.ProductStock | None:
    if sku is not None and sku.strip():
        target = sku.strip().lower()
        for product in products:
            if product.sku.lower() == target:
                return product
        return None

    text_lower = staff_text.strip().lower()
    if not text_lower:
        return None

    matched_products: list[tuple[calc.ProductStock, list[tuple[int, int]]]] = []
    for product in products:
        sku_term = product.sku.strip().lower()
        name_term = product.name.strip().lower()
        spans: list[tuple[int, int]] = []
        for term in (sku_term, name_term):
            if not term:
                continue
            pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
            spans.extend(match.span() for match in re.finditer(pattern, text_lower))
        if spans:
            matched_products.append((product, spans))

    kept: list[calc.ProductStock] = []
    for idx, (product, spans) in enumerate(matched_products):
        other_spans = [
            span
            for other_idx, (_, other_list) in enumerate(matched_products)
            if other_idx != idx
            for span in other_list
        ]
        has_uncontained = any(
            not any(os <= s and e <= oe and (s, e) != (os, oe) for os, oe in other_spans)
            for s, e in spans
        )
        if has_uncontained:
            kept.append(product)

    if len(kept) == 1:
        return kept[0]
    return None


def _build_default_plan(inputs: store.TeamInputs, as_of: date) -> tuple[dict, int]:
    orders = calc.order_suggestions(inputs.products, inputs.events, as_of)
    products_by_sku = {p.sku: p for p in inputs.products}
    follow_ups = [
        s
        for s in calc.follow_up_suggestions(
            inputs.buyers,
            inputs.offers,
            products_by_sku,
            inputs.tier_prices,
            inputs.events,
            as_of,
        )
        if s.customer_id not in inputs.queued_customer_ids
    ]
    missed = calc.missed_work(orders, follow_ups, inputs.drafted_skus, inputs.sent_customer_ids)
    all_items: list[dict] = []
    restock_item_by_sku: dict[str, str] = {}
    for suggestion in orders:
        item_text = f"Restock {suggestion.sku} ({suggestion.name}): {suggestion.packs} packs ({suggestion.quantity} units)"[:200]
        restock_item_by_sku[suggestion.sku] = item_text
        reason = (
            f"Stock {suggestion.stock_qty}, on the way {suggestion.on_the_way_qty}, "
            f"expected sales {suggestion.expected_sales}, min {suggestion.min_stock}; "
            f"order {suggestion.packs} packs ({suggestion.quantity})"
        )[:300]
        all_items.append(
            {
                "item": item_text,
                "agent": "restock",
                "task": f"restock:{suggestion.sku}"[:60],
                "target": suggestion.sku,
                "reason": reason,
                "ai_reason": None,
                "waits_for": None,
            }
        )
    for suggestion in follow_ups:
        item_text = (
            f"Follow up {suggestion.name} ({suggestion.customer_id}): {suggestion.discount_pct}% offer on {suggestion.sku}"
            if suggestion.offer_id is not None
            else f"Follow up {suggestion.name} ({suggestion.customer_id}): reminder"
        )[:200]
        reason = (
            f"Quiet buyer {suggestion.name}; offer #{suggestion.offer_id} ({suggestion.discount_pct}% off {suggestion.sku})"
            if suggestion.offer_id is not None
            else f"Quiet buyer {suggestion.name}; send reminder (no eligible offer)"
        )[:300]
        waits_for = restock_item_by_sku.get(suggestion.sku) if suggestion.sku is not None else None
        all_items.append(
            {
                "item": item_text,
                "agent": "follow_up",
                "task": f"follow_up:{suggestion.customer_id}"[:60],
                "target": suggestion.customer_id,
                "reason": reason,
                "ai_reason": None,
                "waits_for": waits_for,
            }
        )
    omitted = max(0, len(all_items) - MAX_PLAN_ITEMS)
    plan_view = {
        "advice_only": True,
        "items": all_items[:MAX_PLAN_ITEMS],
        "missed_work": [{"kind": m.kind, "target": m.target, "reason": m.reason} for m in missed],
        "refused_items": [],
    }
    return plan_view, omitted


def answer_running_low(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    suggestions = calc.order_suggestions(inputs.products, inputs.events, as_of)
    if not suggestions:
        return "Advice only (no work started): No products are running low right now.", empty_advice_view()
    parts = [
        f"{s.sku} ({s.name}): stock {s.stock_qty}, min {s.min_stock}, order {s.packs} packs"
        for s in suggestions
    ]
    return f"Advice only (no work started): {'; '.join(parts)}.", empty_advice_view()


def answer_gone_quiet(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    quiet = [b for b in inputs.buyers if calc.is_quiet_buyer(b)]
    if not quiet:
        return "Advice only (no work started): No buyers have gone quiet right now.", empty_advice_view()
    parts = [
        f"{b.name} ({b.days_since_order} days since order, usual gap {b.usual_gap_days} days)"
        for b in quiet
    ]
    return f"Advice only (no work started): {'; '.join(parts)}.", empty_advice_view()


def answer_offer_recipients(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    products_by_sku = {p.sku: p for p in inputs.products}
    recipients = [
        s
        for s in calc.follow_up_suggestions(
            inputs.buyers,
            inputs.offers,
            products_by_sku,
            inputs.tier_prices,
            inputs.events,
            as_of,
        )
        if s.offer_id is not None
    ]
    if not recipients:
        return "Advice only (no work started): No buyers qualify for an Offer right now.", empty_advice_view()
    parts = [
        f"{s.name}: offer #{s.offer_id} ({s.discount_pct}% off {s.sku})"
        for s in recipients
    ]
    return f"Advice only (no work started): {'; '.join(parts)}.", empty_advice_view()


def answer_why_amount(
    inputs: store.TeamInputs,
    as_of: date,
    *,
    sku: str | None = None,
    staff_text: str = "",
) -> tuple[str, dict]:
    product = _match_product(inputs.products, sku, staff_text)
    if product is None:
        return _WHICH_PRODUCT_REPLY, empty_advice_view()

    suggestions_by_sku = {
        s.sku: s
        for s in calc.order_suggestions(inputs.products, inputs.events, as_of)
    }
    suggestion = suggestions_by_sku.get(product.sku)
    if suggestion is not None:
        reply = (
            f"Advice only (no work started): {product.sku} ({product.name}): "
            f"expected sales {suggestion.expected_sales}, stock {suggestion.stock_qty}, "
            f"on the way {suggestion.on_the_way_qty}, min {suggestion.min_stock}, "
            f"pack size {product.pack_size}, order {suggestion.packs} packs ({suggestion.quantity} units)."
        )
    else:
        exp = calc.expected_sales(product, inputs.events, as_of)
        reply = (
            f"Advice only (no work started): {product.sku} ({product.name}): "
            f"expected sales {exp}, stock {product.stock_qty}, "
            f"on the way {product.on_the_way_qty}, min {product.min_stock}, "
            f"pack size {product.pack_size}, 0 packs needed."
        )
    return reply, empty_advice_view()


def answer_saved_offers(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    if not inputs.offers:
        return "Advice only (no work started): No offers are saved.", empty_advice_view()
    parts = []
    for offer in inputs.offers:
        status = "active" if offer.active else "inactive"
        starts = _format_date(offer.starts_at)
        ends = _format_date(offer.ends_at)
        parts.append(
            f"#{offer.id} {offer.sku} {offer.discount_pct}% "
            f"({starts} to {ends}, min orders {offer.min_completed_orders}, {status})"
        )
    return f"Advice only (no work started): {'; '.join(parts)}.", empty_advice_view()


def answer_prepare(plan_view: dict, omitted: int = 0) -> tuple[str, dict]:
    items = plan_view.get("items") or []
    if items:
        reply = f"Advice only (no work started): {'; '.join(item['item'] for item in items)}"
        if omitted:
            reply += f" ({omitted} more left out; limit {MAX_PLAN_ITEMS})."
    else:
        reply = "Advice only (no work started): nothing needed right now."
    return reply, {**plan_view, "key": "prepare"}


def answer_progress(db: Database) -> tuple[str, dict]:
    goal = store.load_current_goal(db)
    if goal is None:
        return "Advice only (no work started): No active goal is running right now.", empty_advice_view()
    jobs = store.load_goal_jobs(db, goal["id"])
    orders = store.load_goal_supplier_orders(db, goal["id"])
    job_counts = Counter(job["status"] for job in jobs)
    order_counts = Counter(order["status"] for order in orders)
    jobs_summary = (
        ", ".join(f"{count} {status}" for status, count in sorted(job_counts.items()))
        if job_counts
        else "none"
    )
    orders_summary = (
        ", ".join(f"{count} {status}" for status, count in sorted(order_counts.items()))
        if order_counts
        else "none"
    )
    reply = (
        f"Advice only (no work started): Goal #{goal['id']} — "
        f"jobs: {jobs_summary}; supplier orders: {orders_summary}."
    )
    return reply, empty_advice_view()


def answer_question(
    db: Database,
    key: str,
    as_of: date,
    *,
    inputs: store.TeamInputs | None = None,
    sku: str | None = None,
    staff_text: str = "",
    plan_view: dict | None = None,
    omitted: int = 0,
) -> tuple[str, dict]:
    if key not in SUGGESTED_QUESTIONS:
        return cannot_help()
    if key == "progress":
        reply, reply_view = answer_progress(db)
    elif key == "prepare":
        if plan_view is None:
            resolved_inputs = inputs if inputs is not None else store.load_team_inputs(db, as_of)
            plan_view, omitted = _build_default_plan(resolved_inputs, as_of)
        reply, reply_view = answer_prepare(plan_view, omitted=omitted)
    else:
        resolved_inputs = inputs if inputs is not None else store.load_team_inputs(db, as_of)
        if key == "running_low":
            reply, reply_view = answer_running_low(resolved_inputs, as_of)
        elif key == "gone_quiet":
            reply, reply_view = answer_gone_quiet(resolved_inputs, as_of)
        elif key == "offer_recipients":
            reply, reply_view = answer_offer_recipients(resolved_inputs, as_of)
        elif key == "why_amount":
            reply, reply_view = answer_why_amount(resolved_inputs, as_of, sku=sku, staff_text=staff_text)
        elif key == "saved_offers":
            reply, reply_view = answer_saved_offers(resolved_inputs, as_of)
        else:
            return cannot_help()
    return reply, {**reply_view, "key": key}


def point_to_button(button: str | None) -> tuple[str, dict]:
    if button:
        reply = f"Advice only (no work started): Please use the {button} button on the dashboard to do that."
    else:
        reply = "Advice only (no work started): Please use the Do all, Approve, or Reject buttons on the dashboard to do that."
    return reply, {**empty_advice_view(), "key": "point_to_button"}


def ask_what_meant(question: str | None) -> tuple[str, dict]:
    cleaned = question.strip() if question else ""
    if cleaned:
        return f"Advice only (no work started): {cleaned[:200]}", {**empty_advice_view(), "key": "ask_what_meant"}
    return "Advice only (no work started): What did you mean? Please clarify your question.", {**empty_advice_view(), "key": "ask_what_meant"}


def cannot_help() -> tuple[str, dict]:
    questions = "; ".join(SUGGESTED_QUESTIONS.values())
    return (
        f"Advice only (no work started): I cannot help with that. Try asking: {questions}",
        {**empty_advice_view(), "key": "cannot_help"},
    )


def ai_failure_reply() -> tuple[str, dict]:
    questions = "; ".join(SUGGESTED_QUESTIONS.values())
    return (
        f"Advice only (no work started): Could not read that right now. Try asking: {questions}",
        {**empty_advice_view(), "key": "ai_failure_reply"},
    )
