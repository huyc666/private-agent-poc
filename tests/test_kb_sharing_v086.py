"""共享知识库协作流（v0.86 / PLAN 18.2）验收测试。

spec: docs/specs/18.2-kb-sharing.md（v3.1 定稿）。
红测试先行：本文件先在无实现时运行跑红（见 spec §6），随后实现转绿。
"""
import asyncio
import io
import json
import sqlite3
import threading
import time
import zipfile
from pathlib import Path

import pytest

from server import (approval, approval_worker, audit, auth, config, db,
                    kb_access, kb_admin, packs, usage)
from tools import build_kb, migrate_db


DOC = "# 考勤制度\n\n迟到三次扣绩效。\n"

SHARED_LOGIN = "共享知识库协作需登录后使用（当前为开放模式或匿名身份）。"
MEMBER_DENY = "知识库不存在或无权操作"
MAINTAIN_FORBIDDEN = {"error": "需要管理员或知识库维护权限"}
KB_NOT_FOUND = {"error": "知识库不存在"}
KB_TYPES = ("kb_join_request", "kb_invite", "kb_owner_transfer")
TWELVE_COLS = {"aid", "tool", "args", "status", "created", "decided",
               "user_id", "session_id", "decided_by", "worker_id",
               "executed_at", "resume_state"}


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)


# ---------------------------------------------------------------- 通用辅助

def _ensure_user(name: str, role: str = "user", department: str = "") -> str:
    key = auth.add_user(name, role=role)
    if key is None:
        key = auth.rotate_user(name)
    if department:
        auth.set_department(name, department)
    return key


def _client(client_factory, username: str, role: str = "user",
            department: str = "") -> object:
    key = _ensure_user(username, role=role, department=department)
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def _as(username: str, role: str = "user", department: str = "") -> None:
    usage.current_identity.set(usage.Identity(
        username=username, role=role, department=department,
        auth_source="test"))
    usage.current_user.set(username or "anonymous")


def _tool(name: str):
    import server.tools_kb_collab as tk
    return getattr(tk, name)


def _call(tool_name: str, *args, **kwargs):
    return _tool(tool_name)(*args, **kwargs)


def _connect():
    p = Path(config.STATE_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    return db.connect("state")


def _approval_row(aid: str):
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        approval._ensure_schema(conn)
        row = conn.execute(
            "SELECT * FROM approvals WHERE aid = ?", (aid,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _member_row(kb: str, username: str):
    from server import kb_members
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        kb_members._ensure_schema(conn)
        row = conn.execute(
            "SELECT * FROM kb_members WHERE kb = ? AND username = ?",
            (kb, username)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _member_rows(kb: str) -> list[dict]:
    from server import kb_members
    conn = _connect()
    conn.row_factory = sqlite3.Row
    try:
        kb_members._ensure_schema(conn)
        rows = conn.execute(
            "SELECT * FROM kb_members WHERE kb = ? ORDER BY username",
            (kb,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _insert_approval(aid: str, tool: str, args: dict, user_id: str = "",
                     created: float | None = None, status: str = "pending",
                     resume_state: str | None = None) -> None:
    conn = _connect()
    try:
        approval._ensure_schema(conn)
        conn.execute(
            "INSERT INTO approvals (aid, tool, args, status, created, user_id,"
            " session_id, resume_state) VALUES (?,?,?,?,?,?,?,?)",
            (aid, tool, json.dumps(args, ensure_ascii=False), status,
             time.time() if created is None else created,
             user_id, "", resume_state))
        conn.commit()
    finally:
        conn.close()


def _update_approval(aid: str, **fields) -> None:
    conn = _connect()
    try:
        approval._ensure_schema(conn)
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE approvals SET {sets} WHERE aid = ?",
                     (*fields.values(), aid))
        conn.commit()
    finally:
        conn.close()


def _seed_member(kb: str, username: str, role: str = "viewer",
                 status: str = "active", invited_by: str = "") -> None:
    from server import kb_members
    conn = _connect()
    try:
        kb_members._ensure_schema(conn)
        now = time.time()
        conn.execute(
            "INSERT INTO kb_members (kb, username, role, status, invited_by,"
            " created, updated) VALUES (?,?,?,?,?,?,?)"
            " ON CONFLICT(kb, username) DO UPDATE SET role=excluded.role,"
            " status=excluded.status, invited_by=excluded.invited_by,"
            " updated=excluded.updated",
            (kb, username, role, status, invited_by, now, now))
        conn.commit()
    finally:
        conn.close()


def _seed_library(kb: str = "team", owner: str = "alice") -> None:
    """建库 + 落 owner 行（走 kb_collab 写路径，保留新建知识库审计）。"""
    from server import kb_collab
    kb_collab.create_shared_library(kb, owner)


def _write_pack(name: str, extra: str) -> Path:
    pack_dir = config.PACKS_DIR / name
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "pack.yaml").write_text(
        f"name: {name}\nversion: 1.0.0\ncore_version: \">=0.12.0\"\n"
        f"description: {name} 知识库\n" + extra, encoding="utf-8")
    packs.invalidate_scan_cache()
    return pack_dir


def _indexed_library(kb: str = "team") -> Path:
    kb_dir = config.KB_HOME / kb
    kb_dir.mkdir(parents=True, exist_ok=True)
    (kb_dir / "制度.md").write_text(DOC, encoding="utf-8")
    build_kb.build(kb_dir)
    return kb_dir


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def _audits(action: str) -> list[dict]:
    return audit.query(action=action, limit=200)


def _submit_join(username: str, kb: str = "team", role: str = "viewer") -> str:
    _as(username)
    before = {r["aid"] for r in approval.list_recent(limit=200)}
    _call("kb_apply_join", kb, role)
    rows = [r for r in approval.list_recent(limit=200)
            if r["aid"] not in before and r["tool"] == "kb_join_request"]
    assert len(rows) == 1, "kb_apply_join did not create exactly one request"
    return rows[0]["aid"]


def _submit_invite(actor: str, target: str, kb: str = "team",
                   role: str = "viewer") -> str:
    _as(actor)
    before = {r["aid"] for r in approval.list_recent(limit=200)}
    _call("kb_invite_member", kb, target, role)
    rows = [r for r in approval.list_recent(limit=200)
            if r["aid"] not in before and r["tool"] == "kb_invite"]
    assert len(rows) == 1, "kb_invite_member did not create exactly one request"
    return rows[0]["aid"]


# ---------------------------------------------------------------- AC1 数据层

def test_ac1_kb_members_table_registered_pg_and_migration():
    from server import kb_members
    assert kb_members is not None
    assert "kb_members" in db.PG_TABLES
    assert len(db.PG_TABLES) == 24
    assert "CREATE TABLE IF NOT EXISTS kb_members" in db.PG_DDL
    assert "kb_members" in migrate_db.STATE_TABLES
    assert len(migrate_db.STATE_TABLES) == 22
    assert migrate_db.TABLE_SOURCES.get("kb_members") == "state"
    assert "kb_members" in migrate_db.OPTIONAL_TABLES
    assert "kb_members" not in migrate_db.TRANSIENT_TABLES
    migrate_db._assert_table_coverage()
    assert "doc_fingerprints" not in db.PG_TABLES
    assert "doc_fingerprints" not in migrate_db.STATE_TABLES


def test_ac1_kb_members_sqlite_schema_idempotent(monkeypatch):
    from server import kb_members
    conn = _connect()
    try:
        kb_members._ensure_schema(conn)
        kb_members._ensure_schema(conn)
        info = {r[1]: r for r in conn.execute(
            "PRAGMA table_info(kb_members)")}
        assert {"kb", "username", "role", "status", "invited_by",
                "created", "updated"} <= set(info)
        assert info["kb"][5] == 1 and info["username"][5] == 2
        assert info["role"][4] == "'viewer'"
        assert info["status"][4] == "'active'"
        assert info["invited_by"][4] == "''"
        assert info["created"][3] == 1 and info["updated"][3] == 1
    finally:
        conn.close()

    class _FakePG:
        def execute(self, *args, **kwargs):
            raise AssertionError("PG connection must return before DDL")

    monkeypatch.setattr(db, "is_postgres", lambda c: True)
    kb_members._ensure_schema(_FakePG())


def test_ac1_pg_translate_no_placeholder():
    from server import kb_members
    ddl = next((stmt for stmt in db.PG_DDL.split(";")
                if "kb_members" in stmt), None)
    assert ddl is not None
    translated = db.translate_sql(ddl, postgres=True)
    assert "?" not in translated
    assert "CREATE TABLE IF NOT EXISTS kb_members" in translated

    class _RecordingConn:
        def __init__(self, inner):
            self._inner = inner
            self.sqls = []

        def execute(self, sql, params=()):
            self.sqls.append(sql)
            return self._inner.execute(sql, params)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    inner = sqlite3.connect(":memory:")
    rec = _RecordingConn(inner)
    try:
        kb_members._ensure_schema(inner)
        assert kb_members.activate(rec, "team", "bob", "viewer", "alice") is True
        inner.commit()
    finally:
        inner.close()
    assert rec.sqls
    for sql in rec.sqls:
        assert "?" not in db.translate_sql(sql, postgres=True)
    assert any("ON CONFLICT (kb, username)" in sql for sql in rec.sqls)


def test_ac1_legacy_sqlite_without_kb_members_migrates(tmp_path, monkeypatch):
    legacy_state = tmp_path / "legacy_state.db"
    legacy_usage = tmp_path / "legacy_usage.db"
    legacy_state_tables = [
        "messages", "session_meta", "approvals", "api_users", "auth_tokens",
        "login_fails", "audit_log", "session_locks", "workflow_instances",
        "workflow_schedules", "workflow_trigger_attempts", "disabled_packs",
    ]
    conn = sqlite3.connect(str(legacy_state))
    for table in legacy_state_tables:
        conn.execute(f"CREATE TABLE {table} (id INTEGER)")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(str(legacy_usage))
    for table in ("usage_records", "run_records"):
        conn.execute(f"CREATE TABLE {table} (id INTEGER)")
    conn.commit()
    conn.close()

    migrate_db._assert_sources({"state": legacy_state, "usage": legacy_usage})

    copied: list[str] = []
    monkeypatch.setattr(db, "ensure_postgres_schema", lambda t: None)
    monkeypatch.setattr(migrate_db, "_assert_empty_target", lambda t: None)
    monkeypatch.setattr(migrate_db, "_copy_table",
                        lambda target, source, table: copied.append(table))

    class _FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args, **kwargs):
            return None

        def fetchone(self):
            return (0,)

    class _FakePG:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return _FakeCursor()

        def commit(self):
            return None

        def rollback(self):
            return None

    monkeypatch.setattr(migrate_db.psycopg, "connect", lambda url: _FakePG())
    migrate_db.migrate(str(legacy_state), str(legacy_usage), "postgresql://x/y",
                       assume_yes=True)
    assert "messages" in copied
    assert "kb_members" not in copied


# ---------------------------------------------------------------- AC2 建库

def test_ac2_tool_create_library_assigns_owner():
    _as("alice", "user")
    out = _call("kb_create_library", "Team_A")
    assert out == "知识库「team_a」已创建，你是负责人（owner）"
    assert (config.KB_HOME / "team_a").is_dir()
    row = _member_row("team_a", "alice")
    assert row is not None
    assert (row["role"], row["status"]) == ("owner", "active")
    recs = [a for a in _audits("新建知识库") if a["target"] == "team_a"]
    assert recs and recs[0]["detail"] == "owner=alice"
    assert recs[0]["actor"] == "alice"
    assert str(config.KB_HOME) not in out


def test_ac2_create_library_duplicate_and_invalid_name():
    _as("alice")
    _call("kb_create_library", "team")
    before = _member_rows("team")
    out = _call("kb_create_library", "team")
    assert out == "知识库「team」已存在"
    bad = _call("kb_create_library", "Bad Name!")
    assert bad == "库名只允许小写字母/数字/连字符/下划线，≤64 字符"
    assert _member_rows("team") == before
    assert str(config.KB_HOME) not in out
    assert str(config.KB_HOME) not in bad
    assert not (config.KB_HOME / "bad name!").exists()


def test_ac2_admin_endpoint_create_assigns_owner(client_factory, monkeypatch,
                                                tmp_path):
    from server import kb_members
    admin = _client(client_factory, "root", "admin")
    r = admin.post("/api/admin/kb", json={"name": "ops"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["name"] == "ops" and body["message"]
    row = _member_row("ops", "root")
    assert row is not None and row["role"] == "owner" and row["status"] == "active"
    recs = [a for a in _audits("新建知识库") if a["target"] == "ops"]
    assert recs and recs[0]["detail"] == "owner=root"

    real_register = kb_members.register_owner

    def _boom(kb, username):
        raise RuntimeError("register failed")

    monkeypatch.setattr(kb_members, "register_owner", _boom)
    r2 = admin.post("/api/admin/kb", json={"name": "ops2"})
    assert r2.status_code == 200
    assert r2.json()["ok"] is True and r2.json()["name"] == "ops2"
    assert (config.KB_HOME / "ops2").is_dir()
    fails = [a for a in _audits("知识库负责人登记失败")
             if a["target"] == "ops2"]
    assert fails and fails[0]["detail"] == "owner=root"
    monkeypatch.setattr(kb_members, "register_owner", real_register)
    assert _member_row("ops2", "root") is None


def test_ac2_create_library_requires_identity():
    usage.current_identity.set(None)
    out = _call("kb_create_library", "team")
    assert out == SHARED_LOGIN
    assert not (config.KB_HOME / "team").exists()
    assert _member_rows("team") == []
    usage.current_identity.set(usage.Identity(
        username="", role="user", department="", auth_source="test"))
    assert _call("kb_create_library", "team2") == SHARED_LOGIN
    assert not (config.KB_HOME / "team2").exists()


# ---------------------------------------------------------------- AC3 邀请

def test_ac3_owner_invite_creates_direct_approval():
    _seed_library("team", "alice")
    _ensure_user("bob")
    _as("alice")
    out = _call("kb_invite_member", "team", "bob", "editor")
    assert isinstance(out, str) and str(config.KB_HOME) not in out
    rows = [r for r in approval.list_recent(limit=50) if r["tool"] == "kb_invite"]
    assert len(rows) == 1
    row = _approval_row(rows[0]["aid"])
    assert row["status"] == "pending"
    assert row["resume_state"] == "direct"
    assert row["session_id"] == ""
    assert row["user_id"] == "alice"
    args = json.loads(row["args"])
    assert args == {"kb": "team", "username": "bob", "role": "editor",
                    "invited_by": "alice"}
    recs = _audits("知识库邀请发出")
    assert recs and recs[0]["target"] == "team"
    assert recs[0]["detail"] == "bob:editor"
    assert recs[0]["actor"] == "alice"


def test_ac3_invite_rejects_non_owner_and_bad_target():
    _seed_library("team", "alice")
    _seed_member("team", "bob", "viewer")
    _seed_member("team", "carol", "editor")
    _ensure_user("dave")
    _ensure_user("revoked")
    auth.revoke_user("revoked")

    _as("bob")
    assert _call("kb_invite_member", "team", "dave") == MEMBER_DENY
    _as("carol")
    assert _call("kb_invite_member", "team", "dave") == MEMBER_DENY
    _as("dave")
    assert _call("kb_invite_member", "team", "carol") == MEMBER_DENY
    _as("alice")
    assert _call("kb_invite_member", "no-such", "dave") == MEMBER_DENY
    assert _call("kb_invite_member", "team", "nobody") == "目标用户不存在或已停用"
    assert _call("kb_invite_member", "team", "revoked") == "目标用户不存在或已停用"
    assert _call("kb_invite_member", "team", "alice") == "目标用户不存在或已停用"
    assert [r for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_invite"] == []
    # 允许路径成对：邀请合法目标成功建单
    _as("alice")
    _call("kb_invite_member", "team", "dave", "viewer")
    assert len([r for r in approval.list_recent(limit=50)
                if r["tool"] == "kb_invite"]) == 1


def test_ac3_invite_rejects_owner_role_and_duplicate_pending():
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    _ensure_user("dave")
    _seed_member("team", "carol", "viewer")
    _as("alice")
    assert _call("kb_invite_member", "team", "bob", "owner") == (
        "角色仅支持 viewer 或 editor（owner 仅可经负责人转让产生）")
    assert _call("kb_invite_member", "team", "carol") == "该用户已是知识库成员"

    _call("kb_invite_member", "team", "bob")
    assert _call("kb_invite_member", "team", "bob") == "已有待确认邀请"

    _submit_join("dave", "team")
    _as("alice")
    assert _call("kb_invite_member", "team", "dave") == (
        "该用户已有待审批的加入申请，请先处理该申请")
    # 允许路径成对：新目标可正常邀请
    _ensure_user("erin")
    _as("alice")
    _call("kb_invite_member", "team", "erin")
    assert len([r for r in approval.list_recent(limit=50)
                if r["tool"] == "kb_invite"]) == 2

    # 每库未过期 pending ≥ 50 → 上限文案
    conn = _connect()
    try:
        approval._ensure_schema(conn)
        now = time.time()
        for i in range(55):
            conn.execute(
                "INSERT INTO approvals (aid, tool, args, status, created,"
                " user_id, session_id, resume_state) VALUES (?,?,?,?,?,?,?,?)",
                (f"fill{i}", "kb_join_request",
                 json.dumps({"kb": "team", "username": f"filler{i}",
                             "role": "viewer"}),
                 "pending", now, f"filler{i}", "", "direct"))
        conn.commit()
    finally:
        conn.close()
    _ensure_user("frank")
    _as("alice")
    assert _call("kb_invite_member", "team", "frank") == (
        "该知识库待处理审批过多，请先处理")


# ---------------------------------------------------------------- AC4 申请

def test_ac4_apply_creates_direct_approval():
    _seed_library("team", "alice")
    _ensure_user("bob")
    _as("bob")
    out = _call("kb_apply_join", "team")
    assert isinstance(out, str) and str(config.KB_HOME) not in out
    rows = [r for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_join_request"]
    assert len(rows) == 1
    row = _approval_row(rows[0]["aid"])
    assert row["status"] == "pending"
    assert row["resume_state"] == "direct"
    assert row["session_id"] == ""
    assert row["user_id"] == "bob"
    args = json.loads(row["args"])
    assert args == {"kb": "team", "username": "bob", "role": "viewer"}
    recs = _audits("知识库申请提交")
    assert recs and recs[0]["target"] == "team"
    assert recs[0]["detail"] == "bob:viewer"
    assert recs[0]["actor"] == "bob"


def test_ac4_apply_unknown_library_indistinguishable():
    _seed_library("team", "alice")
    _ensure_user("bob")
    _as("bob")
    a = _call("kb_apply_join", "no-such")
    b = _call("kb_apply_join", "Bad!")
    assert a == b == MEMBER_DENY
    # 允许路径成对：存在的库可申请
    _as("bob")
    _call("kb_apply_join", "team")
    assert len([r for r in approval.list_recent(limit=50)
                if r["tool"] == "kb_join_request"]) == 1


def test_ac4_apply_rejects_member_and_duplicate():
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    _ensure_user("dave")
    _seed_member("team", "carol", "viewer")
    _as("carol")
    assert _call("kb_apply_join", "team") == "你已是该知识库成员"
    _as("bob")
    assert _call("kb_apply_join", "team", "owner") == "角色仅支持 viewer 或 editor"
    _call("kb_apply_join", "team")
    _as("bob")
    assert _call("kb_apply_join", "team") == "已有待审批申请"
    _submit_invite("alice", "dave", "team")
    _as("dave")
    assert _call("kb_apply_join", "team") == "已有待确认邀请，请直接确认或拒绝"
    # 允许路径成对：editor 角色可申请
    _ensure_user("erin")
    _as("erin")
    _call("kb_apply_join", "team", "editor")
    row = [r for r in approval.list_recent(limit=50)
           if r["tool"] == "kb_join_request" and r["user_id"] == "erin"][0]
    assert json.loads(row["args"])["role"] == "editor"


# ---------------------------------------------------------------- AC5 通过生效

def test_ac5_join_approved_by_owner_grants_membership(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    owner = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team", "editor")
    r = owner.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    row = _member_row("team", "bob")
    assert (row["role"], row["status"]) == ("editor", "active")
    assert row["invited_by"] == "alice"
    ap = _approval_row(aid)
    assert ap["status"] == "approved"
    assert ap["decided_by"] == "alice"
    assert ap["executed_at"] is not None
    assert ap["resume_state"] == "direct" and ap["session_id"] == ""
    joins = _audits("知识库成员加入")
    assert any(a["detail"] == "bob:editor;via=apply" for a in joins)
    routes = _audits("审批通过")
    assert any(a["target"] == aid for a in routes)


def test_ac5_invite_approved_by_invitee_grants_membership(client_factory):
    _seed_library("team", "alice")
    invitee = _client(client_factory, "bob", "user")
    aid = _submit_invite("alice", "bob", "team", "editor")
    r = invitee.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    row = _member_row("team", "bob")
    assert (row["role"], row["status"]) == ("editor", "active")
    assert row["invited_by"] == "alice"
    joins = _audits("知识库成员加入")
    assert any(a["detail"] == "bob:editor;via=invite" for a in joins)
    # 允许路径成对：被邀请人也能拒绝（另建一条）
    _ensure_user("carol")
    carol = _client(client_factory, "carol", "user")
    aid2 = _submit_invite("alice", "carol", "team", "viewer")
    r2 = carol.post("/api/approve", json={"approval_id": aid2, "approve": False})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "carol") is None


def test_ac5_direct_approval_not_resumable_by_worker(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    owner = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team")
    r = owner.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}

    assert all(row["aid"] != aid for row in approval.list_resumable(limit=100))
    asyncio.run(approval_worker.scan_once())
    ap = _approval_row(aid)
    assert ap["status"] == "approved"
    assert ap["resume_state"] == "direct"
    assert ap["resume_state"] != "failed"
    assert approval.has_open_approval("") is False
    assert approval.has_open_approval(aid) is False
    approval.mark_abandoned(grace=0)
    ap2 = _approval_row(aid)
    assert ap2["status"] == "approved" and ap2["resume_state"] == "direct"


# ---------------------------------------------------------------- AC6 拒绝

def test_ac6_join_rejected_no_membership(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    owner = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team")
    r = owner.post("/api/approve", json={"approval_id": aid, "approve": False})
    assert r.status_code == 200 and r.json() == {"ok": True}
    ap = _approval_row(aid)
    assert ap["status"] == "rejected" and ap["decided_by"] == "alice"
    row = _member_row("team", "bob")
    assert row is None or row["status"] != "active"
    assert kb_access.kb_allowed("team", "user", "", username="bob") is False
    assert any(a["detail"] == "bob:viewer" for a in _audits("知识库申请驳回"))
    assert any(a["target"] == aid for a in _audits("审批驳回"))


def test_ac6_invite_rejected_no_membership(client_factory):
    _seed_library("team", "alice")
    invitee = _client(client_factory, "bob", "user")
    aid = _submit_invite("alice", "bob", "team", "viewer")
    r = invitee.post("/api/approve", json={"approval_id": aid, "approve": False})
    assert r.status_code == 200 and r.json() == {"ok": True}
    ap = _approval_row(aid)
    assert ap["status"] == "rejected" and ap["decided_by"] == "bob"
    assert _member_row("team", "bob") is None
    assert any(a["detail"] == "bob:viewer" for a in _audits("知识库邀请拒绝"))
    assert any(a["target"] == aid for a in _audits("审批驳回"))


def test_ac6_reapply_after_reject(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    owner = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team")
    r = owner.post("/api/approve", json={"approval_id": aid, "approve": False})
    assert r.json() == {"ok": True}
    aid2 = _submit_join("bob", "team")
    assert aid2 != aid
    ap2 = _approval_row(aid2)
    assert ap2["status"] == "pending"
    assert _approval_row(aid)["status"] == "rejected"
    # 允许路径成对：新申请可被批准
    r2 = owner.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "bob")["status"] == "active"


# ---------------------------------------------------------------- AC7 决议权限

def test_ac7_non_owner_forbidden(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "dave", "viewer")
    _seed_member("team", "erin", "editor")
    _ensure_user("carol")
    carol = _client(client_factory, "carol", "user")
    dave = _client(client_factory, "dave", "user")
    erin = _client(client_factory, "erin", "user")
    owner = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team")
    for c in (carol, dave, erin):
        r = c.post("/api/approve", json={"approval_id": aid, "approve": True})
        assert r.status_code == 403
        assert r.json() == {"ok": False, "error": "forbidden"}
        assert _approval_row(aid)["status"] == "pending"
        assert _member_row("team", "bob") is None
    r = owner.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "bob")["status"] == "active"


def test_ac7_self_approval_forbidden_for_kb_tools(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    root = _client(client_factory, "root", "admin")
    owner = _client(client_factory, "alice", "user")
    # 申请人（全局 admin）自批 kb_join_request
    aid_join = _submit_join("root", "team")
    r = root.post("/api/approve", json={"approval_id": aid_join, "approve": True})
    assert r.status_code == 403 and r.json() == {"ok": False, "error": "forbidden"}
    assert _approval_row(aid_join)["status"] == "pending"
    assert _member_row("team", "root") is None
    # owner 自批自己的 kb_invite（直接构造邀请行）
    _insert_approval("selfinvite", "kb_invite",
                     {"kb": "team", "username": "alice", "role": "editor",
                      "invited_by": "alice"}, user_id="alice",
                     resume_state="direct")
    r2 = owner.post("/api/approve",
                    json={"approval_id": "selfinvite", "approve": True})
    assert r2.status_code == 403 and r2.json() == {"ok": False, "error": "forbidden"}
    assert _approval_row("selfinvite")["status"] == "pending"
    assert _member_row("team", "alice")["role"] == "owner"
    # 转让人自批自己的 kb_owner_transfer
    _as("alice")
    _call("kb_transfer_owner", "team", "bob")
    tr = [r for r in approval.list_recent(limit=50)
          if r["tool"] == "kb_owner_transfer"][0]
    r3 = owner.post("/api/approve",
                    json={"approval_id": tr["aid"], "approve": True})
    assert r3.status_code == 403 and r3.json() == {"ok": False, "error": "forbidden"}
    assert _approval_row(tr["aid"])["status"] == "pending"
    assert _member_row("team", "alice")["role"] == "owner"
    assert _member_row("team", "bob")["role"] == "editor"
    # 允许路径成对：受让人本人批准转让
    bob = _client(client_factory, "bob", "user")
    r4 = bob.post("/api/approve",
                  json={"approval_id": tr["aid"], "approve": True})
    assert r4.status_code == 200 and r4.json() == {"ok": True}


def test_ac7_invitee_and_admin_policy(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    _ensure_user("dave")
    root = _client(client_factory, "root", "admin")
    appr = _client(client_factory, "appr", "approver")
    owner = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    carol = _client(client_factory, "carol", "user")

    aid_inv = _submit_invite("alice", "bob", "team", "viewer")
    for c in (owner, root, appr):
        r = c.post("/api/approve",
                   json={"approval_id": aid_inv, "approve": True})
        assert r.status_code == 403 and r.json()["error"] == "forbidden"
        assert _approval_row(aid_inv)["status"] == "pending"
        assert _member_row("team", "bob") is None
    r = bob.post("/api/approve", json={"approval_id": aid_inv, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "bob")["status"] == "active"

    # kb_owner_transfer 仅 args.to 可决议
    _as("alice")
    _call("kb_transfer_owner", "team", "bob")
    tr = [r for r in approval.list_recent(limit=50)
          if r["tool"] == "kb_owner_transfer"][0]["aid"]
    for c in (root, appr, owner):
        r = c.post("/api/approve", json={"approval_id": tr, "approve": True})
        assert r.status_code == 403 and r.json()["error"] == "forbidden"
        assert _approval_row(tr)["status"] == "pending"
    r = bob.post("/api/approve", json={"approval_id": tr, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "bob")["role"] == "owner"
    assert _member_row("team", "alice")["role"] == "editor"

    # kb_join_request：admin/approver（≠申请人）可决议
    _seed_library("lib2", "alice")
    aid_j1 = _submit_join("dave", "lib2")
    r = carol.post("/api/approve", json={"approval_id": aid_j1, "approve": True})
    assert r.status_code == 403
    r = root.post("/api/approve", json={"approval_id": aid_j1, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("lib2", "dave")["status"] == "active"
    _ensure_user("erin")
    aid_j2 = _submit_join("erin", "lib2")
    r = appr.post("/api/approve", json={"approval_id": aid_j2, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("lib2", "erin")["status"] == "active"


def test_ac7_blank_username_forbidden(client_factory, monkeypatch):
    _seed_library("team", "alice")
    _ensure_user("bob")
    aid = _submit_join("bob", "team")
    assert approval.resolve(aid, True, "", "admin") == "forbidden"
    assert _approval_row(aid)["status"] == "pending"
    assert _member_row("team", "bob") is None
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    anon = client_factory()
    r = anon.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 403 and r.json() == {"ok": False, "error": "forbidden"}
    assert _approval_row(aid)["status"] == "pending"
    assert _member_row("team", "bob") is None


# ---------------------------------------------------------------- AC8 成员列表

def test_ac8_owner_lists_active_members():
    _seed_library("team", "alice")
    _seed_member("team", "zoe", "viewer")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer", status="removed")
    expected = ["alice — owner", "bob — editor", "zoe — viewer"]

    _as("alice", "user")
    out = _call("kb_list_members", "team")
    assert out.splitlines() == expected
    assert "carol" not in out
    assert str(config.KB_HOME) not in out

    _as("root", "admin")
    assert _call("kb_list_members", "team").splitlines() == expected
    _as("appr", "approver")
    assert _call("kb_list_members", "team").splitlines() == expected


def test_ac8_list_members_denied_for_outsider():
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _as("bob", "user")
    assert _call("kb_list_members", "team") == MEMBER_DENY
    _as("carol", "user")
    assert _call("kb_list_members", "team") == MEMBER_DENY
    _as("dave", "user")
    assert _call("kb_list_members", "team") == MEMBER_DENY
    _as("alice", "user")
    assert _call("kb_list_members", "ghost") == MEMBER_DENY
    _as("root", "admin")
    assert _call("kb_list_members", "ghost") == MEMBER_DENY
    _as("appr", "approver")
    assert _call("kb_list_members", "ghost") == MEMBER_DENY
    # 允许路径成对
    _as("alice", "user")
    assert "bob — editor" in _call("kb_list_members", "team").splitlines()


# ---------------------------------------------------------------- AC9 成员移除

def test_ac9_remove_member_revokes_access(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _indexed_library("team")
    _write_pack("kb-demo",
                "knowledge_bases: [team]\nallowed_roles: [user]\n")
    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    assert "team" in [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]]
    assert bob.get("/api/kb/source?kb=team&doc=制度.md&kind=full").status_code == 200
    assert kb_access.kb_allowed("team", "user", "", username="bob") is True

    before = _member_row("team", "bob")["updated"]
    time.sleep(0.01)
    _as("alice", "user")
    out = _call("kb_remove_member", "team", "bob")
    assert isinstance(out, str) and str(config.KB_HOME) not in out
    row = _member_row("team", "bob")
    assert row["status"] == "removed" and row["updated"] > before
    recs = _audits("知识库成员移除")
    assert recs and recs[0]["target"] == "team" and recs[0]["detail"] == "bob"
    assert recs[0]["actor"] == "alice"

    assert kb_access.kb_allowed("team", "user", "", username="bob") is False
    assert "team" not in [
        x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]]
    r = bob.get("/api/kb/source?kb=team&doc=制度.md&kind=full")
    assert r.status_code == 404 and r.json() == {"error": "知识库不存在"}

    _as("bob", "user")
    _call("kb_apply_join", "team", "viewer")
    assert kb_access.kb_allowed("team", "user", "", username="bob") is False
    bob = _client(client_factory, "bob", "user")
    assert bob.get("/api/kb/source?kb=team&doc=制度.md&kind=full").status_code == 404
    aid = [r["aid"] for r in approval.list_recent(limit=50)
           if r["tool"] == "kb_join_request"][0]
    r = alice.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert bob.get("/api/kb/source?kb=team&doc=制度.md&kind=full").status_code == 200
    assert "team" in [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]]


def test_ac9_remove_closes_pending_approvals(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _insert_approval("inv_bob", "kb_invite",
                     {"kb": "team", "username": "bob", "role": "editor",
                      "invited_by": "alice"}, user_id="alice",
                     resume_state="direct")
    _insert_approval("join_bob", "kb_join_request",
                     {"kb": "team", "username": "bob", "role": "viewer"},
                     user_id="bob", resume_state="direct")
    _insert_approval("tr_bob", "kb_owner_transfer",
                     {"kb": "team", "from": "alice", "to": "bob"},
                     user_id="alice", resume_state="direct")
    _insert_approval("tr_carol", "kb_owner_transfer",
                     {"kb": "team", "from": "alice", "to": "carol"},
                     user_id="alice", resume_state="direct")
    _insert_approval("other_bob", "kb_invite",
                     {"kb": "other", "username": "bob", "role": "viewer",
                      "invited_by": "zoe"}, user_id="zoe",
                     resume_state="direct")
    _as("alice", "user")
    _call("kb_remove_member", "team", "bob")

    for aid in ("inv_bob", "join_bob", "tr_bob"):
        row = _approval_row(aid)
        assert row["status"] == "rejected"
        assert row["decided_by"] == "system"
        assert row["decided"] is not None
        recs = [a for a in _audits("知识库审批失效")
                if a["detail"] == f"aid={aid};reason=member_removed"]
        assert recs, f"missing invalidate audit for {aid}"
        assert recs[0]["actor"] == "system" and recs[0]["role"] == "system"
        assert recs[0]["target"] == "team"
    assert _approval_row("tr_carol")["status"] == "pending"
    assert _approval_row("other_bob")["status"] == "pending"

    bob = _client(client_factory, "bob", "user")
    alice = _client(client_factory, "alice", "user")
    r = bob.post("/api/approve", json={"approval_id": "tr_bob", "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    r = alice.post("/api/approve",
                   json={"approval_id": "join_bob", "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    assert _member_row("team", "bob")["status"] == "removed"
    assert _member_row("team", "alice")["role"] == "owner"


def test_ac9_owner_not_removable():
    _seed_library("team", "alice")
    _as("alice", "user")
    assert _call("kb_remove_member", "team", "alice") == (
        "知识库负责人不可移除，请先转让负责人")
    row = _member_row("team", "alice")
    assert (row["role"], row["status"]) == ("owner", "active")
    _as("root", "admin")
    assert _call("kb_remove_member", "team", "alice") == (
        "知识库负责人不可移除，请先转让负责人")
    assert _member_row("team", "alice")["role"] == "owner"
    _seed_member("team", "olga", "owner")
    _as("alice", "user")
    assert _call("kb_remove_member", "team", "olga") == (
        "知识库负责人不可移除，请先转让负责人")
    row = _member_row("team", "olga")
    assert (row["role"], row["status"]) == ("owner", "active")


def test_ac9_non_owner_cannot_remove():
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _ensure_user("admin", "user")
    _as("admin", "user")
    assert _call("kb_remove_member", "team", "carol") == MEMBER_DENY
    _as("bob", "user")
    assert _call("kb_remove_member", "team", "carol") == MEMBER_DENY
    _as("dave", "user")
    assert _call("kb_remove_member", "team", "carol") == MEMBER_DENY
    assert _member_row("team", "carol")["status"] == "active"

    _as("alice", "user")
    assert _call("kb_remove_member", "team", "dave") == "该用户不是知识库成员"
    _call("kb_remove_member", "team", "bob")
    _as("alice", "user")
    assert _call("kb_remove_member", "team", "bob") == "该用户不是知识库成员"
    _as("root", "admin")
    assert _call("kb_remove_member", "ghost", "carol") == MEMBER_DENY
    _as("root", "admin")
    out = _call("kb_remove_member", "team", "carol")
    assert isinstance(out, str) and str(config.KB_HOME) not in out
    assert _member_row("team", "carol")["status"] == "removed"
    recs = [a for a in _audits("知识库成员移除") if a["detail"] == "carol"]
    assert recs and recs[0]["actor"] == "root"


# ---------------------------------------------------------------- AC10 审批过期

def test_ac10_expired_kb_approval_cannot_grant(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    alice = _client(client_factory, "alice", "user")
    aid = _submit_join("bob", "team")
    _update_approval(aid, created=time.time() - config.APPROVAL_TTL - 5)
    r = alice.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    row = _approval_row(aid)
    assert row["status"] == "expired" and row["decided"] is not None
    m = _member_row("team", "bob")
    assert m is None or m["status"] != "active"
    recs = [a for a in _audits("知识库审批失效")
            if a["detail"] == f"aid={aid};reason=expired"]
    assert recs and recs[0]["actor"] == "system"
    # 允许路径成对：新申请可批准
    aid2 = _submit_join("bob", "team")
    r2 = alice.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}


def test_ac10_cleanup_stale_expires_kb_pending(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    old_aid = _submit_join("bob", "team")
    fresh_aid = _submit_join("carol", "team")
    _update_approval(old_aid,
                     created=time.time() - config.APPROVAL_TTL - 5)
    approval.cleanup_stale()
    assert _approval_row(old_aid)["status"] == "expired"
    assert _approval_row(fresh_aid)["status"] == "pending"
    alice = _client(client_factory, "alice", "user")
    r = alice.post("/api/approve",
                   json={"approval_id": old_aid, "approve": True})
    assert r.status_code == 200 and r.json()["ok"] is False
    r2 = alice.post("/api/approve",
                    json={"approval_id": fresh_aid, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "carol")["status"] == "active"


def test_ac10_expired_does_not_block_reapply(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    alice = _client(client_factory, "alice", "user")
    aid1 = _submit_join("bob", "team")
    _update_approval(aid1, created=time.time() - config.APPROVAL_TTL - 5)
    r = alice.post("/api/approve", json={"approval_id": aid1, "approve": True})
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    assert _approval_row(aid1)["status"] == "expired"
    aid2 = _submit_join("bob", "team")
    assert aid2 != aid1
    assert _approval_row(aid2)["status"] == "pending"
    r2 = alice.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "bob")["status"] == "active"


# ---------------------------------------------------------------- AC11 失配 fail-closed

def test_ac11_stale_invite_not_applicable(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    carol = _client(client_factory, "carol", "user")
    aid = _submit_invite("alice", "bob", "team", "viewer")
    _seed_member("team", "bob", "editor", invited_by="alice")
    r = bob.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 409
    assert r.json() == {"ok": False, "error": "not_applicable"}
    row = _approval_row(aid)
    assert row["status"] == "rejected" and row["decided_by"] == "system"
    assert row["decided"] is not None
    m = _member_row("team", "bob")
    assert (m["role"], m["invited_by"]) == ("editor", "alice")
    recs = [a for a in _audits("知识库审批失效")
            if a["detail"] == f"aid={aid};reason=not_applicable"]
    assert recs and recs[0]["actor"] == "system"
    # 允许路径成对
    aid2 = _submit_invite("alice", "carol", "team", "viewer")
    r2 = carol.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "carol")["role"] == "viewer"


def test_ac11_stale_transfer_not_applicable(client_factory):
    # 转让人已非 owner
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    _as("alice", "user")
    _call("kb_transfer_owner", "team", "bob")
    aid = [r["aid"] for r in approval.list_recent(limit=50)
           if r["tool"] == "kb_owner_transfer"][0]
    _seed_member("team", "alice", "editor", status="active")
    _seed_member("team", "carol", "owner", status="active")
    r = bob.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.status_code == 409
    assert r.json() == {"ok": False, "error": "not_applicable"}
    row = _approval_row(aid)
    assert row["status"] == "rejected" and row["decided_by"] == "system"
    assert _member_row("team", "alice")["role"] == "editor"
    assert _member_row("team", "bob")["role"] == "editor"
    assert _member_row("team", "carol")["role"] == "owner"
    recs = [a for a in _audits("知识库审批失效")
            if a["detail"] == f"aid={aid};reason=not_applicable"]
    assert recs

    # 受让人已被移除
    _seed_library("team2", "alice")
    _seed_member("team2", "bob", "editor")
    _as("alice", "user")
    _call("kb_transfer_owner", "team2", "bob")
    aid2 = [r["aid"] for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer" and r["aid"] != aid][0]
    _seed_member("team2", "bob", "editor", status="removed")
    bob = _client(client_factory, "bob", "user")
    r2 = bob.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 409
    assert r2.json() == {"ok": False, "error": "not_applicable"}
    assert _member_row("team2", "alice")["role"] == "owner"
    assert _member_row("team2", "bob")["status"] == "removed"
    assert _approval_row(aid2)["status"] == "rejected"
    # 允许路径成对：恢复成员后重新发起并批准
    _seed_member("team2", "bob", "editor", status="active")
    _as("alice", "user")
    _call("kb_transfer_owner", "team2", "bob")
    aid3 = [r["aid"] for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer"
            and r["aid"] not in (aid, aid2) and r["status"] == "pending"][0]
    r3 = bob.post("/api/approve", json={"approval_id": aid3, "approve": True})
    assert r3.status_code == 200 and r3.json() == {"ok": True}
    assert _member_row("team2", "bob")["role"] == "owner"
    assert _member_row("team2", "alice")["role"] == "editor"


def test_ac11_concurrent_decide_single_winner(client_factory):
    _seed_library("team", "alice")
    aid = _submit_join("bob", "team")
    barrier = threading.Barrier(2)
    results: list[str] = []
    lock = threading.Lock()

    def _worker():
        barrier.wait(timeout=5)
        res = approval.resolve(aid, True, "alice", "user")
        with lock:
            results.append(res)

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert sorted(results) == ["not_found", "ok"]
    assert _approval_row(aid)["status"] == "approved"
    assert _member_row("team", "bob")["status"] == "active"
    joins = [a for a in _audits("知识库成员加入")
             if a["detail"] == "bob:viewer;via=apply"]
    assert len(joins) == 1


def test_ac11_apply_failure_rolls_back(monkeypatch):
    from server import kb_members
    _seed_library("team", "alice")
    aid = _submit_join("bob", "team")
    real_activate = kb_members.activate

    def _boom(*args, **kwargs):
        raise RuntimeError("activate exploded")

    monkeypatch.setattr(kb_members, "activate", _boom)
    with pytest.raises(RuntimeError):
        approval.resolve(aid, True, "alice", "user")
    row = _approval_row(aid)
    assert row["status"] == "pending" and row["decided"] is None
    assert _member_row("team", "bob") is None
    assert [a for a in _audits("知识库成员加入")
            if a["detail"] == "bob:viewer;via=apply"] == []
    monkeypatch.setattr(kb_members, "activate", real_activate)
    assert approval.resolve(aid, True, "alice", "user") == "ok"
    assert _member_row("team", "bob")["status"] == "active"


# ---------------------------------------------------------------- AC12 owner 转让

def test_ac12_transfer_owner_approved_swaps_roles(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _indexed_library("team")
    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    _as("alice", "user")
    out = _call("kb_transfer_owner", "team", "bob")
    assert isinstance(out, str) and str(config.KB_HOME) not in out
    rows = [r for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer"]
    assert len(rows) == 1
    row = _approval_row(rows[0]["aid"])
    assert row["status"] == "pending" and row["resume_state"] == "direct"
    assert row["user_id"] == "alice" and row["session_id"] == ""
    assert json.loads(row["args"]) == {"kb": "team", "from": "alice",
                                       "to": "bob"}
    recs = _audits("知识库负责人转让发起")
    assert recs and recs[0]["target"] == "team"
    assert recs[0]["detail"] == "alice->bob" and recs[0]["actor"] == "alice"

    r = bob.post("/api/approve",
                 json={"approval_id": rows[0]["aid"], "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "alice")["role"] == "editor"
    assert _member_row("team", "bob")["role"] == "owner"
    owners = [m for m in _member_rows("team")
              if m["role"] == "owner" and m["status"] == "active"]
    assert len(owners) == 1 and owners[0]["username"] == "bob"
    done = _audits("知识库负责人转让完成")
    assert any(a["detail"] == "alice->bob" for a in done)

    _ensure_user("carol")
    _as("bob", "user")
    _call("kb_invite_member", "team", "carol", "viewer")
    assert len([r for r in approval.list_recent(limit=50)
                if r["tool"] == "kb_invite"]) == 1
    _ensure_user("dave")
    _as("alice", "user")
    assert _call("kb_invite_member", "team", "dave") == MEMBER_DENY
    # 旧 owner 降为 editor 后仍可维护文档
    r = alice.post("/api/admin/kb/team/rebuild")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_ac12_transfer_owner_rejected_keeps_roles(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    bob = _client(client_factory, "bob", "user")
    _as("alice", "user")
    _call("kb_transfer_owner", "team", "bob")
    aid = [r["aid"] for r in approval.list_recent(limit=50)
           if r["tool"] == "kb_owner_transfer"][0]
    r = bob.post("/api/approve", json={"approval_id": aid, "approve": False})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "alice")["role"] == "owner"
    assert _member_row("team", "bob")["role"] == "editor"
    row = _approval_row(aid)
    assert row["status"] == "rejected" and row["decided_by"] == "bob"
    recs = _audits("知识库负责人转让驳回")
    assert recs and recs[0]["detail"] == "alice->bob"
    # 允许路径成对：重新发起后可批准
    _as("alice", "user")
    _call("kb_transfer_owner", "team", "bob")
    aid2 = [r["aid"] for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer"
            and r["status"] == "pending"][0]
    r2 = bob.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r2.status_code == 200 and r2.json() == {"ok": True}
    assert _member_row("team", "bob")["role"] == "owner"


def test_ac12_transfer_owner_requires_owner_and_member_target():
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _ensure_user("dave")
    _as("bob", "user")
    assert _call("kb_transfer_owner", "team", "carol") == MEMBER_DENY
    _as("dave", "user")
    assert _call("kb_transfer_owner", "team", "bob") == MEMBER_DENY
    _as("alice", "user")
    assert _call("kb_transfer_owner", "team", "dave") == (
        "目标用户须为知识库现有成员")
    _as("alice", "user")
    assert _call("kb_transfer_owner", "team", "alice") == (
        "目标用户须为知识库现有成员")
    assert [r for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer"] == []
    _as("alice", "user")
    _call("kb_transfer_owner", "team", "bob")
    _as("alice", "user")
    assert _call("kb_transfer_owner", "team", "carol") == (
        "已有待确认的负责人转让")
    rows = [r for r in approval.list_recent(limit=50)
            if r["tool"] == "kb_owner_transfer"]
    assert len(rows) == 1
    assert json.loads(rows[0]["args"]) == {"kb": "team", "from": "alice",
                                           "to": "bob"}


# ---------------------------------------------------------------- AC13 授权判定

def test_ac13_member_grants_undeclared_library(client_factory):
    _indexed_library("secret")
    _seed_member("secret", "bob", "viewer")
    assert kb_access.kb_allowed("secret", "user", "", None, username="bob") is True
    assert kb_access.kb_allowed("secret", "user", "", None, username="carol") is False
    bob = _client(client_factory, "bob", "user")
    carol = _client(client_factory, "carol", "user")
    assert [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]] == ["secret"]
    assert bob.get("/api/kb/source?kb=secret&doc=制度.md&kind=full").status_code == 200
    assert carol.get("/api/kb/mine").json() == {"libraries": [], "count": 0}
    assert carol.get("/api/kb/source?kb=secret&doc=制度.md&kind=full").status_code == 404


def test_ac13_removed_overrides_pack_rbac(client_factory):
    _indexed_library("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [user]\n")
    _seed_member("hr", "bob", "viewer", status="removed")
    pack = next(p for p in packs.list_packs() if p.get("name") == "kb-demo")
    assert kb_access.kb_allowed("hr", "user", "", packs_list=[pack],
                                username="bob") is False
    assert kb_access.kb_allowed("hr", "user", "") is True
    bob = _client(client_factory, "bob", "user")
    carol = _client(client_factory, "carol", "user")
    assert "hr" not in [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]]
    assert bob.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 404
    assert "hr" in [x["name"] for x in carol.get("/api/kb/mine").json()["libraries"]]
    assert carol.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 200


def test_ac13_no_member_row_falls_back_to_pack_rbac():
    _indexed_library("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    pack = next(p for p in packs.list_packs() if p.get("name") == "kb-demo")
    assert kb_access.kb_allowed("hr", "approver", "", [pack], username="u") is True
    assert kb_access.kb_allowed("hr", "user", "", [pack], username="u") is False
    assert kb_access.kb_allowed("hr", "approver", "") is True
    assert kb_access.kb_allowed("hr", "user", "", packs_list=[pack]) is False
    assert kb_access.kb_allowed("hr", "approver", "", username="") is True
    assert kb_access.kb_allowed("hr", "approver", "", username=None) is True
    assert kb_access.kb_allowed("hr", None) is True
    assert kb_access.kb_allowed("undeclared", None) is False
    assert kb_access.kb_allowed("undeclared", None, username="bob") is False


def test_ac13_membership_lookup_error_fails_closed(monkeypatch):
    from server import kb_members
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")

    def _boom(*args, **kwargs):
        raise RuntimeError(f"state db broken {config.KB_HOME}/state.db")

    monkeypatch.setattr(kb_members, "membership_state", _boom)
    assert kb_access.kb_allowed("hr", "approver", "", username="bob") is False
    assert kb_access.kb_allowed("hr", "approver", "", username="bob") is False


def test_ac13_mine_and_source_use_membership(client_factory):
    _indexed_library("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [user]\n")
    _seed_member("hr", "bob", "viewer", status="active")
    _seed_member("hr", "dave", "viewer", status="removed")
    bob = _client(client_factory, "bob", "user")
    dave = _client(client_factory, "dave", "user")
    erin = _client(client_factory, "erin", "user")
    appr = _client(client_factory, "appr", "approver")

    assert [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]] == ["hr"]
    assert bob.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 200
    assert dave.get("/api/kb/mine").json()["count"] == 0
    assert dave.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 404
    # 无成员行 → 回退包 RBAC（user 放行）
    assert [x["name"] for x in erin.get("/api/kb/mine").json()["libraries"]] == ["hr"]
    assert erin.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 200

    # 包改为仅 approver：无成员行 user 被拒；active 成员仍放行；approver 回退放行
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    assert erin.get("/api/kb/mine").json()["count"] == 0
    assert erin.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 404
    assert [x["name"] for x in appr.get("/api/kb/mine").json()["libraries"]] == ["hr"]
    assert appr.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 200
    assert [x["name"] for x in bob.get("/api/kb/mine").json()["libraries"]] == ["hr"]
    assert bob.get("/api/kb/source?kb=hr&doc=制度.md&kind=full").status_code == 200


# ---------------------------------------------------------------- AC14 越权读

def test_ac14_source_denied_indistinguishable_from_missing(client_factory,
                                                          monkeypatch):
    _indexed_library("secret")
    bob = _client(client_factory, "bob", "user")
    for kind in ("full", "raw", "line"):
        r1 = bob.get(f"/api/kb/source?kb=secret&doc=制度.md&kind={kind}")
        r2 = bob.get(f"/api/kb/source?kb=no-such&doc=制度.md&kind={kind}")
        assert r1.status_code == 404 and r2.status_code == 404
        assert r1.content == r2.content
        assert r1.json() == {"error": "知识库不存在"}
    anon = client_factory()
    r = anon.get("/api/kb/source?kb=secret&doc=制度.md&kind=full")
    # 未认证 /api/* 由认证中间件统一拦截（server/main.py），既有响应体为 unauthorized
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}

    def _explode():
        raise AssertionError("file branch must not be reached on denial")

    orig_kb_home = kb_access._kb_home
    monkeypatch.setattr(kb_access, "_kb_home", _explode)
    r3 = bob.get("/api/kb/source?kb=secret&doc=制度.md&kind=raw")
    assert r3.status_code == 404 and r3.json() == {"error": "知识库不存在"}
    # 允许路径成对：active 成员可读
    _seed_member("secret", "bob", "viewer")
    monkeypatch.setattr(kb_access, "_kb_home", orig_kb_home)
    r4 = bob.get("/api/kb/source?kb=secret&doc=制度.md&kind=full")
    assert r4.status_code == 200


def test_ac14_mine_hides_unauthorized_and_missing(client_factory):
    _indexed_library("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    _indexed_library("orphan")
    _seed_member("orphan", "bob", "viewer")
    user = _client(client_factory, "carol", "user")
    appr = _client(client_factory, "appr", "approver")
    bob = _client(client_factory, "bob", "user")
    data = user.get("/api/kb/mine").json()
    assert data == {"libraries": [], "count": 0}
    assert str(config.KB_HOME) not in json.dumps(data, ensure_ascii=False)
    data2 = appr.get("/api/kb/mine").json()
    assert [x["name"] for x in data2["libraries"]] == ["hr"]
    assert data2["count"] == 1
    data3 = bob.get("/api/kb/mine").json()
    assert [x["name"] for x in data3["libraries"]] == ["orphan"]
    assert data3["count"] == 1


def test_ac14_list_libraries_hides_unauthorized():
    _indexed_library("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    _indexed_library("orphan")
    _seed_member("orphan", "bob", "viewer")
    _as("bob", "user")
    out = _call("kb_list_libraries")
    lines = out.splitlines()
    assert len(lines) == 1
    assert lines[0] == "orphan（文档数 1）— 知识库「orphan」"
    assert str(config.KB_HOME) not in out
    _as("carol", "user")
    assert _call("kb_list_libraries") == "当前没有可见的知识库"
    _as("appr", "approver")
    out2 = _call("kb_list_libraries")
    assert "hr（文档数 1）— kb-demo 知识库" in out2
    assert "orphan" not in out2
    assert "no-such" not in out2


def _snapshot():
    dirs = (sorted(p.name for p in config.KB_HOME.iterdir())
            if config.KB_HOME.exists() else [])
    conn = _connect()
    try:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        appr = (conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
                if "approvals" in tables else 0)
        mem = (conn.execute("SELECT COUNT(*) FROM kb_members").fetchone()[0]
               if "kb_members" in tables else 0)
    finally:
        conn.close()
    return (dirs, appr, mem)


def _files_under(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(str(p.relative_to(root)) for p in root.rglob("*")
                  if p.is_file())


# ---------------------------------------------------------------- AC15 维护守卫

def test_ac15_editor_owner_can_maintain_docs(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    clients = [("alice", _client(client_factory, "alice", "user")),
               ("bob", _client(client_factory, "bob", "user"))]
    for actor, c in clients:
        doc = f"doc_{actor}.md"
        fname = f"bulk_{actor}.md"
        r = c.post(f"/api/admin/kb/team/docs?doc={doc}", content=DOC.encode(),
                   headers={"Content-Type": "application/octet-stream"})
        assert r.status_code == 200 and r.json()["ok"] is True
        assert (config.KB_HOME / "team" / doc).is_file()

        r = c.post("/api/admin/kb/team/rebuild")
        assert r.status_code == 200 and r.json()["ok"] is True

        r = c.post("/api/admin/kb/team/import?overwrite=0",
                   content=_zip_bytes({fname: DOC}))
        assert r.status_code == 200 and r.json()["ok"] is True
        assert (config.KB_HOME / "team" / fname).is_file()

        r = c.delete(f"/api/admin/kb/team/docs/{doc}")
        assert r.status_code == 200 and r.json()["ok"] is True
        assert not (config.KB_HOME / "team" / doc).exists()

    for action in ("知识库文档上传", "知识库文档删除", "重建知识库索引",
                   "知识库批量导入"):
        actors = {a["actor"] for a in _audits(action)}
        assert {"alice", "bob"} <= actors, f"{action} actors={actors}"


def test_ac15_viewer_and_outsider_forbidden(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "carol", "viewer")
    _seed_member("team", "bob", "editor")
    _indexed_library("team")
    before_files = _files_under(config.KB_HOME)
    carol = _client(client_factory, "carol", "user")
    dave = _client(client_factory, "dave", "user")
    erin = _client(client_factory, "erin", "user")
    appr = _client(client_factory, "appr", "approver")
    for c in (carol, dave, erin, appr):
        r = c.post("/api/admin/kb/team/docs?doc=x.md", content=DOC.encode(),
                   headers={"Content-Type": "application/octet-stream"})
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
        r = c.delete("/api/admin/kb/team/docs/制度.md")
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
        r = c.post("/api/admin/kb/team/rebuild")
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
        r = c.post("/api/admin/kb/team/import",
                   content=_zip_bytes({"x.md": DOC}))
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
        r = c.post("/api/admin/kb/ghost/rebuild")
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
    assert _files_under(config.KB_HOME) == before_files
    assert not (config.KB_HOME / "ghost").exists()
    for action in ("知识库文档上传", "知识库文档删除", "重建知识库索引",
                   "知识库批量导入"):
        assert _audits(action) == []
    assert _member_row("team", "carol")["role"] == "viewer"
    # 允许路径成对
    bob = _client(client_factory, "bob", "user")
    r = bob.post("/api/admin/kb/team/docs?doc=ok.md", content=DOC.encode(),
                 headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_ac15_rebuild_import_guarded(client_factory, monkeypatch):
    from server import kb_admin as kba
    _seed_library("team", "alice")
    _seed_member("team", "carol", "viewer")
    carol = _client(client_factory, "carol", "user")
    dave = _client(client_factory, "dave", "user")
    real_rebuild = kba.rebuild_library
    real_import = kba.import_zip
    real_upload = kba.save_document
    real_delete = kba.delete_document

    def _no_rebuild(*a, **k):
        raise AssertionError("rebuild must not run for denied caller")

    def _no_import(*a, **k):
        raise AssertionError("import must not run for denied caller")

    monkeypatch.setattr(kba, "rebuild_library", _no_rebuild)
    monkeypatch.setattr(kba, "import_zip", _no_import)
    monkeypatch.setattr(kba, "save_document", _no_rebuild)
    monkeypatch.setattr(kba, "delete_document", _no_rebuild)
    for c in (carol, dave):
        assert c.post("/api/admin/kb/team/rebuild").status_code == 403
        r = c.post("/api/admin/kb/team/import", content=b"not-a-zip")
        assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
        r = c.post("/api/admin/kb/team/docs?doc=x.md", content=b"x")
        assert r.status_code == 403
        r = c.delete("/api/admin/kb/team/docs/制度.md")
        assert r.status_code == 403

    monkeypatch.setattr(kba, "rebuild_library", real_rebuild)
    monkeypatch.setattr(kba, "import_zip", real_import)
    monkeypatch.setattr(kba, "save_document", real_upload)
    monkeypatch.setattr(kba, "delete_document", real_delete)
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    anon = client_factory()
    for resp in (
        anon.post("/api/admin/kb/team/rebuild"),
        anon.post("/api/admin/kb/team/import", content=b"x"),
        anon.post("/api/admin/kb/team/docs?doc=x.md", content=b"x"),
        anon.delete("/api/admin/kb/team/docs/x.md"),
    ):
        assert resp.status_code == 400
        assert resp.json() == {"error": "开放模式无用户体系，管理端点不可用"}

    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    unauth = client_factory()
    for resp in (
        unauth.post("/api/admin/kb/team/rebuild"),
        unauth.post("/api/admin/kb/team/import", content=b"x"),
        unauth.post("/api/admin/kb/team/docs?doc=x.md", content=b"x"),
        unauth.delete("/api/admin/kb/team/docs/x.md"),
    ):
        assert resp.status_code == 401
        assert resp.json() == {"error": "unauthorized"}

    admin = _client(client_factory, "root", "admin")
    r = admin.post("/api/admin/kb/team/rebuild")
    assert r.status_code == 200 and r.json()["ok"] is True
    r = admin.post("/api/admin/kb/team/import",
                   content=_zip_bytes({"imp.md": DOC}))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert (config.KB_HOME / "team" / "imp.md").is_file()


def test_ac15_admin_only_endpoints_unchanged(client_factory):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _indexed_library("team")
    _write_pack("kb-demo", "knowledge_bases: [team]\nallowed_roles: [admin]\n")
    body = {"knowledge_bases": ["team"], "allowed_roles": ["admin"],
            "allowed_departments": ["hr"]}
    for username in ("alice", "bob", "carol"):
        c = _client(client_factory, username, "user")
        for resp in (
            c.get("/api/admin/kb"),
            c.get("/api/admin/kb/team/search?q=考勤"),
            c.get("/api/admin/kb/team/chunks"),
            c.put("/api/admin/packs/kb-demo/scope", json=body),
            c.post("/api/admin/kb", json={"name": "newlib"}),
        ):
            assert resp.status_code == 403
            assert resp.json() == {"error": "需要管理员角色"}
    admin = _client(client_factory, "root", "admin")
    assert admin.get("/api/admin/kb").status_code == 200
    assert admin.get("/api/admin/kb/team/search?q=考勤").status_code == 200
    assert admin.get("/api/admin/kb/team/chunks?doc=制度.md").status_code == 200
    r = admin.put("/api/admin/packs/kb-demo/scope", json=body)
    assert r.status_code == 200 and r.json()["ok"] is True
    r = admin.post("/api/admin/kb", json={"name": "newlib"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert _member_row("newlib", "root")["role"] == "owner"


# ---------------------------------------------------------------- AC16 对话流工具

TOOL_NAMES = [
    "kb_list_libraries", "kb_create_library", "kb_apply_join",
    "kb_invite_member", "kb_list_members", "kb_remove_member",
    "kb_transfer_owner", "kb_list_my_approvals", "kb_decide_request",
]

TOOL_ARGS = {
    "kb_list_libraries": {},
    "kb_create_library": {"name": "team"},
    "kb_apply_join": {"name": "team"},
    "kb_invite_member": {"name": "team", "username": "bob"},
    "kb_list_members": {"name": "team"},
    "kb_remove_member": {"name": "team", "username": "bob"},
    "kb_transfer_owner": {"name": "team", "username": "bob"},
    "kb_list_my_approvals": {},
    "kb_decide_request": {"approval_id": "aid", "approve": True},
}


def test_ac16_tools_registered_and_forbidden_in_orchestration():
    from langchain_core.tools import StructuredTool
    from server import tools_admin
    from server.orchestration import constants, tools as orch_tools

    builtin_names = {getattr(fn, "__name__", "") for fn in tools_admin.BUILTIN_TOOLS}
    assert set(TOOL_NAMES) <= builtin_names
    lc_names = {t.name for t in tools_admin.builtin_langchain_tools()}
    assert set(TOOL_NAMES) <= lc_names
    assert set(TOOL_NAMES) <= set(constants.FORBIDDEN_TOOL_NAMES)
    identity = usage.Identity(username="alice", role="user", department="",
                              auth_source="test")
    for name in TOOL_NAMES:
        fn = _tool(name)
        st = StructuredTool.from_function(func=fn, name=name, description=name)
        guarded = orch_tools.execution_guard(st, identity)
        out = guarded.invoke(TOOL_ARGS[name])
        assert out == (
            f"拒绝执行：工具「{name}」不在编排安全清单内（编排不得绕过审批门）")


def test_ac16_tools_refuse_without_identity():
    before = _snapshot()
    for identity in (
        None,
        usage.Identity(username="", role="user", department="",
                       auth_source="test"),
    ):
        usage.current_identity.set(identity)
        for name in TOOL_NAMES:
            out = _call(name, **TOOL_ARGS[name])
            assert out == SHARED_LOGIN, f"{name} returned {out!r}"
    assert _snapshot() == before


def test_ac16_tool_decide_matches_route_semantics(client_factory, monkeypatch):
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _ensure_user("carol")
    _ensure_user("dave")
    _ensure_user("erin")
    _ensure_user("frank")
    _ensure_user("root", "admin")
    wakes: list[int] = []
    monkeypatch.setattr(approval_worker, "wake", lambda: wakes.append(1))
    alice = _client(client_factory, "alice", "user")
    dave = _client(client_factory, "dave", "user")

    # ok via tool → route sees not_found_or_decided
    aid1 = _submit_join("carol", "team")
    _as("alice", "user")
    assert _call("kb_decide_request", aid1, True) == "审批已通过"
    assert _member_row("team", "carol")["status"] == "active"
    assert any(a["target"] == aid1 for a in _audits("审批通过"))
    assert len(wakes) == 1
    r = alice.post("/api/approve", json={"approval_id": aid1, "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    _as("alice", "user")
    assert _call("kb_decide_request", aid1, True) == "审批不存在或已处理"

    # forbidden via tool → route reject works
    aid2 = _submit_invite("alice", "dave", "team", "viewer")
    _as("alice", "user")
    assert _call("kb_decide_request", aid2, True) == "无权处理该审批"
    assert _approval_row(aid2)["status"] == "pending"
    r = dave.post("/api/approve", json={"approval_id": aid2, "approve": False})
    assert r.status_code == 200 and r.json() == {"ok": True}
    _as("dave", "user")
    assert _call("kb_decide_request", aid2, False) == "审批不存在或已处理"

    # reject via tool
    aid3 = _submit_join("erin", "team")
    before_wakes = len(wakes)
    _as("alice", "user")
    assert _call("kb_decide_request", aid3, False) == "审批已驳回"
    assert _member_row("team", "erin") is None
    assert any(a["target"] == aid3 for a in _audits("审批驳回"))
    assert len(wakes) == before_wakes

    # not_applicable via tool
    _insert_approval("na1", "kb_invite",
                     {"kb": "team", "username": "frank", "role": "viewer",
                      "invited_by": "alice"}, user_id="alice",
                     resume_state="direct")
    _seed_member("team", "frank", "viewer")
    _as("frank", "user")
    assert _call("kb_decide_request", "na1", True) == "该审批事项已失效，未生效"
    row = _approval_row("na1")
    assert row["status"] == "rejected" and row["decided_by"] == "system"

    # admin policy via tool
    aid4 = _submit_join("dave", "team")
    _as("root", "admin")
    assert _call("kb_decide_request", aid4, True) == "审批已通过"
    assert _member_row("team", "dave")["status"] == "active"

    # not_found
    _as("alice", "user")
    assert _call("kb_decide_request", "does-not-exist", True) == "审批不存在或已处理"


# ---------------------------------------------------------------- AC17 审计与路由

def test_ac17_approvals_list_visible_to_decider(client_factory):
    from server import kb_collab
    _seed_library("team", "alice")
    _seed_member("team", "bob", "editor")
    _seed_member("team", "carol", "viewer")
    _seed_library("other", "zoe")
    try:
        kb_collab.KB_MAX_PENDING_PER_LIBRARY
    except AttributeError:
        pass
    now = time.time()
    ttl = config.APPROVAL_TTL
    _insert_approval("j1", "kb_join_request",
                     {"kb": "team", "username": "dave", "role": "viewer"},
                     user_id="dave", created=now - 500, resume_state="direct")
    _insert_approval("j2", "kb_join_request",
                     {"kb": "team", "username": "erin", "role": "viewer"},
                     user_id="erin", created=now - 400, resume_state="direct")
    _insert_approval("inv_frank", "kb_invite",
                     {"kb": "team", "username": "frank", "role": "viewer",
                      "invited_by": "alice"}, user_id="alice",
                     created=now - 300, resume_state="direct")
    _insert_approval("tr_bob", "kb_owner_transfer",
                     {"kb": "team", "from": "alice", "to": "bob"},
                     user_id="alice", created=now - 200, resume_state="direct")
    _insert_approval("selfjoin", "kb_join_request",
                     {"kb": "team", "username": "alice", "role": "viewer"},
                     user_id="alice", created=now - 100, resume_state="direct")
    _insert_approval("dup1", "kb_join_request",
                     {"kb": "team", "username": "bob", "role": "viewer"},
                     user_id="alice", created=now - 50, resume_state="direct")
    _insert_approval("inv_exp", "kb_invite",
                     {"kb": "team", "username": "frank", "role": "viewer",
                      "invited_by": "alice"}, user_id="alice",
                     created=now - ttl - 50, resume_state="direct")
    _insert_approval("j_other", "kb_join_request",
                     {"kb": "other", "username": "dave", "role": "viewer"},
                     user_id="dave", created=now - 250, resume_state="direct")
    _insert_approval("j_dave_exp", "kb_join_request",
                     {"kb": "team", "username": "dave", "role": "viewer"},
                     user_id="dave", created=now - ttl - 200,
                     resume_state="direct")
    _insert_approval("self_root", "kb_join_request",
                     {"kb": "team", "username": "root", "role": "viewer"},
                     user_id="root", created=now - 30, resume_state="direct")

    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    frank = _client(client_factory, "frank", "user")
    dave = _client(client_factory, "dave", "user")
    erin = _client(client_factory, "erin", "user")
    root = _client(client_factory, "root", "admin")
    appr = _client(client_factory, "appr", "approver")

    data = alice.get("/api/approvals").json()["approvals"]
    assert [r["aid"] for r in data] == [
        "self_root", "dup1", "selfjoin", "tr_bob", "inv_frank", "j2", "j1",
        "inv_exp"]
    for row in data:
        assert set(row.keys()) == TWELVE_COLS
    assert [r["aid"] for r in bob.get("/api/approvals").json()["approvals"]] == [
        "tr_bob"]
    assert [r["aid"] for r in frank.get("/api/approvals").json()["approvals"]] == [
        "inv_frank"]
    assert [r["aid"] for r in dave.get("/api/approvals").json()["approvals"]] == [
        "j_other", "j1", "j_dave_exp"]
    assert [r["aid"] for r in erin.get("/api/approvals").json()["approvals"]] == [
        "j2"]
    all_recent = [r["aid"] for r in approval.list_recent(limit=50, user_id="")]
    assert [r["aid"] for r in root.get("/api/approvals").json()["approvals"]] == all_recent
    assert [r["aid"] for r in appr.get("/api/approvals").json()["approvals"]] == all_recent

    # limit 截断 + clamp（0/-1 → 50）
    for i in range(60):
        _insert_approval(f"bulk{i}", "kb_join_request",
                         {"kb": "team", "username": f"bulk{i}",
                          "role": "viewer"}, user_id=f"bulk{i}",
                         created=now - 1000 - i, resume_state="direct")
    assert [r["aid"] for r in alice.get("/api/approvals?limit=1").json()["approvals"]] == [
        "self_root"]
    assert len(alice.get("/api/approvals?limit=0").json()["approvals"]) == 50
    assert len(alice.get("/api/approvals?limit=-1").json()["approvals"]) == 50
    assert len(alice.get("/api/approvals?limit=500").json()["approvals"]) == 68

    decidable = kb_collab.list_decidable_for("alice", 50)
    dec_aids = [r["aid"] for r in decidable]
    assert len(dec_aids) == 50
    dec_all = kb_collab.list_decidable_for("alice", 200)
    assert len(dec_all) == 64
    dec_aids = [r["aid"] for r in dec_all]
    assert "dup1" in dec_aids and "self_root" in dec_aids
    assert "selfjoin" not in dec_aids
    assert "inv_frank" not in dec_aids and "tr_bob" not in dec_aids
    assert "inv_exp" not in dec_aids and "j_dave_exp" not in dec_aids
    assert "j_other" not in dec_aids
    for row in dec_all:
        assert set(row.keys()) == TWELVE_COLS

    def _aids(rows):
        return [r["aid"] for r in rows]

    rows = kb_collab.list_my_pending("frank", "user", 50)
    assert _aids(rows) == ["inv_frank"]
    assert _aids(kb_collab.list_my_pending("bob", "user", 50)) == ["tr_bob"]
    rows = kb_collab.list_my_pending("dave", "user", 50)
    assert _aids(rows) == ["j_other", "j1"]
    rows = kb_collab.list_my_pending("alice", "user", 0)
    assert len(rows) == 50
    assert len(kb_collab.list_my_pending("alice", "user", -3)) == 50
    rows = kb_collab.list_my_pending("alice", "user", 500)
    assert len(rows) == 67
    created = [r["created"] for r in rows]
    assert created == sorted(created, reverse=True)
    assert _aids(rows)[:3] == ["self_root", "dup1", "selfjoin"]
    for row in rows:
        assert set(row.keys()) == TWELVE_COLS

    root_rows = kb_collab.list_my_pending("root", "admin", 500)
    root_aids = _aids(root_rows)
    assert len(root_rows) == 66
    assert "self_root" in root_aids
    assert {"j1", "j2", "dup1", "j_other", "bulk0", "bulk59"} <= set(root_aids)
    assert "inv_frank" not in root_aids and "tr_bob" not in root_aids
    assert "inv_exp" not in root_aids and "j_dave_exp" not in root_aids
    rc = [r["created"] for r in root_rows]
    assert rc == sorted(rc, reverse=True)
    appr_rows = kb_collab.list_my_pending("appr", "approver", 500)
    appr_aids = _aids(appr_rows)
    assert len(appr_rows) == 66
    assert {"self_root", "j1", "j2", "dup1", "j_other", "bulk0"} <= set(appr_aids)
    assert len(kb_collab.list_my_pending("appr", "approver", 50)) == 50


def test_ac17_approve_route_kb_status_codes(client_factory):
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    _ensure_user("dave")
    alice = _client(client_factory, "alice", "user")
    carol = _client(client_factory, "carol", "user")
    dave = _client(client_factory, "dave", "user")

    aid_ok = _submit_join("bob", "team")
    r = alice.post("/api/approve", json={"approval_id": aid_ok, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}

    aid_f = _submit_join("carol", "team")
    r = carol.post("/api/approve", json={"approval_id": aid_f, "approve": True})
    assert r.status_code == 403
    assert r.json() == {"ok": False, "error": "forbidden"}

    _insert_approval("na", "kb_invite",
                     {"kb": "team", "username": "dave", "role": "viewer",
                      "invited_by": "alice"}, user_id="alice",
                     resume_state="direct")
    _seed_member("team", "dave", "viewer")
    r = dave.post("/api/approve", json={"approval_id": "na", "approve": True})
    assert r.status_code == 409
    assert r.json() == {"ok": False, "error": "not_applicable"}

    r = alice.post("/api/approve", json={"approval_id": "nope", "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}
    r = alice.post("/api/approve", json={"approval_id": aid_ok, "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}


def test_ac17_retry_not_retryable_for_kb(client_factory):
    admin = _client(client_factory, "root", "admin")
    _insert_approval("p1", "kb_join_request",
                     {"kb": "team", "username": "bob", "role": "viewer"},
                     user_id="bob", resume_state="direct")
    _insert_approval("a1", "kb_invite",
                     {"kb": "team", "username": "bob", "role": "viewer",
                      "invited_by": "alice"}, user_id="alice", status="approved",
                     resume_state="direct")
    _insert_approval("e1", "kb_owner_transfer",
                     {"kb": "team", "from": "alice", "to": "bob"},
                     user_id="alice", status="expired", resume_state="direct")
    for aid, status in (("p1", "pending"), ("a1", "approved"), ("e1", "expired")):
        r = admin.post(f"/api/approvals/{aid}/retry")
        assert r.status_code == 404
        assert r.json() == {"ok": False, "error": "not_retryable"}
        assert _approval_row(aid)["status"] == status


def test_ac17_audit_actions_recorded(client_factory):
    _seed_library("auditlib", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    _ensure_user("dave")
    _ensure_user("erin")
    _ensure_user("zoe")
    alice = _client(client_factory, "alice", "user")
    bob = _client(client_factory, "bob", "user")
    dave = _client(client_factory, "dave", "user")
    erin = _client(client_factory, "erin", "user")

    aid = _submit_join("bob", "auditlib", "viewer")
    r = alice.post("/api/approve", json={"approval_id": aid, "approve": True})
    assert r.json() == {"ok": True}
    cid = _submit_join("carol", "auditlib")
    r = alice.post("/api/approve", json={"approval_id": cid, "approve": False})
    assert r.json() == {"ok": True}
    did = _submit_invite("alice", "dave", "auditlib", "editor")
    r = dave.post("/api/approve", json={"approval_id": did, "approve": False})
    assert r.json() == {"ok": True}
    eid = _submit_invite("alice", "erin", "auditlib", "viewer")
    r = erin.post("/api/approve", json={"approval_id": eid, "approve": True})
    assert r.json() == {"ok": True}
    _as("alice", "user")
    _call("kb_transfer_owner", "auditlib", "bob")
    tr1 = [x["aid"] for x in approval.list_recent(limit=50)
           if x["tool"] == "kb_owner_transfer" and x["status"] == "pending"][0]
    r = bob.post("/api/approve", json={"approval_id": tr1, "approve": True})
    assert r.json() == {"ok": True}
    _as("bob", "user")
    _call("kb_transfer_owner", "auditlib", "erin")
    tr2 = [x["aid"] for x in approval.list_recent(limit=50)
           if x["tool"] == "kb_owner_transfer" and x["status"] == "pending"][0]
    r = erin.post("/api/approve", json={"approval_id": tr2, "approve": False})
    assert r.json() == {"ok": True}
    # dave 重新受邀并成为 active editor，再被移除时联动关闭待决转让
    _as("bob", "user")
    _call("kb_invite_member", "auditlib", "dave", "editor")
    inv_dave = [x["aid"] for x in approval.list_recent(limit=50)
                if x["tool"] == "kb_invite" and x["status"] == "pending"][0]
    r = dave.post("/api/approve",
                  json={"approval_id": inv_dave, "approve": True})
    assert r.json() == {"ok": True}
    _as("bob", "user")
    _call("kb_transfer_owner", "auditlib", "dave")
    _as("bob", "user")
    _call("kb_remove_member", "auditlib", "dave")

    _insert_approval("aud_exp", "kb_join_request",
                     {"kb": "auditlib", "username": "frank",
                      "role": "viewer"}, user_id="frank",
                     created=time.time() - config.APPROVAL_TTL - 50,
                     resume_state="direct")
    _as("bob", "user")
    assert _call("kb_decide_request", "aud_exp", True) == "审批不存在或已处理"
    _insert_approval("aud_na", "kb_invite",
                     {"kb": "auditlib", "username": "zoe", "role": "viewer",
                      "invited_by": "bob"}, user_id="bob",
                     resume_state="direct")
    _seed_member("auditlib", "zoe", "viewer")
    _as("zoe", "user")
    assert _call("kb_decide_request", "aud_na", True) == "该审批事项已失效，未生效"

    rows = audit.query(limit=1000)
    by_action: dict[str, list[dict]] = {}
    for row in rows:
        by_action.setdefault(row["action"], []).append(row)
        assert str(config.KB_HOME) not in (row["detail"] or "")
        assert str(config.KB_HOME) not in (row["target"] or "")
    required = {
        "新建知识库", "知识库申请提交", "知识库邀请发出", "知识库负责人转让发起",
        "知识库成员加入", "知识库申请驳回", "知识库邀请拒绝",
        "知识库负责人转让完成", "知识库负责人转让驳回", "知识库成员移除",
        "知识库审批失效", "审批通过", "审批驳回",
    }
    assert required <= set(by_action)

    def _details(action):
        return [a["detail"] for a in by_action[action]]

    assert "owner=alice" in _details("新建知识库")
    assert "bob:viewer" in _details("知识库申请提交")
    assert "dave:editor" in _details("知识库邀请发出")
    assert "alice->bob" in _details("知识库负责人转让发起")
    assert "bob->erin" in _details("知识库负责人转让发起")
    joins = _details("知识库成员加入")
    assert "bob:viewer;via=apply" in joins
    assert "erin:viewer;via=invite" in joins
    assert "carol:viewer" in _details("知识库申请驳回")
    assert "dave:editor" in _details("知识库邀请拒绝")
    assert "alice->bob" in _details("知识库负责人转让完成")
    assert "bob->erin" in _details("知识库负责人转让驳回")
    assert "dave" in _details("知识库成员移除")
    inval = _details("知识库审批失效")
    assert any(d.startswith("aid=") and d.endswith(";reason=member_removed")
               for d in inval)
    assert "aid=aud_exp;reason=expired" in inval
    assert "aid=aud_na;reason=not_applicable" in inval
    assert any(a["target"] == aid for a in by_action["审批通过"])
    assert any(a["target"] == cid for a in by_action["审批驳回"])


def test_ac17_audit_failure_does_not_block_decide(client_factory, monkeypatch):
    from server import kb_collab
    _seed_library("team", "alice")
    _ensure_user("bob")
    _ensure_user("carol")
    alice = _client(client_factory, "alice", "user")

    def _boom(*args, **kwargs):
        raise RuntimeError("audit sink down")

    monkeypatch.setattr(audit, "log", _boom)
    aid1 = _submit_join("bob", "team")
    assert kb_collab.decide_kb_approval(aid1, True, "alice", "user") == "ok"
    assert _member_row("team", "bob")["status"] == "active"
    aid2 = _submit_join("carol", "team")
    r = alice.post("/api/approve", json={"approval_id": aid2, "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _member_row("team", "carol")["status"] == "active"


# ---------------------------------------------------------------- AC18 错误脱敏

def test_ac18_errors_do_not_leak_absolute_paths(client_factory, monkeypatch):
    from server import kb_admin as kba
    from server import kb_members
    secret = str(config.KB_HOME / "secret_abs_dir" / "inner.txt")
    kh = str(config.KB_HOME)

    real_create = kba.create_library

    def _create_boom(*a, **k):
        raise OSError(f"disk full at {secret}")

    monkeypatch.setattr(kba, "create_library", _create_boom)
    _as("alice", "user")
    out = _call("kb_create_library", "team")
    assert out == "操作失败（OSError），请稍后重试"
    for bad in (kh, secret, "disk full", "Traceback"):
        assert bad not in out
    monkeypatch.setattr(kba, "create_library", real_create)
    _seed_library("team", "alice")

    real_get_member = kb_members.get_member

    def _member_boom(*a, **k):
        raise RuntimeError(f"boom {secret}")

    monkeypatch.setattr(kb_members, "get_member", _member_boom)
    _as("alice", "user")
    out = _call("kb_list_members", "team")
    assert out == "操作失败（RuntimeError），请稍后重试"
    for bad in (kh, secret, "boom", "Traceback"):
        assert bad not in out
    monkeypatch.setattr(kb_members, "get_member", real_get_member)

    real_state = kb_members.membership_state

    def _state_boom(*a, **k):
        raise RuntimeError(f"membership boom {secret}")

    monkeypatch.setattr(kb_members, "membership_state", _state_boom)
    assert kb_access.kb_allowed("team", "user", "", username="bob") is False
    _as("alice", "user")
    out = _call("kb_list_libraries")
    assert out == "当前没有可见的知识库"
    for bad in (kh, secret, "membership boom", "Traceback"):
        assert bad not in out
    monkeypatch.setattr(kb_members, "membership_state", real_state)

    _as("nobody", "user")
    out = _call("kb_remove_member", "team", "bob")
    assert out == MEMBER_DENY and kh not in out
    out = _call("kb_list_members", "ghost")
    assert out == MEMBER_DENY and kh not in out

    admin = _client(client_factory, "root", "admin")
    real_rebuild = kba.rebuild_library
    real_save = kba.save_document
    real_import = kba.import_zip

    def _rebuild_boom(*a, **k):
        raise OSError(f"rebuild boom {secret}")

    def _save_boom(*a, **k):
        raise OSError(f"save boom {secret}")

    def _import_boom(*a, **k):
        raise OSError(f"zip boom {secret}")

    monkeypatch.setattr(kba, "rebuild_library", _rebuild_boom)
    r = admin.post("/api/admin/kb/team/rebuild")
    assert r.status_code == 500
    assert r.json() == {"error": "重建索引失败（OSError），详见服务日志"}
    for bad in (kh, secret, "rebuild boom", "Traceback"):
        assert bad not in r.text

    monkeypatch.setattr(kba, "save_document", _save_boom)
    r = admin.post("/api/admin/kb/team/docs?doc=x.md", content=b"x",
                   headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 500
    assert r.json() == {"error": "文档保存失败，详见服务日志"}
    for bad in (kh, secret, "save boom", "Traceback"):
        assert bad not in r.text

    monkeypatch.setattr(kba, "import_zip", _import_boom)
    r = admin.post("/api/admin/kb/team/import",
                   content=_zip_bytes({"a.md": "x"}))
    assert r.status_code == 500
    assert r.json() == {"error": "ZIP 导入失败（OSError），详见服务日志"}
    for bad in (kh, secret, "zip boom", "Traceback"):
        assert bad not in r.text

    monkeypatch.setattr(kba, "rebuild_library", real_rebuild)
    monkeypatch.setattr(kba, "save_document", real_save)
    monkeypatch.setattr(kba, "import_zip", real_import)

    viewer = _client(client_factory, "carol", "user")
    _seed_member("team", "carol", "viewer")
    r = viewer.post("/api/admin/kb/ghost/rebuild")
    assert r.status_code == 403 and r.json() == MAINTAIN_FORBIDDEN
    for bad in (kh, secret, "Traceback"):
        assert bad not in r.text

    bob = _client(client_factory, "bob", "user")
    r = bob.get("/api/kb/source?kb=team&doc=制度.md&kind=full")
    assert r.status_code == 404 and r.json() == KB_NOT_FOUND
    for bad in (kh, secret, "Traceback"):
        assert bad not in r.text


# ---------------------------------------------------------------- 守护用例

def test_guard1_non_kb_approval_unchanged(client_factory):
    _insert_approval("plain1", "write_file", {"path": "x"}, user_id="bob")
    assert approval.resolve("plain1", True, "bob", "user") == "forbidden"
    assert _approval_row("plain1")["status"] == "pending"
    assert approval.resolve("plain1", True, "bob", "admin") == "forbidden"
    assert approval.resolve("plain1", True, "root", "user") == "forbidden"
    assert approval.resolve("plain1", True, "root", "approver") == "ok"
    row = _approval_row("plain1")
    assert row["status"] == "approved" and row["decided_by"] == "root"
    assert row["decided"] is not None and row["executed_at"] is None
    assert approval.resolve("plain1", True, "root", "admin") == "not_found"
    resumable = approval.list_resumable(limit=50)
    assert any(r["aid"] == "plain1" for r in resumable)

    _insert_approval("plain2", "write_file", {"path": "y"}, user_id="bob")
    admin = _client(client_factory, "root", "admin")
    appr = _client(client_factory, "appr", "approver")
    r = admin.post("/api/approve",
                   json={"approval_id": "plain2", "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _approval_row("plain2")["status"] == "approved"
    _insert_approval("plain3", "write_file", {"path": "z"}, user_id="bob")
    r = appr.post("/api/approve",
                  json={"approval_id": "plain3", "approve": True})
    assert r.status_code == 200 and r.json() == {"ok": True}
    _insert_approval("plain4", "write_file", {"path": "w"}, user_id="bob")
    user = _client(client_factory, "carol", "user")
    r = user.post("/api/approve",
                  json={"approval_id": "plain4", "approve": True})
    assert r.status_code == 403 and r.json() == {"ok": False, "error": "forbidden"}
    r = admin.post("/api/approve",
                   json={"approval_id": "nope", "approve": True})
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "not_found_or_decided"}


def test_guard2_kb_regression_suite():
    assert "doc_fingerprints" not in db.PG_TABLES
    assert "doc_fingerprints" not in migrate_db.STATE_TABLES
    assert db.translate_sql("SELECT 1 WHERE a = ?", postgres=True) == (
        "SELECT 1 WHERE a = %s")
    for name in ("test_kb_scope_v081.py", "test_kb_admin_v079.py",
                 "test_kb_citation.py", "test_sso_identity_consistency.py"):
        assert (Path(__file__).resolve().parent / name).is_file()


def test_guard3_table_count_and_migration():
    migrate_db._assert_table_coverage()
    assert set(db.PG_TABLES) == (
        set(migrate_db.STATE_TABLES) | set(migrate_db.USAGE_TABLES))
    assert set(migrate_db.TABLE_SOURCES) == set(db.PG_TABLES)
    assert len(db.PG_TABLES) == len(migrate_db.STATE_TABLES) + len(
        migrate_db.USAGE_TABLES)
