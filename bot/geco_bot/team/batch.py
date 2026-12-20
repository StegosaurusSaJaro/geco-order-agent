from collections.abc import Callable
from contextlib import contextmanager
from typing import TypeVar

from geco_bot.db import Database

MAX_ROUNDS = 8

T = TypeVar("T")


def _key(sql: str, params) -> tuple[str, str]:
    return sql, repr(tuple(params) if isinstance(params, list) else params)


class _Rows:
    def __init__(self, rows: list[dict]):
        self._rows = [dict(row) for row in rows]

    def fetchall(self) -> list[dict]:
        return self._rows

    def fetchone(self) -> dict | None:
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    def __init__(self, batch: "_Batch"):
        self._batch = batch

    def execute(self, sql: str, params=None) -> _Rows:
        return self._batch.lookup(sql, params)


class _Pool:
    def __init__(self, batch: "_Batch"):
        self._batch = batch

    @contextmanager
    def connection(self):
        yield _Connection(self._batch)


class _Batch:
    def __init__(self):
        self.answers: dict[tuple[str, str], list[dict]] = {}
        self.missing: dict[tuple[str, str], tuple[str, object]] = {}
        self.pool = _Pool(self)

    def lookup(self, sql: str, params) -> _Rows:
        key = _key(sql, params)
        if key in self.answers:
            return _Rows(self.answers[key])
        self.missing[key] = (sql, params)
        return _Rows([])


def read_together(db: Database, load: Callable[[object], T]) -> T:
    batch = _Batch()
    with db.pool.connection() as conn:
        first_round = True
        for _ in range(MAX_ROUNDS):
            batch.missing = {}
            try:
                result = load(batch)
                failure = None
            except Exception as exc:
                result, failure = None, exc
            if not batch.missing:
                if failure is not None:
                    raise failure
                return result
            keys = list(batch.missing)
            with conn.pipeline():
                if first_round:
                    conn.execute("set transaction read only")
                    first_round = False
                cursors = [conn.execute(*batch.missing[key]) for key in keys]
            for key, cursor in zip(keys, cursors):
                batch.answers[key] = cursor.fetchall()
    raise RuntimeError("Reads did not settle")
