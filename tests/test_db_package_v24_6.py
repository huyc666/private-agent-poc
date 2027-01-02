"""24.6：server.db 拆包 + 事务原语 + 方言/schema 注册表（AC1–AC5、AC3/AC4/AC10 AST）。

默认层（SQLite/假连接），不需要 RUN_PG_TESTS。
"""
from __future__ import annotations

import ast
import importlib
import logging
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

STDLIB = set(sys.stdlib_module_names)

FACADE_PUBLIC = (
    "connect", "probe", "probe_postgres", "close_pools", "is_postgres",
    "execute", "translate_sql", "ensure_postgres_schema", "PG_TABLES",
    "PG_DDL", "PG_COMPATIBLE_BY_RUN", "DatabaseUnavailable",
    "UNAVAILABLE_USER_MESSAGE", "ConnectionPool",
)
FACADE_PRIVATE = (
    "_POOLS", "_INITIALIZED_URLS", "_DB_ERRORS", "_log", "_database_url",
    "_backend", "_path", "_mark_schema_initialized", "_pool",
    "_return_connection", "_translate_replace", "_REPLACE_RE",
    "_PRAGMA_TABLE_RE", "_DictRow", "_row_factory", "_PostgresCursor",
    "_PostgresConnection",
)
FACADE_NEW = (
    "transaction", "read", "lock_clause", "fetch_dicts",
    "SQLITE_TABLE_DDL", "ensure_sqlite_table",
)


class _FakeTxConn:
    """记录型假连接：不碰数据库，只数 commit/rollback/close 与 execute。"""

    def __init__(self):
        self.executed: list[tuple[str, object]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.isolation_level = "default"
        self.commit_error: Exception | None = None
        self.rollback_error: Exception | None = None
        self.execute_error: Exception | None = None

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self.execute_error is not None:
            raise self.execute_error
        return self

    def commit(self):
        self.commits += 1
        if self.commit_error is not None:
            raise self.commit_error

    def rollback(self):
        self.rollbacks += 1
        if self.rollback_error is not None:
            raise self.rollback_error

    def close(self):
        self.closes += 1


def _patch_connect(monkeypatch, conn):
    from server import db
    monkeypatch.setattr(db, "connect", lambda database="state": conn)


# ------------------------------------------------------------------ AC1 包结构

def test_ac1_db_package_layout_and_facade_identity():
    from server import db
    import psycopg_pool

    assert Path(db.__file__).name == "__init__.py"
    assert Path(db.__file__).parent.name == "db"
    assert not (ROOT / "server" / "db.py").exists()
    for name in FACADE_PUBLIC + FACADE_PRIVATE + FACADE_NEW:
        assert hasattr(db, name), f"server.db 缺少门面名字：{name}"

    import server.db.connection as connection
    import server.db.errors as errors
    import server.db.schema as schema
    import server.db.sql as sql_mod
    # 注意：server.db.transaction 属性是门面函数，模块需经 importlib 取得
    tx = importlib.import_module("server.db.transaction")

    same = {
        "connect": connection.connect, "probe": connection.probe,
        "probe_postgres": connection.probe_postgres,
        "close_pools": connection.close_pools,
        "is_postgres": connection.is_postgres,
        "execute": connection.execute, "fetch_dicts": connection.fetch_dicts,
        "_pool": connection._pool,
        "_mark_schema_initialized": connection._mark_schema_initialized,
        "_return_connection": connection._return_connection,
        "_database_url": connection._database_url,
        "_backend": connection._backend, "_path": connection._path,
        "_DictRow": connection._DictRow, "_row_factory": connection._row_factory,
        "_PostgresCursor": connection._PostgresCursor,
        "_PostgresConnection": connection._PostgresConnection,
        "_POOLS": connection._POOLS,
        "_INITIALIZED_URLS": connection._INITIALIZED_URLS,
        "ConnectionPool": psycopg_pool.ConnectionPool,
        "DatabaseUnavailable": errors.DatabaseUnavailable,
        "UNAVAILABLE_USER_MESSAGE": errors.UNAVAILABLE_USER_MESSAGE,
        "_DB_ERRORS": errors._DB_ERRORS, "_log": errors._log,
        "PG_TABLES": schema.PG_TABLES, "PG_DDL": schema.PG_DDL,
        "PG_COMPATIBLE_BY_RUN": schema.PG_COMPATIBLE_BY_RUN,
        "ensure_postgres_schema": schema.ensure_postgres_schema,
        "SQLITE_TABLE_DDL": schema.SQLITE_TABLE_DDL,
        "ensure_sqlite_table": schema.ensure_sqlite_table,
        "translate_sql": sql_mod.translate_sql,
        "lock_clause": sql_mod.lock_clause,
        "_translate_replace": sql_mod._translate_replace,
        "_REPLACE_RE": sql_mod._REPLACE_RE,
        "_PRAGMA_TABLE_RE": sql_mod._PRAGMA_TABLE_RE,
        "transaction": tx.transaction, "read": tx.read,
    }
    for name, obj in same.items():
        assert getattr(db, name) is obj, f"门面 {name} 不是子模块同一对象"
    assert db._log.name == "server.db"
    assert db.UNAVAILABLE_USER_MESSAGE == "数据库暂不可用，请稍后重试。"
    assert issubclass(db.DatabaseUnavailable, RuntimeError)
    assert db.ConnectionPool is psycopg_pool.ConnectionPool

    # PG schema 内容不变
    assert len(db.PG_TABLES) == 25
    for table in ("user_memories", "session_notifications", "context_summaries",
                  "kb_members", "kb_search_audit", "model_admission_slots"):
        assert table in db.PG_TABLES
    for needle in (
        "CREATE TABLE IF NOT EXISTS user_memories",
        "CREATE TABLE IF NOT EXISTS session_notifications",
        "CREATE TABLE IF NOT EXISTS context_summaries",
        "CREATE INDEX IF NOT EXISTS idx_user_memories_user_enabled",
        "CREATE INDEX IF NOT EXISTS idx_session_notifications_owner_unread",
        "CREATE INDEX IF NOT EXISTS idx_kb_search_audit_kb",
    ):
        assert needle in db.PG_DDL
    assert "SELECT u.run_id AS run_id" in db.PG_COMPATIBLE_BY_RUN
    assert "MAX(u.date) AS date" in db.PG_COMPATIBLE_BY_RUN
    # 既有方言翻译行为不变
    assert db.translate_sql("SELECT ?", postgres=False) == "SELECT ?"
    assert db.translate_sql("SELECT ?", postgres=True) == "SELECT %s"
    assert db.translate_sql("BEGIN IMMEDIATE", postgres=True) == "SELECT 1"
    assert "ON CONFLICT DO NOTHING" in db.translate_sql(
        "INSERT OR IGNORE INTO t (a) VALUES (?)", postgres=True)


def test_ac1_package_level_patches_reach_package_internals(monkeypatch):
    from server import config, db

    # is_postgres 补丁影响 lock_clause / ensure_sqlite_table
    monkeypatch.setattr(db, "is_postgres", lambda conn: True)
    assert db.lock_clause(object()) == " FOR UPDATE"

    class _Recorder:
        def __init__(self):
            self.sql: list[str] = []

        def execute(self, sql, params=None):
            self.sql.append(sql)
            return self

    fake = _Recorder()
    db.ensure_sqlite_table(fake, "user_memories")
    assert fake.sql == []

    monkeypatch.setattr(db, "is_postgres", lambda conn: False)
    assert db.lock_clause(object()) == ""
    db.ensure_sqlite_table(fake, "context_summaries")
    assert len(fake.sql) == 1
    assert fake.sql[0].lstrip().startswith("CREATE TABLE IF NOT EXISTS context_summaries")

    # _pool 补丁影响 connect
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://fake-state/db")
    seen_pool_urls: list[str] = []

    def _pool_patched(url):
        seen_pool_urls.append(url)
        raise RuntimeError("pool-patched")

    monkeypatch.setattr(db, "_pool", _pool_patched)
    with pytest.raises(RuntimeError, match="pool-patched"):
        db.connect("state")
    assert seen_pool_urls == ["postgresql://fake-state/db"]

    # connect 补丁影响 probe（SQLite 路径）
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    probe_calls: list[str] = []

    class _ProbeConn:
        def execute(self, sql, params=None):
            probe_calls.append(sql)
            return self

        def close(self):
            probe_calls.append("close")

    monkeypatch.setattr(db, "connect", lambda database: _ProbeConn())
    assert db.probe("state") is True
    assert probe_calls == ["SELECT 1", "close"]

    # ensure_postgres_schema 补丁影响 _mark_schema_initialized（且 _INITIALIZED_URLS 补丁生效）
    monkeypatch.setattr(db, "_INITIALIZED_URLS", set())
    schema_calls: list[object] = []

    class _MarkConn:
        def __init__(self):
            self.sql: list[str] = []
            self.commits = 0

        def execute(self, sql, params=None):
            self.sql.append(sql)
            return self

        def cursor(self):
            conn = self

            class _Cur:
                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *exc):
                    return False

                def execute(self_inner, sql, params=None):
                    conn.sql.append(sql)

            return _Cur()

        def commit(self):
            self.commits += 1

    mark_conn = _MarkConn()
    monkeypatch.setattr(db, "ensure_postgres_schema", lambda conn: schema_calls.append(conn))
    db._mark_schema_initialized(mark_conn, "postgresql://mark/x")
    assert schema_calls == [mark_conn]
    assert "postgresql://mark/x" in db._INITIALIZED_URLS
    assert any("pg_advisory_xact_lock" in s for s in mark_conn.sql)
    db._mark_schema_initialized(mark_conn, "postgresql://mark/x")
    assert len(schema_calls) == 1

    # _return_connection 补丁影响 _PostgresConnection.close（_POOLS 补丁生效）
    returned: list[tuple] = []

    class _Pool:
        def putconn(self, raw, broken=False):
            returned.append((raw, broken))

    pool = _Pool()
    url = "postgresql://pool/x"
    monkeypatch.setattr(db, "_POOLS", {url: pool})
    monkeypatch.setattr(db, "_return_connection",
                        lambda p, raw, broken=False: returned.append((p, raw, broken)))

    class _Raw:
        def rollback(self):
            pass

        def close(self):
            pass

    raw = _Raw()
    pg_conn = db._PostgresConnection(raw, url)
    pg_conn.close()
    assert returned == [(pool, raw, False)]


# ------------------------------------------------------------------ AC2 事务原语

def test_ac2_transaction_commit_and_immediate(monkeypatch):
    from server import db

    conn = _FakeTxConn()
    _patch_connect(monkeypatch, conn)
    with db.transaction("state") as got:
        assert got is conn
    assert (conn.commits, conn.rollbacks, conn.closes) == (1, 0, 1)

    conn2 = _FakeTxConn()
    _patch_connect(monkeypatch, conn2)
    with db.transaction("state", immediate=True) as got:
        assert got is conn2
    assert conn2.isolation_level is None
    assert [sql for sql, _ in conn2.executed] == ["BEGIN IMMEDIATE"]
    assert (conn2.commits, conn2.rollbacks, conn2.closes) == (1, 0, 1)

    # 假 PG：db.execute 不翻译，由 _PostgresCursor 翻译成 SELECT 1
    conn3 = _FakeTxConn()
    _patch_connect(monkeypatch, conn3)
    monkeypatch.setattr(db, "is_postgres", lambda c: True)
    with db.transaction("state", immediate=True):
        pass
    assert conn3.executed == [("BEGIN IMMEDIATE", None)]
    assert db.translate_sql(conn3.executed[0][0], postgres=True) == "SELECT 1"


def test_ac2_transaction_rollback_on_body_error_and_baseexception(monkeypatch):
    from server import db

    conn = _FakeTxConn()
    _patch_connect(monkeypatch, conn)
    err = RuntimeError("body failed")
    with pytest.raises(RuntimeError) as ei:
        with db.transaction("state"):
            raise err
    assert ei.value is err
    assert (conn.commits, conn.rollbacks, conn.closes) == (0, 1, 1)

    conn_b = _FakeTxConn()
    _patch_connect(monkeypatch, conn_b)
    interrupt = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt) as ei2:
        with db.transaction("state"):
            raise interrupt
    assert ei2.value is interrupt
    assert (conn_b.commits, conn_b.rollbacks, conn_b.closes) == (0, 1, 1)


def test_ac2_commit_failure_rolls_back_and_keeps_original_error(monkeypatch, caplog):
    from server import db

    conn = _FakeTxConn()
    conn.commit_error = OSError("commit boom")
    _patch_connect(monkeypatch, conn)
    with pytest.raises(OSError) as ei:
        with db.transaction("state"):
            pass
    assert ei.value is conn.commit_error
    assert (conn.commits, conn.rollbacks, conn.closes) == (1, 1, 1)

    # commit 失败 + rollback 也失败：只 warning，不掩盖 commit 原异常
    conn2 = _FakeTxConn()
    conn2.commit_error = OSError("commit boom 2")
    conn2.rollback_error = ValueError("rollback boom")
    _patch_connect(monkeypatch, conn2)
    with caplog.at_level(logging.WARNING, logger="server.db"):
        with pytest.raises(OSError) as ei2:
            with db.transaction("state"):
                pass
    assert ei2.value is conn2.commit_error
    assert (conn2.commits, conn2.rollbacks, conn2.closes) == (1, 1, 1)
    assert any("[db] 事务回滚失败（state）: ValueError" in r.getMessage()
               for r in caplog.records)

    # 业务异常 + rollback 失败：仍重抛业务原异常
    conn3 = _FakeTxConn()
    conn3.rollback_error = ValueError("rollback boom 3")
    _patch_connect(monkeypatch, conn3)
    err = RuntimeError("body error 3")
    with pytest.raises(RuntimeError) as ei3:
        with db.transaction("state"):
            raise err
    assert ei3.value is err
    assert (conn3.commits, conn3.rollbacks, conn3.closes) == (0, 1, 1)


def test_ac2_begin_immediate_failure_and_read(monkeypatch):
    from server import db

    conn = _FakeTxConn()
    conn.execute_error = RuntimeError("begin boom")
    _patch_connect(monkeypatch, conn)
    with pytest.raises(RuntimeError) as ei:
        with db.transaction("state", immediate=True):
            pass
    assert ei.value is conn.execute_error
    assert (conn.commits, conn.rollbacks, conn.closes) == (0, 1, 1)

    # read 正常：不 commit、不 rollback、恰 1 次 close
    conn2 = _FakeTxConn()
    _patch_connect(monkeypatch, conn2)
    with db.read("state") as got:
        assert got is conn2
    assert (conn2.commits, conn2.rollbacks, conn2.closes) == (0, 0, 1)
    # read 异常：同样 0/0/1 且原样重抛
    conn3 = _FakeTxConn()
    _patch_connect(monkeypatch, conn3)
    err = RuntimeError("read body")
    with pytest.raises(RuntimeError) as ei3:
        with db.read("state"):
            raise err
    assert ei3.value is err
    assert (conn3.commits, conn3.rollbacks, conn3.closes) == (0, 0, 1)

    # connect 抛异常：原样传播、无 rollback/close 机会
    err2 = db.DatabaseUnavailable("pg down")

    def _boom(database="state"):
        raise err2

    monkeypatch.setattr(db, "connect", _boom)
    with pytest.raises(db.DatabaseUnavailable) as ei4:
        with db.transaction("state"):
            pass
    assert ei4.value is err2
    with pytest.raises(db.DatabaseUnavailable) as ei5:
        with db.read("state"):
            pass
    assert ei5.value is err2


# ------------------------------------------------------------------ AC4 方言片段

def test_ac4_lock_clause_and_fetch_dicts(monkeypatch):
    from server import db

    assert db.lock_clause(object()) == ""
    monkeypatch.setattr(db, "is_postgres", lambda conn: True)
    assert db.lock_clause(object()) == " FOR UPDATE"
    monkeypatch.setattr(db, "is_postgres", lambda conn: False)

    raw = sqlite3.connect(":memory:")
    try:
        cur = raw.execute("SELECT 1 AS a, 'x' AS b")
        assert db.fetch_dicts(cur) == [{"a": 1, "b": "x"}]
        empty = raw.execute("SELECT 1 AS a, 'x' AS b WHERE 0")
        assert db.fetch_dicts(empty) == []
    finally:
        raw.close()

    class _NoDesc:
        description = None

        def fetchall(self):
            raise AssertionError("description 为空时不应 fetchall")

    assert db.fetch_dicts(_NoDesc()) == []

    class _PgLikeCursor:
        description = [("a",), ("b",)]

        def fetchall(self):
            return [db._DictRow((5, "y"), ["a", "b"])]

    got = db.fetch_dicts(_PgLikeCursor())
    assert got == [{"a": 5, "b": "y"}]
    assert type(got[0]) is dict


# ------------------------------------------------------------------ AC5 schema 注册表

def test_ac5_sqlite_table_registry_and_idempotent_init(monkeypatch):
    from server import config, context_summary, db, memories, notifications

    assert set(db.SQLITE_TABLE_DDL) == {
        "user_memories", "session_notifications", "context_summaries"}
    mem_ddl = "\n".join(db.SQLITE_TABLE_DDL["user_memories"])
    assert "CREATE TABLE IF NOT EXISTS user_memories" in mem_ddl
    assert "enabled INTEGER NOT NULL DEFAULT 1" in mem_ddl
    assert "CREATE INDEX IF NOT EXISTS idx_user_memories_user_enabled" in mem_ddl
    notif_ddl = "\n".join(db.SQLITE_TABLE_DDL["session_notifications"])
    assert "CREATE TABLE IF NOT EXISTS session_notifications" in notif_ddl
    assert "read_at REAL" in notif_ddl
    assert "idx_session_notifications_owner_unread" in notif_ddl
    ctx_ddl = "\n".join(db.SQLITE_TABLE_DDL["context_summaries"])
    assert "CREATE TABLE IF NOT EXISTS context_summaries" in ctx_ddl
    assert "updated REAL NOT NULL" in ctx_ddl

    memories.init()
    notifications.init()
    raw = sqlite3.connect(config.STATE_DB)
    try:
        tables = {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if not r[0].startswith("sqlite_")}
        indexes = {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            if not r[0].startswith("sqlite_")}
        assert tables == {"user_memories", "session_notifications"}
        assert indexes == {"idx_user_memories_user_enabled",
                           "idx_session_notifications_owner_unread"}
        # 重复 init 幂等（清缓存强制重跑 DDL）
        monkeypatch.setattr(memories, "_schema_ready_path", None)
        monkeypatch.setattr(notifications, "_schema_ready_path", None)
        memories.init()
        notifications.init()
        tables2 = {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if not r[0].startswith("sqlite_")}
        assert tables2 == {"user_memories", "session_notifications"}
        # ensure_sqlite_table：注册表第三张表；未知表 KeyError；不 commit
        raw.execute("DROP TABLE IF EXISTS context_summaries")
        raw.commit()

        class _NoCommit:
            def __init__(self_inner, conn):
                self_inner.conn = conn

            def execute(self_inner, sql, params=None):
                return self_inner.conn.execute(sql, params or ())

        db.ensure_sqlite_table(_NoCommit(raw), "context_summaries")
        tables3 = {r[0] for r in raw.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if not r[0].startswith("sqlite_")}
        assert tables3 == {"user_memories", "session_notifications",
                           "context_summaries"}
        with pytest.raises(KeyError):
            db.ensure_sqlite_table(_NoCommit(raw), "no_such_table")
    finally:
        raw.close()

    # context_summary 仍可用（ensure_schema 在 SQLite 先建 sessions 表再建摘要表）
    assert context_summary.get("no-such-session") is None
    assert context_summary.save("s-ac5", "摘要", 2, 0) is True
    assert context_summary.get("s-ac5")["summary"] == "摘要"


# ------------------------------------------------------------------ AC3/AC4/AC10 AST

def _top_level_imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield ("import", alias.name, 0, [])
        elif isinstance(node, ast.ImportFrom):
            yield ("from", node.module or "", node.level,
                   [a.name for a in node.names])


def test_ac3_repositories_have_no_transaction_rights():
    repo_dir = ROOT / "server" / "repositories"
    assert sorted(p.name for p in repo_dir.glob("*.py")) == [
        "__init__.py", "context_summaries.py", "memories.py", "notifications.py"]
    forbidden = (".commit(", ".rollback(", ".close(", "db.connect(",
                 "db.transaction(", "db.read(", "threading", "sqlite3",
                 "time.", "%s", "isinstance(", "is_postgres(", "FOR UPDATE")
    expected_funcs = {
        "memories.py": {
            "insert_memory", "list_active", "touch", "list_memories",
            "update_memory", "delete_memory", "delete_memories",
            "delete_expired"},
        "notifications.py": {"insert", "mark_task_read", "list_unread", "mark_read"},
        "context_summaries.py": {
            "get_summary", "lock_session_generation", "upsert_summary",
            "delete_summary"},
    }
    for path in sorted(repo_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{path.name} 出现禁用写法 {token!r}"
        tree = ast.parse(text)
        for kind, module, level, names in _top_level_imports(path):
            if kind == "import":
                assert module.split(".")[0] in {"typing", "__future__"}, (path.name, module)
            else:
                if level:
                    raise AssertionError(f"{path.name} 不得相对导入 {module}")
                if module == "server":
                    assert names == ["db"], (path.name, names)
                else:
                    assert module.split(".")[0] in {"typing", "__future__"}, (path.name, module)
        funcs = {n.name: n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if path.name == "__init__.py":
            assert not funcs
            continue
        for fn_name, node in funcs.items():
            assert node.args.args and node.args.args[0].arg == "conn", (
                path.name, fn_name)
        assert expected_funcs[path.name] <= set(funcs), (
            path.name, expected_funcs[path.name] - set(funcs))


def test_ac4_business_modules_are_dialect_free():
    forbidden = ("sqlite3", "is_postgres", "%s", "row_factory", "SELECT ",
                 "INSERT ", "UPDATE ", "DELETE ", "CREATE TABLE",
                 "ON CONFLICT", "BEGIN IMMEDIATE", "FOR UPDATE")
    expected_repo = {
        "memories.py": "memories",
        "notifications.py": "notifications",
        "context_summary.py": "context_summaries",
    }
    for name, repo_name in expected_repo.items():
        text = (ROOT / "server" / name).read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"{name} 出现后端分叉/SQL 字面量 {token!r}"
        tree = ast.parse(text)
        repo_imports = [
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.level == 1
            and node.module == "repositories"]
        assert repo_imports, f"{name} 未从 server.repositories 导入"
        names = [a.name for node in repo_imports for a in node.names]
        assert repo_name in names, (name, names)
        assert "from . import db" in text or "from . import" in text


def test_ac10_db_package_import_boundaries():
    db_dir = ROOT / "server" / "db"
    assert sorted(p.name for p in db_dir.glob("*.py")) == [
        "__init__.py", "connection.py", "errors.py", "schema.py", "sql.py",
        "transaction.py"]
    for path in sorted(db_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for kind, module, level, names in _top_level_imports(path):
            if kind == "import":
                root = module.split(".")[0]
                assert root in STDLIB or root in {"psycopg", "psycopg_pool"}, (
                    path.name, module)
            elif level == 0 and module.split(".")[0] in (
                    STDLIB | {"psycopg", "psycopg_pool"}):
                continue
            elif level == 1:
                assert module in {"", "errors", "sql", "schema", "connection",
                                  "transaction"}, (path.name, module)
            elif level == 2:
                assert module == "config" or (not module and names == ["config"]), (
                    path.name, module, names)
            else:
                raise AssertionError(f"{path.name} 顶层非法导入 {module!r}")
        for needle in ("topology_guard", "capacity_metrics", "repositories"):
            for kind, module, level, names in _top_level_imports(path):
                assert needle not in module and needle not in names, (
                    path.name, needle)
            assert f"server.{needle}" not in text or needle == "repositories"
        for business in ("server.memories", "server.notifications",
                         "server.context_summary"):
            assert business not in text, (path.name, business)
    conn_src = (db_dir / "connection.py").read_text(encoding="utf-8")
    assert "from ..topology_guard import validate_pool_limits" in conn_src
    assert "from server import capacity_metrics" in conn_src


def test_ac10_repositories_import_boundary_and_no_cycle():
    repo_dir = ROOT / "server" / "repositories"
    for path in sorted(repo_dir.glob("*.py")):
        for kind, module, level, names in _top_level_imports(path):
            if kind == "import":
                assert module.split(".")[0] in {"typing", "__future__"}, (path.name, module)
                continue
            assert level == 0, (path.name, "相对导入")
            if module == "server":
                assert names == ["db"]
            else:
                assert module.split(".")[0] in {"typing", "__future__"}, (path.name, module)
    for name in ("memories.py", "notifications.py", "context_summary.py"):
        tree = ast.parse((ROOT / "server" / name).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                imported.add(node.module or "")
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
        assert "server.main" not in imported and "main" not in imported
        assert "routes" not in imported and "bootstrap" not in imported
