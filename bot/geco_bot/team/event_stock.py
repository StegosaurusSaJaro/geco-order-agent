from dataclasses import dataclass
import calendar
from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal

from geco_bot.team import answers, calc, store
from geco_bot.team.snapshot import (
    LOCAL_DATE_SQL,
    _clean,
    _fmt,
    _month_label,
    _month_start,
    _query,
    _records_by_month,
)

EVENT_LOOKAHEAD_DAYS = 30
INVENTORY_LINK = "/inventory"
CHECK = "check"
LATER = "later"
OVER = "over"
NO_EVENT_REPLY = "No Event starts in the next 30 days, so there is no Event stock to check."


@dataclass(frozen=True)
class EventStockRow:
    event_name: str
    starts_on: date
    ends_on: date
    period_start: date
    period_end: date
    sku: str
    product_name: str
    stock: Decimal
    on_the_way: Decimal
    expected_sales: Decimal
    has_waiting_draft: bool
    sold_last_year: Decimal | None
    last_year_label: str

    @property
    def available(self) -> Decimal:
        return self.stock + self.on_the_way

    @property
    def shortage(self) -> Decimal:
        return self.expected_sales - self.available if self.available < self.expected_sales else Decimal(0)


@dataclass(frozen=True)
class EventStockEvent:
    name: str
    starts_on: date
    ends_on: date
    state: str
    rows: tuple[EventStockRow, ...]


@dataclass(frozen=True)
class EventStockData:
    events: tuple[EventStockEvent, ...]
    product_names: dict[str, str]


def _whole_units(value: Decimal) -> str:
    return _fmt(value.to_integral_value(rounding=ROUND_CEILING))


def _long_date(value: date) -> str:
    return f"{value.day} {calendar.month_name[value.month]} {value.year}"


def _sold_by_sku_and_month(db, as_of: date) -> dict[tuple[str, date], Decimal]:
    rows = _query(
        db,
        f"select ol.sku, date_trunc('month', {LOCAL_DATE_SQL})::date as month_start, sum(ol.quantity) as qty"
        " from order_lines ol"
        " join orders o on o.id = ol.order_id and ol.version = o.version"
        f" where o.status in ('confirmed', 'fulfilled') and {LOCAL_DATE_SQL} <= %s::date"
        " group by 1, 2",
        as_of,
    )
    return {(row["sku"], row["month_start"]): Decimal(row["qty"]) for row in rows}


def _event_rows(
    row: dict,
    window: calc.EventWindow,
    products: dict[str, calc.ProductStock],
    windows: list[calc.EventWindow],
    as_of: date,
    records: dict,
    sold: dict[tuple[str, date], Decimal],
) -> tuple[EventStockRow, ...]:
    horizon = max(row["ends_on"], window.sales_rise_to)
    shifts = [timedelta(days=0)]
    while calc.period_window(as_of + shifts[-1])[1] < horizon:
        shifts.append(shifts[-1] + timedelta(days=calc.DAYS_IN_WEEK))
    period_start = calc.period_window(as_of)[0]
    period_end = calc.period_window(as_of + shifts[-1])[1]
    last_year_month = _month_start(row["starts_on"].year - 1, row["starts_on"].month)
    rows = []
    for sku in sorted(window.affected_skus):
        product = products.get(sku)
        if product is None:
            continue
        sold_last_year = None if last_year_month not in records else sold.get((sku, last_year_month), Decimal(0))
        rows.append(
            EventStockRow(
                event_name=_clean(row["name"]),
                starts_on=row["starts_on"],
                ends_on=row["ends_on"],
                period_start=period_start,
                period_end=period_end,
                sku=sku,
                product_name=_clean(product.name),
                stock=product.stock_qty,
                on_the_way=product.on_the_way_qty,
                expected_sales=sum((calc.expected_sales(product, windows, as_of + shift) for shift in shifts), Decimal(0)),
                has_waiting_draft=product.has_waiting_draft,
                sold_last_year=sold_last_year,
                last_year_label=_month_label(last_year_month),
            )
        )
    return tuple(rows)


def load(source, as_of: date) -> EventStockData:
    products = {p.sku: p for p in store.load_products(source, as_of)}
    windows = store.load_events(source)
    by_id = {window.id: window for window in windows}
    event_rows = _query(source, "select id, name, starts_on, ends_on from events order by starts_on, id")
    records = _records_by_month(source, as_of)
    sold = _sold_by_sku_and_month(source, as_of)
    first_window_day = calc.period_window(as_of)[0]
    events = []
    for row in event_rows:
        window = by_id.get(row["id"])
        name = _clean(row["name"])
        if row["starts_on"] > as_of + timedelta(days=EVENT_LOOKAHEAD_DAYS):
            events.append(EventStockEvent(name, row["starts_on"], row["ends_on"], LATER, ()))
        elif window is None or row["ends_on"] < as_of or max(row["ends_on"], window.sales_rise_to) < first_window_day:
            events.append(EventStockEvent(name, row["starts_on"], row["ends_on"], OVER, ()))
        else:
            rows = _event_rows(row, window, products, windows, as_of, records, sold)
            events.append(EventStockEvent(name, row["starts_on"], row["ends_on"], CHECK, rows))
    return EventStockData(tuple(events), {sku: _clean(product.name) for sku, product in products.items()})


def _sold_sentence(row: EventStockRow) -> str:
    if row.sold_last_year is None:
        return ""
    if row.sold_last_year == 0:
        return f" We sold none in {row.last_year_label}."
    return f" We sold {_fmt(row.sold_last_year)} in {row.last_year_label}."


def _stock_text(row: EventStockRow) -> str:
    expected = f"we expect to sell about {_whole_units(row.expected_sales)}"
    if row.on_the_way > 0:
        return f"{_fmt(row.stock)} in stock, {_fmt(row.on_the_way)} on the way, and {expected}"
    return f"{_fmt(row.stock)} in stock and {expected}"


def _bullet(row: EventStockRow) -> str:
    if row.shortage > 0:
        return f"- {row.product_name} is short by {_whole_units(row.shortage)}: {_stock_text(row)}.{_sold_sentence(row)}"
    return f"- {row.product_name} has {_stock_text(row)}.{_sold_sentence(row)}"


def _headline(event: EventStockEvent, rows: list[EventStockRow], narrowed: bool) -> str:
    short = [row for row in rows if row.shortage > 0]
    if narrowed:
        product = rows[0].product_name
        return f"We are short on {product} for {event.name}." if short else f"We have enough stock of {product} for {event.name}."
    if not short:
        return f"We have enough stock for {event.name} on every product we track for it."
    return f"We are short on {len(short)} of the {len(rows)} products we track for {event.name}."


def _next_step(rows: list[EventStockRow]) -> str | None:
    short = sorted((row for row in rows if row.shortage > 0), key=lambda row: (-row.shortage, row.product_name))
    if not short:
        return None
    first = short[0]
    if first.has_waiting_draft:
        return f"Approve the waiting supplier order for {first.product_name} first."
    return f"Order more {first.product_name} first."


def _event_block(event: EventStockEvent, sku: str | None, product_name: str | None) -> str:
    if event.state == LATER:
        return f"{event.name} starts on {_long_date(event.starts_on)}. We check stock for an Event from {EVENT_LOOKAHEAD_DAYS} days before it starts."
    if event.state == OVER:
        return f"{event.name} is over, so there is no stock to check for it."
    if not event.rows:
        return f"{event.name} tracks no products, so there is no stock to check for it."
    rows = [row for row in event.rows if sku is None or row.sku == sku]
    if not rows:
        return f"{event.name} does not track {product_name}."
    ordered = sorted(rows, key=lambda row: (row.shortage <= 0, -row.shortage, row.product_name))
    lines = [
        _headline(event, rows, sku is not None),
        f"Expected sales cover {_long_date(rows[0].period_start)} to {_long_date(rows[0].period_end)}.",
        *(_bullet(row) for row in ordered),
    ]
    next_step = _next_step(rows)
    if next_step is not None:
        lines.append(next_step)
    return "\n".join(lines)


def _find_sku(data: EventStockData, asked: str) -> tuple[str, str] | None:
    wanted = asked.strip().casefold()
    for sku, name in data.product_names.items():
        if wanted in (sku.casefold(), name.casefold()):
            return sku, name
    return None


def _reply_view() -> dict:
    return {**answers.empty_advice_view(), "key": "event_stock", "links": answers.clean_page_links([INVENTORY_LINK])}


def _unknown_name_reply(data: EventStockData, with_list: bool) -> str:
    text = "We have no Event by that name in our records."
    if not with_list:
        return text
    names = list(dict.fromkeys(event.name for event in data.events if event.state != OVER))
    if not names:
        return text
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"{text} Our Events are {listed}." if len(names) > 1 else f"{text} Our only Event is {listed}."


def _chosen_events(data: EventStockData, event_names: list[str]) -> tuple[list[EventStockEvent], bool]:
    chosen: list[EventStockEvent] = []
    unknown = False
    for wanted in dict.fromkeys(name.strip().casefold() for name in event_names):
        matching = [event for event in data.events if event.name.strip().casefold() == wanted]
        if not matching:
            unknown = True
            continue
        current = [event for event in matching if event.state != OVER]
        chosen.extend(current or matching[:1])
    return sorted(chosen, key=lambda event: data.events.index(event)), unknown


def answer(data: EventStockData, event_names: list[str], sku: str | None = None) -> tuple[str, dict]:
    product = None
    if sku is not None and sku.strip():
        product = _find_sku(data, sku)
        if product is None:
            return answers.ask_what_meant()
    unknown = False
    if event_names:
        chosen, unknown = _chosen_events(data, event_names)
        if not chosen:
            return _unknown_name_reply(data, True), _reply_view()
    else:
        chosen = [event for event in data.events if event.state == CHECK]
        if not chosen:
            return NO_EVENT_REPLY, _reply_view()
        if product is not None:
            chosen = [event for event in chosen if any(row.sku == product[0] for row in event.rows)]
            if not chosen:
                return f"No Event in the next {EVENT_LOOKAHEAD_DAYS} days tracks {product[1]}.", _reply_view()
    blocks = [_event_block(event, product[0] if product else None, product[1] if product else None) for event in chosen]
    if unknown:
        blocks.append(_unknown_name_reply(data, False))
    return "\n\n".join(blocks), _reply_view()
