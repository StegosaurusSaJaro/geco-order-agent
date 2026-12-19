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
RECENT_ORDER_LIMIT = 8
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
    "low_stock": "What is low on stock?",
    "quiet_accounts": "Who has gone quiet?",
    "supplier_orders": "What is on the way from suppliers?",
    "offers": "Which Offers are running?",
    "events": "Which Events are coming?",
    "signups": "Any new sign-ups?",
    "flagged_messages": "Any flagged messages?",
    "unknown_words": "Which words were not understood?",
    "answers_to_confirm": "Which answers need confirming?",
    "account_list": "Who are our Accounts?",
    "recent_orders": "What are the latest orders?",
}
FOLLOW_UPS = {
    "brief_today": ["open_questions", "held_orders", "low_stock"],
    "open_questions": ["held_orders", "signups", "brief_today"],
    "held_orders": ["open_questions", "supplier_orders", "recent_orders"],
    "low_stock": ["supplier_orders", "events", "quiet_accounts"],
    "quiet_accounts": ["offers", "recent_orders", "account_list"],
    "supplier_orders": ["low_stock", "events", "held_orders"],
    "offers": ["quiet_accounts", "events", "account_list"],
    "events": ["low_stock", "offers", "supplier_orders"],
    "signups": ["flagged_messages", "account_list", "brief_today"],
    "flagged_messages": ["signups", "unknown_words", "brief_today"],
    "unknown_words": ["flagged_messages", "answers_to_confirm", "open_questions"],
    "answers_to_confirm": ["open_questions", "unknown_words", "brief_today"],
    "account_list": ["quiet_accounts", "recent_orders", "signups"],
    "recent_orders": ["held_orders", "quiet_accounts", "account_list"],
    "what_i_can_do": ["brief_today", "low_stock", "open_questions"],
}


@dataclass(frozen=True)
class LookupAnswer:
    text: str
    links: list[str]
    follow_ups: list[str]


def _clean(value: str | None) -> str:
    return sanitize_prompt_name(value)[:MAX_NAME_CHARS].strip()


def _quote(value: str | None) -> str:
    cleaned = sanitize_prompt_name(value).replace('"', "'")
    cut = len(cleaned) > MAX_NAME_CHARS
    return f'"{cleaned[:MAX_NAME_CHARS].strip()}{"..." if cut else ""}"'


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
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day} to {_day(end)}"
    return f"{_day(start)} to {_day(end)}"


def _count(n: int, singular: str, plural: str | None = None) -> str:
    return f"{n} {singular if n == 1 else plural or singular + 's'}"


def _are(n: int) -> str:
    return "is" if n == 1 else "are"


def _their(n: int) -> str:
    return "its" if n == 1 else "their"


def _and(items: list[str]) -> str:
    sep = "; " if any("," in item for item in items) else ", "
    return "".join(items) if len(items) < 2 else f"{sep.join(items[:-1])} and {items[-1]}"


def _when(stamp: datetime, as_of: date) -> str:
    local = stamp.astimezone(MANILA)
    days = (as_of - local.date()).days
    if days == 0:
        return f"today at {local:%H:%M}"
    if days == 1:
        return f"yesterday at {local:%H:%M}"
    return f"{days} days ago" if days > 1 else f"on {_day(local.date())}"


def _words(value: str | None, table: dict[str, str]) -> str:
    return table.get(value or "", _clean(value).replace("_", " "))


def _bullets(items: list[str], limit: int = MAX_FACTS) -> list[str]:
    shown = [f"- {item}" for item in items[:limit]]
    return shown + [f"- And {len(items) - limit} more."] if len(items) > limit else shown


def _answer(topic: str, sentence: str, facts: list[str], links: list[str], capped: bool = True) -> LookupAnswer:
    lines = [sentence, *(_bullets(facts) if capped else [f"- {fact}" for fact in facts])]
    follow_ups = [QUESTIONS[key] for key in FOLLOW_UPS[topic]]
    return LookupAnswer("\n".join(lines), [link for link in links if link in PAGE_LINKS][:2], follow_ups)


def _product_names(db: Database) -> dict[str, tuple[str, str]]:
    rows = _query(db, "select p.sku, p.name, u.name as unit from products p join units_of_measure u on u.code = p.unit_code")
    repeats = {name for name in (_clean(r["name"]) for r in rows) if sum(_clean(r["name"]) == name for r in rows) > 1}
    return {
        r["sku"]: (f"{_clean(r['name'])} ({_clean(r['sku'])})" if _clean(r["name"]) in repeats else _clean(r["name"]), _clean(r["unit"]))
        for r in rows
    }


def _low_products(db: Database, as_of: date) -> list[calc.ProductStock]:
    low = [p for p in store.load_products(db, as_of) if p.min_stock > 0 and p.stock_qty < p.min_stock]
    return sorted(low, key=lambda p: (p.stock_qty / p.min_stock, p.sku))


def _open_questions(db: Database) -> list[dict]:
    return _query(
        db,
        "select c.name, q.question, q.created_at from open_questions q"
        " join conversations cv on cv.id = q.conversation_id join customers c on c.id = cv.customer_id"
        " where q.answered_at is null order by q.created_at, q.id",
    )


def _held_orders(db: Database) -> list[dict]:
    return _query(
        db,
        f"select c.name, o.total, o.currency, o.review_reasons, {LOCAL_DATE_SQL} as day"
        " from orders o join customers c on c.id = o.customer_id"
        " where o.status = 'needs_review' order by o.created_at, o.id",
    )


def _supplier_orders(db: Database, statuses: list[str]) -> list[dict]:
    orders = _query(
        db,
        "select id, supplier, status, (decided_at at time zone %s)::date as decided_day from supplier_orders"
        " where status = any(%s) order by created_at, id",
        store.MANILA_TZ,
        statuses,
    )
    lines = _query(
        db,
        "select sol.supplier_order_id, p.name, p.sku, p.supplier_days,"
        " coalesce(sol.approved_packs, sol.drafted_packs) as packs from supplier_order_lines sol"
        " join products p on p.sku = sol.sku order by sol.supplier_order_id, sol.sku",
    )
    by_order = defaultdict(list)
    for row in lines:
        by_order[row["supplier_order_id"]].append(row)
    return [{**order, "lines": by_order[order["id"]]} for order in orders]


def _signups(db: Database) -> list[dict]:
    return _query(db, "select business_name, contact_name, telegram_name, submitted_at, created_at from signups where status = 'pending' order by submitted_at, id")


def _flagged(db: Database) -> list[dict]:
    return _query(
        db,
        "select s.decision, s.created_at, c.name from screening_log s"
        " left join customers c on c.telegram_user_id = s.telegram_user_id"
        " where s.status = 'held' order by s.created_at, s.id",
    )


def _answers_waiting(db: Database) -> list[dict]:
    return _query(
        db,
        "select title, source, created_at from knowledge_entries"
        " where audience = 'buyers' and status = 'unconfirmed' and replaced_by is null order by created_at, id",
    )


def _unknown_word_groups(db: Database) -> list[dict]:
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


def _events(db: Database) -> list[dict]:
    return _query(db, "select name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier from events order by starts_on, id")


def _event_when(event: dict, as_of: date) -> str:
    days = (event["starts_on"] - as_of).days
    if days > 1:
        return f"starts in {days} days"
    return {1: "starts tomorrow", 0: "starts today"}.get(days, "is on now")


def _sold_this_month(db: Database, as_of: date) -> list[dict]:
    return _query(
        db,
        "select o.currency, sum(o.total) as total, count(*) as orders from orders o"
        f" where {SOLD_SQL} and {LOCAL_DATE_SQL} between %s::date and %s::date group by o.currency order by o.currency",
        list(SOLD_STATUSES),
        as_of.replace(day=1),
        as_of,
    )


def brief_today(db: Database, as_of: date) -> LookupAnswer:
    questions, held, waiting = _open_questions(db), _held_orders(db), _supplier_orders(db, ["waiting"])
    signups, flagged, answers = _signups(db), _flagged(db), _answers_waiting(db)
    todo = [
        (questions, "Buyer question", "Buyer questions", "waiting for an answer", lambda r: f"the oldest, from {_clean(r['name'])}, was asked {_when(r['created_at'], as_of)}",
         f"Start with the oldest Buyer question, from {_clean(questions[0]['name'])}: a Buyer is waiting for an answer." if questions else ""),
        (held, "order", "orders", "held for review", None,
         f"Start with the held order from {_clean(held[0]['name'])}: it does not go through until Staff approve or reject it." if held else ""),
        (waiting, "supplier order", "supplier orders", "waiting for approval", None,
         "Start with approving the supplier order: the stock is not ordered until Staff approve it."),
        (signups, "sign-up", "sign-ups", "waiting for approval", None,
         "Start with the new sign-up: that business cannot order until Staff approve it."),
        (flagged, "flagged message", "flagged messages", "waiting for review", None,
         "Start with the flagged message: it is held and not read until Staff release it."),
        (answers, "saved answer", "saved answers", "waiting to be confirmed", None,
         "Start with confirming the saved answer: Buyers are already given it, so Staff should check it is right."),
    ]
    facts, first = [], ""
    for rows, one, many, state, extra, opening in todo:
        if not rows:
            continue
        first = first or opening
        suffix = f" ({extra(rows[0])})" if extra else ""
        facts.append(f"{_count(len(rows), one, many)} {_are(len(rows))} {state}{suffix}.")
    low = _low_products(db, as_of)
    if low:
        facts.append(f"{_count(len(low), 'product')} {_are(len(low))} under {_their(len(low))} minimum stock.")
    soon = [e for e in _events(db) if e["ends_on"] >= as_of and (e["starts_on"] - as_of).days <= BRIEF_EVENT_DAYS]
    if soon:
        facts.append(f"{_clean(soon[0]['name'])} {_event_when(soon[0], as_of)} ({_range(soon[0]['starts_on'], soon[0]['ends_on'])}).")
    sold = _sold_this_month(db, as_of)
    if sold:
        facts.append(f"Sales so far in {as_of:%B %Y}: {_and([_money(r['total'], r['currency']) for r in sold])} from {_count(sum(r['orders'] for r in sold), 'order')}.")
    sentence = first or "Nothing is waiting for Staff today."
    if len(facts) > MAX_BRIEF_LINES:
        facts = facts[: MAX_BRIEF_LINES - 1] + [f"And {len(facts) - MAX_BRIEF_LINES + 1} more."]
    return _answer("brief_today", sentence, facts, ["/questions", "/orders"], capped=False)


def open_questions(db: Database, as_of: date) -> LookupAnswer:
    rows = _open_questions(db)
    if not rows:
        return _answer("open_questions", "No Buyer questions are waiting for Staff.", [], ["/questions"])
    facts = [f"{_clean(r['name'])}: {_quote(r['question'])}, asked {_when(r['created_at'], as_of)}" for r in rows]
    return _answer("open_questions", f"{_count(len(rows), 'Buyer question')} {_are(len(rows))} waiting for Staff, oldest first.", facts, ["/questions"])


def held_orders(db: Database, as_of: date) -> LookupAnswer:
    rows = _held_orders(db)
    if not rows:
        return _answer("held_orders", "No orders are held for review.", [], ["/orders"])
    facts = []
    for r in rows:
        reasons = _and([_words(x, REVIEW_REASON_WORDS) for x in r["review_reasons"]]) if r["review_reasons"] else "no reason is recorded"
        facts.append(f"{_clean(r['name'])}: {_money(r['total'], r['currency'])}, {_day(r['day'])}, held because {reasons}")
    return _answer("held_orders", f"{_count(len(rows), 'order')} {_are(len(rows))} held for review.", facts, ["/orders"])


def low_stock(db: Database, as_of: date) -> LookupAnswer:
    low = _low_products(db, as_of)
    if not low:
        return _answer("low_stock", "No products are under their minimum stock.", [], ["/inventory"])
    names = _product_names(db)
    facts = [
        f"{names[p.sku][0]}: {_num(p.stock_qty)} in stock, minimum {_num(p.min_stock)} ({names[p.sku][1]}), "
        + (f"{_num(p.on_the_way_qty)} on the way" if p.on_the_way_qty > 0 else "nothing on the way")
        for p in low
    ]
    return _answer("low_stock", f"{_count(len(low), 'product')} {_are(len(low))} under {_their(len(low))} minimum stock, the lowest first.", facts, ["/inventory"])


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
    answer = _answer("quiet_accounts", sentence, facts, ["/conversations", "/orders"])
    if never:
        extra = f"- No orders at all, {_count(len(never), 'Account')}: {_and(never)}"
        return LookupAnswer(f"{answer.text}\n{extra}", answer.links, answer.follow_ups)
    return answer


def supplier_orders(db: Database, as_of: date) -> LookupAnswer:
    orders = _supplier_orders(db, [s for s in ("waiting", "sent") if s not in CLOSED_SUPPLIER_STATUSES])
    waiting, sent = [o for o in orders if o["status"] == "waiting"], [o for o in orders if o["status"] == "sent"]
    if not orders:
        return _answer("supplier_orders", "No supplier orders are waiting for approval or on the way.", [], ["/inventory"])

    def line(order: dict, label: str) -> str:
        products = _and([f"{_count(item['packs'], 'pack')} of {_clean(item['name'])}" for item in order["lines"]]) or "no products"
        days = [item["supplier_days"] for item in order["lines"] if item["supplier_days"] is not None]
        expected = f", expected about {_day(order['decided_day'] + timedelta(days=max(days)))}" if label == "On the way" and days and order["decided_day"] else ""
        return f"{label}, {_clean(order['supplier']) if order['supplier'] else 'supplier not recorded'}: {products}{expected}"

    parts = [f"{len(rows)} {text}" for rows, text in ((waiting, "waiting for approval"), (sent, "on the way")) if rows]
    facts = [line(o, "Waiting for approval") for o in waiting] + [line(o, "On the way") for o in sent]
    return _answer("supplier_orders", f"{_count(len(orders), 'supplier order')}: {' and '.join(parts)}.", facts, ["/inventory"])


def offers(db: Database, as_of: date) -> LookupAnswer:
    rows = _query(
        db,
        "select p.name, o.discount_pct, o.min_completed_orders,"
        " (o.starts_at at time zone %s)::date as start_day, (o.ends_at at time zone %s)::date as end_day"
        " from offers o join products p on p.sku = o.sku where o.active and (o.ends_at at time zone %s)::date >= %s::date"
        " order by o.starts_at, o.id",
        store.MANILA_TZ,
        store.MANILA_TZ,
        store.MANILA_TZ,
        as_of,
    )
    if not rows:
        return _answer("offers", "No Offers are running or coming.", [], ["/offers"])

    def line(r: dict, label: str) -> str:
        minimum = f"at least {_count(r['min_completed_orders'], 'completed order')}" if r["min_completed_orders"] else "no minimum of completed orders"
        return f"{label}, {_clean(r['name'])}: {_num(r['discount_pct'])}% off, {_range(r['start_day'], r['end_day'])}, {minimum}"

    running = [r for r in rows if r["start_day"] <= as_of]
    coming = [r for r in rows if r["start_day"] > as_of]
    parts = [f"{len(group)} {text}" for group, text in ((running, "running now"), (coming, "coming")) if group]
    facts = [line(r, "Running now") for r in running] + [line(r, "Coming") for r in coming]
    return _answer("offers", f"{_count(len(rows), 'Offer')}: {' and '.join(parts)}.", facts, ["/offers"])


def events(db: Database, as_of: date) -> LookupAnswer:
    rows = _events(db)
    coming = [e for e in rows if e["ends_on"] >= as_of]
    past = sorted((e for e in rows if as_of - timedelta(days=PAST_EVENT_DAYS) <= e["ends_on"] < as_of), key=lambda e: (e["ends_on"], e["starts_on"]), reverse=True)
    if not coming and not past:
        return _answer("events", "No Events are coming, and none ended in the last 30 days.", [], ["/inventory"])
    facts = [
        f"Coming, {_clean(e['name'])}: {_event_when(e, as_of)}, {_range(e['starts_on'], e['ends_on'])}; sales expected at {_num(e['multiplier'])} times the usual from {_range(e['sales_rise_from'], e['sales_rise_to'])}"
        for e in coming
    ] + [f"Past, {_clean(e['name'])}: ended {_count((as_of - e['ends_on']).days, 'day')} ago, {_range(e['starts_on'], e['ends_on'])}" for e in past]
    sentence = f"{_count(len(coming), 'Event')} {_are(len(coming))} coming or on now." if coming else "No Events are coming."
    if past:
        sentence += f" {_count(len(past), 'Event')} ended in the last 30 days."
    return _answer("events", sentence, facts, ["/inventory"])


def signups(db: Database, as_of: date) -> LookupAnswer:
    rows = _signups(db)
    if not rows:
        return _answer("signups", "No sign-ups are waiting for approval.", [], ["/signups"])
    facts = [
        f"{_clean(r['business_name'] or r['telegram_name']) if r['business_name'] or r['telegram_name'] else 'name not recorded'}"
        + (f", contact {_clean(r['contact_name'])}" if r["contact_name"] else "")
        + f", applied {_when(r['submitted_at'] or r['created_at'], as_of)}"
        for r in rows
    ]
    return _answer("signups", f"{_count(len(rows), 'sign-up')} {_are(len(rows))} waiting for approval.", facts, ["/signups"])


def flagged_messages(db: Database, as_of: date) -> LookupAnswer:
    rows = _flagged(db)
    if not rows:
        return _answer("flagged_messages", "No flagged messages are waiting for review.", [], ["/flagged"])
    facts = [f"{_clean(r['name']) if r['name'] else 'An unregistered sender'}: flagged for {_words(r['decision'], FLAG_WORDS)}, {_when(r['created_at'], as_of)}" for r in rows]
    sentence = f"{_count(len(rows), 'flagged message')} {_are(len(rows))} waiting for review. The messages themselves are on the Flagged page."
    return _answer("flagged_messages", sentence, facts, ["/flagged"])


def unknown_words(db: Database, as_of: date) -> LookupAnswer:
    groups = _unknown_word_groups(db)
    if not groups:
        return _answer("unknown_words", "No words are waiting to be sorted out.", [], ["/words"])
    facts = [f"{_quote(g['word'])}: from {_and(g['names'])}, first seen {_when(g['at'], as_of)}" for g in groups]
    return _answer("unknown_words", f"{_count(len(groups), 'word')} the bot did not understand {_are(len(groups))} waiting for Staff.", facts, ["/words"])


def answers_to_confirm(db: Database, as_of: date) -> LookupAnswer:
    rows = _answers_waiting(db)
    if not rows:
        return _answer("answers_to_confirm", "No saved answers are waiting to be confirmed.", [], ["/knowledge"])
    facts = [f"{_quote(r['title'])}: from {_words(r['source'], {})}, saved {_when(r['created_at'], as_of)}" for r in rows]
    return _answer("answers_to_confirm", f"{_count(len(rows), 'saved answer')} {_are(len(rows))} waiting to be confirmed.", facts, ["/knowledge"])


def account_list(db: Database, as_of: date) -> LookupAnswer:
    rows = _query(db, "select c.name, t.name as tier, (c.telegram_user_id is not null) as linked from customers c join tiers t on t.id = c.tier_id order by t.id, c.name, c.id")
    if not rows:
        return _answer("account_list", "There are no Accounts yet.", [], ["/conversations"])
    by_tier: dict[str, list[str]] = {}
    for r in rows:
        by_tier.setdefault(_clean(r["tier"]), []).append(_clean(r["name"]))
    linked = sum(1 for r in rows if r["linked"])
    facts = [f"{tier} ({len(names)}): {_and(names)}" for tier, names in by_tier.items()]
    return _answer("account_list", f"We have {_count(len(rows), 'Account')}, {linked} of them linked to Telegram.", facts, ["/conversations"])


def recent_orders(db: Database, as_of: date) -> LookupAnswer:
    rows = _query(
        db,
        f"select c.name, o.status, o.total, o.currency, {LOCAL_DATE_SQL} as day from orders o join customers c on c.id = o.customer_id"
        f" where o.status <> 'draft' and {LOCAL_DATE_SQL} <= %s::date"
        " order by coalesce(o.confirmed_at, o.created_at) desc, o.id desc limit %s",
        as_of,
        RECENT_ORDER_LIMIT,
    )
    if not rows:
        return _answer("recent_orders", "There are no orders yet.", [], ["/orders"])
    facts = [f"{_clean(r['name'])}: {_money(r['total'], r['currency'])}, {_words(r['status'], ORDER_STATUS_WORDS)}, {_day(r['day'])}" for r in rows]
    sentence = "Here is the most recent order." if len(rows) == 1 else f"Here are the {len(rows)} most recent orders."
    return _answer("recent_orders", sentence, facts, ["/orders"])


def what_i_can_do(db: Database, as_of: date) -> LookupAnswer:
    examples = [QUESTIONS[key] for key in ("brief_today", "low_stock", "open_questions", "quiet_accounts", "supplier_orders")]
    return _answer("what_i_can_do", "I can look up what is waiting for Staff, stock, Accounts, orders, Offers and Events. You could ask:", examples, ["/orders"])


TOPIC_ANSWERS = {
    "brief_today": brief_today,
    "open_questions": open_questions,
    "held_orders": held_orders,
    "low_stock": low_stock,
    "quiet_accounts": quiet_accounts,
    "supplier_orders": supplier_orders,
    "offers": offers,
    "events": events,
    "signups": signups,
    "flagged_messages": flagged_messages,
    "unknown_words": unknown_words,
    "answers_to_confirm": answers_to_confirm,
    "account_list": account_list,
    "recent_orders": recent_orders,
    "what_i_can_do": what_i_can_do,
}


def answer_topic(db: Database, topic: str, as_of: date) -> LookupAnswer:
    if topic not in TOPIC_ANSWERS:
        raise ValueError(f"unknown topic {topic}")
    return TOPIC_ANSWERS[topic](db, as_of)
