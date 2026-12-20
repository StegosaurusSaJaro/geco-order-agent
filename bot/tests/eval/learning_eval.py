from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import typing
from collections import Counter
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chat_eval import DEFAULT_MODEL, PG_BIN, _start_test_db, _stop_test_db
from geco_bot import learning
from geco_bot.main import sort_lines
from geco_bot.reader import Reader

DEFAULT_OUTPUT = Path(__file__).with_name("learning_eval_results.txt")
MESSAGES = Path(__file__).with_name("messages.json")
KEY_VARIABLE = "GOOGLE_API_KEY"
ACCOUNT_TELEGRAM_ID = -100001
CHAT_ID_BASE = 900000
MISSING_KEY_EXIT = 2
RIGHT, ASKED, WRONG = "right", "asked", "wrong"
LEARNED = "learned"
MIN_TAUGHT_SHARE = 0.5


SKU_UNSET_WORDS = {"vitasoy", "quaker", "mutti"}


class ScriptedReader(Reader):
    case: dict
    shop_words: frozenset[str] = frozenset()

    def _line(self, expected: dict):
        line_class = typing.get_args(self.schema.model_fields["lines"].annotation)[0]
        words, sku = expected["words"], expected["sku"]
        asked = learning.normalize_word(words) in self.shop_words
        sku_unset = asked and learning.normalize_word(words) in SKU_UNSET_WORDS
        return line_class(
            raw_text=f"{expected['quantity']} {words}",
            product_words=words,
            customer_wants="",
            closest_product=sku,
            difference="",
            difference_kind="brand_or_nickname" if asked else "same_words",
            question="did_you_mean" if sku_unset else "none",
            sku=learning.NO_MATCH if sku_unset else sku,
            quantity=float(Decimal(str(expected["quantity"]))),
            unit=learning.NO_MATCH if sku_unset else expected["unit"],
            buyer_unit="none",
            suggestions=[sku] if sku_unset else [],
        )

    async def run_agent(self, model, parts):
        lines = [self._line(e) for e in self.case["expected"]]
        return self.schema(intent="order", po_number=None, lines=lines, reply="")


def line_key(sku: str, quantity, unit: str) -> tuple:
    return sku, Decimal(str(quantity)).normalize(), unit


def bot_adds_lines(reading) -> bool:
    if reading.intent == "price-list":
        return False
    return reading.intent == "order" or reading.edit_draft or (reading.intent == "question" and bool(reading.lines))


def bot_sort(reading, catalog_by_sku: dict) -> tuple[list, list, list, list]:
    if not bot_adds_lines(reading):
        return [], [], [], []
    return sort_lines(reading.lines, catalog_by_sku)


def matches_unknown(asked: list[str], unknown: list[str]) -> bool:
    return sorted(learning.normalize_word(w) for w in asked) == sorted(learning.normalize_word(w) for w in unknown)


def classify(case: dict, reading, catalog_by_sku: dict) -> tuple[str, str]:
    if reading is None:
        return WRONG, "no reading"
    if not bot_adds_lines(reading):
        return WRONG, f"intent {reading.intent} adds nothing"
    kept, dropped, refused, unknown = bot_sort(reading, catalog_by_sku)
    added = Counter(line_key(l["sku"], l["quantity"], l["unit_code"]) for l in kept)
    asked_words = [u["word"] for u in unknown]
    got = ", ".join(f"{k[0]} x{k[1]:f} {k[2]}" for k in added) + "".join(f" ?{w}" for w in asked_words)
    got += "".join(f" dropped:{d}" for d in dropped) + "".join(f" refused:{r['label']}" for r in refused)
    if dropped or refused:
        return WRONG, got
    expected = Counter(line_key(e["sku"], e["quantity"], e["unit"]) for e in case["expected"])
    missing = expected - added
    if added - expected:
        return WRONG, got
    if not missing and not unknown:
        return RIGHT, got
    case_unknown = case.get("unknown", [])
    unknown_lines = Counter(
        line_key(e["sku"], e["quantity"], e["unit"])
        for e in case["expected"]
        if learning.normalize_word(e["words"]) in {learning.normalize_word(w) for w in case_unknown}
    )
    if unknown and matches_unknown(asked_words, case_unknown) and missing == unknown_lines:
        return ASKED, got
    return WRONG, got


async def read_all(reader, db, customer, cases: list[dict], message_ids: list[str] | None, log: bool):
    results, logged = [], []
    for index, case in enumerate(cases):
        if isinstance(reader, ScriptedReader):
            reader.case = case
        reading = await reader.read(case["text"], known_words=db.known_words(customer.id))
        results.append(classify(case, reading, reader.catalog_by_sku))
        if log and reading is not None:
            items = bot_sort(reading, reader.catalog_by_sku)[3]
            logged.append((index, db.log_words(message_ids[index], customer.id, None, items)))
    return results, logged


def teach_logged(db, customer, cases: list[dict], conversation_ids: list[str], logged) -> list[tuple[str, str, str | None]]:
    taught = []
    for index, rows in logged:
        case_words = {learning.normalize_word(w): sku for w, sku in cases[index]["teach"].items()}
        for row in rows:
            word = learning.normalize_word(row["word"])
            sku = case_words.get(word)
            if sku is None or word in db.known_words(customer.id):
                continue
            outcome, _, _ = db.add_chosen_word(row["id"], customer, conversation_ids[index], sku)
            taught.append((word, sku, outcome))
    known = db.known_words(customer.id)
    return [(word, sku, LEARNED if known.get(word) == sku else f"not learned: {outcome}") for word, sku, outcome in taught]


def table(cases, before, after, taught) -> tuple[str, bool]:
    teach_words = {learning.normalize_word(w) for case in cases for w in case["teach"]}
    taught_count = len({word for word, _, outcome in taught if outcome == LEARNED and word in teach_words})
    lines = ["#  | BEFORE | AFTER  | TEXT | AFTER GOT"]
    for i, case in enumerate(cases):
        lines.append(f"{i + 1:<2} | {before[i][0]:<6} | {after[i][0]:<6} | {case['text']} | {after[i][1]}")
    counts = {name: Counter(r[0] for r in results) for name, results in (("before", before), ("after", after))}
    for name, count in counts.items():
        lines.append(f"{name}: right {count[RIGHT]}, asked {count[ASKED]}, wrong {count[WRONG]} of {len(cases)}")
    lost = [i + 1 for i in range(len(cases)) if before[i][0] == RIGHT and after[i][0] == WRONG]
    asked_after = [i + 1 for i in range(len(cases)) if before[i][0] == RIGHT and after[i][0] == ASKED]
    lines.append(f"right before, asked after: {asked_after or 'none'}")
    lines.append(f"right before, wrong after: {lost or 'none'}")
    lines.extend(f"teach: {word} -> {sku} ({outcome})" for word, sku, outcome in taught)
    lines.append(f"taught: {taught_count} of {len(teach_words)}")
    enough_taught = taught_count >= len(teach_words) * MIN_TAUGHT_SHARE
    ok = counts["after"][RIGHT] > counts["before"][RIGHT] and not lost and enough_taught
    lines.append("COMPARE: " + ("PASS" if ok else "FAIL"))
    return "\n".join(lines) + "\n", ok


async def run(reader_factory, db, cases: list[dict]) -> tuple[list, list, list[tuple[str, str, str | None]]]:
    customer = db.customer_by_telegram_id(ACCOUNT_TELEGRAM_ID)
    conversation_ids = [db.conversation_id(customer.id, CHAT_ID_BASE + i) for i in range(len(cases))]
    message_ids = [
        db.save_message(conversation_ids[i], "in", "customer", "text", case["text"]) for i, case in enumerate(cases)
    ]
    reader = reader_factory(db)
    if isinstance(reader, ScriptedReader):
        reader.shop_words = frozenset(learning.normalize_word(w) for case in cases for w in case["teach"])
    before, logged = await read_all(reader, db, customer, cases, message_ids, log=True)
    taught = teach_logged(db, customer, cases, conversation_ids, logged)
    after, _ = await read_all(reader, db, customer, cases, message_ids, log=False)
    return before, after, taught


def stop_unreturned_db(scratch_root: Path) -> None:
    for data in scratch_root.glob("*/data"):
        subprocess.run([PG_BIN / "pg_ctl", "-D", data, "-m", "immediate", "-w", "stop"], capture_output=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    if not args.dry_run and not os.environ.get(KEY_VARIABLE):
        print(f"{KEY_VARIABLE} is not set; set it or use --dry-run", file=sys.stderr)
        return MISSING_KEY_EXIT
    cases = json.loads(MESSAGES.read_text(encoding="utf-8"))
    reader_class = ScriptedReader if args.dry_run else Reader

    def reader_factory(db):
        return reader_class(db.catalog(), db.unit_codes(), DEFAULT_MODEL, DEFAULT_MODEL)

    scratch_root = Path(tempfile.mkdtemp())
    previous_tempdir = tempfile.tempdir
    tempfile.tempdir = str(scratch_root)
    db = temp = data = None
    try:
        db, temp, data = _start_test_db()
        before, after, taught = asyncio.run(run(reader_factory, db, cases))
    finally:
        tempfile.tempdir = previous_tempdir
        if db is not None:
            _stop_test_db(db, temp, data)
        else:
            stop_unreturned_db(scratch_root)
        shutil.rmtree(scratch_root, ignore_errors=True)
    report, ok = table(cases, before, after, taught)
    print(report)
    args.output.write_text(report, encoding="utf-8")
    return 1 if args.compare and not ok else 0


if __name__ == "__main__":
    sys.exit(main())
