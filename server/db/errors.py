"""数据库层错误类型与日志器。"""
from __future__ import annotations

import logging

import psycopg


class DatabaseUnavailable(RuntimeError):
    """数据库暂不可用；消息仅用于服务端日志，不携带连接串。"""


UNAVAILABLE_USER_MESSAGE = "数据库暂不可用，请稍后重试。"

_DB_ERRORS = (psycopg.OperationalError, psycopg.InterfaceError)
_log = logging.getLogger("server.db")
