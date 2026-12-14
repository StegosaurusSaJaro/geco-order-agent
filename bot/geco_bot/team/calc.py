from collections.abc import Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from zoneinfo import ZoneInfo

MANILA_TZ = ZoneInfo("Asia/Manila")
PERIOD_START_OFFSET_DAYS = 1
DAYS_IN_WEEK = 7
MAX_REMINDERS = 2
MIN_ORDERS_FOR_GAP = 2
MIN_MARGIN_NUMERATOR = Decimal("105")
HUNDRED = Decimal("100")
ONE = Decimal("1")
ZERO = Decimal("0")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class ProductStock:
    sku: str
    name: str
    stock_qty: Decimal
    min_stock: Decimal
    pack_size: int
    supplier: str | None
    supplier_days: int | None
    cost: Decimal | None
    on_the_way_qty: Decimal
    has_waiting_draft: bool
    sales_28d: Decimal
    weekly_sales: Decimal


@dataclass(frozen=True)
class EventWindow:
    id: int
    name: str
    sales_rise_from: date
    sales_rise_to: date
    multiplier: Decimal
    affected_skus: frozenset[str]


@dataclass(frozen=True)
class OfferRule:
    id: int
    sku: str
    discount_pct: Decimal
    starts_at: datetime
    ends_at: datetime
    min_completed_orders: int
    active: bool


@dataclass(frozen=True)
class BuyerRecord:
    customer_id: str
    name: str
    tier_id: int
    stopped: bool
    completed_orders: int
    days_since_order: int | None
    usual_gap_days: Decimal | None
    reminders_sent: int
    days_since_last_offer: int | None
    bought_skus: frozenset[str]


@dataclass(frozen=True)
class OrderSuggestion:
    sku: str
    name: str
    supplier: str | None
    packs: int
    quantity: int
    expected_sales: Decimal
    stock_qty: Decimal
    on_the_way_qty: Decimal
    min_stock: Decimal


@dataclass(frozen=True)
class FollowUpSuggestion:
    customer_id: str
    name: str
    offer_id: int | None
    sku: str | None
    discount_pct: Decimal | None


@dataclass(frozen=True)
class MissedWorkItem:
    kind: str
    target: str
    reason: str


def period_window(as_of: date) -> tuple[date, date]:
    return (
        as_of + timedelta(days=PERIOD_START_OFFSET_DAYS),
        as_of + timedelta(days=DAYS_IN_WEEK),
    )


def expected_sales(
    product: ProductStock,
    events: Sequence[EventWindow],
    as_of: date,
) -> Decimal:
    period_start, period_end = period_window(as_of)
    sales = product.weekly_sales
    for event in events:
        overlaps = event.sales_rise_from <= period_end and event.sales_rise_to >= period_start
        if overlaps and product.sku in event.affected_skus:
            sales *= event.multiplier
    return sales


def needed_order(
    product: ProductStock,
    events: Sequence[EventWindow],
    as_of: date,
) -> OrderSuggestion | None:
    if product.has_waiting_draft:
        return None
    exp = expected_sales(product, events, as_of)
    available = product.stock_qty + product.on_the_way_qty - exp
    shortfall = product.min_stock - available
    if shortfall <= ZERO:
        return None
    packs = int((shortfall / Decimal(product.pack_size)).to_integral_value(rounding=ROUND_CEILING))
    return OrderSuggestion(
        sku=product.sku,
        name=product.name,
        supplier=product.supplier,
        packs=packs,
        quantity=packs * product.pack_size,
        expected_sales=exp,
        stock_qty=product.stock_qty,
        on_the_way_qty=product.on_the_way_qty,
        min_stock=product.min_stock,
    )


def order_suggestions(
    products: Sequence[ProductStock],
    events: Sequence[EventWindow],
    as_of: date,
) -> list[OrderSuggestion]:
    suggestions = []
    for product in products:
        suggestion = needed_order(product, events, as_of)
        if suggestion is not None:
            suggestions.append(suggestion)
    return suggestions


def offer_problem(
    buyer: BuyerRecord,
    offer: OfferRule,
    product: ProductStock | None,
    tier_price: Decimal | None,
    events: Sequence[EventWindow],
    as_of: date,
) -> str | None:
    if not offer.active:
        return "offer is inactive"
    period_start, period_end = period_window(as_of)
    starts_date = offer.starts_at.astimezone(MANILA_TZ).date()
    ends_date = offer.ends_at.astimezone(MANILA_TZ).date()
    if starts_date > period_end or ends_date < period_start:
        return "offer does not run next week"
    if offer.sku not in buyer.bought_skus:
        return "buyer does not buy this product"
    if buyer.completed_orders < offer.min_completed_orders:
        return "buyer has too few completed orders"
    if product is None or product.cost is None or tier_price is None:
        return "missing product cost or tier price"
    floor = (product.cost * MIN_MARGIN_NUMERATOR).to_integral_value(rounding=ROUND_CEILING) / HUNDRED
    discounted = (tier_price * (ONE - offer.discount_pct / HUNDRED)).quantize(CENT, rounding=ROUND_HALF_UP)
    if discounted < floor:
        return "price would be below cost plus 5%"
    exp = expected_sales(product, events, as_of)
    if product.stock_qty + product.on_the_way_qty < exp and (
        product.supplier_days is None or product.supplier_days > DAYS_IN_WEEK
    ):
        return "product will run out before new stock arrives"
    return None


def buyer_problem(buyer: BuyerRecord) -> str | None:
    if buyer.stopped:
        return "buyer pressed stop"
    if buyer.reminders_sent >= MAX_REMINDERS:
        return "buyer already had two reminders"
    if buyer.days_since_last_offer is not None and buyer.days_since_last_offer < DAYS_IN_WEEK:
        return "buyer got an offer in the last 7 days"
    return None


def is_quiet_buyer(buyer: BuyerRecord) -> bool:
    return (
        buyer.completed_orders >= MIN_ORDERS_FOR_GAP
        and buyer.days_since_order is not None
        and buyer.usual_gap_days is not None
        and Decimal(buyer.days_since_order) > buyer.usual_gap_days
    )


def follow_up_suggestions(
    buyers: Sequence[BuyerRecord],
    offers: Sequence[OfferRule],
    products_by_sku: Mapping[str, ProductStock],
    tier_prices: Mapping[tuple[int, str], Decimal],
    events: Sequence[EventWindow],
    as_of: date,
) -> list[FollowUpSuggestion]:
    suggestions = []
    for buyer in buyers:
        if not is_quiet_buyer(buyer) or buyer_problem(buyer) is not None:
            continue
        allowed = [
            offer
            for offer in offers
            if offer_problem(
                buyer,
                offer,
                products_by_sku.get(offer.sku),
                tier_prices.get((buyer.tier_id, offer.sku)),
                events,
                as_of,
            )
            is None
        ]
        if allowed:
            best = max(allowed, key=lambda o: (o.discount_pct, -o.id))
            suggestions.append(
                FollowUpSuggestion(
                    customer_id=buyer.customer_id,
                    name=buyer.name,
                    offer_id=best.id,
                    sku=best.sku,
                    discount_pct=best.discount_pct,
                )
            )
        else:
            suggestions.append(
                FollowUpSuggestion(
                    customer_id=buyer.customer_id,
                    name=buyer.name,
                    offer_id=None,
                    sku=None,
                    discount_pct=None,
                )
            )
    return suggestions


def missed_work(
    needed_orders: Sequence[OrderSuggestion],
    needed_follow_ups: Sequence[FollowUpSuggestion],
    drafted_skus: AbstractSet[str],
    sent_customer_ids: AbstractSet[str],
) -> list[MissedWorkItem]:
    items = []
    for order in needed_orders:
        if order.sku not in drafted_skus:
            items.append(
                MissedWorkItem(
                    kind="supplier_order",
                    target=order.sku,
                    reason="no supplier order draft",
                )
            )
    for follow_up in needed_follow_ups:
        if follow_up.customer_id not in sent_customer_ids:
            items.append(
                MissedWorkItem(
                    kind="follow_up",
                    target=follow_up.customer_id,
                    reason="no follow-up sent",
                )
            )
    return items
