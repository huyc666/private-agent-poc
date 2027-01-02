"""PLAN 7.1 企业连接器：注册表 / 验签 / RBAC / 出站工具 / 入站闭环。"""
import asyncio
import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from server import config, connectors
from server.state import STATE
from server.agent import streaming as agent_streaming
from server.packs import loader as packs_loader
from server.agent import runtime as agent_runtime


# ---------------------------------------------------------------- 测试辅助

@pytest.fixture
def conn_dir(tmp_path, monkeypatch):
    """独立注册表目录 + 清缓存。"""
    base = tmp_path / "connectors"
    base.mkdir()
    monkeypatch.setattr(config, "CONNECTORS_DIR", base)
    monkeypatch.setattr(config, "CONNECTORS_ENABLED", True)
    connectors.invalidate_cache()
    _Recorder.calls = []
    yield base
    connectors.invalidate_cache()


def _write(base, name, data):
    (base / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")
    connectors.invalidate_cache()


def _http_conn(name="im-notify", **over):
    data = {
        "name": name,
        "type": "http",
        "enabled": True,
        "description": "测试连接器",
        "outbound": {"url": over.pop("url", "http://127.0.0.1:1/hook")},
        "inbound": {"enabled": True, "secret_env": "PAP_TEST_SECRET",
                    "reply": False, "session_prefix": "conn-test"},
        "tools": [{"name": "im_send_message",
                   "description": "发送消息",
                   "params": {"text": {"type": "string"}}}],
    }
    data.update(over)
    return data


class _Recorder(BaseHTTPRequestHandler):
    calls: list = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        type(self).calls.append({
            "path": self.path,
            "event": self.headers.get("X-PAP-Connector-Event", ""),
            "body": json.loads(body or b"{}"),
        })
        payload = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


@pytest.fixture
def stub_server():
    srv = HTTPServer(("127.0.0.1", 0), _Recorder)
    _Recorder.calls = []
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_port}/hook"
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- 注册表

def test_registry_rejects_invalid_name_and_filename_mismatch(conn_dir):
    _write(conn_dir, "bad-name", {"name": "Bad_Name", "type": "http"})
    _write(conn_dir, "other", {"name": "mismatch", "type": "http"})
    _write(conn_dir, "no-type", {"name": "no-type"})
    assert connectors.scan() == []


def test_registry_skips_broken_json(conn_dir):
    (conn_dir / "broken.json").write_text("{not json", encoding="utf-8")
    _write(conn_dir, "ok-one", _http_conn("ok-one"))
    names = [c["name"] for c in connectors.scan()]
    assert names == ["ok-one"]


def test_registry_validates_mcp_transport(conn_dir):
    _write(conn_dir, "mcp-bad", {"name": "mcp-bad", "type": "mcp",
                                 "transport": "stdio"})  # 缺 command
    _write(conn_dir, "mcp-http-bad", {"name": "mcp-http-bad", "type": "mcp",
                                      "transport": "streamable_http",
                                      "url": "ftp://x"})
    _write(conn_dir, "mcp-ok", {"name": "mcp-ok", "type": "mcp",
                                "enabled": True, "transport": "stdio",
                                "command": "python", "args": ["tools/db_query_server.py"]})
    assert [c["name"] for c in connectors.scan()] == ["mcp-ok"]
    servers = connectors.mcp_servers()
    assert servers["mcp-ok"]["transport"] == "stdio"
    assert servers["mcp-ok"]["args"][0].endswith("tools\\db_query_server.py") \
        or servers["mcp-ok"]["args"][0].endswith("tools/db_query_server.py")


def test_disabled_connector_not_loaded(conn_dir):
    _write(conn_dir, "off", _http_conn("off", enabled=False))
    assert connectors.enabled() == []
    assert connectors.http_tools() == []


def test_signature_changes_with_registry(conn_dir):
    sig1 = connectors.signature()
    _write(conn_dir, "sig-one", _http_conn("sig-one"))
    assert connectors.signature() != sig1


def test_global_switch_off(conn_dir, monkeypatch):
    _write(conn_dir, "on", _http_conn("on"))
    monkeypatch.setattr(config, "CONNECTORS_ENABLED", False)
    assert connectors.enabled() == []
    assert connectors.mcp_servers() == {}


# ---------------------------------------------------------------- 验签

def _sign(secret, ts, body):
    return hmac.new(secret.encode(), f"{ts}\n".encode() + body,
                    hashlib.sha256).hexdigest()


def test_verify_inbound_states(conn_dir, monkeypatch):
    _write(conn_dir, "sig", _http_conn("sig"))
    conn = connectors.get("sig")
    body = b'{"text":"hi"}'
    ts = str(int(time.time()))
    # 未配置密钥 → secret（端点映射 503，不对外暴露）
    assert connectors.verify_inbound(conn, ts, _sign("s3", ts, body), body) == "secret"
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")
    assert connectors.verify_inbound(conn, ts, _sign("s3", ts, body), body) is None
    assert connectors.verify_inbound(conn, "abc", "x", body) == "timestamp"
    assert connectors.verify_inbound(
        conn, str(int(time.time()) - 10_000), _sign("s3", ts, body), body) == "timestamp"
    assert connectors.verify_inbound(conn, ts, _sign("wrong", ts, body), body) == "signature"
    assert connectors.verify_inbound(
        conn, ts, "sha256=" + _sign("s3", ts, body), body) is None


# ---------------------------------------------------------------- RBAC

def test_scope_denied_roles_and_departments(conn_dir):
    _write(conn_dir, "scoped", _http_conn(
        "scoped", allowed_roles=["approver"], allowed_departments=["财务部"]))
    conn = connectors.get("scoped")
    assert connectors._scope_denied(conn, role="admin", department="") is None
    assert connectors._scope_denied(conn, role="user", department="财务部")
    assert connectors._scope_denied(conn, role="approver", department="")
    assert connectors._scope_denied(conn, role="approver", department=" 财务部 ") is None


# ---------------------------------------------------------------- 出站工具

def test_http_tool_calls_outbound_and_audits(conn_dir, stub_server, monkeypatch):
    from server import audit
    _write(conn_dir, "im-notify", _http_conn("im-notify", url=stub_server))
    tool = connectors.http_tools()[0]
    result = asyncio.run(tool.ainvoke({"text": "hello"}))
    assert "ok" in result
    call = _Recorder.calls[-1]
    assert call["body"] == {"connector": "im-notify", "tool": "im_send_message",
                            "text": "hello"}
    rows = audit.query(action="连接器调用 im_send_message")
    assert rows and rows[0]["target"] == "im-notify"


def test_http_tool_rejects_outbound_failure(conn_dir):
    _write(conn_dir, "dead", _http_conn("dead", url="http://127.0.0.1:1/hook"))
    result = asyncio.run(connectors.http_tools()[0].ainvoke({"text": "x"}))
    assert "失败" in result


def test_http_tool_rbac_denied(conn_dir, stub_server, monkeypatch):
    from server import usage
    _write(conn_dir, "locked", _http_conn("locked", url=stub_server,
                                          allowed_roles=["approver"]))
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    usage.current_user.set("bob")
    usage.current_identity.set(usage.Identity(username="bob", role="user",
                                             department="", auth_source="test"))
    result = asyncio.run(connectors.http_tools()[0].ainvoke({"text": "x"}))
    assert "无权限" in result
    assert _Recorder.calls == []


def test_http_tool_requires_approval_in_graph(conn_dir, stub_server):
    # 不在图上下文时审批流不可用 → fail-closed 不执行
    _write(conn_dir, "gated", _http_conn("gated", url=stub_server))
    (conn_dir / "gated.json").write_text(json.dumps(_http_conn(
        "gated", url=stub_server,
        tools=[{"name": "gated_send", "description": "d", "approval": True,
                "params": {"text": {"type": "string"}}}])), encoding="utf-8")
    connectors.invalidate_cache()
    result = asyncio.run(connectors.http_tools()[0].ainvoke({"text": "x"}))
    assert "审批流不可用" in result
    assert _Recorder.calls == []


# ---------------------------------------------------------------- 入站闭环

def test_inbound_endpoint_requires_signature(conn_dir, client_factory, monkeypatch):
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", json={"text": "hi"})
        assert r.status_code == 401
        r = c.post("/api/connectors/inbound/unknown", json={"text": "hi"})
        assert r.status_code == 404


def test_inbound_without_secret_is_503(conn_dir, client_factory, monkeypatch):
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.delenv("PAP_TEST_SECRET", raising=False)
    with client_factory() as c:
        ts = str(int(time.time()))
        r = c.post("/api/connectors/inbound/im-notify", content=b'{"text":"hi"}',
                   headers={"X-PAP-Timestamp": ts, "X-PAP-Signature": "x"})
        assert r.status_code == 503


def test_inbound_end_to_end_with_callback(conn_dir, stub_server, client_factory,
                                          monkeypatch):
    _write(conn_dir, "im-notify", _http_conn(
        "im-notify", url=stub_server,
        inbound={"enabled": True, "secret_env": "PAP_TEST_SECRET",
                 "reply": True, "session_prefix": "conn-im"}))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")
    body = json.dumps({"text": "现在几点"}).encode()
    ts = str(int(time.time()))
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", content=body,
                   headers={"Content-Type": "application/json",
                            "X-PAP-Timestamp": ts,
                            "X-PAP-Signature": _sign("s3", ts, body)})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["status"] == "ok"
        assert data["reply"]
        assert data["session_id"].startswith("conn-im-")
    # 回复回调
    reply_calls = [x for x in _Recorder.calls if x["event"] == "reply"]
    assert reply_calls and reply_calls[-1]["body"]["reply"]


def test_inbound_rejects_oversized_body(conn_dir, client_factory, monkeypatch):
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")
    monkeypatch.setattr(config, "CONNECTOR_MAX_BYTES", 16)
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", content=b"x" * 64,
                   headers={"X-PAP-Timestamp": "1", "X-PAP-Signature": "x"})
        assert r.status_code == 413


def test_inbound_cannot_take_over_user_session(conn_dir, stub_server,
                                               client_factory, monkeypatch):
    """入站会话固定挂在 connector:<name> 命名空间，不能凭 user 字段改写归属。"""
    _write(conn_dir, "im-notify", _http_conn("im-notify", url=stub_server))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")
    from server import sessions
    assert sessions.register_session("sess-user-1", "alice") == "ok"
    body = json.dumps({"text": "hi", "session_id": "sess-user-1",
                       "user": "alice"}).encode()
    ts = str(int(time.time()))
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", content=body,
                   headers={"Content-Type": "application/json",
                            "X-PAP-Timestamp": ts,
                            "X-PAP-Signature": _sign("s3", ts, body)})
        assert r.status_code == 400, r.text
        assert "归属冲突" in r.json()["error"]
    assert sessions.history("sess-user-1") == []


def test_inbound_approval_pending_stops(conn_dir, client_factory, monkeypatch):
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")

    async def _fake_stream(*args, **kwargs):
        yield {"type": "approval_required", "approval_id": "aid-1",
               "tool": "create_pack", "args": {}}

    from server import agent, sessions
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream)
    body = json.dumps({"text": "创建一个包"}).encode()
    ts = str(int(time.time()))
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", content=body,
                   headers={"Content-Type": "application/json",
                            "X-PAP-Timestamp": ts,
                            "X-PAP-Signature": _sign("s3", ts, body)})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "approval_pending"
        assert r.json()["approval_id"] == "aid-1"
    # 审批中断时不做回复回调（避免把空回复当答案回传）
    assert [x for x in _Recorder.calls if x["event"] == "reply"] == []


def test_inbound_blocked_while_approval_open(conn_dir, client_factory, monkeypatch):
    """挂起中的审批现场不能被新的入站消息覆盖（v0.35.0 挂起窗口拉长到 TTL）。"""
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.setenv("PAP_TEST_SECRET", "s3")

    from server import approval, sessions, usage
    sid = "conn-im-open"
    owner = "connector:im-notify"
    assert sessions.register_session(sid, owner) == "ok"
    tok_s = usage.current_session.set(sid)
    tok_u = usage.current_user.set(owner)
    try:
        aid = approval.create_approval("create_pack", {"name": "x"})
    finally:
        usage.current_user.reset(tok_u)
        usage.current_session.reset(tok_s)
    assert approval.has_open_approval(sid) is True

    body = json.dumps({"text": "再发一条", "session_id": sid}).encode()
    ts = str(int(time.time()))
    with client_factory() as c:
        r = c.post("/api/connectors/inbound/im-notify", content=body,
                   headers={"Content-Type": "application/json",
                            "X-PAP-Timestamp": ts,
                            "X-PAP-Signature": _sign("s3", ts, body)})
        assert r.status_code == 400, r.text
        assert "未完成的审批" in r.json()["error"]
    assert [m for m in sessions.history(sid) if m["role"] == "user"] == [], \
        "被拒绝的入站消息不得写入会话"
    assert approval.list_recent(limit=50)
    approval.resolve(aid, False, "boss", "approver")


# ---------------------------------------------------------------- 列表端点 / 装配

def test_list_endpoint_requires_identity(conn_dir, client_factory, make_user):
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    key = make_user("lister")
    with client_factory() as c:
        assert c.get("/api/connectors").status_code == 401
        r = c.get("/api/connectors", headers={"Authorization": f"Bearer {key}"})
        assert r.status_code == 200
        names = [x["name"] for x in r.json()["connectors"]]
        assert names == ["im-notify"]


def test_rebuild_graph_mounts_connector_tools(conn_dir, monkeypatch):
    from server import agent, tools_admin, custom_tools, packs, skills
    _write(conn_dir, "im-notify", _http_conn("im-notify"))
    monkeypatch.setattr(tools_admin, "builtin_langchain_tools", lambda: [])
    monkeypatch.setattr(custom_tools, "load_langchain_tools", lambda: [])
    monkeypatch.setattr(packs_loader, "load_pack_tools", lambda: [])
    monkeypatch.setattr(packs_loader, "packs_signature", lambda: ())
    monkeypatch.setattr(packs_loader, "register_pack_skills", lambda: None)
    monkeypatch.setattr(skills, "signature", lambda: ())
    monkeypatch.setattr(skills, "skill_index_prompt", lambda: "")
    monkeypatch.setattr(skills, "reset_extra_dirs", lambda: None)
    saved = (STATE.mcp_tool_list, STATE.mcp_tools, STATE.connector_tools,
             STATE.tool_names, STATE.custom_sig, STATE.agent)
    STATE.mcp_tool_list, STATE.mcp_tools = [], {}
    try:
        agent._rebuild_graph()
        assert "im_send_message" in STATE.tool_names
        assert "im_send_message" in STATE.connector_tools
        assert connectors.signature() in STATE.custom_sig
    finally:
        (STATE.mcp_tool_list, STATE.mcp_tools, STATE.connector_tools,
         STATE.tool_names, STATE.custom_sig, STATE.agent) = saved


def test_reload_detects_connector_change(conn_dir, monkeypatch):
    from server import agent, custom_tools, packs, skills
    calls = []
    monkeypatch.setattr(custom_tools, "signature", lambda: ())
    monkeypatch.setattr(custom_tools, "_sandbox_up", lambda: False)
    monkeypatch.setattr(packs_loader, "packs_signature", lambda: ())
    monkeypatch.setattr(skills, "signature", lambda: ())
    monkeypatch.setattr(agent_runtime, "_rebuild_graph", lambda: calls.append(1))
    STATE.custom_sig = ((), False, (), (), ())
    agent.maybe_reload_custom_tools()
    assert calls == []
    _write(conn_dir, "new-one", _http_conn("new-one"))
    agent.maybe_reload_custom_tools()
    assert calls == [1]


# ---------------------------------------------------------------- 数据库连接器

def test_db_query_server_rejects_writes_and_caps_rows(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, str(config.PROJECT_ROOT / "tools"))
    import db_query_server as srv

    db = tmp_path / "t.db"
    import sqlite3
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t (id INTEGER)")
    c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(30)])
    c.commit()
    c.close()
    monkeypatch.setenv("DB_QUERY_PATH", str(db))

    assert "只允许" in srv.query_database("DELETE FROM t")
    assert "分号" in srv.query_database("SELECT 1; DROP TABLE t")
    assert "注释" in srv.query_database("SELECT * FROM t -- x")
    out = srv.query_database("SELECT * FROM t", 5)
    assert "已达行数上限 5" in out
    # 写操作被 sqlite 层再挡一次：库仍完好
    assert srv.query_database("SELECT COUNT(*) AS n FROM t", 1).splitlines()[-1].strip() != ""
