"""连接 / 连接池 / 探测与 PostgreSQL 结果行适配。"""
from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from .. import config
from .errors import DatabaseUnavailable, _DB_ERRORS, _log
from .sql import _PRAGMA_TABLE_RE, translate_sql

_POOLS: dict[str, ConnectionPool] = {}
_INITIALIZED_URLS: set[str] = set()


def _database_url(database: str) -> str:
    if database == "state":
        url = config.STATE_DATABASE_URL or config.DATABASE_URL
    elif database == "usage":
        url = config.USAGE_DATABASE_URL or config.DATABASE_URL
    else:
        raise RuntimeError("未知业务数据库")
    if not url:
        raise DatabaseUnavailable("PostgreSQL 连接失败")
    return url


def _backend(database: str) -> str:
    backend = (config.STATE_BACKEND if database == "state"
               else config.USAGE_BACKEND)
    backend = (backend or "sqlite").lower()
    if backend not in ("sqlite", "postgres"):
        raise RuntimeError("数据库后端配置无效")
    return backend


def _path(database: str) -> Path:
    path = Path(config.STATE_DB if database == "state" else config.USAGE_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _mark_schema_initialized(connection: psycopg.Connection, url: str) -> None:
    from server import db as _pkg
    if url not in _pkg._INITIALIZED_URLS:
        # 多副本同时启动时串行化 DDL，避免 CREATE TABLE IF NOT EXISTS
        # 并发撞上 pg_type 唯一约束导致启动失败。
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(7412060)")
        _pkg.ensure_postgres_schema(connection)
        connection.commit()
        _pkg._INITIALIZED_URLS.add(url)


def _pool(url: str) -> ConnectionPool:
    from server import db as _pkg
    pool = _pkg._POOLS.get(url)
    if pool is None:
        from ..topology_guard import validate_pool_limits
        pmin = getattr(config, "PG_POOL_MIN_SIZE", 1)
        pmax = getattr(config, "PG_POOL_MAX_SIZE", 8)
        ptimeout = getattr(config, "PG_POOL_TIMEOUT", 5.0)
        validate_pool_limits(pmin, pmax, ptimeout)
        pool = _pkg.ConnectionPool(
            url, min_size=pmin, max_size=pmax, timeout=ptimeout, open=True,
            check=_pkg.ConnectionPool.check_connection)
        _pkg._POOLS[url] = pool
    return pool


def _return_connection(pool: ConnectionPool, raw: Any, broken: bool = False) -> None:
    """归还连接；坏连接先关闭，让连接池丢弃并补建，避免池被逐步耗尽。"""
    if broken:
        with contextlib.suppress(Exception):
            raw.close()
    try:
        pool.putconn(raw)
    except Exception as exc:
        _log.warning("[db] putconn failed: %r", exc)


def connect(database: str):
    from server import db as _pkg
    if _pkg._backend(database) == "sqlite":
        connection = sqlite3.connect(str(_pkg._path(database)))
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=3000")
        return connection
    url = _pkg._database_url(database)
    pool = _pkg._pool(url)
    _t_pool0 = __import__("time").monotonic()
    try:
        raw = pool.getconn()
    except Exception as exc:
        _log.debug("[db] getconn failed: %r", exc)
        raise DatabaseUnavailable("PostgreSQL 连接失败") from exc
    try:
        from server import capacity_metrics
        capacity_metrics.record_pg_pool_wait(
            (__import__("time").monotonic() - _t_pool0) * 1000.0)
    except Exception:
        pass
    try:
        _pkg._mark_schema_initialized(raw, url)
    except DatabaseUnavailable:
        _log.debug("[db] schema init unavailable")
        _pkg._return_connection(pool, raw, broken=True)
        raise
    except Exception as exc:
        _log.debug("[db] schema init failed: %r", exc)
        _pkg._return_connection(pool, raw, broken=True)
        raise DatabaseUnavailable("PostgreSQL 连接失败") from exc
    return _pkg._PostgresConnection(raw, url)


def probe(database: str) -> bool:
    """健康探测：短超时执行 SELECT 1。任何失败返回 False，不缓存状态。"""
    from server import db as _pkg
    try:
        if _pkg._backend(database) == "sqlite":
            connection = _pkg.connect(database)
            try:
                connection.execute("SELECT 1")
            finally:
                connection.close()
            return True
        url = _pkg._database_url(database)
        pool = _pkg._pool(url)
        raw = pool.getconn(timeout=2.0)
        broken = False
        try:
            with raw.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
            raw.rollback()
            return True
        except Exception as exc:
            _log.debug("[db] probe query failed: %r", exc)
            broken = True
            return False
        finally:
            _pkg._return_connection(pool, raw, broken=broken)
    except Exception as exc:
        _log.debug("[db] probe failed: %r", exc)
        return False


def probe_postgres(url: str, timeout: float = 2.0) -> bool:
    """独立 PostgreSQL 探针（checkpointer 等非业务库）。失败不抛异常。"""
    try:
        connect_timeout = max(1, int(timeout))
        with psycopg.connect(url, connect_timeout=connect_timeout) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        return True
    except Exception as exc:
        _log.debug("[db] postgres probe failed: %r", exc)
        return False


def close_pools() -> None:
    """关闭所有业务 PG 连接池；主要供进程退出与集成测试清理使用。"""
    from server import db as _pkg
    pools = list(_pkg._POOLS.values())
    _pkg._POOLS.clear()
    _pkg._INITIALIZED_URLS.clear()
    for pool in pools:
        with contextlib.suppress(Exception):
            pool.close()


def is_postgres(connection) -> bool:
    from server import db as _pkg
    return isinstance(connection, _pkg._PostgresConnection)


def fetch_dicts(cursor) -> list[dict]:
    """把游标结果转成普通 dict 列表（description 为空时返回 []）。"""
    description = getattr(cursor, "description", None) or []
    if not description:
        return []
    columns = [column[0] for column in description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


class _DictRow(dict):
    def __init__(self, values: Sequence[Any], columns: Sequence[str]):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __int__(self) -> int:
        return len(self._values)

    def __index__(self) -> int:
        return len(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __getitem__(self, key):
        if isinstance(key, slice):
            return self._values[key]
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self._values)

    def __eq__(self, other):
        if isinstance(other, tuple):
            return self._values == other
        return super().__eq__(other)


def _row_factory(cursor: psycopg.Cursor) -> _DictRow | None:
    values = cursor.fetchone()
    if values is None:
        return None
    columns = [description[0] for description in cursor.description or []]
    return _DictRow(values, columns)


class _PostgresCursor:
    def __init__(self, cursor: psycopg.Cursor):
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def description(self):
        return self._cursor.description

    def execute(self, sql: str, params: Sequence[Any] | None = None):
        translated = translate_sql(sql, postgres=True)
        if _PRAGMA_TABLE_RE.match(sql):
            table = _PRAGMA_TABLE_RE.match(sql).group("table")
            self._cursor.execute(translated, (table,))
        else:
            self._cursor.execute(translated, params)
        return self

    def executemany(self, sql: str,
                    params: Iterable[Sequence[Any]]) -> None:
        self._cursor.executemany(translate_sql(sql, postgres=True), params)

    def fetchone(self) -> _DictRow | None:
        return _row_factory(self._cursor)

    def fetchall(self) -> list[_DictRow]:
        if not self._cursor.description:
            return []
        columns = [description[0] for description in self._cursor.description]
        return [
            _DictRow(row, columns)
            for row in self._cursor.fetchall()
        ]

    def close(self) -> None:
        self._cursor.close()

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


class _PostgresConnection:
    def __init__(self, connection: psycopg.Connection, url: str):
        self._connection = connection
        self._url = url
        self._row_factory = _row_factory
        self._total_changes = 0
        self._broken = False

    @property
    def row_factory(self):
        return self._row_factory

    @row_factory.setter
    def row_factory(self, value) -> None:
        if value is not sqlite3.Row:
            self._row_factory = _row_factory

    @property
    def isolation_level(self):
        return None

    @isolation_level.setter
    def isolation_level(self, value) -> None:
        pass

    @property
    def total_changes(self) -> int:
        return self._total_changes

    def _cursor(self) -> psycopg.Cursor:
        return self._connection.cursor()

    def execute(self, sql: str,
                params: Sequence[Any] | None = None) -> _PostgresCursor:
        cursor = self._cursor()
        wrapper = _PostgresCursor(cursor)
        try:
            wrapper.execute(sql, params)
            self._total_changes += max(wrapper.rowcount, 0)
            return wrapper
        except _DB_ERRORS as exc:
            self._broken = True
            with contextlib.suppress(Exception):
                cursor.close()
            raise DatabaseUnavailable("PostgreSQL 查询失败") from exc
        except Exception:
            cursor.close()
            raise

    def executemany(self, sql: str,
                    params: Iterable[Sequence[Any]]) -> _PostgresCursor:
        raw = self._connection.cursor()
        wrapper = _PostgresCursor(raw)
        try:
            wrapper.executemany(sql, params)
            self._total_changes += max(wrapper.rowcount, 0)
            return wrapper
        except _DB_ERRORS as exc:
            self._broken = True
            with contextlib.suppress(Exception):
                raw.close()
            raise DatabaseUnavailable("PostgreSQL 批量写入失败") from exc
        except Exception:
            raw.close()
            raise

    def cursor(self) -> _PostgresCursor:
        return _PostgresCursor(self._cursor())

    def commit(self) -> None:
        try:
            self._connection.commit()
        except _DB_ERRORS as exc:
            self._broken = True
            raise DatabaseUnavailable("PostgreSQL 提交失败") from exc

    def rollback(self) -> None:
        try:
            self._connection.rollback()
        except _DB_ERRORS as exc:
            self._broken = True
            raise DatabaseUnavailable("PostgreSQL 回滚失败") from exc

    def close(self) -> None:
        from server import db as _pkg
        try:
            self._connection.rollback()
        except Exception:
            self._broken = True
        finally:
            pool = _pkg._POOLS.get(self._url)
            if pool is not None:
                _pkg._return_connection(pool, self._connection,
                                        broken=self._broken)
            else:
                with contextlib.suppress(Exception):
                    self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()


def execute(connection, sql: str, params: Sequence[Any] | None = None):
    from server import db as _pkg
    if not _pkg.is_postgres(connection):
        return connection.execute(sql, params or ())
    return connection.execute(sql, params)
