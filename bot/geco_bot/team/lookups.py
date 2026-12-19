from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import calendar
from typing import Literal

from pydantic import BaseModel

from geco_bot.db import Database
from geco_bot.offers import discounted_price
from geco_bot.team import snapshot, store

TOPIC_NAMES = (
    "brief_today", "open_questions", "held_orders", "low_stock", "quiet_accounts", "supplier_orders", "offers", "events",
    "signups", "flagged_messages", "unknown_words", "answers_to_confirm", "account_list", "recent_orders", "what_i_can_do",
)
PeriodName = Literal[
    "today", "yesterday", "this_week", "last_week", "week_before_last", "this_month", "last_month", "same_month_last_year",
    "this_year", "last_year", "last_7_days", "last_30_days", "last_90_days", "dates",
]
PRICE_CURRENCY = "USD"
MAX_BULLETS = 8
MAX_LIMIT = 10
DEFAULT_RANK_LIMIT = 5
DEFAULT_DATE_LIMIT = 14
MAX_MATCHES_NAMED = 4
MIN_PARTIAL_CHARS = 3
MAX_FOLLOW_UPS = 3
MAX_FOLLOW_UP_CHARS = 60
QUOTE_CHARS = 120
PERCENT = Decimal(100)
CENT = Decimal("0.01")
DATE_GROUPS = ("day", "week", "month")
DEFAULT_DETAILS = ("stock", "price", "sales")
FACT_LABELS = {"halal": "Halal", "gluten_free": "Gluten free", "contains_nuts": "Contains nuts"}
MEASURE_NAMES = {"sales": "sales", "orders": "orders", "units": "units sold", "average_order": "average order"}
GROUP_NOUNS = {"product": "product", "category": "category", "account": "Account"}
RANK_PHRASES = {"stock": "stock", "price": "price", "cost": "cost", "margin": "margin", "units_sold": "units sold in the last 30 days"}
DATE_QUESTION = "I could not read those dates. Which days do you mean? For example, 3 to 10 November 2026."
LOCAL_DATE = snapshot.LOCAL_DATE_SQL
KEY_SQL = {
    "total": "1", "day": LOCAL_DATE, "week": f"date_trunc('week', {LOCAL_DATE})::date", "month": f"date_trunc('month', {LOCAL_DATE})::date",
    "product": "p.sku", "category": "p.category", "account": "c.id::text",
}
LABEL_SQL = {"product": "p.name", "category": "p.category", "account": "c.name"}


class Ask(BaseModel):
    about: Literal["topic", "product", "account", "sales", "product_ranking"]
    topic: Literal[TOPIC_NAMES] | None = None
    sku: str | None = None
    account: str | None = None
    category: str | None = None
    details: list[Literal["stock", "price", "cost_and_margin", "sales", "facts", "on_the_way", "tier", "last_order", "top_products", "follow_ups", "contact"]] = []
    measure: Literal["sales", "orders", "units", "average_order"] | None = None
    group_by: Literal["total", "day", "week", "month", "product", "category", "account"] | None = None
    period: PeriodName | None = None
    compare_to: PeriodName | None = None
    start: str | None = None
    end: str | None = None
    rank_by: Literal["stock", "price", "cost", "margin", "units_sold", "sales"] | None = None
    order: Literal["highest", "lowest"] | None = None
    limit: int | None = None


@dataclass(frozen=True)
class LookupAnswer:
    text: str
    links: list[str]
    follow_ups: list[str]


@dataclass(frozen=True)
class _Span:
    start: date
    end: date
    natural_end: date
    words: str
    label: str | None
    whole_year: bool


def _date(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _range(start: date, end: date) -> str:
    if start == end:
        return _date(start)
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day} to {_date(end)}"
    if start.year == end.year:
        return f"{start.day} {calendar.month_name[start.month]} to {_date(end)}"
    return f"{_date(start)} to {_date(end)}"


def _money(value: Decimal, currency: str) -> str:
    return f"{value.quantize(CENT, ROUND_HALF_UP):,.2f} {currency}"


def _qty(value) -> str:
    return snapshot.normalize_number(str(value))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _percent(part: Decimal, whole: Decimal) -> int:
    value = abs(part / whole * PERCENT).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return int(value) if part >= 0 else -int(value)


def _quote(text: str) -> str:
    clean = snapshot.sanitize_prompt_name(text)
    return f'"{clean[:QUOTE_CHARS]}{"..." if len(clean) > QUOTE_CHARS else ""}"'


def _limit(raw: int | None, default: int) -> int:
    return default if raw is None else max(1, min(MAX_LIMIT, raw))


def _reply(sentence: str, bullets=(), links=(), follow_ups=(), cap: int = MAX_BULLETS) -> LookupAnswer:
    lines = [f"- {b}" for b in bullets]
    if len(lines) > cap:
        lines = [*lines[:cap], f"- And {len(lines) - cap} more."]
    return LookupAnswer("\n".join([sentence, *lines]), list(links), [q for q in follow_ups if len(q) <= MAX_FOLLOW_UP_CHARS][:MAX_FOLLOW_UPS])


def _month_end(day: date) -> date:
    return snapshot._month_start(day.year, day.month + 1) - timedelta(days=1)


def _named(period: str, a: date) -> tuple[date, date, str] | None:
    monday = a - timedelta(days=a.weekday())
    month = a.replace(day=1)
    last_month = snapshot._month_start(a.year, a.month - 1)
    year_ago = snapshot._month_start(a.year - 1, a.month)
    spans = {
        "today": (a, a, "today"), "yesterday": (a - timedelta(days=1),) * 2 + ("yesterday",),
        "this_week": (monday, monday + timedelta(days=6), "this week"), "last_week": (monday - timedelta(days=7), monday - timedelta(days=1), "last week"),
        "week_before_last": (monday - timedelta(days=14), monday - timedelta(days=8), "the week before last"),
        "this_month": (month, _month_end(month), "this month"), "last_month": (last_month, month - timedelta(days=1), "last month"),
        "same_month_last_year": (year_ago, _month_end(year_ago), "the same month last year"),
        "this_year": (date(a.year, 1, 1), date(a.year, 12, 31), "this year"), "last_year": (date(a.year - 1, 1, 1), date(a.year - 1, 12, 31), "last year"),
        "last_7_days": (a - timedelta(days=6), a, "the last 7 days"), "last_30_days": (a - timedelta(days=29), a, "the last 30 days"),
        "last_90_days": (a - timedelta(days=89), a, "the last 90 days"),
    }
    return spans.get(period)


def _phrase(start: date, end: date, label: str | None, unfinished: bool = False) -> str:
    if start == end:
        text = f"On {_date(start)}"
    elif start.day == 1 and end == _month_end(start):
        text = f"In {calendar.month_name[start.month]} {start.year}"
    else:
        text = f"From {_range(start, end)}"
    return f"{text} ({label}{' so far' if unfinished else ''})" if label else text


def _span(period: str | None, start: str | None, end: str | None, as_of: date) -> _Span | str:
    if period is None and not (start and start.strip()) and not (end and end.strip()):
        period = "this_month"
    named = _named(period, as_of) if period else None
    if named is not None:
        first, natural, label = named
        last = min(natural, as_of) if first <= as_of else None
        if last is None:
            return "That period has not started yet. Which days do you mean?"
        return _Span(first, last, natural, _phrase(first, last, label, last < natural), label, period in ("this_year", "last_year"))
    try:
        first = date.fromisoformat(start.strip())
        last = date.fromisoformat(end.strip()) if end and end.strip() else as_of
    except (ValueError, AttributeError):
        return DATE_QUESTION
    if first > last:
        return "The start date is after the end date. Which days do you mean?"
    if first > as_of:
        return "Those days have not happened yet. Which days do you mean?"
    cut = last > as_of
    last = min(last, as_of)
    words = _phrase(first, last, None) + (f" (stopping at today, {_date(as_of)}, because later days have not happened yet)" if cut else "")
    return _Span(first, last, last, words, None, False)


def resolve_period(period: str | None, start: str | None, end: str | None, as_of: date) -> tuple[date | None, date | None, str]:
    span = _span(period, start, end, as_of)
    return (None, None, span) if isinstance(span, str) else (span.start, span.end, span.words)


def _find(text: str | None, entries: list[dict], noun: str, plural: str, source: str) -> tuple[dict | None, str | None]:
    clean = (text or "").strip()
    if not clean:
        return None, f"Which {noun} do you mean?"
    low = clean.casefold()
    tests = (lambda t: t == clean, lambda t: t.casefold() == low, lambda t: len(low) >= MIN_PARTIAL_CHARS and low in t.casefold())
    for test in tests:
        hits = [e for e in entries if any(test(t) for t in e["terms"])]
        if len(hits) == 1:
            return hits[0], None
        if hits:
            names = [h["label"] for h in hits[:MAX_MATCHES_NAMED]]
            shown = [f"{h['label']} ({h['sku']})" for h in hits[:MAX_MATCHES_NAMED]] if len(set(names)) < len(names) else names
            more = f", and {len(hits) - MAX_MATCHES_NAMED} more" if len(hits) > MAX_MATCHES_NAMED else ""
            return None, f"Several {plural} match {_quote(clean)}. Which one do you mean: {', '.join(shown)}{more}?"
    return None, f"{_quote(clean)} is not in {source}."


def find_product(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    rows = snapshot._query(db, "select p.sku, p.name, p.category, p.active, p.stock_qty, p.min_stock, p.cost, u.name as unit from products p join units_of_measure u on u.code = p.unit_code order by p.sku")
    return _find(text, [{**r, "id": r["sku"], "label": snapshot._clean(r["name"]), "terms": [r["sku"], r["name"]]} for r in rows], "product", "products", "our product list")


def find_account(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    rows = snapshot._query(db, "select c.id::text as id, c.name, c.tier_id, t.name as tier, (c.follow_ups_stopped_at is not null) as paused from customers c join tiers t on t.id = c.tier_id order by c.name, c.id")
    return _find(text, [{**r, "label": snapshot._clean(r["name"]), "terms": [r["name"]]} for r in rows], "Account", "Accounts", "our Accounts")


def _find_category(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    names = [r["category"] for r in snapshot._query(db, "select distinct category from products order by 1")]
    entries = [{"id": n, "label": f"the {n.replace('_', ' ')} category", "terms": [n, n.replace("_", " ")]} for n in names]
    return _find(text, entries, "category", "categories", "our product categories")


def _price_rows(db: Database) -> tuple[list[dict], dict]:
    return snapshot._query(db, "select id, name from tiers order by id"), store.load_tier_prices(db)


def _product_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    product, problem = find_product(db, ask.sku)
    if product is None:
        return _reply(problem)
    tiers, prices = _price_rows(db)
    account_name = None
    if ask.account and ask.account.strip():
        account, problem = find_account(db, ask.account)
        if account is None:
            return _reply(problem)
        tiers, account_name = [t for t in tiers if t["id"] == account["tier_id"]], account["label"]
    sku, name, unit, cost = product["sku"], product["label"], product["unit"], product["cost"]
    pairs = []
    for detail in dict.fromkeys(ask.details) or DEFAULT_DETAILS:
        if detail == "stock":
            pairs.append(("Stock", f"{_qty(product['stock_qty'])} in stock, minimum {_qty(product['min_stock'])} ({unit})"))
        elif detail == "price":
            shown = ", ".join(f"{t['name']} {_money(prices[t['id'], sku], PRICE_CURRENCY) if (t['id'], sku) in prices else 'not recorded'}" for t in tiers)
            pairs.append((f"Price for {account_name}" if account_name else "Price", shown))
            for offer in snapshot._query(db, f"select discount_pct, min_completed_orders, (starts_at at time zone '{store.MANILA_TZ}')::date as s, (ends_at at time zone '{store.MANILA_TZ}')::date as e from offers where sku = %s and active order by id", sku):
                if offer["s"] <= as_of <= offer["e"]:
                    deal = ", ".join(f"{t['name']} {_money(discounted_price(prices[t['id'], sku], offer['discount_pct']), PRICE_CURRENCY)}" for t in tiers if (t["id"], sku) in prices)
                    need = f", for Accounts with at least {offer['min_completed_orders']} completed orders" if offer["min_completed_orders"] else ""
                    pairs.append(("Offer", f"{_qty(offer['discount_pct'])}% off, {_range(offer['s'], offer['e'])}{need}: {deal}"))
        elif detail == "cost_and_margin":
            pairs.append(("Cost", "not recorded, so the margin is not known" if cost is None else _money(cost, PRICE_CURRENCY)))
            if cost is not None:
                pairs.append(("Margin", ", ".join(f"{t['name']} {_percent(prices[t['id'], sku] - cost, prices[t['id'], sku])}%" for t in tiers if prices.get((t["id"], sku)))))
        elif detail == "sales":
            short, long = snapshot._sold_by_window(db, as_of, snapshot.SHORT_WINDOW_DAYS), snapshot._sold_by_window(db, as_of, snapshot.LONG_WINDOW_DAYS)
            pairs.append(("Units sold", f"{_qty(short.get(sku, 0))} in the last 30 days, {_qty(long.get(sku, 0))} in the last 90 days ({unit})"))
        elif detail == "on_the_way":
            way = next((p.on_the_way_qty for p in store.load_products(db, as_of) if p.sku == sku), None)
            pairs.append(("On the way", "not recorded" if way is None else f"{_qty(way)} ({unit})" if way else "nothing ordered from suppliers"))
        elif detail == "facts":
            facts = {r["fact"]: r["value"] for r in snapshot._query(db, "select fact, value from product_facts where sku = %s", sku)}
            pairs.extend((label, "not known" if facts.get(fact, "unknown") == "unknown" else facts[fact]) for fact, label in FACT_LABELS.items())
    if not product["active"]:
        pairs.insert(0, ("Status", f"{name} is inactive"))
    follow = [f"How many {name} did we sell last month?", f"What is the margin on {name}?"]
    if len(pairs) == 1:
        return _reply(f"{pairs[0][0]} for {name}: {pairs[0][1]}.", links=["/inventory"], follow_ups=follow)
    return _reply(f"Here is what we have for {name}.", [f"{k}: {v}" for k, v in pairs], ["/inventory"], follow)


def _account_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    account, problem = find_account(db, ask.account)
    if account is None:
        return _reply(problem)
    name, cid = account["label"], account["id"]
    sold = "o.status::text = any(%s)"
    last = snapshot._query(db, f"select {LOCAL_DATE} as d, o.currency, o.total, (select count(*) from order_lines ol where ol.order_id = o.id and ol.version = o.version) as items from orders o where o.customer_id = %s and {sold} and {LOCAL_DATE} <= %s::date order by coalesce(o.confirmed_at, o.created_at) desc, o.id desc limit 1", cid, list(snapshot.SOLD_STATUSES), as_of)
    totals = snapshot._query(db, f"select o.currency, sum(o.total) as total, count(*) as orders from orders o where o.customer_id = %s and {sold} and {LOCAL_DATE} > (%s::date - %s) and {LOCAL_DATE} <= %s::date group by o.currency order by o.currency", cid, list(snapshot.SOLD_STATUSES), as_of, snapshot.LONG_WINDOW_DAYS, as_of)
    follow = [f"What does {name} usually buy?", f"How much did {name} order last month?"]
    if not last:
        return _reply(f"{name} has no orders on record.", [f"Tier: {account['tier']}"], ["/orders"], follow)
    order = last[0]
    last_text = f"{_date(order['d'])} for {_money(order['total'], order['currency'])}, {_plural(order['items'], 'item')}"
    count = sum(r["orders"] for r in totals)
    total_text = " and ".join(_money(r["total"], r["currency"]) for r in totals) + f" in {_plural(count, 'order')}" if totals else "no orders"
    top = [f"{snapshot._clean(r['name'])}: {_qty(r['qty'])} ({r['unit']}) in the last 90 days" for r in snapshot._query(db, f"select p.name, u.name as unit, sum(ol.quantity) as qty from order_lines ol join orders o on o.id = ol.order_id and ol.version = o.version join products p on p.sku = ol.sku join units_of_measure u on u.code = ol.unit_code where o.customer_id = %s and {sold} and {LOCAL_DATE} > (%s::date - %s) and {LOCAL_DATE} <= %s::date group by p.sku, p.name, u.name order by qty desc, p.sku limit %s", cid, list(snapshot.SOLD_STATUSES), as_of, snapshot.LONG_WINDOW_DAYS, as_of, snapshot.TOP_PRODUCT_COUNT)]
    if not ask.details:
        return _reply(f"{name} last ordered on {_date(order['d'])} ({_money(order['total'], order['currency'])}), and has {total_text} over the last 90 days.", top, ["/orders"], follow)
    pairs = []
    for detail in dict.fromkeys(ask.details):
        if detail == "tier":
            pairs.append(("Tier", account["tier"]))
        elif detail == "last_order":
            pairs += [("Last order", last_text), ("Last 90 days", total_text)]
        elif detail == "follow_ups":
            pairs.append(("Follow-ups", "paused" if account["paused"] else "on"))
        elif detail == "contact":
            pairs.append(("Contact", "see this Account's page for contact details"))
    bullets = [f"{k}: {v}" for k, v in pairs] + (top if "top_products" in ask.details else [])
    if len(bullets) == 1 and not top:
        return _reply(f"{pairs[0][0]} for {name}: {pairs[0][1]}.", links=["/orders"], follow_ups=follow)
    return _reply(f"Here is what we have for {name}.", bullets, ["/orders"], follow)


def _label(group: str, key, label) -> str:
    if group == "day":
        return _date(key)
    if group == "week":
        return _range(key, key + timedelta(days=6))
    if group == "month":
        return f"{calendar.month_name[key.month]} {key.year}"
    return snapshot._clean(label).replace("_", " ")


def _figures(db: Database, flt: dict, span: _Span, measure: str, group: str) -> dict:
    lines = bool(flt.get("sku") or flt.get("category")) or group in ("product", "category") or measure == "units"
    sql = f"select {KEY_SQL[group]} as k, {LABEL_SQL.get(group, 'null::text')} as label, o.currency as cur, {'u.name' if measure == 'units' else 'null::text'} as unit, {'sum(ol.line_total)' if lines else 'sum(o.total)'} as money, count(distinct o.id) as orders, {'sum(ol.quantity)' if lines else 'null::numeric'} as qty from orders o"
    if lines:
        sql += " join order_lines ol on ol.order_id = o.id and ol.version = o.version join products p on p.sku = ol.sku join units_of_measure u on u.code = ol.unit_code"
    if group == "account":
        sql += " join customers c on c.id = o.customer_id"
    where, params = ["o.status::text = any(%s)", f"{LOCAL_DATE} between %s::date and %s::date"], [list(snapshot.SOLD_STATUSES), span.start, span.end]
    for column, field in (("ol.sku", "sku"), ("p.category", "category"), ("o.customer_id", "account")):
        if flt.get(field):
            where.append(f"{column} = %s")
            params.append(flt[field])
    out: dict = {}
    for r in snapshot._query(db, f"{sql} where {' and '.join(where)} group by 1, 2, 3, 4", *params):
        tag, value = {"orders": (None, Decimal(r["orders"])), "units": (r["unit"], r["qty"] and Decimal(r["qty"])), "sales": (r["cur"], r["money"]), "average_order": (r["cur"], r["money"] / r["orders"])}[measure]
        name, old = out.get((r["k"], tag), (_label(group, r["k"], r["label"]) if group != "total" else "", 0))
        out[r["k"], tag] = (name, old + Decimal(value))
    return out


def _value(measure: str, value: Decimal, tag: str | None) -> str:
    if measure == "orders":
        return _plural(int(value), "order")
    return f"{_qty(value)} ({tag})" if measure == "units" else _money(value, tag)


def _change(later: Decimal, earlier: Decimal, measure: str, tag: str | None) -> str:
    diff = later - earlier
    if diff == 0:
        return "unchanged"
    shown = _value(measure, abs(diff), tag)
    percent = f" ({abs(_percent(diff, earlier))}%)" if earlier else ""
    return f"{'up' if diff > 0 else 'down'} {shown}{percent}"


def _sales_spans(ask: Ask, as_of: date) -> list[_Span] | str:
    spans = [_span(p, ask.start, ask.end, as_of) for p in (ask.period, ask.compare_to) if p is not None] or [_span(None, ask.start, ask.end, as_of)]
    for span in spans:
        if isinstance(span, str):
            return span
    spans.sort(key=lambda s: (s.start, s.end), reverse=True)
    if len(spans) == 2 and (spans[0].start, spans[0].end) == (spans[1].start, spans[1].end):
        return spans[:1]
    return spans


def _truncate(spans: list[_Span]) -> list[_Span]:
    later, earlier = spans
    if later.end >= later.natural_end:
        return spans
    days = (later.end - later.start).days + 1
    result = []
    for span, end in ((later, later.end), (earlier, min(earlier.start + timedelta(days=days - 1), earlier.natural_end))):
        if end >= span.natural_end:
            result.append(span)
            continue
        where = f"of {calendar.month_name[span.start.month]} {span.start.year}" if span.start.day == 1 and span.natural_end == _month_end(span.start) else f"({_range(span.start, end)})"
        result.append(_Span(span.start, end, span.natural_end, f"In the first {_plural((end - span.start).days + 1, 'day')} {where}", None, span.whole_year))
    return result


def _sales_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    measure, group = ask.measure or "sales", ask.group_by or "total"
    flt, scope = {}, []
    for field, value, finder, key in (("sku", ask.sku, find_product, "sku"), ("account", ask.account, find_account, "id"), ("category", ask.category, _find_category, "id")):
        if value and value.strip():
            hit, problem = finder(db, value)
            if hit is None:
                return _reply(problem)
            flt[field] = hit[key]
            scope.append(hit["label"])
    spans = _sales_spans(ask, as_of)
    if isinstance(spans, str):
        return _reply(spans)
    if len(spans) == 2:
        spans = _truncate(spans)
        group = group if group in GROUP_NOUNS else "total"
    results = [_figures(db, flt, s, measure, group) for s in spans]
    mixed = measure == "units" and group != "product" and any(len({tag for _, tag in r}) > 1 for r in results)
    if mixed:
        group = "product"
        results = [_figures(db, flt, s, measure, group) for s in spans]
    suffix = f" for {' and '.join(scope)}" if scope else ""
    records = snapshot._records_by_month(db, as_of)
    notes = [f"Note: the figure for {s.words[0].lower() + s.words[1:]} may be partial, because {why}." for s in spans if (why := snapshot._partial_reason(snapshot._Period("", "", s.start, s.end, s.whole_year), records))]
    links, follow = ["/reports"], ["Which products sold the most this month?", "Compare this month with last month"]
    ranking = group in GROUP_NOUNS
    cap = _limit(ask.limit, DEFAULT_DATE_LIMIT if group in DATE_GROUPS else DEFAULT_RANK_LIMIT)
    sign = 1 if ask.order == "lowest" else -1
    keys = sorted({k for r in results for k in r}, key=lambda k: (str(k[1]), sign * results[0].get(k, ("", 0))[1], k[0]) if ranking else (k[0], str(k[1])))
    currencies = {tag for _, tag in keys if tag}
    multi = [f"These are in {len(currencies)} currencies, so each currency is listed on its own, never added together."] if len(currencies) > 1 and measure in ("sales", "average_order") else []
    if mixed:
        multi = ["These products are sold in different units, so they are listed one by one and never added together."]
    if len(spans) == 2:
        w1, w2 = spans[0].words, spans[1].words[0].lower() + spans[1].words[1:]
        label = lambda k: next(r[k][0] for r in results if k in r)
        value = lambda r, k: r[k][1] if k in r else Decimal(0)
        if not keys:
            return _reply(f"{w1}, we had no {MEASURE_NAMES[measure]}{suffix}, and {w2} had none either.", notes, links, follow)
        if len(keys) == 1:
            tag = keys[0][1]
            return _reply(f"{w1}, {_lead(measure)} {_value(measure, value(results[0], keys[0]), tag)}{suffix}, {_change(value(results[0], keys[0]), value(results[1], keys[0]), measure, tag)} compared with {_value(measure, value(results[1], keys[0]), tag)} {w2}.", notes, links, follow)
        lines = [f"{label(k) or 'Total'}: {_value(measure, value(results[0], k), k[1])} against {_value(measure, value(results[1], k), k[1])} ({_change(value(results[0], k), value(results[1], k), measure, k[1])})" for k in keys]
        return _reply(f"Here is how {w1[0].lower() + w1[1:]} compares with {w2}{suffix}.", [*lines[:cap], *multi, *notes], links, follow)
    words, figs = spans[0].words, results[0]
    if not keys:
        return _reply(f"{words}, we had no {MEASURE_NAMES[measure]}{suffix}.", notes, links, follow)
    if group == "total" and not mixed:
        return _reply(f"{words}, {_lead(measure)} {' and '.join(_value(measure, figs[k][1], k[1]) for k in keys)}{suffix}.", notes, links, follow)
    rows = [f"{figs[k][0]}: {_value(measure, figs[k][1], k[1])}" for k in keys]
    shown = rows[:cap]
    more = [f"And {len(rows) - cap} more."] if len(rows) > cap else []
    if mixed:
        head = f"{words}, these products are sold in different units, so I list them one by one instead of adding them{suffix}."
    elif ranking and cap == 1:
        return _reply(f"{words}, {figs[keys[0]][0]} had the {'lowest' if ask.order == 'lowest' else 'highest'} {MEASURE_NAMES[measure]}{suffix}: {_value(measure, figs[keys[0]][1], keys[0][1])}.", [*multi, *notes], links, follow)
    elif ranking:
        head = f"{words}, these are the {'lowest' if ask.order == 'lowest' else 'highest'} {GROUP_NOUNS[group]}s by {MEASURE_NAMES[measure]}{suffix}.".replace("categorys", "categories")
    else:
        head = f"{words}, here are the {MEASURE_NAMES[measure]} by {group}{suffix}."
    return _reply(head, [*shown, *more, *multi, *notes], links, follow, cap=len(shown) + len(more) + len(multi) + len(notes))


def _lead(measure: str) -> str:
    return {"sales": "we sold", "orders": "we had", "units": "we sold", "average_order": "the average order was"}[measure]


def _ranking_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    if ask.rank_by is None:
        return _reply("What should I rank the products by: stock, price, cost, margin, units sold or sales?")
    if ask.rank_by == "sales":
        return _sales_answer(db, Ask(about="sales", measure="sales", group_by="product", period="this_month", limit=ask.limit, order=ask.order), as_of)
    tiers, prices = _price_rows(db)
    first = tiers[0]
    sold = snapshot._sold_by_window(db, as_of, snapshot.SHORT_WINDOW_DAYS)
    rows = snapshot._query(db, "select p.sku, p.name, p.stock_qty, p.cost, u.name as unit from products p join units_of_measure u on u.code = p.unit_code where p.active order by p.sku")
    scored = []
    for r in rows:
        price = prices.get((first["id"], r["sku"]))
        value = {"stock": r["stock_qty"], "price": price, "cost": r["cost"], "units_sold": sold.get(r["sku"], Decimal(0)), "margin": None if price is None or r["cost"] is None else (price - r["cost"]) / price}[ask.rank_by]
        if value is not None:
            scored.append((Decimal(value), r))
    scored.sort(key=lambda item: (item[0] if ask.order == "lowest" else -item[0], item[1]["name"], item[1]["sku"]))
    show = {"stock": lambda v, r: f"{_qty(v)} ({r['unit']})", "units_sold": lambda v, r: f"{_qty(v)} ({r['unit']})", "margin": lambda v, r: f"{_percent(v, Decimal(1))}%"}.get(ask.rank_by, lambda v, r: _money(v, PRICE_CURRENCY))
    limit = _limit(ask.limit, DEFAULT_RANK_LIMIT)
    bullets = [f"{snapshot._clean(r['name'])}: {show(v, r)}" for v, r in scored[:limit]]
    if len(scored) < len(rows):
        bullets.append(f"{_plural(len(rows) - len(scored), 'product')} left out because no {RANK_PHRASES[ask.rank_by].split(' ')[0]} is recorded.")
    tier_note = f", using the {first['name']} tier price" if ask.rank_by in ("price", "margin") else ""
    word = "lowest" if ask.order == "lowest" else "highest"
    return _reply(f"These are the {_plural(min(limit, len(scored)), 'product')} with the {word} {RANK_PHRASES[ask.rank_by]}{tier_note}.", bullets, ["/inventory"], ["Which products sold the most this month?", "What is low on stock?"], cap=limit + 1)


def answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    handlers = {"product": _product_answer, "account": _account_answer, "sales": _sales_answer, "product_ranking": _ranking_answer}
    handler = handlers.get(ask.about)
    if handler is None:
        return _reply("That is not a product, Account, sales or product ranking question, so I cannot look it up here.")
    return handler(db, ask, as_of)
