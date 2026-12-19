from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal

from conftest import scalar
from geco_bot.team import agents, answers, calc, context, event_stock, runner, store
from geco_bot.team.snapshot import build_snapshot, normalize_number
from test_team_snapshot import KAPE, TODAY, _clear_orders, _load, _order, _supplier_order, at
from test_team_sql import staff_call

CREAM = "DRY-CRM-1L"
CREAM_NAME = "Whipping Cream 35% 1L"
ESPRESSO = "COF-ARB-1K"
ESPRESSO_NAME = "House Espresso Arabica Beans"
BUTTER = "DRY-BTR-250"
BUTTER_NAME = "Unsalted Cultured Butter 250g"
CHRISTMAS_SKU_COUNT = 6
CHRISTMAS_PERIOD = "Expected sales cover 20 December 2026 to 26 December 2026."
NEW_YEAR_PERIOD = "Expected sales cover 20 December 2026 to 2 January 2027."
NO_EVENT_SOON = "No Event starts in the next 30 days, so there is no Event stock to check."
UNKNOWN_EVENT_REPLY = (
    "We have no Event by that name in our records. "
    "Our Events are Christmas, New Year, Chinese New Year, Valentine's Day and Holy Week."
)
STAFF_QUESTION = "Do we have enough stock for Christmas?"


def _data(db, as_of=TODAY):
    return event_stock.load(db, as_of)


def _reply(db, names=(), sku=None, as_of=TODAY):
    return event_stock.answer(_data(db, as_of), list(names), sku)[0]


def _ceil(value):
    return normalize_number(str(value.to_integral_value(rounding=ROUND_CEILING)))


def _expected_through(product, events, as_of, horizon):
    total = Decimal(0)
    shift = timedelta(days=0)
    while True:
        total += calc.expected_sales(product, events, as_of + shift)
        if calc.period_window(as_of + shift)[1] >= horizon:
            return total, calc.period_window(as_of + shift)[1]
        shift += timedelta(days=7)


def _product(db, sku, as_of=TODAY):
    inputs = store.load_team_inputs(db, as_of)
    return next(p for p in inputs.products if p.sku == sku), inputs.events


def _bullet(reply, name):
    matches = [line for line in reply.splitlines() if line.startswith(f"- {name} ")]
    assert len(matches) == 1
    return matches[0]


def _event_block(reply, event):
    return next(block for block in reply.split("\n\n") if event in block.splitlines()[0])


def _set_stock(db, sku, quantity):
    with db.pool.connection() as conn:
        conn.execute("update products set stock_qty = %s where sku = %s", (quantity, sku))


def _row(db, event, sku, as_of=TODAY):
    events = {e.name: e for e in _data(db, as_of).events}
    return next(row for row in events[event].rows if row.sku == sku)


def test_the_reply_for_christmas_on_the_sample_data(db):
    _load(db)
    product, events = _product(db, CREAM)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))

    reply = _reply(db, ["Christmas"])
    lines = reply.splitlines()

    assert lines[0] == "We have enough stock for Christmas on every product we track for it."
    assert lines[1] == CHRISTMAS_PERIOD
    bullets = lines[2:]
    assert len(bullets) == CHRISTMAS_SKU_COUNT
    assert all(line.startswith("- ") for line in bullets)
    names = [line.removeprefix("- ").split(" has ")[0] for line in bullets]
    assert names == sorted(names)
    assert _bullet(reply, CREAM_NAME) == (
        f"- {CREAM_NAME} has {normalize_number(str(product.stock_qty))} in stock and we expect to sell about {_ceil(expected)}. We sold 66 in December 2025."
    )


def test_two_events_in_range_have_their_own_figures(db):
    _load(db)
    product, events = _product(db, ESPRESSO)
    christmas, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    new_year, _ = _expected_through(product, events, TODAY, date(2027, 1, 1))
    assert _ceil(christmas) != _ceil(new_year)

    reply = _reply(db)
    christmas_block, new_year_block = _event_block(reply, "Christmas"), _event_block(reply, "New Year")

    assert reply.split("\n\n") == [christmas_block, new_year_block]
    assert christmas_block.splitlines()[1] == CHRISTMAS_PERIOD
    assert new_year_block.splitlines()[1] == NEW_YEAR_PERIOD
    assert f"we expect to sell about {_ceil(christmas)}." in _bullet(christmas_block, ESPRESSO_NAME)
    assert f"we expect to sell about {_ceil(new_year)}." in _bullet(new_year_block, ESPRESSO_NAME)
    assert f"about {_ceil(christmas)}" not in _bullet(new_year_block, ESPRESSO_NAME)
    assert reply == _reply(db, ["New Year", "Christmas"])


def test_a_product_short_for_one_event_and_enough_for_the_other(db):
    _load(db)
    product, events = _product(db, ESPRESSO)
    christmas, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    new_year, _ = _expected_through(product, events, TODAY, date(2027, 1, 1))
    stock = (christmas + new_year) / 2
    assert christmas <= stock < new_year
    _set_stock(db, ESPRESSO, stock)

    reply = _reply(db)

    christmas_block, new_year_block = _event_block(reply, "Christmas"), _event_block(reply, "New Year")
    assert christmas_block.startswith("We have enough stock for Christmas on every product we track for it.")
    assert "short" not in christmas_block
    assert new_year_block.startswith("We are short on 1 of the 5 products we track for New Year.")
    assert _bullet(new_year_block, ESPRESSO_NAME).startswith(f"- {ESPRESSO_NAME} is short by {_ceil(new_year - stock)}: ")
    assert _bullet(christmas_block, ESPRESSO_NAME).startswith(f"- {ESPRESSO_NAME} has ")


def test_short_products_come_first_with_the_largest_shortage_first_and_the_order_line_last(db):
    _load(db)
    _set_stock(db, CREAM, 5)
    _set_stock(db, BUTTER, 1)
    cream, events = _product(db, CREAM)
    butter, _ = _product(db, BUTTER)
    cream_expected, _ = _expected_through(cream, events, TODAY, date(2026, 12, 26))
    butter_expected, _ = _expected_through(butter, events, TODAY, date(2026, 12, 26))
    cream_short = _ceil(cream_expected - 5 - cream.on_the_way_qty)
    butter_short = _ceil(butter_expected - 1 - butter.on_the_way_qty)
    assert int(cream_short) != int(butter_short)
    bigger, smaller = (CREAM_NAME, BUTTER_NAME) if int(cream_short) > int(butter_short) else (BUTTER_NAME, CREAM_NAME)

    lines = _reply(db, ["Christmas"]).splitlines()

    assert lines[0] == f"We are short on 2 of the {CHRISTMAS_SKU_COUNT} products we track for Christmas."
    assert lines[1] == CHRISTMAS_PERIOD
    assert lines[2].startswith(f"- {bigger} is short by ")
    assert lines[3].startswith(f"- {smaller} is short by ")
    rest = [line.removeprefix("- ").split(" has ")[0] for line in lines[4:-1]]
    assert len(rest) == CHRISTMAS_SKU_COUNT - 2
    assert rest == sorted(rest)
    assert lines[-1] == f"Order more {bigger} first."
    assert len(lines) == 2 + CHRISTMAS_SKU_COUNT + 1


def test_a_short_product_with_stock_on_the_way_says_so(db):
    _load(db)
    _set_stock(db, CREAM, 5)
    product, events = _product(db, CREAM)
    _supplier_order(db, "sent", [(CREAM, 3, 1, 1)], decided=at(2026, 12, 14))
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    on_the_way = product.on_the_way_qty + 3
    assert 5 + on_the_way < expected

    line = _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    assert line == (
        f"- {CREAM_NAME} is short by {_ceil(expected - 5 - on_the_way)}: 5 in stock, {normalize_number(str(on_the_way))} on the way, "
        f"and we expect to sell about {_ceil(expected)}. We sold 66 in December 2025."
    )


def test_a_waiting_supplier_order_changes_the_last_line(db):
    _load(db)
    _set_stock(db, CREAM, 5)
    _supplier_order(db, "waiting", [(CREAM, 12, 1, None)])

    lines = _reply(db, ["Christmas"]).splitlines()

    assert lines[0] == f"We are short on 1 of the {CHRISTMAS_SKU_COUNT} products we track for Christmas."
    assert lines[-1] == f"Approve the waiting supplier order for {CREAM_NAME} first."


def test_on_the_way_is_left_out_when_it_is_zero(db):
    _load(db)
    assert "on the way" not in _reply(db, ["Christmas"])


def test_enough_is_decided_on_the_exact_figure(db):
    _load(db)
    product, events = _product(db, CREAM)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    assert expected != expected.to_integral_value()
    _set_stock(db, CREAM, expected)
    assert "short" not in _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    _set_stock(db, CREAM, expected - Decimal("0.1"))
    assert f"is short by 1: " in _bullet(_reply(db, ["Christmas"]), CREAM_NAME)


def test_event_stock_equals_the_calc_figure(db):
    _load(db)
    product, events = _product(db, CREAM)
    expected, end = _expected_through(product, events, TODAY, date(2026, 12, 26))

    row = _row(db, "Christmas", CREAM)

    assert row.expected_sales == expected
    assert row.period_start == date(2026, 12, 20) and row.period_end == end
    assert row.stock == product.stock_qty and row.on_the_way == product.on_the_way_qty
    assert row.has_waiting_draft is False


def test_short_by_is_in_whole_units(db):
    _load(db)
    _set_stock(db, CREAM, 5)
    product, events = _product(db, CREAM)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    assert expected != expected.to_integral_value()

    line = _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    assert f"is short by {_ceil(expected - 5 - product.on_the_way_qty)}: 5 in stock" in line
    assert "." not in line.split(": ")[1].split(" We sold")[0].removesuffix(".")


def test_sales_before_and_during_the_event_are_counted(db):
    _load(db)
    _set_stock(db, CREAM, 20)
    product, events = _product(db, CREAM)
    new_year_week_alone = calc.expected_sales(product, events, date(2026, 12, 29))
    total, end = _expected_through(product, events, TODAY, date(2027, 1, 1))
    assert new_year_week_alone <= 20 < total

    reply = _reply(db, ["New Year"])

    assert NEW_YEAR_PERIOD in reply
    assert end == date(2027, 1, 2)
    assert f"- {CREAM_NAME} is short by {_ceil(total - 20)}: 20 in stock and we expect to sell about {_ceil(total)}." in reply


def test_only_events_starting_within_30_days_are_checked(db):
    _load(db)
    states = {event.name: event.state for event in _data(db).events}

    assert states["Christmas"] == event_stock.CHECK and states["New Year"] == event_stock.CHECK
    assert {name for name, state in states.items() if state == event_stock.CHECK} == {"Christmas", "New Year"}
    assert _reply(db, as_of=date(2027, 4, 15)) == NO_EVENT_SOON


def test_expected_sales_are_rounded_up_to_whole_units(db, monkeypatch):
    _load(db)
    _set_stock(db, CREAM, 0)
    monkeypatch.setattr(event_stock.calc, "expected_sales", lambda product, events, as_of: Decimal("15.3"))

    line = _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    assert line.startswith(f"- {CREAM_NAME} is short by 16: 0 in stock and we expect to sell about 16.")


def test_the_check_runs_to_the_end_of_a_sales_rise_that_outlasts_the_event(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update events set sales_rise_to = '2027-01-20' where name = 'Christmas'")
    product, events = _product(db, CREAM)
    expected, end = _expected_through(product, events, TODAY, date(2027, 1, 20))
    assert end == date(2027, 1, 23)

    reply = _reply(db, ["Christmas"])

    assert "Expected sales cover 20 December 2026 to 23 January 2027." in reply
    assert f"we expect to sell about {_ceil(expected)}." in _bullet(reply, CREAM_NAME)


def test_stock_on_the_way_counts_towards_enough(db):
    _load(db)
    _set_stock(db, CREAM, 5)
    product, events = _product(db, CREAM)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))
    _supplier_order(db, "sent", [(CREAM, 12, 3, 3)], decided=at(2026, 12, 14))
    assert 5 + product.on_the_way_qty < expected <= 5 + product.on_the_way_qty + 36

    line = _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    assert line.startswith(f"- {CREAM_NAME} has 5 in stock, {normalize_number(str(product.on_the_way_qty + 36))} on the way, and we expect")


def test_an_event_that_is_over_by_the_first_day_of_the_window_has_no_check(db):
    _load(db)
    last_day = date(2026, 12, 26)

    def checked(as_of):
        return {event.name for event in _data(db, as_of).events if event.state == event_stock.CHECK}

    assert "Christmas" in checked(date(2026, 12, 25))
    assert checked(last_day) == {"New Year"}
    assert "Christmas" not in _reply(db, as_of=last_day)
    assert _reply(db, ["Christmas"], as_of=last_day) == "Christmas is over, so there is no stock to check for it."
    with db.pool.connection() as conn:
        conn.execute("update events set sales_rise_to = '2026-12-28' where name = 'Christmas'")
    assert "Christmas" in checked(last_day)


def test_an_event_starting_later_says_when_checks_begin(db):
    _load(db)

    reply = _reply(db, ["Chinese New Year"])

    start = scalar(db, "select starts_on from events where name = 'Chinese New Year'")
    assert start > TODAY + timedelta(days=30)
    assert reply == (
        f"Chinese New Year starts on {start.day} {start.strftime('%B')} {start.year}. "
        "We check stock for an Event from 30 days before it starts."
    )


def test_event_names_match_ignoring_case_and_outer_spaces(db):
    _load(db)

    assert _reply(db, ["  christmas "]) == _reply(db, ["Christmas"])
    assert _reply(db, ["CHRISTMAS", "christmas"]) == _reply(db, ["Christmas"])


def test_a_name_our_records_do_not_hold_gets_the_no_such_event_reply(db):
    _load(db)
    expected = (UNKNOWN_EVENT_REPLY, event_stock._reply_view())

    assert event_stock.answer(_data(db), ["Christmass"]) == expected
    assert event_stock.answer(_data(db), ["Easter"]) == expected
    assert event_stock.answer(_data(db), ["Christ"]) == expected
    assert event_stock.answer(_data(db), ["Christmas"], "NOT-A-SKU") == answers.ask_what_meant()


def test_the_no_such_event_reply_never_repeats_the_name_and_lists_events_not_over(db):
    _load(db)

    reply = _reply(db, ["Easter"])

    assert "Easter" not in reply
    assert reply == UNKNOWN_EVENT_REPLY
    assert "Christmas" in reply and "Holy Week" in reply
    assert "is over" not in reply
    last_day = _reply(db, ["Easter"], as_of=date(2026, 12, 26))
    assert "Christmas" not in last_day and "New Year" in last_day


def test_with_no_event_left_the_no_such_event_reply_has_no_list(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("delete from events where name <> 'Christmas'")

    assert _reply(db, ["Easter"], as_of=date(2027, 4, 15)) == "We have no Event by that name in our records."


def test_known_names_are_answered_and_the_unknown_sentence_comes_last_without_the_list(db):
    _load(db)

    reply = _reply(db, ["Easter", "Christmas"])

    assert reply == _reply(db, ["Christmas"]) + "\n\nWe have no Event by that name in our records."
    assert "Easter" not in reply


def test_a_name_shared_by_an_over_event_and_a_current_one_answers_only_the_current_one(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " values ('Christmas', '2025-12-24', '2025-12-26', '2025-12-20', '2025-12-26', 2, %s)",
            ([CREAM],),
        )
    expected = _reply(db, ["Christmas"], as_of=TODAY)

    assert "is over" not in expected
    assert expected.splitlines()[1] == CHRISTMAS_PERIOD
    assert "\n\n" not in expected
    assert expected.splitlines()[0] == "We have enough stock for Christmas on every product we track for it."


def test_is_over_is_said_only_when_every_event_with_that_name_is_over(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " values ('Christmas', '2025-12-24', '2025-12-26', '2025-12-20', '2025-12-26', 2, %s)",
            ([CREAM],),
        )

    assert _reply(db, ["Christmas"], as_of=date(2026, 12, 26)) == "Christmas is over, so there is no stock to check for it."


def test_no_event_in_the_next_30_days(db):
    _load(db)

    assert event_stock.answer(_data(db, date(2027, 4, 15)), []) == (NO_EVENT_SOON, event_stock._reply_view())


def test_an_event_that_tracks_no_products(db):
    _load(db)
    with db.pool.connection() as conn:
        conn.execute("update events set affected_skus = '{}' where name = 'Christmas'")

    reply = _reply(db, ["Christmas"])

    assert reply == "Christmas tracks no products, so there is no stock to check for it."
    assert _reply(db).startswith("Christmas tracks no products, so there is no stock to check for it.\n\nWe have enough stock for New Year")


def test_one_product_can_be_asked_about(db):
    _load(db)
    product, events = _product(db, CREAM)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))

    for asked in (CREAM, CREAM.lower(), CREAM_NAME):
        assert _reply(db, ["Christmas"], asked).splitlines() == [
            f"We have enough stock of {CREAM_NAME} for Christmas.",
            CHRISTMAS_PERIOD,
            f"- {CREAM_NAME} has {normalize_number(str(product.stock_qty))} in stock and we expect to sell about {_ceil(expected)}. We sold 66 in December 2025.",
        ]
    _set_stock(db, CREAM, 5)
    assert _reply(db, ["Christmas"], CREAM).splitlines()[0] == f"We are short on {CREAM_NAME} for Christmas."
    assert _reply(db, ["Christmas"], CREAM).splitlines()[-1] == f"Order more {CREAM_NAME} first."


def test_a_product_the_event_does_not_track(db):
    _load(db)

    assert _reply(db, ["New Year"], "SAU-CAR-750") == "New Year does not track Salted Caramel Syrup 750ml."
    assert _reply(db, [], "SAU-CAR-750").startswith("We have enough stock of Salted Caramel Syrup 750ml for Christmas.")
    assert "New Year" not in _reply(db, [], "SAU-CAR-750")


def test_the_reply_view_has_the_shape_of_the_other_code_written_replies(db):
    _load(db)

    view = event_stock.answer(_data(db), ["Christmas"])[1]

    assert view == {**answers.empty_advice_view(), "key": "event_stock", "links": [{"label": "Inventory", "href": "/inventory"}]}


def test_quantities_have_no_trailing_zeros(db):
    _load(db)
    _set_stock(db, CREAM, Decimal("20.500"))
    _supplier_order(db, "sent", [(CREAM, 12, 1, 1)], decided=at(2026, 12, 14))

    line = _bullet(_reply(db, ["Christmas"]), CREAM_NAME)

    assert " 20.5 in stock" in line
    assert "000" not in line


def test_the_sold_sentence_uses_the_month_a_year_before_the_events_start(db):
    _load(db)
    _clear_orders(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " values ('January Sale', '2027-01-05', '2027-01-08', '2027-01-03', '2027-01-08', 2, %s)",
            ([CREAM],),
        )
    _order(db, KAPE, "confirmed", at(2025, 12, 10), 10, lines=[(CREAM, 99)])
    _order(db, KAPE, "confirmed", at(2026, 1, 12), 10, lines=[(CREAM, 7)])
    _order(db, KAPE, "confirmed", at(2026, 1, 20), 10, lines=[(BUTTER, 4)])
    _order(db, KAPE, "draft", at(2026, 1, 21), 10, lines=[(CREAM, 500)])

    reply = _reply(db, ["January Sale"])

    assert _bullet(reply, CREAM_NAME).endswith(" We sold 7 in January 2026.")
    assert _row(db, "January Sale", CREAM).last_year_label == "January 2026"
    assert "December 2025" not in reply


def test_a_month_with_orders_but_none_of_the_product_says_none(db):
    _load(db)
    _clear_orders(db)
    _order(db, KAPE, "confirmed", at(2025, 12, 10), 10, lines=[(BUTTER, 4)])

    reply = _reply(db, ["Christmas"])

    assert _bullet(reply, CREAM_NAME).endswith(" We sold none in December 2025.")
    assert _bullet(reply, BUTTER_NAME).endswith(" We sold 4 in December 2025.")
    assert _row(db, "Christmas", CREAM).sold_last_year == 0


def test_a_month_with_no_orders_at_all_leaves_the_sold_sentence_out(db):
    _load(db)
    _clear_orders(db)
    _order(db, KAPE, "confirmed", at(2026, 1, 12), 10, lines=[(CREAM, 7)])

    reply = _reply(db, ["Christmas"])

    assert _row(db, "Christmas", CREAM).sold_last_year is None
    assert "We sold" not in reply
    assert "December 2025" not in reply
    assert _bullet(reply, CREAM_NAME).endswith(".")


def test_the_snapshot_text_holds_no_expected_sales_figure(db):
    _load(db)
    text = build_snapshot(db, TODAY).text
    product, events = _product(db, ESPRESSO)
    expected, _ = _expected_through(product, events, TODAY, date(2026, 12, 26))

    assert "Event stock check" not in text
    assert "expected sales" not in text
    assert "short by" not in text
    assert f"expected sales {_ceil(expected)}" not in text


def test_the_checker_refuses_an_event_figure_the_snapshot_does_not_hold(db):
    _load(db)
    snap = build_snapshot(db, TODAY)
    product, events = _product(db, ESPRESSO)
    christmas = _ceil(_expected_through(product, events, TODAY, date(2026, 12, 26))[0])
    new_year = _ceil(_expected_through(product, events, TODAY, date(2027, 1, 1))[0])
    assert (christmas, new_year) == ("41", "78")

    assert answers.check_reply(f"For New Year:\n- {ESPRESSO_NAME} has expected sales of {christmas}.", snap) is not None
    assert answers.check_reply(f"For New Year:\n- {ESPRESSO_NAME} has expected sales of {new_year}.", snap) is not None
    assert answers.check_reply(f"For Christmas, {ESPRESSO_NAME} has expected sales of {new_year}.", snap) is not None


def _faked_model(monkeypatch, *decisions):
    calls = []

    def fake_invoke(agent_name, model, instruction, prompt, schema):
        calls.append(prompt)
        return decisions[min(len(calls), len(decisions)) - 1]

    monkeypatch.setattr(agents, "invoke_llm", fake_invoke)
    return calls


def _handle(db, text=STAFF_QUESTION):
    goal_id = staff_call(db, "select create_goal('question', %s)", text)
    return goal_id, runner.handle_goal(db, goal_id, TODAY)


def test_the_saved_reply_is_the_codes_text_whatever_the_ai_puts_in_reply(db, monkeypatch):
    _load(db)
    expected = _reply(db, ["Christmas"])
    _faked_model(
        monkeypatch,
        context.ChatDecision(answer="event_stock", event_names=["christmas"], reply=f"For Christmas, {ESPRESSO_NAME} expects 999 and we are short by 5."),
    )

    goal_id, result = _handle(db)

    assert result["reply"] == expected
    assert result["reply_view"] == {**answers.empty_advice_view(), "key": "event_stock", "links": [{"label": "Inventory", "href": "/inventory"}]}
    assert scalar(db, "select reply from goals where id = %s", goal_id) == expected
    assert "999" not in expected


def test_a_failed_first_answer_that_retries_as_event_stock_saves_the_codes_text(db, monkeypatch):
    _load(db)
    expected = _reply(db, ["Christmas"])
    calls = _faked_model(
        monkeypatch,
        context.ChatDecision(answer="reply", reply=f"For New Year:\n- {ESPRESSO_NAME} has expected sales of 41."),
        context.ChatDecision(answer="event_stock", event_names=["Christmas"], reply="Christmas expects 12345."),
    )

    goal_id, result = _handle(db)

    assert len(calls) == 2
    assert "numbers that are not in the snapshot: 41" in calls[1]
    assert result["reply"] == expected
    assert result["reply_view"]["key"] == "event_stock"
    assert scalar(db, "select reply from goals where id = %s", goal_id) == expected


def test_an_unknown_event_name_through_handle_goal_gets_the_no_such_event_reply(db, monkeypatch):
    _load(db)
    _faked_model(monkeypatch, context.ChatDecision(answer="event_stock", event_names=["Easter"]))

    _, result = _handle(db)

    assert result["reply"] == UNKNOWN_EVENT_REPLY
    assert result["reply_view"]["key"] == "event_stock"


def test_the_ai_is_told_to_use_event_stock_and_never_state_event_figures():
    text = agents.INSTRUCTIONS["operations"]

    assert "`event_stock`" in text
    assert "never state expected sales or a shortage for an Event" in text
    assert "Preparing for an Event" not in text
    assert "Event stock check" not in text
    assert "event_stock" in context.CHAT_DECISION_ANSWERS
    assert context.ChatDecision(answer="event_stock").event_names == []
