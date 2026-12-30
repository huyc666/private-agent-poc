"""PLAN 22.2 PG 分布式模型准入控制（ModelAdmission）验收测试。"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from server import config, db


def _ma():
    from server import model_admission
    return model_admission


@pytest.fixture()
def sqlite_env(tmp_path, monkeypatch):
    ma = _ma()
    monkeypatch.setattr(config, "STATE_DB", tmp_path / "state.db")
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", True)
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 32)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 8)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 32)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 2)
    monkeypatch.setattr(config, "MODEL_ADMISSION_WAIT_TIMEOUT", 30.0)
    monkeypatch.setattr(config, "MODEL_ADMISSION_LEASE_TTL", 60.0)
    monkeypatch.setattr(config, "MODEL_ADMISSION_HEARTBEAT_INTERVAL", 15.0)
    ma._reset_schema_cache()
    yield tmp_path
    ma._reset_schema_cache()


def _raw_rows(db_path: Path) -> list[tuple]:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute(
            "SELECT lease_id, kind, owner, expires_at FROM model_admission_slots"
        ).fetchall()
    finally:
        conn.close()


def test_ac1_config_schema_and_lock_key(sqlite_env):
    ma = _ma()
    assert config.MODEL_INTERACTIVE_LIMIT == 32
    assert config.MODEL_BACKGROUND_LIMIT == 8
    assert config.MODEL_TOTAL_INFLIGHT_LIMIT == 32
    assert config.MODEL_BACKGROUND_MIN_RESERVE == 2
    assert config.MODEL_ADMISSION_WAIT_TIMEOUT == 30.0
    assert config.MODEL_ADMISSION_LEASE_TTL == 60.0
    assert config.MODEL_ADMISSION_HEARTBEAT_INTERVAL == 15.0
    assert ma.PG_ADVISORY_LOCK_KEY == 670069
    assert "model_admission_slots" in db.PG_TABLES
    assert "CREATE TABLE IF NOT EXISTS model_admission_slots" in db.PG_DDL
    lid = ma.acquire_lease("interactive", "node-a:1", session_id="s1", run_id="r1")
    assert lid
    rows = _raw_rows(sqlite_env / "state.db")
    assert len(rows) == 1 and rows[0][1] == "interactive"
    counts = ma.active_counts()
    assert counts["interactive"] == 1 and counts["background"] == 0
    assert counts["total"] == 1


def test_ac2_atomic_quota_concurrent_owners(sqlite_env, monkeypatch):
    ma = _ma()
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 10)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 12)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 2)

    results: list[str | None] = []
    lock = threading.Lock()
    barrier = threading.Barrier(20)

    def worker(idx: int):
        barrier.wait(timeout=5)
        lid = ma.acquire_lease("interactive", f"node-{idx % 2}:w{idx}")
        with lock:
            results.append(lid)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    won = [r for r in results if r]
    assert len(won) == 10
    assert ma.active_counts()["total"] == 10

    with pytest.raises(ValueError) as exc_info:
        ma.acquire_lease("background_extra", "node-x:1")
    assert getattr(exc_info.value, "code", "") == "model_admission_invalid_kind"
    assert len(_raw_rows(sqlite_env / "state.db")) == 10


def test_ac3_background_reserve_and_anti_hog(sqlite_env):
    ma = _ma()
    inter_ids = [ma.acquire_lease("interactive", f"n1:i{i}") for i in range(30)]
    assert all(inter_ids) and len(set(inter_ids)) == 30
    assert ma.acquire_lease("interactive", "n1:i30") is None
    assert ma.acquire_lease("background", "n1:b1") is not None
    assert ma.acquire_lease("background", "n1:b2") is not None
    assert ma.acquire_lease("background", "n1:b3") is None
    assert ma.active_counts() == {
        "interactive": 30, "background": 2, "total": 32}

    # 后台突发最多占 8，此时交互仍有 24 路容量，总池恒不超 32
    conn = sqlite3.connect(str(sqlite_env / "state.db"))
    conn.execute("DELETE FROM model_admission_slots")
    conn.commit()
    conn.close()
    for i in range(8):
        assert ma.acquire_lease("background", f"n1:bb{i}") is not None
    assert ma.acquire_lease("background", "n1:bb8") is None
    inter_cap = [ma.acquire_lease("interactive", f"n1:ic{i}") for i in range(40)]
    assert sum(1 for x in inter_cap if x) == 24
    assert ma.active_counts()["total"] == 32
    kinds = {row[1] for row in _raw_rows(sqlite_env / "state.db")}
    assert kinds == {"interactive", "background"}


def test_ac4_bounded_wait_and_fail_closed(sqlite_env, monkeypatch):
    asyncio.run(_ac4_body(sqlite_env, monkeypatch))


async def _ac4_body(sqlite_env, monkeypatch):
    ma = _ma()
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 1)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 0)

    async with ma.acquire(kind="interactive", session_id="s", run_id="r") as g1:
        assert g1.acquired and g1.lease_id and not g1.lost
        with pytest.raises(ma.ModelAdmissionTimeout) as exc_info:
            async with ma.acquire(kind="interactive", timeout=0.15):
                pass
        err = exc_info.value
        assert err.code == "model_admission_timeout"
        assert err.retryable is True
        assert err.retry_after_seconds == 2
        assert len(_raw_rows(sqlite_env / "state.db")) == 1

        t0 = time.monotonic()
        with pytest.raises(ma.ModelAdmissionTimeout):
            async with ma.acquire(kind="interactive", timeout=0.0):
                pass
        assert time.monotonic() - t0 < 0.05

    assert ma.active_counts()["total"] == 0

    real_connect = db.connect
    calls = []

    class BrokenPG:
        def execute(self, sql, params=None):
            calls.append(sql)
            if "pg_advisory_xact_lock" in sql:
                raise db.DatabaseUnavailable("PostgreSQL 连接失败")
            raise AssertionError(f"锁失败后不应继续执行 SQL: {sql}")

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://example.invalid/db")
    monkeypatch.setattr(db, "connect", lambda name: BrokenPG())
    monkeypatch.setattr(db, "is_postgres", lambda c: isinstance(c, BrokenPG))
    ma._reset_schema_cache()
    with pytest.raises(ma.ModelAdmissionUnavailable) as exc_info:
        ma.acquire_lease("interactive", "n1:broken")
    assert exc_info.value.code == "model_admission_unavailable"
    assert exc_info.value.retryable is True
    assert any("pg_advisory_xact_lock" in s for s in calls)
    assert len(_raw_rows(sqlite_env / "state.db")) == 0


def test_ac5_lease_lifecycle_expiry_idempotent_release(sqlite_env, monkeypatch):
    asyncio.run(_ac5_body(sqlite_env, monkeypatch))


async def _ac5_body(sqlite_env, monkeypatch):
    ma = _ma()
    t0 = 1_000.0
    lid = ma.acquire_lease("background", "ownerA", now=t0)
    assert lid
    assert ma.renew_lease(lid, "ownerA", now=t0 + 25) is True
    assert ma.renew_lease(lid, "ownerA", now=t0 + 100) is False
    assert ma.active_counts(now=t0 + 100)["background"] == 0
    lid2 = ma.acquire_lease("background", "ownerB", now=t0 + 100)
    assert lid2 and lid2 != lid
    assert ma.release_lease(lid, "ownerA") is False
    assert ma.release_lease(lid2, "attacker") is False
    assert ma.active_counts(now=t0 + 100)["total"] == 1
    assert ma.release_lease(lid2, "ownerB") is True
    assert ma.release_lease(lid2, "ownerB") is False

    monkeypatch.setattr(config, "MODEL_ADMISSION_LEASE_TTL", 0.25)
    monkeypatch.setattr(config, "MODEL_ADMISSION_HEARTBEAT_INTERVAL", 0.05)
    async with ma.acquire(kind="background", session_id="s") as grant:
        conn = sqlite3.connect(str(sqlite_env / "state.db"))
        conn.execute("UPDATE model_admission_slots SET expires_at=?", (time.time() - 10,))
        conn.commit()
        conn.close()
        await asyncio.sleep(0.15)
        assert grant.lost is True
    assert ma.active_counts()["total"] == 0

    with pytest.raises(RuntimeError):
        async with ma.acquire(kind="interactive"):
            raise RuntimeError("boom")
    assert ma.active_counts()["total"] == 0

    entered = asyncio.Event()

    async def hold():
        async with ma.acquire(kind="interactive"):
            entered.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(hold())
    await asyncio.wait_for(entered.wait(), timeout=2)
    assert ma.active_counts()["total"] == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ma.active_counts()["total"] == 0


def test_ac6_isolation_from_business_slots_and_approvals(sqlite_env, monkeypatch):
    asyncio.run(_ac6_body(sqlite_env, monkeypatch))


async def _ac6_body(sqlite_env, monkeypatch):
    ma = _ma()
    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", False)
    async with ma.acquire(kind="interactive") as noop:
        assert noop.acquired is False
        assert noop.lease_id == ""
    assert not (sqlite_env / "state.db").exists() or not _raw_rows(sqlite_env / "state.db")

    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", True)
    ma.acquire_lease("interactive", "n1:warm")
    conn = sqlite3.connect(str(sqlite_env / "state.db"))
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS concurrency_slots (
            scope TEXT NOT NULL, slot INTEGER NOT NULL, owner TEXT NOT NULL,
            expires_at REAL NOT NULL, PRIMARY KEY (scope, slot));
        INSERT INTO concurrency_slots VALUES ('chat_global', 1, 'biz-owner', 9999999999);
        CREATE TABLE IF NOT EXISTS approvals (
            aid TEXT PRIMARY KEY, tool TEXT NOT NULL, status TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1);
        INSERT INTO approvals (aid, tool, status, generation)
            VALUES ('a1', 'delete_workspace_file', 'pending', 7);
        CREATE TABLE IF NOT EXISTS session_locks (
            session_id TEXT PRIMARY KEY, owner TEXT NOT NULL, ts REAL);
        INSERT INTO session_locks VALUES ('s1', 'u1', 12345);
    """)
    conn.commit()
    conn.close()

    secret_prompt = "敏感提示词正文 sk-secret-key-1234567890"
    lid = ma.acquire_lease("interactive", "n1:iso", session_id="s1", run_id="r9")
    assert lid
    for row in _raw_rows(sqlite_env / "state.db"):
        assert secret_prompt not in repr(row)
        assert "sk-" not in repr(row)

    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 1)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 0)
    try:
        async with ma.acquire(kind="interactive", timeout=0.01):
            raise AssertionError("不应拿到超额许可")
    except ma.ModelAdmissionTimeout as exc:
        assert secret_prompt not in str(exc) and "sk-" not in str(exc)

    conn = sqlite3.connect(str(sqlite_env / "state.db"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM concurrency_slots").fetchone()[0] == 1
        assert conn.execute("SELECT status, generation FROM approvals WHERE aid='a1'").fetchone() == ("pending", 7)
        assert conn.execute("SELECT owner, ts FROM session_locks WHERE session_id='s1'").fetchone() == ("u1", 12345)
    finally:
        conn.close()


class _FakePGConnection:
    def __init__(self, fail_after_lock=False):
        self.inner = sqlite3.connect(":memory:")
        self.inner.execute(
            "CREATE TABLE model_admission_slots ("
            "lease_id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL,"
            "session_id TEXT NOT NULL DEFAULT '', run_id TEXT NOT NULL DEFAULT '',"
            "created_at DOUBLE PRECISION NOT NULL, heartbeat_at DOUBLE PRECISION NOT NULL,"
            "expires_at DOUBLE PRECISION NOT NULL)")
        self.fail_after_lock = fail_after_lock
        self.sql_log: list[str] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, params=None):
        self.sql_log.append(sql)
        if "pg_advisory_xact_lock" in sql:
            if self.fail_after_lock:
                raise db.DatabaseUnavailable("PostgreSQL 查询失败")
            return self.inner.execute("SELECT 1")
        return self.inner.execute(sql, tuple(params or ()))

    def commit(self):
        self.commits += 1
        self.inner.commit()

    def rollback(self):
        self.rollbacks += 1
        self.inner.rollback()

    def close(self):
        self.closed = True


def test_ac7_pg_sql_contract_and_docs(sqlite_env, monkeypatch):
    ma = _ma()
    fake = _FakePGConnection()
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://fake/db")
    monkeypatch.setattr(db, "connect", lambda name: fake)
    monkeypatch.setattr(db, "is_postgres", lambda c: True)
    ma._reset_schema_cache()

    lid = ma.acquire_lease("interactive", "pg-node-1:a", session_id="s", run_id="r")
    assert lid is not None
    assert any("pg_advisory_xact_lock" in s for s in fake.sql_log)
    lock_idx = next(i for i, s in enumerate(fake.sql_log) if "pg_advisory_xact_lock" in s)
    insert_idx = next(i for i, s in enumerate(fake.sql_log) if "INSERT INTO model_admission_slots" in s)
    assert lock_idx < insert_idx
    assert fake.commits >= 1 and fake.closed is True

    broken = _FakePGConnection(fail_after_lock=True)
    monkeypatch.setattr(db, "connect", lambda name: broken)
    with pytest.raises(ma.ModelAdmissionUnavailable):
        ma.acquire_lease("interactive", "pg-node-2:b")
    assert broken.closed is True

    root = Path(__file__).resolve().parent.parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert ("**版本：v0.101**" in readme or "**版本：v0.102**" in readme or ("**版本：v0.103**" in readme or ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme))) and "PLAN 22.2" in readme
    plan = (root / "docs/PLAN.md").read_text(encoding="utf-8")
    line = next(l for l in plan.splitlines() if l.startswith("| 22.2"))
    assert "22.2 ✅" in line
    handoff = (root / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for v in ("v0.84", "v0.90", "v0.92", "19.4", "v0.93", "v0.94", "v0.95", "v0.99.1"):
        assert v in handoff
    assert "05718d5" in handoff and "d5beaef" in handoff and "a63cf9f" in handoff
    assert "当前改动尚未 commit" not in handoff


def test_pg_live_multi_connection_concurrency(monkeypatch):
    """设置 PAP_TEST_PG_URL 时执行真实 PostgreSQL 跨连接并发准入测试。"""
    url = os.environ.get("PAP_TEST_PG_URL", "")
    if not url:
        pytest.skip("未设置 PAP_TEST_PG_URL，跳过真实 PostgreSQL 集成测试")
    ma = _ma()
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", url)
    monkeypatch.setattr(config, "DATABASE_URL", url)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 8)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 32)
    ma._reset_schema_cache()
    lids: list[str] = []
    lock = threading.Lock()
    try:
        def worker(i):
            lid = ma.acquire_lease("background", f"pg-live-node-{i % 2}:{i}")
            if lid:
                with lock:
                    lids.append(lid)
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=20)
        assert len(lids) == 8
        assert ma.active_counts()["background"] == 8
        # 清理本次测试租约
        conn = db.connect("state")
        try:
            for lid in lids:
                conn.execute("DELETE FROM model_admission_slots WHERE lease_id=?", (lid,))
            conn.commit()
        finally:
            conn.close()
    finally:
        ma._reset_schema_cache()
