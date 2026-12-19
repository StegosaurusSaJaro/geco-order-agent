from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import re

from geco_bot.db import Database
from geco_bot.team import calc, store
from geco_bot.team.snapshot import Snapshot, extract_numbers, normalize_number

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
MAX_PAGE_LINKS = 3
MAX_REPLY_RETRIES = 1
MAX_REASON_ITEMS = 8

PAGE_LINKS = {
    "/inventory": "Inventory",
    "/orders": "Orders",
    "/offers": "Offers",
    "/knowledge": "Knowledge",
    "/reports": "Reports",
    "/activity": "Activity",
    "/questions": "Questions",
    "/flagged": "Flagged",
    "/signups": "Signups",
    "/words": "Words",
    "/conversations": "Conversations",
}

SKU_PATTERN = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")
THOUSANDS_PATTERN = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
SPACE_THOUSANDS_PATTERN = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:[^\S\r\n]\d{3})+(?!\d)")
SPACE_CHARS_PATTERN = re.compile(r"[^\S\r\n]")
DOT_THOUSANDS_PATTERN = re.compile(r"(?<![\d.,])[1-9]\d{0,2}(?:\.\d{3})+(?!\d)")
MAGNITUDES = {"k": 1000, "m": 1000000, "b": 1000000000}
MAGNITUDE_PATTERN = re.compile(r"(?<![\w.-])(\d+(?:\.\d+)?)(?:\s?([kK])|([mMbB]))\b")
GLUED_SUFFIX_PATTERN = re.compile(r"(?<![\w.-])\d+(?:[.,]\d+)*([^\W\d_]+)\b")
UNIT_AFTER_NUMBER_PATTERN = re.compile(r"\d\s?([^\W\d_]+)")
UNIT_FIELD_PATTERN = re.compile(r"\bunit ([^|\n]+)")
ORDINAL_SUFFIXES = frozenset({"st", "nd", "rd", "th"})
ISO_DATE_PATTERN = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
MONTH_NAMES = (
    "january february march april may june july august september october november december".split()
)
MONTH_ABBREVIATIONS = ("jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec")
MONTH_NAME_PATTERN = (
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|(?-i:May|MAY)|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
MONTH_DAY_PATTERN = re.compile(
    rf"\b{MONTH_NAME_PATTERN}\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}})\b)?", re.IGNORECASE
)
DAY_MONTH_PATTERN = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTH_NAME_PATTERN}\b(?:,?\s+(\d{{4}})\b)?", re.IGNORECASE
)
MONTH_YEAR_PATTERN = re.compile(rf"\b{MONTH_NAME_PATTERN}\.?\s+(\d{{4}})\b", re.IGNORECASE)
YEAR_FOLLOWERS = "we our the sales total so sold orders was were is are and compared versus vs with from there it you has had have up down"
YEAR_LABEL_PATTERN = re.compile(
    r"\((\d{4})\)"
    r"|\b(?:in|for|during|since|year)\s+(20\d\d)(?=[^\S\n]*(?:[,.:;)!?\n]|$)|\s+(?:" + YEAR_FOLLOWERS.replace(" ", "|") + r")\b)"
    r"|(?<![\w-])(\d{4})(?=\s+so far)"
    r"|(?<![\w-])(20\d\d)(?=\s+(?:total|totals|sales)\b)"
    r"|(?:(?m:^)|(?<=(?m:^)- )|(?<=(?m:^)\* ))(20\d\d)(?=[^\S\n]*:)",
    re.IGNORECASE,
)
FRACTION_SIGN_PATTERN = re.compile(r"[\u00bc-\u00be\u2150-\u215f\u2189]|\d\s*/\s*\d")
PERIOD_WORDS = frozenset(
    "day days week weeks month months year years sales sold selling period season term calendar fiscal quarterly".split()
)
PERIOD_WINDOW_WORDS = 8
QUARTER_PATTERN = re.compile(r"quarters?$")
OF_PATTERN = re.compile(r"\s+of\b")
FRACTION_WORD_PATTERN = re.compile(
    r"\b(?:halves|half|(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d+)[\s-]+"
    r"(?:thirds?|fourths?|quarters?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?))\b"
)
COMMA_DECIMAL_PATTERN = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")
CAPITALISED_WORD_PATTERN = re.compile(r"(?<![\w'])[^\W\d_]+(?:['-][^\W\d_]+)*")
SENTENCE_START_PATTERN = re.compile(r"(?:^|[.!?:\n]\s*|[-*]\s+)$")
SENTENCE_SPLIT_PATTERN = re.compile(r"(?<=[.!?;])\s+|\n")
WORD_PATTERN = re.compile(r"[^\W\d_]+")
WORD_PART_SPLIT_PATTERN = re.compile(r"[-']")
NUMBER_TOKEN_PATTERN = re.compile(r"\d+(?:\.\d+)?|[^\W\d_]+")
SECTION_HEADING_PATTERN = re.compile(r"^## (.+)$")
TIER_PRICE_PATTERN = re.compile(r"(.+) price (?:not recorded|\S+)")
FIELD_SEPARATOR = " | "
TODAY_ACCOUNTS_PREFIX = "Accounts "
TODAY_COUNT_LINE_PATTERN = re.compile(r"(open Buyer questions|orders held for review) (\d+)")
TODAY_SUBJECT_PATTERNS = {
    "open Buyer questions": r"(?:open\s+buyer|open|buyer)\s+questions?",
    "orders held for review": r"held\s+orders?|orders?\s+(?:held(?:\s+for\s+review)?|on\s+hold)",
}
PERIOD_PHRASES = {
    "same month last year": r"same month (?:of )?last year",
    "this month so far": r"this month(?: so far)?|so far this month|(?:the )?month so far|month[- ]to[- ]date|(?:the )?current month",
    "last month": r"last month|previous month",
    "this year so far": r"this year(?: so far)?|so far this year|(?:the )?year so far|year[- ]to[- ]date|this calendar year",
    "last year": r"last year|previous year|last calendar year",
    "today": r"today",
}
CURRENCY_FIELD_PATTERN = re.compile(r"\d (?=[A-Z]{3}\b)([A-Z]{3})\b")
PERIOD_LINE_PATTERN = re.compile(r"(.+?) \((.+)\)")
CONTRACTION_PARTS = frozenset({"s", "m", "re", "ll", "d", "t", "ve"})
SENTENCE_OPENERS = frozenset(
    "the we you it there our your this that yes no sorry sure "
    "nothing nobody none currently right here based please use see most both items all some each every "
    "today also so if for in on at as by from "
    "orders order sales supplier suppliers open stock restock review check confirm approve answer answers last compared only".split()
)
ALLOWED_CAPITALISED_WORDS = frozenset(MONTH_ABBREVIATIONS) | frozenset(
    "i january february march april may june july august september october november december "
    "monday tuesday wednesday thursday friday saturday sunday "
    "staff account accounts event events page link links offer offers buyer buyers operations assistant "
    "telegram geco php manila philippines do all approve reject".split()
)
NUMBER_UNITS = {
    word: value
    for value, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
        "sixteen seventeen eighteen nineteen".split()
    )
}
NUMBER_TENS = {
    word: value * 10
    for value, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)
}
NUMBER_MULTIPLIERS = {"dozen": 12, "score": 20, "gross": 144}
NUMBER_COUPLE = "couple"
GATED_NUMBER_WORDS = frozenset({"score", "gross", NUMBER_COUPLE})
ARTICLE_WORDS = frozenset({"a", "an"})
NUMBER_HUNDRED = "hundred"
NUMBER_SCALES = {"thousand": 1000, "million": 1000000}
LONE_ONE_PREVIOUS_WORDS = frozenset("the this that no any each every which another".split())
LONE_ONE_NEXT_WORDS = frozenset("of that which who".split())
MISSING_VALUE_WORDS = ("cost", "costs", "price", "prices", "stock", "minimum", "sold", "total")
MISSING_VALUE_PATTERN = re.compile(r"\b(" + "|".join(MISSING_VALUE_WORDS) + r")\b", re.IGNORECASE)
MISSING_VALUE_SAFE_PREVIOUS_WORDS = {
    "stock": frozenset({"of", "in", "on", "minimum", "low", "enough", "more", "new", "extra", "safety"}),
    "total": frozenset({"in"}),
}
MISSING_VALUE_ANY_SAFE_PREVIOUS_WORDS = frozenset(
    "the its their our your a an this that of per no any each every than above below under over with without".split()
)
MISSING_VALUE_ENDERS = ".!?;)\n"
MISSING_VALUE_SEPARATORS = ",:"
MISSING_VALUE_EMPHASIS = " \t*_`~"
PARTIAL_REASON_PATTERN = re.compile(r"partial total: [^|\n]*")
BULLET_LEAD_PATTERN = re.compile(r"\n[^\S\n]*- \S")
HONEST_REPLY = "I could not answer that from what I have in front of me. Try asking it another way."

_WHICH_PRODUCT_REPLY = (
    "Which product do you mean? "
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
    follow_ups = store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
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
        return "No products are running low right now.", empty_advice_view()
    parts = [
        f"{s.sku} ({s.name}): stock {s.stock_qty}, min {s.min_stock}, order {s.packs} packs"
        for s in suggestions
    ]
    return f"{'; '.join(parts)}.", empty_advice_view()


def answer_gone_quiet(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    quiet = [b for b in inputs.buyers if calc.is_quiet_buyer(b)]
    if not quiet:
        return "No buyers have gone quiet right now.", empty_advice_view()
    parts = [
        f"{b.name} ({b.days_since_order} days since order, usual gap {b.usual_gap_days} days)"
        for b in quiet
    ]
    return f"{'; '.join(parts)}.", empty_advice_view()


def answer_offer_recipients(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    recipients = [
        s
        for s in store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
        if s.offer_id is not None
    ]
    if not recipients:
        return "No buyers qualify for an Offer right now.", empty_advice_view()
    parts = [
        f"{s.name}: offer #{s.offer_id} ({s.discount_pct}% off {s.sku})"
        for s in recipients
    ]
    return f"{'; '.join(parts)}.", empty_advice_view()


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
            f"{product.sku} ({product.name}): "
            f"expected sales {suggestion.expected_sales}, stock {suggestion.stock_qty}, "
            f"on the way {suggestion.on_the_way_qty}, min {suggestion.min_stock}, "
            f"pack size {product.pack_size}, order {suggestion.packs} packs ({suggestion.quantity} units)."
        )
    else:
        exp = calc.expected_sales(product, inputs.events, as_of)
        reply = (
            f"{product.sku} ({product.name}): "
            f"expected sales {exp}, stock {product.stock_qty}, "
            f"on the way {product.on_the_way_qty}, min {product.min_stock}, "
            f"pack size {product.pack_size}, 0 packs needed."
        )
    return reply, empty_advice_view()


def answer_saved_offers(inputs: store.TeamInputs, as_of: date) -> tuple[str, dict]:
    if not inputs.offers:
        return "No offers are saved.", empty_advice_view()
    parts = []
    for offer in inputs.offers:
        status = "active" if offer.active else "inactive"
        starts = _format_date(offer.starts_at)
        ends = _format_date(offer.ends_at)
        parts.append(
            f"#{offer.id} {offer.sku} {offer.discount_pct}% "
            f"({starts} to {ends}, min orders {offer.min_completed_orders}, {status})"
        )
    return f"{'; '.join(parts)}.", empty_advice_view()


def answer_prepare(plan_view: dict, omitted: int = 0) -> tuple[str, dict]:
    items = plan_view.get("items") or []
    if items:
        reply = "; ".join(item["item"] for item in items)
        if omitted:
            reply += f" ({omitted} more left out; limit {MAX_PLAN_ITEMS})."
    else:
        reply = "Nothing needed right now."
    return reply, {**plan_view, "key": "prepare"}


def answer_progress(db: Database) -> tuple[str, dict]:
    goal = store.load_current_goal(db)
    if goal is None:
        return "No active goal is running right now.", empty_advice_view()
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
        f"Goal #{goal['id']} — "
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
        reply = f"Please use the {button} button on the dashboard to do that."
    else:
        reply = "Please use the Do all, Approve, or Reject buttons on the dashboard to do that."
    return reply, {**empty_advice_view(), "key": "point_to_button"}


def ask_what_meant(question: str | None = None) -> tuple[str, dict]:
    questions = "; ".join(SUGGESTED_QUESTIONS.values())
    return (
        f"What did you mean? Try asking: {questions}",
        {**empty_advice_view(), "key": "ask_what_meant"},
    )


def cannot_help() -> tuple[str, dict]:
    questions = "; ".join(SUGGESTED_QUESTIONS.values())
    return (
        f"I cannot help with that. Try asking: {questions}",
        {**empty_advice_view(), "key": "cannot_help"},
    )


def ai_failure_reply() -> tuple[str, dict]:
    questions = "; ".join(SUGGESTED_QUESTIONS.values())
    return (
        f"Could not read that right now. Try asking: {questions}",
        {**empty_advice_view(), "key": "ai_failure_reply"},
    )


def clean_page_links(links: list[str]) -> list[dict[str, str]]:
    kept: list[dict[str, str]] = []
    for href in links:
        label = PAGE_LINKS.get(href.strip())
        if label is None or any(item["href"] == href.strip() for item in kept):
            continue
        kept.append({"label": label, "href": href.strip()})
        if len(kept) == MAX_PAGE_LINKS:
            break
    return kept


@dataclass(frozen=True, eq=False)
class PlanFigures:
    all_numbers: frozenset[str]
    by_name: dict[str, frozenset[str]]


NO_PLAN_FIGURES = PlanFigures(frozenset(), {})


def plan_figures(inputs: store.TeamInputs, as_of: date) -> PlanFigures:
    orders = calc.order_suggestions(inputs.products, inputs.events, as_of)
    follow_ups = store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
    missed = calc.missed_work(orders, follow_ups, inputs.drafted_skus, inputs.sent_customer_ids)
    by_name: dict[str, frozenset[str]] = {}
    shown = [
        (
            (order.sku, order.name),
            f"{order.sku} {order.name} {order.packs} {order.quantity} {order.stock_qty} "
            f"{order.on_the_way_qty} {order.expected_sales} {order.min_stock}",
        )
        for order in orders
    ] + [
        (
            (follow_up.name,),
            f"{follow_up.sku or ''} {follow_up.offer_id if follow_up.offer_id is not None else ''} "
            f"{follow_up.discount_pct if follow_up.offer_id is not None else ''}",
        )
        for follow_up in follow_ups
    ]
    for names, text in shown[:MAX_PLAN_ITEMS]:
        numbers = extract_numbers(text)
        for name in names:
            key = name.strip().lower()
            by_name[key] = by_name.get(key, frozenset()) | numbers
    all_numbers = frozenset().union(*by_name.values(), *(extract_numbers(item.reason) for item in missed))
    return PlanFigures(all_numbers=all_numbers, by_name=by_name)


@dataclass(frozen=True, eq=False)
class _Entity:
    kind: str
    terms: tuple[str, ...]
    numbers: frozenset[str]
    dates: frozenset[str]
    own_numbers: frozenset[str] = frozenset()
    today_counts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, eq=False)
class _PeriodRef:
    name: str
    phrase: re.Pattern
    label: re.Pattern | None
    label_is_year: bool
    numbers: frozenset[str]


@dataclass(frozen=True, eq=False)
class _Catalog:
    phrases: frozenset[tuple[str, ...]]
    max_phrase_length: int
    entities: list[_Entity]
    name_pattern: re.Pattern | None
    periods: tuple[_PeriodRef, ...] = ()
    today_numbers: frozenset[str] = frozenset()
    currencies: frozenset[str] = frozenset()
    reason_months: frozenset[tuple[int, str]] = frozenset()
    sales_numbers: frozenset[str] = frozenset()


def _name_tokens(text: str) -> tuple[str, ...]:
    tokens: list[str] = []
    for word in CAPITALISED_WORD_PATTERN.findall(text):
        parts = WORD_PART_SPLIT_PATTERN.split(word.lower())
        if "'" in word:
            parts = [part for part in parts if part not in CONTRACTION_PARTS]
        tokens.extend(parts)
    return tuple(tokens)


def _term_pattern(term: str) -> re.Pattern:
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)")


def _snapshot_sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.split("\n"):
        heading = SECTION_HEADING_PATTERN.match(line)
        if heading:
            current = sections.setdefault(heading.group(1), [])
        elif current is not None and line and line != "none" and not line.startswith("Cut to fit:"):
            current.append(line)
    return sections


def _numbers_of(lines) -> frozenset[str]:
    return frozenset().union(*(extract_numbers(_blank_dates(line)) for line in lines))


def _entity(kind: str, terms: tuple[str, ...], lines: set[str], today_counts: tuple[tuple[str, str], ...] = ()) -> _Entity:
    own_numbers = _numbers_of(lines)
    if kind == "event":
        own_numbers = _numbers_of(
            FIELD_SEPARATOR.join(part for part in line.split(FIELD_SEPARATOR) if not part.startswith("products ")) for line in lines
        )
    return _Entity(
        kind=kind,
        terms=terms,
        numbers=_numbers_of(lines),
        dates=frozenset().union(*(snapshot_dates(line) for line in lines)),
        own_numbers=own_numbers,
        today_counts=today_counts,
    )


def _lists_only(today_line: str, name: str) -> bool:
    last_field = today_line.split(FIELD_SEPARATOR)[-1]
    if not last_field.startswith(TODAY_ACCOUNTS_PREFIX):
        return False
    return last_field.removeprefix(TODAY_ACCOUNTS_PREFIX).strip().lower() == name


def _today_counts_for(today_lines: list[str], name: str) -> tuple[tuple[str, str], ...]:
    counts = []
    for line in today_lines:
        match = TODAY_COUNT_LINE_PATTERN.match(line)
        if match and _lists_only(line, name):
            counts.append((match.group(1), normalize_number(match.group(2))))
    return tuple(counts)


_TODAY_NUMBER = (
    r"\d+|(?:" + "|".join(NUMBER_TENS) + r")(?:[\s-](?:" + "|".join(NUMBER_UNITS) + r"))?|" + "|".join(NUMBER_UNITS)
)
TODAY_MENTION_PATTERNS = {
    label: re.compile(
        rf"(?<![\w.,#$€£₱/-])\**(?P<number>{_TODAY_NUMBER})\b\**\s+\**(?:{subject})\b", re.IGNORECASE
    )
    for label, subject in TODAY_SUBJECT_PATTERNS.items()
}


def _without_today_counts(sentence: str, entity: _Entity) -> str:
    for label, count in entity.today_counts:
        for match in TODAY_MENTION_PATTERNS[label].finditer(sentence):
            tokens = re.split(r"[\s-]+", match.group("number").lower())
            if normalize_number(str(_number_run_value(tokens))) == count:
                start, end = match.span("number")
                sentence = sentence[:start] + " " * (end - start) + sentence[end:]
                break
    return sentence


def _build_catalog(snapshot: Snapshot) -> _Catalog:
    sections = _snapshot_sections(snapshot.text)
    phrase_texts: set[str] = set(sections) | set(PAGE_LINKS.values())
    entity_terms: list[tuple[str, tuple[str, ...], list[str]]] = []
    offer_like_lines = [*sections.get("Offers", []), *sections.get("Supplier orders", [])]
    for line in sections.get("Products", []):
        fields = line.split(FIELD_SEPARATOR)
        sku = fields[0].removeprefix("SKU ").strip().lower()
        name = fields[1].strip().lower() if len(fields) > 1 else ""
        terms = tuple(term for term in (sku, name) if term)
        if name:
            phrase_texts.add(name)
        for field in fields[2:]:
            tier = TIER_PRICE_PATTERN.fullmatch(field)
            if tier:
                phrase_texts.add(tier.group(1))
        patterns = [_term_pattern(term) for term in terms]
        lines = [line] + [other for other in offer_like_lines if any(p.search(other.lower()) for p in patterns)]
        entity_terms.append(("product", terms, lines))
    recent = sections.get("Recent orders", [])
    today_lines = sections.get("Today", [])
    today_counts: dict[str, tuple[tuple[str, str], ...]] = {}
    for line in sections.get("Accounts", []):
        name = line.split(FIELD_SEPARATOR)[0].strip().lower()
        if not name:
            continue
        phrase_texts.add(name)
        lines = [line] + [other for other in recent if other.split(FIELD_SEPARATOR)[0].strip().lower() == name]
        today_counts[name] = _today_counts_for(today_lines, name)
        entity_terms.append(("account", (name,), lines))
    for line in sections.get("Events", []):
        name = line.split(FIELD_SEPARATOR)[0].strip().lower()
        if name:
            phrase_texts.add(name)
            entity_terms.append(("event", (name,), [line]))
    for line in sections.get("Supplier orders", []):
        first = line.split(FIELD_SEPARATOR)[0]
        phrase_texts.add(first.removeprefix("supplier ").strip().lower())
    merged: dict[tuple[str, tuple[str, ...]], set[str]] = {}
    for kind, terms, lines in entity_terms:
        merged.setdefault((kind, terms), set()).update(lines)
    entities = [
        _entity(kind, terms, lines, today_counts.get(terms[0], ()) if kind == "account" else ())
        for (kind, terms), lines in merged.items()
    ]
    phrases = frozenset(tokens for tokens in (_name_tokens(text) for text in phrase_texts) if tokens)
    name_texts = sorted({term for _, terms, _ in entity_terms for term in terms} | phrase_texts, key=len, reverse=True)
    name_pattern = re.compile("|".join(rf"(?<!\w){re.escape(text)}(?!\w)" for text in name_texts if text)) if any(name_texts) else None
    sales_lines = sections.get("Sales totals", [])
    reason_months = _month_years(" ".join(PARTIAL_REASON_PATTERN.findall(snapshot.text))) - _month_years(
        PARTIAL_REASON_PATTERN.sub(" ", snapshot.text)
    )
    return _Catalog(
        phrases=phrases,
        max_phrase_length=max((len(tokens) for tokens in phrases), default=1),
        entities=entities,
        name_pattern=name_pattern,
        periods=_period_refs(sections.get("Sales totals", [])),
        today_numbers=frozenset().union(*(extract_numbers(_blank_dates(line)) for line in sections.get("Today", []))),
        currencies=frozenset(CURRENCY_FIELD_PATTERN.findall("\n".join(sales_lines))),
        reason_months=reason_months,
        sales_numbers=_numbers_of(sales_lines) - {"0"},
    )


def _month_number(name: str) -> int:
    lowered = name.lower()
    return next(index for index, month in enumerate(MONTH_NAMES, start=1) if month.startswith(lowered[:3]))


def _reply_date_matches(text: str) -> list[tuple[tuple[str | None, str, str], tuple[int, int]]]:
    found: list[tuple[tuple[str | None, str, str], tuple[int, int]]] = []
    for match in ISO_DATE_PATTERN.finditer(text):
        found.append(((match.group(1), match.group(2), match.group(3)), match.span()))
    taken = [span for _, span in found]
    for pattern, month_group, day_group in ((MONTH_DAY_PATTERN, 1, 2), (DAY_MONTH_PATTERN, 2, 1)):
        for match in pattern.finditer(text):
            day = int(match.group(day_group))
            span = match.span()
            if not 1 <= day <= 31 or any(span[0] < end and start < span[1] for start, end in taken):
                continue
            key = (match.group(3), f"{_month_number(match.group(month_group)):02d}", f"{day:02d}")
            found.append((key, span))
            taken.append(span)
    return found


def reply_dates(text: str) -> list[tuple[str | None, str, str]]:
    return [key for key, _ in _reply_date_matches(text)]


def _blank_day_dates(text: str) -> str:
    for _, (start, end) in sorted(_reply_date_matches(text), key=lambda item: item[1], reverse=True):
        text = text[:start] + " " + text[end:]
    return text


def _blank_dates(text: str) -> str:
    return YEAR_LABEL_PATTERN.sub(" ", MONTH_YEAR_PATTERN.sub(" ", _blank_day_dates(text)))


def _year_labels(text: str) -> frozenset[str]:
    without_months = MONTH_YEAR_PATTERN.sub(" ", _blank_day_dates(text))
    return frozenset(year for match in YEAR_LABEL_PATTERN.finditer(without_months) for year in match.groups() if year)


def _year_problems(reply: str, snapshot_text: str) -> list[str]:
    held = _year_labels(snapshot_text) | {year for _, year in _month_years(snapshot_text)}
    return sorted(_year_labels(reply) - held)


def _month_years(text: str) -> frozenset[tuple[int, str]]:
    return frozenset(
        (_month_number(match.group(1)), match.group(2)) for match in MONTH_YEAR_PATTERN.finditer(_blank_day_dates(text))
    )


def _month_year_problems(reply_keys: frozenset[tuple[int, str]], held: frozenset[tuple[int, str]]) -> list[str]:
    return [f"{MONTH_NAMES[month - 1].capitalize()} {year}" for month, year in sorted(reply_keys - held, key=lambda key: (key[1], key[0]))]


def snapshot_dates(text: str) -> frozenset[str]:
    return frozenset(match.group(0) for match in ISO_DATE_PATTERN.finditer(text))


def _date_is_held(key: tuple[str | None, str, str], held: frozenset[str]) -> bool:
    year, month, day = key
    return any(
        value[5:7] == month and value[8:10] == day and (year is None or value[:4] == year) for value in held
    )


def _date_problems(reply_keys: list[tuple[str | None, str, str]], held: frozenset[str]) -> list[str]:
    return sorted({"-".join(part for part in key if part) for key in reply_keys if not _date_is_held(key, held)})


def _clean_number_text(text: str, allowed: frozenset[str] | None = None) -> str:
    text = MAGNITUDE_PATTERN.sub(
        lambda match: normalize_number(str(Decimal(match.group(1)) * MAGNITUDES[(match.group(2) or match.group(3)).lower()])),
        text,
    )
    text = SPACE_THOUSANDS_PATTERN.sub(lambda match: SPACE_CHARS_PATTERN.sub("", match.group(0)), text)

    def join_dots(match: re.Match) -> str:
        raw = match.group(0)
        groups = raw.split(".")
        if len(groups) == 2 and groups[1][-1] != "0" and allowed is not None and normalize_number(raw) in allowed:
            return raw
        return "".join(groups)

    text = DOT_THOUSANDS_PATTERN.sub(join_dots, text)
    return COMMA_DECIMAL_PATTERN.sub(".", THOUSANDS_PATTERN.sub("", text))


def _number_run_value(tokens: list[str]) -> Decimal:
    total = Decimal(0)
    current = Decimal(0)
    for token in tokens:
        if token[0].isdigit():
            current += Decimal(token)
        elif token in NUMBER_UNITS:
            current += NUMBER_UNITS[token]
        elif token in NUMBER_TENS:
            current += NUMBER_TENS[token]
        elif token == NUMBER_COUPLE:
            current += 2
        elif token in NUMBER_MULTIPLIERS:
            total += (current or Decimal(1)) * NUMBER_MULTIPLIERS[token]
            current = Decimal(0)
        elif token == NUMBER_HUNDRED:
            current = (current or Decimal(1)) * 100
        elif token in NUMBER_SCALES:
            total += (current or Decimal(1)) * NUMBER_SCALES[token]
            current = Decimal(0)
    return total + current


def _number_kind(token: str) -> str | None:
    if token[0].isdigit():
        return "digit"
    if token in NUMBER_TENS:
        return "tens"
    if token == NUMBER_HUNDRED:
        return "hundred"
    if token in NUMBER_SCALES:
        return "scale"
    if token in NUMBER_UNITS or token == NUMBER_COUPLE:
        return "unit"
    if token in NUMBER_MULTIPLIERS:
        return "multiplier"
    return None


JOINS_AFTER = {
    "digit": frozenset({"hundred", "scale", "multiplier"}),
    "unit": frozenset({"hundred", "scale", "multiplier"}),
    "tens": frozenset({"unit", "scale", "multiplier"}),
    "hundred": frozenset({"unit", "tens", "scale"}),
    "scale": frozenset({"unit", "tens", "hundred"}),
}
JOINS_WITH_AND_AFTER = frozenset({"hundred", "scale"})
GLUE_PATTERN = re.compile(r"[\s-]+")
AND_PATTERN = re.compile(r"\s+and\s+")


def _gate_open(lowered: str, matches: list, index: int) -> bool:
    if index == 0:
        return False
    previous = matches[index - 1]
    if GLUE_PATTERN.fullmatch(lowered[previous.end() : matches[index].start()]) is None:
        return False
    word = previous.group(0)
    if word in ARTICLE_WORDS:
        return True
    return matches[index].group(0) != NUMBER_COUPLE and _number_kind(word) in {"digit", "unit", "tens", "hundred", "scale"}


def _number_word_values(text: str) -> frozenset[str]:
    lowered = text.lower()
    matches = list(NUMBER_TOKEN_PATTERN.finditer(lowered))
    runs: list[list[int]] = []
    previous_index = -1
    for index, match in enumerate(matches):
        kind = _number_kind(match.group(0))
        if kind is not None and match.group(0) in GATED_NUMBER_WORDS and not _gate_open(lowered, matches, index):
            kind = None
        if kind is None:
            previous_index = -1
            continue
        if previous_index >= 0 and runs:
            previous = matches[previous_index]
            previous_kind = _number_kind(previous.group(0))
            gap = lowered[previous.end() : match.start()]
            joins = kind in JOINS_AFTER.get(previous_kind, frozenset()) and (
                GLUE_PATTERN.fullmatch(gap) is not None
                or (AND_PATTERN.fullmatch(gap) is not None and previous_kind in JOINS_WITH_AND_AFTER)
            )
            if joins:
                runs[-1].append(index)
                previous_index = index
                continue
        runs.append([index])
        previous_index = index
    values: set[str] = set()
    for run in runs:
        tokens = [matches[i].group(0) for i in run]
        if all(token[0].isdigit() for token in tokens):
            continue
        if tokens == ["one"]:
            before = matches[run[0] - 1].group(0) if run[0] > 0 else ""
            after = matches[run[0] + 1].group(0) if run[0] + 1 < len(matches) else ""
            if before in LONE_ONE_PREVIOUS_WORDS or after in LONE_ONE_NEXT_WORDS:
                continue
        values.add(normalize_number(str(_number_run_value(tokens))))
    return frozenset(values)


def reply_numbers(text: str, catalog: _Catalog, allowed: frozenset[str] | None = None) -> frozenset[str]:
    cleaned = _clean_number_text(_blank_dates(text), allowed)
    if catalog.name_pattern is not None:
        words_text = catalog.name_pattern.sub(" ", cleaned.lower())
    else:
        words_text = cleaned
    return extract_numbers(cleaned) | _number_word_values(words_text)


def _allowed_words(snapshot: Snapshot) -> frozenset[str]:
    page_words = {word for label in PAGE_LINKS.values() for word in WORD_PATTERN.findall(label.lower())}
    return frozenset(WORD_PATTERN.findall(snapshot.text.lower())) | ALLOWED_CAPITALISED_WORDS | page_words


def _run_is_known(tokens: tuple[str, ...], starts_sentence: bool, catalog: _Catalog, allowed: frozenset[str]) -> bool:
    if len(tokens) == 1:
        return tokens[0] in allowed or (starts_sentence and tokens[0] in SENTENCE_OPENERS)
    reachable = [False] * (len(tokens) + 1)
    reachable[0] = True
    for start in range(len(tokens)):
        if not reachable[start]:
            continue
        token = tokens[start]
        if token in ALLOWED_CAPITALISED_WORDS or (start == 0 and starts_sentence and token in SENTENCE_OPENERS):
            reachable[start + 1] = True
        for length in range(2, min(catalog.max_phrase_length, len(tokens) - start) + 1):
            if tokens[start : start + length] in catalog.phrases:
                reachable[start + length] = True
        if (token,) in catalog.phrases:
            reachable[start + 1] = True
    return reachable[len(tokens)]


def _unknown_names(reply: str, catalog: _Catalog, allowed: frozenset[str]) -> list[str]:
    masked = SKU_PATTERN.sub(lambda match: " " * len(match.group(0)), reply)
    words = [match for match in CAPITALISED_WORD_PATTERN.finditer(masked) if match.group(0)[0].isupper()]
    runs: list[list[re.Match]] = []
    for match in words:
        if runs and masked[runs[-1][-1].end() : match.start()] == " ":
            runs[-1].append(match)
        else:
            runs.append([match])
    unknown: list[str] = []
    for run in runs:
        starts_sentence = SENTENCE_START_PATTERN.search(masked[: run[0].start()]) is not None
        tokens = _name_tokens(" ".join(match.group(0) for match in run))
        if not tokens or _run_is_known(tokens, starts_sentence, catalog, allowed):
            continue
        phrase = " ".join(match.group(0) for match in run)
        if phrase not in unknown:
            unknown.append(phrase)
    return unknown


def _entities_in(sentence: str, catalog: _Catalog) -> list[_Entity]:
    lowered = sentence.lower()
    found: list[tuple[_Entity, list[tuple[int, int]]]] = []
    for entity in catalog.entities:
        spans = [m.span() for term in entity.terms for m in _term_pattern(term).finditer(lowered)]
        if spans:
            found.append((entity, spans))
    kept: list[_Entity] = []
    for index, (entity, spans) in enumerate(found):
        others = [span for other, (_, other_spans) in enumerate(found) if other != index for span in other_spans]
        if any(not any(os <= s and e <= oe and (s, e) != (os, oe) for os, oe in others) for s, e in spans):
            kept.append(entity)
    return kept


def _entity_number_problems(reply: str, catalog: _Catalog, plan: PlanFigures, already_unknown: set[str]) -> list[str]:
    problems: list[str] = []
    for sentence in SENTENCE_SPLIT_PATTERN.split(reply):
        entities = _entities_in(sentence, catalog)
        products = [entity for entity in entities if entity.kind == "product"]
        events = [entity for entity in entities if entity.kind == "event"]
        if len(products) == 1 and events and len(products) + len(events) == len(entities):
            product = products[0]
            allowed = product.own_numbers | _period_allowed(sentence, catalog)[1]
            for event in events:
                allowed |= event.own_numbers
            allowed |= frozenset().union(*(plan.by_name.get(term, frozenset()) for term in product.terms))
            wrong = sorted(reply_numbers(sentence, catalog, allowed) - allowed - already_unknown)
            if wrong:
                names = " and ".join([product.terms[-1], *(event.terms[0] for event in events)])
                problems.append(f"numbers that are not on the snapshot line for {names}: {', '.join(wrong[:MAX_REASON_ITEMS])}")
            continue
        if len(entities) != 1:
            continue
        entity = entities[0]
        allowed = entity.numbers.union(*(plan.by_name.get(term, frozenset()) for term in entity.terms)) | _period_allowed(sentence, catalog)[1]
        wrong = sorted(reply_numbers(_without_today_counts(sentence, entity), catalog, allowed) - allowed - already_unknown)
        if wrong:
            problems.append(f"numbers that are not on the snapshot line for {entity.terms[-1]}: {', '.join(wrong[:MAX_REASON_ITEMS])}")
        wrong_dates = _date_problems(reply_dates(sentence), entity.dates)
        if wrong_dates:
            problems.append(f"dates that are not on the snapshot line for {entity.terms[-1]}: {', '.join(wrong_dates[:MAX_REASON_ITEMS])}")
    return problems


def _period_refs(lines: list[str]) -> tuple[_PeriodRef, ...]:
    by_name: dict[str, tuple[str, str]] = {}
    for line in lines:
        match = PERIOD_LINE_PATTERN.match(line.split(FIELD_SEPARATOR)[0])
        if match and match.group(1) in PERIOD_PHRASES:
            by_name[match.group(1)] = (match.group(2), line)
    refs = []
    for name, phrase in PERIOD_PHRASES.items():
        if name not in by_name:
            continue
        label, line = by_name[name]
        month_year = MONTH_YEAR_PATTERN.fullmatch(label)
        if month_year:
            label_pattern = re.compile(rf"\b{re.escape(month_year.group(1).lower()[:3])}[a-z]*\.?\s+{month_year.group(2)}\b")
        elif label.isdigit():
            label_pattern = re.compile(rf"(?<![\w-]){label}(?![\w-])")
        else:
            label_pattern = None
        refs.append(
            _PeriodRef(
                name=name,
                phrase=re.compile(rf"\b(?:{phrase})\b"),
                label=label_pattern,
                label_is_year=label.isdigit(),
                numbers=extract_numbers(_blank_dates(line)),
            )
        )
    return tuple(refs)


def _periods_in(sentence: str, catalog: _Catalog) -> list[_PeriodRef]:
    masked = sentence.lower()
    found: list[_PeriodRef] = []

    def take(ref: _PeriodRef, pattern: re.Pattern) -> None:
        nonlocal masked
        if pattern.search(masked):
            masked = pattern.sub(lambda match: " " * len(match.group(0)), masked)
            if ref not in found:
                found.append(ref)

    for ref in catalog.periods:
        take(ref, ref.phrase)
    for ref in catalog.periods:
        if ref.label is not None and not ref.label_is_year:
            take(ref, ref.label)
    for ref in catalog.periods:
        if ref.label is not None and ref.label_is_year:
            take(ref, ref.label)
    return found


def _period_allowed(sentence: str, catalog: _Catalog) -> tuple[list[_PeriodRef], frozenset[str]]:
    mentioned = _periods_in(sentence, catalog)
    allowed = frozenset().union(*(ref.numbers for ref in mentioned)) if mentioned else frozenset()
    if any(ref.name == "today" for ref in mentioned):
        allowed |= catalog.today_numbers
    return mentioned, allowed


def _amounts(sentence: str, catalog: _Catalog, allowed: frozenset[str]) -> frozenset[str]:
    if not catalog.currencies:
        return frozenset()
    cleaned = _clean_number_text(_blank_dates(sentence), allowed)
    pattern = re.compile(r"(\d+(?:\.\d+)?)\s?(?:" + "|".join(sorted(catalog.currencies)) + r")\b")
    return frozenset(normalize_number(match) for match in pattern.findall(cleaned))


def _period_number_problems(reply: str, catalog: _Catalog, already_unknown: set[str]) -> list[str]:
    problems: list[str] = []
    for sentence in SENTENCE_SPLIT_PATTERN.split(reply):
        mentioned, period_numbers = _period_allowed(sentence, catalog)
        if not mentioned:
            continue
        entity_numbers = frozenset().union(*(entity.numbers for entity in _entities_in(sentence, catalog)))
        allowed = period_numbers | entity_numbers
        others = frozenset().union(*(ref.numbers for ref in catalog.periods if ref not in mentioned))
        shown = reply_numbers(sentence, catalog, allowed)
        wrong = sorted(((shown & others) | _amounts(sentence, catalog, allowed)) - allowed - already_unknown)
        if wrong:
            names = " and ".join(ref.name for ref in mentioned)
            problems.append(f"numbers that are not on the snapshot line for {names}: {', '.join(wrong[:MAX_REASON_ITEMS])}")
    return problems


def _empty_month_problems(reply: str, catalog: _Catalog, already_unknown: set[str]) -> list[str]:
    problems: list[str] = []
    if not catalog.reason_months:
        return problems
    for sentence in SENTENCE_SPLIT_PATTERN.split(reply):
        months = _month_years(sentence) & catalog.reason_months
        if not months:
            continue
        entity_numbers = frozenset().union(*(entity.numbers for entity in _entities_in(sentence, catalog)))
        allowed = _period_allowed(MONTH_YEAR_PATTERN.sub(" ", sentence), catalog)[1] | entity_numbers
        wrong = sorted((reply_numbers(sentence, catalog, allowed) & catalog.sales_numbers) - allowed - already_unknown)
        if wrong:
            names = " and ".join(_month_year_problems(months, frozenset()))
            problems.append(f"sales figures for {names}, which our records have no orders for: {', '.join(wrong[:MAX_REASON_ITEMS])}")
    return problems


def _is_blank_after(text: str) -> bool:
    text = text.lstrip(MISSING_VALUE_EMPHASIS)
    if BULLET_LEAD_PATTERN.match(text):
        return False
    if not text or text[0] in MISSING_VALUE_ENDERS + MISSING_VALUE_SEPARATORS:
        return True
    return MISSING_VALUE_PATTERN.match(text) is not None


def _missing_value_words(reply: str) -> list[str]:
    missing: list[str] = []
    for match in MISSING_VALUE_PATTERN.finditer(reply):
        word = match.group(1).lower()
        previous = reply[: match.start()].split()
        if previous:
            previous_word = previous[-1].lower()
            if previous_word in MISSING_VALUE_SAFE_PREVIOUS_WORDS.get(word, frozenset()) or previous_word in MISSING_VALUE_ANY_SAFE_PREVIOUS_WORDS:
                continue
        rest = reply[match.end() :].lstrip(" \t")
        if rest and rest[0] not in MISSING_VALUE_ENDERS + MISSING_VALUE_SEPARATORS:
            continue
        if rest and rest[0] in MISSING_VALUE_SEPARATORS and not _is_blank_after(rest[1:]):
            continue
        if word not in missing:
            missing.append(word)
    return missing


def _is_calendar_quarter(lowered: str, match: re.Match) -> bool:
    if QUARTER_PATTERN.search(match.group(0)) is None or OF_PATTERN.match(lowered, match.end()):
        return False
    before = WORD_PATTERN.findall(lowered[: match.start()])[-PERIOD_WINDOW_WORDS:]
    after = WORD_PATTERN.findall(lowered[match.end() :])[:PERIOD_WINDOW_WORDS]
    return any(word in PERIOD_WORDS for word in before + after)


def _glued_suffixes(reply: str, snapshot: Snapshot) -> list[str]:
    lowered = snapshot.text.lower()
    known = frozenset(UNIT_AFTER_NUMBER_PATTERN.findall(lowered)) | frozenset(
        word for field in UNIT_FIELD_PATTERN.findall(lowered) for word in WORD_PATTERN.findall(field)
    )
    found: list[str] = []
    for match in GLUED_SUFFIX_PATTERN.finditer(_blank_dates(reply)):
        suffix = match.group(1).lower()
        if suffix in MAGNITUDES or suffix in ORDINAL_SUFFIXES or suffix in known:
            continue
        if match.group(0) not in found:
            found.append(match.group(0))
    return found


def _fraction_words(reply: str, catalog: _Catalog) -> list[str]:
    lowered = reply.lower()
    if catalog.name_pattern is not None:
        lowered = catalog.name_pattern.sub(" ", lowered)
    found = [match.group(0) for match in FRACTION_WORD_PATTERN.finditer(lowered) if not _is_calendar_quarter(lowered, match)]
    found.extend(match.group(0) for match in FRACTION_SIGN_PATTERN.finditer(lowered))
    return list(dict.fromkeys(found))


def check_reply(reply: str | None, snapshot: Snapshot, plan: PlanFigures = NO_PLAN_FIGURES) -> str | None:
    if reply is None or not reply.strip():
        return "The reply is empty"
    catalog = _build_catalog(snapshot)
    problems: list[str] = []
    held_numbers = extract_numbers(_blank_dates(snapshot.text)) | plan.all_numbers
    unknown_numbers = sorted(reply_numbers(reply, catalog, held_numbers) - held_numbers)
    if unknown_numbers:
        problems.append(f"numbers that are not in the snapshot: {', '.join(unknown_numbers[:MAX_REASON_ITEMS])}")
    unknown_dates = _date_problems(reply_dates(reply), snapshot_dates(snapshot.text))
    if unknown_dates:
        problems.append(f"dates that are not in the snapshot: {', '.join(unknown_dates[:MAX_REASON_ITEMS])}")
    unknown_months = _month_year_problems(_month_years(reply), _month_years(snapshot.text))
    if unknown_months:
        problems.append(f"months that are not in the snapshot: {', '.join(unknown_months[:MAX_REASON_ITEMS])}")
    unknown_years = _year_problems(reply, snapshot.text)
    if unknown_years:
        problems.append(f"years that are not in the snapshot: {', '.join(unknown_years[:MAX_REASON_ITEMS])}")
    problems.extend(_entity_number_problems(reply, catalog, plan, set(unknown_numbers)))
    problems.extend(_period_number_problems(reply, catalog, set(unknown_numbers)))
    problems.extend(_empty_month_problems(reply, catalog, set(unknown_numbers)))
    glued = _glued_suffixes(reply, snapshot)
    if glued:
        problems.append(f"a number with a unit or suffix the snapshot does not hold: {', '.join(glued[:MAX_REASON_ITEMS])}")
    fractions = _fraction_words(reply, catalog)
    if fractions:
        problems.append(f"a fraction used as an amount: {', '.join(fractions[:MAX_REASON_ITEMS])}. Give the exact figure the snapshot shows")
    unknown_skus = sorted({sku for sku in SKU_PATTERN.findall(reply) if sku not in snapshot.skus})
    if unknown_skus:
        problems.append(f"SKUs that are not in the snapshot: {', '.join(unknown_skus[:MAX_REASON_ITEMS])}")
    unknown_names = _unknown_names(reply, catalog, _allowed_words(snapshot))
    if unknown_names:
        problems.append(f"product or Account names that are not in the snapshot: {', '.join(unknown_names[:MAX_REASON_ITEMS])}")
    missing_values = _missing_value_words(reply)
    if missing_values:
        problems.append(f"a value left blank after: {', '.join(missing_values)}. If the snapshot says not recorded, say no value is recorded")
    if not problems:
        return None
    return "The reply names " + "; ".join(problems) + ". Use only what the snapshot holds."


def _tidy_date(match: re.Match) -> str:
    year, month, day = match.groups()
    try:
        date(int(year), int(month), int(day))
    except ValueError:
        return match.group(0)
    return f"{int(day)} {MONTH_NAMES[int(month) - 1].capitalize()} {year}"


def tidy_reply(reply: str, snapshot: Snapshot | None) -> str:
    text = ISO_DATE_PATTERN.sub(_tidy_date, reply)
    currencies = _snapshot_currencies(snapshot)
    if currencies:
        amount_pattern = re.compile(r"(?<![\w.,])(\d+(?:\.\d+)?)(\s?(?:" + "|".join(sorted(currencies)) + r")\b)")
        text = amount_pattern.sub(lambda match: f"{Decimal(match.group(1)):,.2f}{match.group(2)}", text)
    return text.replace(FIELD_SEPARATOR, ", ").replace("Co..", "Co.")


def _snapshot_currencies(snapshot: Snapshot | None) -> frozenset[str]:
    if snapshot is None:
        return frozenset()
    sections = _snapshot_sections(snapshot.text)
    lines = "\n".join([*sections.get("Sales totals", []), *sections.get("Recent orders", [])])
    return frozenset(CURRENCY_FIELD_PATTERN.findall(lines))


def answer_from_snapshot(reply: str, links: list[str], snapshot: Snapshot | None = None) -> tuple[str, dict]:
    return tidy_reply(reply.strip(), snapshot), {**empty_advice_view(), "key": "reply", "links": clean_page_links(links)}


def could_not_answer() -> tuple[str, dict]:
    return HONEST_REPLY, {**empty_advice_view(), "key": "could_not_answer", "links": []}
