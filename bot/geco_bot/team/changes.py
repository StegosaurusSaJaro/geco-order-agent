from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import math
import re

from pydantic import BaseModel, Field

from geco_bot.db import Database
from geco_bot.team import answers, calc, store

CARD_KINDS = ("stock", "minimum_stock", "event", "follow_ups", "supplier_order_arrived")
MAX_CARDS_PER_REPLY = 3
MAX_COUNT = 1000000
MAX_MULTIPLIER = Decimal(1000)
MAX_EVENT_NAME_LEN = 120
MAX_TARGET_LABEL_LEN = 200
MAX_SUMMARY_LEN = 500
MAX_EVENT_PRODUCTS = 50
MULTIPLIER_STEP = Decimal("0.01")
EVENT_DATE_YEARS_BACK = 1
EVENT_DATE_YEARS_AHEAD = 2
DAYS_PER_YEAR = 365

NOT_FROM_CHAT_PAGES = {
    "price": "/inventory",
    "tier": "/signups",
    "discount": "/offers",
    "delete": "/inventory",
    "contact": "/signups",
}
NOT_FROM_CHAT_REPLY = "I can't change {what} from chat. Please do it on the {page} page."
NOT_FROM_CHAT_WHAT = {
    "price": "prices",
    "tier": "tiers",
    "discount": "discounts",
    "delete": "or delete records",
    "contact": "Buyer contact details",
}
CARD_READY_REPLY = "I made {count} Change Card(s) below. Nothing changes until you tap Confirm on a card."
NO_CARD_REPLY = "I did not make a Change Card."
UNSUPPORTED_REPLY = "I can only make Change Cards for stock, minimum stock, Events, follow-ups and supplier orders arriving."
BUYER_STOPPED_REPLY = "The Buyer at {name} turned follow-ups off, and only they can turn them back on."
DUPLICATE_EVENT_NAME_REPLY = "{name} is already an Event name. Pick a different name or change that Event."
TYPED_CONFIRMATION_REPLY = "A typed reply changes nothing. Tap Confirm on a Change Card to make a change."
TOO_MANY_CARDS_PROBLEM = f"Only {MAX_CARDS_PER_REPLY} changes at a time."

CONFIRMATION_WORDS = frozenset(
    "yes yeah yep yup ok okay okey sure confirm confirmed go ahead proceed do it y k kk".split()
)
WORD_SPLIT_PATTERN = re.compile(r"[^\W_]+")


class ChangeProposal(BaseModel):
    kind: str = Field(max_length=40)
    sku: str | None = Field(default=None, max_length=80)
    quantity: float | None = None
    account: str | None = Field(default=None, max_length=200)
    paused: bool | None = None
    event_name: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=200)
    starts_on: str | None = Field(default=None, max_length=20)
    ends_on: str | None = Field(default=None, max_length=20)
    sales_rise_from: str | None = Field(default=None, max_length=20)
    sales_rise_to: str | None = Field(default=None, max_length=20)
    multiplier: float | None = None
    skus: list[str] | None = Field(default=None, max_length=MAX_EVENT_PRODUCTS)
    supplier: str | None = Field(default=None, max_length=200)


@dataclass
class _Built:
    kind: str
    target_id: str | None
    target_label: str
    summary: str
    old_value: object
    new_value: object


@dataclass
class _Outcome:
    built: _Built | None = None
    problem: str | None = None


@dataclass
class ChangeResult:
    cards: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


def is_bare_confirmation(text: str | None) -> bool:
    words = WORD_SPLIT_PATTERN.findall((text or "").lower())
    return bool(words) and all(word in CONFIRMATION_WORDS for word in words)


def _number_text(value: Decimal) -> str:
    return str(int(value)) if value == value.to_integral_value() else str(value.normalize())


def _json_number(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _query(db: Database, sql: str, *params) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def _whole_count(quantity: float | None, label: str) -> tuple[int | None, str | None]:
    if quantity is None or isinstance(quantity, bool) or not math.isfinite(quantity):
        return None, f"{label} needs a number."
    if quantity != int(quantity):
        return None, f"{label} must be a whole number."
    if quantity < 0:
        return None, f"{label} cannot be negative."
    if quantity > MAX_COUNT:
        return None, f"{label} cannot be more than {MAX_COUNT}."
    return int(quantity), None


def _find_product(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    wanted = (text or "").strip()
    if not wanted:
        return None, "Which product?"
    rows = _query(db, "select sku, name, stock_qty, min_stock from products where upper(sku) = upper(%s)", wanted)
    if not rows:
        rows = _query(db, "select sku, name, stock_qty, min_stock from products where lower(name) = lower(%s)", wanted)
    if not rows:
        return None, "That product is not in the product list."
    if len(rows) > 1:
        return None, "That name matches more than one product."
    return rows[0], None


def _count_card(db: Database, proposal: ChangeProposal) -> _Outcome:
    product, problem = _find_product(db, proposal.sku)
    if product is None:
        return _Outcome(problem=problem)
    is_stock = proposal.kind == "stock"
    label = "Stock" if is_stock else "Minimum stock"
    new_count, problem = _whole_count(proposal.quantity, label)
    if new_count is None:
        return _Outcome(problem=problem)
    old_value = Decimal(product["stock_qty"] if is_stock else product["min_stock"])
    if old_value == new_count:
        return _Outcome(problem=f"{product['name']} already has {label.lower()} {new_count}.")
    summary = f"{product['name']} {label.lower()}: {_number_text(old_value)} to {new_count}"
    return _Outcome(_Built(proposal.kind, product["sku"], product["name"], summary[:MAX_SUMMARY_LEN], _json_number(old_value), new_count))


def _find_account(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    wanted = (text or "").strip()
    if not wanted:
        return None, "Which Account?"
    rows = _query(db, "select id::text as id, name, (follow_ups_stopped_at is not null) as paused, follow_ups_stopped_by from customers where lower(name) = lower(%s)", wanted)
    if not rows:
        return None, "That is not an Account."
    if len(rows) > 1:
        return None, "That name matches more than one Account."
    return rows[0], None


def _follow_ups_card(db: Database, proposal: ChangeProposal) -> _Outcome:
    account, problem = _find_account(db, proposal.account)
    if account is None:
        return _Outcome(problem=problem)
    if proposal.paused is None:
        return _Outcome(problem="Pause or resume?")
    if account["paused"] == proposal.paused:
        state = "paused" if proposal.paused else "on"
        return _Outcome(problem=f"Follow-ups for {account['name']} are already {state}.")
    if account["paused"] and account["follow_ups_stopped_by"] != "staff":
        return _Outcome(problem=BUYER_STOPPED_REPLY.format(name=account["name"]))
    summary = f"Follow-ups for {account['name']}: {'paused' if account['paused'] else 'on'} to {'paused' if proposal.paused else 'on'}"
    return _Outcome(
        _Built("follow_ups", account["id"], account["name"], summary, {"paused": account["paused"]}, {"paused": proposal.paused})
    )


def _supplier_order_card(db: Database, proposal: ChangeProposal) -> _Outcome:
    wanted = (proposal.supplier or "").strip()
    if not wanted:
        return _Outcome(problem="Which supplier order?")
    orders = _query(db, "select id, supplier from supplier_orders where status = 'sent' and lower(coalesce(supplier, '')) = lower(%s) order by id", wanted)
    if not orders:
        return _Outcome(problem="There is no supplier order on the way from that supplier.")
    if len(orders) > 1:
        return _Outcome(problem="More than one supplier order is on the way from that supplier.")
    order = orders[0]
    lines = _query(
        db,
        "select sol.sku, p.name, coalesce(sol.approved_packs, sol.drafted_packs) * sol.pack_size as qty"
        " from supplier_order_lines sol join products p on p.sku = sol.sku where sol.supplier_order_id = %s order by sol.sku",
        order["id"],
    )
    if not lines:
        return _Outcome(problem="That supplier order has no products.")
    old_lines = [{"sku": line["sku"], "qty": _json_number(Decimal(line["qty"]))} for line in lines]
    parts = ", ".join(f"{line['name']} {_number_text(Decimal(line['qty']))}" for line in lines)
    summary = f"Supplier order from {order['supplier']} arrived: {parts}"
    return _Outcome(
        _Built(
            "supplier_order_arrived",
            str(order["id"]),
            f"Supplier order from {order['supplier']}",
            summary[:MAX_SUMMARY_LEN],
            {"status": "sent", "lines": old_lines},
            {"status": "received"},
        )
    )


def _parse_date(text: str | None, label: str) -> tuple[date | None, str | None]:
    try:
        parsed = date.fromisoformat((text or "").strip())
    except ValueError:
        return None, f"{label} must be a real date as YYYY-MM-DD."
    today = datetime.now(calc.MANILA_TZ).date()
    earliest = today - timedelta(days=DAYS_PER_YEAR * EVENT_DATE_YEARS_BACK)
    latest = today + timedelta(days=DAYS_PER_YEAR * EVENT_DATE_YEARS_AHEAD)
    if not earliest <= parsed <= latest:
        return None, f"{label} must be between {earliest.isoformat()} and {latest.isoformat()}."
    return parsed, None


def _event_json(row: dict) -> dict:
    return {
        "name": row["name"],
        "starts_on": row["starts_on"].isoformat(),
        "ends_on": row["ends_on"].isoformat(),
        "sales_rise_from": row["sales_rise_from"].isoformat(),
        "sales_rise_to": row["sales_rise_to"].isoformat(),
        "multiplier": _json_number(Decimal(row["multiplier"])),
        "affected_skus": list(row["affected_skus"] or []),
    }


def _resolve_event_skus(db: Database, wanted: list[str]) -> tuple[list[str], str | None]:
    resolved: list[str] = []
    for text in wanted:
        product, problem = _find_product(db, text)
        if product is None:
            return [], problem
        if product["sku"] not in resolved:
            resolved.append(product["sku"])
    return resolved, None


def _event_card(db: Database, proposal: ChangeProposal) -> _Outcome:
    current = None
    if (proposal.event_name or "").strip():
        rows = _query(
            db,
            "select id, name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus from events where lower(name) = lower(%s) order by id",
            proposal.event_name.strip(),
        )
        if not rows:
            return _Outcome(problem="That is not an Event.")
        if len(rows) > 1:
            return _Outcome(problem="That name matches more than one Event.")
        current = rows[0]
    base = _event_json(current) if current else {}

    name = (proposal.name if proposal.name is not None else base.get("name") or "").strip()
    if not name or len(name) > MAX_EVENT_NAME_LEN:
        return _Outcome(problem=f"An Event needs a name of up to {MAX_EVENT_NAME_LEN} characters.")
    dates = {}
    for key in ("starts_on", "ends_on", "sales_rise_from", "sales_rise_to"):
        parsed, problem = _parse_date(getattr(proposal, key) if getattr(proposal, key) is not None else base.get(key), key.replace("_", " "))
        if parsed is None:
            return _Outcome(problem=problem)
        dates[key] = parsed
    if dates["ends_on"] < dates["starts_on"]:
        return _Outcome(problem="An Event cannot end before it starts.")
    if dates["sales_rise_to"] < dates["sales_rise_from"]:
        return _Outcome(problem="The sales rise cannot end before it starts.")

    raw_multiplier = proposal.multiplier if proposal.multiplier is not None else base.get("multiplier")
    if raw_multiplier is None or isinstance(raw_multiplier, bool) or not math.isfinite(raw_multiplier):
        return _Outcome(problem="An Event needs a sales rise multiplier.")
    try:
        multiplier = Decimal(str(raw_multiplier))
    except InvalidOperation:
        return _Outcome(problem="An Event needs a sales rise multiplier.")
    if multiplier <= 0 or multiplier >= MAX_MULTIPLIER or multiplier != multiplier.quantize(MULTIPLIER_STEP):
        return _Outcome(problem=f"The multiplier must be above 0 and below {MAX_MULTIPLIER}, with up to 2 decimals.")

    if proposal.skus is None and current is None:
        return _Outcome(problem="Which products does the Event cover?")
    skus, problem = _resolve_event_skus(db, proposal.skus) if proposal.skus is not None else (base["affected_skus"], None)
    if problem is not None:
        return _Outcome(problem=problem)

    new_value = {
        "name": name,
        "starts_on": dates["starts_on"].isoformat(),
        "ends_on": dates["ends_on"].isoformat(),
        "sales_rise_from": dates["sales_rise_from"].isoformat(),
        "sales_rise_to": dates["sales_rise_to"].isoformat(),
        "multiplier": _json_number(multiplier),
        "affected_skus": skus,
    }
    if current is not None:
        if new_value == base:
            return _Outcome(problem=f"{name} already has those values.")
        summary = f"Change Event {base['name']}: " + ", ".join(
            f"{key.replace('_', ' ')} {base[key]} to {new_value[key]}" for key in new_value if new_value[key] != base[key]
        )
        return _Outcome(_Built("event", str(current["id"]), base["name"], summary[:MAX_SUMMARY_LEN], base, new_value))
    twins = _query(db, "select 1 from events where lower(name) = lower(%s) and starts_on = %s and ends_on = %s", name, dates["starts_on"], dates["ends_on"])
    if twins:
        return _Outcome(problem=f"{name} is already an Event on those dates.")
    summary = f"Add Event {name}: {new_value['starts_on']} to {new_value['ends_on']}, sales rise x{multiplier.normalize():f} from {new_value['sales_rise_from']} to {new_value['sales_rise_to']}"
    return _Outcome(_Built("event", None, name, summary[:MAX_SUMMARY_LEN], None, new_value))


def _build(db: Database, proposal: ChangeProposal) -> _Outcome:
    if proposal.kind in ("stock", "minimum_stock"):
        return _count_card(db, proposal)
    if proposal.kind == "follow_ups":
        return _follow_ups_card(db, proposal)
    if proposal.kind == "supplier_order_arrived":
        return _supplier_order_card(db, proposal)
    if proposal.kind == "event":
        return _event_card(db, proposal)
    return _Outcome(problem=UNSUPPORTED_REPLY)


def _save_card(db: Database, goal_id: int, built: _Built) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "insert into change_cards (goal_id, kind, target_id, target_label, summary, old_value, new_value)"
            " values (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb) returning id",
            (
                goal_id,
                built.kind,
                built.target_id,
                built.target_label[:MAX_TARGET_LABEL_LEN],
                built.summary,
                json.dumps(built.old_value) if built.old_value is not None else None,
                json.dumps(built.new_value),
            ),
        ).fetchone()
    return row["id"]


def make_cards(db: Database, goal_id: int, proposals: list[ChangeProposal]) -> ChangeResult:
    result = ChangeResult()
    seen: set[tuple[str, str | None, str]] = set()
    for proposal in proposals:
        kind = proposal.kind.strip().lower()
        if kind in NOT_FROM_CHAT_PAGES:
            result.problems.append(NOT_FROM_CHAT_REPLY.format(what=NOT_FROM_CHAT_WHAT[kind], page=answers.PAGE_LINKS[NOT_FROM_CHAT_PAGES[kind]]))
            result.links.append(NOT_FROM_CHAT_PAGES[kind])
            continue
        if kind not in CARD_KINDS:
            result.problems.append(UNSUPPORTED_REPLY)
            continue
        if len(result.cards) >= MAX_CARDS_PER_REPLY:
            result.problems.append(TOO_MANY_CARDS_PROBLEM)
            break
        outcome = _build(db, proposal.model_copy(update={"kind": kind}))
        if outcome.built is None:
            result.problems.append(outcome.problem or UNSUPPORTED_REPLY)
            continue
        built = outcome.built
        key = (built.kind, built.target_id, built.target_label.lower() if built.target_id is None else "")
        if key in seen:
            if built.target_id is None:
                result.problems.append(DUPLICATE_EVENT_NAME_REPLY.format(name=built.target_label))
            continue
        seen.add(key)
        card_id = _save_card(db, goal_id, built)
        result.cards.append(
            {
                "id": card_id,
                "kind": built.kind,
                "target_label": built.target_label,
                "summary": built.summary,
                "old_value": built.old_value,
                "new_value": built.new_value,
            }
        )
    return result


def answer_changes(db: Database, goal_id: int, proposals: list[ChangeProposal]) -> tuple[str, dict]:
    result = make_cards(db, goal_id, proposals)
    lines = [CARD_READY_REPLY.format(count=len(result.cards))] if result.cards else [NO_CARD_REPLY]
    lines.extend(dict.fromkeys(result.problems))
    view = {
        **answers.empty_advice_view(),
        "advice_only": not result.cards,
        "key": "change",
        "links": answers.clean_page_links(result.links),
        "cards": result.cards,
    }
    return "\n".join(lines), view


def has_pending_card(db: Database) -> bool:
    goal_ids = [message["id"] for message in store.load_recent_chat_messages(db)]
    if not goal_ids:
        return False
    return bool(_query(db, "select 1 from change_cards where status = 'pending' and goal_id = any(%s) limit 1", goal_ids))


def typed_confirmation_reply() -> tuple[str, dict]:
    return TYPED_CONFIRMATION_REPLY, {**answers.empty_advice_view(), "key": "typed_confirmation", "links": [], "cards": []}
