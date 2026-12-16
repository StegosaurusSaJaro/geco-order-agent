from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP

MIN_MARGIN_NUMERATOR = Decimal("105")
HUNDRED = Decimal("100")
ONE = Decimal("1")
ZERO = Decimal("0")
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Offer:
    id: int
    sku: str
    discount_pct: Decimal
    starts_at: datetime
    ends_at: datetime
    min_completed_orders: int
    active: bool


@dataclass(frozen=True)
class BestOffer:
    unit_price: Decimal
    offer: Offer | None
    saving_per_unit: Decimal


def price_floor(cost: Decimal) -> Decimal:
    return (cost * MIN_MARGIN_NUMERATOR).to_integral_value(rounding=ROUND_CEILING) / HUNDRED


def discounted_price(tier_price: Decimal, discount_pct: Decimal) -> Decimal:
    return (tier_price * (ONE - discount_pct / HUNDRED)).quantize(CENT, rounding=ROUND_HALF_UP)


def best_offer(
    tier_price: Decimal,
    cost: Decimal | None,
    completed_orders: int,
    offers: Sequence[Offer],
    now: datetime | None = None,
) -> BestOffer:
    if now is None:
        now = datetime.now(timezone.utc)
    valid = [
        o
        for o in offers
        if o.active and o.starts_at <= now < o.ends_at and completed_orders >= o.min_completed_orders
    ]
    no_offer = BestOffer(unit_price=tier_price, offer=None, saving_per_unit=Decimal("0.00"))
    if not valid or cost is None:
        return no_offer
    floor = price_floor(cost)
    above_floor = [o for o in valid if discounted_price(tier_price, o.discount_pct) >= floor]
    if not above_floor:
        return no_offer
    winner = max(above_floor, key=lambda o: (o.discount_pct, -o.id))
    discounted = discounted_price(tier_price, winner.discount_pct)
    return BestOffer(
        unit_price=discounted,
        offer=winner,
        saving_per_unit=(tier_price - discounted).quantize(CENT),
    )
