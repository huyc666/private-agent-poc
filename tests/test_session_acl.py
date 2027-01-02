"""SEC-1（spec v0.17.32 AC1）：chat 写入口的会话归属校验。

历史/删除端点经 _can_access_session 拦截，chat 却缺失——登录用户可向他人
session_id 写消息并接续其 LangGraph thread_id 模型上下文（跨用户上下文
泄露 + 会话状态污染）。修复后语义（与 _can_access_session 不同，不复用）：
- 空会话（尚无消息）放行：首轮写入必须允许，新会话 session_id 由客户端生成；
- owners 非空且含本人与 anonymous 之外的身份 → 403；
- admin 全局视图；开放模式不校验（行为不变）。
"""
import pytest

from server import auth, config, sessions
from server.agent import state as agent_state


@pytest.fixture
def api(client_factory):
    with client_factory() as c:          # with 语义触发 lifespan（mock 模式装配）
        yield c


def _mk_user(username, role="user", password="password123"):
    assert auth.add_user(username, role=role)
    assert auth.set_password(username, password)
    return username


def _login(api, username, password="password123"):
    r = api.post("/api/auth/login",
                 json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _hdr(token):
    return {"Authorization": f"Bearer {token}"}


def test_ac1_chat_other_user_session_403(api):
    """核心场景：user B 向 user A 已有消息的会话发 chat → 403，且不写入。"""
    _mk_user("alice")
    tok_b = _login(api, _mk_user("mallory"))
    sessions.append("s-alice", "alice", "user", "你好")
    r = api.post("/api/chat", headers=_hdr(tok_b),
                 json={"session_id": "s-alice", "message": "接续上下文"})
    assert r.status_code == 403
    assert "mallory" not in sessions.session_users("s-alice")


def test_ac1_chat_new_session_allowed(api):
    """新会话（owners 为空）首轮写入放行。"""
    tok = _login(api, _mk_user("bob"))
    r = api.post("/api/chat", headers=_hdr(tok),
                 json={"session_id": "s-new-bob", "message": "你好"})
    assert r.status_code == 200
    assert "bob" in sessions.session_users("s-new-bob")


def test_ac1_chat_own_session_allowed(api):
    """本人续聊自己已有消息的会话放行。"""
    tok = _login(api, _mk_user("alice"))
    sessions.append("s-alice", "alice", "user", "第一轮")
    r = api.post("/api/chat", headers=_hdr(tok),
                 json={"session_id": "s-alice", "message": "第二轮"})
    assert r.status_code == 200


def test_ac1_chat_admin_global_view_allowed(api):
    """admin 保留全局视图（管理职责），可向任意会话发消息。"""
    tok_ad = _login(api, _mk_user("root1", role="admin"))
    sessions.append("s-alice", "alice", "user", "你好")
    r = api.post("/api/chat", headers=_hdr(tok_ad),
                 json={"session_id": "s-alice", "message": "管理员接入"})
    assert r.status_code == 200


def test_ac1_chat_approver_not_owner_403(api):
    """approver 对他人会话同样 403（v0.17.29 隐私收紧口径：会话内容属用户隐私）。"""
    _mk_user("alice")
    tok_ap = _login(api, _mk_user("appr1", role="approver"))
    sessions.append("s-alice", "alice", "user", "你好")
    r = api.post("/api/chat", headers=_hdr(tok_ap),
                 json={"session_id": "s-alice", "message": "越权接入"})
    assert r.status_code == 403


def test_ac1_chat_open_mode_unchecked(api, monkeypatch):
    """开放模式行为不变：无身份概念，任意 session_id 可聊（演示语义）。"""
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    sessions.append("s-anyone", "someone", "user", "旧消息")
    r = api.post("/api/chat",
                 json={"session_id": "s-anyone", "message": "hi",
                       "user_id": "guest"})
    assert r.status_code == 200


def test_ac1_chat_anonymous_legacy_denied_until_claim(api):
    """v0.62：纯匿名遗留会话不再隐式放行，显式认领后本人可续聊。"""
    tok = _login(api, _mk_user("alice"))
    sessions.append("s-legacy", "anonymous", "user", "旧消息")
    r = api.post("/api/chat", headers=_hdr(tok),
                 json={"session_id": "s-legacy", "message": "继续"})
    assert r.status_code == 403
    assert sessions.claim_session("s-legacy", "alice") == "ok"
    r = api.post("/api/chat", headers=_hdr(tok),
                 json={"session_id": "s-legacy", "message": "继续"})
    assert r.status_code == 200


# ---- v0.17.37 评审修复 #2：存量会话快查与终判口径一致（最早作者归属）----

# ---- v0.17.40 N4-A：存量混合会话回填收紧（归最早非 anonymous 发言者）----

def test_n4_resolve_owner_prefers_earliest_named_speaker():
    """N4-A（外部复验 §5，用户裁决收紧）：存量会话首条 anonymous、后续真人
    发言——回填 owner = 最早非 anonymous 发言者，不再归 anonymous 触发
    「任意登录用户可读写」的宽恕。复呼幂等（已回填则直读 meta）。"""
    sessions.append("s-mix", "anonymous", "user", "开放模式遗留")
    sessions.append("s-mix", "alice", "user", "真人发言")
    assert sessions.resolve_owner("s-mix") == "alice"
    assert sessions.resolve_owner("s-mix") == "alice"


def test_n4_resolve_owner_all_anonymous_stays_anonymous():
    """N4-A 宽恕保留：全部 user 消息均为 anonymous 的存量会话仍归
    anonymous（开放态共同语义，认证用户可接续——既有行为不变）。"""
    sessions.append("s-anon", "anonymous", "user", "其一")
    sessions.append("s-anon", "anonymous", "user", "其二")
    assert sessions.resolve_owner("s-anon") == "anonymous"


def test_n4_mixed_legacy_session_third_party_denied(api):
    """N4-A 对外行为：混合存量会话——第三方 chat 403（不再经 anonymous
    宽恕读写），真属主放行。"""
    tok_a = _login(api, _mk_user("alice"))
    tok_m = _login(api, _mk_user("mallory"))
    sessions.append("s-mix2", "anonymous", "user", "开放模式遗留")
    sessions.append("s-mix2", "alice", "user", "真人发言")
    r = api.post("/api/chat", headers=_hdr(tok_m),
                 json={"session_id": "s-mix2", "message": "越权接入"})
    assert r.status_code == 403
    r = api.post("/api/chat", headers=_hdr(tok_a),
                 json={"session_id": "s-mix2", "message": "属主续聊"})
    assert r.status_code == 200


def test_ac1_chat_legacy_multi_author_owner_allowed(api):
    """存量会话（meta 无）双作者：最早作者续聊放行——旧 owners 全体口径会把
    属主因他人也曾发言而误拒 403（过严方向，评审 #2 修复后按 resolve_owner
    口径，与锁内终判一致）。"""
    _mk_user("alice")
    tok_b = _login(api, _mk_user("bob"))
    sessions.append("s-legacy2", "bob", "user", "最早消息")
    sessions.append("s-legacy2", "alice", "user", "后来的消息")
    r = api.post("/api/chat", headers=_hdr(tok_b),
                 json={"session_id": "s-legacy2", "message": "属主续聊"})
    assert r.status_code == 200


def test_ac1_chat_legacy_multi_author_second_user_403(api):
    """存量会话双作者：非最早作者（历史上曾发言的第二人）不再有接续权——
    归属收紧到最早作者（锁内外同口径，行为与旧 owners 口径的拒绝侧一致）。"""
    _mk_user("bob")
    tok_a = _login(api, _mk_user("alice"))
    sessions.append("s-legacy3", "bob", "user", "最早消息")
    sessions.append("s-legacy3", "alice", "user", "后来的消息")
    r = api.post("/api/chat", headers=_hdr(tok_a),
                 json={"session_id": "s-legacy3", "message": "第二作者接入"})
    assert r.status_code == 403


# ---- v0.17.33 AC1：锁外检查后的并发窗口（复验实测）----

def test_ac1_chat_race_window_second_check_rejects(api, monkeypatch):
    """锁外检查放行后、进锁前归属被并发写入占据 → 锁内二次检查以 error
    事件拒绝（已开流无法改 HTTP 码），劫持者不写入该会话。"""
    from server import agent
    _mk_user("alice")
    tok_b = _login(api, _mk_user("mallory"))
    real_lock = agent.session_lock

    def _lock_with_injected_owner(sid):
        if sid == "s-race":
            # 模拟并发时序：mallory 锁外检查时会话为空（放行），进锁前
            # alice 的并发首轮已写入并持有归属
            sessions.append("s-race", "alice", "user", "并发首轮")
        return real_lock(sid)

    monkeypatch.setattr(agent_state, "session_lock", _lock_with_injected_owner)
    r = api.post("/api/chat", headers=_hdr(tok_b),
                 json={"session_id": "s-race", "message": "劫持"})
    assert r.status_code == 200                    # SSE 已开流
    assert '"type": "error"' in r.text             # 以 error 事件终止
    assert "mallory" not in sessions.session_users("s-race")
    assert "alice" in sessions.session_users("s-race")


def test_ac1_chat_race_window_admin_global_view_allowed(api, monkeypatch):
    """锁内二次检查复用 _chat_session_denied 全语义：admin 全局视图在并发
    窗口下不被误拒（管理职责，可接入任意会话）。"""
    from server import agent
    _mk_user("alice")
    tok_ad = _login(api, _mk_user("root2", role="admin"))
    real_lock = agent.session_lock

    def _lock_with_injected_owner(sid):
        if sid == "s-race-ad":
            sessions.append("s-race-ad", "alice", "user", "首轮")
        return real_lock(sid)

    monkeypatch.setattr(agent_state, "session_lock", _lock_with_injected_owner)
    r = api.post("/api/chat", headers=_hdr(tok_ad),
                 json={"session_id": "s-race-ad", "message": "管理员接入"})
    assert r.status_code == 200
    assert '"type": "error"' not in r.text
