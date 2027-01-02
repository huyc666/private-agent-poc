"""连接与事务所有权原语：transaction（写）/ read（读）。"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from .errors import _log


def _safe_rollback(conn: Any, database: str) -> None:
    try:
        conn.rollback()
    except Exception as exc:
        _log.warning("[db] 事务回滚失败（%s）: %s", database, type(exc).__name__)


@contextmanager
def transaction(database: str = "state", *,
                immediate: bool = False) -> Iterator[Any]:
    from server import db as _pkg
    conn = _pkg.connect(database)
    committed = False
    try:
        if immediate:
            conn.isolation_level = None
            _pkg.execute(conn, "BEGIN IMMEDIATE")
        yield conn
        conn.commit()
        committed = True
    except BaseException:
        if not committed:
            _safe_rollback(conn, database)
        raise
    finally:
        conn.close()


@contextmanager
def read(database: str = "state") -> Iterator[Any]:
    from server import db as _pkg
    conn = _pkg.connect(database)
    try:
        yield conn
    finally:
        conn.close()
