"""SQL 方言改写（SQLite 为原生方言，PostgreSQL 由 translate_sql 统一改写）。"""
from __future__ import annotations

import re

_PRAGMA_TABLE_RE = re.compile(
    r"^\s*PRAGMA\s+table_info\((?P<table>\w+)\)\s*$", re.I)
_REPLACE_RE = re.compile(
    r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+(?P<table>\w+)\s*\((?P<columns>[^)]+)\)",
    re.I | re.S)


def _translate_replace(sql: str) -> str:
    match = _REPLACE_RE.match(sql)
    if not match:
        return sql
    columns = [column.strip() for column in match.group("columns").split(",")]
    if not columns:
        return sql
    updates = ", ".join(
        f"{column}=EXCLUDED.{column}" for column in columns[1:])
    action = f"ON CONFLICT ({columns[0]}) DO UPDATE SET {updates}"
    return f"{sql.rstrip()} {action}"


def translate_sql(sql: str, *, postgres: bool = False) -> str:
    if not postgres:
        return sql
    pragma = _PRAGMA_TABLE_RE.match(sql)
    if pragma:
        return (
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = %s")
    sql = _translate_replace(sql)
    if re.match(r"^\s*BEGIN(\s+IMMEDIATE)?\s*$", sql, re.I):
        return "SELECT 1"
    if re.search(r"\bINSERT\s+OR\s+IGNORE\b", sql, re.I):
        sql = re.sub(r"\bINSERT\s+OR\s+IGNORE\b", "INSERT", sql, flags=re.I)
        sql += " ON CONFLICT DO NOTHING"
    return sql.replace("?", "%s")


def lock_clause(conn) -> str:
    """行锁后缀：PostgreSQL 用 FOR UPDATE，SQLite 无行锁语义。"""
    from server import db as _pkg
    return " FOR UPDATE" if _pkg.is_postgres(conn) else ""
