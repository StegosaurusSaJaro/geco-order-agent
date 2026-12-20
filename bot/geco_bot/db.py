from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from geco_bot import offers, orders
from geco_bot.config import Settings
from geco_bot.learning import NONE_CHOICE, TEACHABLE_KIND, normalize_word
from geco_bot.reader import unit_allowed
from geco_bot.receipt import order_ref

RECENT_MESSAGE_COUNT = 6
LIVE_BUYER_ENTRIES_LIMIT = 60
LINE_VERSION = 1
MAX_OFFER_MENTIONS = 2
UC31_STOP_ORDERS = 2
TAPPED_STATUSES = ("chosen", "taught", "shared")
_EXCLUDED_FLAGGED_SQL = (
    " and not exists (select 1 from screening_log s"
    " where s.message_id = messages.id and s.status in ('held', 'dismissed'))"
)
_HISTORY_SELECT_SQL = (
    "select messages.author, messages.body, closed.order_id, closed.po_number, closed.status"
    " from messages"
    " left join lateral ("
    "     select o.id::text as order_id, o.po_number, o.status::text as status"
    "     from order_messages om"
    "     join orders o on o.id = om.order_id"
    "     where om.message_id = messages.id and messages.author = 'bot' and o.status <> 'draft'"
    "     order by o.updated_at desc"
    "     limit 1"
    " ) closed on true"
)
_SIGNUP_COLUMNS = (
    "id, telegram_user_id, telegram_chat_id, telegram_name, telegram_username,"
    " status, step, business_name, contact_name, phone, delivery_address"
)
_SIGNUP_ANSWER_FIELDS = frozenset({"business_name", "contact_name", "phone", "delivery_address"})


def _format_history(rows: list[dict]) -> list[dict]:
    result = []
    for row in reversed(rows):
        body = row["body"]
        if row["status"] is not None:
            ref = order_ref({"id": row["order_id"], "po_number": row["po_number"]})
            body = f"{body} [order {ref} is closed: {row['status']}]"
        result.append({"author": row["author"], "body": body})
    return result


def _sent_order(sent_at, telegram_message_id, message_id) -> tuple:
    return sent_at, telegram_message_id or 0, str(message_id or "")


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    tier_id: int


class Database:
    def __init__(self, url: str):
        self.pool = ConnectionPool(
            url,
            min_size=1,
            max_size=4,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
            check=ConnectionPool.check_connection,
            open=True,
        )
        self._follow_up_send_failures: set[int] = set()

    def close(self):
        self.pool.close()

    def customer_by_telegram_id(self, telegram_user_id: int) -> Customer | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select id::text, name, tier_id from customers where telegram_user_id = %s",
                (telegram_user_id,),
            ).fetchone()
        return Customer(**row) if row else None

    def existing_conversation_id(self, customer_id: str, chat_id: int) -> str | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select id::text from conversations where customer_id = %s and telegram_chat_id = %s"
                " order by created_at limit 1",
                (customer_id, chat_id),
            ).fetchone()
        return row["id"] if row else None

    def conversation_id(self, customer_id: str, chat_id: int) -> str:
        existing = self.existing_conversation_id(customer_id, chat_id)
        if existing is not None:
            return existing
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into conversations (customer_id, telegram_chat_id) values (%s, %s) returning id::text",
                (customer_id, chat_id),
            ).fetchone()
        return row["id"]

    def save_message(self, conversation_id, direction, author, kind, body,
                     telegram_message_id=None, file_name=None, file_mime=None) -> str:
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into messages (conversation_id, direction, author, kind, body, telegram_message_id,"
                " file_name, file_mime) values (%s, %s, %s, %s, %s, %s, %s, %s) returning id::text",
                (conversation_id, direction, author, kind, body, telegram_message_id, file_name, file_mime),
            ).fetchone()
        return row["id"]

    def delete_message(self, message_id: str):
        with self.pool.connection() as conn:
            conn.execute("delete from messages where id = %s", (message_id,))

    def link_messages(self, order_id: str, message_ids: list[str]):
        with self.pool.connection() as conn:
            for message_id in message_ids:
                conn.execute(
                    "insert into order_messages (order_id, message_id) values (%s, %s) on conflict do nothing",
                    (order_id, message_id),
                )

    def recent_messages(self, conversation_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                _HISTORY_SELECT_SQL
                + " where messages.conversation_id = %s and messages.body is not null"
                + _EXCLUDED_FLAGGED_SQL
                + " order by messages.created_at desc limit %s",
                (conversation_id, RECENT_MESSAGE_COUNT),
            ).fetchall()
        return _format_history(rows)

    def history_before(self, conversation_id: str, before_ts, limit: int = RECENT_MESSAGE_COUNT) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                _HISTORY_SELECT_SQL
                + " where messages.conversation_id = %s and messages.body is not null and messages.created_at < %s"
                + _EXCLUDED_FLAGGED_SQL
                + " order by messages.created_at desc limit %s",
                (conversation_id, before_ts, limit),
            ).fetchall()
        return _format_history(rows)

    def recent_inbound_count(self, conversation_id: str, window_seconds: int) -> int:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select count(*) as n from messages"
                " where conversation_id = %s and direction = 'in' and kind <> 'button'"
                " and created_at >= now() - make_interval(secs => %s)",
                (conversation_id, window_seconds),
            ).fetchone()
        return row["n"]

    def recent_repeat_count(self, conversation_id: str, text: str, window_seconds: int) -> int:
        normalized = (text or "").strip(" \t\r\n").lower()
        if not normalized:
            return 0
        with self.pool.connection() as conn:
            row = conn.execute(
                "select count(*) as n from messages"
                " where conversation_id = %s and direction = 'in' and kind = 'text'"
                " and created_at >= now() - make_interval(secs => %s)"
                " and lower(btrim(coalesce(body, ''), E' \\t\\r\\n')) = %s",
                (conversation_id, window_seconds, normalized),
            ).fetchone()
        return row["n"]

    def log_screening(
        self,
        telegram_user_id: int,
        decision: str,
        reason: str,
        latency_ms: int,
        message_id=None,
        conversation_id=None,
        status: str = "held",
    ) -> int:
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into screening_log"
                " (telegram_user_id, decision, reason, latency_ms, message_id, conversation_id, status)"
                " values (%s, %s, %s, %s, %s, %s, %s) returning id",
                (telegram_user_id, decision, reason, latency_ms, message_id, conversation_id, status),
            ).fetchone()
        return row["id"]

    def claim_released_flag(self) -> dict | None:
        with self.pool.connection() as conn:
            claimed = conn.execute(
                "update screening_log set status = 'processed'"
                " where id = ("
                "     select id from screening_log"
                "     where status = 'released'"
                "     order by reviewed_at"
                "     limit 1"
                "     for update skip locked"
                " ) returning id, message_id::text, conversation_id::text, telegram_user_id"
            ).fetchone()
            if claimed is None:
                return None
            detail = conn.execute(
                "select m.body, m.kind, m.file_name, m.created_at,"
                " conv.telegram_chat_id, conv.customer_id::text,"
                " c.name as customer_name, c.tier_id, c.telegram_user_id as customer_telegram_user_id"
                " from messages m"
                " join conversations conv on conv.id = m.conversation_id"
                " join customers c on c.id = conv.customer_id"
                " where m.id = %s",
                (claimed["message_id"],),
            ).fetchone()
        if detail is None:
            return None
        return {**claimed, **detail}

    def catalog(self) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(
                "select p.sku, p.name, p.unit_code, u.name as unit_name, p.aliases"
                " from products p join units_of_measure u on u.code = p.unit_code"
                " where p.active order by p.sku"
            ).fetchall()

    def unit_codes(self) -> list[str]:
        with self.pool.connection() as conn:
            return [r["code"] for r in conn.execute("select code from units_of_measure order by code")]

    def known_words(self, customer_id: str) -> dict[str, str]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "select word, sku from public.known_words_for(%s)",
                (customer_id,),
            ).fetchall()
        return {normalize_word(r["word"]): r["sku"] for r in rows}

    def log_words(
        self, message_id: str | None, customer_id: str, order_id: str | None, items: list[dict]
    ) -> list[dict]:
        seen = set()
        rows = []
        with self.pool.connection() as conn, conn.transaction():
            held = conn.execute(
                "select id, word, message_id::text, created_at from word_log"
                " where order_id = %s and listed order by id for update",
                (order_id,),
            ).fetchall()
            sent = {
                row["id"]: _sent_order(row["created_at"], row["telegram_message_id"], row["id"])
                for row in conn.execute(
                    "select id::text, created_at, telegram_message_id from messages where id = any(%s::uuid[])",
                    ([message_id, *(row["message_id"] for row in held)],),
                )
            }
            incoming = sent.get(message_id)
            listed = {normalize_word(row["word"]): row for row in held}
            for item in items:
                key = normalize_word(item["word"])
                if key in seen:
                    continue
                seen.add(key)
                if key in listed:
                    row = listed[key]
                    held_order = sent.get(row["message_id"]) or _sent_order(row["created_at"], None, None)
                    if incoming is None or incoming >= held_order:
                        conn.execute(
                            "update word_log set quantity = %s, buyer_unit = %s,"
                            " message_id = coalesce(%s, message_id)"
                            " where id = %s and listed",
                            (item["quantity"], item["buyer_unit"], message_id, row["id"]),
                        )
                    continue
                rows.append(
                    conn.execute(
                        "insert into word_log (message_id, customer_id, order_id, word, quantity, buyer_unit,"
                        " question_kind, offered_skus) values (%s, %s, %s, %s, %s, %s, %s, %s)"
                        " returning id, word, question_kind, offered_skus",
                        (message_id, customer_id, order_id, item["word"], item["quantity"], item["buyer_unit"],
                         item["question_kind"], item["offered_skus"]),
                    ).fetchone()
                )
        return rows

    def listed_words(self, order_id: str | None) -> list[str]:
        if order_id is None:
            return []
        with self.pool.connection() as conn:
            rows = conn.execute(
                "select word from word_log where order_id = %s and listed order by id",
                (order_id,),
            ).fetchall()
        return [r["word"] for r in rows]

    def add_chosen_word(
        self, log_id: int, customer: Customer, conversation_id: str, choice: str
    ) -> tuple[str | None, dict | None, list[str]]:
        with self.pool.connection() as conn, conn.transaction():
            rows = conn.execute(
                "select w.id, w.message_id, w.word, w.quantity, w.buyer_unit, w.question_kind, w.offered_skus,"
                " w.status::text, w.listed, coalesce("
                "     (select m.conversation_id from messages m where m.id = w.message_id),"
                "     (select o.conversation_id from orders o where o.id = w.order_id))::text as conversation_id,"
                " coalesce((select m.created_at from messages m where m.id = w.message_id), w.created_at) as asked_at,"
                " (select m.telegram_message_id from messages m where m.id = w.message_id) as telegram_message_id"
                " from word_log w where w.customer_id = %s and (w.listed or w.id = %s)"
                " order by w.id for update",
                (customer.id, log_id),
            ).fetchall()
            word = next((row for row in rows if row["id"] == log_id), None)
            if word is None or (choice != NONE_CHOICE and choice not in word["offered_skus"]):
                return None, None, []
            if not word["listed"]:
                return "used", None, []
            listed_here = [
                row for row in rows
                if row["listed"] and (row["conversation_id"] == conversation_id or row["id"] == log_id)
            ]
            key = normalize_word(word["word"])
            if choice == NONE_CHOICE:
                self._clear_listed(conn, [row["id"] for row in listed_here if normalize_word(row["word"]) == key])
                return "none", None, []
            product = self.price_and_stock(customer.tier_id, [choice], conn, customer_id=customer.id).get(choice)
            if product is None:
                return "unavailable", None, []
            if word["status"] == "pending":
                if word["question_kind"] == TEACHABLE_KIND:
                    conn.execute("select teach_word(%s, %s)", (log_id, choice))
                else:
                    conn.execute(
                        "update word_log set chosen_sku = %s, status = 'chosen'"
                        " where id = %s and status = 'pending'",
                        (choice, log_id),
                    )
            latest = {
                normalize_word(row["word"]): row
                for row in sorted(
                    listed_here,
                    key=lambda row: (
                        _sent_order(row["asked_at"], row["telegram_message_id"], row["message_id"]),
                        row["id"],
                    ),
                )
            }
            quantity = latest[key]["quantity"]
            if (
                not unit_allowed(latest[key]["buyer_unit"], product)
                or quantity is None
                or quantity != quantity.to_integral_value()
            ):
                return "ask_amount", product, []
            order_id, started, removed = self._add_to_draft(conn, customer, conversation_id, product, quantity)
            self._clear_listed(conn, [row["id"] for row in listed_here if normalize_word(row["word"]) == key])
            if started and word["message_id"] is not None:
                missing = {
                    normalize_word(row["word"]) for row in listed_here if row["message_id"] == word["message_id"]
                } - {key}
                conn.execute(
                    "update word_log set order_id = %s where id = any(%s)",
                    (order_id, [latest[other]["id"] for other in missing]),
                )
        return ("started" if started else "added"), product, removed

    def _clear_listed(self, conn, word_ids: list[int]):
        conn.execute("update word_log set listed = false where id = any(%s)", (word_ids,))

    def _clear_ordered_words(
        self, conn, order_id: str, saved: list[dict], lines: list[dict], ordered_words: frozenset[str]
    ):
        before: dict[str, Decimal] = {}
        for row in saved:
            before[row["sku"]] = before.get(row["sku"], Decimal(0)) + row["quantity"]
        after: dict[str, Decimal] = {}
        for line in lines:
            after[line["sku"]] = after.get(line["sku"], Decimal(0)) + line["quantity"]
        raised = {sku for sku, quantity in after.items() if quantity > before.get(sku, Decimal(0))}
        held = conn.execute(
            "select id, word, chosen_sku, status::text from word_log"
            " where order_id = %s and listed order by id for update",
            (order_id,),
        ).fetchall()
        self._clear_listed(
            conn,
            [
                row["id"]
                for row in held
                if normalize_word(row["word"]) in ordered_words
                or (row["status"] in TAPPED_STATUSES and row["chosen_sku"] in raised)
            ],
        )

    def _add_to_draft(
        self, conn, customer: Customer, conversation_id: str, product: dict, quantity: Decimal
    ) -> tuple[str, bool, list[str]]:
        conn.execute(
            "select pg_advisory_xact_lock(hashtext(%s))", (f"open_draft:{customer.id}:{conversation_id}",)
        )
        draft = conn.execute(
            "select id::text from orders"
            " where customer_id = %s and conversation_id = %s and status = 'draft' for update",
            (customer.id, conversation_id),
        ).fetchone()
        started = draft is None
        if started:
            draft = conn.execute(
                "insert into orders (customer_id, conversation_id, status, source, total)"
                " values (%s, %s, 'draft', 'text', 0) returning id::text",
                (customer.id, conversation_id),
            ).fetchone()
        order_id = draft["id"]
        added = conn.execute(
            "update order_lines set quantity = quantity + %s"
            " where order_id = %s and version = %s and line_no = ("
            "     select min(line_no) from order_lines"
            "     where order_id = %s and version = %s and sku = %s and unit_code = %s)",
            (quantity, order_id, LINE_VERSION, order_id, LINE_VERSION, product["sku"], product["unit_code"]),
        ).rowcount
        if not added:
            conn.execute(
                "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total, offer_id)"
                " select %s, %s, coalesce(max(line_no), 0) + 1, %s, %s, %s, %s, %s, %s"
                " from order_lines where order_id = %s and version = %s",
                (order_id, LINE_VERSION, product["sku"], quantity, product["unit_code"], product["unit_price"],
                 (product["unit_price"] * quantity).quantize(orders.CENT), product.get("offer_id"),
                 order_id, LINE_VERSION),
            )
        removed, _lines, _priced, _total = self._reprice_order_lines(conn, order_id, customer.id, customer.tier_id)
        conn.execute(
            "update orders set updated_at = now(), total ="
            " coalesce((select sum(line_total) from order_lines where order_id = %s and version = %s), 0)"
            " where id = %s",
            (order_id, LINE_VERSION, order_id),
        )
        return order_id, started, removed

    def _reprice_order_lines(
        self, conn, order_id: str, customer_id: str, tier_id: int
    ) -> tuple[list[str], list[dict], dict[str, dict], Decimal]:
        rows = conn.execute(
            "select ol.sku, ol.quantity, ol.unit_code, p.name"
            " from order_lines ol"
            " left join products p on p.sku = ol.sku"
            " where ol.order_id = %s and ol.version = %s"
            " order by ol.line_no",
            (order_id, LINE_VERSION),
        ).fetchall()
        if not rows:
            return [], [], {}, Decimal("0.00")
        skus = list(dict.fromkeys(r["sku"] for r in rows))
        names_by_sku = {r["sku"]: (r["name"] or r["sku"]) for r in rows}
        priced = self.price_and_stock(tier_id, skus, conn, customer_id=customer_id)
        for sku, info in priced.items():
            conn.execute(
                "update order_lines set unit_price = %s, line_total = round(%s * quantity, 2), offer_id = %s"
                " where order_id = %s and version = %s and sku = %s",
                (info["unit_price"], info["unit_price"], info["offer_id"], order_id, LINE_VERSION, sku),
            )
        inactive_skus = [sku for sku in skus if sku not in priced]
        if inactive_skus:
            conn.execute(
                "delete from order_lines where order_id = %s and version = %s and sku = any(%s)",
                (order_id, LINE_VERSION, inactive_skus),
            )
        saved_rows = conn.execute(
            "select sku, quantity, unit_code, unit_price, line_total, offer_id"
            " from order_lines"
            " where order_id = %s and version = %s"
            " order by line_no",
            (order_id, LINE_VERSION),
        ).fetchall()
        lines = []
        for row in saved_rows:
            info = priced[row["sku"]]
            lines.append(
                {
                    **row,
                    "tier_price": info["tier_price"],
                    "saving_per_unit": info["saving_per_unit"],
                }
            )
        total = sum((line["line_total"] for line in lines), Decimal("0.00"))
        removed = [names_by_sku[sku] for sku in inactive_skus]
        return removed, lines, priced, total

    def delete_stale_words(self, days: int) -> int:
        with self.pool.connection() as conn:
            return conn.execute(
                "delete from word_log where status = 'pending' and created_at < now() - make_interval(days => %s)",
                (days,),
            ).rowcount

    def price_and_stock(
        self, tier_id: int, skus: list[str], conn=None, customer_id: str | None = None
    ) -> dict[str, dict]:
        with nullcontext(conn) if conn else self.pool.connection() as conn:
            rows = conn.execute(
                "select p.sku, p.name, p.category, p.unit_code, u.name as unit_name, tp.unit_price as tier_price, p.stock_qty, p.cost"
                " from products p"
                " join units_of_measure u on u.code = p.unit_code"
                " join tier_prices tp on tp.sku = p.sku and tp.tier_id = %s"
                " where p.active and p.sku = any(%s) order by p.category, p.sku",
                (tier_id, skus),
            ).fetchall()
            if customer_id is not None and rows:
                now = conn.execute("select now() as now").fetchone()["now"]
                completed_orders = conn.execute(
                    "select count(*) as n from orders"
                    " where customer_id = %s and status in ('confirmed', 'fulfilled')",
                    (customer_id,),
                ).fetchone()["n"]
                offer_rows = conn.execute(
                    "select id, sku, discount_pct, starts_at, ends_at, min_completed_orders, active"
                    " from offers where active and sku = any(%s) order by id",
                    (skus,),
                ).fetchall()
                by_sku: dict[str, list[offers.Offer]] = {}
                for offer_row in offer_rows:
                    by_sku.setdefault(offer_row["sku"], []).append(offers.Offer(**offer_row))
                for row in rows:
                    best = offers.best_offer(
                        row["tier_price"], row["cost"], completed_orders, by_sku.get(row["sku"], []), now=now
                    )
                    row["unit_price"] = best.unit_price
                    row["offer_id"] = best.offer.id if best.offer else None
                    row["saving_per_unit"] = best.saving_per_unit
            else:
                for row in rows:
                    row["unit_price"] = row["tier_price"]
                    row["offer_id"] = None
                    row["saving_per_unit"] = Decimal("0.00")
        return {r["sku"]: r for r in rows}

    def claim_offer_mentions(self, customer_id: str, tier_id: int, order_id: str) -> list[dict]:
        with self.pool.connection() as conn, conn.transaction():
            buyer = conn.execute(
                "select follow_ups_stopped_at from customers where id = %s", (customer_id,)
            ).fetchone()
            if buyer is None or buyer["follow_ups_stopped_at"] is not None:
                return []
            skus = [
                row["sku"]
                for row in conn.execute(
                    "select distinct o.sku from offers o join products p on p.sku = o.sku"
                    " where o.active and p.active and p.stock_qty > 0"
                    " and not exists (select 1 from order_lines l where l.order_id = %s and l.version = %s and l.sku = o.sku)",
                    (order_id, LINE_VERSION),
                ).fetchall()
            ]
            if not skus:
                return []
            priced = self.price_and_stock(tier_id, skus, conn=conn, customer_id=customer_id)
            told = {
                row["offer_id"]
                for row in conn.execute(
                    "select offer_id from offer_mentions where customer_id = %s"
                    " union select offer_id from follow_ups"
                    " where customer_id = %s and kind = 'offer' and offer_id is not null"
                    " union select offer_id from send_now_requests"
                    " where customer_id = %s and offer_id is not null and status in ('ready', 'confirmed', 'sending')",
                    (customer_id, customer_id, customer_id),
                ).fetchall()
            }
            winners = {
                sku: row for sku, row in priced.items()
                if row["offer_id"] is not None and row["stock_qty"] > 0 and row["offer_id"] not in told
            }
            if not winners:
                return []
            discounts = {
                row["id"]: row
                for row in conn.execute(
                    "select id, discount_pct, ends_at from offers where id = any(%s)",
                    ([row["offer_id"] for row in winners.values()],),
                ).fetchall()
            }
            bought = {
                row["sku"]
                for row in conn.execute(
                    "select distinct l.sku from order_lines l join orders o on o.id = l.order_id"
                    " where o.customer_id = %s and o.status in ('confirmed', 'fulfilled') and l.sku = any(%s)",
                    (customer_id, list(winners)),
                ).fetchall()
            }
            ranked = sorted(
                winners.values(),
                key=lambda row: (row["sku"] not in bought, -discounts[row["offer_id"]]["discount_pct"], row["sku"]),
            )[:MAX_OFFER_MENTIONS]
            mentions = []
            for row in ranked:
                inserted = conn.execute(
                    "insert into offer_mentions (customer_id, offer_id) values (%s, %s)"
                    " on conflict do nothing returning offer_id",
                    (customer_id, row["offer_id"]),
                ).fetchone()
                if inserted is not None:
                    offer = discounts[row["offer_id"]]
                    mentions.append(
                        {
                            "offer_id": row["offer_id"],
                            "sku": row["sku"],
                            "name": row["name"],
                            "unit_name": row["unit_name"],
                            "discount_pct": offer["discount_pct"],
                            "unit_price": row["unit_price"],
                            "ends_at": offer["ends_at"],
                        }
                    )
            return mentions

    def latest_order(self, customer_id: str) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(
                "select id::text, status::text from orders where customer_id = %s and status <> 'draft'"
                " order by created_at desc limit 1",
                (customer_id,),
            ).fetchone()

    def price_list(self, tier_id: int) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(
                "select p.sku, p.name, p.category, u.name as unit_name, tp.unit_price"
                " from products p"
                " join units_of_measure u on u.code = p.unit_code"
                " join tier_prices tp on tp.sku = p.sku and tp.tier_id = %s"
                " where p.active order by p.category, p.name",
                (tier_id,),
            ).fetchall()

    def create_draft(
        self,
        customer_id,
        conversation_id,
        lines: list[dict],
        total: Decimal,
        source: str = "text",
        po_number: str | None = None,
    ) -> str:
        for attempt in range(2):
            try:
                with self.pool.connection() as conn, conn.transaction():
                    conn.execute(
                        "update orders set status = 'cancelled', updated_at = now()"
                        " where customer_id = %s and conversation_id = %s and status = 'draft'",
                        (customer_id, conversation_id),
                    )
                    order_id = conn.execute(
                        "insert into orders (customer_id, conversation_id, status, source, po_number, total)"
                        " values (%s, %s, 'draft', %s, %s, %s) returning id::text",
                        (customer_id, conversation_id, source, po_number, total),
                    ).fetchone()["id"]
                    for line_no, line in enumerate(lines, start=1):
                        conn.execute(
                            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total, offer_id)"
                            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (order_id, LINE_VERSION, line_no, line["sku"], line["quantity"], line["unit_code"],
                             line["unit_price"], line["line_total"], line.get("offer_id")),
                        )
                return order_id
            except errors.UniqueViolation as exc:
                if attempt == 0 and exc.diag.constraint_name == "orders_one_open_draft":
                    continue
                raise

    def open_draft(self, customer_id: str, conversation_id: str) -> dict | None:
        with self.pool.connection() as conn:
            order = conn.execute(
                "select id::text, po_number from orders"
                " where customer_id = %s and conversation_id = %s and status = 'draft'"
                " order by created_at desc limit 1",
                (customer_id, conversation_id),
            ).fetchone()
            if order is None:
                return None
            lines = conn.execute(
                "select sku, quantity, unit_code, unit_price from order_lines"
                " where order_id = %s and version = %s order by line_no",
                (order["id"], LINE_VERSION),
            ).fetchall()
        return {"id": order["id"], "po_number": order["po_number"], "lines": lines}

    def replace_draft_lines(
        self,
        order_id: str,
        customer_id: str,
        lines: list[dict],
        total: Decimal,
        expected_token: str,
        po_number: str | None = None,
        ordered_words: frozenset[str] = frozenset(),
    ) -> str:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "select id from word_log where customer_id = %s and listed order by id for update",
                (customer_id,),
            )
            order = conn.execute(
                "select status::text, conversation_id from orders where id = %s and customer_id = %s for update",
                (order_id, customer_id),
            ).fetchone()
            if order is None:
                return "closed"
            if order["status"] != "draft":
                newer = conn.execute(
                    "select 1 from orders where customer_id = %s and conversation_id = %s and status = 'draft'",
                    (customer_id, order["conversation_id"]),
                ).fetchone()
                return "closed" if newer is None else "stale"
            saved = conn.execute(
                "select sku, quantity, unit_code, unit_price from order_lines"
                " where order_id = %s and version = %s order by line_no",
                (order_id, LINE_VERSION),
            ).fetchall()
            if orders.draft_token(saved) != expected_token:
                return "stale"
            conn.execute(
                "update orders set total = %s, po_number = coalesce(%s, po_number), updated_at = now()"
                " where id = %s",
                (total, po_number, order_id),
            )
            conn.execute(
                "delete from order_lines where order_id = %s and version = %s",
                (order_id, LINE_VERSION),
            )
            for line_no, line in enumerate(lines, start=1):
                conn.execute(
                    "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total, offer_id)"
                    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (order_id, LINE_VERSION, line_no, line["sku"], line["quantity"], line["unit_code"],
                     line["unit_price"], line["line_total"], line.get("offer_id")),
                )
            self._clear_ordered_words(conn, order_id, saved, lines, ordered_words)
            saved_skus = {row["sku"] for row in saved}
            new_skus = {line["sku"] for line in lines}
            removed = []
            seen_removed = set()
            for row in saved:
                sku = row["sku"]
                if sku not in new_skus and sku not in seen_removed:
                    removed.append(sku)
                    seen_removed.add(sku)
            added = []
            seen_added = set()
            for line in lines:
                sku = line["sku"]
                if sku not in saved_skus and sku not in seen_added:
                    added.append(sku)
                    seen_added.add(sku)
            if removed and added:
                conn.execute(
                    "select record_word_corrections(%s, %s, %s::text[], %s::text[])",
                    (order_id, customer_id, removed, added),
                )
        return "updated"

    def reprice_draft(self, order_id: str, customer_id: str, tier_id: int) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            draft = conn.execute(
                "select id from orders where id = %s and customer_id = %s and status = 'draft' for update",
                (order_id, customer_id),
            ).fetchone()
            if draft is None:
                return None
            removed, lines, priced, total = self._reprice_order_lines(conn, order_id, customer_id, tier_id)
            if not lines:
                conn.execute(
                    "update orders set status = 'cancelled', total = 0, updated_at = now() where id = %s",
                    (order_id,),
                )
            else:
                conn.execute(
                    "update orders set total = %s, updated_at = now() where id = %s",
                    (total, order_id),
                )
            return {
                "lines": lines,
                "products": priced,
                "total": total,
                "removed": removed,
            }

    def reorder_last_order(
        self, follow_up_id: int, customer_id: str, conversation_id: str, tier_id: int
    ) -> dict | None:
        with self.pool.connection() as conn, conn.transaction():
            owned = conn.execute(
                "select 1 from follow_ups"
                " where id = %s and customer_id = %s and kind = 'reminder' and sent_at is not null",
                (follow_up_id, customer_id),
            ).fetchone()
            if owned is None:
                return None
            conn.execute(
                "select pg_advisory_xact_lock(hashtext(%s))", (f"open_draft:{customer_id}:{conversation_id}",)
            )
            open_result = self._open_draft_result(conn, customer_id, conversation_id)
            if open_result is not None:
                return open_result
            last = conn.execute(
                "select id::text, version from orders where customer_id = %s and status in ('confirmed', 'fulfilled')"
                " order by coalesce(confirmed_at, created_at) desc, created_at desc limit 1",
                (customer_id,),
            ).fetchone()
            if last is None:
                return {"status": "no_order", "order_id": None, "removed": [], "unit_changed": []}
            try:
                with conn.transaction():
                    return self._copy_last_order(conn, customer_id, conversation_id, tier_id, last)
            except errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "orders_one_open_draft":
                    raise
                open_result = self._open_draft_result(conn, customer_id, conversation_id)
                if open_result is None:
                    raise
                return open_result

    def _open_draft_result(self, conn, customer_id: str, conversation_id: str) -> dict | None:
        existing = conn.execute(
            "select id::text from orders where customer_id = %s and conversation_id = %s and status = 'draft'",
            (customer_id, conversation_id),
        ).fetchone()
        if existing is None:
            return None
        return {"status": "open", "order_id": existing["id"], "removed": [], "unit_changed": []}

    def _copy_last_order(self, conn, customer_id: str, conversation_id: str, tier_id: int, last: dict) -> dict:
        order_id = conn.execute(
            "insert into orders (customer_id, conversation_id, status, source, total)"
            " values (%s, %s, 'draft', 'text', 0) returning id::text",
            (customer_id, conversation_id),
        ).fetchone()["id"]
        conn.execute(
            "insert into order_lines (order_id, version, line_no, sku, quantity, unit_code, unit_price, line_total)"
            " select %s, %s, line_no, sku, quantity, unit_code, unit_price, line_total"
            " from order_lines where order_id = %s and version = %s",
            (order_id, LINE_VERSION, last["id"], last["version"]),
        )
        changed = conn.execute(
            "select ol.line_no, p.name, u.name as unit_name"
            " from order_lines ol"
            " join products p on p.sku = ol.sku and p.active"
            " join units_of_measure u on u.code = p.unit_code"
            " where ol.order_id = %s and ol.version = %s and ol.unit_code <> p.unit_code"
            " order by ol.line_no",
            (order_id, LINE_VERSION),
        ).fetchall()
        if changed:
            conn.execute(
                "delete from order_lines where order_id = %s and version = %s and line_no = any(%s)",
                (order_id, LINE_VERSION, [row["line_no"] for row in changed]),
            )
        unit_changed = [(row["name"], row["unit_name"]) for row in changed]
        removed, lines, _priced, total = self._reprice_order_lines(conn, order_id, customer_id, tier_id)
        if not lines:
            conn.execute("delete from order_lines where order_id = %s", (order_id,))
            conn.execute("delete from orders where id = %s", (order_id,))
            return {"status": "nothing_sold", "order_id": None, "removed": removed, "unit_changed": unit_changed}
        conn.execute("update orders set total = %s, updated_at = now() where id = %s", (total, order_id))
        return {"status": "created", "order_id": order_id, "removed": removed, "unit_changed": unit_changed}

    def order_belongs_to(self, order_id: str, customer_id: str, conversation_id: str) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select 1 from orders where id = %s and customer_id = %s and conversation_id = %s",
                (order_id, customer_id, conversation_id),
            ).fetchone()
        return row is not None

    def confirm(
        self,
        order_id: str,
        customer_id: str,
        review_threshold: Decimal = Decimal("2000"),
        quantity_factor: Decimal = Decimal("3"),
        quantity_min_history: int = 2,
        expected_token: str | None = None,
    ) -> str:
        with self.pool.connection() as conn, conn.transaction():
            row = conn.execute(
                "select id, status::text, total from orders where id = %s and customer_id = %s for update",
                (order_id, customer_id),
            ).fetchone()
            if row is None or row["status"] != "draft":
                return "handled"
            lines = conn.execute(
                "select sku, quantity, unit_code, unit_price from order_lines"
                " where order_id = %s and version = %s order by line_no",
                (order_id, LINE_VERSION),
            ).fetchall()
            if expected_token is not None and orders.draft_token(lines) != expected_token:
                return "stale"
            skus = sorted({line["sku"] for line in lines})
            locked = conn.execute(
                "select sku, cost, active from products where sku = any(%s) order by sku for update",
                (skus,),
            ).fetchall()
            if len(locked) != len(skus) or any(not p["active"] for p in locked):
                return "stale"
            if expected_token is not None:
                customer_tier = conn.execute(
                    "select tier_id from customers where id = %s",
                    (customer_id,),
                ).fetchone()["tier_id"]
                priced = self.price_and_stock(customer_tier, skus, conn, customer_id=customer_id)
                for line in lines:
                    if (
                        line["sku"] not in priced
                        or Decimal(line["unit_price"]).quantize(orders.CENT) != priced[line["sku"]]["unit_price"]
                    ):
                        return "stale"
            conn.execute(
                "update orders set status = 'confirmed', confirmed_at = now(), updated_at = now() where id = %s",
                (order_id,),
            )
            reasons = []
            if row["total"] > review_threshold:
                reasons.append("total")
            unusual = conn.execute(
                "with current_lines as ("
                "    select sku, sum(quantity) as qty"
                "    from order_lines"
                "    where order_id = %s and version = %s"
                "    group by sku"
                "), history as ("
                "    select o.id, ol.sku, sum(ol.quantity) as order_qty"
                "    from orders o"
                "    join order_lines ol on ol.order_id = o.id and ol.version = %s"
                "    where o.customer_id = %s"
                "      and o.status in ('confirmed', 'fulfilled')"
                "      and o.id <> %s"
                "    group by o.id, ol.sku"
                "), medians as ("
                "    select sku, percentile_cont(0.5) within group (order by order_qty)::numeric as median_qty"
                "    from history"
                "    group by sku"
                "    having count(*) >= %s"
                ")"
                " select c.qty, m.median_qty"
                " from current_lines c"
                " join medians m on m.sku = c.sku",
                (order_id, LINE_VERSION, LINE_VERSION, customer_id, order_id, quantity_min_history),
            ).fetchall()
            if any(row["qty"] > quantity_factor * row["median_qty"] for row in unusual):
                reasons.append("quantity")
            try:
                with conn.transaction():
                    needed = conn.execute(
                        "select count(distinct sku) as n from order_lines where order_id = %s and version = %s",
                        (order_id, LINE_VERSION),
                    ).fetchone()["n"]
                    deducted = conn.execute(
                        "update products p set stock_qty = p.stock_qty - l.qty"
                        " from (select sku, sum(quantity) as qty from order_lines"
                        "       where order_id = %s and version = %s group by sku) l"
                        " where p.sku = l.sku and p.stock_qty >= l.qty",
                        (order_id, LINE_VERSION),
                    ).rowcount
                    if deducted < needed:
                        raise StockShort
                    if reasons:
                        raise HoldOrder
            except (StockShort, HoldOrder) as exc:
                if isinstance(exc, StockShort):
                    reasons.append("stock")
                conn.execute(
                    "update orders set status = 'needs_review', confirmed_at = null,"
                    " review_reasons = %s, updated_at = now() where id = %s",
                    (reasons, order_id),
                )
                return "held"
        return "confirmed"

    def cancel(self, order_id: str, customer_id: str) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update orders set status = 'cancelled', updated_at = now()"
                " where id = %s and customer_id = %s and status = 'draft' returning id",
                (order_id, customer_id),
            ).fetchone()
        return row is not None

    def claim_due_receipt_order(self) -> str | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update orders set receipt_sent_at = now()"
                " where id = ("
                "     select id from orders"
                "     where status = 'confirmed' and receipt_sent_at is null"
                "     order by confirmed_at"
                "     limit 1"
                "     for update skip locked"
                " ) returning id::text"
            ).fetchone()
        return row["id"] if row else None

    def clear_receipt_sent(self, order_id: str) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update orders set receipt_sent_at = null where id = %s",
                (order_id,),
            )

    def receipt_data(self, order_id: str) -> dict | None:
        with self.pool.connection() as conn:
            order = conn.execute(
                "select o.id::text, o.customer_id::text, o.conversation_id::text, o.status::text,"
                " o.po_number, o.version, o.currency, o.total, o.confirmed_at, o.created_at,"
                " c.name as customer_name, t.name as tier_name, conv.telegram_chat_id"
                " from orders o"
                " join customers c on c.id = o.customer_id"
                " join tiers t on t.id = c.tier_id"
                " join conversations conv on conv.id = o.conversation_id"
                " where o.id = %s",
                (order_id,),
            ).fetchone()
            if order is None:
                return None
            lines = conn.execute(
                "select ol.sku, p.name as product_name, ol.quantity, ol.unit_code, ol.unit_price, ol.line_total"
                " from order_lines ol"
                " join products p on p.sku = ol.sku"
                " where ol.order_id = %s and ol.version = %s"
                " order by ol.line_no",
                (order_id, order["version"]),
            ).fetchall()
        return {**order, "lines": lines}

    def open_signup(self, telegram_user_id: int) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(
                f"select {_SIGNUP_COLUMNS} from signups"
                " where telegram_user_id = %s and status in ('collecting', 'pending')",
                (telegram_user_id,),
            ).fetchone()

    def create_signup(
        self,
        telegram_user_id: int,
        telegram_chat_id: int,
        telegram_name: str | None,
        telegram_username: str | None,
    ) -> dict:
        with self.pool.connection() as conn:
            return conn.execute(
                "insert into signups (telegram_user_id, telegram_chat_id, telegram_name, telegram_username)"
                " values (%s, %s, %s, %s)"
                " on conflict (telegram_user_id) where status in ('collecting', 'pending')"
                " do update set telegram_chat_id = excluded.telegram_chat_id"
                f" returning {_SIGNUP_COLUMNS}",
                (telegram_user_id, telegram_chat_id, telegram_name, telegram_username),
            ).fetchone()

    def save_signup_answer(self, signup_id: int, field: str, value: str, next_step: str) -> None:
        if field not in _SIGNUP_ANSWER_FIELDS:
            raise ValueError(f"invalid signup field: {field}")
        with self.pool.connection() as conn:
            conn.execute(
                f"update signups set {field} = %s, step = %s where id = %s and status = 'collecting'",
                (value, next_step, signup_id),
            )

    def submit_signup(self, signup_id: int) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update signups set status = 'pending', submitted_at = now()"
                " where id = %s and status = 'collecting' and step = 'review' returning id",
                (signup_id,),
            ).fetchone()
        return row is not None

    def restart_signup(self, signup_id: int) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update signups set step = 'business_name',"
                " business_name = null, contact_name = null, phone = null, delivery_address = null"
                " where id = %s and status = 'collecting' returning id",
                (signup_id,),
            ).fetchone()
        return row is not None

    def claim_due_signup_notice(self) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update signups set notified_at = now()"
                " where id = ("
                "     select id from signups"
                "     where status in ('approved', 'rejected') and notified_at is null"
                "     order by decided_at"
                "     limit 1"
                "     for update skip locked"
                " ) returning id, telegram_chat_id, status, customer_id::text"
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            if result["status"] == "approved" and result["customer_id"]:
                customer = conn.execute(
                    "select name from customers where id = %s",
                    (result["customer_id"],),
                ).fetchone()
                if customer is not None:
                    result["customer_name"] = customer["name"]
        return result

    def clear_signup_notice(self, signup_id: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update signups set notified_at = null where id = %s",
                (signup_id,),
            )

    def claim_due_reject_notice(self) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update orders o set reject_notice_sent_at = now()"
                " from conversations conv"
                " where o.id = ("
                "     select id from orders"
                "     where status = 'cancelled' and rejected_by_staff_at is not null and reject_notice_sent_at is null"
                "     order by rejected_by_staff_at"
                "     limit 1"
                "     for update skip locked"
                " ) and conv.id = o.conversation_id"
                " returning o.id::text, o.conversation_id::text, o.po_number, conv.telegram_chat_id"
            ).fetchone()
        return dict(row) if row else None

    def clear_reject_notice(self, order_id: str) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update orders set reject_notice_sent_at = null where id = %s",
                (order_id,),
            )

    def search_knowledge(
        self,
        question: str,
        closeness: float = 0.5,
        typo_weight: float = 0.5,
        minimum: float = 0.0,
        top: int = 3,
    ) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(
                "select id, title, topic, answer, score from search_knowledge(%s, %s::real, %s::real, %s::real, %s::int)",
                (question, closeness, typo_weight, minimum, top),
            ).fetchall()

    def approved_knowledge_entry(self, entry_id: int) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(
                "select id, title, topic, answer from knowledge_entries"
                " where id = %s and status = 'approved' and audience = 'buyers'"
                " and replaced_by is null and check_again_on >= (now() at time zone 'Asia/Manila')::date",
                (entry_id,),
            ).fetchone()

    def live_buyer_knowledge_entries(self, limit: int = LIVE_BUYER_ENTRIES_LIMIT) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(
                "select id, title, topic, answer from knowledge_entries"
                " where status in ('approved', 'unconfirmed') and audience = 'buyers'"
                " and replaced_by is null and check_again_on >= (now() at time zone 'Asia/Manila')::date"
                " order by created_at desc, id desc"
                " limit %s",
                (limit,),
            ).fetchall()

    def product_fact(self, sku: str, fact: str) -> str | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select value from product_facts where sku = %s and fact = %s and confirmed_at is not null",
                (sku, fact),
            ).fetchone()
        return row["value"] if row else None

    def open_question(
        self,
        conversation_id: str,
        question: str,
        kind: str,
        sku: str | None = None,
        fact: str | None = None,
        food_safety: bool = False,
    ) -> int:
        with self.pool.connection() as conn:
            existing = conn.execute(
                "select id from open_questions"
                " where conversation_id = %s and question = %s and kind = %s"
                " and sku is not distinct from %s and fact is not distinct from %s"
                " and answer is null"
                " order by id limit 1",
                (conversation_id, question, kind, sku, fact),
            ).fetchone()
            if existing:
                return existing["id"]
            row = conn.execute(
                "insert into open_questions (conversation_id, question, kind, sku, fact, food_safety)"
                " values (%s, %s, %s, %s, %s, %s) returning id",
                (conversation_id, question, kind, sku, fact, food_safety),
            ).fetchone()
        return row["id"]

    def claim_due_answer(self) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update open_questions q set answer_sent_at = now()"
                " from conversations c"
                " where q.id = ("
                "     select id from open_questions"
                "     where answer is not null and answer_sent_at is null and conversation_id is not null"
                "     order by answered_at nulls last, id"
                "     limit 1"
                "     for update skip locked"
                " ) and c.id = q.conversation_id"
                " returning q.id, q.conversation_id::text, q.question, q.kind, q.sku, q.fact, q.food_safety, q.answer, c.telegram_chat_id"
            ).fetchone()
        return row

    def claim_staff_entry(self, retry_after_seconds: int) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(
                "update open_questions set curation_claimed_at = now()"
                " where id = ("
                "     select id from open_questions"
                "     where conversation_id is null and answer is not null and curated_at is null"
                "     and (curation_claimed_at is null"
                "          or curation_claimed_at < now() - make_interval(secs => %s))"
                "     order by answered_at nulls last, id"
                "     limit 1"
                "     for update skip locked"
                " )"
                " returning id, question, kind, sku, fact, food_safety, answer",
                (retry_after_seconds,),
            ).fetchone()

    def mark_staff_entry_curated(self, question_id: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update open_questions set curated_at = now() where id = %s and conversation_id is null",
                (question_id,),
            )

    def has_knowledge_source(self, source: str) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "select 1 from knowledge_entries where source = %s limit 1",
                (source,),
            ).fetchone()
        return row is not None

    def save_knowledge_entry(
        self,
        *,
        title: str,
        topic: str,
        answer: str,
        wordings: str,
        audience: str,
        source: str,
        status: str,
        approved_by: str | None,
        check_again_on: date,
        links: Sequence[tuple[int, str]] = (),
    ) -> int:
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into knowledge_entries"
                " (title, topic, answer, wordings, audience, source, status, approved_by, check_again_on)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
                " returning id",
                (title, topic, answer, wordings, audience, source, status, approved_by, check_again_on),
            ).fetchone()
            for to_id, kind in links:
                conn.execute(
                    "insert into knowledge_links (from_id, to_id, kind) values (%s, %s, %s)"
                    " on conflict do nothing",
                    (row["id"], to_id, kind),
                )
        return row["id"]

    def claim_due_follow_up(self, now_settings=None, now: datetime | None = None) -> dict | None:
        days = list(now_settings.business_days if now_settings is not None else Settings.business_days)
        start_hour = now_settings.business_start_hour if now_settings is not None else Settings.business_start_hour
        end_hour = now_settings.business_end_hour if now_settings is not None else Settings.business_end_hour
        tz = now_settings.business_timezone if now_settings is not None else Settings.business_timezone
        with self.pool.connection() as conn:
            row = conn.execute(
                "with clock as (select coalesce(%s::timestamptz, now()) as ts)"
                " update follow_ups f set claimed_at = now()"
                " from customers c"
                " cross join clock"
                " left join lateral ("
                "     select id, telegram_chat_id from conversations"
                "     where customer_id = c.id"
                "     order by (telegram_chat_id > 0) desc, created_at desc, id desc"
                "     limit 1"
                " ) conv on true"
                " where f.id = ("
                "     select f2.id from follow_ups f2"
                "     join customers c2 on c2.id = f2.customer_id"
                "     where f2.claimed_at is null and f2.sent_at is null"
                "       and c2.follow_ups_stopped_at is null"
                "       and not coalesce((select ts.agents_paused from team_settings ts limit 1), false)"
                "       and (extract(isodow from (clock.ts at time zone %s))::int - 1) = any(%s)"
                "       and extract(hour from (clock.ts at time zone %s))::int >= %s"
                "       and extract(hour from (clock.ts at time zone %s))::int < %s"
                "       and ("
                "           ("
                "               f2.kind = 'offer'"
                "               and not exists ("
                "                   select 1 from follow_ups f3"
                "                   where f3.customer_id = f2.customer_id"
                "                     and f3.kind = 'offer'"
                "                     and f3.sent_at is not null"
                "                     and f3.sent_at > clock.ts - interval '7 days'"
                "               )"
                "           )"
                "           or ("
                "               f2.kind = 'reminder'"
                "               and ("
                "                   select count(*) from follow_ups f3"
                "                   where f3.customer_id = f2.customer_id"
                "                     and f3.kind = 'reminder'"
                "                     and f3.sent_at is not null"
                "                     and f3.sent_at > coalesce("
                "                         ("
                "                             select max(coalesce(o.confirmed_at, o.created_at))"
                "                             from orders o"
                "                             where o.customer_id = f2.customer_id"
                "                               and o.status in ('confirmed', 'fulfilled')"
                "                         ),"
                "                         '-infinity'::timestamptz"
                "                     )"
                "               ) < 2"
                "               and not exists ("
                "                   select 1 from follow_ups f3"
                "                   where f3.customer_id = f2.customer_id"
                "                     and f3.kind = 'reminder'"
                "                     and f3.sent_at is not null"
                "                     and f3.sent_at > clock.ts - interval '2 days'"
                "               )"
                "           )"
                "       )"
                "     order by f2.created_at, f2.id"
                "     limit 1"
                "     for update of f2 skip locked"
                " ) and c.id = f.customer_id"
                " returning f.id, f.customer_id::text, f.offer_id, f.kind, c.tier_id,"
                " c.name as customer_name, conv.id::text as conversation_id, conv.telegram_chat_id",
                (now, tz, days, tz, start_hour, tz, end_hour),
            ).fetchone()
        return row

    def mark_follow_up_sent(self, follow_up_id: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update follow_ups set sent_at = now() where id = %s",
                (follow_up_id,),
            )

    def clear_follow_up_claimed(self, follow_up_id: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update follow_ups set claimed_at = null where id = %s",
                (follow_up_id,),
            )

    def record_follow_up_send_failure(self, follow_up_id: int) -> bool:
        if follow_up_id in self._follow_up_send_failures:
            return False
        self._follow_up_send_failures.add(follow_up_id)
        return True

    def clear_follow_up_send_failure(self, follow_up_id: int) -> None:
        self._follow_up_send_failures.discard(follow_up_id)

    def offer_for_follow_up(
        self, offer_id: int, tier_id: int, customer_id: str, now: datetime | None = None
    ) -> dict | None:
        with self.pool.connection() as conn:
            offer = conn.execute(
                "select id, sku, discount_pct, starts_at, ends_at, min_completed_orders, active"
                " from offers where id = %s",
                (offer_id,),
            ).fetchone()
            if offer is None:
                return None
            resolved_now = now if now is not None else conn.execute("select now() as now").fetchone()["now"]
            completed_orders = conn.execute(
                "select count(*) as n from orders"
                " where customer_id = %s and status in ('confirmed', 'fulfilled')",
                (customer_id,),
            ).fetchone()["n"]
            product = self.price_and_stock(tier_id, [offer["sku"]], conn, customer_id=customer_id).get(
                offer["sku"]
            )
            if product is None:
                return None
        return {
            "offer": offer,
            "product": product,
            "completed_orders": completed_orders,
            "now": resolved_now,
        }

    def stop_follow_ups(self, follow_up_id: int, chat_id: int) -> bool:
        with self.pool.connection() as conn:
            row = conn.execute(
                "update customers c set follow_ups_stopped_at = coalesce(c.follow_ups_stopped_at, now()),"
                " follow_ups_stopped_by = 'buyer'"
                " from follow_ups f"
                " where f.id = %s"
                " and c.id = f.customer_id"
                " and exists (select 1 from conversations conv where conv.customer_id = c.id and conv.telegram_chat_id = %s)"
                " returning c.id::text",
                (follow_up_id, chat_id),
            ).fetchone()
        return row is not None

    _SEND_NOW_CONV = (
        " left join lateral ("
        " select id, telegram_chat_id from conversations"
        " where customer_id = c.id order by (telegram_chat_id > 0) desc, created_at desc, id desc limit 1"
        " ) conv on true"
    )

    def list_preparing_send_now(self) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(
                "select r.id, r.customer_id::text, c.follow_ups_stopped_at, c.tier_id, c.telegram_user_id,"
                " conv.id::text as conversation_id, conv.telegram_chat_id"
                " from send_now_requests r join customers c on c.id = r.customer_id"
                + self._SEND_NOW_CONV
                + " where r.status = 'preparing' order by r.created_at, r.id",
            ).fetchall()

    def expire_stale_send_now(self, expire_minutes: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update send_now_requests set status = 'refused', refusal = %s"
                " where (status = 'ready' and coalesce(prepared_at, created_at) < now() - make_interval(mins => %s))"
                " or (status = 'confirmed' and coalesce(confirmed_at, prepared_at, created_at) < now() - make_interval(mins => %s))",
                ("This preview expired. Tap Send follow-up now again.", expire_minutes, expire_minutes),
            )

    def release_stuck_sending_send_now(self, stuck_minutes: int) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update send_now_requests set status = 'failed', refusal = %s"
                " where status = 'sending' and coalesce(confirmed_at, created_at) < now() - make_interval(mins => %s)",
                ("The bot stopped while sending. Check the chat before sending again.", stuck_minutes),
            )

    def mark_send_now_ready(self, req_id: int, kind: str, offer_id: int | None, text: str) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update send_now_requests set status = 'ready', kind = %s, offer_id = %s, text = %s, prepared_at = now()"
                " where id = %s and status = 'preparing'",
                (kind, offer_id, text, req_id),
            )

    def mark_send_now_refused(self, req_id: int, refusal: str) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                "update send_now_requests set status = 'refused', refusal = %s, prepared_at = coalesce(prepared_at, now()) where id = %s",
                (refusal, req_id),
            )

    def claim_confirmed_send_now(self) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(
                "update send_now_requests r set status = 'sending' from customers c"
                + self._SEND_NOW_CONV
                + " where r.id = (select r2.id from send_now_requests r2 where r2.status = 'confirmed'"
                " order by r2.confirmed_at, r2.id limit 1 for update of r2 skip locked)"
                " and c.id = r.customer_id"
                " returning r.id, r.customer_id::text, r.kind, r.offer_id, r.text,"
                " c.tier_id, c.follow_ups_stopped_at, c.telegram_user_id,"
                " conv.id::text as conversation_id, conv.telegram_chat_id",
            ).fetchone()

    def insert_sent_follow_up(self, customer_id: str, offer_id: int | None, kind: str, now: datetime | None = None) -> int:
        with self.pool.connection() as conn:
            row = conn.execute(
                "insert into follow_ups (customer_id, offer_id, kind, claimed_at, sent_at)"
                " values (%s::uuid, %s, %s, coalesce(%s::timestamptz, now()), coalesce(%s::timestamptz, now())) returning id",
                (customer_id, offer_id, kind, now, now),
            ).fetchone()
        return row["id"]

    def mark_send_now_sent(self, req_id: int, follow_up_id: int) -> None:
        with self.pool.connection() as conn:
            conn.execute("update send_now_requests set status = 'sent', follow_up_id = %s, sent_at = now() where id = %s", (follow_up_id, req_id))

    def mark_send_now_failed(
        self, req_id: int, follow_up_id: int | None, refusal: str, delete_follow_up: bool = True
    ) -> None:
        with self.pool.connection() as conn:
            with conn.transaction():
                if delete_follow_up and follow_up_id is not None:
                    conn.execute("delete from follow_ups where id = %s", (follow_up_id,))
                kept_id = None if delete_follow_up else follow_up_id
                conn.execute(
                    "update send_now_requests set status = 'failed', refusal = %s, follow_up_id = %s where id = %s",
                    (refusal, kept_id, req_id),
                )

class StockShort(Exception):
    pass


class HoldOrder(Exception):
    pass
