from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from geco_bot.db import Database
from geco_bot.team import agents, asks, changes, store

MAX_BRIEFING_REPLY_LEN = 500
MAX_CHAT_REPLY_LEN = 1500
MAX_EVENT_NAMES = 5

CHAT_DECISION_ANSWERS = (
    "reply",
    "running_low",
    "gone_quiet",
    "offer_recipients",
    "why_amount",
    "saved_offers",
    "prepare",
    "event_stock",
    "progress",
    "change",
    "point_to_button",
    "ask_what_meant",
    "cannot_help",
)


class ChatDecision(BaseModel):
    answer: Literal[
        "reply",
        "running_low",
        "gone_quiet",
        "offer_recipients",
        "why_amount",
        "saved_offers",
        "prepare",
        "event_stock",
        "progress",
        "change",
        "point_to_button",
        "ask_what_meant",
        "cannot_help",
    ]
    sku: str | None = None
    event_names: list[str] = Field(default_factory=list, max_length=MAX_EVENT_NAMES)
    button: Literal["Do all", "Approve", "Reject"] | None = None
    question: str | None = Field(default=None, max_length=200)
    items: list[agents.OperationsPlanItem] = Field(default_factory=list)
    reply: str | None = Field(default=None, max_length=MAX_CHAT_REPLY_LEN)
    links: list[str] = Field(default_factory=list)
    change_requests: list[changes.ChangeProposal] = Field(default_factory=list, max_length=changes.MAX_CARDS_PER_REPLY)


@dataclass(frozen=True)
class BriefingData:
    agents_paused: bool
    current_goal: dict | None
    recent_messages: list[dict]
    inputs: store.TeamInputs
    jobs: list[dict]
    orders: list[dict]
    names: asks.Names | None = None


def load_briefing_data(db: Database, as_of: date, inputs: store.TeamInputs | None = None) -> BriefingData:
    agents_paused = store.load_agents_paused(db)
    current_goal = store.load_current_goal(db)
    recent_messages = store.load_recent_chat_messages(db, 6)
    loaded_inputs = inputs if inputs is not None else store.load_team_inputs(db, as_of)
    jobs = store.load_goal_jobs(db, current_goal["id"]) if current_goal is not None else []
    orders = store.load_goal_supplier_orders(db, current_goal["id"]) if current_goal is not None else []
    return BriefingData(agents_paused, current_goal, recent_messages, loaded_inputs, jobs, orders, asks.load_names(db))


def build_briefing(
    db: Database,
    goal: dict,
    as_of: date,
    *,
    instructions: dict[str, str] | None = None,
    failure_reason: str | None = None,
    snapshot_text: str | None = None,
    data: BriefingData | None = None,
) -> str:
    loaded = instructions if instructions is not None else agents.INSTRUCTIONS
    loaded_data = data if data is not None else load_briefing_data(db, as_of)
    agents_paused = loaded_data.agents_paused
    current_goal = loaded_data.current_goal
    recent_messages = loaded_data.recent_messages
    numbers_prompt = agents._build_operations_prompt(loaded_data.inputs, as_of, goal, failure_reason)

    sections = [
        loaded["company"],
        loaded["operations"],
        f"Date: {as_of.isoformat()}\nAgents paused: {agents_paused}",
    ]

    if current_goal is not None:
        jobs = loaded_data.jobs
        orders = loaded_data.orders
        goal_lines = [
            f"Current goal #{current_goal['id']}: {agents.sanitize_prompt_name(current_goal.get('staff_text') or '')}",
            f"Jobs ({len(jobs)}):",
        ]
        for job in jobs:
            goal_lines.append(
                f"- #{job['id']} {agents.sanitize_prompt_name(job['agent'])} {agents.sanitize_prompt_name(job['task'])} [{agents.sanitize_prompt_name(job['status'])}]"
            )
        goal_lines.append(f"Supplier orders ({len(orders)}):")
        for order in orders:
            supplier = agents.sanitize_prompt_name(order.get("supplier") or "unknown")
            goal_lines.append(f"- #{order['id']} {supplier} [{agents.sanitize_prompt_name(order['status'])}]")
        sections.append("\n".join(goal_lines))
    else:
        sections.append("Current goal: none")

    if recent_messages:
        msg_lines = ["Recent chat messages (oldest first):"]
        for msg in recent_messages:
            staff = msg.get("staff_text")
            reply = msg.get("reply")
            if staff:
                msg_lines.append(f"- Staff: {agents.sanitize_prompt_name(staff)}")
            if reply:
                msg_lines.append(f"- Reply: {agents.sanitize_prompt_name(reply)[:MAX_BRIEFING_REPLY_LEN]}")
        sections.append("\n".join(msg_lines))
    else:
        sections.append("Recent chat messages: none")

    sections.append(numbers_prompt)
    if snapshot_text is not None:
        sections.append(f"Business snapshot (the only source for every number, product and Account in a reply):\n{snapshot_text}")
    return "\n\n".join(sections)


def decide_chat(
    db: Database,
    goal: dict,
    as_of: date,
    *,
    instructions: dict[str, str] | None = None,
    model: str | None = None,
    failure_reason: str | None = None,
    snapshot_text: str | None = None,
    data: BriefingData | None = None,
) -> ChatDecision:
    loaded = instructions if instructions is not None else agents.INSTRUCTIONS
    briefing = build_briefing(db, goal, as_of, instructions=loaded, failure_reason=failure_reason, snapshot_text=snapshot_text, data=data)
    instruction = f"{loaded['company']}\n\n{loaded['operations']}"
    models = [model] if model else None
    return agents.invoke_with_fallback("operations", instruction, briefing, ChatDecision, models, validate=_as_chat_decision)


def _as_chat_decision(result: BaseModel) -> ChatDecision:
    if isinstance(result, ChatDecision):
        return result
    return ChatDecision.model_validate(result)
