import psycopg

from conftest import fresh_database


def existing_test_databases(server):
    with psycopg.connect(f"{server}/postgres") as conn:
        return {row[0] for row in conn.execute("select datname from pg_database where datname like 't\\_%'")}


def test_fresh_database_is_dropped_on_exit(server):
    before = existing_test_databases(server)
    with fresh_database(server) as database:
        with database.pool.connection() as conn:
            name = conn.execute("select current_database()").fetchone()["current_database"]
        assert name in existing_test_databases(server)
    assert name not in existing_test_databases(server)
    assert existing_test_databases(server) == before


def test_fresh_database_is_dropped_when_the_test_fails(server):
    try:
        with fresh_database(server) as database:
            with database.pool.connection() as conn:
                name = conn.execute("select current_database()").fetchone()["current_database"]
            raise RuntimeError("test body failed")
    except RuntimeError:
        pass
    assert name not in existing_test_databases(server)
