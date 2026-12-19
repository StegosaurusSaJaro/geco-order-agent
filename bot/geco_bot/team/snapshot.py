from dataclasses import dataclass
import calendar
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
import re

from geco_bot.db import Database
from geco_bot.team import calc, store
from geco_bot.team.agents import sanitize_prompt_name

MAX_SNAPSHOT_CHARS = 40000
RECENT_ORDER_COUNT = 20
TOP_PRODUCT_COUNT = 5
MAX_NAME_CHARS = 120
SHORT_WINDOW_DAYS = 30
LONG_WINDOW_DAYS = 90
CLOSED_SUPPLIER_STATUSES = ("rejected", "received")
SOLD_STATUSES = ("confirmed", "fulfilled")
MONTHS_PER_YEAR = 12
PERCENT = Decimal(100)
NUMBER_PATTERN = re.compile(r"\d+(?:\.\d+)?")
LOCAL_DATE_SQL = f"(coalesce(o.confirmed_at, o.created_at) at time zone '{store.MANILA_TZ}')::date"
EVENT_LOOKAHEAD_DAYS = 30
MAX_TODAY_NAMES = 5


@dataclass(frozen=True)
class Snapshot:
    text: str
    numbers: frozenset[str]
    skus: frozenset[str]
    product_names: frozenset[str]
    account_names: frozenset[str]


def normalize_number(raw: str) -> str:
    value = Decimal(raw)
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def extract_numbers(text: str) -> frozenset[str]:
    return frozenset(normalize_number(match) for match in NUMBER_PATTERN.findall(text))


def _clean(value: str | None) -> str:
    return sanitize_prompt_name(value)[:MAX_NAME_CHARS].strip()


def _fmt(value) -> str:
    if value is None:
        return "not recorded"
    if isinstance(value, Decimal):
        return normalize_number(str(value))
    return str(value)


def _query(db: Database, sql: str, *params) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def _sold_by_window(db: Database, as_of: date, days: int) -> dict[str, Decimal]:
    rows = _query(
        db,
        "select ol.sku, sum(ol.quantity) as qty"
        " from order_lines ol"
        " join orders o on o.id = ol.order_id and ol.version = o.version"
        f" where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} > (%s::date - %s)"
        f" and {LOCAL_DATE_SQL} <= %s::date"
        " group by ol.sku",
        as_of,
        days,
        as_of,
    )
    return {row["sku"]: Decimal(row["qty"]) for row in rows}


def _month_start(year: int, month: int) -> date:
    year, month_index = divmod(year * MONTHS_PER_YEAR + month - 1, MONTHS_PER_YEAR)
    return date(year, month_index + 1, 1)


def _month_label(start: date) -> str:
    return f"{calendar.month_name[start.month]} {start.year}"


def _sold_in_month(db: Database, start: date) -> dict[str, Decimal]:
    rows = _query(
        db,
        "select ol.sku, sum(ol.quantity) as qty"
        " from order_lines ol"
        " join orders o on o.id = ol.order_id and ol.version = o.version"
        f" where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} >= %s::date"
        f" and {LOCAL_DATE_SQL} < (%s::date + interval '1 month')::date"
        " group by ol.sku",
        start,
        start,
    )
    return {row["sku"]: Decimal(row["qty"]) for row in rows}


def _change_text(last_year: Decimal, last_month: Decimal) -> str:
    if last_month == 0:
        return "change n/a"
    percent = ((last_year - last_month) / last_month * PERCENT).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return f"change {'-' if percent < 0 else '+'}{abs(percent)}%"


def _product_lines(db: Database, as_of: date) -> tuple[list[str], set[str], set[str]]:
    stock = {p.sku: p for p in store.load_products(db, as_of)}
    rows = _query(db, "select p.sku, p.name, u.name as unit, p.active, p.stock_qty, p.min_stock, p.cost from products p join units_of_measure u on u.code = p.unit_code order by p.sku")
    tiers = _query(db, "select id, name from tiers order by id")
    prices = store.load_tier_prices(db)
    sold_short = _sold_by_window(db, as_of, SHORT_WINDOW_DAYS)
    sold_long = _sold_by_window(db, as_of, LONG_WINDOW_DAYS)
    year_ago_start = _month_start(as_of.year - 1, as_of.month)
    last_month_start = _month_start(as_of.year, as_of.month - 1)
    sold_year_ago = _sold_in_month(db, year_ago_start)
    sold_last_month = _sold_in_month(db, last_month_start)
    way = {
        row["sku"]: Decimal(row["qty"])
        for row in _query(
            db,
            "select sol.sku, sum(coalesce(sol.approved_packs, 0) * sol.pack_size) as qty"
            " from supplier_order_lines sol join supplier_orders so on so.id = sol.supplier_order_id"
            " where so.status = 'sent' group by sol.sku",
        )
    }
    lines, skus, names = [], set(), set()
    for row in rows:
        raw_sku = row["sku"]
        sku = _clean(raw_sku)
        name = _clean(row["name"])
        loaded = stock.get(raw_sku)
        fields = [
            f"SKU {sku}",
            name,
            f"unit {_clean(row['unit'])}",
            f"stock {_fmt(loaded.stock_qty if loaded else row['stock_qty'])}",
            f"minimum stock {_fmt(loaded.min_stock if loaded else row['min_stock'])}",
            f"cost {_fmt(loaded.cost if loaded else row['cost'])}",
        ]
        for tier in tiers:
            fields.append(f"{_clean(tier['name'])} price {_fmt(prices.get((tier['id'], raw_sku)))}")
        fields.append(f"sold 30 days {_fmt(sold_short.get(raw_sku, Decimal(0)))}")
        fields.append(f"sold 90 days {_fmt(sold_long.get(raw_sku, Decimal(0)))}")
        year_ago_qty = sold_year_ago.get(raw_sku, Decimal(0))
        last_month_qty = sold_last_month.get(raw_sku, Decimal(0))
        fields.append(f"sold {_month_label(year_ago_start)} {_fmt(year_ago_qty)}")
        fields.append(f"sold {_month_label(last_month_start)} {_fmt(last_month_qty)}")
        fields.append(_change_text(year_ago_qty, last_month_qty))
        fields.append(f"on the way {_fmt(loaded.on_the_way_qty if loaded else way.get(raw_sku, Decimal(0)))}")
        if not row["active"]:
            fields.append("inactive")
        lines.append(" | ".join(fields))
        skus.add(sku)
        if name:
            names.add(name.lower())
    return lines, skus, names


@dataclass(frozen=True)
class _Account:
    name: str
    total: Decimal
    line: str


def _account_lines(db: Database, as_of: date) -> list[_Account]:
    tier_names = {row["id"]: row["name"] for row in _query(db, "select id, name from tiers")}
    customers = _query(
        db,
        "select id::text as id, name, tier_id, (telegram_user_id is not null) as has_buyer,"
        " (follow_ups_stopped_at is not null) as paused from customers order by name, id",
    )
    totals = {
        row["customer_id"]: row
        for row in _query(
            db,
            "select o.customer_id::text as customer_id, sum(o.total) as total"
            " from orders o"
            f" where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} > (%s::date - %s)"
            f" and {LOCAL_DATE_SQL} <= %s::date group by o.customer_id",
            as_of,
            LONG_WINDOW_DAYS,
            as_of,
        )
    }
    last_orders = {
        row["customer_id"]: row["last_date"]
        for row in _query(
            db,
            f"select o.customer_id::text as customer_id, max({LOCAL_DATE_SQL}) as last_date"
            f" from orders o where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} <= %s::date"
            " group by o.customer_id",
            as_of,
        )
    }
    top: dict[str, list[tuple[str, Decimal]]] = {}
    for row in _query(
        db,
        "select o.customer_id::text as customer_id, p.name, sum(ol.quantity) as qty"
        " from order_lines ol join orders o on o.id = ol.order_id and ol.version = o.version"
        " join products p on p.sku = ol.sku"
        f" where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} > (%s::date - %s)"
        f" and {LOCAL_DATE_SQL} <= %s::date"
        " group by o.customer_id, p.sku, p.name order by o.customer_id, sum(ol.quantity) desc, p.sku",
        as_of,
        LONG_WINDOW_DAYS,
        as_of,
    ):
        entries = top.setdefault(row["customer_id"], [])
        if len(entries) < TOP_PRODUCT_COUNT:
            entries.append((_clean(row["name"]), Decimal(row["qty"])))
    accounts = []
    for row in customers:
        total = Decimal(totals[row["id"]]["total"]) if row["id"] in totals else Decimal(0)
        top_text = ", ".join(f"{name} {_fmt(qty)}" for name, qty in top.get(row["id"], [])) or "none"
        name = _clean(row["name"])
        line = " | ".join(
            [
                name,
                f"tier {_clean(tier_names.get(row['tier_id']))}",
                f"Telegram linked {'yes' if row['has_buyer'] else 'no'}",
                f"last order {_fmt(last_orders.get(row['id']))}",
                f"90 day total {_fmt(total)}",
                f"top products 90 days {top_text}",
                f"follow-ups {'paused' if row['paused'] else 'on'}",
            ]
        )
        accounts.append(_Account(name=name, total=total, line=line))
    return accounts


def _offer_lines(db: Database, as_of: date) -> list[str]:
    tiers = ", ".join(_clean(row["name"]) for row in _query(db, "select name from tiers order by id"))
    rows = _query(
        db,
        "select o.sku, p.name, o.discount_pct, o.starts_at, o.ends_at, o.min_completed_orders, o.active,"
        f" (o.starts_at at time zone '{store.MANILA_TZ}')::date as start_date,"
        f" (o.ends_at at time zone '{store.MANILA_TZ}')::date as end_date"
        " from offers o join products p on p.sku = o.sku"
        f" where (o.ends_at at time zone '{store.MANILA_TZ}')::date >= %s::date order by o.starts_at, o.id",
        as_of,
    )
    return [
        " | ".join(
            [
                f"{_clean(row['name'])} (SKU {_clean(row['sku'])})",
                f"discount {_fmt(row['discount_pct'])}%",
                f"tiers {tiers}",
                f"valid {row['start_date']} to {row['end_date']}",
                f"minimum completed orders {row['min_completed_orders']}",
                "active" if row["active"] else "inactive",
            ]
        )
        for row in rows
    ]


def _event_lines(db: Database) -> list[str]:
    names = {row["sku"]: _clean(row["name"]) for row in _query(db, "select sku, name from products")}
    rows = _query(
        db,
        "select name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus"
        " from events order by starts_on, id",
    )
    return [
        " | ".join(
            [
                _clean(row["name"]),
                f"dates {row['starts_on']} to {row['ends_on']}",
                f"products {', '.join(names.get(sku, _clean(sku)) for sku in (row['affected_skus'] or [])) or 'none'}",
                f"sales rise x{_fmt(row['multiplier'])} from {row['sales_rise_from']} to {row['sales_rise_to']}",
            ]
        )
        for row in rows
    ]


def _supplier_order_lines(db: Database) -> list[str]:
    orders = _query(
        db,
        "select so.id, so.supplier, so.status, so.decided_at,"
        f" (so.decided_at at time zone '{store.MANILA_TZ}')::date as decided_date"
        " from supplier_orders so where so.status <> all(%s) order by so.created_at, so.id",
        list(CLOSED_SUPPLIER_STATUSES),
    )
    lines = _query(
        db,
        "select sol.supplier_order_id, sol.sku, p.name, sol.pack_size, sol.drafted_packs, sol.approved_packs, p.supplier_days"
        " from supplier_order_lines sol join products p on p.sku = sol.sku order by sol.supplier_order_id, sol.sku",
    )
    by_order: dict[int, list[dict]] = {}
    for row in lines:
        by_order.setdefault(row["supplier_order_id"], []).append(row)
    result = []
    for order in orders:
        items = by_order.get(order["id"], [])
        parts = []
        for item in items:
            packs = item["approved_packs"] if item["approved_packs"] is not None else item["drafted_packs"]
            parts.append(f"{_clean(item['name'])} {_fmt(packs * item['pack_size'])}")
        days = [item["supplier_days"] for item in items if item["supplier_days"] is not None]
        if order["decided_date"] is not None and days:
            expected = f"expected about {_fmt(order['decided_date'] + timedelta(days=max(days)))} (from supplier lead time)"
        else:
            expected = "expected date not known"
        result.append(
            " | ".join(
                [
                    f"supplier {_clean(order['supplier'])}",
                    f"status {_clean(order['status'])}",
                    f"products {', '.join(parts) or 'none'}",
                    expected,
                ]
            )
        )
    return result


def _recent_order_lines(db: Database, as_of: date) -> list[str]:
    rows = _query(
        db,
        "select c.name, o.status, o.total, o.currency,"
        f" {LOCAL_DATE_SQL} as created_date"
        " from orders o join customers c on c.id = o.customer_id"
        f" where o.status <> 'draft' and {LOCAL_DATE_SQL} <= %s::date"
        " order by coalesce(o.confirmed_at, o.created_at) desc, o.id desc limit %s",
        as_of,
        RECENT_ORDER_COUNT,
    )
    return [
        " | ".join([_clean(row["name"]), f"status {_clean(row['status'])}", f"total {_fmt(row['total'])} {_clean(row['currency'])}", f"date {row['created_date']}"])
        for row in rows
    ]


@dataclass(frozen=True)
class _Period:
    name: str
    label: str
    start: date
    end: date
    whole_year: bool


def _sales_periods(as_of: date) -> list[_Period]:
    month_start = date(as_of.year, as_of.month, 1)
    last_month_start = _month_start(as_of.year, as_of.month - 1)
    year_ago_start = _month_start(as_of.year - 1, as_of.month)
    return [
        _Period("today", as_of.isoformat(), as_of, as_of, False),
        _Period("this month so far", _month_label(month_start), month_start, as_of, False),
        _Period("last month", _month_label(last_month_start), last_month_start, month_start - timedelta(days=1), False),
        _Period("same month last year", _month_label(year_ago_start), year_ago_start, _month_start(as_of.year - 1, as_of.month + 1) - timedelta(days=1), False),
        _Period("this year so far", str(as_of.year), date(as_of.year, 1, 1), as_of, True),
        _Period("last year", str(as_of.year - 1), date(as_of.year - 1, 1, 1), date(as_of.year - 1, 12, 31), True),
    ]


def _records_by_month(db: Database, as_of: date) -> dict[date, tuple[date, date]]:
    rows = _query(
        db,
        "select date_trunc('month', d)::date as month_start, min(d) as first_day, max(d) as last_day"
        f" from (select {LOCAL_DATE_SQL} as d from orders o where o.status in ('confirmed', 'fulfilled')) days"
        " where d <= %s::date group by 1 order by 1",
        as_of,
    )
    return {row["month_start"]: (row["first_day"], row["last_day"]) for row in rows}


def _gap_label(start: date, end: date) -> str:
    return _month_label(start) if start == end else f"{_month_label(start)} to {_month_label(end)}"


def _partial_reason(period: _Period, records: dict[date, tuple[date, date]]) -> str | None:
    if not records:
        return None
    first_day = min(first for first, _ in records.values())
    last_day = max(last for _, last in records.values())
    reasons = []
    if period.start < first_day:
        reasons.append(f"orders on record start in {_month_label(first_day)}")
    if period.whole_year:
        first_month = date(first_day.year, first_day.month, 1)
        runs: list[list[date]] = []
        month = max(period.start, first_month)
        while month <= min(period.end, last_day):
            if month not in records:
                if runs and _month_start(runs[-1][-1].year, runs[-1][-1].month + 1) == month:
                    runs[-1].append(month)
                else:
                    runs.append([month])
            month = _month_start(month.year, month.month + 1)
        labels = [f"for {_gap_label(run[0], run[-1])}" for run in runs]
        if labels:
            joined = labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"
            reasons.append(f"no orders on record {joined}")
    return "; ".join(reasons) or None


def _period_sales(db: Database, period: _Period) -> tuple[list[dict], dict]:
    window = f"o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} between %s::date and %s::date"
    totals = _query(
        db,
        f"select o.currency, sum(o.total) as total from orders o where {window} group by o.currency order by o.currency",
        period.start,
        period.end,
    )
    counts = _query(
        db,
        f"select count(*) as orders, count(distinct o.customer_id) as accounts from orders o where {window}",
        period.start,
        period.end,
    )
    return totals, (counts[0] if counts else {"orders": 0, "accounts": 0})


def _sales_total_lines(db: Database, as_of: date) -> list[str]:
    records = _records_by_month(db, as_of)
    lines = []
    for period in _sales_periods(as_of):
        totals, counts = _period_sales(db, period)
        total_text = ", ".join(f"{_fmt(Decimal(row['total']))} {_clean(row['currency'])}" for row in totals) or "0"
        fields = [
            f"{period.name} ({period.label})",
            f"total {total_text}",
            f"orders {counts['orders']}",
            f"Accounts that ordered {counts['accounts']}",
        ]
        reason = _partial_reason(period, records)
        if reason:
            fields.append(f"partial total: {reason}")
        lines.append(" | ".join(fields))
    if records:
        first_day = min(first for first, _ in records.values())
        last_day = max(last for _, last in records.values())
        lines.append(
            " | ".join(
                [
                    "orders on record",
                    f"first order {first_day}",
                    f"last order {last_day}",
                ]
            )
        )
    else:
        lines.append("orders on record | none")
    return lines


def _names_text(names: list[str]) -> str:
    return ", ".join(dict.fromkeys(names[:MAX_TODAY_NAMES]))


def _today_lines(db: Database) -> list[str]:
    suppliers = [
        _clean(row["supplier"])
        for row in _query(db, "select supplier from supplier_orders where status = 'waiting' order by created_at, id")
    ]
    waiting_count = len(suppliers)
    suppliers = [name for name in suppliers if name]
    questions = [
        _clean(row["name"])
        for row in _query(
            db,
            "select c.name from open_questions q join conversations cv on cv.id = q.conversation_id"
            " join customers c on c.id = cv.customer_id where q.answered_at is null order by q.created_at, q.id",
        )
    ]
    held = [
        _clean(row["name"])
        for row in _query(
            db,
            "select c.name from orders o join customers c on c.id = o.customer_id"
            " where o.status = 'needs_review' order by o.updated_at, o.id",
        )
    ]
    answers_waiting = _query(
        db,
        "select count(*) as n from knowledge_entries where audience = 'buyers' and status = 'unconfirmed' and replaced_by is null",
    )
    lines = []
    for label, names, count, names_label in (
        ("supplier orders waiting for Staff", suppliers, waiting_count, "suppliers"),
        ("open Buyer questions", questions, len(questions), "Accounts"),
        ("orders held for review", held, len(held), "Accounts"),
    ):
        fields = [f"{label} {count}"]
        if names:
            fields.append(f"{names_label} {_names_text(names)}")
        lines.append(" | ".join(fields))
    lines.append(f"answers waiting to be confirmed {answers_waiting[0]['n'] if answers_waiting else 0}")
    return lines


def _whole_units(value: Decimal) -> str:
    return _fmt(value.to_integral_value(rounding=ROUND_CEILING))


def _event_stock_lines(db: Database, as_of: date) -> list[str]:
    products = {p.sku: p for p in store.load_products(db, as_of)}
    windows = store.load_events(db)
    rows = _query(
        db,
        "select id, name, starts_on, ends_on from events where starts_on <= %s::date and ends_on >= %s::date order by starts_on, id",
        as_of + timedelta(days=EVENT_LOOKAHEAD_DAYS),
        as_of,
    )
    by_id = {window.id: window for window in windows}
    lines = []
    for row in rows:
        window = by_id.get(row["id"])
        if window is None:
            continue
        horizon = max(row["ends_on"], window.sales_rise_to)
        if horizon < calc.period_window(as_of)[0]:
            continue
        shifts = [timedelta(days=0)]
        while calc.period_window(as_of + shifts[-1])[1] < horizon:
            shifts.append(shifts[-1] + timedelta(days=calc.DAYS_IN_WEEK))
        period_start = calc.period_window(as_of)[0]
        period_end = calc.period_window(as_of + shifts[-1])[1]
        for sku in sorted(window.affected_skus):
            product = products.get(sku)
            if product is None:
                continue
            expected = sum((calc.expected_sales(product, windows, as_of + shift) for shift in shifts), Decimal(0))
            available = product.stock_qty + product.on_the_way_qty
            verdict = "enough" if available >= expected else f"short by {_whole_units(expected - available)}"
            lines.append(
                " | ".join(
                    [
                        _clean(row["name"]),
                        f"{_clean(product.name)} (SKU {_clean(product.sku)})",
                        f"stock {_fmt(product.stock_qty)}",
                        f"on the way {_fmt(product.on_the_way_qty)}",
                        f"expected sales {_whole_units(expected)} for {period_start} to {period_end}",
                        verdict,
                    ]
                )
            )
    return lines



def _section(title: str, lines: list[str]) -> str:
    return "\n".join([f"## {title}", *(lines or ["none"])])


def build_snapshot(db: Database, as_of: date) -> Snapshot:
    product_lines, skus, product_names = _product_lines(db, as_of)
    accounts = _account_lines(db, as_of)
    offers = _offer_lines(db, as_of)
    events = _event_lines(db)
    supplier = _supplier_order_lines(db)
    recent = _recent_order_lines(db, as_of)
    today = _today_lines(db)
    sales_totals = _sales_total_lines(db, as_of)
    event_stock = _event_stock_lines(db, as_of)

    def render(account_lines: list[str], recent_lines: list[str], note: str | None) -> str:
        sections = [
            _section("Today", today),
            _section("Sales totals", sales_totals),
            _section("Products", product_lines),
            _section("Accounts", account_lines),
            _section("Offers", offers),
            _section("Events", events),
            _section("Event stock check", event_stock),
            _section("Supplier orders", supplier),
            _section("Recent orders", recent_lines),
        ]
        if note:
            sections.append(note)
        return "\n\n".join(sections)

    kept = accounts
    text = render([a.line for a in kept], recent, None)
    if len(text) > MAX_SNAPSHOT_CHARS:
        cut_recent = len(recent)
        text = render([a.line for a in kept], [], f"Cut to fit: {cut_recent} recent orders.")
    if len(text) > MAX_SNAPSHOT_CHARS:
        ranked = sorted(accounts, key=lambda a: (-a.total, a.name))

        def keep_top(count: int) -> tuple[list[_Account], str]:
            top_accounts = sorted(ranked[:count], key=lambda a: a.name)
            note = f"Cut to fit: {len(recent)} recent orders and {len(accounts) - count} Accounts with the lowest 90 day totals."
            return top_accounts, render([a.line for a in top_accounts], [], note)

        low, high = 0, len(accounts)
        while low < high:
            middle = (low + high + 1) // 2
            if len(keep_top(middle)[1]) <= MAX_SNAPSHOT_CHARS:
                low = middle
            else:
                high = middle - 1
        kept, text = keep_top(low)
    return Snapshot(
        text=text,
        numbers=extract_numbers(text),
        skus=frozenset(skus),
        product_names=frozenset(product_names),
        account_names=frozenset(a.name.lower() for a in kept if a.name),
    )
