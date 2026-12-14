from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import get_origin, get_type_hints
from zoneinfo import ZoneInfo

from geco_bot.team import (
    BuyerRecord,
    EventWindow,
    OfferRule,
    ProductStock,
    follow_up_suggestions,
    missed_work,
    needed_order,
    offer_problem,
    order_suggestions,
)

TZ_MANILA = ZoneInfo("Asia/Manila")
AS_OF = date(2026, 12, 13)
TIER_CAFE = 1
TIER_RESTAURANT = 2
WEEKS_IN_WINDOW = 4

EXPECTED_ORDERS = {
    "DRY-WHL-1L": 20,
    "DRY-CRM-1L": 12,
    "COF-ARB-1K": 25,
    "COF-COC-1K": 30,
}

EXPECTED_FOLLOW_UPS = {
    "Corner Cafe": ("DRY-CRM-1L", Decimal("10.00")),
    "Sunrise Bakery": ("DRY-BTR-250", Decimal("5.00")),
    "Tea House": (None, None),
    "Night Diner": (None, None),
}


def _manila_start(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), tzinfo=TZ_MANILA)


def _manila_end(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), tzinfo=TZ_MANILA)


def _prototype_products() -> list[ProductStock]:
    rows = [
        ("DRY-OAT-1L", "Oat Milk", Decimal("60"), Decimal("20"), 10, 2, Decimal("19.00"), Decimal("30")),
        ("DRY-WHL-1L", "Fresh Milk", Decimal("40"), Decimal("25"), 10, 1, Decimal("15.00"), Decimal("35")),
        ("DRY-CRM-1L", "Whipping Cream", Decimal("30"), Decimal("10"), 6, 3, Decimal("30.00"), Decimal("20")),
        ("DRY-BTR-250", "Butter", Decimal("90"), Decimal("15"), 10, 3, Decimal("15.00"), Decimal("40")),
        ("COF-ARB-1K", "Arabica Beans", Decimal("25"), Decimal("20"), 5, 4, Decimal("20.00"), Decimal("30")),
        ("COF-COC-1K", "Cocoa Powder", Decimal("12"), Decimal("10"), 5, 10, Decimal("12.00"), Decimal("20")),
        ("PKG-CUP8-50", "8oz Cups", Decimal("100"), Decimal("40"), 20, 5, Decimal("4.00"), Decimal("50")),
        ("SAU-CAR-750", "Caramel Syrup", Decimal("22"), Decimal("12"), 6, 4, Decimal("7.00"), Decimal("10")),
    ]
    return [
        ProductStock(
            sku=sku,
            name=name,
            stock_qty=stock_qty,
            min_stock=min_stock,
            pack_size=pack_size,
            supplier=f"{name} Co",
            supplier_days=supplier_days,
            cost=cost,
            on_the_way_qty=Decimal("0"),
            has_waiting_draft=False,
            sales_28d=weekly_sales * WEEKS_IN_WINDOW,
            weekly_sales=weekly_sales,
        )
        for sku, name, stock_qty, min_stock, pack_size, supplier_days, cost, weekly_sales in rows
    ]


def _prototype_tier_prices() -> dict[tuple[int, str], Decimal]:
    return {
        (TIER_CAFE, "DRY-OAT-1L"): Decimal("28.50"),
        (TIER_CAFE, "DRY-WHL-1L"): Decimal("21.60"),
        (TIER_CAFE, "DRY-CRM-1L"): Decimal("42.00"),
        (TIER_CAFE, "DRY-BTR-250"): Decimal("22.80"),
        (TIER_CAFE, "COF-ARB-1K"): Decimal("24.00"),
        (TIER_CAFE, "COF-COC-1K"): Decimal("18.50"),
        (TIER_CAFE, "PKG-CUP8-50"): Decimal("6.50"),
        (TIER_CAFE, "SAU-CAR-750"): Decimal("11.50"),
    }


def _prototype_events() -> list[EventWindow]:
    return [
        EventWindow(
            id=1,
            name="Christmas",
            sales_rise_from=date(2026, 12, 14),
            sales_rise_to=date(2026, 12, 24),
            multiplier=Decimal("1.50"),
            affected_skus=frozenset({"DRY-CRM-1L", "DRY-BTR-250", "COF-COC-1K"}),
        ),
        EventWindow(
            id=2,
            name="Healthy January",
            sales_rise_from=date(2027, 1, 2),
            sales_rise_to=date(2027, 1, 31),
            multiplier=Decimal("2.00"),
            affected_skus=frozenset({"DRY-OAT-1L"}),
        ),
    ]


def _prototype_offers() -> list[OfferRule]:
    return [
        OfferRule(
            id=1,
            sku="DRY-CRM-1L",
            discount_pct=Decimal("10.00"),
            starts_at=_manila_start(date(2026, 12, 14)),
            ends_at=_manila_end(date(2026, 12, 24)),
            min_completed_orders=0,
            active=True,
        ),
        OfferRule(
            id=2,
            sku="COF-COC-1K",
            discount_pct=Decimal("10.00"),
            starts_at=_manila_start(date(2026, 12, 14)),
            ends_at=_manila_end(date(2026, 12, 24)),
            min_completed_orders=0,
            active=True,
        ),
        OfferRule(
            id=3,
            sku="SAU-CAR-750",
            discount_pct=Decimal("10.00"),
            starts_at=_manila_start(date(2026, 11, 1)),
            ends_at=_manila_end(date(2026, 11, 30)),
            min_completed_orders=0,
            active=True,
        ),
        OfferRule(
            id=4,
            sku="DRY-BTR-250",
            discount_pct=Decimal("5.00"),
            starts_at=_manila_start(date(2026, 12, 1)),
            ends_at=_manila_end(date(2026, 12, 31)),
            min_completed_orders=10,
            active=True,
        ),
        OfferRule(
            id=5,
            sku="DRY-OAT-1L",
            discount_pct=Decimal("15.00"),
            starts_at=_manila_start(date(2027, 1, 2)),
            ends_at=_manila_end(date(2027, 1, 31)),
            min_completed_orders=0,
            active=True,
        ),
        OfferRule(
            id=6,
            sku="COF-ARB-1K",
            discount_pct=Decimal("15.00"),
            starts_at=_manila_start(date(2026, 12, 1)),
            ends_at=_manila_end(date(2026, 12, 31)),
            min_completed_orders=0,
            active=True,
        ),
    ]


def _prototype_buyers() -> list[BuyerRecord]:
    return [
        BuyerRecord("B1", "Corner Cafe", TIER_CAFE, False, 14, 12, Decimal("7"), 0, None, frozenset({"DRY-CRM-1L", "DRY-BTR-250"})),
        BuyerRecord("B2", "Sunrise Bakery", TIER_CAFE, False, 12, 15, Decimal("7"), 0, None, frozenset({"DRY-BTR-250", "COF-COC-1K"})),
        BuyerRecord("B3", "Grand Hotel", TIER_CAFE, False, 30, 3, Decimal("7"), 0, None, frozenset({"DRY-CRM-1L", "DRY-WHL-1L"})),
        BuyerRecord("B4", "Juice Bar", TIER_CAFE, True, 11, 20, Decimal("7"), 0, None, frozenset({"DRY-OAT-1L", "DRY-CRM-1L"})),
        BuyerRecord("B5", "Bistro", TIER_CAFE, False, 16, 10, Decimal("7"), 0, 3, frozenset({"DRY-BTR-250", "DRY-CRM-1L"})),
        BuyerRecord("B6", "Tea House", TIER_CAFE, False, 4, 16, Decimal("7"), 0, None, frozenset({"DRY-BTR-250", "SAU-CAR-750"})),
        BuyerRecord("B7", "Deli", TIER_CAFE, False, 18, 30, Decimal("14"), 2, 20, frozenset({"DRY-BTR-250"})),
        BuyerRecord("B8", "Night Diner", TIER_CAFE, False, 20, 9, Decimal("7"), 0, None, frozenset({"COF-ARB-1K", "DRY-WHL-1L"})),
    ]


def test_event_window_affected_skus_is_frozenset():
    hints = get_type_hints(EventWindow)
    assert hints["affected_skus"] == frozenset[str]
    events = _prototype_events()
    assert isinstance(events[0].affected_skus, frozenset)


def test_prototype_match():
    products = _prototype_products()
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    buyers = _prototype_buyers()
    products_by_sku = {p.sku: p for p in products}

    orders = order_suggestions(products, events, AS_OF)
    assert {o.sku: o.quantity for o in orders} == EXPECTED_ORDERS

    follow_ups = follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)
    assert {f.name: (f.sku, f.discount_pct) for f in follow_ups} == EXPECTED_FOLLOW_UPS


def test_on_the_way_counted_in_needed_order_and_offer_problem():
    products = _prototype_products()
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    buyers = _prototype_buyers()

    updated = []
    for product in products:
        if product.sku == "COF-COC-1K":
            updated.append(replace(product, on_the_way_qty=Decimal("30")))
        elif product.sku == "DRY-WHL-1L":
            updated.append(replace(product, on_the_way_qty=Decimal("10")))
        else:
            updated.append(product)

    orders = {o.sku: o.quantity for o in order_suggestions(updated, events, AS_OF)}
    assert "COF-COC-1K" not in orders
    assert orders["DRY-WHL-1L"] == 10
    assert orders["DRY-CRM-1L"] == 12
    assert orders["COF-ARB-1K"] == 25

    products_by_sku = {p.sku: p for p in updated}
    cocoa_offer = next(o for o in offers if o.sku == "COF-COC-1K")
    sunrise = next(b for b in buyers if b.name == "Sunrise Bakery")
    assert offer_problem(sunrise, cocoa_offer, products_by_sku["COF-COC-1K"], tier_prices[(TIER_CAFE, "COF-COC-1K")], events, AS_OF) is None

    follow_ups = {f.name: (f.sku, f.discount_pct) for f in follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert follow_ups["Sunrise Bakery"] == ("COF-COC-1K", Decimal("10.00"))


def test_waiting_draft_skipped_in_needed_order():
    events = _prototype_events()
    products = [
        replace(p, has_waiting_draft=True) if p.sku == "DRY-WHL-1L" else p
        for p in _prototype_products()
    ]
    milk = next(p for p in products if p.sku == "DRY-WHL-1L")
    assert needed_order(milk, events, AS_OF) is None

    orders = {o.sku: o.quantity for o in order_suggestions(products, events, AS_OF)}
    assert orders == {
        "DRY-CRM-1L": 12,
        "COF-ARB-1K": 25,
        "COF-COC-1K": 30,
    }


def test_offer_allowed_on_one_tier_refused_on_another():
    products_by_sku = {p.sku: p for p in _prototype_products()}
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    tier_prices[(TIER_RESTAURANT, "COF-ARB-1K")] = Decimal("26.00")

    cafe_buyer = BuyerRecord("TC", "Tier Cafe", TIER_CAFE, False, 2, 10, Decimal("5"), 0, None, frozenset({"COF-ARB-1K"}))
    rest_buyer = BuyerRecord("TR", "Tier Rest", TIER_RESTAURANT, False, 2, 10, Decimal("5"), 0, None, frozenset({"COF-ARB-1K"}))

    follow_ups = {
        f.name: f
        for f in follow_up_suggestions([cafe_buyer, rest_buyer], offers, products_by_sku, tier_prices, events, AS_OF)
    }
    assert follow_ups["Tier Cafe"].offer_id is None
    assert follow_ups["Tier Rest"].sku == "COF-ARB-1K"
    assert follow_ups["Tier Rest"].discount_pct == Decimal("15.00")


def test_stopped_two_reminders_and_recent_offer_excluded():
    products_by_sku = {p.sku: p for p in _prototype_products()}
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    buyers = _prototype_buyers()

    names = {f.name for f in follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert "Juice Bar" not in names
    assert "Deli" not in names
    assert "Bistro" not in names
    assert "Grand Hotel" not in names


def test_unknown_cost_refuses_offer_and_unknown_supplier_days_exceeds_week():
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    buyers = _prototype_buyers()
    products = []
    for p in _prototype_products():
        if p.sku == "DRY-CRM-1L":
            products.append(replace(p, cost=None))
        elif p.sku == "COF-COC-1K":
            products.append(replace(p, supplier_days=None))
        else:
            products.append(p)
    products_by_sku = {p.sku: p for p in products}

    cream_offer = next(o for o in offers if o.sku == "DRY-CRM-1L")
    cocoa_offer = next(o for o in offers if o.sku == "COF-COC-1K")
    corner = next(b for b in buyers if b.name == "Corner Cafe")
    sunrise = next(b for b in buyers if b.name == "Sunrise Bakery")

    assert offer_problem(corner, cream_offer, products_by_sku["DRY-CRM-1L"], tier_prices[(TIER_CAFE, "DRY-CRM-1L")], events, AS_OF) == "missing product cost or tier price"
    assert offer_problem(sunrise, cocoa_offer, products_by_sku["COF-COC-1K"], tier_prices[(TIER_CAFE, "COF-COC-1K")], events, AS_OF) == "product will run out before new stock arrives"

    follow_ups = {f.name: (f.sku, f.discount_pct) for f in follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)}
    assert follow_ups["Corner Cafe"] == ("DRY-BTR-250", Decimal("5.00"))
    assert follow_ups["Sunrise Bakery"] == ("DRY-BTR-250", Decimal("5.00"))


def test_missed_work_before_and_after_draft_and_follow_up():
    products = _prototype_products()
    events = _prototype_events()
    offers = _prototype_offers()
    tier_prices = _prototype_tier_prices()
    buyers = _prototype_buyers()
    products_by_sku = {p.sku: p for p in products}

    needed_orders = order_suggestions(products, events, AS_OF)
    needed_follow_ups = follow_up_suggestions(buyers, offers, products_by_sku, tier_prices, events, AS_OF)

    missed_before = missed_work(needed_orders, needed_follow_ups, frozenset(), frozenset())
    assert len(missed_before) == 8
    assert {(m.kind, m.target) for m in missed_before} == {
        ("supplier_order", "DRY-WHL-1L"),
        ("supplier_order", "DRY-CRM-1L"),
        ("supplier_order", "COF-ARB-1K"),
        ("supplier_order", "COF-COC-1K"),
        ("follow_up", "B1"),
        ("follow_up", "B2"),
        ("follow_up", "B6"),
        ("follow_up", "B8"),
    }

    missed_after = missed_work(needed_orders, needed_follow_ups, frozenset({"DRY-WHL-1L"}), frozenset({"B1"}))
    assert len(missed_after) == 6
    assert ("supplier_order", "DRY-WHL-1L") not in {(m.kind, m.target) for m in missed_after}
    assert ("follow_up", "B1") not in {(m.kind, m.target) for m in missed_after}


def test_event_window_affected_skus_typed_as_frozenset():
    hint = get_type_hints(EventWindow)["affected_skus"]
    assert get_origin(hint) is frozenset
