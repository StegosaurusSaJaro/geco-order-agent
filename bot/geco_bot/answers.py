from dataclasses import dataclass
from datetime import datetime

from geco_bot import orders
from geco_bot.config import Settings

FOOD_SAFETY_FACTS = frozenset({"gluten_free", "contains_nuts", "halal"})
FACT_CALLBACK = "fact"
UNKNOWN_FACT_REPLY = "I don't have that information right now. Please contact your account team for this one."
UNCLEAR_PRODUCT_REPLY = "Which product are you asking about?"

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
        return AnswerOutcome(text=UNKNOWN_FACT_REPLY)
    return AnswerOutcome()
