import asyncio

import pytest
from conftest import answer

from geco_bot import learning

CAFE = -100001
CHAT = 556
COLD_CUP = "PKG-ICUP-50"
ALMOND_MEAL = "DRG-ALM-1K"
SUGAR = "DRG-SGR-5K"
OAT_MILK = "DRY-OAT-1L"
CREAM = "DRY-CRM-1L"


def run(coro):
    return asyncio.run(coro)


def line(sku, words, quantity=2, unit="PACK50", **fields):
    return {
        "sku": sku,
        "quantity": quantity,
        "unit": unit,
        "raw_text": f"{quantity} {words}",
        "product_words": words,
        "customer_wants": words,
        "closest_product": sku,
        **fields,
    }


def read_lines(reader, monkeypatch, *lines, known=None):
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=list(lines))
    return run(reader.read("order", known_words=known)).lines


def asks(read, sku):
    return read.sku == learning.NO_MATCH and read.question == "did_you_mean" and read.suggestions[0] == sku


@pytest.mark.parametrize("words", ["cold cuplets", "cuplets", "Cold Cuplets"])
def test_a_word_not_in_the_catalog_asks(reader, monkeypatch, words):
    (read,) = read_lines(reader, monkeypatch, line(COLD_CUP, words))
    assert asks(read, COLD_CUP)


def test_cold_cuplets_adds_nothing_while_almond_meal_still_adds(bot, db, reader, monkeypatch):
    answer(
        reader,
        monkeypatch,
        intent="order",
        reply="Got it.",
        lines=[
            line(ALMOND_MEAL, "almond meal", unit="BAG1KG"),
            line(COLD_CUP, "cold cuplets", quantity=3),
        ],
    )
    reply = run(bot.on_text(CAFE, CHAT, "two bags of almond meal and three packs of the cold cuplets"))
    assert "Blanched Almond Meal" in reply.text
    assert "Clear PLA Cold Cup" not in reply.text
    with db.pool.connection() as conn:
        skus = [r["sku"] for r in conn.execute("select sku from order_lines where order_id = %s", (reply.order_id,))]
    assert skus == [ALMOND_MEAL]


@pytest.mark.parametrize(
    "sku, words",
    [
        (COLD_CUP, "Clear PLA Cold Cup 16oz"),
        (COLD_CUP, "cold cups"),
        (COLD_CUP, "Cold Cup"),
        (ALMOND_MEAL, "two bags of almond meal"),
        (ALMOND_MEAL, "ground almonds"),
        (ALMOND_MEAL, "Almond Meal"),
        (OAT_MILK, "oatly"),
        (CREAM, "whipping cream"),
        (SUGAR, "castor sugar"),
        (SUGAR, "caster sugar 5kg"),
        ("COF-EAR-1K", "earlgrey"),
        ("DRY-ALM-1L", "almnd milk"),
        ("DRY-YOG-1K", "yoghurt plain"),
    ],
)
def test_listed_words_and_plain_forms_add_without_a_question(reader, monkeypatch, sku, words):
    (read,) = read_lines(reader, monkeypatch, line(sku, words))
    assert read.sku == sku
    assert read.question == "none"


def test_a_learned_word_for_the_product_adds_without_a_question(reader, monkeypatch):
    (read,) = read_lines(reader, monkeypatch, line(COLD_CUP, "cold cuplets"), known={"cuplets": COLD_CUP})
    assert read.sku == COLD_CUP
    assert read.question == "none"


def test_a_learned_word_for_another_product_does_not_clear_the_question(reader, monkeypatch):
    (read,) = read_lines(reader, monkeypatch, line(COLD_CUP, "cold cuplets"), known={"cuplets": SUGAR})
    assert asks(read, COLD_CUP)


def test_a_line_that_already_asks_is_left_alone(reader, monkeypatch):
    (read,) = read_lines(reader, monkeypatch, line(COLD_CUP, "cuplets", question="which_one", suggestions=[COLD_CUP]))
    assert read.question == "which_one"
