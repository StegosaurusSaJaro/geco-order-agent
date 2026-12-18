import asyncio
import logging

from geco_bot.receipt import order_ref

log = logging.getLogger(__name__)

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


def status_text(order: dict | None) -> str:
    if order is None:
        return NO_ORDER_TEXT
    key = STEP_OUT if order["status"] == "confirmed" and order["out_for_delivery_at"] is not None else order["status"]
    return STATUS_TEXTS.get(key, UNKNOWN_STATUS_TEXT).format(ref=order_ref(order))


async def process_delivery_notices(app, db) -> int:
    sent = 0
    for step in STEPS:
        failed: list[str] = []
        try:
            while (notice := db.claim_due_delivery_notice(step)) is not None:
                try:
                    text = notice_text(step, notice)
                    if notice["telegram_chat_id"] > 0:
                        await app.bot.send_message(chat_id=notice["telegram_chat_id"], text=text)
                    msg_id = db.save_message(notice["conversation_id"], "out", "bot", "text", text)
                    db.link_messages(notice["id"], [msg_id])
                    sent += 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("Failed to send %s notice for order %s", step, notice["id"])
                    failed.append(notice["id"])
        finally:
            for failed_id in failed:
                db.clear_delivery_notice(step, failed_id)
    return sent
