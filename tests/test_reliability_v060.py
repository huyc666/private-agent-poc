"""v0.60 整库故障降级/恢复验收（AC1-AC10）。

覆盖：连接错误统一映射、健康检查降级、chat 开流前后断库、
回复落库失败不破坏流、租约心跳/释放容错、done 用量降级。
"""
import asyncio
from types import SimpleNamespace

import psycopg
import pytest

from server import agent, config, db, session_lock, sessions, usage
from server.routes.chat import DB_STREAM_ERROR
from server.state import STATE
from server.agent import streaming as agent_streaming


def _raise_unavailable(*args, **kwargs):
    raise db.DatabaseUnavailable("database down")


def _mk_stream(tokens):
    async def _stream(*args, **kwargs):
        for token in tokens:
            yield {"type": "token", "content": token}
        yield {"type": "done", "usage": {"run": {}, "session": {}}}
    return _stream


# ---------------------------------------------------------------- AC1/AC2

def test_db_connect_failure_maps_to_unavailable(monkeypatch):
    """连接串缺失也必须是 DatabaseUnavailable，而不是裸 RuntimeError。"""
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", "")
    monkeypatch.setattr(config, "DATABASE_URL", "")
    with pytest.raises(db.DatabaseUnavailable) as excinfo:
        db.connect("state")
    assert str(excinfo.value) == "PostgreSQL 连接失败"


def test_postgres_connection_operational_error_maps_to_unavailable():
    """已取出的 PG 连接在查询/提交时掉线 → DatabaseUnavailable。"""
    class _Cursor:
        def execute(self, *args, **kwargs):
            raise psycopg.OperationalError("server closed the connection")

        def close(self):
            pass

    class _Raw:
        def cursor(self):
            return _Cursor()

        def commit(self):
            raise psycopg.OperationalError("server closed the connection")

    connection = db._PostgresConnection(_Raw(), "postgresql://example/db")
    with pytest.raises(db.DatabaseUnavailable):
        connection.execute("SELECT 1")
    with pytest.raises(db.DatabaseUnavailable):
        connection.commit()


def test_connect_returns_broken_connection_when_schema_init_fails(monkeypatch):
    """建表失败必须把坏连接还给池并丢弃，避免反复启动后耗尽连接池。"""
    class _Raw:
        closed = False

        def close(self):
            self.closed = True

    class _Pool:
        def __init__(self):
            self.raw = _Raw()
            self.returned = []

        def getconn(self):
            return self.raw

        def putconn(self, raw):
            self.returned.append(raw)

    pool = _Pool()
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL",
                        "postgresql://example/db")
    monkeypatch.setattr(db, "_pool", lambda url: pool)
    monkeypatch.setattr(
        db, "_mark_schema_initialized",
        lambda connection, url: (_ for _ in ()).throw(
            psycopg.OperationalError("ddl race")))
    with pytest.raises(db.DatabaseUnavailable):
        db.connect("state")
    assert pool.returned == [pool.raw]
    assert pool.raw.closed is True


# ---------------------------------------------------------------- checkpointer

def test_postgres_checkpointer_uses_reconnecting_pool(monkeypatch):
    """checkpointer 必须由连接池承载，数据库重启后才能自动换掉坏连接。"""
    import psycopg_pool
    from langgraph.checkpoint.postgres import aio as postgres_aio

    events = []

    class _Pool:
        @staticmethod
        def check_connection(conn):
            pass

        def __init__(self, url, **kwargs):
            self.url = url
            self.kwargs = kwargs
            events.append("init")

        async def open(self, wait=False, timeout=30):
            events.append("open")

        async def close(self):
            events.append("close")

    class _Saver:
        def __init__(self, conn):
            self.conn = conn

        async def setup(self):
            events.append("setup")

    monkeypatch.setattr(psycopg_pool, "AsyncConnectionPool", _Pool)
    monkeypatch.setattr(postgres_aio, "AsyncPostgresSaver", _Saver)

    async def _run():
        async with agent._open_postgres_checkpointer(
                "postgresql://example/db") as saver:
            assert isinstance(saver.conn, _Pool)
            assert saver.conn.kwargs["kwargs"]["autocommit"] is True

    asyncio.run(_run())
    assert events == ["init", "open", "setup", "close"]


# ---------------------------------------------------------------- 健康检查

def test_health_unauth_degrades_and_recovers(client_factory, monkeypatch):
    """未登录健康检查永远 200：状态库不可用时 status=degraded，恢复后回 ok。"""
    calls = {"n": 0}

    def _probe(database):
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(db, "probe", _probe)
    with client_factory() as api:
        assert api.get("/api/health").json() == {
            "status": "degraded", "auth_enabled": True, "file_assets": "ok"}
        assert api.get("/api/health").json() == {
            "status": "ok", "auth_enabled": True, "file_assets": "ok"}


def test_health_auth_degraded_without_500(client_factory, make_user,
                                          monkeypatch):
    """登录态健康检查：state/usage 均不可用仍 200，pending 降级为 None。"""
    key = make_user("health-user")
    headers = {"Authorization": f"Bearer {key}"}
    with client_factory() as api:
        monkeypatch.setattr(db, "probe", lambda database: False)
        response = api.get("/api/health", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["state_db"] == "unavailable"
    assert body["usage_db"] == "unavailable"
    assert body["pending_approvals"] is None


# ---------------------------------------------------------------- chat 断库

def test_chat_preflight_db_outage_returns_503(client_factory, make_user,
                                              monkeypatch):
    """开流前归属快查断库 → JSON 503 + Retry-After，不进入 SSE。"""
    key = make_user("preflight-user")
    with client_factory() as api:
        monkeypatch.setattr(sessions, "get_meta", _raise_unavailable)
        response = api.post(
            "/api/chat",
            headers={"Authorization": f"Bearer {key}"},
            json={"session_id": "s-preflight", "message": "你好"})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["error"] == "database_unavailable"


def test_chat_stream_db_outage_emits_error_event(client_factory, monkeypatch):
    """已开流后整库断连 → SSE error code=database_unavailable。"""
    async def _boom(*args, **kwargs):
        raise db.DatabaseUnavailable("stream down")
        yield  # pragma: no cover

    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(agent_streaming, "stream_reply", _boom)
    with client_factory() as api:
        response = api.post(
            "/api/chat", json={"session_id": "s-stream-db", "message": "你好"})
    assert response.status_code == 200
    assert '"code": "database_unavailable"' in response.text
    assert DB_STREAM_ERROR in response.text


def test_chat_assistant_persist_failure_keeps_stream(client_factory,
                                                     monkeypatch):
    """assistant 落库失败只记日志，不影响已经产出的 token/done。"""
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(agent_streaming, "stream_reply", _mk_stream(["部分回复"]))
    original_append = sessions.append_fenced
    calls = {"n": 0}

    def _append(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise db.DatabaseUnavailable("write down")
        return original_append(*args, **kwargs)

    monkeypatch.setattr(sessions, "append_fenced", _append)
    with client_factory() as api:
        response = api.post(
            "/api/chat", json={"session_id": "s-persist", "message": "你好"})
    assert response.status_code == 200
    assert "部分回复" in response.text
    assert '"type": "done"' in response.text
    assert "database_unavailable" not in response.text


# ---------------------------------------------------------------- 租约容错

def test_session_lease_heartbeat_survives_db_outage(monkeypatch):
    """心跳期间断库只告警重试；只有 renew=False 才置 lost。"""
    monkeypatch.setattr(session_lock, "HEARTBEAT_INTERVAL", 0.05)
    attempts = {"n": 0}

    def _renew(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise db.DatabaseUnavailable("heartbeat down")
        return True

    monkeypatch.setattr(session_lock, "renew", _renew)

    async def _run():
        lease = session_lock.SessionLease("s-hb-down", "worker")
        await lease.__aenter__()
        await asyncio.sleep(0.25)
        assert lease.lost is False
        await lease.__aexit__()

    asyncio.run(_run())
    assert attempts["n"] >= 3


def test_session_lease_release_failure_is_suppressed(monkeypatch):
    """退出时释放失败不应反向破坏本轮收尾；租约按 TTL 自然过期。"""
    monkeypatch.setattr(session_lock, "release", _raise_unavailable)

    async def _run():
        async with session_lock.SessionLease("s-release-down", "worker"):
            pass

    asyncio.run(_run())


# ---------------------------------------------------------------- done 用量

class _StreamAgent:
    async def astream_events(self, payload, config=None, version="v2"):
        yield {"event": "on_chat_model_stream", "tags": [],
               "data": {"chunk": SimpleNamespace(
                   content="完成", additional_kwargs={})}}

    async def aget_state(self, cfg):
        return SimpleNamespace(values={"messages": []}, tasks=[])


def test_agent_done_usage_outage_degrades_to_empty(monkeypatch):
    """done 前用量查询断库 → usage 降级为空对象，不把已完成的回复变成失败。"""
    saved = (STATE.llm, STATE.agent, STATE.tool_names, STATE.custom_sig,
             dict(agent._compact_cache))
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "CONTEXT_COMPACT_ENABLED", False)
    monkeypatch.setattr(usage, "run_usage", _raise_unavailable)
    monkeypatch.setattr(usage, "session_usage", _raise_unavailable)
    STATE.llm = None
    STATE.agent = _StreamAgent()
    agent._rebuild_graph()
    try:
        async def _collect():
            return [event async for event in agent.stream_reply(
                [{"role": "user", "content": "你好"}],
                session_id="s-done-usage", user_id="u1", run_id="r1")]

        events = asyncio.run(_collect())
    finally:
        (STATE.llm, STATE.agent, STATE.tool_names, STATE.custom_sig) = saved[:4]
        agent._compact_cache.clear()
        agent._compact_cache.update(saved[4])
    assert events[-1]["type"] == "done"
    assert events[-1]["usage"] == {"run": {}, "session": {}}
