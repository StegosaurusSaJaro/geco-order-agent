import asyncio
from datetime import datetime, timedelta
import inspect
import re
from typing import Literal, get_args
import uuid
from zoneinfo import ZoneInfo

from google.adk.agents import LlmAgent
from google.adk.agents.run_config import RunConfig
from google.adk.models.google_llm import Gemini
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field, field_validator

from geco_bot import answers

CURATION_TIMEOUT_SECONDS = 20
CHECK_AGAIN_DAYS = 180
FOOD_SAFETY_CHECK_AGAIN_DAYS = 90
MAX_TITLE_LENGTH = 120
MAX_WORDING_LENGTH = 120
MAX_EXTRA_WORDINGS = 5
MAX_RELATED_LINKS = 3
TIMEZONE = "Asia/Manila"
DEFAULT_TOPIC = "general"
Topic = Literal["delivery", "pickup", "payment", "ordering", "returns", "food_safety", "general"]
TOPICS = get_args(Topic)
CONFLICT_LINK = "conflicts_with"
RELATED_LINK = "related_to"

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

_APP_NAME = "geco-bot"
_MAX_LLM_CALLS = 1
_RETRY = types.HttpRetryOptions(attempts=4, initial_delay=2, exp_base=2, http_status_codes=[429, 503])

_CURATOR_INSTRUCTION = (
    "You curate staff answers into a buyer-facing knowledge base.\n"
    "Given a buyer's question, the staff's answer, and existing knowledge entries:\n"
    f"1. topic: exactly one of {', '.join(TOPICS)}.\n"
    "2. wordings: up to 5 alternative ways a buyer might ask this question (no prices, stock counts, or discounts).\n"
    "3. conflicts_with: list of integer IDs from the provided existing entries that contradict this new answer (empty list if none).\n"
    "4. one_buyer: true if the answer applies only to one specific buyer or order, false if it is a general policy.\n"
    "5. food_safety: true if the question or answer involves allergens, dietary restrictions, shelf life, expiration, or food safety.\n"
    "6. related_ids: up to 3 integer IDs from the provided existing entries that are closest to this new answer on a related subject and do not contradict it (empty list if none)."
)


def _sanitize_topic(raw: str | None) -> str:
    cleaned = re.sub(r"[^a-z_]", "", re.sub(r"[\s-]+", "_", (raw or "").strip().lower()))
    return cleaned if cleaned in TOPICS else DEFAULT_TOPIC


class CuratorOutput(BaseModel):
    topic: Topic
    wordings: list[str]
    conflicts_with: list[int] = Field(default_factory=list)
    related_ids: list[int] = Field(default_factory=list)
    one_buyer: bool
    food_safety: bool

    @field_validator("topic", mode="before")
    @classmethod
    def _topic_on_list(cls, value):
        return _sanitize_topic(value if isinstance(value, str) else None)


def screen_answer(text: str) -> str | None:
    if _PRICE_PATTERN.search(text):
        return "contains price or currency"
    if _DISCOUNT_PATTERN.search(text):
        return "contains discount or promo"
    stock_text = _MIN_ORDER_PATTERN.sub(" ", text)
    if _STOCK_PATTERN.search(stock_text):
        return "contains stock count"
    return None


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
        for entry in matches:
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
    staff_added: bool = False,
) -> int | None:
    if item.get("kind") != "policy":
        return None
    source = f"staff_answer:{item['id']}"
    if db.has_knowledge_source(source):
        return None
    if screen_answer(item["question"] or "") is not None or screen_answer(item["answer"] or "") is not None:
        return None

    matches = list(db.live_buyer_knowledge_entries())
    prompt = _build_prompt(item["question"], item["answer"], matches)

    async def _call_ai() -> CuratorOutput:
        raw = ai_fn(prompt, model) if ai_fn is not None else _run_curator_adk(prompt, model)
        if inspect.isawaitable(raw):
            raw = await raw
        return CuratorOutput.model_validate(raw)

    topic = DEFAULT_TOPIC
    ai_wordings: list[str] = []
    ai_food_safety = False
    conflict_ids: list[int] = []
    related_ids: list[int] = []

    try:
        output = await asyncio.wait_for(_call_ai(), timeout=CURATION_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception:
        if staff_added:
            raise
    else:
        if output.one_buyer and not staff_added:
            return None
        ai_wordings = output.wordings
        ai_food_safety = output.food_safety
        topic = output.topic
        match_id_set = {entry["id"] for entry in matches}
        conflict_ids = list(dict.fromkeys(eid for eid in output.conflicts_with if eid in match_id_set))
        conflict_id_set = set(conflict_ids)
        related_ids = list(
            dict.fromkeys(
                eid
                for eid in output.related_ids
                if eid in match_id_set and eid not in conflict_id_set
            )
        )[:MAX_RELATED_LINKS]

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
    status = "unconfirmed"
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
        links=[(entry_id, CONFLICT_LINK) for entry_id in conflict_ids]
        + [(entry_id, RELATED_LINK) for entry_id in related_ids],
    )
