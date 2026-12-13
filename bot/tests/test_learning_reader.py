import asyncio
from decimal import Decimal

from conftest import answer, scalar
from geco_bot.learning import (
    resolve_output,
    unmatched_suggestions,
    word_log_question_kind,
)
from geco_bot.reader import (
    CAREFUL,
    EXTRA,
    MAX_LLM_CALLS,
    NO_MATCH,
    WHICH,
    check_lines,
)

CUSTOMER_1 = "10000000-0000-4000-8000-000000000001"
CUSTOMER_2 = "10000000-0000-4000-8000-000000000002"
CAFE = -100001
CHAT = 555
OAT = "DRY-OAT-1L"
WHOLE_MILK = "DRY-WHL-1L"
FLOUR = "DRG-FLR-5K"
ARABICA = "COF-ARB-1K"


def run(coro):
    return asyncio.run(coro)


def _insert_alias(db, word: str, sku: str, customer_id: str | None, source: str = "buyer"):
    with db.pool.connection() as conn:
        conn.execute(
            "insert into learned_aliases (word, sku, customer_id, source) values (%s, %s, %s, %s)",
            (word, sku, customer_id, source),
        )


def test_word_is_private_to_account(db):
    _insert_alias(db, "secret oat", OAT, CUSTOMER_1, "buyer")
    _insert_alias(db, "shared beans", ARABICA, None, "staff")

    words_1 = db.known_words(CUSTOMER_1)
    words_2 = db.known_words(CUSTOMER_2)

    assert words_1 == {"secret oat": OAT, "shared beans": ARABICA}
    assert words_2 == {"shared beans": ARABICA}
    assert "secret oat" not in words_2


def test_different_product_overrides_self_contradicting_answer(reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {
                "raw_text": "3 coconut milk",
                "product_words": "coconut milk",
                "customer_wants": "coconut milk",
                "closest_product": OAT,
                "difference": "coconut vs oat",
                "difference_kind": "different_product",
                "question": "did_you_mean",
                "sku": OAT,
                "quantity": 3,
                "unit": "CTN12",
                "suggestions": [OAT],
            }
        ],
    )

    reading = run(reader.read("3 coconut milk"))
    assert len(reading.lines) == 1
    line = reading.lines[0]
    assert line.sku == NO_MATCH
    assert line.question == "not_sold"
    assert line.suggestions == [OAT]


def test_which_one_keeps_up_to_three_suggestions_and_picks_none(reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Which milk?",
        lines=[
            {
                "raw_text": "2 milk",
                "product_words": "milk",
                "customer_wants": "milk",
                "closest_product": WHOLE_MILK,
                "difference": "unspecified milk type",
                "difference_kind": "unclear",
                "question": "which_one",
                "sku": WHOLE_MILK,
                "quantity": 2,
                "unit": NO_MATCH,
                "suggestions": [WHOLE_MILK, OAT, "DRY-SOY-1L"],
            }
        ],
    )

    reading = run(reader.read("2 milk"))
    line = reading.lines[0]
    assert line.sku == NO_MATCH
    assert line.question == "which_one"
    assert line.suggestions == [WHOLE_MILK, OAT, "DRY-SOY-1L"]

    logged = unmatched_suggestions(reading.lines, reader.catalog_by_sku)
    assert logged == [
        {
            "word": "milk",
            "raw_text": "2 milk",
            "quantity": 2.0,
            "question_kind": "general_word",
            "offered_skus": [WHOLE_MILK, OAT, "DRY-SOY-1L"],
            "closest_product": WHOLE_MILK,
            "difference": "unspecified milk type",
            "customer_wants": "milk",
        }
    ]
    assert word_log_question_kind("which_one") == "general_word"


def test_exact_known_word_missed_by_ai_is_matched_by_code(db, reader, monkeypatch):
    _insert_alias(db, "oatside", OAT, CUSTOMER_1, "buyer")
    known = db.known_words(CUSTOMER_1)

    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {
                "raw_text": "3 oatside",
                "product_words": "  OatSide  ",
                "customer_wants": "oatside",
                "closest_product": OAT,
                "difference": "brand",
                "difference_kind": "brand_or_nickname",
                "question": "did_you_mean",
                "sku": NO_MATCH,
                "quantity": 3,
                "unit": NO_MATCH,
                "suggestions": [OAT],
            }
        ],
    )

    reading = run(reader.read("3 oatside", known_words=known))
    line = reading.lines[0]
    assert line.sku == OAT
    assert line.unit == "CTN12"
    assert line.question == "none"
    assert line.suggestions == []

    kept, dropped = check_lines(reading.lines, reader.catalog_by_sku)
    assert kept == [{"sku": OAT, "quantity": Decimal("3"), "unit_code": "CTN12"}]
    assert dropped == []
    assert unmatched_suggestions(reading.lines, reader.catalog_by_sku) == []


def test_another_accounts_word_is_not_used_by_reader(db, reader, monkeypatch):
    _insert_alias(db, "private milk", OAT, CUSTOMER_1, "buyer")
    known_for_2 = db.known_words(CUSTOMER_2)

    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Not sure.",
        lines=[
            {
                "raw_text": "2 private milk",
                "product_words": "private milk",
                "customer_wants": "private milk",
                "closest_product": OAT,
                "difference": "unknown brand",
                "difference_kind": "unclear",
                "question": "did_you_mean",
                "sku": NO_MATCH,
                "quantity": 2,
                "unit": NO_MATCH,
                "suggestions": [OAT],
            }
        ],
    )

    reading = run(reader.read("2 private milk", known_words=known_for_2))
    assert reading.lines[0].sku == NO_MATCH
    assert reading.lines[0].question == "did_you_mean"


def test_wrong_unit_on_known_product_is_not_an_unknown_word(reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {
                "raw_text": "2 trays flour",
                "product_words": "flour",
                "customer_wants": "flour",
                "closest_product": FLOUR,
                "difference": "same",
                "difference_kind": "same_words",
                "question": "none",
                "sku": FLOUR,
                "quantity": 2,
                "unit": "TRAY30",
                "suggestions": [],
            }
        ],
    )

    reading = run(reader.read("2 trays flour"))
    kept, dropped = check_lines(reading.lines, reader.catalog_by_sku)
    assert kept == []
    assert dropped == ["2 trays flour"]
    assert unmatched_suggestions(reading.lines, reader.catalog_by_sku) == []


def test_known_words_go_into_per_message_prompt_not_system_instruction(db, reader, monkeypatch):
    captured = []

    async def fake_run(_model, parts):
        captured.append([p.text for p in parts if getattr(p, "text", None)])
        return reader.schema.model_validate({"intent": "order", "po_number": None, "lines": [], "reply": "ok"})

    monkeypatch.setattr(reader, "run_agent", fake_run)

    run(reader.read("3 oatside", known_words=db.known_words(CUSTOMER_1)))
    _insert_alias(db, "oatside", OAT, CUSTOMER_1, "buyer")
    run(reader.read("3 oatside", known_words=db.known_words(CUSTOMER_1)))

    assert "oatside" not in reader.instruction
    assert "oatside -> DRY-OAT-1L" not in "\n".join(captured[0])
    assert "oatside -> DRY-OAT-1L" in "\n".join(captured[1])


def test_learned_word_does_not_change_price(bot, db, reader, monkeypatch):
    _insert_alias(db, "oatside", OAT, CUSTOMER_1, "buyer")
    known = db.known_words(CUSTOMER_1)
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            {
                "raw_text": "1 oatside",
                "product_words": "oatside",
                "customer_wants": "oatside",
                "closest_product": OAT,
                "difference": "brand",
                "difference_kind": "brand_or_nickname",
                "question": "did_you_mean",
                "sku": NO_MATCH,
                "quantity": 1,
                "unit": NO_MATCH,
                "suggestions": [OAT],
            }
        ],
    )

    orig_read = reader.read

    async def read_with_known(message="", history=None, **kwargs):
        return await orig_read(message, history, known_words=known, **kwargs)

    monkeypatch.setattr(reader, "read", read_with_known)
    reply = run(bot.on_text(CAFE, CHAT, "1 oatside"))
    price = scalar(db, "select unit_price from order_lines where order_id = %s", reply.order_id)
    expected = scalar(db, "select unit_price from tier_prices where tier_id = 1 and sku = %s", OAT)
    assert price == expected


def test_prompt_and_schema_contract(reader):
    assert MAX_LLM_CALLS == 1
    assert EXTRA in reader.instruction
    assert CAREFUL in reader.instruction
    assert WHICH in reader.instruction
    line_fields = list(reader.schema.model_fields["lines"].annotation.__args__[0].model_fields)
    assert line_fields == [
        "raw_text",
        "product_words",
        "customer_wants",
        "closest_product",
        "difference",
        "difference_kind",
        "question",
        "sku",
        "quantity",
        "unit",
        "suggestions",
    ]
    assert resolve_output(
        reader.schema.model_validate({"intent": "order", "po_number": None, "lines": [], "reply": ""})
    ).lines == []
