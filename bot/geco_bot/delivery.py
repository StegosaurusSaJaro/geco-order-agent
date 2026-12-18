import asyncio
import logging

import httpx
from telegram.error import TimedOut

from geco_bot.db import PLACED_STATUSES
from geco_bot.receipt import order_ref

log = logging.getLogger(__name__)

UNSENT_TIMEOUTS = (httpx.ConnectTimeout, httpx.PoolTimeout)

STEP_OUT = "out_for_delivery"
STEP_DELIVERED = "delivered"
STEPS = (STEP_OUT, STEP_DELIVERED)

NOTICE_TEXTS = {
    STEP_OUT: "Order #{ref} is out for delivery.",
    STEP_DELIVERED: "Order #{ref} has been delivered.",
}

STATUS_TEXTS = {
    "draft": "Order #{ref} is still a draft and has not been sent to us yet.",
    "needs_review": "Order #{ref} is waiting for our team to check it.",
    "confirmed": "Order #{ref} is confirmed and has not gone out for delivery yet.",
    STEP_OUT: NOTICE_TEXTS[STEP_OUT],
    "fulfilled": NOTICE_TEXTS[STEP_DELIVERED],
    "cancelled": "Order #{ref} was cancelled.",
}
NO_ORDER_TEXT = "You have no orders with us yet."
UNKNOWN_STATUS_TEXT = "Order #{ref} has no delivery update yet."


def notice_text(step: str, order: dict) -> str:
    return NOTICE_TEXTS[step].format(ref=order_ref(order))


def placed_status_text(order: dict | None) -> str | None:
    if order is None or order["status"] not in PLACED_STATUSES:
        return None
    return status_text(order)


def status_text(order: dict | None) -> str:
    if order is None:
        return NO_ORDER_TEXT
    key = STEP_OUT if order["status"] == "confirmed" and order["out_for_delivery_at"] is not None else order["status"]
    return STATUS_TEXTS.get(key, UNKNOWN_STATUS_TEXT).format(ref=order_ref(order))


def _may_have_reached_buyer(exc: Exception) -> bool:
    return isinstance(exc, TimedOut) and not isinstance(exc.__cause__, UNSENT_TIMEOUTS)


async def process_delivery_notices(app, db) -> int:
    sent = 0
    for step in STEPS:
        failed: list[str] = []
        try:
            while (notice := db.claim_due_delivery_notice(step)) is not None:
                text = notice_text(step, notice)
                try:
                    if notice["telegram_chat_id"] > 0:
                        await app.bot.send_message(chat_id=notice["telegram_chat_id"], text=text)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if _may_have_reached_buyer(exc):
                        log.warning("%s notice for order %s timed out after it was sent; not resending", step, notice["id"])
                    elif db.record_delivery_send_failure(step, notice["id"]):
                        log.exception("Failed to send %s notice for order %s; will retry once", step, notice["id"])
                        failed.append(notice["id"])
                        continue
                    else:
                        log.exception("Failed to send %s notice for order %s a second time; not retrying", step, notice["id"])
                        continue
                db.clear_delivery_send_failure(step, notice["id"])
                sent += 1
                try:
                    msg_id = db.save_message(notice["conversation_id"], "out", "bot", "text", text)
                    db.link_messages(notice["id"], [msg_id])
                except Exception:
                    log.exception("Failed to save %s notice message for order %s", step, notice["id"])
        finally:
            for failed_id in failed:
                db.clear_delivery_notice(step, failed_id)
    return sent
