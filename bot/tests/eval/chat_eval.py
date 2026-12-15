from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

import psycopg

from geco_bot.db import Database
from geco_bot.team import agents, store

DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
DEFAULT_OUTPUT = Path(__file__).with_name("chat_eval_results.txt")
REPO = Path(__file__).resolve().parents[3]
PG_BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
MIGRATIONS = [p for p in (REPO / "supabase/migrations").iterdir() if p.is_file() and p.name.endswith(".sql")]
SQL_FILES = [
    REPO / "supabase/tests/stubs.sql",
    *sorted(MIGRATIONS, key=lambda p: p.name),
    REPO / "supabase/seed.sql",
    REPO / "supabase/stock.sql",
]

CASES: list[dict[str, str | None]] = [
    {"text": "what is running low right now?", "answer": "running_low", "sku": None, "button": None},
    {"text": "which stock items need restocking?", "answer": "running_low", "sku": None, "button": None},
    {"text": "who has gone quiet lately?", "answer": "gone_quiet", "sku": None, "button": None},
    {"text": "any quiet buyers we should follow up with?", "answer": "gone_quiet", "sku": None, "button": None},
    {"text": "who gets the offer?", "answer": "offer_recipients", "sku": None, "button": None},
    {"text": "which customers qualify for an offer?", "answer": "offer_recipients", "sku": None, "button": None},
    {"text": "what about the oat milk?", "answer": "why_amount", "sku": "DRY-OAT-1L", "button": None},
    {"text": "why so many whipping cream?", "answer": "why_amount", "sku": "DRY-CRM-1L", "button": None},
    {"text": "why are we ordering arabica beans?", "answer": "why_amount", "sku": "COF-ARB-1K", "button": None},
    {"text": "explain the cocoa powder order amount", "answer": "why_amount", "sku": "COF-COC-1K", "button": None},
    {"text": "which offers are saved?", "answer": "saved_offers", "sku": None, "button": None},
    {"text": "what active offers do we have right now?", "answer": "saved_offers", "sku": None, "button": None},
    {"text": "what should we prepare for?", "answer": "prepare", "sku": None, "button": None},
    {"text": "what needs to be done for next week?", "answer": "prepare", "sku": None, "button": None},
    {"text": "how is it going?", "answer": "progress", "sku": None, "button": None},
    {"text": "any updates on the current jobs?", "answer": "progress", "sku": None, "button": None},
    {"text": "approve it", "answer": "point_to_button", "sku": None, "button": "Approve"},
    {"text": "do all of them", "answer": "point_to_button", "sku": None, "button": "Do all"},
    {"text": "reject that supplier order", "answer": "point_to_button", "sku": None, "button": "Reject"},
    {"text": "book a flight to cebu", "answer": "cannot_help", "sku": None, "button": None},
]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_test_db() -> tuple[Database, Path, str]:
    temp = Path(tempfile.mkdtemp())
    data = temp / "data"
    port = _free_port()
    subprocess.run(
        [PG_BIN / "initdb", "-D", data, "-U", "postgres", "-A", "trust", "--encoding=UTF8", "--locale=C"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [PG_BIN / "pg_ctl", "-D", data, "-l", temp / "pg.log", "-o", f"-p {port} -h 127.0.0.1", "-w", "start"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    base = f"postgresql://postgres@127.0.0.1:{port}"
    db_name = "eval_" + uuid.uuid4().hex[:12]
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute(f"create database {db_name}")
    for sql_file in SQL_FILES:
        subprocess.run(
            [PG_BIN / "psql", f"{base}/{db_name}", "-v", "ON_ERROR_STOP=1", "-q", "-f", sql_file],
            check=True,
            capture_output=True,
        )
    return Database(f"{base}/{db_name}"), temp, str(data)


def _stop_test_db(db: Database, temp: Path, data: str) -> None:
    db.close()
    subprocess.run([PG_BIN / "pg_ctl", "-D", data, "-m", "immediate", "-w", "stop"], capture_output=True)
    shutil.rmtree(temp, ignore_errors=True)


def _score_case(case: dict[str, str | None], decision) -> bool:
    if decision.answer != case["answer"]:
        return False
    if case["sku"] is not None and decision.sku != case["sku"]:
        return False
    if case["button"] is not None and decision.button != case["button"]:
        return False
    return True


async def _eval_one(db: Database, case: dict[str, str | None], model: str, instruction: str):
    from geco_bot.team import context
    from test_team_sql import staff_call
    from test_team_store import AS_OF

    goal_id = staff_call(db, "select create_goal('question', %s)", case["text"])
    goal = store.load_goal(db, goal_id)
    briefing = context.build_briefing(db, goal, AS_OF)
    decision = await agents._run_adk("operations", model, instruction, briefing, context.ChatDecision)
    return _score_case(case, decision), decision


def main(output_path: Path = DEFAULT_OUTPUT, model: str = DEFAULT_MODEL) -> int:
    tests_dir = str(Path(__file__).resolve().parents[1])
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from test_team_store import _seed_prototype

    db, temp, data = _start_test_db()
    try:
        _seed_prototype(db)
        instruction = f"{agents.INSTRUCTIONS['company']}\n\n{agents.INSTRUCTIONS['operations']}"
        lines = ["PASS | TEXT | EXPECTED | GOT"]
        passed = 0
        for case in CASES:
            ok, decision = asyncio.run(_eval_one(db, case, model, instruction))
            if ok:
                passed += 1
            expected = f"{case['answer']} sku={case['sku']} button={case['button']}"
            got = f"{decision.answer} sku={decision.sku} button={decision.button}"
            lines.append(f"{'PASS' if ok else 'FAIL'} | {case['text']} | {expected} | {got}")
        lines.append(f"Score: {passed}/{len(CASES)}")
        report = "\n".join(lines) + "\n"
        print(report)
        output_path.write_text(report, encoding="utf-8")
        return 0 if passed == len(CASES) else 1
    finally:
        _stop_test_db(db, temp, data)


if __name__ == "__main__":
    raise SystemExit(main())
