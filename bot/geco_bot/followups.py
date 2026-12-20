from decimal import Decimal
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from geco_bot import offers
from geco_bot.orders import money
from geco_bot.config import Settings

STOP_CALLBACK = "followup:stop"
STOP_BUTTON_TEXT = "Stop messages"
STOP_REPLY_TEXT = "You won't get these messages any more."
REORDER_CALLBACK = "followup:reorder"
REORDER_BUTTON_TEXT = "Same as last time"
REORDER_NO_ORDER_TEXT = "You don't have an earlier order to repeat yet. Send your order here any time."
REORDER_NOTHING_SOLD_TEXT = "None of the products on your last order are available now. Send your order here any time."
REORDER_HEADING = "Here is your last order at today's prices. Check it, then tap Confirm."


def unit_changed_text(changed: list[tuple[str, str]]) -> str:
    return "\n".join(f"We sell {name} by the {unit_name.lower()} now, so I left it out." for name, unit_name in changed)


def stop_callback(follow_up_id: int) -> str:
    return f"{STOP_CALLBACK}:{follow_up_id}"


def reorder_callback(follow_up_id: int) -> str:
    return f"{REORDER_CALLBACK}:{follow_up_id}"


def follow_up_markup(kind: str, follow_up_id: int) -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(STOP_BUTTON_TEXT, callback_data=stop_callback(follow_up_id))]
    if kind == "reminder":
        row.append(InlineKeyboardButton(REORDER_BUTTON_TEXT, callback_data=reorder_callback(follow_up_id)))
    return InlineKeyboardMarkup([row])


def reminder_text() -> str:
    return "Hi! It has been a while since your last order. Whenever you're ready, you can send an order here any time."


def _format_discount_pct(discount_pct: Decimal) -> str:
    pct = Decimal(str(discount_pct))
    if pct == int(pct):
        return f"{int(pct)}%"
    return f"{pct.normalize():f}%"


def offer_end_date(ends_at, tz_name: str = Settings.business_timezone) -> str:
    return ends_at.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d")


def offer_mention_line(mentions: list[dict], tz_name: str = Settings.business_timezone) -> str:
    if not mentions:
        return ""
    parts = [
        f"{m['name']} ({m['unit_name']}), {_format_discount_pct(m['discount_pct'])} off at"
        f" {money(m['unit_price'])} until {offer_end_date(m['ends_at'], tz_name)}"
        for m in mentions
    ]
    return "Also on offer for you: " + "; ".join(parts) + "."


def offer_text(offer_ctx: dict, tz_name: str = Settings.business_timezone) -> str | None:
    offer = offer_ctx["offer"]
    product = offer_ctx["product"]
    completed_orders = offer_ctx["completed_orders"]
    now = offer_ctx["now"]
    best = offers.best_offer(
        product["tier_price"],
        product["cost"],
        completed_orders,
        [offers.Offer(**offer)],
        now=now,
    )
    if best.offer is None:
        return None
    discount_str = _format_discount_pct(best.offer.discount_pct)
    ends_date = offer_end_date(offer["ends_at"], tz_name)
    return (
        f"Special offer on {product['name']} ({product['unit_name']}): "
        f"{discount_str} off — ${best.unit_price:.2f} per {product['unit_name']} until {ends_date}."
    )
