import asyncio
import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import psycopg
import pytest
from telegram.ext import CallbackQueryHandler

from conftest import answer, scalar
from geco_bot import learning, main

CAFE = -100001
OTHER_CAFE = -100002
CHAT = 555
OAT = "DRY-OAT-1L"
ALMOND = "DRY-ALM-1L"
WHOLE_MILK = "DRY-WHL-1L"
SUGAR = "DRG-SGR-5K"
EGGS = "DRY-EGG-30"
LOCK_WAIT_SECONDS = 10
CONCURRENT_TAPS = 2
DRAFTS = "orders o where o.status = 'draft'"
DRAFT_LINES = "order_lines l join orders o on o.id = l.order_id where o.status = 'draft'"
LINES_SQL = f"select jsonb_object_agg(l.sku, l.quantity) from {DRAFT_LINES}"
ORDERS_SQL = "select jsonb_agg(to_jsonb(o) order by o.id) from orders o"
WORDS_SQL = "select jsonb_agg(to_jsonb(w) order by w.id) from word_log w"


def run(coro):
    return asyncio.run(coro)


def known_line(sku=EGGS, unit="TRAY30", quantity=1):
    return {"sku": sku, "quantity": quantity, "unit": unit, "raw_text": "known", "product_words": "eggs"}


def unknown_line(word, quantity=1, question="did_you_mean", suggestions=(ALMOND,), buyer_unit="none"):
    return {
        "sku": learning.NO_MATCH,
        "quantity": quantity,
        "unit": learning.NO_MATCH,
        "buyer_unit": buyer_unit,
        "raw_text": f"{quantity} {word}",
        "product_words": word,
        "question": question,
        "suggestions": list(suggestions),
    }


def sugar_by_weight(quantity):
    return unknown_line("asukal puti", quantity, suggestions=[SUGAR], buyer_unit="weight")


def say(bot, reader, monkeypatch, *lines, **fields):
    answer(reader, monkeypatch, intent="order", reply="Got it.", lines=list(lines), **fields)
    return run(bot.on_text(CAFE, CHAT, "order"))


def log_id(db, word):
    return scalar(db, "select id from word_log where word = %s", word)


def word_value(db, word, column):
    return scalar(db, f"select {column} from word_log where word = %s", word)


def taught_count(db):
    return scalar(db, "select count(*) from learned_aliases")


def tap(bot, row_id, choice, user_id=CAFE):
    data = learning.choice_data(row_id, choice)
    handlers = main.build_app("123:test-token", bot).handlers[0]
    query = SimpleNamespace(
        data=data,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
        message=SimpleNamespace(chat_id=CHAT, reply_text=AsyncMock(), reply_document=AsyncMock()),
    )
    update = SimpleNamespace(effective_user=SimpleNamespace(id=user_id), callback_query=query)
    for handler in handlers:
        if isinstance(handler, CallbackQueryHandler) and handler.pattern.match(data):
            run(handler.callback(update, None))
    return query


def reply_of(query):
    query.message.reply_text.assert_awaited_once()
    return query.message.reply_text.await_args.args[0]


def test_tap_adds_line_to_draft(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 3))
    query = tap(bot, log_id(db, "oatsyde"), ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 3}
    text = reply_of(query)
    assert "3 ×" in text
    total = scalar(db, f"select total from {DRAFTS}")
    assert total == scalar(db, f"select sum(l.line_total) from {DRAFT_LINES}")
    assert f"Total: ${total:,.2f}" in text
    assert query.message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text == "Confirm"
    assert word_value(db, "oatsyde", "status") == "taught"
    assert word_value(db, "oatsyde", "listed") is False
    query.edit_message_reply_markup.assert_awaited_once()


def test_tap_uses_the_latest_amount(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 1))
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 5), edit_draft=True)
    tap(bot, log_id(db, "oatsyde"), ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 5}


def test_tap_refuses_a_unit_we_do_not_sell(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), sugar_by_weight(5))
    text = reply_of(tap(bot, log_id(db, "asukal puti"), SUGAR))
    assert scalar(db, LINES_SQL) == {EGGS: 1}
    assert "5 kg Sack" in text
    assert word_value(db, "asukal puti", "listed") is True
    assert word_value(db, "asukal puti", "chosen_sku") == SUGAR


def test_leave_it_out(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 3))
    row_id = log_id(db, "oatsyde")
    taught_before = taught_count(db)
    query = tap(bot, row_id, learning.NONE_CHOICE)
    assert reply_of(query) == learning.LEFT_OUT_REPLY
    query.edit_message_reply_markup.assert_awaited_once()
    assert word_value(db, "oatsyde", "listed") is False
    assert word_value(db, "oatsyde", "status") == "pending"
    assert scalar(db, LINES_SQL) == {EGGS: 1}
    assert taught_count(db) == taught_before
    again = tap(bot, row_id, learning.NONE_CHOICE)
    assert reply_of(again) == main.ALREADY_HANDLED


def test_ordering_the_chosen_product_clears_the_word(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), sugar_by_weight(5))
    tap(bot, log_id(db, "asukal puti"), SUGAR)
    assert word_value(db, "asukal puti", "listed") is True
    by_name = {**known_line(SUGAR, "SACK5KG", 1), "product_words": "fine caster sugar"}
    say(bot, reader, monkeypatch, known_line(), by_name, edit_draft=True)
    assert scalar(db, LINES_SQL) == {EGGS: 1, SUGAR: 1}
    assert word_value(db, "asukal puti", "listed") is False


def test_tap_reply_never_suggests_an_amount(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), sugar_by_weight(3))
    text = reply_of(tap(bot, log_id(db, "asukal puti"), SUGAR))
    product = reader.catalog_by_sku[SUGAR]
    rest = text.replace(product["name"], "").replace(product["unit_name"], "")
    assert "How many" in rest
    assert not re.search(r"\d", rest)


def test_double_tap_adds_one_line(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, unknown_line("milk", 2, "which_one", [WHOLE_MILK, OAT]))
    row_id = log_id(db, "milk")
    taps = [
        threading.Thread(target=lambda: run(bot.on_button(CAFE, CHAT, "word", str(row_id), WHOLE_MILK)))
        for _ in range(CONCURRENT_TAPS)
    ]
    with psycopg.connect(db.pool.conninfo) as holder:
        holder.execute("select 1 from word_log where id = %s for update", (row_id,))
        for thread in taps:
            thread.start()
        deadline = time.monotonic() + LOCK_WAIT_SECONDS
        while scalar(
            db,
            "select count(*) from pg_stat_activity"
            " where datname = current_database() and cardinality(pg_blocking_pids(pid)) > 0",
        ) < len(taps):
            assert time.monotonic() < deadline, "the two taps never waited for the word"
            time.sleep(0.05)
        holder.commit()
    for thread in taps:
        thread.join(LOCK_WAIT_SECONDS)

    assert scalar(db, f"select count(*) from {DRAFTS}") == 1
    assert scalar(db, LINES_SQL) == {WHOLE_MILK: 2}


def test_tap_after_staff_decided(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 2))
    with db.pool.connection() as conn:
        conn.execute("update word_log set status = 'dismissed'")
    taught_before = taught_count(db)
    tap(bot, log_id(db, "oatsyde"), ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 2}
    assert word_value(db, "oatsyde", "status") == "dismissed"
    assert word_value(db, "oatsyde", "chosen_sku") is None
    assert taught_count(db) == taught_before


@pytest.mark.parametrize("change", [
    "update products set active = false where sku = %s",
    "delete from tier_prices where sku = %s",
])
def test_tap_on_an_unavailable_product(bot, db, reader, monkeypatch, change):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 2))
    with db.pool.connection() as conn:
        conn.execute(change, (ALMOND,))
    taught_before = taught_count(db)
    text = reply_of(tap(bot, log_id(db, "oatsyde"), ALMOND))
    assert "isn't available" in text
    assert scalar(db, LINES_SQL) == {EGGS: 1}
    assert taught_count(db) == taught_before
    assert word_value(db, "oatsyde", "status") == "pending"
    assert word_value(db, "oatsyde", "listed") is True


def test_old_confirm_is_stale_after_a_tap(bot, db, reader, monkeypatch):
    draft = say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 2))
    tap(bot, log_id(db, "oatsyde"), ALMOND)
    old = run(bot.on_button(CAFE, CHAT, "confirm", draft.order_id, draft.draft_token))
    assert old.text.startswith(main.STALE_DRAFT_REPLY)
    assert scalar(db, "select status::text from orders where id = %s", draft.order_id) == "draft"


def test_another_accounts_tap_changes_nothing(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 2))
    row_id = log_id(db, "oatsyde")
    before = [scalar(db, sql) for sql in (ORDERS_SQL, LINES_SQL, WORDS_SQL)]
    for choice in (ALMOND, learning.NONE_CHOICE):
        query = tap(bot, row_id, choice, user_id=OTHER_CAFE)
        query.edit_message_reply_markup.assert_not_awaited()
        query.message.reply_text.assert_not_awaited()
    assert [scalar(db, sql) for sql in (ORDERS_SQL, LINES_SQL, WORDS_SQL)] == before
    tap(bot, row_id, ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 2}


@pytest.mark.parametrize("question", ["which_one", "not_sold"])
def test_only_did_you_mean_teaches(bot, db, reader, monkeypatch, question):
    say(bot, reader, monkeypatch, known_line(), unknown_line("milk", 2, question, [WHOLE_MILK]))
    taught_before = taught_count(db)
    tap(bot, log_id(db, "milk"), WHOLE_MILK)
    assert scalar(db, LINES_SQL) == {EGGS: 1, WHOLE_MILK: 2}
    assert taught_count(db) == taught_before
    assert word_value(db, "milk", "status") == "chosen"
    assert word_value(db, "milk", "chosen_sku") == WHOLE_MILK


@pytest.mark.parametrize("extra", [[known_line()], []], ids=["replaced_draft", "no_draft"])
def test_tap_on_an_older_question_adds_the_latest_amount_once(bot, db, reader, monkeypatch, extra):
    say(bot, reader, monkeypatch, *extra, unknown_line("oatsyde", 1))
    say(bot, reader, monkeypatch, *extra, unknown_line("oatsyde", 5))
    older = scalar(db, "select min(id) from word_log")
    newer = scalar(db, "select max(id) from word_log")
    tap(bot, older, ALMOND)
    tap(bot, newer, ALMOND)
    assert scalar(db, LINES_SQL) == {**{line["sku"]: line["quantity"] for line in extra}, ALMOND: 5}


def test_tap_adds_the_amount_updated_in_place_over_a_newer_row(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 1))
    on_order_id = log_id(db, "oatsyde")
    conversation_id = scalar(db, f"select conversation_id::text from {DRAFTS}")
    late_message_id = db.save_message(conversation_id, "in", "customer", "text", "5 oatsyde")
    late_item = {
        "word": "oatsyde",
        "quantity": 5,
        "buyer_unit": "none",
        "question_kind": learning.TEACHABLE_KIND,
        "offered_skus": [ALMOND],
    }
    db.log_words(late_message_id, scalar(db, f"select customer_id::text from {DRAFTS}"), None, [late_item])
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 3), edit_draft=True)
    tap(bot, on_order_id, ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 3}


def test_draft_started_by_a_tap_keeps_missing_words_listed(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, unknown_line("oatsyde", 3), sugar_by_weight(2))
    query = tap(bot, log_id(db, "oatsyde"), ALMOND)
    assert "Not included yet: asukal puti" in reply_of(query)
    button = query.message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    _, order_id, token = button.callback_data.split(":")
    confirmed = run(bot.on_button(CAFE, CHAT, "confirm", order_id, token))
    assert "Not included yet: asukal puti" in confirmed.text


def oatsyde_item(quantity):
    return {
        "word": "oatsyde",
        "quantity": quantity,
        "buyer_unit": "none",
        "question_kind": learning.TEACHABLE_KIND,
        "offered_skus": [ALMOND],
    }


def saved_message(db, quantity, telegram_message_id=None):
    customer_id = db.customer_by_telegram_id(CAFE).id
    conversation_id = db.conversation_id(customer_id, CHAT)
    body = f"{quantity} oatsyde"
    return db.save_message(conversation_id, "in", "customer", "text", body, telegram_message_id)


def log_late(db, message_id, order_id, quantity):
    customer_id = db.customer_by_telegram_id(CAFE).id
    db.log_words(message_id, customer_id, order_id, [oatsyde_item(quantity)])


def test_an_older_message_handled_late_keeps_the_newer_amount(bot, db, reader, monkeypatch):
    older_message_id = saved_message(db, 5)
    draft = say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 3))
    log_late(db, older_message_id, draft.order_id, 5)
    tap(bot, log_id(db, "oatsyde"), ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 3}


def test_messages_sent_at_the_same_time_order_by_telegram_id(bot, db, reader, monkeypatch):
    draft = say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 1))
    on_order_id = log_id(db, "oatsyde")
    earlier_message_id = saved_message(db, 5, telegram_message_id=1)
    later_message_id = saved_message(db, 3, telegram_message_id=2)
    with db.pool.connection() as conn:
        conn.execute(
            "update messages set created_at = now() where id = any(%s::uuid[])",
            ([earlier_message_id, later_message_id],),
        )
    log_late(db, later_message_id, draft.order_id, 3)
    log_late(db, earlier_message_id, draft.order_id, 5)
    log_late(db, earlier_message_id, None, 5)
    tap(bot, on_order_id, ALMOND)
    assert scalar(db, LINES_SQL) == {EGGS: 1, ALMOND: 3}


def listed_words(db):
    return scalar(db, "select jsonb_agg(word order by id) from word_log where listed")


def named_line(sku, words, unit="CTN12", quantity=2, **fields):
    return {"sku": sku, "quantity": quantity, "unit": unit, "raw_text": words, "product_words": words, **fields}


def sack(quantity):
    return named_line(SUGAR, "sugar", "SACK5KG", quantity)


def sugar_chosen_by_tap_with_three_in_the_draft(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), sack(3), sugar_by_weight(5))
    tap(bot, log_id(db, "asukal puti"), SUGAR)
    assert word_value(db, "asukal puti", "chosen_sku") == SUGAR
    assert listed_words(db) == ["asukal puti"]
    assert scalar(db, LINES_SQL) == {EGGS: 1, SUGAR: 3}


@pytest.mark.parametrize("quantity,still_listed", [(2, True), (3, True), (4, False)])
def test_the_chosen_product_clears_the_word_only_when_its_number_goes_up(
    bot, db, reader, monkeypatch, quantity, still_listed
):
    sugar_chosen_by_tap_with_three_in_the_draft(bot, db, reader, monkeypatch)
    say(bot, reader, monkeypatch, known_line(), sack(quantity), edit_draft=True)
    assert (listed_words(db) == ["asukal puti"]) is still_listed
    assert (listed_words(db) is None) is (not still_listed)


def test_a_product_staff_chose_does_not_clear_the_word(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 5, suggestions=[OAT]))
    with db.pool.connection() as conn:
        conn.execute(
            "update word_log set status = 'approved', chosen_sku = %s where id = %s",
            (OAT, log_id(db, "oatsyde")),
        )
    say(bot, reader, monkeypatch, known_line(), named_line(OAT, "oat milk", quantity=1), edit_draft=True)
    assert listed_words(db) == ["oatsyde"]


def test_a_word_longer_than_the_saved_length_clears_when_ordered(bot, db, reader, monkeypatch):
    word = ("oat " * 40).strip()
    assert len(word) > learning.MAX_WORD_LENGTH
    say(bot, reader, monkeypatch, known_line(), unknown_line(word, 2, suggestions=[OAT]))
    assert listed_words(db)
    say(bot, reader, monkeypatch, known_line(), named_line(OAT, word), edit_draft=True)
    assert scalar(db, LINES_SQL) == {EGGS: 1, OAT: 2}
    assert not listed_words(db)


def test_leave_it_out_clears_only_the_word_tapped(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("oatsyde", 3), unknown_line("almondd", 2, suggestions=[ALMOND]))
    assert listed_words(db) == ["oatsyde", "almondd"]
    tap(bot, log_id(db, "oatsyde"), learning.NONE_CHOICE)
    assert listed_words(db) == ["almondd"]


def say_milk_then_edit_with(bot, db, reader, monkeypatch, line):
    say(bot, reader, monkeypatch, known_line(), unknown_line("milk", 1, "which_one", [OAT, ALMOND]))
    say(bot, reader, monkeypatch, known_line(quantity=2), line, edit_draft=True)


def test_a_refused_unit_on_the_exact_words_keeps_the_word(bot, db, reader, monkeypatch):
    say_milk_then_edit_with(bot, db, reader, monkeypatch, named_line(ALMOND, "milk", buyer_unit="weight"))
    assert listed_words(db) == ["milk"]


def test_an_unpriced_product_on_the_exact_words_keeps_the_word(bot, db, reader, monkeypatch):
    say(bot, reader, monkeypatch, known_line(), unknown_line("milk", 1, "which_one", [OAT, ALMOND]))
    with db.pool.connection() as conn:
        conn.execute("update products set active = false where sku = %s", (ALMOND,))
    say(bot, reader, monkeypatch, known_line(quantity=2), named_line(ALMOND, "milk"), edit_draft=True)
    assert listed_words(db) == ["milk"]


@pytest.mark.parametrize("quantity", [0, 1.5])
def test_a_dropped_quantity_on_the_exact_words_keeps_the_word(bot, db, reader, monkeypatch, quantity):
    say_milk_then_edit_with(bot, db, reader, monkeypatch, named_line(ALMOND, "milk", quantity=quantity))
    assert listed_words(db) == ["milk"]


def test_the_exact_words_on_a_good_line_clear_the_word(bot, db, reader, monkeypatch):
    say_milk_then_edit_with(bot, db, reader, monkeypatch, named_line(ALMOND, "milk"))
    assert not listed_words(db)
