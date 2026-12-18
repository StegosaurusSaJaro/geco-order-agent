from datetime import datetime, timedelta
import json

import pytest

from geco_bot.team import agents, calc, changes, context, store
from test_supplier_sql import create_job, draft_order, review_order
from test_team_answers import _ask, _scripted_model
from test_team_store import _seed_prototype

OAT_SKU = "DRY-OAT-1L"
ACCOUNT_ACTIVE = "Corner Cafe"
ACCOUNT_PAUSED = "Juice Bar"
SUPPLIER = "Oat Co"


def _change(*requests: dict, answer: str = "change") -> context.ChatDecision:
    return context.ChatDecision(answer=answer, change_requests=[changes.ChangeProposal(**request) for request in requests])


def _cards(db) -> list[dict]:
    with db.pool.connection() as conn:
        return conn.execute("select * from change_cards order by id").fetchall()


def _scalar(db, sql: str, *params):
    with db.pool.connection() as conn:
        return next(iter(conn.execute(sql, params).fetchone().values()))


def _sent_order(db) -> int:
    order_id = draft_order(db, create_job(db), [{"sku": OAT_SKU, "packs": 2}], SUPPLIER)
    review_order(db, order_id, "approve", [{"sku": OAT_SKU, "packs": 2}])
    return order_id


def _ask_with(db, monkeypatch, decision: context.ChatDecision, text: str = "change something"):
    _scripted_model(monkeypatch, [decision])
    return _ask(db, text)


def test_stock_count_makes_a_card_and_changes_nothing(db, monkeypatch):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 45}))

    card = result["reply_view"]["cards"][0]
    assert (card["kind"], card["old_value"], card["new_value"]) == ("stock", 60, 45)
    assert "Oat Milk" in card["summary"]
    assert _scalar(db, "select stock_qty from products where sku = %s", OAT_SKU) == 60
    stored = _cards(db)
    assert len(stored) == 1 and stored[0]["status"] == "pending" and stored[0]["confirmed_by"] is None


def test_minimum_stock_makes_a_card(db, monkeypatch):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "minimum_stock", "sku": OAT_SKU, "quantity": 35}))

    card = result["reply_view"]["cards"][0]
    assert (card["kind"], card["old_value"], card["new_value"]) == ("minimum_stock", 20, 35)
    assert _scalar(db, "select min_stock from products where sku = %s", OAT_SKU) == 20


def test_add_event_makes_a_card(db, monkeypatch):
    _seed_prototype(db)
    request = {
        "kind": "event",
        "name": "Valentines",
        "starts_on": "2027-02-14",
        "ends_on": "2027-02-14",
        "sales_rise_from": "2027-02-07",
        "sales_rise_to": "2027-02-13",
        "multiplier": 1.5,
        "skus": ["DRY-CRM-1L", "Butter"],
    }

    result = _ask_with(db, monkeypatch, _change(request))

    card = result["reply_view"]["cards"][0]
    assert card["old_value"] is None
    assert card["new_value"]["affected_skus"] == ["DRY-CRM-1L", "DRY-BTR-250"]
    assert card["new_value"]["multiplier"] == 1.5
    assert _scalar(db, "select count(*) from events where name = 'Valentines'") == 0


def test_edit_event_keeps_unchanged_fields(db, monkeypatch):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "event", "event_name": "christmas", "multiplier": 2}))

    card = result["reply_view"]["cards"][0]
    assert card["old_value"]["multiplier"] == 1.5
    assert card["new_value"]["multiplier"] == 2
    assert card["new_value"]["starts_on"] == "2026-12-25"
    assert card["new_value"]["affected_skus"] == card["old_value"]["affected_skus"]


def test_pause_and_resume_make_cards(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn:
        conn.execute("update customers set follow_ups_stopped_by = 'staff' where name = %s", (ACCOUNT_PAUSED,))
    result = _ask_with(
        db,
        monkeypatch,
        _change({"kind": "follow_ups", "account": ACCOUNT_ACTIVE, "paused": True}, {"kind": "follow_ups", "account": ACCOUNT_PAUSED, "paused": False}),
    )

    cards = result["reply_view"]["cards"]
    assert [(card["old_value"], card["new_value"]) for card in cards] == [({"paused": False}, {"paused": True}), ({"paused": True}, {"paused": False})]
    assert [card["summary"] for card in cards] == [
        f"Follow-ups for {ACCOUNT_ACTIVE}: on to paused",
        f"Follow-ups for {ACCOUNT_PAUSED}: paused to on",
    ]
    assert _scalar(db, "select count(*) from customers where follow_ups_stopped_at is not null") == 1


def test_resume_card_is_not_made_when_the_buyer_stopped_follow_ups(db, monkeypatch):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "follow_ups", "account": ACCOUNT_PAUSED, "paused": False}))

    assert _cards(db) == []
    assert result["reply_view"]["cards"] == []
    assert "turned follow-ups off" in result["reply"] and "only they can turn them back on" in result["reply"]


def test_reply_with_a_card_is_not_advice_only(db, monkeypatch):
    _seed_prototype(db)

    made = _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 45}))
    refused = _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 60}))

    assert made["reply_view"]["advice_only"] is False
    assert refused["reply_view"]["advice_only"] is True


def test_second_event_with_the_same_name_is_refused_and_said(db, monkeypatch):
    _seed_prototype(db)
    base = {"kind": "event", "starts_on": "2027-03-01", "ends_on": "2027-03-02", "sales_rise_from": "2027-02-20", "sales_rise_to": "2027-02-28", "multiplier": 1.5, "skus": [OAT_SKU]}

    result = _ask_with(db, monkeypatch, _change({**base, "name": "Spring Sale"}, {**base, "name": "spring sale", "starts_on": "2027-04-01", "ends_on": "2027-04-02"}))

    assert len(result["reply_view"]["cards"]) == 1
    assert "spring sale is already an Event name" in result["reply"]


@pytest.mark.parametrize("days_from_today", [-400, 800])
def test_event_dates_outside_one_year_back_and_two_ahead_get_no_card(db, monkeypatch, days_from_today):
    _seed_prototype(db)
    day = (datetime.now(calc.MANILA_TZ).date() + timedelta(days=days_from_today)).isoformat()
    request = {"kind": "event", "name": "Far Away", "starts_on": day, "ends_on": day, "sales_rise_from": day, "sales_rise_to": day, "multiplier": 1.5, "skus": [OAT_SKU]}

    result = _ask_with(db, monkeypatch, _change(request))

    assert _cards(db) == []
    assert "must be between" in result["reply"]


def test_event_dates_in_the_year_1_or_9999_get_no_card(db, monkeypatch):
    _seed_prototype(db)
    request = {"kind": "event", "name": "Forever", "starts_on": "0001-01-01", "ends_on": "9999-12-31", "sales_rise_from": "0001-01-01", "sales_rise_to": "9999-12-31", "multiplier": 999.99, "skus": [OAT_SKU]}

    _ask_with(db, monkeypatch, _change(request))

    assert _cards(db) == []


def test_two_products_with_the_same_name_get_no_card(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into products (sku, name, category, unit_code, list_price, stock_qty, cost, min_stock, pack_size, supplier, supplier_days)"
            " select 'TWIN-OAT', name, category, unit_code, list_price, stock_qty, cost, min_stock, pack_size, supplier, supplier_days from products where sku = %s",
            (OAT_SKU,),
        )

    result = _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": "Oat Milk", "quantity": 45}))

    assert _cards(db) == []
    assert "more than one product" in result["reply"]


def test_two_accounts_with_the_same_name_get_no_card(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into customers (id, name, kind, tier_id, telegram_user_id)"
            " select gen_random_uuid(), name, kind, tier_id, telegram_user_id - 1000 from customers where name = %s",
            (ACCOUNT_ACTIVE,),
        )

    result = _ask_with(db, monkeypatch, _change({"kind": "follow_ups", "account": ACCOUNT_ACTIVE, "paused": True}))

    assert _cards(db) == []
    assert "more than one Account" in result["reply"]


def test_two_events_with_the_same_name_get_no_card(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn:
        conn.execute(
            "insert into events (name, starts_on, ends_on, sales_rise_from, sales_rise_to, multiplier, affected_skus)"
            " select name, starts_on + 365, ends_on + 365, sales_rise_from + 365, sales_rise_to + 365, multiplier, affected_skus from events where name = 'Christmas'"
        )

    result = _ask_with(db, monkeypatch, _change({"kind": "event", "event_name": "Christmas", "multiplier": 2}))

    assert _cards(db) == []
    assert "more than one Event" in result["reply"]


def test_supplier_order_arrived_makes_a_card_with_code_worked_quantities(db, monkeypatch):
    _seed_prototype(db)
    _sent_order(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "supplier_order_arrived", "supplier": "oat co"}))

    card = result["reply_view"]["cards"][0]
    assert card["old_value"]["status"] == "sent"
    assert card["old_value"]["lines"] == [{"sku": OAT_SKU, "qty": 20}]
    assert _scalar(db, "select stock_qty from products where sku = %s", OAT_SKU) == 60


@pytest.mark.parametrize(
    "request_fields",
    [
        {"kind": "stock", "sku": "NOT-A-SKU", "quantity": 5},
        {"kind": "minimum_stock", "sku": "Ghost Product", "quantity": 5},
        {"kind": "follow_ups", "account": "Nobody Cafe", "paused": True},
        {"kind": "event", "event_name": "Not An Event", "multiplier": 2},
        {"kind": "supplier_order_arrived", "supplier": "Nobody Co"},
        {"kind": "event", "name": "Bad", "starts_on": "2027-02-14", "ends_on": "2027-02-14", "sales_rise_from": "2027-02-07", "sales_rise_to": "2027-02-13", "multiplier": 1.5, "skus": ["NOT-A-SKU"]},
    ],
)
def test_card_for_something_that_does_not_exist_is_never_made(db, monkeypatch, request_fields):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change(request_fields))

    assert result["reply_view"]["cards"] == []
    assert _cards(db) == []
    assert result["reply"].startswith(changes.NO_CARD_REPLY)


@pytest.mark.parametrize("quantity", [-1, 2.5, 1000001, float("inf")])
def test_negative_or_fractional_counts_get_no_card(db, monkeypatch, quantity):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": quantity}))

    assert _cards(db) == []
    assert result["reply_view"]["cards"] == []


@pytest.mark.parametrize(
    "fields",
    [
        {"starts_on": "2027-02-30"},
        {"starts_on": "2027-02-14", "ends_on": "2027-02-10"},
        {"multiplier": 0},
        {"multiplier": 1.555},
        {"multiplier": 1000},
    ],
)
def test_event_with_unreal_dates_or_multiplier_gets_no_card(db, monkeypatch, fields):
    _seed_prototype(db)
    request = {
        "kind": "event",
        "name": "Valentines",
        "starts_on": "2027-02-14",
        "ends_on": "2027-02-14",
        "sales_rise_from": "2027-02-07",
        "sales_rise_to": "2027-02-13",
        "multiplier": 1.5,
        "skus": [OAT_SKU],
        **fields,
    }

    _ask_with(db, monkeypatch, _change(request))

    assert _cards(db) == []


def test_unchanged_value_and_unsent_supplier_order_get_no_card(db, monkeypatch):
    _seed_prototype(db)
    draft_order(db, create_job(db), [{"sku": OAT_SKU, "packs": 2}], SUPPLIER)

    _ask_with(
        db,
        monkeypatch,
        _change({"kind": "stock", "sku": OAT_SKU, "quantity": 60}, {"kind": "supplier_order_arrived", "supplier": SUPPLIER}, {"kind": "follow_ups", "account": ACCOUNT_PAUSED, "paused": True}),
    )

    assert _cards(db) == []


@pytest.mark.parametrize(
    "kind, page",
    [("price", "/inventory"), ("tier", "/signups"), ("discount", "/offers"), ("delete", "/inventory"), ("contact", "/signups")],
)
def test_price_tier_discount_delete_and_contact_get_an_answer_and_a_page_link(db, monkeypatch, kind, page):
    _seed_prototype(db)

    result = _ask_with(db, monkeypatch, _change({"kind": kind, "sku": OAT_SKU, "quantity": 30}))

    assert _cards(db) == []
    assert result["reply_view"]["cards"] == []
    assert [link["href"] for link in result["reply_view"]["links"]] == [page]
    assert "can't change" in result["reply"]


@pytest.mark.parametrize("text", ["yes", "Yes!", "ok", "do it", "OK, do it", "confirm"])
def test_typed_confirmation_changes_nothing_and_asks_no_model(db, monkeypatch, text):
    _seed_prototype(db)
    _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 45}))

    def fail(*args, **kwargs):
        raise AssertionError("model must not be called")

    monkeypatch.setattr(agents, "invoke_llm", fail)

    result = _ask(db, text)

    assert result["reply"] == changes.TYPED_CONFIRMATION_REPLY
    assert [card["status"] for card in _cards(db)] == ["pending"]
    assert _scalar(db, "select stock_qty from products where sku = %s", OAT_SKU) == 60


@pytest.mark.parametrize("text", ["do it", "ok"])
def test_typed_confirmation_with_no_card_waiting_goes_to_the_model(db, monkeypatch, text):
    _seed_prototype(db)
    prompts = _scripted_model(monkeypatch, [context.ChatDecision(answer="ask_what_meant")])

    result = _ask(db, text)

    assert len(prompts) == 1
    assert result["reply"] != changes.TYPED_CONFIRMATION_REPLY


def test_confirmation_word_inside_a_real_request_is_not_a_bare_confirmation():
    assert not changes.is_bare_confirmation("Yes, set Oat Milk stock to 45")
    assert not changes.is_bare_confirmation("")
    assert changes.is_bare_confirmation("ok do it")


def test_reply_carries_at_most_the_card_limit(db, monkeypatch):
    _seed_prototype(db)
    requests = [{"kind": "stock", "sku": sku, "quantity": 1} for sku in ("DRY-OAT-1L", "DRY-WHL-1L", "DRY-CRM-1L")]

    result = _ask_with(db, monkeypatch, _change(*requests))

    assert len(result["reply_view"]["cards"]) == changes.MAX_CARDS_PER_REPLY
    with pytest.raises(ValueError):
        _change(*requests, {"kind": "stock", "sku": "DRY-BTR-250", "quantity": 1})


def test_same_target_twice_makes_one_card(db, monkeypatch):
    _seed_prototype(db)

    _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 5}, {"kind": "stock", "sku": OAT_SKU, "quantity": 6}))

    assert len(_cards(db)) == 1


def test_typed_yes_after_a_card_leaves_it_pending_and_changes_nothing(db, monkeypatch):
    _seed_prototype(db)
    _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 45}))
    monkeypatch.setattr(agents, "invoke_llm", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("model must not be called")))

    result = _ask(db, "yes")

    assert result["reply"] == changes.TYPED_CONFIRMATION_REPLY
    stored = _cards(db)
    assert [card["status"] for card in stored] == ["pending"]
    assert _scalar(db, "select stock_qty from products where sku = %s", OAT_SKU) == 60


def test_change_and_typed_yes_replies_do_not_hide_the_plan_from_do_all(db, monkeypatch):
    _seed_prototype(db)
    _scripted_model(monkeypatch, [context.ChatDecision(answer="prepare", items=[agents.OperationsPlanItem(task="restock:DRY-CRM-1L", reason="low stock")])])
    plan = _ask(db, "what should we prepare for")["reply_view"]
    _ask_with(db, monkeypatch, _change({"kind": "stock", "sku": OAT_SKU, "quantity": 45}))
    _ask(db, "ok")

    latest = store.load_latest_question_plan(db)

    assert latest["key"] == "prepare" and latest["items"] == plan["items"]


def test_three_event_cards_fit_in_one_reply(db, monkeypatch):
    _seed_prototype(db)
    requests = [
        {"kind": "event", "name": f"Event {n}", "starts_on": "2027-03-01", "ends_on": "2027-03-02", "sales_rise_from": "2027-02-20", "sales_rise_to": "2027-02-28", "multiplier": 1.5, "skus": [s["sku"] for s in _products(db)]}
        for n in range(3)
    ]

    result = _ask_with(db, monkeypatch, _change(*requests))

    assert len(result["reply_view"]["cards"]) == 3
    assert _scalar(db, "select reply_view = %s::jsonb from goals order by id desc limit 1", json.dumps(result["reply_view"])) is True


def _products(db):
    with db.pool.connection() as conn:
        return conn.execute("select sku from products").fetchall()
