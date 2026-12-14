from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from geco_bot.db import Database
from geco_bot.team.calc import BuyerRecord, EventWindow, MIN_ORDERS_FOR_GAP, OfferRule, ProductStock

MANILA_TZ = "Asia/Manila"
SALES_WINDOW_DAYS = 28
WEEKS_IN_SALES_WINDOW = 4


@dataclass(frozen=True)
class TeamInputs:
    products: list[ProductStock]
    events: list[EventWindow]
    offers: list[OfferRule]
    tier_prices: dict[tuple[int, str], Decimal]
    buyers: list[BuyerRecord]
    drafted_skus: set[str]
    sent_customer_ids: set[str]


def load_products(db: Database, as_of: date) -> list[ProductStock]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "with sales as ("
            "    select ol.sku, coalesce(sum(ol.quantity), 0) as sales_28d"
            "    from order_lines ol"
            "    join orders o on o.id = ol.order_id and ol.version = o.version"
            "    where o.status in ('confirmed', 'fulfilled')"
            f"      and (coalesce(o.confirmed_at, o.created_at) at time zone '{MANILA_TZ}')::date > (%s::date - %s)"
            f"      and (coalesce(o.confirmed_at, o.created_at) at time zone '{MANILA_TZ}')::date <= %s::date"
            "    group by ol.sku"
            "),"
            " supplier_pipeline as ("
            "    select sol.sku,"
            "        coalesce(sum(case when so.status = 'sent' then coalesce(sol.approved_packs, 0) * sol.pack_size else 0 end), 0) as on_the_way_qty,"
            "        coalesce(bool_or(so.status = 'waiting'), false) as has_waiting_draft"
            "    from supplier_order_lines sol"
            "    join supplier_orders so on so.id = sol.supplier_order_id"
            "    where so.status in ('sent', 'waiting')"
            "    group by sol.sku"
            ")"
            " select p.sku, p.name, p.stock_qty, p.min_stock, p.pack_size,"
            " p.supplier, p.supplier_days, p.cost,"
            " coalesce(sp.on_the_way_qty, 0) as on_the_way_qty,"
            " coalesce(sp.has_waiting_draft, false) as has_waiting_draft,"
            " coalesce(s.sales_28d, 0) as sales_28d"
            " from products p"
            " left join supplier_pipeline sp on sp.sku = p.sku"
            " left join sales s on s.sku = p.sku"
            " where p.active"
            " order by p.sku",
            (as_of, SALES_WINDOW_DAYS, as_of),
        ).fetchall()
    weeks = Decimal(WEEKS_IN_SALES_WINDOW)
    result = []
    for row in rows:
        sales_28d = Decimal(row["sales_28d"])
        result.append(
            ProductStock(
                sku=row["sku"],
                name=row["name"],
                stock_qty=Decimal(row["stock_qty"]),
                min_stock=Decimal(row["min_stock"]),
                pack_size=row["pack_size"],
                supplier=row["supplier"],
                supplier_days=row["supplier_days"],
                cost=Decimal(row["cost"]) if row["cost"] is not None else None,
                on_the_way_qty=Decimal(row["on_the_way_qty"]),
                has_waiting_draft=bool(row["has_waiting_draft"]),
                sales_28d=sales_28d,
                weekly_sales=sales_28d / weeks,
            )
        )
    return result


def load_events(db: Database) -> list[EventWindow]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select id, name, sales_rise_from, sales_rise_to, multiplier, affected_skus"
            " from events"
            " order by sales_rise_from, id"
        ).fetchall()
    return [
        EventWindow(
            id=row["id"],
            name=row["name"],
            sales_rise_from=row["sales_rise_from"],
            sales_rise_to=row["sales_rise_to"],
            multiplier=Decimal(row["multiplier"]),
            affected_skus=frozenset(row["affected_skus"] or ()),
        )
        for row in rows
    ]


def load_offers(db: Database) -> list[OfferRule]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select id, sku, discount_pct, starts_at, ends_at, min_completed_orders, active"
            " from offers"
            " order by id"
        ).fetchall()
    return [
        OfferRule(
            id=row["id"],
            sku=row["sku"],
            discount_pct=Decimal(row["discount_pct"]),
            starts_at=row["starts_at"],
            ends_at=row["ends_at"],
            min_completed_orders=row["min_completed_orders"],
            active=bool(row["active"]),
        )
        for row in rows
    ]


def load_tier_prices(db: Database) -> dict[tuple[int, str], Decimal]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select tier_id, sku, unit_price from tier_prices order by tier_id, sku"
        ).fetchall()
    return {(row["tier_id"], row["sku"]): Decimal(row["unit_price"]) for row in rows}


def load_buyers(db: Database, as_of: date) -> list[BuyerRecord]:
    with db.pool.connection() as conn:
        customer_rows = conn.execute(
            "select id::text as customer_id, name, tier_id,"
            " (follow_ups_stopped_at is not null) as stopped"
            " from customers"
            " where telegram_user_id is not null"
            " order by id"
        ).fetchall()
        order_rows = conn.execute(
            "select o.customer_id::text as customer_id,"
            " coalesce(o.confirmed_at, o.created_at) as ordered_at,"
            f" (coalesce(o.confirmed_at, o.created_at) at time zone '{MANILA_TZ}')::date as order_date,"
            " coalesce(array_agg(distinct ol.sku) filter (where ol.sku is not null), '{}') as skus"
            " from orders o"
            " left join order_lines ol on ol.order_id = o.id and ol.version = o.version"
            " where o.status in ('confirmed', 'fulfilled')"
            " group by o.id, o.customer_id, coalesce(o.confirmed_at, o.created_at)"
            " order by o.customer_id, coalesce(o.confirmed_at, o.created_at)"
        ).fetchall()
        follow_up_rows = conn.execute(
            "select customer_id::text as customer_id, kind, sent_at,"
            f" (sent_at at time zone '{MANILA_TZ}')::date as sent_date"
            " from follow_ups"
            " where sent_at is not null"
        ).fetchall()

    orders_by_customer: dict[str, list[dict]] = defaultdict(list)
    for row in order_rows:
        orders_by_customer[row["customer_id"]].append(row)

    follow_ups_by_customer: dict[str, list[dict]] = defaultdict(list)
    for row in follow_up_rows:
        follow_ups_by_customer[row["customer_id"]].append(row)

    buyers = []
    for customer in customer_rows:
        cid = customer["customer_id"]
        c_orders = orders_by_customer[cid]
        completed_orders = len(c_orders)

        if completed_orders > 0:
            last_order_at = c_orders[-1]["ordered_at"]
            last_order_date = c_orders[-1]["order_date"]
            days_since_order = (as_of - last_order_date).days
        else:
            last_order_at = None
            days_since_order = None

        order_dates = sorted({row["order_date"] for row in c_orders})
        if len(order_dates) >= MIN_ORDERS_FOR_GAP:
            total_gap_days = sum(
                (order_dates[i + 1] - order_dates[i]).days
                for i in range(len(order_dates) - 1)
            )
            usual_gap_days = Decimal(total_gap_days) / Decimal(len(order_dates) - 1)
        else:
            usual_gap_days = None

        bought_skus = frozenset(
            sku
            for row in c_orders
            for sku in (row["skus"] or ())
        )

        c_follow_ups = follow_ups_by_customer[cid]
        reminders_sent = sum(
            1
            for row in c_follow_ups
            if row["kind"] == "reminder"
            and last_order_at is not None
            and row["sent_at"] > last_order_at
        )
        offer_dates = [
            row["sent_date"]
            for row in c_follow_ups
            if row["kind"] == "offer"
        ]
        days_since_last_offer = (as_of - max(offer_dates)).days if offer_dates else None

        buyers.append(
            BuyerRecord(
                customer_id=cid,
                name=customer["name"],
                tier_id=customer["tier_id"],
                stopped=bool(customer["stopped"]),
                completed_orders=completed_orders,
                days_since_order=days_since_order,
                usual_gap_days=usual_gap_days,
                reminders_sent=reminders_sent,
                days_since_last_offer=days_since_last_offer,
                bought_skus=bought_skus,
            )
        )
    return buyers


def load_sent_follow_up_customers(db: Database, since_date: date) -> set[str]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select distinct customer_id::text as customer_id"
            " from follow_ups"
            " where sent_at is not null"
            f" and (sent_at at time zone '{MANILA_TZ}')::date >= %s",
            (since_date,),
        ).fetchall()
    return {row["customer_id"] for row in rows}


def load_team_inputs(db: Database, as_of: date) -> TeamInputs:
    products = load_products(db, as_of)
    drafted_skus = {p.sku for p in products if p.has_waiting_draft}
    return TeamInputs(
        products=products,
        events=load_events(db),
        offers=load_offers(db),
        tier_prices=load_tier_prices(db),
        buyers=load_buyers(db, as_of),
        drafted_skus=drafted_skus,
        sent_customer_ids=load_sent_follow_up_customers(db, as_of),
    )
