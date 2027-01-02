"""数据库访问门面：保留 ``server.db`` 历史名字，内部拆分为连接 / 方言 / schema / 事务模块。"""
from __future__ import annotations

from .connection import (
    ConnectionPool,
    _DictRow,
    _INITIALIZED_URLS,
    _POOLS,
    _PostgresConnection,
    _PostgresCursor,
    _backend,
    _database_url,
    _mark_schema_initialized,
    _path,
    _pool,
    _return_connection,
    _row_factory,
    close_pools,
    connect,
    execute,
    fetch_dicts,
    is_postgres,
    probe,
    probe_postgres,
)
from .errors import (
    UNAVAILABLE_USER_MESSAGE,
    DatabaseUnavailable,
    _DB_ERRORS,
    _log,
)
from .schema import (
    PG_COMPATIBLE_BY_RUN,
    PG_DDL,
    PG_TABLES,
    SQLITE_TABLE_DDL,
    ensure_postgres_schema,
    ensure_sqlite_table,
)
from .sql import (
    _PRAGMA_TABLE_RE,
    _REPLACE_RE,
    _translate_replace,
    lock_clause,
    translate_sql,
)
from .transaction import read, transaction

__all__ = [
    "connect", "probe", "probe_postgres", "close_pools", "is_postgres",
    "execute", "translate_sql", "ensure_postgres_schema", "PG_TABLES",
    "PG_DDL", "PG_COMPATIBLE_BY_RUN", "DatabaseUnavailable",
    "UNAVAILABLE_USER_MESSAGE", "ConnectionPool", "transaction", "read",
    "lock_clause", "fetch_dicts", "SQLITE_TABLE_DDL", "ensure_sqlite_table",
]
