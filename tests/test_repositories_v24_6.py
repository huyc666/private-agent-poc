"""24.6：仓储层行为对等（SQLite）+ 连接/语句计数 + 异常回滚 + 真实 PG 门控（AC6–AC9）。

默认层用「包装真实 sqlite3 连接的记录型连接」经由服务函数（memories/notifications/
context_summary）走完整 db.transaction/db.read 链路；真实 PG 用例由 RUN_PG_TESTS=1 门控。
"""
from __future__ import annotations

import concurrent.futures
import contextlib
import os
import sqlite3
import time
import uuid

import pytest

from server import config, db


PG_URL = os.environ.get(
    "PG_URL", "postgresql://postgres:postgres@127.0.0.1:5432/agent_poc")
PG_TEST_MARK = pytest.mark.skipif(
    os.environ.get("RUN_PG_TESTS") != "1",
    reason="PostgreSQL 集成测试：设 RUN_PG_TESTS=1 并启动 postgres")


def _with_schema(url: str, schema_name: str) -> str:
    return f"{url}{('&' if '?' in url else '?')}options=-c%20search_path%3D{schema_name}"


class RecordingConnection:
    """包装真实 sqlite3 连接：记录 SQL 与 commit/rollback/close 次数，可注入错误。"""

    def __init__(self, raw):
        self.raw = raw
        self.statements: list[tuple[str, object]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.commit_error: Exception | None = None
        self.rollback_error: Exception | None = None
        self.fail_on: str | None = None
        self.fail_exc: Exception | None = None

    @property
    def isolation_level(self):
        return self.raw.isolation_level

    @isolation_level.setter
    def isolation_level(self, value):
        self.raw.isolation_level = value

    @property
    def row_factory(self):
        return self.raw.row_factory

    @row_factory.setter
    def row_factory(self, value):
        self.raw.row_factory = value

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if self.fail_on is not None and self.fail_on in sql:
            raise self.fail_exc
        if params is None:
            return self.raw.execute(sql)
        return self.raw.execute(sql, params)

    def commit(self):
        self.commits += 1
        if self.commit_error is not None:
            raise self.commit_error
        self.raw.commit()

    def rollback(self):
        self.rollbacks += 1
        if self.rollback_error is not None:
            raise self.rollback_error
        self.raw.rollback()

    def close(self):
        self.closes += 1
        self.raw.close()


class Recorder:
    """记录 db.connect 返回的每个 RecordingConnection。"""

    def __init__(self):
        self.connections: list[RecordingConnection] = []
        self.fail_on: str | None = None
        self.fail_exc: Exception | None = None
        self.commit_error: Exception | None = None
        self.rollback_error: Exception | None = None

    def connect(self, database="state"):
        conn = RecordingConnection(sqlite3.connect(str(config.STATE_DB)))
        conn.fail_on = self.fail_on
        conn.fail_exc = self.fail_exc
        conn.commit_error = self.commit_error
        conn.rollback_error = self.rollback_error
        self.connections.append(conn)
        return conn

    def reset(self):
        self.connections.clear()
        self.fail_on = None
        self.fail_exc = None
        self.commit_error = None
        self.rollback_error = None

    @property
    def statements(self) -> list[str]:
        return [sql for conn in self.connections for sql, _ in conn.statements]

    def dml(self) -> list[str]:
        out = []
        for sql in self.statements:
            if sql.lstrip().upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE")):
                out.append(sql)
        return out

    @property
    def commits(self) -> int:
        return sum(c.commits for c in self.connections)

    @property
    def rollbacks(self) -> int:
        return sum(c.rollbacks for c in self.connections)

    @property
    def closes(self) -> int:
        return sum(c.closes for c in self.connections)


@pytest.fixture
def recorder(monkeypatch):
    from server import memories, notifications
    memories.init()
    notifications.init()
    rec = Recorder()
    monkeypatch.setattr(db, "connect", rec.connect)
    return rec


def _sql(sql: str, params=()):
    conn = sqlite3.connect(config.STATE_DB)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _read(sql: str, params=()):
    conn = sqlite3.connect(config.STATE_DB)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


# ------------------------------------------------------------------ AC6 行为等价

def test_ac6_get_active_token_boundary_expiry_and_lru():
    from server import memories
    memories.init()
    short_id = memories.create("u-tok", "a" * 10, "fact")
    long_id = memories.create("u-tok", "b" * 30, "fact")
    _sql("UPDATE user_memories SET updated = ?, expires_at = NULL WHERE id = ?",
         (100.0, short_id))
    _sql("UPDATE user_memories SET updated = ?, expires_at = NULL WHERE id = ?",
         (200.0, long_id))

    # 恰好等于上限（10+30=40=limit_tokens(10)*4）：两条都入选
    items = memories.get_active("u-tok", limit_tokens=10)
    assert [it["id"] for it in items] == [long_id, short_id]
    assert [it["content"] for it in items] == ["b" * 30, "a" * 10]
    updated = dict(_read(
        "SELECT id, updated FROM user_memories WHERE user_id = 'u-tok'"))
    # LRU：入选的都被刷新到 now
    assert updated[short_id] > 1000.0 and updated[long_id] > 1000.0

    # 超出上限 1 个字符（36 < 40）：只返回 long_id；未入选的不被 touch
    _sql("UPDATE user_memories SET updated = ? WHERE id = ?", (100.0, short_id))
    _sql("UPDATE user_memories SET updated = ? WHERE id = ?", (200.0, long_id))
    items = memories.get_active("u-tok", limit_tokens=9)
    assert [it["id"] for it in items] == [long_id]
    updated = dict(_read(
        "SELECT id, updated FROM user_memories WHERE user_id = 'u-tok'"))
    assert updated[short_id] == 100.0
    assert updated[long_id] > 1000.0

    # 过期过滤 + enabled 过滤
    expired_id = memories.create("u-tok", "已过期", "fact")
    _sql("UPDATE user_memories SET expires_at = ? WHERE id = ?",
         (time.time() - 10, expired_id))
    disabled_id = memories.create("u-tok", "已禁用", "fact")
    assert memories.update(disabled_id, "u-tok", enabled=0) is True
    null_exp = memories.create("u-tok", "永不过期", "fact")
    _sql("UPDATE user_memories SET expires_at = NULL WHERE id = ?", (null_exp,))
    ids = {it["id"] for it in memories.get_active("u-tok", limit_tokens=2000)}
    assert expired_id not in ids and disabled_id not in ids
    assert short_id in ids and long_id in ids and null_exp in ids


def test_ac6_merge_keeps_keep_and_scopes_to_user():
    from server import memories
    memories.init()
    keep = memories.create("u-merge", "keep", "fact")
    a = memories.create("u-merge", "a", "fact")
    b = memories.create("u-merge", "b", "fact")
    other = memories.create("u-other", "other", "fact")
    assert memories.merge(keep, [a, b], "u-merge") is True
    ids = {r["id"] for r in memories.list_all()}
    assert keep in ids and a not in ids and b not in ids
    # 跨用户 id 混入 merge_from_ids 也不会被删
    c = memories.create("u-merge", "c", "fact")
    assert memories.merge(keep, [c, other], "u-merge") is True
    ids = {r["id"] for r in memories.list_all()}
    assert c not in ids and other in ids and keep in ids
    assert memories.merge(keep, [], "u-merge") is True


def test_ac6_cleanup_expired_deletes_and_audits(monkeypatch):
    from server import audit, memories
    memories.init()
    old = memories.create("u-exp", "old", "fact")
    live = memories.create("u-exp", "live", "fact")
    _sql("UPDATE user_memories SET expires_at = ? WHERE id = ?",
         (time.time() - 100, old))
    _sql("UPDATE user_memories SET expires_at = ? WHERE id = ?",
         (time.time() + 10000, live))
    logged: list[tuple] = []
    monkeypatch.setattr(audit, "log", lambda *a, **kw: logged.append((a, kw)))
    assert memories.cleanup_expired() == 1
    ids = {r["id"] for r in memories.list_all()}
    assert old not in ids and live in ids
    assert logged == [(("system", "", "memory_expire"), {"detail": "deleted=1"})]
    logged.clear()
    assert memories.cleanup_expired() == 0
    assert logged == []


def test_ac6_notifications_task_prefix_and_ownership():
    from server import notifications
    notifications.init()
    n1 = notifications.create_workflow_task("s-n", "task1", "u-n", "step", "wf")
    n2 = notifications.create_workflow_task("s-n", "task10", "u-n", "step", "wf")
    n3 = notifications.create("s-n", "u-n", "admin", "admin_session_view")
    n4 = notifications.create_workflow_task("s-n", "task1", "u-other", "step", "wf")
    unread = notifications.list_unread("s-n", "u-n")
    assert {n["id"] for n in unread} == {n1, n2, n3}
    assert set(unread[0]) == {"id", "session_id", "owner_id", "admin_id",
                              "action", "created_at", "read_at"}
    assert all(n["read_at"] is None for n in unread)
    # 前缀严格：task1 只匹配 workflow_task:task1:%，不匹配 task10
    assert notifications.mark_task_read("task1", "u-n") == 1
    assert {n["id"] for n in notifications.list_unread("s-n", "u-n")} == {n2, n3}
    assert notifications.mark_task_read("task1", "u-n") == 0
    # 归属校验
    assert notifications.mark_read(n1, "u-other") is False
    assert notifications.mark_read(n1, "u-n") is True
    assert notifications.mark_read(n1, "u-n") is True  # 幂等（不再受 read_at IS NULL 限制）
    assert notifications.list_unread("s-n", "u-other")[0]["id"] == n4
    assert notifications.create_workflow_result(
        "s-n", "u-n", "wf", "completed") > 0


def test_ac6_context_summary_generation_version_and_tombstone():
    from server import context_summary, sessions
    assert context_summary.save("s-g", "   ", 1) is False
    assert context_summary.save("s-g", "", 1) is False
    assert context_summary.save("s-g", "第一版", 3, 0) is True
    got = context_summary.get("s-g")
    assert got == {"summary": "第一版", "count": 3, "generation": 0,
                   "version": context_summary.SUMMARY_VERSION}
    # 无 session_meta 且 gen != 0 → 代际不符 False
    assert context_summary.save("s-g", "旧代际", 4, 1) is False
    # 会话代际升到 1：高代际覆盖低代际成功
    _sql("INSERT INTO session_meta (session_id, owner_id, created, deleted, generation)"
         " VALUES (?,?,?,NULL,1)", ("s-g", "alice", 1.0))
    assert context_summary.save("s-g", "新代际", 4, 1) is True
    assert context_summary.get("s-g")["summary"] == "新代际"
    # 低代际不能覆盖高代际
    assert context_summary.save("s-g", "低代际覆盖尝试", 5, 0) is False
    assert context_summary.get("s-g")["summary"] == "新代际"
    # 版本不符 → get None
    _sql("UPDATE context_summaries SET version = 99 WHERE session_id = ?", ("s-g",))
    assert context_summary.get("s-g") is None
    _sql("UPDATE context_summaries SET version = ? WHERE session_id = ?",
         (context_summary.SUMMARY_VERSION, "s-g"))
    # tombstone → get None 且 save False
    sessions.mark_deleted("s-g")
    assert context_summary.get("s-g") is None
    assert context_summary.save("s-g", "墓碑后", 5, 1) is False
    # delete 返回被删行数
    assert context_summary.delete("s-g") == 1
    assert context_summary.delete("s-g") == 0


# ------------------------------------------------------------------ AC7/AC9 计数

def test_ac7_ac9_connection_and_statement_counts(recorder):
    from server import context_summary, memories, notifications
    rec = recorder

    # memories.create：1 connect / 1 commit / 1 close / 1 INSERT
    mid = memories.create("u-c", "内容一", "fact")
    assert (len(rec.connections), rec.commits, rec.rollbacks, rec.closes) == (1, 1, 0, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("INSERT")

    # update 无合法字段：0 connect
    rec.reset()
    assert memories.update(mid, "u-c") is False
    assert memories.update(mid, "u-c", bogus=1) is False
    assert rec.connections == []

    # update 合法字段：1 条 UPDATE
    rec.reset()
    assert memories.update(mid, "u-c", content="内容一改") is True
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("UPDATE")

    # get_active 无命中：1 connect / 0 commit / 1 close / 1 SELECT
    rec.reset()
    assert memories.get_active("nobody") == []
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 0, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("SELECT")

    # get_active 命中：2 connect（read + transaction）各 1 close / 1 commit / SELECT+UPDATE
    rec.reset()
    hits = memories.get_active("u-c")
    assert [h["id"] for h in hits] == [mid]
    assert (len(rec.connections), rec.commits, rec.rollbacks, rec.closes) == (2, 1, 0, 2)
    assert all(c.closes == 1 for c in rec.connections)
    assert len(rec.dml()) == 2
    assert rec.dml()[0].lstrip().upper().startswith("SELECT")
    assert rec.dml()[1].lstrip().upper().startswith("UPDATE")

    # list_all：1 connect / 0 commit / 1 close / 1 SELECT
    rec.reset()
    assert len(memories.list_all()) >= 1
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 0, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("SELECT")

    # merge：1 connect / 1 commit / 1 close / 恰 1 条 DELETE（占位 3 ids + user_id）
    keep = memories.create("u-m", "keep", "fact")
    a = memories.create("u-m", "a", "fact")
    b = memories.create("u-m", "b", "fact")
    c = memories.create("u-m", "c", "fact")
    rec.reset()
    assert memories.merge(keep, [a, b, c], "u-m") is True
    assert (len(rec.connections), rec.commits, rec.rollbacks, rec.closes) == (1, 1, 0, 1)
    assert len(rec.dml()) == 1
    assert rec.dml()[0].lstrip().upper().startswith("DELETE")
    assert rec.dml()[0].count("?") == 4
    assert tuple(rec.connections[0].statements[0][1]) == (a, b, c, "u-m")

    # delete：1 条 DELETE
    rec.reset()
    assert memories.delete(keep, "u-m") is True
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("DELETE")

    # cleanup_expired：1 条 DELETE
    rec.reset()
    assert memories.cleanup_expired() == 0
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("DELETE")

    # notifications.create_workflow_task：1 connect / 1 commit / 1 INSERT
    rec.reset()
    nid = notifications.create_workflow_task("s-c", "t1", "u-c", "step", "wf")
    assert nid > 0
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("INSERT")

    # notifications.list_unread：1 connect / 0 commit / 1 close / 1 SELECT
    rec.reset()
    assert len(notifications.list_unread("s-c", "u-c")) == 1
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 0, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("SELECT")

    # notifications.mark_task_read：1 条 UPDATE
    rec.reset()
    assert notifications.mark_task_read("t1", "u-c") == 1
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("UPDATE")

    # context_summary.get：1 connect / 0 commit / 1 close / 1 SELECT（不计 DDL）
    rec.reset()
    assert context_summary.get("s-c-none") is None
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 0, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("SELECT")

    # context_summary.save：2 条 DML（SELECT + upsert），1 commit
    rec.reset()
    assert context_summary.save("s-c", "摘要", 2, 0) is True
    assert (len(rec.connections), rec.commits, rec.rollbacks, rec.closes) == (1, 1, 0, 1)
    dml = rec.dml()
    assert len(dml) == 2
    assert dml[0].lstrip().upper().startswith("SELECT")
    assert dml[1].lstrip().upper().startswith("INSERT")

    # context_summary.delete：1 条 DELETE
    rec.reset()
    assert context_summary.delete("s-c") == 1
    assert (len(rec.connections), rec.commits, rec.closes) == (1, 1, 1)
    assert len(rec.dml()) == 1 and rec.dml()[0].lstrip().upper().startswith("DELETE")


# ------------------------------------------------------------------ AC7 异常回滚

def test_ac7_execute_error_rolls_back_and_does_not_commit(recorder):
    from server import memories, notifications
    rec = recorder
    rec.fail_on = "INSERT INTO user_memories"
    rec.fail_exc = RuntimeError("injected insert")
    with pytest.raises(RuntimeError) as ei:
        memories.create("u-err", "x")
    assert ei.value is rec.fail_exc
    conn = rec.connections[-1]
    assert (conn.commits, conn.rollbacks, conn.closes) == (0, 1, 1)
    assert memories.list_all(user_id="u-err") == []

    # 读路径异常：同样 rollback=0（db.read 不 rollback）、close=1
    rec.reset()
    rec.fail_on = "SELECT id, content, category, updated"
    rec.fail_exc = RuntimeError("injected select")
    with pytest.raises(RuntimeError) as ei2:
        memories.get_active("u-err")
    assert ei2.value is rec.fail_exc
    conn = rec.connections[-1]
    assert (conn.commits, conn.rollbacks, conn.closes) == (0, 0, 1)

    # notifications 写入异常
    rec.reset()
    rec.fail_on = "INSERT INTO session_notifications"
    rec.fail_exc = RuntimeError("injected notif insert")
    with pytest.raises(RuntimeError) as ei3:
        notifications.create("s-x", "u-x", "admin", "admin_session_view")
    assert ei3.value is rec.fail_exc
    conn = rec.connections[-1]
    assert (conn.commits, conn.rollbacks, conn.closes) == (0, 1, 1)


def test_ac7_commit_error_rolls_back_closes_and_keeps_original(recorder):
    from server import memories, context_summary
    rec = recorder
    rec.commit_error = OSError("commit boom")
    with pytest.raises(OSError) as ei:
        memories.create("u-err2", "x")
    assert ei.value is rec.commit_error
    conn = rec.connections[-1]
    assert (conn.commits, conn.rollbacks, conn.closes) == (1, 1, 1)
    # rollback 生效：插入被撤销
    assert memories.list_all(user_id="u-err2") == []

    # commit + rollback 同时失败：原 commit 异常上抛，close 仍执行
    rec.reset()
    rec.commit_error = OSError("commit boom 2")
    rec.rollback_error = ValueError("rollback boom")
    with pytest.raises(OSError) as ei2:
        context_summary.save("s-rb", "摘要", 1, 0)
    assert ei2.value is rec.commit_error
    conn = rec.connections[-1]
    assert (conn.commits, conn.rollbacks, conn.closes) == (1, 1, 1)


def test_ac7_connect_failure_has_no_rollback_or_close(monkeypatch):
    from server import memories, notifications
    err = db.DatabaseUnavailable("pg down")

    def _boom(database="state"):
        raise err

    monkeypatch.setattr(db, "connect", _boom)
    with pytest.raises(db.DatabaseUnavailable) as ei:
        memories.create("u-down", "x")
    assert ei.value is err
    with pytest.raises(db.DatabaseUnavailable) as ei2:
        notifications.create("s-down", "u", "admin", "a")
    assert ei2.value is err


# ------------------------------------------------------------------ AC8 真实 PG 门控

@contextlib.contextmanager
def _pg_schema(monkeypatch):
    import psycopg
    schema = f"pa_repo_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(PG_URL, autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
    url = _with_schema(PG_URL, schema)
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", url)
    db.close_pools()
    try:
        yield url
    finally:
        db.close_pools()
        with psycopg.connect(PG_URL, autocommit=True) as admin:
            admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def _pool_counts(pool) -> tuple:
    stats = pool.get_stats()
    if isinstance(stats, dict):
        return (stats.get("pool_size"), stats.get("pool_available"))
    return (getattr(stats, "pool_size", None), getattr(stats, "pool_available", None))


@PG_TEST_MARK
def test_ac8_postgres_repositories_parity_lock_and_pool(monkeypatch):
    import psycopg
    from server import context_summary, db as _db, memories, notifications

    with _pg_schema(monkeypatch) as url:
        # ---- memories：RETURNING id / 更新 / 过滤
        mid = memories.create("pg-u", "喜欢中文", "preference", expires_days=30)
        assert isinstance(mid, int) and mid > 0
        other_mid = memories.create("pg-u", "项目用 PG", "project")
        items = memories.get_active("pg-u")
        assert {it["id"] for it in items} == {mid, other_mid}
        rows = memories.list_all(user_id="pg-u")
        assert len(rows) == 2
        assert set(rows[0]) == {"id", "user_id", "content", "category", "created",
                                "updated", "expires_at", "enabled"}
        assert memories.list_all(user_id="pg-u", category="preference")[0]["id"] == mid
        assert memories.update(mid, "pg-u", content="喜欢中文回复") is True
        assert memories.update(mid, "other-user", content="x") is False
        assert memories.update(mid, "pg-u") is False
        assert memories.get_active("pg-u")[0]["content"] in ("喜欢中文回复", "项目用 PG")

        # ---- merge：单条 DELETE ... IN (?,?,?) 展开 + 跨用户保护
        keep = memories.create("pg-u", "保留", "fact")
        a = memories.create("pg-u", "d1", "fact")
        b = memories.create("pg-u", "d2", "fact")
        stranger = memories.create("pg-other", "别人", "fact")
        assert memories.merge(keep, [a, b, stranger], "pg-u") is True
        ids = {r["id"] for r in memories.list_all()}
        assert keep in ids and stranger in ids and a not in ids and b not in ids

        # ---- cleanup_expired（过期删除走 PG）
        exp = memories.create("pg-u", "过期", "fact")
        assert memories.update(exp, "pg-u", expires_at=1.0) is True
        assert memories.cleanup_expired() >= 1
        assert exp not in {r["id"] for r in memories.list_all()}

        # ---- notifications：RETURNING id / LIKE 前缀 / 归属
        n1 = notifications.create("pg-s", "pg-u", "admin", "admin_session_view")
        n2 = notifications.create_workflow_task("pg-s", "pt1", "pg-u", "step", "wf")
        unread = notifications.list_unread("pg-s", "pg-u")
        assert {n["id"] for n in unread} == {n1, n2}
        assert set(unread[0]) == {"id", "session_id", "owner_id", "admin_id",
                                  "action", "created_at", "read_at"}
        assert notifications.mark_task_read("pt1", "pg-u") == 1
        assert notifications.mark_read(n1, "pg-u") is True
        assert notifications.list_unread("pg-s", "pg-u") == []

        # ---- lock_clause 在真实 PG 连接上生成 FOR UPDATE
        conn = _db.connect("state")
        try:
            assert _db.is_postgres(conn) is True
            assert _db.lock_clause(conn) == " FOR UPDATE"
        finally:
            conn.close()

        # ---- context_summary：ON CONFLICT ... WHERE generation <= / 并发同代际均成功
        assert context_summary.save("pg-ctx", "第一版摘要", 4, 0) is True
        assert context_summary.get("pg-ctx")["summary"] == "第一版摘要"
        assert context_summary.save("pg-ctx", "同代际覆盖", 6, 0) is True
        assert context_summary.get("pg-ctx")["summary"] == "同代际覆盖"

        def _save(i: int) -> bool:
            return context_summary.save("pg-ctx", f"并发摘要 {i}", 5 + i, 0)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(_save, (1, 2))) == [True, True]
        assert context_summary.get("pg-ctx")["summary"] in ("并发摘要 1", "并发摘要 2")

        with psycopg.connect(url, autocommit=True) as c:
            c.execute(
                "INSERT INTO session_meta (session_id, owner_id, created, deleted, generation)"
                " VALUES ('pg-ctx2', 'pg-u', 1.0, NULL, 1)")
        assert context_summary.save("pg-ctx2", "新代际", 2, 0) is False
        assert context_summary.save("pg-ctx2", "新代际", 2, 1) is True
        assert context_summary.save("pg-ctx2", "低代际", 3, 0) is False
        assert context_summary.get("pg-ctx2")["summary"] == "新代际"
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("UPDATE session_meta SET deleted = 2.0 WHERE session_id = 'pg-ctx2'")
        assert context_summary.get("pg-ctx2") is None
        assert context_summary.save("pg-ctx2", "墓碑后", 4, 1) is False
        assert context_summary.delete("pg-ctx") == 1
        assert context_summary.get("pg-ctx") is None

        # ---- 异常回滚后池连接数不变（连接归还，未泄漏）
        pool = _db._pool(url)
        before = _pool_counts(pool)
        with pytest.raises(Exception):
            with _db.transaction("state") as conn:
                conn.execute(
                    "INSERT INTO session_meta (session_id, owner_id, created, deleted, generation)"
                    " VALUES ('dup-rollback', 'x', 1.0, NULL, 0)")
                conn.execute(
                    "INSERT INTO session_meta (session_id, owner_id, created, deleted, generation)"
                    " VALUES ('dup-rollback', 'x', 1.0, NULL, 0)")
        after = _pool_counts(pool)
        assert after == before
        with psycopg.connect(url) as c:
            assert c.execute(
                "SELECT count(*) FROM session_meta WHERE session_id = 'dup-rollback'"
            ).fetchone()[0] == 0
