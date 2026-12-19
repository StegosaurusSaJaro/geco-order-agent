from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from geco_bot.db import Database
from geco_bot.team import calc, store
from geco_bot.team.agents import sanitize_prompt_name
from geco_bot.team.answers import PAGE_LINKS
from geco_bot.team.snapshot import CLOSED_SUPPLIER_STATUSES, LOCAL_DATE_SQL, MAX_NAME_CHARS, SOLD_STATUSES, _query

MAX_FACTS = 8
MAX_BRIEF_LINES = 7
BRIEF_EVENT_DAYS = 14
PAST_EVENT_DAYS = 30
FOLLOW_UP_COUNT = 3
MANILA = ZoneInfo(store.MANILA_TZ)
SOLD_SQL = "o.status::text = any(%s)"

REVIEW_REASON_WORDS = {
    "total": "the total is over the review limit",
    "over_threshold": "the total is over the review limit",
    "stock": "there is not enough stock",
    "price_mismatch": "the price does not match the current price",
    "quantity": "the quantity is unusual for this Account",
}
ORDER_STATUS_WORDS = {
    "needs_review": "held for review",
    "confirmed": "confirmed",
    "fulfilled": "fulfilled",
    "cancelled": "cancelled",
    "expired": "expired",
}
FLAG_WORDS = {
    "rate_limited": "sending too many messages",
    "abuse": "abuse",
    "spam": "spam",
    "off_topic": "off topic",
    "injection": "an attempt to change the bot's rules",
}
QUESTIONS = {
    "brief_today": "What should I do first today?",
    "open_questions": "Any open questions?",
    "held_orders": "Which orders are held, and why?",
    "signups": "Any new sign-ups?",
    "flagged_messages": "Any flagged messages?",
    "answers_to_confirm": "Which answers need confirming?",
    "unknown_words": "Which words were not understood?",
    "low_stock": "What is low on stock?",
    "supplier_orders": "What is on the way from suppliers?",
    "events": "Which Events are coming?",
    "offers": "Which Offers are running?",
    "quiet_accounts": "Who has gone quiet?",
    "recent_orders": "What are the latest orders?",
    "account_list": "Who are our Accounts?",
}
WHAT_I_CAN_DO_EXAMPLES = ("brief_today", "low_stock", "open_questions", "quiet_accounts", "supplier_orders")


@dataclass(frozen=True)
class LookupAnswer:
    text: str
    links: list[str]
    follow_ups: list[str]


def _clean(value: str | None) -> str:
    return sanitize_prompt_name(value)[:MAX_NAME_CHARS].strip()


def _quote(value: str | None) -> str:
    cleaned = sanitize_prompt_name(value).replace('"', "'")
    return f'"{cleaned[:MAX_NAME_CHARS].strip()}{"..." if len(cleaned) > MAX_NAME_CHARS else ""}"'


def _num(value) -> str:
    text = format(Decimal(value).normalize(), "f")
    return text if "." in text else str(int(Decimal(text)))


def _money(value, currency: str) -> str:
    return f"{Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f} {_clean(currency)}"


def _day(value: date) -> str:
    return f"{value.day} {value:%B %Y}"


def _range(start: date, end: date) -> str:
    if start == end:
        return _day(start)
    return f"{start.day} to {_day(end)}" if (start.year, start.month) == (end.year, end.month) else f"{_day(start)} to {_day(end)}"


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else plural or singular + 's'}"


def _is(n: int, singular: str, plural: str | None = None) -> str:
    return f"{_count(n, singular, plural)} {'is' if n == 1 else 'are'}"


def _and(items: list[str]) -> str:
    sep = "; " if any("," in item for item in items) else ", "
    return "".join(items) if len(items) < 2 else f"{sep.join(items[:-1])} and {items[-1]}"


def _when(stamp: datetime, as_of: date) -> str:
    local = stamp.astimezone(MANILA)
    days = (as_of - local.date()).days
    if days in (0, 1):
        return f"{'today' if days == 0 else 'yesterday'} at {local:%H:%M}"
    return f"{days} days ago" if days > 1 else f"on {_day(local.date())}"


def _words(value: str | None, table: dict[str, str]) -> str:
    return table.get(value or "", _clean(value).replace("_", " "))


def _answer(topic: str, sentence: str, facts: list[str], link: str) -> LookupAnswer:
    shown = [f"- {fact}" for fact in facts[:MAX_FACTS]]
    if len(facts) > MAX_FACTS:
        shown.append(f"- And {len(facts) - MAX_FACTS} more.")
    keys = list(QUESTIONS)
    start = keys.index(topic) + 1 if topic in keys else 0
    follow_ups = [QUESTIONS[keys[(start + step) % len(keys)]] for step in range(FOLLOW_UP_COUNT)]
    return LookupAnswer("\n".join([sentence, *shown]), [link] if link in PAGE_LINKS else [], follow_ups)


def _open_questions(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        "select c.name, q.question, q.created_at from open_questions q"
        " join conversations cv on cv.id = q.conversation_id join customers c on c.id = cv.customer_id"
        " where q.answered_at is null order by q.created_at, q.id",
    )


def _held_orders(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        f"select c.name, o.total, o.currency, o.review_reasons, {LOCAL_DATE_SQL} as day"
        " from orders o join customers c on c.id = o.customer_id"
        " where o.status = 'needs_review' order by o.created_at, o.id",
    )


def _signups(db: Database, as_of: date) -> list[dict]:
    return _query(db, "select business_name, contact_name, telegram_name, coalesce(submitted_at, created_at) as at from signups where status = 'pending' order by submitted_at, id")


def _flagged(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        "select s.decision, s.created_at, c.name from screening_log s"
        " left join customers c on c.telegram_user_id = s.telegram_user_id"
        " where s.status = 'held' order by s.created_at, s.id",
    )


def _answers_waiting(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        "select title, source, created_at from knowledge_entries"
        " where audience = 'buyers' and status = 'unconfirmed' and replaced_by is null order by created_at, id",
    )


def _unknown_words(db: Database, as_of: date) -> list[dict]:
    groups: dict[tuple[str, str], dict] = {}
    for row in _query(
        db,
        "select w.word, w.question_kind, w.created_at, c.name from word_log w join customers c on c.id = w.customer_id"
        " where w.status in ('pending', 'taught') order by w.created_at, w.id",
    ):
        group = groups.setdefault((row["word"].strip().lower(), row["question_kind"]), {"word": row["word"], "at": row["created_at"], "names": []})
        if _clean(row["name"]) not in group["names"]:
            group["names"].append(_clean(row["name"]))
    return list(groups.values())


def _recent_orders(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        f"select c.name, o.status, o.total, o.currency, {LOCAL_DATE_SQL} as day from orders o join customers c on c.id = o.customer_id"
        f" where o.status <> 'draft' and {LOCAL_DATE_SQL} <= %s::date order by coalesce(o.confirmed_at, o.created_at) desc, o.id desc limit %s",
        as_of,
        MAX_FACTS,
    )


def _held_reasons(row: dict) -> str:
    return _and([_words(x, REVIEW_REASON_WORDS) for x in row["review_reasons"]]) or "no reason is recorded"


SIMPLE_TOPICS = {
    "open_questions": (
        _open_questions, "/questions", "No Buyer questions are waiting for Staff.",
        lambda n: f"{_is(n, 'Buyer question')} waiting for Staff, oldest first.",
        lambda r, d: f"{_clean(r['name'])}: {_quote(r['question'])}, asked {_when(r['created_at'], d)}",
    ),
    "held_orders": (
        _held_orders, "/orders", "No orders are held for review.",
        lambda n: f"{_is(n, 'order')} held for review.",
        lambda r, d: f"{_clean(r['name'])}: {_money(r['total'], r['currency'])}, {_day(r['day'])}, held because {_held_reasons(r)}",
    ),
    "signups": (
        _signups, "/signups", "No sign-ups are waiting for approval.",
        lambda n: f"{_is(n, 'sign-up')} waiting for approval.",
        lambda r, d: (_clean(r["business_name"] or r["telegram_name"]) if r["business_name"] or r["telegram_name"] else "name not recorded")
        + (f", contact {_clean(r['contact_name'])}" if r["contact_name"] else "")
        + f", applied {_when(r['at'], d)}",
    ),
    "flagged_messages": (
        _flagged, "/flagged", "No flagged messages are waiting for review.",
        lambda n: f"{_is(n, 'flagged message')} waiting for review. The messages themselves are on the Flagged page.",
        lambda r, d: f"{_clean(r['name']) if r['name'] else 'An unregistered sender'}: flagged for {_words(r['decision'], FLAG_WORDS)}, {_when(r['created_at'], d)}",
    ),
    "answers_to_confirm": (
        _answers_waiting, "/knowledge", "No saved answers are waiting to be confirmed.",
        lambda n: f"{_is(n, 'saved answer')} waiting to be confirmed.",
        lambda r, d: f"{_quote(r['title'])}: from {_words(r['source'], {})}, saved {_when(r['created_at'], d)}",
    ),
    "unknown_words": (
        _unknown_words, "/words", "No words are waiting to be sorted out.",
        lambda n: f"{_count(n, 'word')} the bot did not understand {'is' if n == 1 else 'are'} waiting for Staff.",
        lambda r, d: f"{_quote(r['word'])}: from {_and(r['names'])}, first seen {_when(r['at'], d)}",
    ),
    "recent_orders": (
        _recent_orders, "/orders", "There are no orders yet.",
        lambda n: "Here is the most recent order." if n == 1 else f"Here are the {n} most recent orders.",
        lambda r, d: f"{_clean(r['name'])}: {_money(r['total'], r['currency'])}, {_words(r['status'], ORDER_STATUS_WORDS)}, {_day(r['day'])}",
    ),
}


def _simple(topic: str, db: Database, as_of: date) -> LookupAnswer:
    fetch, link, empty, head, fact = SIMPLE_TOPICS[topic]
    rows = fetch(db, as_of)
    return _answer(topic, head(len(rows)) if rows else empty, [fact(row, as_of) for row in rows], link)


def _product_names(db: Database) -> dict[str, tuple[str, str]]:
    rows = _query(db, "select p.sku, p.name, u.name as unit from products p join units_of_measure u on u.code = p.unit_code")
    names = [_clean(r["name"]) for r in rows]
    return {r["sku"]: (f"{_clean(r['name'])} ({_clean(r['sku'])})" if names.count(_clean(r["name"])) > 1 else _clean(r["name"]), _clean(r["unit"])) for r in rows}


def _low_products(db: Database, as_of: date) -> list[calc.ProductStock]:
    low = [p for p in store.load_products(db, as_of) if p.min_stock > 0 and p.stock_qty < p.min_stock]
    return sorted(low, key=lambda p: (p.stock_qty / p.min_stock, p.sku))


def _supplier_orders(db: Database, statuses: list[str]) -> list[dict]:
    orders = _query(
        db,
        "select id, supplier, status, (decided_at at time zone %s)::date as decided_day from supplier_orders"
        " where status = any(%s) order by created_at, id",
        store.MANILA_TZ,
        statuses,
    )
    by_order = defaultdict(list)
    for row in _query(
        db,
        "select sol.supplier_order_id, p.name, p.supplier_days, coalesce(sol.approved_packs, sol.drafted_packs) as packs"
        " from supplier_order_lines sol join products p on p.sku = sol.sku order by sol.supplier_order_id, sol.sku",
    ):
        by_order[row["supplier_order_id"]].append(row)
    return [{**order, "lines": by_order[order["id"]]} for order in orders]


def _events(db: Database) -> list[dict]:
    return _query(db, "select name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier from events order by starts_on, id")


def _event_when(event: dict, as_of: date) -> str:
    days = (event["starts_on"] - as_of).days
    return f"starts in {days} days" if days > 1 else {1: "starts tomorrow", 0: "starts today"}.get(days, "is on now")


def brief_today(db: Database, as_of: date) -> LookupAnswer:
    waiting = [
        (_open_questions(db, as_of), "Buyer question", "waiting for an answer", "the oldest Buyer question, from {name}: a Buyer is waiting for an answer"),
        (_held_orders(db, as_of), "order", "held for review", "the held order from {name}: it does not go through until Staff approve or reject it"),
        (_supplier_orders(db, ["waiting"]), "supplier order", "waiting for approval", "approving the supplier order: the stock is not ordered until Staff approve it"),
        (_signups(db, as_of), "sign-up", "waiting for approval", "the new sign-up: that business cannot order until Staff approve it"),
        (_flagged(db, as_of), "flagged message", "waiting for review", "the flagged message: it is held and not read until Staff release it"),
        (_answers_waiting(db, as_of), "saved answer", "waiting to be confirmed", "confirming the saved answer: Buyers are already given it, so Staff should check it is right"),
    ]
    facts, first = [], ""
    for rows, one, state, opening in waiting:
        if rows:
            first = first or "Start with " + opening.format(name=_clean(rows[0].get("name"))) + "."
            oldest = f" (the oldest, from {_clean(rows[0]['name'])}, was asked {_when(rows[0]['created_at'], as_of)})" if one == "Buyer question" else ""
            facts.append(f"{_is(len(rows), one)} {state}{oldest}.")
    low = _low_products(db, as_of)
    if low:
        facts.append(f"{_is(len(low), 'product')} under {'its' if len(low) == 1 else 'their'} minimum stock.")
    soon = [e for e in _events(db) if e["ends_on"] >= as_of and (e["starts_on"] - as_of).days <= BRIEF_EVENT_DAYS]
    if soon:
        facts.append(f"{_clean(soon[0]['name'])} {_event_when(soon[0], as_of)} ({_range(soon[0]['starts_on'], soon[0]['ends_on'])}).")
    sold = _query(
        db,
        "select o.currency, sum(o.total) as total, count(*) as orders from orders o"
        f" where {SOLD_SQL} and {LOCAL_DATE_SQL} between %s::date and %s::date group by o.currency order by o.currency",
        list(SOLD_STATUSES),
        as_of.replace(day=1),
        as_of,
    )
    if sold:
        facts.append(f"Sales so far in {as_of:%B %Y}: {_and([_money(r['total'], r['currency']) for r in sold])} from {_count(sum(r['orders'] for r in sold), 'order')}.")
    if len(facts) > MAX_BRIEF_LINES:
        facts = facts[: MAX_BRIEF_LINES - 1] + [f"And {len(facts) - MAX_BRIEF_LINES + 1} more."]
    return _answer("brief_today", first or "Nothing is waiting for Staff today.", facts, "/questions")


def low_stock(db: Database, as_of: date) -> LookupAnswer:
    low = _low_products(db, as_of)
    names = _product_names(db) if low else {}
    facts = [
        f"{names[p.sku][0]}: {_num(p.stock_qty)} in stock, minimum {_num(p.min_stock)} ({names[p.sku][1]}), "
        + (f"{_num(p.on_the_way_qty)} on the way" if p.on_the_way_qty > 0 else "nothing on the way")
        for p in low
    ]
    sentence = f"{_is(len(low), 'product')} under {'its' if len(low) == 1 else 'their'} minimum stock, the lowest first." if low else "No products are under their minimum stock."
    return _answer("low_stock", sentence, facts, "/inventory")


def quiet_accounts(db: Database, as_of: date) -> LookupAnswer:
    quiet = sorted((b for b in store.load_buyers(db, as_of) if calc.is_quiet_buyer(b)), key=lambda b: (-b.days_since_order, b.name))
    never = [
        _clean(r["name"])
        for r in _query(
            db,
            "select c.name from customers c where not exists (select 1 from orders o where o.customer_id = c.id"
            f" and {SOLD_SQL} and {LOCAL_DATE_SQL} <= %s::date) order by c.name, c.id",
            list(SOLD_STATUSES),
            as_of,
        )
    ]
    facts = [f"{_clean(b.name)}: last order {_day(as_of - timedelta(days=b.days_since_order))}, {_count(b.days_since_order, 'day')} ago" for b in quiet]
    sentence = f"{_count(len(quiet), 'Account')} {'has' if len(quiet) == 1 else 'have'} gone quiet, the longest first." if quiet else "No Accounts have gone quiet."
    answer = _answer("quiet_accounts", sentence, facts, "/conversations")
    extra = f"\n- No orders at all, {_count(len(never), 'Account')}: {_and(never)}" if never else ""
    return LookupAnswer(answer.text + extra, answer.links, answer.follow_ups)


def supplier_orders(db: Database, as_of: date) -> LookupAnswer:
    orders = _supplier_orders(db, [s for s in ("waiting", "sent") if s not in CLOSED_SUPPLIER_STATUSES])
    if not orders:
        return _answer("supplier_orders", "No supplier orders are waiting for approval or on the way.", [], "/inventory")

    def line(order: dict, label: str) -> str:
        products = _and([f"{_count(item['packs'], 'pack')} of {_clean(item['name'])}" for item in order["lines"]]) or "no products"
        days = [item["supplier_days"] for item in order["lines"] if item["supplier_days"] is not None]
        expected = f", expected about {_day(order['decided_day'] + timedelta(days=max(days)))}" if label == "On the way" and days and order["decided_day"] else ""
        return f"{label}, {_clean(order['supplier']) if order['supplier'] else 'supplier not recorded'}: {products}{expected}"

    waiting, sent = [o for o in orders if o["status"] == "waiting"], [o for o in orders if o["status"] == "sent"]
    parts = [f"{len(rows)} {text}" for rows, text in ((waiting, "waiting for approval"), (sent, "on the way")) if rows]
    facts = [line(o, "Waiting for approval") for o in waiting] + [line(o, "On the way") for o in sent]
    return _answer("supplier_orders", f"{_count(len(orders), 'supplier order')}: {' and '.join(parts)}.", facts, "/inventory")


def offers(db: Database, as_of: date) -> LookupAnswer:
    zone = store.MANILA_TZ
    rows = _query(
        db,
        "select p.name, o.discount_pct, o.min_completed_orders, (o.starts_at at time zone %s)::date as start_day, (o.ends_at at time zone %s)::date as end_day"
        " from offers o join products p on p.sku = o.sku where o.active and (o.ends_at at time zone %s)::date >= %s::date order by o.starts_at, o.id",
        zone,
        zone,
        zone,
        as_of,
    )
    if not rows:
        return _answer("offers", "No Offers are running or coming.", [], "/offers")

    def line(r: dict, label: str) -> str:
        minimum = f"at least {_count(r['min_completed_orders'], 'completed order')}" if r["min_completed_orders"] else "no minimum of completed orders"
        return f"{label}, {_clean(r['name'])}: {_num(r['discount_pct'])}% off, {_range(r['start_day'], r['end_day'])}, {minimum}"

    running, coming = [r for r in rows if r["start_day"] <= as_of], [r for r in rows if r["start_day"] > as_of]
    parts = [f"{len(group)} {text}" for group, text in ((running, "running now"), (coming, "coming")) if group]
    facts = [line(r, "Running now") for r in running] + [line(r, "Coming") for r in coming]
    return _answer("offers", f"{_count(len(rows), 'Offer')}: {' and '.join(parts)}.", facts, "/offers")


def events(db: Database, as_of: date) -> LookupAnswer:
    rows = _events(db)
    coming = [e for e in rows if e["ends_on"] >= as_of]
    past = sorted((e for e in rows if as_of - timedelta(days=PAST_EVENT_DAYS) <= e["ends_on"] < as_of), key=lambda e: (e["ends_on"], e["starts_on"]), reverse=True)
    facts = [
        f"Coming, {_clean(e['name'])}: {_event_when(e, as_of)}, {_range(e['starts_on'], e['ends_on'])}; sales expected at {_num(e['multiplier'])} times the usual from {_range(e['sales_rise_from'], e['sales_rise_to'])}"
        for e in coming
    ] + [f"Past, {_clean(e['name'])}: ended {_count((as_of - e['ends_on']).days, 'day')} ago, {_range(e['starts_on'], e['ends_on'])}" for e in past]
    if not facts:
        return _answer("events", "No Events are coming, and none ended in the last 30 days.", [], "/inventory")
    sentence = f"{_is(len(coming), 'Event')} coming or on now." if coming else "No Events are coming."
    sentence += f" {_count(len(past), 'Event')} ended in the last 30 days." if past else ""
    return _answer("events", sentence, facts, "/inventory")


def account_list(db: Database, as_of: date) -> LookupAnswer:
    rows = _query(db, "select c.name, t.name as tier, (c.telegram_user_id is not null) as linked from customers c join tiers t on t.id = c.tier_id order by t.id, c.name, c.id")
    by_tier: dict[str, list[str]] = {}
    for r in rows:
        by_tier.setdefault(_clean(r["tier"]), []).append(_clean(r["name"]))
    sentence = f"We have {_count(len(rows), 'Account')}, {sum(r['linked'] for r in rows)} of them linked to Telegram." if rows else "There are no Accounts yet."
    return _answer("account_list", sentence, [f"{tier} ({len(names)}): {_and(names)}" for tier, names in by_tier.items()], "/conversations")


def what_i_can_do(db: Database, as_of: date) -> LookupAnswer:
    sentence = "I can look up what is waiting for Staff, stock, Accounts, orders, Offers and Events. You could ask:"
    return _answer("what_i_can_do", sentence, [QUESTIONS[key] for key in WHAT_I_CAN_DO_EXAMPLES], "/orders")


TOPIC_ANSWERS = {
    "brief_today": brief_today,
    **{topic: (lambda db, as_of, topic=topic: _simple(topic, db, as_of)) for topic in SIMPLE_TOPICS},
    "low_stock": low_stock,
    "quiet_accounts": quiet_accounts,
    "supplier_orders": supplier_orders,
    "offers": offers,
    "events": events,
    "account_list": account_list,
    "what_i_can_do": what_i_can_do,
}


def answer_topic(db: Database, topic: str, as_of: date) -> LookupAnswer:
    if topic not in TOPIC_ANSWERS:
        raise ValueError(f"unknown topic {topic}")
    return TOPIC_ANSWERS[topic](db, as_of)
