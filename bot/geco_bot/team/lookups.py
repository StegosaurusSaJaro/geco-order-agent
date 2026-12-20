from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import calendar
import unicodedata
from typing import Literal

from pydantic import BaseModel

from geco_bot.db import Database
from geco_bot.offers import discounted_price, price_floor
from geco_bot.team import snapshot, store
from geco_bot.team.topics import LookupAnswer, _moment

TOPIC_NAMES = ("brief_today", "open_questions", "held_orders", "low_stock", "quiet_accounts", "supplier_orders", "offers", "events", "signups", "flagged_messages", "unknown_words", "answers_to_confirm", "account_list", "recent_orders", "what_i_can_do")
PeriodName = Literal["today", "yesterday", "this_week", "last_week", "week_before_last", "this_month", "last_month", "same_month_last_year", "this_year", "last_year", "last_7_days", "last_30_days", "last_90_days", "dates"]
DetailName = Literal["stock", "price", "cost_and_margin", "sales", "facts", "on_the_way", "tier", "last_order", "top_products", "follow_ups", "contact"]
PRICE_CURRENCY = "USD"
MAX_BULLETS, MAX_LIMIT, DEFAULT_RANK_LIMIT, DEFAULT_DATE_LIMIT = 8, 10, 5, 14
MAX_MATCHES_NAMED, MIN_PARTIAL_CHARS, MAX_FOLLOW_UPS, MAX_FOLLOW_UP_CHARS, QUOTE_CHARS = 4, 3, 3, 60, 120
PERCENT, CENT = Decimal(100), Decimal("0.01")
FACT_LABELS = {"halal": "Halal", "gluten_free": "Gluten free", "contains_nuts": "Contains nuts"}
MEASURES = {"sales": ("sales", "we sold"), "orders": ("orders", "we had"), "units": ("units sold", "we sold"), "average_order": ("average order", "the average order was")}
GROUP_NOUNS = {"product": "products", "category": "categories", "account": "Accounts"}
GROUP_SINGULAR = {"product": "product", "category": "category", "account": "Account"}
RANK_NAMES = {"stock": "stock", "price": "price", "cost": "cost", "margin": "margin", "units_sold": "units sold in the last 30 days"}
NORMALISE = lambda text: " ".join("".join(c if c.isalnum() else " " for c in "".join(m for m in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(m)).casefold()).split())
DATE_QUESTION = "I could not read those dates. Which days do you mean? For example, 3 to 10 November 2026."
LOCAL_DATE = snapshot.LOCAL_DATE_SQL
SOLD = "o.status::text = any(%s)"
SOLD_PARAM = list(snapshot.SOLD_STATUSES)
KEY_SQL = {"total": "1", "day": LOCAL_DATE, "week": f"date_trunc('week', {LOCAL_DATE})::date", "month": f"date_trunc('month', {LOCAL_DATE})::date", "product": "p.sku", "category": "p.category", "account": "c.id::text"}
LABEL_SQL = {"product": "p.name", "category": "p.category", "account": "c.name"}
PRODUCTS_SQL = "select p.sku, p.name, p.category, p.active, p.stock_qty, p.min_stock, p.cost, p.aliases, u.name as unit from products p join units_of_measure u on u.code = p.unit_code"
OFFERS_SQL = f"select discount_pct, min_completed_orders, (starts_at at time zone '{store.MANILA_TZ}')::date as s, ((ends_at - interval '1 microsecond') at time zone '{store.MANILA_TZ}')::date as e from offers where sku = %s and active and starts_at <= %s and ends_at > %s order by id"
ON_THE_WAY_SQL = "select coalesce(sum(coalesce(sol.approved_packs, 0) * sol.pack_size), 0) as qty from supplier_order_lines sol join supplier_orders so on so.id = sol.supplier_order_id where so.status = 'sent' and sol.sku = %s"


class Ask(BaseModel):
    about: Literal["topic", "product", "account", "sales", "product_ranking"]
    topic: Literal[TOPIC_NAMES] | None = None
    sku: str | None = None
    account: str | None = None
    category: str | None = None
    details: list[DetailName] = []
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
class _Span:
    start: date
    end: date
    natural_end: date
    words: str
    whole_year: bool


def _date(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _range(start: date, end: date) -> str:
    if start == end:
        return _date(start)
    same_year = start.year == end.year
    head = str(start.day) if same_year and start.month == end.month else f"{start.day} {calendar.month_name[start.month]}" if same_year else _date(start)
    return f"{head} to {_date(end)}"


def _money(value: Decimal, currency: str) -> str:
    return f"{value.quantize(CENT, ROUND_HALF_UP):,.2f} {currency}"


def _qty(value) -> str:
    return snapshot.normalize_number(str(value))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _percent(part: Decimal, whole: Decimal) -> int:
    return int(abs(part / whole * PERCENT).quantize(Decimal(1), rounding=ROUND_HALF_UP)) * (1 if part >= 0 else -1)


def _quote(text: str) -> str:
    clean = snapshot.sanitize_prompt_name(text)
    return f'"{clean[:QUOTE_CHARS]}{"..." if len(clean) > QUOTE_CHARS else ""}"'


def _reply(sentence: str, bullets=(), links=(), follow_ups=(), cap: int = MAX_BULLETS) -> LookupAnswer:
    lines = [f"- {b}" for b in bullets]
    if len(lines) > cap:
        lines = [*lines[:cap], f"- And {len(lines) - cap} more."]
    text = "\n".join([sentence[:-1] if sentence.endswith("..") else sentence, *lines])
    return LookupAnswer(text, list(links), [q for q in follow_ups if len(q) <= MAX_FOLLOW_UP_CHARS][:MAX_FOLLOW_UPS])


def _month_end(day: date) -> date:
    return snapshot._month_start(day.year, day.month + 1) - timedelta(days=1)


def _named(period: str, a: date) -> tuple[date, date, str] | None:
    one, monday, month = timedelta(days=1), a - timedelta(days=a.weekday()), a.replace(day=1)
    last_month, year_ago = snapshot._month_start(a.year, a.month - 1), snapshot._month_start(a.year - 1, a.month)
    spans = {
        "today": (a, a, "today"), "yesterday": (a - one, a - one, "yesterday"),
        "this_week": (monday, monday + 6 * one, "this week"), "last_week": (monday - 7 * one, monday - one, "last week"),
        "week_before_last": (monday - 14 * one, monday - 8 * one, "the week before last"),
        "this_month": (month, _month_end(month), "this month"), "last_month": (last_month, month - one, "last month"),
        "same_month_last_year": (year_ago, _month_end(year_ago), "the same month last year"),
        "this_year": (date(a.year, 1, 1), date(a.year, 12, 31), "this year"), "last_year": (date(a.year - 1, 1, 1), date(a.year - 1, 12, 31), "last year"),
        "last_7_days": (a - 6 * one, a, "the last 7 days"), "last_30_days": (a - 29 * one, a, "the last 30 days"), "last_90_days": (a - 89 * one, a, "the last 90 days"),
    }
    return spans.get(period)


def _phrase(start: date, end: date, label: str | None = None, unfinished: bool = False) -> str:
    text = f"On {_date(start)}" if start == end else f"In {calendar.month_name[start.month]} {start.year}" if start.day == 1 and end == _month_end(start) else f"From {_range(start, end)}"
    return f"{text} ({label}{' so far' if unfinished else ''})" if label else text


def _span(period: str | None, start: str | None, end: str | None, as_of: date) -> _Span | str:
    if period is None and not (start or "").strip() and not (end or "").strip():
        period = "this_month"
    named = _named(period, as_of) if period else None
    if named is not None:
        first, natural, label = named
        if first > as_of:
            return "That period has not started yet. Which days do you mean?"
        last = min(natural, as_of)
        return _Span(first, last, natural, _phrase(first, last, label, last < natural), period in ("this_year", "last_year"))
    try:
        first = date.fromisoformat(start.strip())
        last = date.fromisoformat(end.strip()) if (end or "").strip() else as_of
    except (ValueError, AttributeError):
        return DATE_QUESTION
    if first > last:
        return "The start date is after the end date. Which days do you mean?"
    if first > as_of:
        return "Those days have not happened yet. Which days do you mean?"
    cut = f" (stopping at today, {_date(as_of)}, because later days have not happened yet)" if last > as_of else ""
    return _Span(first, min(last, as_of), last, _phrase(first, min(last, as_of)) + cut, False)


def resolve_period(period: str | None, start: str | None, end: str | None, as_of: date) -> tuple[date | None, date | None, str]:
    span = _span(period, start, end, as_of)
    return (None, None, span) if isinstance(span, str) else (span.start, span.end, span.words)


def _find(text: str | None, entries: list[dict], noun: str, plural: str, source: str) -> tuple[dict | None, str | None]:
    wanted = NORMALISE(text)
    if not wanted:
        return None, f"Which {noun} do you mean?"
    for test in (lambda t: t == wanted, lambda t: len(wanted) >= MIN_PARTIAL_CHARS and wanted in t):
        hits = [e for e in entries if any(test(NORMALISE(t)) for t in e["terms"])]
        if len(hits) == 1:
            return hits[0], None
        if hits:
            shown = hits[:MAX_MATCHES_NAMED]
            same = len({h["label"] for h in shown}) < len(shown)
            more = f", and {len(hits) - MAX_MATCHES_NAMED} more" if len(hits) > MAX_MATCHES_NAMED else ""
            return None, f"Several {plural} match {_quote(text)}. Which one do you mean: {', '.join(f'{h['label']} ({h['sku']})' if same else h['label'] for h in shown)}{more}?"
    return None, f"{_quote(text)} is not in {source}."


def find_product(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    rows = snapshot._query(db, f"{PRODUCTS_SQL} order by p.sku")
    return _find(text, [{**r, "id": r["sku"], "label": snapshot._clean(r["name"]), "terms": [r["sku"], r["name"], *r["aliases"]]} for r in rows], "product", "products", "our product list")


def find_account(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    rows = snapshot._query(db, "select c.id::text as id, c.name, c.tier_id, t.name as tier, (c.follow_ups_stopped_at is not null) as paused from customers c join tiers t on t.id = c.tier_id order by c.name, c.id")
    return _find(text, [{**r, "label": snapshot._clean(r["name"]), "terms": [r["name"]]} for r in rows], "Account", "Accounts", "our Accounts")


def _find_category(db: Database, text: str | None) -> tuple[dict | None, str | None]:
    names = [r["category"] for r in snapshot._query(db, "select distinct category from products order by 1")]
    return _find(text, [{"id": n, "label": f"the {n.replace('_', ' ')} category", "terms": [n]} for n in names], "category", "categories", "our product categories")


def _product_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    product, problem = find_product(db, ask.sku)
    if product is None:
        return _reply(problem)
    tiers, prices = snapshot._query(db, "select id, name from tiers order by id"), store.load_tier_prices(db)
    price_label = "Price"
    if (ask.account or "").strip():
        account, problem = find_account(db, ask.account)
        if account is None:
            return _reply(problem)
        tiers, price_label = [t for t in tiers if t["id"] == account["tier_id"]], f"Price for {account['label']}"
    sku, name, unit, cost, now = product["sku"], product["label"], product["unit"], product["cost"], _moment(as_of)
    priced = [t for t in tiers if (t["id"], sku) in prices]
    pairs = [("Status", f"{name} is inactive")] if not product["active"] else []
    for detail in dict.fromkeys(ask.details) or ("stock", "price", "sales"):
        if detail == "stock":
            pairs.append(("Stock", f"{_qty(product['stock_qty'])} x {unit} in stock, minimum {_qty(product['min_stock'])}"))
        elif detail == "price":
            pairs.append((price_label, ", ".join(f"{t['name']} {_money(prices[t['id'], sku], PRICE_CURRENCY) if t in priced else 'not recorded'}" for t in tiers)))
            for offer in snapshot._query(db, OFFERS_SQL, sku, now, now):
                deal = [f"{t['name']} {_money(d, PRICE_CURRENCY)}" for t in priced if cost is not None and (d := discounted_price(prices[t['id'], sku], offer['discount_pct'])) >= price_floor(cost)]
                need = f", for Accounts with at least {offer['min_completed_orders']} completed orders" if offer["min_completed_orders"] else ""
                if deal:
                    pairs.append(("Offer", f"{_qty(offer['discount_pct'])}% off, {_range(offer['s'], offer['e'])}{need}: {', '.join(deal)}"))
        elif detail == "cost_and_margin":
            pairs.append(("Cost", "not recorded, so the margin is not known" if cost is None else _money(cost, PRICE_CURRENCY)))
            if cost is not None and priced:
                pairs.append(("Margin", ", ".join(f"{t['name']} " + (f"{_percent(p - cost, p)}%" if p > 0 else "not known") for t in priced for p in [prices[t["id"], sku]])))
        elif detail == "sales":
            pairs.append(("Units sold", ", ".join(f"{_units_sold(db, sku, as_of, days, unit)} in the last {days} days" for days in (snapshot.SHORT_WINDOW_DAYS, snapshot.LONG_WINDOW_DAYS))))
        elif detail == "on_the_way":
            way = snapshot._query(db, ON_THE_WAY_SQL, sku)[0]["qty"]
            pairs.append(("On the way", f"{_qty(way)} x {unit}" if way else "nothing ordered from suppliers"))
        elif detail == "facts":
            facts = {r["fact"]: r["value"] for r in snapshot._query(db, "select fact, value from product_facts where sku = %s", sku)}
            pairs += [(label, "not known" if facts.get(fact, "unknown") == "unknown" else facts[fact]) for fact, label in FACT_LABELS.items()]
    follow = [f"How many {name} did we sell last month?", f"What is the margin on {name}?"]
    if len(pairs) == 1:
        return _reply(f"{pairs[0][0]} for {name}: {pairs[0][1]}.", links=["/inventory"], follow_ups=follow)
    return _reply(f"Here is what we have for {name}.", [f"{k}: {v}" for k, v in pairs], ["/inventory"], follow)


def _units_sold(db: Database, sku: str, as_of: date, days: int, unit: str) -> str:
    sold = _figures(db, {"sku": sku}, _span(f"last_{days}_days", None, None, as_of), "units", "product")
    return " and ".join(f"{_qty(q)} x {u}" for (_, u), (_, q) in sorted(sold.items(), key=lambda item: item[0][1])) or f"0 x {unit}"


def _account_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    account, problem = find_account(db, ask.account)
    if account is None:
        return _reply(problem)
    name, window = account["label"], f"o.customer_id = %s and {SOLD} and {LOCAL_DATE} > (%s::date - %s) and {LOCAL_DATE} <= %s::date"
    args = (account["id"], SOLD_PARAM, as_of, snapshot.LONG_WINDOW_DAYS, as_of)
    last = snapshot._query(db, f"select {LOCAL_DATE} as d, o.currency, o.total, (select count(*) from order_lines ol where ol.order_id = o.id and ol.version = o.version) as items from orders o where o.customer_id = %s and {SOLD} and {LOCAL_DATE} <= %s::date order by coalesce(o.confirmed_at, o.created_at) desc, o.id desc limit 1", account["id"], SOLD_PARAM, as_of)
    totals = snapshot._query(db, f"select o.currency, sum(o.total) as total, count(*) as orders from orders o where {window} group by o.currency order by o.currency", *args)
    top = [f"{snapshot._clean(r['name'])}: {_qty(r['qty'])} x {r['unit']} in the last 90 days" for r in snapshot._query(db, f"select p.name, u.name as unit, sum(ol.quantity) as qty from order_lines ol join orders o on o.id = ol.order_id and ol.version = o.version join products p on p.sku = ol.sku join units_of_measure u on u.code = ol.unit_code where {window} group by p.sku, p.name, u.name order by qty desc, p.sku limit {snapshot.TOP_PRODUCT_COUNT}", *args)]
    total_text = " and ".join(_money(r["total"], r["currency"]) for r in totals) + f" in {_plural(sum(r['orders'] for r in totals), 'order')}" if totals else "no orders"
    follow, links = [f"What does {name} usually buy?", f"How much did {name} order last month?"], ["/orders"]
    if not ask.details and not last:
        return _reply(f"{name} has no orders on record.", [f"Tier: {account['tier']}"], links, follow)
    if not ask.details:
        order = last[0]
        return _reply(f"{name} last ordered on {_date(order['d'])} ({_money(order['total'], order['currency'])}), and has {total_text} over the last 90 days.", top, links, follow)
    order = last[0] if last else None
    last_text = f"{_date(order['d'])} for {_money(order['total'], order['currency'])}, {_plural(order['items'], 'item')}" if order else "no order on record"
    pairs = []
    for detail in dict.fromkeys(ask.details):
        pairs += {
            "tier": [("Tier", account["tier"])], "last_order": [("Last order", last_text), ("Last 90 days", total_text)],
            "follow_ups": [("Follow-ups", "paused" if account["paused"] else "on")], "contact": [("Contact", "see this Account's page for contact details")],
        }.get(detail, [])
    wants_top = "top_products" in ask.details
    if len(pairs) == 1 and not wants_top:
        return _reply(f"{pairs[0][0]} for {name}: {pairs[0][1]}.", links=links, follow_ups=follow)
    return _reply(f"Here is what we have for {name}.", [f"{k}: {v}" for k, v in pairs] + (top if wants_top else []), links, follow)


DAY_LABELS = {"day": _date, "week": lambda d: _range(d, d + timedelta(days=6)), "month": lambda d: f"{calendar.month_name[d.month]} {d.year}"}


def _figures(db: Database, flt: dict, span: _Span, measure: str, group: str) -> dict:
    lines = bool(flt.get("sku") or flt.get("category")) or group in ("product", "category") or measure == "units"
    sql = f"select {KEY_SQL[group]} as k, {LABEL_SQL.get(group, 'null::text')} as label, o.currency as cur, {'u.name' if measure == 'units' else 'null::text'} as unit, {'sum(ol.line_total)' if lines else 'sum(o.total)'} as money, count(distinct o.id) as orders, {'sum(ol.quantity)' if lines else 'null::numeric'} as qty from orders o"
    if lines:
        sql += " join order_lines ol on ol.order_id = o.id and ol.version = o.version join products p on p.sku = ol.sku join units_of_measure u on u.code = ol.unit_code"
    if group == "account":
        sql += " join customers c on c.id = o.customer_id"
    where, params = [SOLD, f"{LOCAL_DATE} between %s::date and %s::date"], [SOLD_PARAM, span.start, span.end]
    for column, field in (("ol.sku", "sku"), ("p.category", "category"), ("o.customer_id", "account")):
        if flt.get(field):
            where.append(f"{column} = %s")
            params.append(flt[field])
    out: dict = {}
    for r in snapshot._query(db, f"{sql} where {' and '.join(where)} group by 1, 2, 3, 4", *params):
        tag, value = {"orders": (None, r["orders"]), "units": (r["unit"], r["qty"]), "sales": (r["cur"], r["money"]), "average_order": (r["cur"], r["money"] / r["orders"])}[measure]
        label = DAY_LABELS[group](r["k"]) if group in DAY_LABELS else snapshot._clean(r["label"]).replace("_", " ") if group != "total" else ""
        out[r["k"], tag] = (label, out.get((r["k"], tag), (label, 0))[1] + Decimal(value))
    return out


def _value(measure: str, value: Decimal, tag: str | None) -> str:
    if measure == "orders":
        return _plural(int(value), "order")
    return f"{_qty(value)} x {tag}" if measure == "units" else _money(value, tag)


def _change(later: Decimal, earlier: Decimal, measure: str, tag: str | None) -> str:
    diff = later - earlier
    percent = f" ({abs(_percent(diff, earlier))}%)" if earlier else ""
    return "unchanged" if diff == 0 else f"{'up' if diff > 0 else 'down'} {_value(measure, abs(diff), tag)}{percent}"


def _sales_spans(ask: Ask, as_of: date) -> list[_Span] | str:
    spans = [_span(p, ask.start, ask.end, as_of) for p in (ask.period, ask.compare_to)[:1 + bool(ask.compare_to)]]
    problem = next((s for s in spans if isinstance(s, str)), None)
    if problem:
        return problem
    spans.sort(key=lambda s: (s.start, s.end), reverse=True)
    return spans[:1] if len(spans) == 2 and (spans[0].start, spans[0].end) == (spans[1].start, spans[1].end) else spans


def _truncate(spans: list[_Span]) -> list[_Span]:
    later, earlier = spans
    if later.end >= later.natural_end:
        return spans
    cut = [(later, later.end), (earlier, min(earlier.start + (later.end - later.start), earlier.natural_end))]
    return [replace(s, end=end, words=f"In the first {_plural((end - s.start).days + 1, 'day')} " + (f"of {calendar.month_name[s.start.month]} {s.start.year}" if s.start.day == 1 and s.natural_end == _month_end(s.start) else f"({_range(s.start, end)})")) for s, end in cut]


def _sales_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    measure, group = ask.measure or "sales", ask.group_by or "total"
    flt, scope = {}, []
    for field, value, finder, key in (("sku", ask.sku, find_product, "sku"), ("account", ask.account, find_account, "id"), ("category", ask.category, _find_category, "id")):
        if (value or "").strip():
            hit, problem = finder(db, value)
            if hit is None:
                return _reply(problem)
            flt[field] = hit[key]
            scope.append(hit["label"])
    spans = _sales_spans(ask, as_of)
    if isinstance(spans, str):
        return _reply(spans)
    compare = len(spans) == 2
    if compare:
        spans, group = _truncate(spans), group if group in GROUP_NOUNS else "total"
    run = lambda g: [_figures(db, flt, s, measure, g) for s in spans]
    results = run(group)
    mixed = measure == "units" and group != "product" and any(len({tag for _, tag in r}) > 1 for r in results)
    if mixed:
        group, results = "product", run("product")
    records, suffix, lowest = snapshot._records_by_month(db, as_of), f" for {' and '.join(scope)}" if scope else "", ask.order == "lowest"
    notes = [f"Note: the total for {_range(s.start, s.end)} may be partial: {why}." for s in spans if (why := snapshot._partial_reason(snapshot._Period("", "", s.start, s.end, s.whole_year), records))]
    ranking = group in GROUP_NOUNS
    cap = max(1, min(MAX_LIMIT, ask.limit if ask.limit is not None else DEFAULT_RANK_LIMIT if ranking else DEFAULT_DATE_LIMIT))
    keys = sorted({k for r in results for k in r}, key=lambda k: ("" if measure == "units" else str(k[1]), (1 if lowest else -1) * results[0].get(k, ("", 0))[1], k[0]) if ranking else (k[0], str(k[1])))
    split = ranking and measure in ("sales", "average_order") and len({k[1] for k in keys}) > 1
    show = lambda i, k: _value(measure, results[i][k][1] if k in results[i] else Decimal(0), k[1])
    ctx = (["/reports"], ["Which products sold the most this month?", "Compare this month with last month"])
    first, other = spans[0].words, spans[-1].words
    if not keys:
        return _reply(f"{first}, we had no {MEASURES[measure][0]}{suffix}." + (f" {other}, we had none either." if compare else ""), notes, *ctx)
    if compare:
        change = lambda k: _change(results[0][k][1] if k in results[0] else Decimal(0), results[1][k][1] if k in results[1] else Decimal(0), measure, k[1])
        if len(keys) == 1:
            return _reply(f"{first}, {MEASURES[measure][1]} {show(0, keys[0])}{suffix}, {change(keys[0])} compared with {show(1, keys[0])} {other[0].lower() + other[1:]}.", notes, *ctx)
        rows = [f"{(results[0].get(k) or results[1][k])[0] or 'Total'}: {show(0, k)} against {show(1, k)}, {change(k)}" for k in keys]
        head = f"Here is the comparison{suffix}: {first.split(' ', 1)[1]} against {other.split(' ', 1)[1]}."
    else:
        rows = [f"{results[0][k][0]}: {show(0, k)}" for k in keys]
        word = "lowest" if lowest else "highest"
        if group == "total" and not mixed:
            return _reply(f"{first}, {MEASURES[measure][1]} {' and '.join(show(0, k) for k in keys)}{suffix}.", notes, *ctx)
        if ranking and not mixed and ask.limit == 1 and len({k[1] for k in keys}) == 1:
            tied = [row for k, row in zip(keys, rows) if results[0][k][1] == results[0][keys[0]][1]]
            if len(tied) == 1:
                return _reply(f"{first}, the {GROUP_SINGULAR[group]} with the {word} {MEASURES[measure][0]}{suffix} was {tied[0]}.", notes, *ctx)
            more = [f"And {len(tied) - MAX_LIMIT} more."] if len(tied) > MAX_LIMIT else []
            bullets = tied[:MAX_LIMIT] + more + notes
            return _reply(f"{first}, these are tied for the {word} {MEASURES[measure][0]}{suffix}.", bullets, *ctx, cap=len(bullets))
        if mixed:
            head = f"{first}, these products are sold in different units, so I list them one by one instead of adding them{suffix}."
        elif ranking:
            head = f"{first}, these are the {word} {GROUP_NOUNS[group]} by {MEASURES[measure][0]}{', ranked within each currency' if split else ''}{suffix}."
        else:
            head = f"{first}, here are the {MEASURES[measure][0]} by {group}{suffix}."
    groups = [[row for k, row in zip(keys, rows) if not split or k[1] == tag] for tag in (dict.fromkeys(k[1] for k in keys) if split else [None])]
    show_more = ask.limit != cap or len({k[1] for k in keys}) > 1
    bullets = [line for group in groups for line in [*group[:cap], *([f"And {len(group) - cap} more."] if show_more and len(group) > cap else [])]] + notes
    return _reply(head, bullets, *ctx, cap=len(bullets))


def _ranking_answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    if ask.rank_by is None:
        return _reply("What should I rank the products by: stock, price, cost, margin, units sold or sales?")
    if ask.rank_by == "sales":
        return _sales_answer(db, Ask(about="sales", group_by="product", period="this_month", limit=ask.limit, order=ask.order), as_of)
    tiers, prices = snapshot._query(db, "select id, name from tiers order by id"), store.load_tier_prices(db)
    sold = _figures(db, {}, _span("last_30_days", None, None, as_of), "units", "product")
    rows = snapshot._query(db, f"{PRODUCTS_SQL} where p.active order by p.sku")
    scored = []
    for r in rows:
        price = prices.get((tiers[0]["id"], r["sku"]))
        if ask.rank_by == "units_sold":
            options = [(q, u) for (k, u), (_, q) in sold.items() if k == r["sku"]] or [(0, r["unit"])]
        else:
            options = [({"stock": r["stock_qty"], "price": price, "cost": r["cost"], "margin": (price - r["cost"]) / price if price and price > 0 and r["cost"] is not None else None}[ask.rank_by], r["unit"])]
        scored += [(Decimal(v), r, u) for v, u in options if v is not None]
    scored.sort(key=lambda item: ((item[0] if ask.order == "lowest" else -item[0]), item[1]["name"], item[1]["sku"], item[2]))
    show = {"stock": lambda v, u: f"{_qty(v)} x {u}", "units_sold": lambda v, u: f"{_qty(v)} x {u}", "margin": lambda v, u: f"{_percent(v, Decimal(1))}%"}.get(ask.rank_by, lambda v, u: _money(v, PRICE_CURRENCY))
    limit = max(1, min(MAX_LIMIT, ask.limit if ask.limit is not None else DEFAULT_RANK_LIMIT))
    shown = [item for item in scored if item[0] == scored[0][0]] if limit == 1 and scored else scored[:limit]
    left_note = [f"{_plural(left, 'product')} left out because no {ask.rank_by.split('_')[0]} is recorded."] if (left := len(rows) - len({r["sku"] for _, r, _ in scored})) else []
    word = "lowest" if ask.order == "lowest" else "highest"
    tier = f", using the {tiers[0]['name']} tier price" if ask.rank_by in ("price", "margin") else ""
    ctx = (["/inventory"], ["Which products sold the most this month?", "What is low on stock?"])
    if len(shown) == 1:
        v, r, u = shown[0]
        return _reply(f"The product with the {word} {RANK_NAMES[ask.rank_by]}{tier + ',' if tier else ''} is {snapshot._clean(r['name'])}: {show(v, u)}.", left_note, *ctx, cap=len(left_note) + 1)
    tied_rows = [f"{snapshot._clean(r['name'])}: {show(v, u)}" for v, r, u in shown]
    more = [f"And {len(tied_rows) - MAX_LIMIT} more."] if len(tied_rows) > MAX_LIMIT else []
    bullets = tied_rows[:MAX_LIMIT] + more + left_note
    head = f"These are the {_plural(len({r['sku'] for _, r, _ in shown}), 'product')} with the {word} {RANK_NAMES[ask.rank_by]}{tier}."
    return _reply(head, bullets, *ctx, cap=len(bullets))


def answer(db: Database, ask: Ask, as_of: date) -> LookupAnswer:
    handler = {"product": _product_answer, "account": _account_answer, "sales": _sales_answer, "product_ranking": _ranking_answer}.get(ask.about)
    return handler(db, ask, as_of) if handler else _reply("That is not a product, Account, sales or product ranking question, so I cannot look it up here.")
