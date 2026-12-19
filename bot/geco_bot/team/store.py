from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
import json

from geco_bot.db import Database
from geco_bot.team.calc import BuyerRecord, EventWindow, FollowUpSuggestion, MIN_ORDERS_FOR_GAP, OfferRule, ProductStock, follow_up_suggestions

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
    queued_customer_ids: set[str] = field(default_factory=set)
    deliverable_customer_ids: set[str] | None = None
    queued_restock_skus: set[str] = field(default_factory=set)
    queued_follow_up_customer_ids: set[str] = field(default_factory=set)


def eligible_follow_ups(inputs: TeamInputs, as_of: date, *, require_deliverable: bool = False) -> list[FollowUpSuggestion]:
    products_by_sku = {p.sku: p for p in inputs.products}
    return [
        s
        for s in follow_up_suggestions(inputs.buyers, inputs.offers, products_by_sku, inputs.tier_prices, inputs.events, as_of)
        if s.customer_id not in inputs.queued_customer_ids
        and s.customer_id not in inputs.queued_follow_up_customer_ids
        and (not require_deliverable or inputs.deliverable_customer_ids is None or s.customer_id in inputs.deliverable_customer_ids)
    ]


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


def load_queued_follow_up_customers(db: Database) -> set[str]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select distinct customer_id::text as customer_id"
            " from follow_ups"
            " where sent_at is null and claimed_at is null"
        ).fetchall()
    return {row["customer_id"] for row in rows}


def load_deliverable_customer_ids(db: Database) -> set[str]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select distinct customer_id::text as customer_id"
            " from conversations"
            " where telegram_chat_id > 0"
        ).fetchall()
    return {row["customer_id"] for row in rows}


def load_active_job_targets(db: Database) -> tuple[set[str], set[str]]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select agent, task"
            " from jobs"
            " where status in ('queued', 'running')"
            " and agent in ('restock', 'follow_up')"
        ).fetchall()
    restock_skus: set[str] = set()
    follow_up_customer_ids: set[str] = set()
    for row in rows:
        task = row["task"]
        if ":" not in task:
            continue
        target = task.split(":", 1)[1]
        if row["agent"] == "restock":
            restock_skus.add(target)
        elif row["agent"] == "follow_up":
            follow_up_customer_ids.add(target)
    return restock_skus, follow_up_customer_ids


def load_team_inputs(db: Database, as_of: date) -> TeamInputs:
    products = load_products(db, as_of)
    drafted_skus = {p.sku for p in products if p.has_waiting_draft}
    queued_restock_skus, queued_follow_up_customer_ids = load_active_job_targets(db)
    return TeamInputs(
        products=products,
        events=load_events(db),
        offers=load_offers(db),
        tier_prices=load_tier_prices(db),
        buyers=load_buyers(db, as_of),
        drafted_skus=drafted_skus,
        sent_customer_ids=load_sent_follow_up_customers(db, as_of),
        queued_customer_ids=load_queued_follow_up_customers(db),
        deliverable_customer_ids=load_deliverable_customer_ids(db),
        queued_restock_skus=queued_restock_skus,
        queued_follow_up_customer_ids=queued_follow_up_customer_ids,
    )


def load_goal(db: Database, goal_id: int) -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute("select * from goals where id = %s", (goal_id,)).fetchone()


def load_latest_question_plan(db: Database, before_goal_id: int | None = None) -> dict | None:
    with db.pool.connection() as conn:
        if before_goal_id is None:
            row = conn.execute(
                "select reply_view from goals "
                "where kind = 'question' and reply_view is not null "
                "and (reply_view->>'key' is null or reply_view->>'key' = 'prepare') "
                "order by id desc limit 1"
            ).fetchone()
        else:
            row = conn.execute(
                "select reply_view from goals "
                "where kind = 'question' and reply_view is not null "
                "and (reply_view->>'key' is null or reply_view->>'key' = 'prepare') "
                "and id < %s order by id desc limit 1",
                (before_goal_id,),
            ).fetchone()
    return row["reply_view"] if row else None


def mark_goal_picked_up(db: Database, goal_id: int) -> None:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update goals set picked_up_at = coalesce(picked_up_at, now()) where id = %s", (goal_id,))


def save_goal_reply(db: Database, goal_id: int, reply: str, reply_view: dict, finished: bool = False, *, only_if_unanswered: bool = False) -> None:
    unanswered_only = " and answered_at is null" if only_if_unanswered else ""
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update goals set reply = %s, reply_view = %s::jsonb, answered_at = now(), finished_at = case when %s then coalesce(finished_at, now()) else finished_at end where id = %s" + unanswered_only, (reply, json.dumps(reply_view), finished, goal_id))


def create_job(db: Database, goal_id: int, agent: str, task: str, reason: str, waits_for: int | None = None) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute("insert into jobs (goal_id, agent, task, reason, waits_for) values (%s, %s, %s, %s, %s) returning id", (goal_id, agent[:40], task[:60], reason[:300], waits_for)).fetchone()
    return row["id"]


def claim_next_job(db: Database) -> dict | None:
    with db.pool.connection() as conn, conn.transaction():
        return conn.execute("select * from claim_next_job()").fetchone()


def finish_job(db: Database, job_id: int, status: str, result: dict) -> None:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(
            "update jobs set status = %s, result = %s::jsonb where id = %s and status <> 'completed'",
            (status, json.dumps(result), job_id),
        )


def record_agent_action(db: Database, agent: str, action: str, reason: str, result: str) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute("insert into agent_actions (agent, action, reason, result) values (%s, %s, %s, %s) returning id", (agent[:40], action[:200], reason[:300], result[:40])).fetchone()
    return row["id"]


def draft_supplier_order(db: Database, job_id: int, lines: list[dict], supplier: str | None) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute("select draft_supplier_order(%s, %s::jsonb, %s) as id", (job_id, json.dumps(lines), supplier)).fetchone()
    return row["id"]


def load_supplier_order(db: Database, order_id: int) -> dict | None:
    with db.pool.connection() as conn:
        order = conn.execute("select * from supplier_orders where id = %s", (order_id,)).fetchone()
        if order is None:
            return None
        lines = conn.execute("select * from supplier_order_lines where supplier_order_id = %s order by sku", (order_id,)).fetchall()
    return {**order, "lines": lines}


def insert_follow_up(db: Database, customer_id: str, offer_id: int | None, kind: str) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute("insert into follow_ups (customer_id, offer_id, kind) values (%s::uuid, %s, %s) returning id", (customer_id, offer_id, kind)).fetchone()
    return row["id"]


def load_follow_up(db: Database, follow_up_id: int) -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute("select id, customer_id::text as customer_id, order_id::text as order_id, offer_id, kind, claimed_at, sent_at, created_at from follow_ups where id = %s", (follow_up_id,)).fetchone()


def load_job_supplier_order(db: Database, job_id: int) -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute("select * from supplier_orders where job_id = %s order by id desc limit 1", (job_id,)).fetchone()


def load_queued_follow_up_for_job(db: Database, customer_id: str, job_id: int) -> dict | None:
    with db.pool.connection() as conn:
        job_row = conn.execute(
            "select g.created_at from jobs j join goals g on g.id = j.goal_id where j.id = %s",
            (job_id,),
        ).fetchone()
        if job_row is None:
            return None
        goal_created_at = job_row["created_at"]
        other_completed = conn.execute(
            "select 1 from jobs j join goals g on g.id = j.goal_id"
            " where j.task = %s and j.id <> %s and j.status = 'completed' and g.created_at >= (%s - interval '1 day')"
            " limit 1",
            (f"follow_up:{customer_id}", job_id, goal_created_at),
        ).fetchone()
        if other_completed is not None:
            return None
        return conn.execute(
            "select id, customer_id::text as customer_id, offer_id, kind"
            " from follow_ups"
            " where customer_id = %s::uuid"
            " and sent_at is null and claimed_at is null"
            " and created_at >= %s"
            " order by id desc limit 1",
            (customer_id, goal_created_at),
        ).fetchone()


def load_goal_jobs(db: Database, goal_id: int) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute("select * from jobs where goal_id = %s order by id", (goal_id,)).fetchall()


def load_goal_supplier_orders(db: Database, goal_id: int) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute("select so.* from supplier_orders so join jobs j on j.id = so.job_id where j.goal_id = %s order by so.id", (goal_id,)).fetchall()


def has_goal_turn(db: Database, goal_id: int, kind: str) -> bool:
    with db.pool.connection() as conn:
        row = conn.execute("select exists (select 1 from goals where goal_id = %s and kind = %s) as found", (goal_id, kind)).fetchone()
    return bool(row["found"])


def add_goal_turn(db: Database, goal_id: int, kind: str, reply: str, reply_view: dict | None = None, finished: bool = False) -> int:
    with db.pool.connection() as conn, conn.transaction():
        row = conn.execute("insert into goals (goal_id, kind, reply, reply_view, answered_at, finished_at) values (%s, %s, %s, %s::jsonb, now(), case when %s then now() else null end) returning id", (goal_id, kind, reply, json.dumps(reply_view) if reply_view is not None else None, finished)).fetchone()
    return row["id"]


def mark_goal_finished(db: Database, goal_id: int) -> None:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update goals set finished_at = coalesce(finished_at, now()) where id = %s", (goal_id,))


def requeue_running_jobs(db: Database) -> int:
    with db.pool.connection() as conn, conn.transaction():
        cur = conn.execute("update jobs set status = 'queued' where status = 'running'")
        return cur.rowcount


def load_waiting_goals(db: Database) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute(
            "select * from goals"
            " where kind = 'goal'"
            " and picked_up_at is null"
            " order by id"
        ).fetchall()


def load_next_waiting_question(db: Database) -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute("select * from goals where kind = 'question' and answered_at is null order by id limit 1").fetchone()


def has_opening_for_day(db: Database, as_of: date) -> bool:
    with db.pool.connection() as conn:
        row = conn.execute(
            f"select exists (select 1 from goals where kind = 'opening' and (created_at at time zone '{MANILA_TZ}')::date = %s) as found",
            (as_of,),
        ).fetchone()
    return bool(row["found"]) if row else False


def create_opening_goal(
    db: Database,
    as_of: date,
    reply: str,
    jobs: list[dict],
    created_at: datetime | None = None,
) -> int | None:
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('goals:opening'))")
        conn.execute("select pg_advisory_xact_lock_shared(hashtext('team_settings:agents_paused'))")
        paused_row = conn.execute("select agents_paused from team_settings limit 1").fetchone()
        if paused_row and paused_row["agents_paused"]:
            return None
        exists_row = conn.execute(
            f"select exists (select 1 from goals where kind = 'opening' and (created_at at time zone '{MANILA_TZ}')::date = %s) as found",
            (as_of,),
        ).fetchone()
        if exists_row and exists_row["found"]:
            return None
        row = conn.execute(
            "insert into goals (kind, reply, answered_at, finished_at, created_at)"
            " values ('opening', %s, now(), case when %s then now() else null end, coalesce(%s, now()))"
            " returning id",
            (reply, len(jobs) == 0, created_at),
        ).fetchone()
        goal_id = row["id"]
        for job in jobs:
            conn.execute(
                "insert into jobs (goal_id, agent, task, reason) values (%s, %s, %s, %s)",
                (goal_id, job["agent"][:40], job["task"][:60], job["reason"][:300]),
            )
    return goal_id


def load_open_goal_ids(db: Database) -> list[int]:
    with db.pool.connection() as conn:
        rows = conn.execute("select id from goals where kind in ('goal', 'opening') and finished_at is null order by id").fetchall()
    return [row["id"] for row in rows]


def load_agents_paused(db: Database) -> bool:
    with db.pool.connection() as conn:
        row = conn.execute("select agents_paused from team_settings limit 1").fetchone()
    return bool(row["agents_paused"]) if row else False


def load_current_goal(db: Database) -> dict | None:
    with db.pool.connection() as conn:
        return conn.execute("select * from goals where kind = 'goal' and finished_at is null order by id desc limit 1").fetchone()


def load_recent_chat_messages(db: Database, limit: int = 6) -> list[dict]:
    with db.pool.connection() as conn:
        rows = conn.execute(
            "select g.id, g.goal_id, g.kind, g.staff_text, g.reply, g.created_at"
            " from goals g"
            " left join goals parent on parent.id = g.goal_id"
            " where g.kind in ('question', 'goal')"
            " and not (g.kind = 'goal' and g.finished_at is not null)"
            " and (g.goal_id is null or parent.finished_at is null)"
            " and (g.staff_text is not null or g.reply is not null)"
            " order by g.id desc"
            " limit %s",
            (limit,),
        ).fetchall()
    return list(reversed(rows))
