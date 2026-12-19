import asyncio
from collections.abc import Callable, Sequence
from datetime import date
import logging
import os
from pathlib import Path
import re
from typing import Literal
import uuid

from google.adk.agents import LlmAgent
from google.adk.agents.run_config import RunConfig
from google.adk.models.google_llm import Gemini
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel

from geco_bot.db import Database
from geco_bot.team import calc, store

log = logging.getLogger(__name__)

APP_NAME = "geco-bot"
MAX_LLM_CALLS = 1
LLM_TIMEOUT_SECONDS = 30
MAX_PLAN_ITEMS = 20
RETRY = types.HttpRetryOptions(attempts=4, initial_delay=2, exp_base=2, http_status_codes=[429, 503])

INSTRUCTIONS_DIR = Path(__file__).resolve().parent / "instructions"
INSTRUCTION_FILES = ("company.md", "operations.md", "restock.md", "follow_up.md")
AGENT_NAMES = ("operations", "restock", "follow_up")
OFFER_ID_PATTERN = re.compile(r"offer #(\d+)")


def sanitize_prompt_name(value: str | None) -> str:
    if value is None:
        return "unknown"
    return re.sub(r"[\s\x00-\x1f\x7f]+", " ", value.replace("|", "")).strip()


def extract_planned_offer_id(reason: str) -> int | None:
    match = OFFER_ID_PATTERN.search(reason)
    return int(match.group(1)) if match is not None else None


class OperationsPlanItem(BaseModel):
    task: str
    reason: str


class OperationsOutput(BaseModel):
    items: list[OperationsPlanItem]
    summary: str = ""


class RestockOutput(BaseModel):
    action: Literal["draft"]
    sku: str
    packs: int
    reason: str


class FollowUpOutput(BaseModel):
    action: Literal["queue"]
    customer_id: str
    kind: Literal["offer", "reminder"]
    offer_id: int | None = None
    reason: str


AGENT_SCHEMAS: dict[str, type[BaseModel]] = {"operations": OperationsOutput, "restock": RestockOutput, "follow_up": FollowUpOutput}


def load_instructions(instructions_dir: Path = INSTRUCTIONS_DIR) -> dict[str, str]:
    loaded: dict[str, str] = {}
    for filename in INSTRUCTION_FILES:
        path = instructions_dir / filename
        if not path.is_file():
            raise RuntimeError(f"Missing instruction file: {filename}")
        content = path.read_text(encoding="utf-8")
        if not content.strip():
            raise RuntimeError(f"Empty instruction file: {filename}")
        loaded[path.stem] = content.strip()
    return loaded


INSTRUCTIONS = load_instructions()


async def _run_adk(agent_name: str, model: str, instruction: str, prompt: str, schema: type[BaseModel]) -> BaseModel:
    agent = LlmAgent(
        name=agent_name,
        model=Gemini(model=model, retry_options=RETRY),
        instruction=lambda _ctx: instruction,
        output_schema=schema,
        include_contents="none",
        disallow_transfer_to_parent=True,
        disallow_transfer_to_peers=True,
        generate_content_config=types.GenerateContentConfig(temperature=0, thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)),
    )
    sessions = InMemorySessionService()
    session_id = str(uuid.uuid4())
    await sessions.create_session(app_name=APP_NAME, user_id=agent_name, session_id=session_id)
    runner = Runner(app_name=APP_NAME, agent=agent, session_service=sessions)
    final: str | None = None
    async for event in runner.run_async(user_id=agent_name, session_id=session_id, new_message=types.Content(role="user", parts=[types.Part(text=prompt)]), run_config=RunConfig(max_llm_calls=MAX_LLM_CALLS)):
        if event.is_final_response() and event.content and event.content.parts:
            final = event.content.parts[0].text
    if final is None:
        raise RuntimeError(f"No final response from model {model} for agent {agent_name}")
    return schema.model_validate_json(final)


def invoke_llm(agent_name: str, model: str, instruction: str, prompt: str, schema: type[BaseModel]) -> BaseModel:
    return asyncio.run(asyncio.wait_for(_run_adk(agent_name, model, instruction, prompt, schema), timeout=LLM_TIMEOUT_SECONDS))


def _target_from_job(job: dict | None) -> str:
    task = (job or {}).get("task", "")
    return task.split(":", 1)[1] if ":" in task else task


def _build_operations_prompt(inputs: store.TeamInputs, as_of: date, job: dict | None, failure_reason: str | None) -> str:
    orders = calc.order_suggestions(inputs.products, inputs.events, as_of)
    follow_ups = store.eligible_follow_ups(inputs, as_of, require_deliverable=True)
    missed = calc.missed_work(orders, follow_ups, inputs.drafted_skus, inputs.sent_customer_ids)
    lines = [f"Date: {as_of.isoformat()}"]
    goal_text = (job.get("staff_text") or job.get("text") or job.get("reason")) if job else None
    if goal_text:
        lines.append(f"Goal/Question: {sanitize_prompt_name(goal_text)}")
    lines.append("Plan items:")
    plan_lines = [
        f"- restock:{order.sku} | {sanitize_prompt_name(order.name)} | supplier={sanitize_prompt_name(order.supplier)} | packs={order.packs} ({order.quantity} units) | stock={order.stock_qty} | on_the_way={order.on_the_way_qty} | expected_sales={order.expected_sales} | min={order.min_stock}"
        for order in orders
    ] + [
        f"- follow_up:{follow_up.customer_id} | {sanitize_prompt_name(follow_up.name)} | "
        + (f"offer #{follow_up.offer_id} ({follow_up.discount_pct}% off {follow_up.sku})" if follow_up.offer_id is not None else "reminder (no eligible offer)")
        for follow_up in follow_ups
    ]
    lines.extend(plan_lines[:MAX_PLAN_ITEMS] or ["- none"])
    lines.append("Missed work:")
    lines.extend(f"- {item.kind}:{item.target} | {item.reason}" for item in missed) if missed else lines.append("- none")
    if failure_reason:
        lines.append(f"Previous check failed: {failure_reason}")
    return "\n".join(lines)


def _build_restock_prompt(inputs: store.TeamInputs, as_of: date, job: dict | None, failure_reason: str | None) -> str:
    sku = _target_from_job(job)
    s = next((x for x in calc.order_suggestions(inputs.products, inputs.events, as_of) if x.sku == sku), None)
    lines = [f"Date: {as_of.isoformat()}", f"Target SKU: {sku}"]
    if s is not None:
        lines.extend([f"Product: {sanitize_prompt_name(s.name)}", f"Supplier: {sanitize_prompt_name(s.supplier)}", f"Order: {s.packs} packs ({s.quantity} units)", f"Stock: {s.stock_qty}", f"On the way: {s.on_the_way_qty}", f"Expected sales: {s.expected_sales}", f"Min stock: {s.min_stock}"])
    else:
        lines.append("Restock status: no order needed")
    if failure_reason:
        lines.append(f"Previous check failed: {failure_reason}")
    return "\n".join(lines)


def _build_follow_up_prompt(inputs: store.TeamInputs, as_of: date, job: dict | None, failure_reason: str | None) -> str:
    customer_id = _target_from_job(job)
    buyer = next((b for b in inputs.buyers if b.customer_id == customer_id), None)
    lines = [f"Date: {as_of.isoformat()}", f"Target customer_id: {customer_id}"]
    if buyer is not None:
        problem = calc.buyer_problem(buyer)
        lines.extend([f"Buyer name: {sanitize_prompt_name(buyer.name)}", f"Quiet status: {calc.is_quiet_buyer(buyer)}"])
        if problem is not None:
            lines.append(f"Eligibility problem: {problem}")
    else:
        lines.append("Buyer status: not found")
    if customer_id in inputs.queued_customer_ids:
        lines.append("Queued follow-up: already queued")
    if job is not None and "reason" in job:
        planned_offer_id = extract_planned_offer_id(job["reason"] or "")
        if planned_offer_id is not None:
            offer = next((o for o in inputs.offers if o.id == planned_offer_id), None)
            lines.append("Planned kind: offer")
            if offer is not None:
                lines.append(f"Allowed saved offer: offer_id={offer.id}, sku={offer.sku}, discount_pct={offer.discount_pct}")
            else:
                lines.append(f"Allowed saved offer: offer_id={planned_offer_id}")
        else:
            lines.append("Planned kind: reminder")
            lines.append("Allowed saved offer: none (reminder only)")
    else:
        products_by_sku = {p.sku: p for p in inputs.products}
        suggestion = next((s for s in calc.follow_up_suggestions(inputs.buyers, inputs.offers, products_by_sku, inputs.tier_prices, inputs.events, as_of) if s.customer_id == customer_id), None)
        if suggestion is not None and suggestion.offer_id is not None:
            lines.append("Planned kind: offer")
            lines.append(f"Allowed saved offer: offer_id={suggestion.offer_id}, sku={suggestion.sku}, discount_pct={suggestion.discount_pct}")
        else:
            lines.append("Planned kind: reminder")
            lines.append("Allowed saved offer: none (reminder only)")
    if failure_reason:
        lines.append(f"Previous check failed: {failure_reason}")
    return "\n".join(lines)


def invoke_with_fallback(agent_name: str, instruction: str, prompt: str, schema: type[BaseModel], models: Sequence[str] | None = None, *, validate: Callable[[BaseModel], BaseModel] | None = None) -> BaseModel:
    candidate_models = list(models) if models is not None else [os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"), os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")]
    last_error: Exception | None = None
    for model in candidate_models:
        try:
            result = invoke_llm(agent_name, model, instruction, prompt, schema)
            return validate(result) if validate is not None else result
        except Exception as exc:
            log.warning("Model %s failed for %s: %s", model, agent_name, type(exc).__name__)
            last_error = exc
    assert last_error is not None
    raise last_error


def run_job(db: Database, agent: Literal["operations", "restock", "follow_up"], as_of: date, *, job: dict | None = None, failure_reason: str | None = None, instructions: dict[str, str] | None = None, models: Sequence[str] | None = None) -> BaseModel:
    if agent not in AGENT_NAMES:
        raise ValueError(f"Unknown agent: {agent}")
    loaded = instructions if instructions is not None else INSTRUCTIONS
    instruction = f"{loaded['company']}\n\n{loaded[agent]}"
    inputs = store.load_team_inputs(db, as_of)
    builders = {"operations": _build_operations_prompt, "restock": _build_restock_prompt, "follow_up": _build_follow_up_prompt}
    prompt = builders[agent](inputs, as_of, job, failure_reason)
    schema = AGENT_SCHEMAS[agent]
    return invoke_with_fallback(agent, instruction, prompt, schema, models)
