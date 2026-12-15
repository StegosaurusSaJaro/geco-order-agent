from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from geco_bot import orders
from geco_bot.config import Settings

FOOD_SAFETY_FACTS = frozenset({"gluten_free", "contains_nuts", "halal"})
FACT_CALLBACK = "fact"
UNKNOWN_FACT_REPLY = "Let me check with the team about that and get back to you."
UNCLEAR_PRODUCT_REPLY = "Which product are you asking about?"
STAFF_ANSWER_PREFIX = "Here is the answer to your question:"

_FACT_TEMPLATES = {
    ("gluten_free", "yes"): "{name} is gluten free.",
    ("gluten_free", "no"): "{name} is not gluten free.",
    ("contains_nuts", "yes"): "{name} contains nuts.",
    ("contains_nuts", "no"): "{name} does not contain nuts.",
    ("halal", "yes"): "{name} is halal certified.",
    ("halal", "no"): "{name} is not halal certified.",
}


def fact_reply(product_name: str, fact: str, value: str | None) -> str:
    template = _FACT_TEMPLATES.get((fact, value))
    if template is None:
        return UNKNOWN_FACT_REPLY
    return template.format(name=product_name)


def format_staff_answer(
    answer_text: str,
    product_name: str | None = None,
    fact: str | None = None,
) -> str:
    if product_name and fact:
        fact_label = fact.replace("_", " ")
        return f"About {product_name}, {fact_label}:\n{answer_text}"
    return f"{STAFF_ANSWER_PREFIX}\n{answer_text}"


def unanswered_reply(
    now: datetime | None = None,
    business_days: tuple[int, ...] = Settings.business_days,
    business_start_hour: int = Settings.business_start_hour,
    business_end_hour: int = Settings.business_end_hour,
    business_timezone: str = Settings.business_timezone,
) -> str:
    tz = ZoneInfo(business_timezone)
    if now is None:
        local = datetime.now(tz)
    elif now.tzinfo is None:
        local = now.replace(tzinfo=tz)
    else:
        local = now.astimezone(tz)
    if local.weekday() in business_days and business_start_hour <= local.hour < business_end_hour:
        return "I don't have that information yet. I've passed your question to our team and they will reply soon."
    if local.weekday() in business_days and local.hour < business_start_hour:
        when = f"today at {business_start_hour:02d}:00"
    else:
        when = f"at {business_start_hour:02d}:00"
        for days_ahead in range(1, 8):
            candidate = local + timedelta(days=days_ahead)
            if candidate.weekday() in business_days:
                if days_ahead == 1:
                    when = f"tomorrow at {business_start_hour:02d}:00"
                else:
                    when = f"on {candidate.strftime('%A')} at {business_start_hour:02d}:00"
                break
    return f"I don't have that information yet. I've passed your question to our team and they will reply when they are back {when}."


@dataclass(frozen=True)
class AnswerOutcome:
    text: str | None = None
    unclear_products: list[dict] | None = None
    fact_name: str | None = None


def resolve_answer(
    db,
    catalog_by_sku: dict[str, dict],
    conversation_id: str,
    question_text: str,
    reading,
    knowledge_entries: list[dict] | None = None,
    now: datetime | None = None,
    business_days: tuple[int, ...] = Settings.business_days,
    business_start_hour: int = Settings.business_start_hour,
    business_end_hour: int = Settings.business_end_hour,
    business_timezone: str = Settings.business_timezone,
) -> AnswerOutcome:
    answer_id = getattr(reading, "answer_id", None)
    if answer_id is not None:
        entry = db.approved_knowledge_entry(answer_id)
        if entry is not None:
            return AnswerOutcome(text=entry["answer"])
    if getattr(reading, "fact_name", None) in FOOD_SAFETY_FACTS:
        fact_sku = getattr(reading, "fact_sku", None)
        if fact_sku in catalog_by_sku:
            value = db.product_fact(fact_sku, reading.fact_name)
            reply_text = fact_reply(catalog_by_sku[fact_sku]["name"], reading.fact_name, value)
            if value not in ("yes", "no"):
                db.open_question(
                    conversation_id,
                    question_text,
                    "product_fact",
                    sku=fact_sku,
                    fact=reading.fact_name,
                    food_safety=True,
                )
            return AnswerOutcome(text=reply_text)
        suggestions = getattr(reading, "fact_suggestions", None) or []
        products = [catalog_by_sku[sku] for sku in suggestions if sku in catalog_by_sku]
        if products:
            return AnswerOutcome(
                text=UNCLEAR_PRODUCT_REPLY,
                unclear_products=products,
                fact_name=reading.fact_name,
            )
        db.open_question(
            conversation_id,
            question_text,
            "product_fact",
            sku=None,
            fact=reading.fact_name,
            food_safety=True,
        )
        return AnswerOutcome(text=UNKNOWN_FACT_REPLY)
    if getattr(reading, "intent", None) == "question" and not orders.placeholder_skus(getattr(reading, "reply", "") or ""):
        db.open_question(conversation_id, question_text, "policy", food_safety=False)
        return AnswerOutcome(
            text=unanswered_reply(
                now=now,
                business_days=business_days,
                business_start_hour=business_start_hour,
                business_end_hour=business_end_hour,
                business_timezone=business_timezone,
            )
        )
    return AnswerOutcome()
