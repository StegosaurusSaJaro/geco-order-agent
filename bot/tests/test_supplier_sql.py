from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
import json
import threading

import pytest
from psycopg import errors

from conftest import scalar

STAFF_ID = "00000000-0000-4000-8000-000000000001"
SKU_A = "DRY-OAT-1L"
SKU_B = "COF-ARB-1K"
SUPPLIER_TABLES = ["supplier_orders", "supplier_order_lines"]
STAFF_CALLS = [
    "select review_supplier_order(1, 'reject', null)",
    "select receive_supplier_order(1, '[{\"sku\": \"DRY-OAT-1L\", \"qty\": 1}]'::jsonb)",
]
BOT_CALL = "select draft_supplier_order(1, '[{\"sku\": \"DRY-OAT-1L\", \"qty\": 1}]'::jsonb, null)"


@contextmanager
def acting_as(db, role: str, staff_id: str | None = None):
    with db.pool.connection() as conn, conn.transaction():
        conn.execute(f"set local role {role}")
        if staff_id:
            conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (staff_id,))
        yield conn


def create_job(db, status: str = "running") -> int:
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        goal_id = conn.execute(
            "select create_goal('goal', 'Restock', null, %s)",
            (["restock"],),
        ).fetchone()["create_goal"]
    with acting_as(db, "service_role") as conn:
        return conn.execute(
            "insert into jobs (goal_id, agent, task, reason, status)"
            " values (%s, 'restock', 'draft_supplier_order', 'Low stock', %s) returning id",
            (goal_id, status),
        ).fetchone()["id"]


def draft_order(db, job_id: int, lines: list[dict], supplier: str | None = "Oat Co") -> int:
    with acting_as(db, "service_role") as conn:
        return conn.execute(
            "select draft_supplier_order(%s, %s::jsonb, %s)",
            (job_id, json.dumps(lines), supplier),
        ).fetchone()["draft_supplier_order"]


def review_order(db, order_id: int, decision: str, lines: list[dict] | None = None) -> str:
    payload = json.dumps(lines) if lines is not None else None
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        return conn.execute(
            "select review_supplier_order(%s, %s, %s::jsonb)",
            (order_id, decision, payload),
        ).fetchone()["review_supplier_order"]


def receive_order(db, order_id: int, lines: list[dict]) -> str:
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        return conn.execute(
            "select receive_supplier_order(%s, %s::jsonb)",
            (order_id, json.dumps(lines)),
        ).fetchone()["receive_supplier_order"]


def test_supplier_order_needs_approval(db):
    job_id = create_job(db)

    with acting_as(db, "service_role") as conn:
        direct_row = conn.execute(
            "insert into supplier_orders (job_id, supplier) values (%s, 'Direct Co') returning id, status",
            (job_id,),
        ).fetchone()
    assert direct_row["status"] == "waiting"

    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "waiting"

    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 3}]) == "sent"
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "sent"
    assert scalar(
        db,
        "select approved_packs from supplier_order_lines where supplier_order_id = %s and sku = %s",
        order_id,
        SKU_A,
    ) == 3


def test_receive_twice_adds_once(db):
    job_id = create_job(db)
    before = scalar(db, "select stock_qty from products where sku = %s", SKU_A)

    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])
    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 2}]) == "sent"

    assert receive_order(db, order_id, [{"sku": SKU_A, "qty": 12}]) == "received"
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before + Decimal("12.00")
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "received"

    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        receive_order(db, order_id, [{"sku": SKU_A, "qty": 12}])
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before + Decimal("12.00")


def test_second_review_from_old_card_is_refused(db):
    job_id = create_job(db)
    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])

    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 2}]) == "sent"

    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 1}])
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        review_order(db, order_id, "reject")

    other_id = draft_order(db, job_id, [{"sku": SKU_B, "packs": 1}])
    assert review_order(db, other_id, "reject") == "rejected"
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        review_order(db, other_id, "approve", [{"sku": SKU_B, "packs": 1}])


def test_waiting_or_rejected_order_cannot_be_received(db):
    job_id = create_job(db)
    waiting_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 1}])

    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        receive_order(db, waiting_id, [{"sku": SKU_A, "qty": 5}])

    assert review_order(db, waiting_id, "reject") == "rejected"
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        receive_order(db, waiting_id, [{"sku": SKU_A, "qty": 5}])


def test_two_concurrent_drafts_for_one_product_leave_only_one(db):
    job_id = create_job(db)
    first_uncommitted = threading.Event()
    second_done = threading.Event()

    def first_attempt():
        with db.pool.connection() as conn, conn.transaction():
            conn.execute("set local role service_role")
            order_id = conn.execute(
                "select draft_supplier_order(%s, %s::jsonb, %s)",
                (job_id, json.dumps([{"sku": SKU_A, "packs": 2}]), "Oat Co"),
            ).fetchone()["draft_supplier_order"]
            first_uncommitted.set()
            second_done.wait(timeout=0.25)
        return ("ok", order_id)

    def second_attempt():
        try:
            with db.pool.connection() as conn, conn.transaction():
                conn.execute("set local role service_role")
                if not first_uncommitted.wait(timeout=5):
                    raise TimeoutError("first draft did not start")
                order_id = conn.execute(
                    "select draft_supplier_order(%s, %s::jsonb, %s)",
                    (job_id, json.dumps([{"sku": SKU_A, "packs": 2}]), "Oat Co"),
                ).fetchone()["draft_supplier_order"]
            return ("ok", order_id)
        except errors.ObjectNotInPrerequisiteState:
            return ("refused", None)
        finally:
            second_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(first_attempt)
        f2 = pool.submit(second_attempt)
        results = [f1.result(), f2.result()]

    outcomes = sorted(r[0] for r in results)
    assert outcomes == ["ok", "refused"]
    assert scalar(db, "select count(*) from supplier_orders") == 1


def test_all_zero_approval_refused_and_zero_receive_allowed(db):
    job_id = create_job(db)
    before = scalar(db, "select stock_qty from products where sku = %s", SKU_A)
    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])

    with pytest.raises(errors.InvalidParameterValue):
        review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 0}])

    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 2}]) == "sent"

    with pytest.raises(errors.InvalidParameterValue):
        receive_order(db, order_id, [{"sku": SKU_A, "qty": -1}])

    assert receive_order(db, order_id, [{"sku": SKU_A, "qty": 0}]) == "received"
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before
    assert scalar(
        db,
        "select received_qty from supplier_order_lines where supplier_order_id = %s and sku = %s",
        order_id,
        SKU_A,
    ) == Decimal("0.00")

    next_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 1}])
    assert next_id != order_id


@pytest.mark.parametrize(
    "role, staff_id, sql",
    [("anon", None, sql) for sql in [*STAFF_CALLS, BOT_CALL]]
    + [("authenticated", STAFF_ID, BOT_CALL)]
    + [("service_role", STAFF_ID, sql) for sql in STAFF_CALLS]
    + [("authenticated", None, sql) for sql in STAFF_CALLS],
)
def test_wrong_caller_is_refused(db, role, staff_id, sql):
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, role, staff_id) as conn:
        conn.execute(sql)


@pytest.mark.parametrize("table", SUPPLIER_TABLES)
def test_staff_read_only_and_anon_denied(db, table):
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute(f"select * from {table}")
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute(f"delete from {table}")
    with pytest.raises(errors.InsufficientPrivilege), acting_as(db, "anon") as conn:
        conn.execute(f"select * from {table}")


def test_pg_temp_domain_does_not_run_in_review_supplier_order(db):
    job_id = create_job(db)
    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])

    with acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute("create domain pg_temp.text as pg_catalog.text check (false)")
        result = conn.execute(
            "select review_supplier_order(%s, %s, %s::pg_catalog.jsonb)",
            (order_id, "approve", json.dumps([{"sku": SKU_A, "packs": 2}])),
        ).fetchone()["review_supplier_order"]

    assert result == "sent"
    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "sent"


def test_draft_line_missing_packs_is_refused(db):
    job_id = create_job(db)
    before_stock = scalar(db, "select stock_qty from products where sku = %s", SKU_A)

    with pytest.raises(errors.InvalidParameterValue):
        draft_order(db, job_id, [{"sku": SKU_A}])

    assert scalar(db, "select count(*) from supplier_orders") == 0
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before_stock


def test_review_line_missing_packs_is_refused(db):
    job_id = create_job(db)
    before_stock = scalar(db, "select stock_qty from products where sku = %s", SKU_A)
    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}, {"sku": SKU_B, "packs": 1}])

    with pytest.raises(errors.InvalidParameterValue):
        review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 2}, {"sku": SKU_B}])

    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "waiting"
    assert scalar(
        db,
        "select approved_packs from supplier_order_lines where supplier_order_id = %s and sku = %s",
        order_id,
        SKU_A,
    ) is None
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before_stock


def test_receive_line_missing_qty_is_refused(db):
    job_id = create_job(db)
    before_stock = scalar(db, "select stock_qty from products where sku = %s", SKU_A)
    order_id = draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])
    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 2}]) == "sent"

    with pytest.raises(errors.InvalidParameterValue):
        receive_order(db, order_id, [{"sku": SKU_A}])

    assert scalar(db, "select status from supplier_orders where id = %s", order_id) == "sent"
    assert scalar(
        db,
        "select received_qty from supplier_order_lines where supplier_order_id = %s and sku = %s",
        order_id,
        SKU_A,
    ) is None
    assert scalar(db, "select stock_qty from products where sku = %s", SKU_A) == before_stock


def set_paused(db, paused: bool):
    with acting_as(db, "authenticated", STAFF_ID) as conn:
        conn.execute("select set_agents_paused(%s)", (paused,))


def test_no_supplier_order_is_drafted_while_agents_are_paused(db):
    job_id = create_job(db)
    set_paused(db, True)
    with pytest.raises(errors.ObjectNotInPrerequisiteState, match="agents are paused"):
        draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])
    assert scalar(db, "select count(*) from supplier_orders") == 0
    set_paused(db, False)
    assert draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}]) > 0


@pytest.mark.parametrize("status", ["queued", "completed", "failed"])
def test_only_a_running_job_drafts_a_supplier_order(db, status):
    job_id = create_job(db, status)
    with pytest.raises(errors.ObjectNotInPrerequisiteState, match="job is not running"):
        draft_order(db, job_id, [{"sku": SKU_A, "packs": 2}])
    assert scalar(db, "select count(*) from supplier_orders") == 0


def test_unknown_job_is_refused(db):
    with pytest.raises(errors.InvalidParameterValue, match="unknown job"):
        draft_order(db, 999999, [{"sku": SKU_A, "packs": 2}])


def test_whole_packs_written_as_decimals_are_saved(db):
    order_id = draft_order(db, create_job(db), [{"sku": SKU_A, "packs": 2.0}])
    assert scalar(db, "select drafted_packs from supplier_order_lines where supplier_order_id = %s", order_id) == 2
    assert review_order(db, order_id, "approve", [{"sku": SKU_A, "packs": 3.0}]) == "sent"
    assert scalar(db, "select approved_packs from supplier_order_lines where supplier_order_id = %s", order_id) == 3


def test_fractional_packs_are_still_refused(db):
    with pytest.raises(errors.InvalidParameterValue):
        draft_order(db, create_job(db), [{"sku": SKU_A, "packs": 2.5}])
