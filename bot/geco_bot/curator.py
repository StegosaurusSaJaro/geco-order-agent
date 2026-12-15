import asyncio
from datetime import datetime, timedelta
import inspect
import re
import uuid
from zoneinfo import ZoneInfo

from google.adk.agents import LlmAgent
from google.adk.agents.run_config import RunConfig
from google.adk.models.google_llm import Gemini
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field

from geco_bot import answers

CURATION_TIMEOUT_SECONDS = 20
CHECK_AGAIN_DAYS = 180
FOOD_SAFETY_CHECK_AGAIN_DAYS = 90
MAX_TITLE_LENGTH = 120
MAX_WORDING_LENGTH = 120
MAX_TOPIC_LENGTH = 30
MAX_EXTRA_WORDINGS = 5
TIMEZONE = "Asia/Manila"

FOOD_SAFETY_WORDS = frozenset(
    {
        "allergen",
        "allergy",
        "gluten",
        "nut",
        "peanut",
        "halal",
        "pork",
        "dairy",
        "lactose",
        "egg",
        "soy",
        "shellfish",
        "expiry",
        "expiration",
        "shelf life",
    }
)

_FOOD_SAFETY_PATTERN = re.compile(
    r"\b(?:"
    r"allerg(?:en(?:s|ic)?|y|ies|ic)|gluten(?:-?free)?|(?:pea)?nuts?|halal|pork|"
    r"dairy|lactose|eggs?|soya?|shellfish|expir(?:y|ation|e[ds]?|ing)|"
    r"shelf[\s-]*life|best[\s-]+before"
    r")\b",
    re.IGNORECASE,
)

_PRICE_PATTERN = re.compile(
    r"₱|\bphp(?:\s*\d|\b)|\d\s*php\b|\bp(?:e|i)sos?\b|\bp\s*\d|\$\s*\d|\d\s*\$",
    re.IGNORECASE,
)

_DISCOUNT_PATTERN = re.compile(
    r"\d+\s*(?:%|percent)\s*(?:off|less)\b|\bhalf\s+price\b|\bbuy\s+\d+\s+get\s+\d+\b|\bdiscounts?\b|\bpromos?\b|\bsale\s+price\b",
    re.IGNORECASE,
)

_MIN_ORDER_PATTERN = re.compile(
    r"\bmin(?:imum)?(?:\s+order)?(?:\s+(?:is|of))?\s+\d+\s+"
    r"(?:pcs?|pieces?|packs?|units?|boxes?|cases?|bags?|bottles?|cans?|jars?|cartons?|trays?|crates?|sacks?|tins?|tubs?|items?)\b",
    re.IGNORECASE,
)

_STOCK_PATTERN = re.compile(
    r"\b\d+\s+(?:left|remaining|available|in\s+stock|na\s+lang)\b"
    r"|\bnatitira\b"
    r"|\b(?:in\s+)?stock\s*[:=]?\s*\d+\b"
    r"|\b\d+\s+(?:pcs?|pieces?|packs?|units?|boxes?|cases?|bags?|bottles?|cans?|jars?|cartons?|trays?|crates?|sacks?|tins?|tubs?|items?)\b",
    re.IGNORECASE,
)

_SAFE_NUMBER_PATTERNS = (
    _MIN_ORDER_PATTERN,
    re.compile(
        r"\b\d{1,2}(?::\d{2})?\s*(?:to|-|–)\s*\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)\b", re.IGNORECASE),
    re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b"),
    re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"),
    re.compile(
        r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+\d{1,2}(?:st|nd|rd|th)?(?:\s*,?\s*\d{4})?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?"
        r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"(?:\s*,?\s*\d{4})?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\d+(?:\s*(?:to|-|–)\s*\d+)?\s*(?:business\s+|working\s+)?(?:days?|weekdays?)\b",
        re.IGNORECASE,
    ),
)

_APP_NAME = "geco-bot"
_MAX_LLM_CALLS = 1
_RETRY = types.HttpRetryOptions(attempts=4, initial_delay=2, exp_base=2, http_status_codes=[429, 503])

_CURATOR_INSTRUCTION = (
    "You curate staff answers into a buyer-facing knowledge base.\n"
    "Given a buyer's question, the staff's answer, and up to 3 existing knowledge entries:\n"
    "1. topic: short lowercase category (e.g. delivery, pickup, payment, ordering, allergens, general).\n"
    "2. wordings: up to 5 alternative ways a buyer might ask this question (no prices, stock counts, or discounts).\n"
    "3. conflicts_with: list of integer IDs from the provided existing entries that contradict this new answer (empty list if none).\n"
    "4. one_buyer: true if the answer applies only to one specific buyer or order, false if it is a general policy.\n"
    "5. food_safety: true if the question or answer involves allergens, dietary restrictions, shelf life, expiration, or food safety."
)


class CuratorOutput(BaseModel):
    topic: str
    wordings: list[str]
    conflicts_with: list[int] = Field(default_factory=list)
    one_buyer: bool
    food_safety: bool


def screen_answer(text: str) -> str | None:
    if _PRICE_PATTERN.search(text):
        return "contains price or currency"
    if _DISCOUNT_PATTERN.search(text):
        return "contains discount or promo"
    stock_text = _MIN_ORDER_PATTERN.sub(" ", text)
    if _STOCK_PATTERN.search(stock_text):
        return "contains stock count"
    return None


def _has_unclassified_number(text: str) -> bool:
    stripped = text
    for pattern in _SAFE_NUMBER_PATTERNS:
        stripped = pattern.sub(" ", stripped)
    return bool(re.search(r"\d", stripped))


def _sanitize_topic(raw: str | None) -> str:
    cleaned = re.sub(r"[^a-z0-9 _]", "", (raw or "").strip().lower())
    cleaned = cleaned.strip()[:MAX_TOPIC_LENGTH].strip()
    return cleaned or "general"


def is_food_safety(
    question: str,
    answer: str,
    *,
    flag: bool = False,
    fact: str | None = None,
) -> bool:
    if flag or (fact in answers.FOOD_SAFETY_FACTS):
        return True
    return bool(_FOOD_SAFETY_PATTERN.search(question or "") or _FOOD_SAFETY_PATTERN.search(answer or ""))


def _build_prompt(question: str, answer: str, matches: list[dict]) -> str:
    lines = [
        f"Buyer's question: {question}",
        f"Staff's answer: {answer}",
        "Existing knowledge entries:",
    ]
    if matches:
        for entry in matches[:3]:
            lines.append(
                f"- id={entry['id']} | title={entry['title']} | topic={entry['topic']} | answer={entry['answer']}"
            )
    else:
        lines.append("- none")
    return "\n".join(lines)


async def _run_curator_adk(prompt: str, model: str) -> CuratorOutput:
    agent = LlmAgent(
        name="curator",
        model=Gemini(model=model, retry_options=_RETRY),
        instruction=lambda _ctx: _CURATOR_INSTRUCTION,
        output_schema=CuratorOutput,
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
        generate_content_config=types.GenerateContentConfig(
            temperature=0,
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
        ),
    )
    sessions = InMemorySessionService()
    session_id = str(uuid.uuid4())
    await sessions.create_session(app_name=_APP_NAME, user_id="curator", session_id=session_id)
    runner = Runner(app_name=_APP_NAME, agent=agent, session_service=sessions)
    final: str | None = None
    async for event in runner.run_async(
        user_id="curator",
        session_id=session_id,
        new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
        run_config=RunConfig(max_llm_calls=_MAX_LLM_CALLS),
    ):
        if event.is_final_response() and event.content and event.content.parts:
            final = event.content.parts[0].text
    if final is None:
        raise RuntimeError(f"No final response from model {model} for agent curator")
    return CuratorOutput.model_validate_json(final)


async def curate_answer(
    db,
    item: dict,
    *,
    model: str = "gemini-3.5-flash-lite",
    ai_fn=None,
) -> int | None:
    if item.get("kind") != "policy":
        return None
    source = f"staff_answer:{item['id']}"
    if db.has_knowledge_source(source):
        return None
    if screen_answer(item["question"] or "") is not None or screen_answer(item["answer"] or "") is not None:
        return None

    matches = list(db.search_knowledge(item["question"]))[:3]
    prompt = _build_prompt(item["question"], item["answer"], matches)

    async def _call_ai() -> CuratorOutput:
        raw = ai_fn(prompt, model) if ai_fn is not None else _run_curator_adk(prompt, model)
        if inspect.isawaitable(raw):
            raw = await raw
        return CuratorOutput.model_validate(raw)

    ai_failed = False
    topic = "general"
    kept_conflicts: list[int] = []
    ai_wordings: list[str] = []
    ai_food_safety = False

    try:
        output = await asyncio.wait_for(_call_ai(), timeout=CURATION_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception:
        ai_failed = True
    else:
        if output.one_buyer:
            return None
        shown_ids = {int(e["id"]) for e in matches}
        kept_conflicts = [cid for cid in output.conflicts_with if cid in shown_ids]
        ai_wordings = output.wordings
        ai_food_safety = output.food_safety
        topic = _sanitize_topic(output.topic)

    q_wording = item["question"].replace("\x00", "").strip()[:MAX_WORDING_LENGTH]
    seen: set[str] = {q_wording.casefold()} if q_wording else set()
    extra_wordings: list[str] = []
    for wording in ai_wordings:
        cleaned = wording.replace("\x00", "").strip()
        if not cleaned or len(cleaned) > MAX_WORDING_LENGTH:
            continue
        if screen_answer(cleaned) is not None:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        extra_wordings.append(cleaned)
        if len(extra_wordings) >= MAX_EXTRA_WORDINGS:
            break

    wordings = "\n".join(([q_wording] if q_wording else []) + extra_wordings)
    food_safety = (
        is_food_safety(
            item["question"],
            item["answer"],
            flag=bool(item.get("food_safety")),
            fact=item.get("fact"),
        )
        or ai_food_safety
        or any(_FOOD_SAFETY_PATTERN.search(w) for w in extra_wordings)
    )
    unclassified_number = _has_unclassified_number(item["question"] or "") or _has_unclassified_number(item["answer"] or "")
    status = "unconfirmed" if (food_safety or kept_conflicts or ai_failed or unclassified_number) else "approved"
    title = item["question"].strip()[:MAX_TITLE_LENGTH]
    answer = item["answer"]
    check_again_on = datetime.now(ZoneInfo(TIMEZONE)).date() + timedelta(
        days=FOOD_SAFETY_CHECK_AGAIN_DAYS if food_safety else CHECK_AGAIN_DAYS
    )

    return db.save_knowledge_entry(
        title=title,
        topic=topic,
        answer=answer,
        wordings=wordings,
        audience="buyers",
        source=source,
        status=status,
        check_again_on=check_again_on,
        approved_by=None,
    )
