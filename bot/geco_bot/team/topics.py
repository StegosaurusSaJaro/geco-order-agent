from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from geco_bot.db import Database
from geco_bot.team import calc, store
from geco_bot.team.agents import sanitize_prompt_name
from geco_bot.team.answers import PAGE_LINKS
from geco_bot.team.snapshot import CLOSED_SUPPLIER_STATUSES, LOCAL_DATE_SQL, MAX_NAME_CHARS, SOLD_STATUSES, _query

MAX_FACTS = 8
BRIEF_EVENT_DAYS = 14
MAX_BRIEF_EVENTS = 3
MAX_EVENT_PRODUCTS = 4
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
ORDER_STATUS_WORDS = {"needs_review": "held for review"}
FLAG_WORDS = {"rate_limited": "sending too many messages", "injection": "an attempt to change the bot's rules"}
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


@dataclass(frozen=True)
class LookupAnswer:
    text: str
    links: list[str]
    follow_ups: list[str]


def _clean(value: str | None) -> str:
    return sanitize_prompt_name(value).replace('"', "'")[:MAX_NAME_CHARS].strip()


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


def _moment(as_of: date, now: datetime | None = None) -> datetime:
    first = datetime.combine(as_of, time.min, MANILA)
    return min(max(now or datetime.now(MANILA), first), first + timedelta(days=1) - timedelta(microseconds=1))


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


SIMPLE_TOPICS = {
    "open_questions": (
        "select c.name, q.question, q.created_at from open_questions q"
        " join conversations cv on cv.id = q.conversation_id join customers c on c.id = cv.customer_id"
        " where q.answered_at is null order by q.created_at, q.id",
        "/questions", "No Buyer questions are waiting for Staff.",
        lambda n: f"{_is(n, 'Buyer question')} waiting for Staff, oldest first.",
        lambda r, d: f"{_clean(r['name'])}: {_quote(r['question'])}, asked {_when(r['created_at'], d)}",
    ),
    "held_orders": (
        f"select c.name, o.total, o.currency, o.review_reasons, {LOCAL_DATE_SQL} as day"
        " from orders o join customers c on c.id = o.customer_id"
        " where o.status = 'needs_review' order by o.created_at, o.id",
        "/orders", "No orders are held for review.",
        lambda n: f"{_is(n, 'order')} held for review.",
        lambda r, d: f"{_clean(r['name'])}: {_money(r['total'], r['currency'])}, {_day(r['day'])}, held because {_and([_words(x, REVIEW_REASON_WORDS) for x in r['review_reasons']]) or 'no reason is recorded'}",
    ),
    "signups": (
        "select business_name, contact_name, telegram_name, coalesce(submitted_at, created_at) as at from signups where status = 'pending' order by submitted_at, id",
        "/signups", "No sign-ups are waiting for approval.",
        lambda n: f"{_is(n, 'sign-up')} waiting for approval.",
        lambda r, d: (_clean(r["business_name"] or "") or _clean(r["telegram_name"] or "") or "Name not recorded")
        + (f": contact {_clean(r['contact_name'])}, applied " if r["contact_name"] else ": applied ")
        + _when(r["at"], d),
    ),
    "flagged_messages": (
        "select s.decision, s.created_at, c.name from screening_log s"
        " left join customers c on c.telegram_user_id = s.telegram_user_id"
        " where s.status = 'held' order by s.created_at, s.id",
        "/flagged", "No flagged messages are waiting for review.",
        lambda n: f"{_is(n, 'flagged message')} waiting for review. The messages themselves are on the Flagged page.",
        lambda r, d: f"{_clean(r['name']) if r['name'] else 'An unregistered sender'}: flagged for {_words(r['decision'], FLAG_WORDS)}, {_when(r['created_at'], d)}",
    ),
    "answers_to_confirm": (
        "select title, source, created_at from knowledge_entries"
        " where audience = 'buyers' and status = 'unconfirmed' and replaced_by is null order by created_at, id",
        "/knowledge", "No saved answers are waiting to be confirmed.",
        lambda n: f"{_is(n, 'saved answer')} waiting to be confirmed.",
        lambda r, d: f"{_quote(r['title'])}: {'from a Staff answer, ' if r['source'].startswith('staff_answer') else ''}saved {_when(r['created_at'], d)}",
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
    rows = fetch(db, as_of) if callable(fetch) else _query(db, fetch)
    return _answer(topic, head(len(rows)) if rows else empty, [fact(row, as_of) for row in rows], link)


def _waiting(db: Database, topic: str) -> list[dict]:
    return _query(db, SIMPLE_TOPICS[topic][0])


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
        f"select id, supplier, status, (decided_at at time zone '{store.MANILA_TZ}')::date as decided_day from supplier_orders"
        " where status = any(%s) order by created_at, id",
        statuses,
    )
    by_order = defaultdict(list)
    for row in _query(
        db,
        "select sol.supplier_order_id, p.name, p.supplier_days, coalesce(sol.approved_packs, sol.drafted_packs) as packs"
        " from supplier_order_lines sol join products p on p.sku = sol.sku where coalesce(sol.approved_packs, sol.drafted_packs) > 0"
        " order by sol.supplier_order_id, sol.sku",
    ):
        by_order[row["supplier_order_id"]].append(row)
    return [{**order, "lines": by_order[order["id"]]} for order in orders]


def _events(db: Database) -> list[dict]:
    return _query(db, "select name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus from events order by starts_on, id")


def _event_when(event: dict, as_of: date) -> str:
    days = (event["starts_on"] - as_of).days
    return f"starts in {days} days" if days > 1 else {1: "starts tomorrow", 0: "starts today"}.get(days, "is on now")


def brief_today(db: Database, as_of: date) -> LookupAnswer:
    waiting = [
        (_waiting(db, "open_questions"), "Buyer question", "waiting for an answer", "the oldest Buyer question, from {name}: a Buyer is waiting for an answer", "/questions"),
        (_waiting(db, "held_orders"), "order", "held for review", "the held order from {name}: it does not go through until Staff approve or reject it", "/orders"),
        (_supplier_orders(db, ["waiting"]), "supplier order", "waiting for approval", "approving the supplier order: the stock is not ordered until Staff approve it", "/inventory"),
        (_waiting(db, "signups"), "sign-up", "", "the new sign-up: that business cannot order until Staff approve it", "/signups"),
        (_waiting(db, "flagged_messages"), "flagged message", "", "the flagged message: it is held and not read until Staff release it", "/flagged"),
        (_waiting(db, "answers_to_confirm"), "answer to confirm", "", "the saved answers: Staff should check they are right", "/knowledge"),
    ]
    facts, also, first, link = [], [], "", "/questions"
    for rows, one, state, opening, page in waiting:
        if rows and not first:
            first, link = "Start with " + opening.format(name=_clean(rows[0].get("name"))) + ".", page
        if rows and state:
            oldest = f" (the oldest, from {_clean(rows[0]['name'])}, was asked {_when(rows[0]['created_at'], as_of)})" if one == "Buyer question" else ""
            facts.append(f"{_is(len(rows), one)} {state}{oldest}.")
        elif rows:
            also.append(_count(len(rows), one, "answers to confirm" if one.startswith("answer") else None))
    if also:
        facts.append(f"Also waiting: {_and(also)}.")
    low = _low_products(db, as_of)
    if low:
        facts.append(f"{_is(len(low), 'product')} under {'its' if len(low) == 1 else 'their'} minimum stock.")
    soon = [e for e in _events(db) if e["ends_on"] >= as_of and (e["starts_on"] - as_of).days <= BRIEF_EVENT_DAYS]
    if soon:
        named = [f"{_clean(e['name'])} {_event_when(e, as_of)} ({_range(e['starts_on'], e['ends_on'])})" for e in soon[:MAX_BRIEF_EVENTS]]
        facts.append(_and(named + ([_count(len(soon) - MAX_BRIEF_EVENTS, "more Event")] if len(soon) > MAX_BRIEF_EVENTS else [])) + ".")
    sold_sql = f"select o.currency, sum(o.total) as total, count(*) as orders from orders o where {SOLD_SQL} and {LOCAL_DATE_SQL} between %s::date and %s::date group by o.currency order by o.currency"
    sold = _query(db, sold_sql, list(SOLD_STATUSES), as_of.replace(day=1), as_of)
    if sold:
        facts.append(f"Sales so far in {as_of:%B %Y}: {_and([_money(r['total'], r['currency']) for r in sold])} from {_count(sum(r['orders'] for r in sold), 'order')}.")
    return _answer("brief_today", first or "Nothing is waiting for Staff today.", facts, link)


def low_stock(db: Database, as_of: date) -> LookupAnswer:
    low = _low_products(db, as_of)
    names = _product_names(db) if low else {}
    facts = [
        f"{names[p.sku][0]}: {_num(p.stock_qty)} x {names[p.sku][1]} in stock, minimum {_num(p.min_stock)}, "
        + (f"{_num(p.on_the_way_qty)} on the way" if p.on_the_way_qty > 0 else "nothing on the way")
        for p in low
    ]
    sentence = f"{_is(len(low), 'product')} under {'its' if len(low) == 1 else 'their'} minimum stock, the lowest first." if low else "No products are under their minimum stock."
    return _answer("low_stock", sentence, facts, "/inventory")


def quiet_accounts(db: Database, as_of: date) -> LookupAnswer:
    quiet = sorted((b for b in store.load_buyers(db, as_of) if calc.is_quiet_buyer(b)), key=lambda b: (-b.days_since_order, b.name))
    never_sql = f"select c.name from customers c where not exists (select 1 from orders o where o.customer_id = c.id and o.status <> 'draft' and {LOCAL_DATE_SQL} <= %s::date) order by c.name, c.id"
    never = [_clean(r["name"]) for r in _query(db, never_sql, as_of)]
    facts = [f"{_clean(b.name)}: last order {_day(as_of - timedelta(days=b.days_since_order))}, {_count(b.days_since_order, 'day')} ago" for b in quiet]
    sentence = f"{_count(len(quiet), 'Account')} {'has' if len(quiet) == 1 else 'have'} gone quiet, the longest first." if quiet else "No Accounts have gone quiet."
    names = never[:MAX_FACTS] + ([f"{len(never) - MAX_FACTS} more"] if len(never) > MAX_FACTS else [])
    none_at_all = [f"No orders at all, {_count(len(never), 'Account')}: {_and(names)}"] if never else []
    return _answer("quiet_accounts", sentence, facts[: MAX_FACTS - 1] + none_at_all + facts[MAX_FACTS - 1 :], "/conversations")


def supplier_orders(db: Database, as_of: date) -> LookupAnswer:
    orders = _supplier_orders(db, [s for s in ("waiting", "sent") if s not in CLOSED_SUPPLIER_STATUSES])
    if not orders:
        return _answer("supplier_orders", "No supplier orders are waiting for approval or on the way.", [], "/inventory")

    def line(order: dict, label: str) -> str:
        products = _and([f"{_count(item['packs'], 'pack')} of {_clean(item['name'])}" for item in order["lines"]]) or "no products"
        days = [item["supplier_days"] for item in order["lines"] if item["supplier_days"] is not None]
        expected = f", expected about {_day(order['decided_day'] + timedelta(days=max(days)))}" if label == "on the way" and days and order["decided_day"] else ""
        return f"{_clean(order['supplier'] or '') or 'Supplier not recorded'}: {label}, {products}{expected}"

    waiting, sent = [o for o in orders if o["status"] == "waiting"], [o for o in orders if o["status"] == "sent"]
    parts = [f"{len(rows)} {text}" for rows, text in ((waiting, "waiting for approval"), (sent, "on the way")) if rows]
    facts = [line(o, "waiting for approval") for o in waiting] + [line(o, "on the way") for o in sent]
    return _answer("supplier_orders", f"{_count(len(orders), 'supplier order')}: {' and '.join(parts)}.", facts, "/inventory")


def offers(db: Database, as_of: date) -> LookupAnswer:
    moment = _moment(as_of)
    rows = _query(
        db,
        "select p.name, o.discount_pct, o.min_completed_orders, o.starts_at, o.ends_at"
        " from offers o join products p on p.sku = o.sku where o.active and o.ends_at > %s order by o.starts_at, o.id",
        moment,
    )
    if not rows:
        return _answer("offers", "No Offers are running or coming.", [], "/offers")

    def line(r: dict, label: str) -> str:
        minimum = f"at least {_count(r['min_completed_orders'], 'completed order')}" if r["min_completed_orders"] else "no minimum of completed orders"
        last_day = (r["ends_at"] - timedelta(microseconds=1)).astimezone(MANILA).date()
        return f"{_clean(r['name'])}: {_num(r['discount_pct'])}% off, {label}, {_range(r['starts_at'].astimezone(MANILA).date(), last_day)}, {minimum}"

    running, coming = [r for r in rows if r["starts_at"] <= moment], [r for r in rows if r["starts_at"] > moment]
    parts = [f"{len(group)} {text}" for group, text in ((running, "running now"), (coming, "coming")) if group]
    facts = [line(r, "running now") for r in running] + [line(r, "coming") for r in coming]
    return _answer("offers", f"{_count(len(rows), 'Offer')}: {' and '.join(parts)}.", facts, "/offers")


def events(db: Database, as_of: date) -> LookupAnswer:
    rows = _events(db)
    coming = [e for e in rows if e["ends_on"] >= as_of]
    past = sorted((e for e in rows if as_of - timedelta(days=PAST_EVENT_DAYS) <= e["ends_on"] < as_of), key=lambda e: (e["ends_on"], e["starts_on"]), reverse=True)

    products = _product_names(db)

    def rise(e: dict) -> str:
        names = [products[sku][0] for sku in e["affected_skus"] if sku in products]
        if len(names) > MAX_EVENT_PRODUCTS:
            names = [*names[: MAX_EVENT_PRODUCTS - 1], _count(len(names) - MAX_EVENT_PRODUCTS + 1, "more product")]
        times = f"{_num(e['multiplier'])} times the usual for {_and(names)} from {_range(e['sales_rise_from'], e['sales_rise_to'])}"
        return f"; sales expected at {times}" if names else ""

    facts = [f"{_clean(e['name'])}: {_event_when(e, as_of)}, {_range(e['starts_on'], e['ends_on'])}{rise(e)}" for e in coming] + [
        f"{_clean(e['name'])}: ended {_count((as_of - e['ends_on']).days, 'day')} ago, {_range(e['starts_on'], e['ends_on'])}" for e in past
    ]
    if not facts:
        return _answer("events", "No Events are coming, and none ended in the last 30 days. An Event that is not listed here is not on record.", [], "/inventory")
    sentence = f"{_is(len(coming), 'Event')} coming or on now." if coming else "No Events are coming."
    sentence += f" {_count(len(past), 'Event')} ended in the last 30 days." if past else ""
    sentence += " An Event that is not listed here is not on record."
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
    return _answer("what_i_can_do", sentence, [QUESTIONS[key] for key in ("brief_today", "low_stock", "open_questions", "quiet_accounts", "supplier_orders")], "/orders")


TOPIC_ANSWERS = {
    fn.__name__: fn
    for fn in (brief_today, low_stock, quiet_accounts, supplier_orders, offers, events, account_list, what_i_can_do)
} | {topic: partial(_simple, topic) for topic in SIMPLE_TOPICS}


def answer_topic(db: Database, topic: str, as_of: date) -> LookupAnswer:
    if topic not in TOPIC_ANSWERS:
        raise ValueError(f"unknown topic {topic}")
    return TOPIC_ANSWERS[topic](db, as_of)
