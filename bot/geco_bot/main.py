import asyncio
import contextlib
import functools
import io
import logging
import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.warnings import PTBDeprecationWarning
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError, TimedOut
from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters
from telegram.request import HTTPXRequest

from geco_bot import answers, curator, followups, learning, onboarding, orders
from geco_bot.config import Settings, load_settings
from geco_bot.db import Customer, Database
from geco_bot.reader import Reader, check_lines
from geco_bot.receipt import build_receipt_pdf, order_ref
from geco_bot.screen import FLAGGED_REPLY, load_rules, screen
from geco_bot.team import calc as team_calc, runner as team_runner, store as team_store

log = logging.getLogger(__name__)

UNKNOWN_SENDER = "Sorry, this Telegram account is not registered with Iloilo Superb Mart. Please contact your account manager."
READ_FAILED = "Sorry, I couldn't read that, please try again"
FILES_LATER = "Please type your order as a message for now"
VOICE_MAX_SECONDS = 60
VOICE_DEFAULT_MIME = "audio/ogg"
VOICE_TOO_LONG = "That voice note is too long for me. Please type your order or send a shorter voice note."
VOICE_NO_TEXT = "I could not make out that voice note. Please type your order."
VOICE_SIGN_UP_FIRST = "Please type your message to sign up first. Voice notes work once you are registered."
TELEGRAM_TEXT_LIMIT = 4096
OFFER_LINE_ROOM = 800
CONFIRM_REPLIES = {
    "held": "Our staff will check this order and get back to you.",
    "handled": "This order was already handled.",
}
CANCELLED = "Your order is cancelled."
ALREADY_HANDLED = CONFIRM_REPLIES["handled"]
RECEIPT_UNAVAILABLE = "Receipt is only available for confirmed orders."
RESEND_FILE_REPLY = "Please send the file again"
RESEND_ORDER_REPLY = "Please send your order again so I can build a fresh draft."
REJECT_NOTICE_TEXT = "Sorry, we couldn't accept order {ref}. A member of the Iloilo Superb Mart team will contact you shortly."
OPEN_DRAFT_REMINDER = "You still have an open draft"
CURRENT_DRAFT_HEADING = "Here is your draft:"
NO_MESSAGE_QUESTION = "(Photo or file sent with no message)"
HELP_FALLBACK = "I can help with orders and products. What do you need?"
DRAFT_REMINDER_INTENTS = ("question", "chit-chat")
CODE_WRITTEN_INTENTS = ("order", "follow-up", "price-list", "question")
STALE_DRAFT_REPLY = "This draft has changed. Here is the latest one:"
STALE_EDIT_NOT_SAVED = "Your last change was not saved. Send it again if you still need it."
REFUSED_EDIT_UNCHANGED = "Your draft is unchanged. To change anything else, send that part again."
CURATION_SHUTDOWN_TIMEOUT_SECONDS = curator.CURATION_TIMEOUT_SECONDS + 5
STAFF_ENTRY_RETRY_SECONDS = 300
UNSENT_TIMEOUTS = (httpx.ConnectTimeout, httpx.PoolTimeout)
TELEGRAM_RETRY_WAITS = (0, 0.5, 1)
TELEGRAM_POOL_SIZE = 256
UNSENT_CONNECT_ERRORS = (httpx.ConnectTimeout, httpx.ConnectError)


class RetryingRequest(HTTPXRequest):
    async def do_request(self, *args, **kwargs):
        for wait in TELEGRAM_RETRY_WAITS:
            try:
                return await super().do_request(*args, **kwargs)
            except NetworkError as error:
                if not isinstance(error.__cause__, UNSENT_CONNECT_ERRORS):
                    raise
                await asyncio.sleep(wait)
        return await super().do_request(*args, **kwargs)


def telegram_request() -> HTTPXRequest:
    return RetryingRequest(connection_pool_size=TELEGRAM_POOL_SIZE)


@dataclass
class Reply:
    text: str
    order_id: str | None = None
    show_receipt_button: bool = False
    document: bytes | None = None
    file_name: str | None = None
    reply_markup: object | None = None
    draft_token: str | None = None
    follow_ups: list["Reply"] = field(default_factory=list)


class OrderBot:
    def __init__(
        self,
        db: Database,
        reader: Reader,
        review_threshold: Decimal = Decimal("2000"),
        quantity_factor: Decimal = Decimal("3"),
        quantity_min_history: int = 2,
        flood_max_messages: int = 8,
        flood_window_seconds: int = 60,
        screen_rules: dict | None = None,
        repeat_max_messages: int | None = None,
        business_days: tuple[int, ...] = Settings.business_days,
        business_start_hour: int = Settings.business_start_hour,
        business_end_hour: int = Settings.business_end_hour,
        business_timezone: str = Settings.business_timezone,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.db = db
        self.reader = reader
        self.review_threshold = review_threshold
        self.quantity_factor = quantity_factor
        self.quantity_min_history = quantity_min_history
        self.flood_max_messages = flood_max_messages
        self.flood_window_seconds = flood_window_seconds
        self.screen_rules = screen_rules if screen_rules is not None else load_rules()
        self.repeat_max_messages = Settings.REPEAT_MAX_MESSAGES if repeat_max_messages is None else repeat_max_messages
        self.business_days = business_days
        self.business_start_hour = business_start_hour
        self.business_end_hour = business_end_hour
        self.business_timezone = business_timezone
        self.now_fn = now_fn

    async def _reply_to_text(
        self,
        customer: Customer,
        conversation_id: str,
        inbound_id: str,
        text: str,
        history: list[dict],
        draft: dict | None,
    ) -> Reply:
        try:
            knowledge_entries = self.db.search_knowledge(text)
        except Exception:
            log.exception("Knowledge search failed")
            knowledge_entries = []
        reading = await self.reader.read(
            text,
            history,
            draft=draft,
            known_words=self.db.known_words(customer.id),
            knowledge_entries=knowledge_entries,
        )
        reply = self.compose(
            customer,
            conversation_id,
            reading,
            draft=draft,
            message_id=inbound_id,
            question_text=text,
            knowledge_entries=knowledge_entries,
        )
        self._record_reply(conversation_id, inbound_id, reply)
        return reply

    def _record_reply(self, conversation_id: str, inbound_id: str, reply: Reply):
        outbound_ids = [
            self.db.save_message(conversation_id, "out", "bot", "text", sent.text)
            for sent in (reply, *reply.follow_ups)
        ]
        if reply.order_id:
            self.db.link_messages(reply.order_id, [inbound_id, *outbound_ids])

    def _questions(self, rows: list[dict]) -> list[Reply]:
        questions = []
        for row in rows[: learning.MAX_QUESTIONS]:
            products = [self.reader.catalog_by_sku[sku] for sku in row["offered_skus"]]
            text = learning.question_text(row["question_kind"], row["word"], [p["name"] for p in products])
            questions.append(Reply(text, reply_markup=choice_buttons(row["id"], products)))
        rest = [row["word"] for row in rows[learning.MAX_QUESTIONS :]]
        if rest:
            questions.append(Reply(learning.rest_text(rest)))
        return questions

    async def on_text(
        self,
        user_id: int,
        chat_id: int,
        text: str,
        telegram_message_id=None,
        first_name: str | None = None,
        last_name: str | None = None,
        username: str | None = None,
    ) -> Reply:
        text = learning.without_nul(text)
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is None:
            if chat_id < 0:
                return Reply(onboarding.GROUP_SIGNUP_REPLY)
            signup = self.db.open_signup(user_id)
            outcome = onboarding.handle_text(signup, text)
            if outcome.action == "create":
                telegram_name = " ".join(p for p in (first_name, last_name) if p) or None
                self.db.create_signup(user_id, chat_id, telegram_name, username)
            elif outcome.action == "advance":
                self.db.save_signup_answer(signup["id"], outcome.field, outcome.value, outcome.next_step)
            return Reply(outcome.reply_text, reply_markup=_markup_for(outcome))
        conversation_id = self.db.conversation_id(customer.id, chat_id)
        history = self.db.recent_messages(conversation_id)
        draft = self.db.open_draft(customer.id, conversation_id)
        inbound_id = self.db.save_message(conversation_id, "in", "customer", "text", text, telegram_message_id)
        t0 = time.monotonic()
        recent_count = self.db.recent_inbound_count(conversation_id, self.flood_window_seconds)
        repeat_count = self.db.recent_repeat_count(conversation_id, text, self.flood_window_seconds)
        flagged = screen(
            text,
            recent_count,
            self.screen_rules,
            flood_max=self.flood_max_messages,
            repeat_count=repeat_count,
            repeat_max=self.repeat_max_messages,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        if flagged is not None:
            decision, reason = flagged
            self.db.log_screening(
                user_id,
                decision,
                reason,
                latency_ms,
                message_id=inbound_id,
                conversation_id=conversation_id,
                status="held",
            )
            self.db.save_message(conversation_id, "out", "bot", "text", FLAGGED_REPLY)
            return Reply(FLAGGED_REPLY)
        return await self._reply_to_text(customer, conversation_id, inbound_id, text, history, draft)

    def open_voice(self, user_id: int, chat_id: int) -> tuple[Reply | None, str | None]:
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is None:
            return Reply(onboarding.GROUP_SIGNUP_REPLY if chat_id < 0 else VOICE_SIGN_UP_FIRST), None
        conversation_id = self.db.conversation_id(customer.id, chat_id)
        marker_id = self.db.save_message(conversation_id, "in", "customer", "voice", None)
        recent_count = self.db.recent_inbound_count(conversation_id, self.flood_window_seconds)
        if recent_count > self.flood_max_messages:
            self.db.log_screening(
                user_id,
                "rate_limited",
                f"{recent_count} messages in window",
                0,
                message_id=marker_id,
                conversation_id=conversation_id,
                status="held",
            )
            self.db.save_message(conversation_id, "out", "bot", "text", FLAGGED_REPLY)
            return Reply(FLAGGED_REPLY), None
        return None, marker_id

    async def process_released_flags(self, bot) -> int:
        processed = 0
        while (flag := self.db.claim_released_flag()) is not None:
            try:
                follow_ups = []
                conversation_id = flag["conversation_id"]
                chat_id = flag["telegram_chat_id"]
                if flag["kind"] == "text":
                    customer = Customer(
                        id=flag["customer_id"],
                        name=flag["customer_name"],
                        tier_id=flag["tier_id"],
                    )
                    history = self.db.history_before(conversation_id, flag["created_at"])
                    draft = self.db.open_draft(customer.id, conversation_id)
                    reply = await self._reply_to_text(
                        customer,
                        conversation_id,
                        flag["message_id"],
                        flag["body"] or "",
                        history,
                        draft,
                    )
                    markup = buttons(reply.order_id, reply.draft_token) if reply.order_id and reply.draft_token else None
                    text = reply.text
                    follow_ups = reply.follow_ups
                else:
                    text = RESEND_FILE_REPLY
                    markup = None
                    self.db.save_message(conversation_id, "out", "bot", "text", text)
                if chat_id > 0:
                    await bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)
                    for question in follow_ups:
                        await bot.send_message(chat_id=chat_id, text=question.text, reply_markup=question.reply_markup)
                processed += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Failed to process released flag %s", flag["id"])
        return processed

    def _render_draft(
        self, customer, draft: dict | None, heading: str = orders.DRAFT_HEADING
    ) -> tuple[str, str | None, str | None]:
        if not draft:
            return ALREADY_HANDLED, None, None
        repriced = self.db.reprice_draft(draft["id"], customer.id, customer.tier_id)
        if repriced is None:
            return ALREADY_HANDLED, None, None
        lines = repriced["lines"]
        products = repriced["products"]
        total = repriced["total"]
        removed = repriced["removed"]
        if not lines:
            return join(orders.no_longer_sold_text(removed), RESEND_ORDER_REPLY), None, None
        body = orders.draft_text(
            lines, products, total, [], heading=heading, not_included=self.db.listed_words(draft["id"])
        )
        if removed:
            body = join(body, orders.no_longer_sold_text(removed))
        return body, draft["id"], orders.draft_token(lines)

    def _offer_note(self, customer, order_id: str, reply_length: int) -> str:
        if reply_length + OFFER_LINE_ROOM > TELEGRAM_TEXT_LIMIT:
            return ""
        try:
            mentions = self.db.claim_offer_mentions(customer.id, customer.tier_id, order_id)
            return followups.offer_mention_line(mentions, self.business_timezone)
        except Exception:
            log.exception("could not claim offer mentions for order %s", order_id)
            return ""

    def _asks_about_products(self, reading) -> bool:
        if not getattr(reading, "product_question", None):
            return False
        if reading.intent == "question":
            return True
        return reading.intent in ("order", "follow-up") and any(
            sku in self.reader.catalog_by_sku for sku in reading.product_skus
        )

    def _product_text(self, customer, reading) -> str | None:
        skus = [sku for sku in reading.product_skus if sku in self.reader.catalog_by_sku]
        products = self.db.price_and_stock(customer.tier_id, skus, customer_id=customer.id)
        if not products and reading.intent != "question":
            return None
        return orders.product_text(reading.product_question, skus, products)

    def compose(
        self,
        customer,
        conversation_id,
        reading,
        source: str = "text",
        draft: dict | None = None,
        message_id: str | None = None,
        question_text: str = "",
        knowledge_entries: list[dict] | None = None,
    ) -> Reply:
        if reading is None:
            return Reply(READ_FAILED)
        code_writes = reading.intent in CODE_WRITTEN_INTENTS or reading.edit_draft
        said = "" if code_writes else orders.strip_placeholders(reading.reply).replace(learning.NUL, "").strip()
        outcome = answers.resolve_answer(
            self.db,
            self.reader.catalog_by_sku,
            conversation_id,
            question_text,
            reading,
            knowledge_entries,
        )
        question_with_lines = reading.intent == "question" and bool(reading.lines)
        extra_follow_ups: list[Reply] = []
        resolved_answer = False
        has_draft = bool(draft and draft.get("lines"))
        if outcome.unclear_products:
            said = ""
            unclear_markup = fact_buttons(outcome.fact_name, outcome.unclear_products)
            if (
                reading.intent != "order"
                and not reading.edit_draft
                and reading.intent != "price-list"
                and not question_with_lines
                and not (reading.intent in (*DRAFT_REMINDER_INTENTS, "follow-up") and has_draft)
            ):
                return Reply(outcome.text, reply_markup=unclear_markup)
            extra_follow_ups.append(Reply(outcome.text, reply_markup=unclear_markup))
        elif outcome.text is not None:
            said = outcome.text
            resolved_answer = True
        elif self._asks_about_products(reading):
            product_said = self._product_text(customer, reading)
            if product_said is not None:
                said = product_said
                resolved_answer = True
        if reading.intent == "price-list":
            return Reply(
                join(said, orders.price_list_text(self.db.price_list(customer.tier_id))),
                follow_ups=extra_follow_ups,
            )
        if reading.intent == "follow-up" and not reading.edit_draft and has_draft:
            body, order_id, token = self._render_draft(customer, draft)
            return Reply(join(said, body), order_id, draft_token=token, follow_ups=extra_follow_ups)
        if (
            reading.intent in DRAFT_REMINDER_INTENTS
            and not reading.edit_draft
            and not question_with_lines
            and has_draft
        ):
            body, order_id, token = self._render_draft(customer, draft, heading=OPEN_DRAFT_REMINDER)
            return Reply(join(said, body), order_id, draft_token=token, follow_ups=extra_follow_ups)
        if reading.intent == "follow-up" and not reading.edit_draft and not question_with_lines and not resolved_answer:
            return Reply(
                join(said, orders.no_open_draft_text(self.db.latest_order(customer.id))), follow_ups=extra_follow_ups
            )
        if reading.intent != "order" and not reading.edit_draft and not question_with_lines:
            return Reply(said or HELP_FALLBACK)
        kept, dropped, refused, unknown = sort_lines(reading.lines, self.reader.catalog_by_sku)
        if refused and not resolved_answer:
            said = ""
        refused_edit = bool(refused and reading.edit_draft and draft and draft.get("lines"))
        if refused_edit:
            kept = []
        refused_note = orders.refused_text(refused, self.reader.catalog_by_sku)
        po_number = learning.capped_po_number(reading.po_number)
        products = self.db.price_and_stock(customer.tier_id, [line["sku"] for line in kept], customer_id=customer.id)
        lines, unpriced, total = orders.price_lines(kept, products)
        dropped += unpriced
        if not lines:
            open_order_id = draft["id"] if draft else None
            rows = self.db.log_words(message_id, customer.id, open_order_id, unknown)
            words = self.db.listed_words(open_order_id) if open_order_id else [row["word"] for row in rows]
            if has_draft and not (resolved_answer or refused or unknown or dropped):
                body, order_id, token = self._render_draft(customer, draft, heading=CURRENT_DRAFT_HEADING)
                return Reply(body, order_id, draft_token=token, follow_ups=extra_follow_ups)
            return Reply(
                join(
                    said,
                    "" if refused or resolved_answer else orders.NOTHING_ADDED,
                    refused_note,
                    REFUSED_EDIT_UNCHANGED if refused_edit else "",
                    orders.not_included_text(words),
                    orders.dropped_text(dropped) if dropped else "",
                ),
                follow_ups=[*self._questions(rows), *extra_follow_ups],
            )
        saved = None
        if reading.edit_draft and draft:
            saved = self.db.replace_draft_lines(
                draft["id"],
                customer.id,
                lines,
                total,
                orders.draft_token(draft["lines"]),
                po_number=po_number,
                ordered_words=ordered_words(reading.lines, self.reader.catalog_by_sku, {line["sku"] for line in lines}),
            )
        if saved == "stale":
            latest = self.db.open_draft(customer.id, conversation_id)
            body, order_id, token = self._render_draft(customer, latest, heading=STALE_DRAFT_REPLY)
            answer_text = said if resolved_answer else ""
            return Reply(
                join(answer_text, body, STALE_EDIT_NOT_SAVED),
                order_id,
                draft_token=token,
                follow_ups=extra_follow_ups,
            )
        if saved == "updated":
            order_id = draft["id"]
        else:
            order_id = self.db.create_draft(
                customer.id, conversation_id, lines, total, source=source, po_number=po_number
            )
        rows = self.db.log_words(message_id, customer.id, order_id, unknown)
        removed = (
            orders.removed_note(draft["lines"], lines, self.reader.catalog_by_sku)
            if draft and draft.get("lines")
            else ""
        )
        not_included = self.db.listed_words(order_id)

        def reply_with(offer_note: str) -> str:
            return join(
                said,
                removed,
                orders.draft_text(
                    lines,
                    products,
                    total,
                    dropped,
                    not_included=not_included,
                    refused_note=refused_note,
                    offer_note=offer_note,
                ),
            )

        plain_reply = reply_with("")
        offer_note = self._offer_note(customer, order_id, telegram_length(plain_reply))
        text = reply_with(offer_note)
        if offer_note and telegram_length(text) > TELEGRAM_TEXT_LIMIT:
            text = plain_reply
        return Reply(
            text,
            order_id,
            draft_token=orders.draft_token(lines),
            follow_ups=[*self._questions(rows), *extra_follow_ups],
        )

    async def on_contact(
        self,
        user_id: int,
        chat_id: int,
        phone_number: str,
        contact_user_id: int | None,
    ) -> Reply | None:
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is not None:
            return None
        if chat_id < 0:
            return Reply(onboarding.GROUP_SIGNUP_REPLY)
        signup = self.db.open_signup(user_id)
        outcome = onboarding.handle_contact(signup, user_id, phone_number, contact_user_id)
        if outcome is None:
            return None
        if outcome.action == "advance":
            self.db.save_signup_answer(signup["id"], outcome.field, outcome.value, outcome.next_step)
        return Reply(outcome.reply_text, reply_markup=_markup_for(outcome))

    async def on_signup_button(self, user_id: int, chat_id: int, action: str) -> Reply:
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is not None:
            return Reply(ALREADY_HANDLED)
        if chat_id < 0:
            return Reply(onboarding.GROUP_SIGNUP_REPLY)
        signup = self.db.open_signup(user_id)
        outcome = onboarding.handle_button(signup, action)
        if outcome.action == "submit":
            self.db.submit_signup(signup["id"])
        elif outcome.action == "restart":
            self.db.restart_signup(signup["id"])
        return Reply(outcome.reply_text, reply_markup=_markup_for(outcome))

    async def on_followup_stop(self, follow_up_id: int, chat_id: int) -> Reply | None:
        if self.db.stop_follow_ups(follow_up_id, chat_id):
            return Reply(followups.STOP_REPLY_TEXT)
        return None

    async def on_followup_reorder(self, user_id: int, chat_id: int, follow_up_id: int) -> Reply | None:
        if chat_id <= 0:
            return None
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is None:
            return None
        conversation_id = self.db.existing_conversation_id(customer.id, chat_id)
        if conversation_id is None:
            return None
        outcome = self.db.reorder_last_order(follow_up_id, customer.id, conversation_id, customer.tier_id)
        if outcome is None:
            return None
        pressed_id = self.db.save_message(conversation_id, "in", "customer", "button", followups.REORDER_CALLBACK)
        if outcome["status"] == "no_order":
            reply = Reply(followups.REORDER_NO_ORDER_TEXT)
        elif outcome["status"] == "nothing_sold":
            reply = Reply(
                join(
                    orders.no_longer_sold_text(outcome["removed"]),
                    followups.unit_changed_text(outcome["unit_changed"]),
                    followups.REORDER_NOTHING_SOLD_TEXT,
                )
            )
        else:
            draft = self.db.open_draft(customer.id, conversation_id)
            made_here = draft is not None and draft["id"] == outcome["order_id"]
            heading = followups.REORDER_HEADING if made_here and outcome["status"] == "created" else OPEN_DRAFT_REMINDER
            body, order_id, token = self._render_draft(customer, draft, heading=heading)
            notices = (
                join(orders.no_longer_sold_text(outcome["removed"]), followups.unit_changed_text(outcome["unit_changed"]))
                if made_here
                else ""
            )
            reply = Reply(join(body, notices), order_id, draft_token=token)
        reply_id = self.db.save_message(conversation_id, "out", "bot", "text", reply.text)
        if reply.order_id:
            self.db.link_messages(reply.order_id, [pressed_id, reply_id])
        return reply

    def on_unknown_file(self, user_id: int, chat_id: int) -> Reply:
        if chat_id < 0:
            return Reply(onboarding.GROUP_SIGNUP_REPLY)
        return Reply(onboarding.UNKNOWN_FILE_REPLY)

    async def on_button(
        self, user_id: int, chat_id: int, action: str, order_id: str, token: str | None = None
    ) -> Reply | None:
        customer = self.db.customer_by_telegram_id(user_id)
        if action == learning.WORD_CALLBACK:
            return self._on_word_choice(customer, chat_id, order_id, token)
        if action == answers.FACT_CALLBACK:
            return self._on_fact_choice(customer, chat_id, order_id, token)
        if customer is None:
            return Reply(UNKNOWN_SENDER)
        conversation_id = self.db.conversation_id(customer.id, chat_id)
        pressed_id = self.db.save_message(conversation_id, "in", "customer", "button", action)
        if not self.db.order_belongs_to(order_id, customer.id, conversation_id):
            self.db.save_message(conversation_id, "out", "bot", "text", ALREADY_HANDLED)
            return Reply(ALREADY_HANDLED)
        if action == "confirm":
            outcome = self.db.confirm(
                order_id,
                customer.id,
                self.review_threshold,
                self.quantity_factor,
                self.quantity_min_history,
                expected_token=token or "",
            )
            if outcome == "stale":
                current_draft = self.db.open_draft(customer.id, conversation_id)
                if current_draft and current_draft.get("lines"):
                    body, fresh_order_id, fresh_token = self._render_draft(customer, current_draft)
                    if fresh_order_id is None:
                        text = body
                    else:
                        text = join(STALE_DRAFT_REPLY, body)
                else:
                    fresh_order_id, fresh_token = None, None
                    text = ALREADY_HANDLED
                reply_id = self.db.save_message(conversation_id, "out", "bot", "text", text)
                self.db.link_messages(order_id, [pressed_id, reply_id])
                return Reply(text, fresh_order_id, draft_token=fresh_token)
            if outcome == "confirmed":
                order = self.db.receipt_data(order_id)
                if order is None:
                    raise RuntimeError(f"Missing receipt data for confirmed order {order_id}")
                count = len(order["lines"])
                items = "item" if count == 1 else "items"
                text = (
                    f"Order {order_ref(order)} confirmed\n"
                    f"{count} {items} · Total {orders.money(order['total'])}\n"
                    "Thank you!"
                )
            else:
                text = CONFIRM_REPLIES[outcome]
            if outcome != "handled":
                text = join(text, orders.not_included_text(self.db.listed_words(order_id)))
            reply_id = self.db.save_message(conversation_id, "out", "bot", "text", text)
            self.db.link_messages(order_id, [pressed_id, reply_id])
            return Reply(text, order_id, show_receipt_button=(outcome == "confirmed"))
        if action == "receipt":
            order = self.db.receipt_data(order_id)
            if order is None or order["customer_id"] != customer.id or order["status"] not in ("confirmed", "fulfilled"):
                reply_id = self.db.save_message(conversation_id, "out", "bot", "text", RECEIPT_UNAVAILABLE)
                self.db.link_messages(order_id, [pressed_id, reply_id])
                return Reply(RECEIPT_UNAVAILABLE)
            pdf_bytes = build_receipt_pdf(order)
            file_name = f"receipt-{order_ref(order)}.pdf"
            reply_id = self.db.save_message(
                conversation_id, "out", "bot", "file", None, file_name=file_name, file_mime="application/pdf"
            )
            self.db.link_messages(order_id, [pressed_id, reply_id])
            return Reply("", order_id, show_receipt_button=True, document=pdf_bytes, file_name=file_name)
        text = CANCELLED if self.db.cancel(order_id, customer.id) else ALREADY_HANDLED
        reply_id = self.db.save_message(conversation_id, "out", "bot", "text", text)
        self.db.link_messages(order_id, [pressed_id, reply_id])
        return Reply(text, order_id)

    def _on_word_choice(self, customer, chat_id: int, log_id: str, choice: str | None) -> Reply | None:
        if customer is None or choice is None or not learning.readable_log_id(log_id):
            return None
        conversation_id = self.db.conversation_id(customer.id, chat_id)
        outcome, product, removed = self.db.add_chosen_word(int(log_id), customer, conversation_id, choice)
        if outcome is None:
            return None
        pressed_id = self.db.save_message(conversation_id, "in", "customer", "button", learning.WORD_CALLBACK)
        order_id, token = None, None
        if outcome in ("added", "started"):
            draft = self.db.open_draft(customer.id, conversation_id)
            body, order_id, token = self._render_draft(customer, draft)
            text = join(
                learning.NEW_DRAFT_NOTE if outcome == "started" else "",
                body,
                orders.no_longer_sold_text(removed),
            )
        elif outcome == "ask_amount":
            text = learning.amount_question(product)
        elif outcome == "unavailable":
            text = learning.UNAVAILABLE_REPLY
        elif outcome == "none":
            text = learning.LEFT_OUT_REPLY
        else:
            text = ALREADY_HANDLED
        reply_id = self.db.save_message(conversation_id, "out", "bot", "text", text)
        if order_id:
            self.db.link_messages(order_id, [pressed_id, reply_id])
        return Reply(text, order_id, draft_token=token)

    def _on_fact_choice(self, customer, chat_id: int, fact_name: str, choice: str | None) -> Reply | None:
        if customer is None or fact_name not in answers.FOOD_SAFETY_FACTS or choice is None:
            return None
        if choice != learning.NONE_CHOICE and choice not in self.reader.catalog_by_sku:
            return None
        conversation_id = self.db.existing_conversation_id(customer.id, chat_id)
        if conversation_id is None:
            return None
        self.db.save_message(conversation_id, "in", "customer", "button", answers.FACT_CALLBACK)
        if choice == learning.NONE_CHOICE:
            text = answers.UNKNOWN_REPLY
            self.db.open_question(
                conversation_id,
                "",
                "product_fact",
                sku=None,
                fact=fact_name,
                food_safety=True,
            )
        else:
            product = self.reader.catalog_by_sku[choice]
            value = self.db.product_fact(choice, fact_name)
            text = answers.fact_reply(product["name"], fact_name, value)
            if value not in ("yes", "no"):
                self.db.open_question(
                    conversation_id,
                    "",
                    "product_fact",
                    sku=choice,
                    fact=fact_name,
                    food_safety=True,
                )
        self.db.save_message(conversation_id, "out", "bot", "text", text)
        return Reply(text)

    async def on_file(
        self,
        user_id: int,
        chat_id: int,
        kind: str,
        caption: str | None,
        file_name: str | None,
        file_mime: str | None,
        file_bytes: bytes,
        telegram_message_id=None,
    ) -> Reply:
        caption = learning.without_nul(caption)
        customer = self.db.customer_by_telegram_id(user_id)
        if customer is None:
            return self.on_unknown_file(user_id, chat_id)
        conversation_id = self.db.conversation_id(customer.id, chat_id)
        history = self.db.recent_messages(conversation_id)
        draft = self.db.open_draft(customer.id, conversation_id)
        inbound_id = self.db.save_message(
            conversation_id, "in", "customer", kind, caption, telegram_message_id, file_name, file_mime
        )
        t0 = time.monotonic()
        recent_count = self.db.recent_inbound_count(conversation_id, self.flood_window_seconds)
        latency_ms = int((time.monotonic() - t0) * 1000)
        if recent_count > self.flood_max_messages:
            self.db.log_screening(
                user_id,
                "rate_limited",
                f"{recent_count} messages in window",
                latency_ms,
                message_id=inbound_id,
                conversation_id=conversation_id,
                status="held",
            )
            self.db.save_message(conversation_id, "out", "bot", "text", FLAGGED_REPLY)
            return Reply(FLAGGED_REPLY)
        source = file_source(kind, file_name, file_mime)
        if source is None:
            self.db.save_message(conversation_id, "out", "bot", "text", READ_FAILED)
            return Reply(READ_FAILED)
        reading = await self.reader.read(
            caption or "",
            history,
            file_bytes=file_bytes,
            file_mime=file_mime,
            file_name=file_name,
            draft=draft,
            known_words=self.db.known_words(customer.id),
        )
        reply = self.compose(
            customer,
            conversation_id,
            reading,
            source=source,
            draft=draft,
            message_id=inbound_id,
            question_text=caption or (NO_MESSAGE_QUESTION if reading and reading.intent == "question" else ""),
        )
        self._record_reply(conversation_id, inbound_id, reply)
        return reply


def file_source(kind: str, file_name: str | None, file_mime: str | None) -> str | None:
    if kind == "photo" or (file_mime or "").startswith("image/") or (file_name or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "photo"
    if file_mime == "application/pdf" or (file_name or "").lower().endswith(".pdf"):
        return "pdf"
    if file_mime == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" or (file_name or "").lower().endswith(".xlsx"):
        return "xlsx"
    if file_mime == "application/vnd.ms-excel" or (file_name or "").lower().endswith(".xls"):
        return "xls"
    return None


def sort_lines(lines, catalog_by_sku: dict[str, dict]) -> tuple[list[dict], list[str], list[dict], list[dict]]:
    kept, dropped, refused, unknown = [], [], [], []
    for line in lines:
        item = learning.unknown_item(line, catalog_by_sku)
        if item:
            unknown.append(item)
            continue
        good, bad, wrong_unit = check_lines([line], catalog_by_sku)
        kept += good
        dropped += bad
        refused += wrong_unit
    return kept, dropped, refused, unknown


def ordered_words(lines, catalog_by_sku: dict[str, dict], priced_skus: set[str]) -> frozenset[str]:
    words = set()
    for line in lines:
        if line.sku in priced_skus and learning.unknown_item(line, catalog_by_sku) is None:
            if check_lines([line], catalog_by_sku)[0]:
                words.add(learning.normalize_word(learning.capped_text(line.product_words)))
    words.discard("")
    return frozenset(words)


def _product_choice_markup(products: list[dict], callback_fn, none_label: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(f"{p['name']} ({p['unit_name']})", callback_data=callback_fn(p["sku"]))]
        for p in products
    ]
    rows.append([InlineKeyboardButton(none_label, callback_data=callback_fn(learning.NONE_CHOICE))])
    return InlineKeyboardMarkup(rows)


def choice_buttons(log_id: int, products: list[dict]) -> InlineKeyboardMarkup:
    return _product_choice_markup(
        products, lambda choice: learning.choice_data(log_id, choice), learning.LEAVE_OUT_LABEL
    )


def fact_buttons(fact_name: str, products: list[dict]) -> InlineKeyboardMarkup:
    return _product_choice_markup(
        products, lambda choice: f"{answers.FACT_CALLBACK}:{fact_name}:{choice}", learning.NONE_LABEL
    )


def telegram_length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def join(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def buttons(order_id: str, draft_token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Confirm", callback_data=f"confirm:{order_id}:{draft_token}"),
        InlineKeyboardButton("Cancel", callback_data=f"cancel:{order_id}"),
    ]])


def receipt_button(order_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Get receipt", callback_data=f"receipt:{order_id}"),
    ]])


def phone_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton("Share my number", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def signup_review_buttons() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Submit", callback_data="signup:submit"),
        InlineKeyboardButton("Start over", callback_data="signup:restart"),
    ]])


def _markup_for(outcome: onboarding.StepOutcome) -> object | None:
    if outcome.keyboard == "phone":
        return phone_keyboard()
    if outcome.keyboard == "remove":
        return ReplyKeyboardRemove()
    if outcome.keyboard == "review":
        return signup_review_buttons()
    return None


async def process_receipts(app: Application, db: Database) -> int:
    sent = 0
    failed: list[str] = []
    try:
        while (order_id := db.claim_due_receipt_order()) is not None:
            try:
                order = db.receipt_data(order_id)
                if order is None:
                    continue
                pdf_bytes = build_receipt_pdf(order)
                file_name = f"receipt-{order_ref(order)}.pdf"
                if order["telegram_chat_id"] > 0:
                    await app.bot.send_document(
                        chat_id=order["telegram_chat_id"],
                        document=io.BytesIO(pdf_bytes),
                        filename=file_name,
                        reply_markup=receipt_button(order_id),
                    )
                msg_id = db.save_message(
                    order["conversation_id"],
                    "out",
                    "bot",
                    "file",
                    None,
                    file_name=file_name,
                    file_mime="application/pdf",
                )
                db.link_messages(order_id, [msg_id])
                sent += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Failed to send receipt for order %s", order_id)
                failed.append(order_id)
    finally:
        for failed_id in failed:
            db.clear_receipt_sent(failed_id)
    return sent


async def process_signup_notices(app: Application, db: Database) -> int:
    sent = 0
    failed: list[int] = []
    try:
        while (notice := db.claim_due_signup_notice()) is not None:
            try:
                text = onboarding.format_notice(notice)
                if notice["telegram_chat_id"] > 0:
                    await app.bot.send_message(chat_id=notice["telegram_chat_id"], text=text)
                sent += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Failed to send signup notice %s", notice["id"])
                failed.append(notice["id"])
    finally:
        for failed_id in failed:
            db.clear_signup_notice(failed_id)
    return sent


async def process_reject_notices(app: Application, db: Database) -> int:
    sent = 0
    failed: list[str] = []
    try:
        while (notice := db.claim_due_reject_notice()) is not None:
            try:
                text = REJECT_NOTICE_TEXT.format(ref=order_ref(notice))
                if notice["telegram_chat_id"] > 0:
                    await app.bot.send_message(chat_id=notice["telegram_chat_id"], text=text)
                msg_id = db.save_message(notice["conversation_id"], "out", "bot", "text", text)
                db.link_messages(notice["id"], [msg_id])
                sent += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Failed to send reject notice for order %s", notice["id"])
                failed.append(notice["id"])
    finally:
        for failed_id in failed:
            db.clear_reject_notice(failed_id)
    return sent


async def _run_curation(
    db: Database,
    item: dict,
    *,
    model: str,
    ai_fn,
    curating_ids: set[int] | None = None,
    staff_added: bool = False,
) -> None:
    try:
        await curator.curate_answer(db, item, model=model, ai_fn=ai_fn, staff_added=staff_added)
        if staff_added:
            db.mark_staff_entry_curated(item["id"])
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Failed to curate answer for question %s", item["id"])
    finally:
        if curating_ids is not None:
            curating_ids.discard(item["id"])


def _has_pending_curation(app: Application) -> bool:
    bot_data = getattr(app, "bot_data", None)
    if not isinstance(bot_data, dict):
        return False
    pending = bot_data.get("pending_curations")
    return bool(pending) and any(not task.done() for task in pending)


def _schedule_curation(
    app: Application, db: Database, item: dict, *, model: str, ai_fn, staff_added: bool = False
) -> None:
    bot_data = getattr(app, "bot_data", None)
    if isinstance(bot_data, dict):
        pending = bot_data.setdefault("pending_curations", set())
        curating_ids = bot_data.setdefault("curating_question_ids", set())
    else:
        pending = None
        curating_ids = None
    question_id = item["id"]
    if curating_ids is not None and question_id in curating_ids:
        return
    if curating_ids is not None:
        curating_ids.add(question_id)
    task = asyncio.create_task(
        _run_curation(
            db,
            item,
            model=model,
            ai_fn=ai_fn,
            curating_ids=curating_ids,
            staff_added=staff_added,
        )
    )
    if pending is not None:
        pending.add(task)
        task.add_done_callback(pending.discard)


def _may_have_reached_buyer(exc: Exception) -> bool:
    return isinstance(exc, TimedOut) and not isinstance(exc.__cause__, UNSENT_TIMEOUTS)


async def process_answers(
    app: Application,
    db: Database,
    *,
    model: str = "gemini-3.5-flash-lite",
    ai_fn=None,
) -> int:
    if _has_pending_curation(app):
        return 0
    handled = 0
    while (item := db.claim_due_answer()) is not None:
        handled += 1
        if item.get("kind") == "policy":
            _schedule_curation(app, db, item, model=model, ai_fn=ai_fn)
            return handled
    item = db.claim_staff_entry(STAFF_ENTRY_RETRY_SECONDS)
    if item is not None:
        _schedule_curation(app, db, item, model=model, ai_fn=ai_fn, staff_added=True)
    return handled


async def process_follow_ups(app: Application, db: Database, now_settings=None, now: datetime | None = None) -> int:
    sent = 0
    failed: list[str] = []
    tz_name = now_settings.business_timezone if now_settings is not None else Settings.business_timezone
    try:
        while (item := db.claim_due_follow_up(now_settings, now=now)) is not None:
            if item["kind"] == "reminder":
                text = followups.reminder_text()
            elif item["kind"] == "offer":
                ctx = (
                    db.offer_for_follow_up(item["offer_id"], item["tier_id"], item["customer_id"], now=now)
                    if item.get("offer_id") is not None
                    else None
                )
                text = followups.offer_text(ctx, tz_name=tz_name) if ctx is not None else None
                if text is None:
                    log.info("Follow-up %s offer is no longer valid; skipping", item["id"])
                    continue
            else:
                log.warning("Unknown follow-up kind %r for %s; skipping", item.get("kind"), item.get("id"))
                continue
            if not item.get("telegram_chat_id") or item["telegram_chat_id"] <= 0:
                log.info("Follow-up %s has no deliverable chat (%r); skipping", item["id"], item.get("telegram_chat_id"))
                continue
            try:
                await app.bot.send_message(
                    chat_id=item["telegram_chat_id"],
                    text=text,
                    reply_markup=followups.follow_up_markup(item["kind"], item["id"]),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if _may_have_reached_buyer(exc):
                    log.warning("Follow-up %s timed out after it was sent; not resending", item["id"])
                elif db.record_follow_up_send_failure(item["id"]):
                    log.exception("Failed to send follow-up %s; will retry once", item["id"])
                    failed.append(item["id"])
                    continue
                else:
                    log.exception("Failed to send follow-up %s a second time; not retrying", item["id"])
                    continue
            db.clear_follow_up_send_failure(item["id"])
            db.mark_follow_up_sent(item["id"])
            sent += 1
            if item.get("conversation_id"):
                try:
                    db.save_message(item["conversation_id"], "out", "bot", "text", text)
                except Exception:
                    log.exception("Failed to save follow-up message for %s", item["id"])
    finally:
        for failed_id in failed:
            db.clear_follow_up_claimed(failed_id)
    return sent


SEND_NOW_STUCK_MINUTES = 10
SEND_NOW_EXPIRE_MINUTES = 15


def _send_now_offer_problem(
    buyer: team_calc.BuyerRecord,
    offer: team_calc.OfferRule,
    product: team_calc.ProductStock | None,
    tier_price: Decimal | None,
    events: list[team_calc.EventWindow] | tuple[team_calc.EventWindow, ...],
    as_of,
    resolved_now: datetime,
) -> str | None:
    if not offer.active:
        return "offer is inactive"
    if offer.starts_at > resolved_now or offer.ends_at < resolved_now:
        return "offer is not valid now"
    if offer.sku not in buyer.bought_skus:
        return "buyer does not buy this product"
    if buyer.completed_orders < offer.min_completed_orders:
        return "buyer has too few completed orders"
    if product is None or product.cost is None or tier_price is None:
        return "missing product cost or tier price"
    floor = team_calc.price_floor(product.cost)
    discounted = team_calc.discounted_price(tier_price, offer.discount_pct)
    if discounted < floor:
        return "price would be below cost plus 5%"
    exp = team_calc.expected_sales(product, events, as_of)
    if product.stock_qty + product.on_the_way_qty < exp and (
        product.supplier_days is None or product.supplier_days > team_calc.DAYS_IN_WEEK
    ):
        return "product will run out before new stock arrives"
    return None


def _send_now_refusal(item: dict) -> str | None:
    if item["follow_ups_stopped_at"] is not None:
        return "This Buyer tapped Stop. The bot won't message them."
    if item.get("telegram_user_id") is None or not item.get("telegram_chat_id") or item["telegram_chat_id"] <= 0:
        return "This Buyer has no chat the bot can reach yet."
    return None


def _start_send_now_pass(db: Database) -> None:
    db.expire_stale_send_now(SEND_NOW_EXPIRE_MINUTES)
    db.release_stuck_sending_send_now(SEND_NOW_STUCK_MINUTES)


def _render_send_now_message(
    db: Database,
    inputs: team_store.TeamInputs,
    customer_id: str,
    tz_name: str,
    now: datetime | None,
) -> tuple[str, int | None, str]:
    resolved_now = now or datetime.now(ZoneInfo(tz_name))
    as_of = resolved_now.astimezone(ZoneInfo(tz_name)).date()
    buyer = next((b for b in inputs.buyers if b.customer_id == customer_id), None)
    if buyer is not None:
        products_by_sku = {p.sku: p for p in inputs.products}
        passing = [
            o
            for o in inputs.offers
            if _send_now_offer_problem(
                buyer,
                o,
                products_by_sku.get(o.sku),
                inputs.tier_prices.get((buyer.tier_id, o.sku)),
                inputs.events,
                as_of,
                resolved_now,
            )
            is None
        ]
        passing.sort(key=lambda o: (o.discount_pct, -o.id), reverse=True)
        for o in passing:
            ctx = db.offer_for_follow_up(o.id, buyer.tier_id, customer_id, now=now)
            text = followups.offer_text(ctx, tz_name=tz_name) if ctx is not None else None
            if text is not None:
                return ("offer", o.id, text)
    return ("reminder", None, followups.reminder_text())


async def process_send_now(
    app: Application, db: Database, now_settings=None, now: datetime | None = None
) -> int:
    sent = 0
    tz_name = now_settings.business_timezone if now_settings is not None else Settings.business_timezone
    resolved_now = now or datetime.now(ZoneInfo(tz_name))
    as_of = resolved_now.astimezone(ZoneInfo(tz_name)).date()
    inputs: team_store.TeamInputs | None = None

    await asyncio.to_thread(_start_send_now_pass, db)
    preparing = await asyncio.to_thread(db.list_preparing_send_now)
    for item in preparing:
        refusal = _send_now_refusal(item)
        if refusal is not None:
            await asyncio.to_thread(db.mark_send_now_refused, item["id"], refusal)
            continue
        if inputs is None:
            inputs = await asyncio.to_thread(team_store.load_team_inputs, db, as_of)
        kind, offer_id, text = await asyncio.to_thread(
            _render_send_now_message, db, inputs, item["customer_id"], tz_name, now
        )
        await asyncio.to_thread(db.mark_send_now_ready, item["id"], kind, offer_id, text)

    while (item := await asyncio.to_thread(db.claim_confirmed_send_now)) is not None:
        follow_up_id: int | None = None
        send_attempted = False
        try:
            refusal = _send_now_refusal(item)
            if refusal is not None:
                await asyncio.to_thread(db.mark_send_now_refused, item["id"], refusal)
                continue
            if inputs is None:
                inputs = await asyncio.to_thread(team_store.load_team_inputs, db, as_of)
            kind, offer_id, rendered = await asyncio.to_thread(
                _render_send_now_message, db, inputs, item["customer_id"], tz_name, now
            )
            if rendered != item["text"]:
                await asyncio.to_thread(
                    db.mark_send_now_refused, item["id"], "The offer changed. Open the preview again."
                )
                continue
            follow_up_id = await asyncio.to_thread(
                db.insert_sent_follow_up, item["customer_id"], item["offer_id"], item["kind"], now=now
            )
            send_attempted = True
            try:
                await app.bot.send_message(
                    chat_id=item["telegram_chat_id"],
                    text=item["text"],
                    reply_markup=followups.follow_up_markup(item["kind"], follow_up_id),
                )
            except (BadRequest, Forbidden):
                log.exception("Telegram rejected send-now %s", item["id"])
                await asyncio.to_thread(
                    db.mark_send_now_failed,
                    item["id"],
                    follow_up_id,
                    "Telegram did not accept the message.",
                    delete_follow_up=True,
                )
                continue
            if item.get("conversation_id"):
                try:
                    await asyncio.to_thread(
                        db.save_message, item["conversation_id"], "out", "bot", "text", item["text"]
                    )
                except Exception:
                    log.exception("Failed to save send-now message for %s", item["id"])
            await asyncio.to_thread(db.mark_send_now_sent, item["id"], follow_up_id)
            sent += 1
        except asyncio.CancelledError:
            await asyncio.to_thread(
                db.mark_send_now_failed,
                item["id"],
                follow_up_id,
                "Telegram did not confirm the message. Check the chat before sending again.",
                delete_follow_up=not send_attempted,
            )
            raise
        except Exception:
            log.exception("Failed to send send-now %s", item["id"])
            await asyncio.to_thread(
                db.mark_send_now_failed,
                item["id"],
                follow_up_id,
                "Telegram did not confirm the message. Check the chat before sending again."
                if send_attempted
                else "Telegram did not accept the message.",
                delete_follow_up=not send_attempted,
            )
    return sent


def voice_seconds(voice) -> float | None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PTBDeprecationWarning)
        duration = voice.duration
    if isinstance(duration, timedelta):
        return duration.total_seconds()
    return duration


def voice_too_long(duration_seconds: float | None) -> bool:
    return duration_seconds is None or duration_seconds > VOICE_MAX_SECONDS


def build_app(token: str, bot: OrderBot, poll_seconds: float = 5.0, team_seconds: float = 5.0, question_seconds: float = 1.0) -> Application:
    async def answer_text(msg, user, text: str):
        reply = await bot.on_text(
            user.id,
            msg.chat_id,
            text,
            msg.message_id,
            first_name=user.first_name,
            last_name=user.last_name,
            username=user.username,
        )
        markup = (
            reply.reply_markup
            if reply.reply_markup is not None
            else (buttons(reply.order_id, reply.draft_token) if reply.order_id and reply.draft_token else None)
        )
        await msg.reply_text(reply.text, reply_markup=markup)
        await send_follow_ups(msg, reply)

    async def text_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        user = update.effective_user
        if msg is None or user is None or msg.text is None:
            return
        await answer_text(msg, user, msg.text)

    async def voice_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        user = update.effective_user
        if msg is None or user is None or msg.voice is None:
            return
        refusal, marker_id = bot.open_voice(user.id, msg.chat_id)
        if refusal is not None:
            await msg.reply_text(refusal.text)
            return
        if voice_too_long(voice_seconds(msg.voice)):
            await msg.reply_text(VOICE_TOO_LONG)
            return
        try:
            tg_file = await msg.voice.get_file()
            audio = bytes(await tg_file.download_as_bytearray())
            transcript = await bot.reader.transcribe(audio, msg.voice.mime_type or VOICE_DEFAULT_MIME)
        except Exception:
            log.exception("Voice note could not be read")
            transcript = ""
        transcript = transcript[:TELEGRAM_TEXT_LIMIT].strip()
        if not transcript:
            await msg.reply_text(VOICE_NO_TEXT)
            return
        bot.db.delete_message(marker_id)
        await answer_text(msg, user, transcript)

    async def contact_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        user = update.effective_user
        if msg is None or user is None or msg.contact is None:
            return
        contact = msg.contact
        reply = await bot.on_contact(
            user.id,
            msg.chat_id,
            contact.phone_number,
            contact.user_id,
        )
        if reply is not None:
            await msg.reply_text(reply.text, reply_markup=reply.reply_markup)

    async def button_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user = update.effective_user
        if query is None or query.message is None or user is None or not query.data:
            return
        with contextlib.suppress(TelegramError):
            await query.answer()
        parts = query.data.split(":")
        action = parts[0]
        order_id = parts[1]
        token = ":".join(parts[2:]) or None
        reply = await bot.on_button(user.id, query.message.chat_id, action, order_id, token=token)
        if reply is None:
            return
        with contextlib.suppress(TelegramError):
            await query.edit_message_reply_markup(reply_markup=None)
        if reply.document is not None:
            if query.message.chat_id > 0:
                await query.message.reply_document(
                    document=io.BytesIO(reply.document),
                    filename=reply.file_name,
                )
        else:
            await query.message.reply_text(
                reply.text,
                reply_markup=(
                    receipt_button(order_id)
                    if reply.show_receipt_button
                    else (buttons(reply.order_id, reply.draft_token) if reply.order_id and reply.draft_token else None)
                ),
            )

    async def signup_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user = update.effective_user
        if query is None or query.message is None or user is None or not query.data:
            return
        with contextlib.suppress(TelegramError):
            await query.answer()
        action = query.data.split(":", 1)[1]
        reply = await bot.on_signup_button(user.id, query.message.chat_id, action)
        with contextlib.suppress(TelegramError):
            await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(reply.text, reply_markup=reply.reply_markup)

    async def followup_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user = update.effective_user
        if query is None or query.message is None or user is None or not query.data:
            return
        with contextlib.suppress(TelegramError):
            await query.answer()
        parts = query.data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            return
        reply = await bot.on_followup_stop(int(parts[2]), query.message.chat_id)
        if reply is None:
            return
        with contextlib.suppress(TelegramError):
            await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(reply.text)

    async def reorder_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        user = update.effective_user
        if query is None or query.message is None or user is None or not query.data:
            return
        with contextlib.suppress(TelegramError):
            await query.answer()
        parts = query.data.split(":")
        if len(parts) != 3 or not parts[2].isdigit():
            return
        reply = await bot.on_followup_reorder(user.id, query.message.chat_id, int(parts[2]))
        if reply is None:
            return
        await query.message.reply_text(
            reply.text,
            reply_markup=buttons(reply.order_id, reply.draft_token) if reply.order_id and reply.draft_token else None,
        )

    async def file_handler(update: Update, _ctx: ContextTypes.DEFAULT_TYPE):
        msg = update.effective_message
        user = update.effective_user
        if msg is None or user is None:
            return
        user_id = user.id
        if bot.db.customer_by_telegram_id(user_id) is None:
            reply = bot.on_unknown_file(user_id, msg.chat_id)
            await msg.reply_text(reply.text, reply_markup=reply.reply_markup)
            return
        if msg.document:
            doc = msg.document
            kind = "file"
            tg_file = await doc.get_file()
            file_name = doc.file_name
            file_mime = doc.mime_type
        elif msg.photo:
            kind = "photo"
            tg_file = await msg.photo[-1].get_file()
            file_name = None
            file_mime = "image/jpeg"
        else:
            return
        file_bytes = bytes(await tg_file.download_as_bytearray())
        reply = await bot.on_file(
            user_id, msg.chat_id, kind, msg.caption, file_name, file_mime, file_bytes, msg.message_id
        )
        await msg.reply_text(
            reply.text,
            reply_markup=buttons(reply.order_id, reply.draft_token) if reply.order_id and reply.draft_token else None,
        )
        await send_follow_ups(msg, reply)

    async def send_follow_ups(msg, reply: Reply):
        for question in reply.follow_ups:
            await msg.reply_text(question.text, reply_markup=question.reply_markup)

    async def poll_loop(application: Application):
        while True:
            try:
                await process_receipts(application, bot.db)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Receipt poll failed")
            try:
                await bot.process_released_flags(application.bot)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Released flag poll failed")
            try:
                await process_signup_notices(application, bot.db)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Signup notice poll failed")
            try:
                await process_reject_notices(application, bot.db)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Reject notice poll failed")
            try:
                await process_answers(application, bot.db, model=bot.reader.models[0])
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Answer poll failed")
            try:
                await process_follow_ups(application, bot.db, bot)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Follow-up poll failed")
            try:
                await process_send_now(application, bot.db, bot)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Send-now poll failed")
            try:
                bot.db.delete_stale_words(learning.WORD_LOG_RETENTION_DAYS)
            except Exception:
                log.exception("Word log clean-up failed")
            await asyncio.sleep(poll_seconds)

    stop_event = threading.Event()
    active_pass: asyncio.Future | None = None
    active_question: asyncio.Future | None = None

    async def team_loop(application: Application):
        nonlocal active_pass
        try:
            await asyncio.to_thread(team_store.requeue_running_jobs, bot.db)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Team requeue failed")
        while not stop_event.is_set():
            try:
                now = bot.now_fn() if bot.now_fn is not None else None
                loop = asyncio.get_running_loop()
                active_pass = loop.run_in_executor(
                    None,
                    functools.partial(
                        team_runner.run_team_pass,
                        bot.db,
                        now,
                        bot.business_days,
                        bot.business_start_hour,
                        bot.business_end_hour,
                        bot.business_timezone,
                        stop_event=stop_event,
                    ),
                )
                await asyncio.shield(active_pass)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Team pass failed")
            finally:
                if active_pass is not None and active_pass.done():
                    active_pass = None
            if stop_event.is_set():
                break
            await asyncio.sleep(team_seconds)

    async def question_loop(application: Application):
        nonlocal active_question
        while not stop_event.is_set():
            answered = None
            try:
                now = bot.now_fn() if bot.now_fn is not None else None
                loop = asyncio.get_running_loop()
                active_question = loop.run_in_executor(
                    None,
                    functools.partial(team_runner.answer_next_question, bot.db, now, bot.business_timezone),
                )
                answered = await asyncio.shield(active_question)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Question pass failed")
            finally:
                if active_question is not None and active_question.done():
                    active_question = None
            if stop_event.is_set():
                break
            if answered is None:
                await asyncio.sleep(question_seconds)

    async def post_init(application: Application):
        stop_event.clear()
        application.bot_data["pending_curations"] = set()
        application.bot_data["curating_question_ids"] = set()
        application.bot_data["receipt_task"] = asyncio.create_task(poll_loop(application))
        application.bot_data["team_task"] = asyncio.create_task(team_loop(application))
        application.bot_data["question_task"] = asyncio.create_task(question_loop(application))

    async def _stop_task(task: asyncio.Task | None) -> None:
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _stop_curations(pending: set[asyncio.Task] | None) -> None:
        if not pending:
            return
        tasks = [task for task in list(pending) if not task.done()]
        if not tasks:
            return
        _, remaining = await asyncio.wait(tasks, timeout=CURATION_SHUTDOWN_TIMEOUT_SECONDS)
        for task in remaining:
            task.cancel()
        if remaining:
            await asyncio.gather(*remaining, return_exceptions=True)

    async def post_shutdown(application: Application):
        stop_event.set()
        receipt_task = application.bot_data.pop("receipt_task", None)
        pending_curations = application.bot_data.pop("pending_curations", None)
        application.bot_data.pop("curating_question_ids", None)
        team_task = application.bot_data.pop("team_task", None)
        question_task = application.bot_data.pop("question_task", None)
        try:
            await _stop_task(receipt_task)
        finally:
            try:
                await _stop_curations(pending_curations)
            finally:
                try:
                    await _stop_task(team_task)
                    await _stop_task(question_task)
                finally:
                    wait_finished = True
                    try:
                        if active_pass is not None and not active_pass.done():
                            await asyncio.wait_for(asyncio.shield(active_pass), timeout=30.0)
                        if active_question is not None and not active_question.done():
                            await asyncio.wait_for(asyncio.shield(active_question), timeout=30.0)
                    except (asyncio.TimeoutError, Exception):
                        wait_finished = False
                        log.exception("Team pass shutdown wait failed")
                    finally:
                        if wait_finished:
                            try:
                                await asyncio.to_thread(team_store.requeue_running_jobs, bot.db)
                            except Exception:
                                log.exception("Team shutdown requeue failed")

    not_edited = ~filters.UpdateType.EDITED
    app = Application.builder().token(token).request(telegram_request()).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(MessageHandler(filters.TEXT & not_edited, text_handler))
    app.add_handler(MessageHandler(filters.CONTACT & not_edited, contact_handler))
    app.add_handler(CallbackQueryHandler(button_handler, pattern=r"^(confirm|cancel|receipt):"))
    app.add_handler(CallbackQueryHandler(signup_handler, pattern=r"^signup:(submit|restart)$"))
    app.add_handler(MessageHandler(filters.VOICE & not_edited, voice_handler))
    app.add_handler(CallbackQueryHandler(button_handler, pattern=f"^{learning.WORD_CALLBACK}:"))
    app.add_handler(CallbackQueryHandler(button_handler, pattern=f"^{answers.FACT_CALLBACK}:"))
    app.add_handler(CallbackQueryHandler(reorder_handler, pattern=rf"^{followups.REORDER_CALLBACK}:\d+$"))
    app.add_handler(CallbackQueryHandler(followup_handler, pattern=rf"^{followups.STOP_CALLBACK}:\d+$"))
    app.add_handler(MessageHandler((filters.Document.ALL | filters.PHOTO) & not_edited, file_handler))
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    db = Database(settings.db_url)
    reader = Reader(db.catalog(), db.unit_codes(), settings.model, settings.fallback_model)
    build_app(
        settings.telegram_bot_token,
        OrderBot(
            db,
            reader,
            settings.review_threshold_usd,
            settings.quantity_factor,
            settings.quantity_min_history,
            settings.FLOOD_MAX_MESSAGES,
            settings.FLOOD_WINDOW_SECONDS,
            repeat_max_messages=settings.REPEAT_MAX_MESSAGES,
            business_days=settings.business_days,
            business_start_hour=settings.business_start_hour,
            business_end_hour=settings.business_end_hour,
            business_timezone=settings.business_timezone,
        ),
        poll_seconds=settings.poll_seconds,
        team_seconds=settings.team_seconds,
        question_seconds=settings.question_seconds,
    ).run_polling()


if __name__ == "__main__":
    main()
