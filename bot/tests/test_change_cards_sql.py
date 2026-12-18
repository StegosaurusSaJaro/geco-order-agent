import json

import pytest
from psycopg import errors

from conftest import scalar
from test_change_cards import OAT_SKU, SUPPLIER, _change, _sent_order
from test_team_answers import _ask, _scripted_model
from test_supplier_sql import acting_as
from test_team_store import _seed_prototype

STAFF_ID = "00000000-0000-4000-8000-000000000001"
OTHER_STAFF_ID = "00000000-0000-4000-8000-000000000002"
EVENT_OLD = {
    "name": "Christmas",
    "starts_on": "2026-12-25",
    "ends_on": "2026-12-26",
    "sales_rise_from": "2026-12-14",
    "sales_rise_to": "2026-12-24",
    "multiplier": 1.5,
    "affected_skus": ["DRY-CRM-1L", "DRY-BTR-250", "COF-COC-1K"],
}
NEW_EVENT = {
    "name": "Valentines",
    "starts_on": "2027-02-14",
    "ends_on": "2027-02-14",
    "sales_rise_from": "2027-02-07",
    "sales_rise_to": "2027-02-13",
    "multiplier": 2,
    "affected_skus": [OAT_SKU],
}


def make_card(db, kind, target_id, old_value, new_value, label="Target") -> int:
    with db.pool.connection() as conn, conn.transaction():
        goal_id = conn.execute("insert into goals (kind, staff_text) values ('question', 'change') returning id").fetchone()["id"]
        return conn.execute(
            "insert into change_cards (goal_id, kind, target_id, target_label, summary, old_value, new_value)"
            " values (%s, %s, %s, %s, 'summary', %s::jsonb, %s::jsonb) returning id",
            (goal_id, kind, target_id, label, json.dumps(old_value) if old_value is not None else None, json.dumps(new_value)),
        ).fetchone()["id"]


def apply(db, card_id: int, staff_id: str = STAFF_ID) -> dict:
    with acting_as(db, "authenticated", staff_id) as conn:
        return conn.execute("select apply_change_card(%s)", (card_id,)).fetchone()["apply_change_card"]


def card_row(db, card_id: int) -> dict:
    with db.pool.connection() as conn:
        return conn.execute("select * from change_cards where id = %s", (card_id,)).fetchone()


def stock(db, sku: str = OAT_SKU) -> int:
    return scalar(db, "select stock_qty from products where sku = %s", sku)


def customer_id(db, name: str) -> str:
    return scalar(db, "select id::text from customers where name = %s", name)


def test_anon_and_bot_cannot_apply_a_card(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    for role in ("anon", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), acting_as(db, role) as conn:
            conn.execute("select apply_change_card(%s)", (card_id,))
    assert stock(db) == 60


def test_signed_in_role_without_a_user_is_refused(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "authenticated") as conn:
        conn.execute("select apply_change_card(%s)", (card_id,))
    assert stock(db) == 60


def test_function_is_security_definer_with_pinned_search_path(db):
    row = scalar(db, "select prosecdef and proconfig = array['search_path=pg_catalog, public, pg_temp'] from pg_proc where proname = 'apply_change_card'")
    assert row is True


def test_staff_cannot_write_cards_directly(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    for sql in ("update change_cards set status = 'done'", "delete from change_cards", "insert into change_cards (goal_id, kind, target_label, summary, new_value) values (1, 'stock', 'x', 'x', '1')"):
        with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "authenticated", STAFF_ID) as conn:
            conn.execute(sql)
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        assert conn.execute("select count(*) as n from change_cards where id = %s", (card_id,)).fetchone()["n"] == 1
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "anon") as conn:
        conn.execute("select * from change_cards")


def test_unknown_card_is_an_error(db):
    with pytest.raises(errors.InvalidParameterValue):
        apply(db, 999999)


def test_stock_card_is_applied_and_logs_who_confirmed(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    assert apply(db, card_id) == {"result": "Done", "reason": "Applied."}

    row = card_row(db, card_id)
    assert stock(db) == 45
    assert (row["status"], str(row["confirmed_by"])) == ("done", STAFF_ID) and row["confirmed_at"] is not None


def test_minimum_stock_card_is_applied(db):
    _seed_prototype(db)
    card_id = make_card(db, "minimum_stock", OAT_SKU, 20, 35)

    assert apply(db, card_id)["result"] == "Done"
    assert scalar(db, "select min_stock from products where sku = %s", OAT_SKU) == 35


def test_stale_stock_card_is_refused_and_applies_nothing(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 58 where sku = %s", (OAT_SKU,))

    result = apply(db, card_id)

    assert result["result"] == "Stale"
    assert stock(db) == 58
    assert card_row(db, card_id)["status"] == "stale"
    assert apply(db, card_id)["result"] == "Stale"


def test_card_for_a_removed_product_is_stale(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", "GONE-SKU", 60, 45)

    assert apply(db, card_id)["result"] == "Stale"


@pytest.mark.parametrize("new_value", [-1, 2.5, 1000001, "ten", None])
def test_stock_card_with_a_value_not_allowed_is_refused(db, new_value):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, new_value)

    result = apply(db, card_id)

    assert result["result"] == "Refused"
    assert stock(db) == 60
    assert card_row(db, card_id)["status"] == "refused"


def test_card_applied_twice_changes_nothing_the_second_time(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)
    assert apply(db, card_id)["result"] == "Done"
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 60 where sku = %s", (OAT_SKU,))
    confirmed_at = card_row(db, card_id)["confirmed_at"]

    second = apply(db, card_id, OTHER_STAFF_ID)

    assert second["result"] == "Done"
    assert stock(db) == 60
    row = card_row(db, card_id)
    assert (str(row["confirmed_by"]), row["confirmed_at"]) == (STAFF_ID, confirmed_at)


def test_pause_and_resume_cards_are_applied(db):
    _seed_prototype(db)
    active, paused = customer_id(db, "Corner Cafe"), customer_id(db, "Juice Bar")
    scalar(db, "update customers set follow_ups_stopped_by = 'staff' where id = %s returning 1", paused)
    pause_id = make_card(db, "follow_ups", active, {"paused": False}, {"paused": True})
    resume_id = make_card(db, "follow_ups", paused, {"paused": True}, {"paused": False})

    assert apply(db, pause_id)["result"] == "Done"
    assert apply(db, resume_id)["result"] == "Done"

    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s", active) is True
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s", paused) is True


def test_resume_card_is_refused_when_the_buyer_stopped_follow_ups(db):
    _seed_prototype(db)
    paused = customer_id(db, "Juice Bar")
    scalar(db, "update customers set follow_ups_stopped_by = 'buyer' where id = %s returning 1", paused)
    card_id = make_card(db, "follow_ups", paused, {"paused": True}, {"paused": False})

    assert apply(db, card_id)["result"] == "Refused"

    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s", paused) is True


def test_resume_card_for_a_stop_with_no_recorded_source_is_refused(db):
    _seed_prototype(db)
    paused = customer_id(db, "Juice Bar")
    card_id = make_card(db, "follow_ups", paused, {"paused": True}, {"paused": False})

    assert apply(db, card_id)["result"] == "Refused"


def test_pause_card_records_staff_and_resume_card_then_clears_it(db):
    _seed_prototype(db)
    active = customer_id(db, "Corner Cafe")
    pause_id = make_card(db, "follow_ups", active, {"paused": False}, {"paused": True})
    resume_id = make_card(db, "follow_ups", active, {"paused": True}, {"paused": False})

    assert apply(db, pause_id)["result"] == "Done"
    assert scalar(db, "select follow_ups_stopped_by from customers where id = %s", active) == "staff"
    assert apply(db, resume_id)["result"] == "Done"
    assert scalar(db, "select follow_ups_stopped_by is null and follow_ups_stopped_at is null from customers where id = %s", active) is True


def cancel(db, card_id: int, staff_id: str = STAFF_ID) -> dict:
    with acting_as(db, "authenticated", staff_id) as conn:
        return conn.execute("select cancel_change_card(%s)", (card_id,)).fetchone()["cancel_change_card"]


def test_anon_and_bot_cannot_cancel_a_card(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    for role in ("anon", "service_role"):
        with pytest.raises(errors.InsufficientPrivilege), acting_as(db, role) as conn:
            conn.execute("select cancel_change_card(%s)", (card_id,))
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "authenticated") as conn:
        conn.execute("select cancel_change_card(%s)", (card_id,))
    assert card_row(db, card_id)["status"] == "pending"


def test_cancel_marks_a_pending_card_cancelled_and_logs_who(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)

    assert cancel(db, card_id)["result"] == "Cancelled"

    row = card_row(db, card_id)
    assert (row["status"], str(row["confirmed_by"])) == ("cancelled", STAFF_ID) and row["confirmed_at"] is not None
    assert stock(db) == 60


def test_apply_on_a_cancelled_card_changes_nothing(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)
    cancel(db, card_id)

    assert apply(db, card_id, OTHER_STAFF_ID)["result"] == "Cancelled"

    assert stock(db) == 60
    assert str(card_row(db, card_id)["confirmed_by"]) == STAFF_ID


def test_cancel_on_a_decided_card_returns_the_stored_result_and_changes_nothing(db):
    _seed_prototype(db)
    card_id = make_card(db, "stock", OAT_SKU, 60, 45)
    apply(db, card_id)

    assert cancel(db, card_id, OTHER_STAFF_ID)["result"] == "Done"

    assert (card_row(db, card_id)["status"], stock(db)) == ("done", 45)


def test_cancel_function_is_security_definer_with_pinned_search_path(db):
    row = scalar(db, "select prosecdef and proconfig = array['search_path=pg_catalog, public, pg_temp'] from pg_proc where proname = 'cancel_change_card'")
    assert row is True


def test_follow_up_card_is_stale_when_the_setting_changed(db):
    _seed_prototype(db)
    account = customer_id(db, "Corner Cafe")
    card_id = make_card(db, "follow_ups", account, {"paused": False}, {"paused": True})
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update customers set follow_ups_stopped_at = now() where id = %s", (account,))

    assert apply(db, card_id)["result"] == "Stale"


def test_follow_up_card_for_a_removed_account_is_stale(db):
    _seed_prototype(db)
    card_id = make_card(db, "follow_ups", "11111111-1111-4111-8111-111111111111", {"paused": False}, {"paused": True})

    assert apply(db, card_id)["result"] == "Stale"


def test_add_event_card_is_applied(db):
    _seed_prototype(db)
    card_id = make_card(db, "event", None, None, NEW_EVENT)

    assert apply(db, card_id)["result"] == "Done"

    row = scalar(db, "select to_jsonb(e) - 'id' - 'created_at' - 'created_by' from events e where name = 'Valentines'")
    assert row["affected_skus"] == [OAT_SKU] and row["multiplier"] == 2
    assert scalar(db, "select created_by::text from events where name = 'Valentines'") == STAFF_ID


def test_edit_event_card_is_applied_then_stale_if_the_event_moved_on(db):
    _seed_prototype(db)
    event_id = str(scalar(db, "select id from events where name = 'Christmas'"))
    card_id = make_card(db, "event", event_id, EVENT_OLD, {**EVENT_OLD, "multiplier": 2})
    stale_id = make_card(db, "event", event_id, EVENT_OLD, {**EVENT_OLD, "multiplier": 3})

    assert apply(db, card_id)["result"] == "Done"
    assert scalar(db, "select multiplier from events where id = %s", int(event_id)) == 2
    assert apply(db, stale_id)["result"] == "Stale"
    assert scalar(db, "select multiplier from events where id = %s", int(event_id)) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"ends_on": "2027-02-10"},
        {"starts_on": "2027-02-30"},
        {"multiplier": 0},
        {"multiplier": 1000},
        {"name": "   "},
        {"affected_skus": ["NOT-A-SKU"]},
        {"sales_rise_to": "2027-02-01"},
    ],
)
def test_event_card_with_values_not_allowed_is_refused(db, bad):
    _seed_prototype(db)
    card_id = make_card(db, "event", None, None, {**NEW_EVENT, **bad})

    assert apply(db, card_id)["result"] == "Refused"
    assert scalar(db, "select count(*) from events where name = 'Valentines' or name = '   '") == 0


def test_supplier_order_arrived_card_adds_the_stock_once(db):
    _seed_prototype(db)
    order_id = _sent_order(db)
    card_id = make_card(db, "supplier_order_arrived", str(order_id), {"status": "sent", "lines": [{"sku": OAT_SKU, "qty": 20}]}, {"status": "received"})

    assert apply(db, card_id)["result"] == "Done"
    assert stock(db) == 80
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "received"
    assert scalar(db, "select received_by::text from supplier_orders where id = %s", order_id) == STAFF_ID
    assert apply(db, card_id)["result"] == "Done"
    assert stock(db) == 80


def test_supplier_order_card_is_stale_once_the_order_is_received_or_missing(db):
    _seed_prototype(db)
    order_id = _sent_order(db)
    old = {"status": "sent", "lines": [{"sku": OAT_SKU, "qty": 20}]}
    first = make_card(db, "supplier_order_arrived", str(order_id), old, {"status": "received"})
    second = make_card(db, "supplier_order_arrived", str(order_id), old, {"status": "received"})
    missing = make_card(db, "supplier_order_arrived", "999999", old, {"status": "received"})

    assert apply(db, first)["result"] == "Done"
    assert apply(db, second)["result"] == "Stale"
    assert apply(db, missing)["result"] == "Stale"
    assert stock(db) == 80


def test_supplier_order_card_with_changed_lines_is_stale(db):
    _seed_prototype(db)
    order_id = _sent_order(db)
    card_id = make_card(db, "supplier_order_arrived", str(order_id), {"status": "sent", "lines": [{"sku": OAT_SKU, "qty": 30}]}, {"status": "received"})

    assert apply(db, card_id)["result"] == "Stale"
    assert stock(db) == 60


def test_add_event_card_is_stale_if_the_event_was_added_meanwhile(db):
    _seed_prototype(db)
    first = make_card(db, "event", None, None, NEW_EVENT)
    second = make_card(db, "event", None, None, NEW_EVENT)

    assert apply(db, first)["result"] == "Done"
    assert apply(db, second)["result"] == "Stale"
    assert scalar(db, "select count(*) from events where name = 'Valentines'") == 1


def _confirm_made_card(db, monkeypatch, request: dict) -> dict:
    _scripted_model(monkeypatch, [_change(request)])
    cards = _ask(db, "change something")["reply_view"]["cards"]
    assert len(cards) == 1
    return apply(db, cards[0]["id"])


def test_cards_the_bot_makes_are_applied_by_the_function(db, monkeypatch):
    _seed_prototype(db)
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 60.5 where sku = %s", (OAT_SKU,))
    account = customer_id(db, "Corner Cafe")
    paused = customer_id(db, "Juice Bar")
    scalar(db, "update customers set follow_ups_stopped_by = 'staff' where id = %s returning 1", paused)
    order_id = _sent_order(db)

    assert _confirm_made_card(db, monkeypatch, {"kind": "stock", "sku": OAT_SKU, "quantity": 45})["result"] == "Done"
    assert stock(db) == 45
    assert _confirm_made_card(db, monkeypatch, {"kind": "minimum_stock", "sku": OAT_SKU, "quantity": 35})["result"] == "Done"
    assert scalar(db, "select min_stock from products where sku = %s", OAT_SKU) == 35
    assert _confirm_made_card(db, monkeypatch, {"kind": "follow_ups", "account": "Corner Cafe", "paused": True})["result"] == "Done"
    assert scalar(db, "select follow_ups_stopped_at is not null from customers where id = %s", account) is True
    assert _confirm_made_card(db, monkeypatch, {"kind": "follow_ups", "account": "Juice Bar", "paused": False})["result"] == "Done"
    assert scalar(db, "select follow_ups_stopped_at is null from customers where id = %s", paused) is True
    assert _confirm_made_card(db, monkeypatch, {"kind": "event", "event_name": "Christmas", "multiplier": 2})["result"] == "Done"
    assert scalar(db, "select multiplier from events where name = 'Christmas'") == 2
    add = {"kind": "event", "name": "Valentines", "starts_on": "2027-02-14", "ends_on": "2027-02-14", "sales_rise_from": "2027-02-07", "sales_rise_to": "2027-02-13", "multiplier": 1.25, "skus": []}
    assert _confirm_made_card(db, monkeypatch, add)["result"] == "Done"
    assert scalar(db, "select affected_skus from events where name = 'Valentines'") == []
    assert _confirm_made_card(db, monkeypatch, {"kind": "supplier_order_arrived", "supplier": SUPPLIER})["result"] == "Done"
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "received"
    assert stock(db) == 65


def test_a_card_made_by_the_bot_goes_stale_when_stock_moves_before_the_tap(db, monkeypatch):
    _seed_prototype(db)
    _scripted_model(monkeypatch, [_change({"kind": "stock", "sku": OAT_SKU, "quantity": 45})])
    card = _ask(db, "change something")["reply_view"]["cards"][0]
    with db.pool.connection() as conn, conn.transaction():
        conn.execute("update products set stock_qty = 61 where sku = %s", (OAT_SKU,))

    assert apply(db, card["id"])["result"] == "Stale"
    assert stock(db) == 61
