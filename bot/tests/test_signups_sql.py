from conftest import scalar

STAFF_ID = "40000000-0000-4000-8000-000000000001"
APPLICANT_TELEGRAM_ID = 909090
CUSTOMER_NAME = "Shadow Cafe"
CUSTOMER_KIND = "cafe"
CUSTOMER_TIER_ID = 1


def test_decide_signup_ignores_pg_temp_shadows(db):
    signup_id = scalar(
        db,
        """
        insert into signups (telegram_user_id, telegram_chat_id, status)
        values (%s, %s, 'pending')
        returning id
        """,
        APPLICANT_TELEGRAM_ID,
        APPLICANT_TELEGRAM_ID,
    )

    with db.pool.connection() as conn, conn.transaction():
        conn.execute("set local role authenticated")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (STAFF_ID,))
        conn.execute(
            """
            create temp table shadow_runs (run_as text);
            create function pg_temp.record_run() returns boolean language plpgsql as $$
            begin
              insert into pg_temp.shadow_runs values (current_user);
              return true;
            end;
            $$;
            create domain pg_temp.uuid as pg_catalog.uuid check (pg_temp.record_run());
            """
        )
        decision = conn.execute(
            "select decide_signup(%s, 'approve', %s, %s, %s::smallint) as decision",
            (signup_id, CUSTOMER_NAME, CUSTOMER_KIND, CUSTOMER_TIER_ID),
        ).fetchone()["decision"]
        shadow_runs = conn.execute("select run_as from pg_temp.shadow_runs").fetchall()

    assert decision == "approved"
    assert shadow_runs == [], f"pg_temp shadow ran inside decide_signup: {shadow_runs}"
