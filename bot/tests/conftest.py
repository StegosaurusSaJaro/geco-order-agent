import os
import shutil
import socket
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest

from geco_bot.db import Database
from geco_bot.main import OrderBot
from geco_bot.reader import Reader
from geco_bot.team import asks

REPO = Path(__file__).resolve().parents[2]
PG_BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
MIGRATIONS = [p for p in (REPO / "supabase/migrations").iterdir() if p.is_file() and p.name.endswith(".sql")]
SQL_FILES = [
    REPO / "supabase/tests/stubs.sql",
    *sorted(MIGRATIONS, key=lambda p: p.name),
    REPO / "supabase/seed.sql",
    REPO / "supabase/stock.sql",
]
TEMPLATE_DB = "geco_template"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server():
    temp = Path(tempfile.mkdtemp())
    data = temp / "data"
    port = free_port()
    subprocess.run([PG_BIN / "initdb", "-D", data, "-U", "postgres", "-A", "trust", "--encoding=UTF8", "--locale=C"],
                   check=True, capture_output=True)
    subprocess.run([PG_BIN / "pg_ctl", "-D", data, "-l", temp / "pg.log", "-o", f"-p {port} -h 127.0.0.1", "-w", "start"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    base = f"postgresql://postgres@127.0.0.1:{port}"
    try:
        with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
            conn.execute(f"create database {TEMPLATE_DB}")
        for sql_file in SQL_FILES:
            subprocess.run([PG_BIN / "psql", f"{base}/{TEMPLATE_DB}", "-v", "ON_ERROR_STOP=1", "-q", "-f", sql_file],
                           check=True, capture_output=True)
        yield base
    finally:
        subprocess.run([PG_BIN / "pg_ctl", "-D", data, "-m", "immediate", "-w", "stop"], capture_output=True)
        shutil.rmtree(temp, ignore_errors=True)


@contextmanager
def fresh_database(server):
    name = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(f"{server}/postgres", autocommit=True) as conn:
        conn.execute(f"create database {name} template {TEMPLATE_DB}")
    database = Database(f"{server}/{name}")
    try:
        yield database
    finally:
        database.close()
        with psycopg.connect(f"{server}/postgres", autocommit=True) as conn:
            conn.execute(f"drop database if exists {name} with (force)")


@pytest.fixture
def db(server):
    with fresh_database(server) as database:
        yield database


@pytest.fixture(autouse=True)
def legacy_chat_path(monkeypatch):
    def unread(*_args, **_kwargs):
        raise RuntimeError("the lookup read is off in this test")

    monkeypatch.setattr(asks, "read_message", unread)


@pytest.fixture
def reader(db):
    return Reader(db.catalog(), db.unit_codes(), "primary-model", "fallback-model")


@pytest.fixture
def bot(db, reader):
    return OrderBot(db, reader)


def with_line_defaults(reader, lines):
    first_sku = next(iter(reader.catalog_by_sku), "NO_MATCH")
    filled = []
    for line in lines:
        raw = line.get("raw_text", "")
        sku = line.get("sku", "NO_MATCH")
        closest = sku if sku in reader.catalog_by_sku else first_sku
        filled.append(
            {
                "product_words": raw,
                "customer_wants": raw,
                "closest_product": closest,
                "difference": "",
                "difference_kind": "same_words",
                "question": "none",
                "buyer_unit": "none",
                "suggestions": [],
                **line,
            }
        )
    return filled


def answer(reader, monkeypatch, **fields):
    if "lines" in fields:
        fields["lines"] = with_line_defaults(reader, fields["lines"])
    output = reader.schema.model_validate({"po_number": None, "lines": [], "reply": "", **fields})

    async def fake_run(_model, _prompt):
        return output

    monkeypatch.setattr(reader, "run_agent", fake_run)


def scalar(db, sql, *params):
    with db.pool.connection() as conn:
        row = conn.execute(sql, params).fetchone()
    return next(iter(row.values()))
