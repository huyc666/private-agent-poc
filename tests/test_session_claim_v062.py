"""v0.62 遗留匿名会话归属收紧与显式认领。

spec: docs/specs/session-claim-v0.62.md（AC S1-S15）
"""
import concurrent.futures

import pytest

from server import audit, auth, config, notifications, sessions


@pytest.fixture
def api(client_factory):
    with client_factory() as c:
        yield c


def _mk_user(username, role="user"):
    key = auth.add_user(username, role=role)
    assert key, f"用户 {username} 创建失败"
    return key


def _hdr(key):
    return {"Authorization": f"Bearer {key}"}


def _seed_anonymous(sid, text="开放模式遗留"):
    sessions.append(sid, "anonymous", "user", text)
    assert sessions.resolve_owner(sid) == "anonymous"


def _claim(api, key, sid, owner=None):
    body = {} if owner is None else {"owner": owner}
    return api.post(f"/api/sessions/{sid}/claim", headers=_hdr(key), json=body)


def test_s1_anonymous_session_denied_to_regular_user(api):
    key = _mk_user("alice")
    _seed_anonymous("s-list")
    _seed_anonymous("s-history")
    _seed_anonymous("s-chat")
    _seed_anonymous("s-delete")
    _seed_anonymous("s-notify")

    listed = api.get("/api/sessions", headers=_hdr(key))
    assert listed.status_code == 200
    assert "s-list" not in {s["session_id"] for s in listed.json()["sessions"]}

    r = api.get("/api/sessions/s-history/history", headers=_hdr(key))
    assert r.status_code in (403, 404)

    r = api.post("/api/chat", headers=_hdr(key),
                 json={"session_id": "s-chat", "message": "接续"})
    assert r.status_code == 403

    r = api.delete("/api/sessions/s-delete", headers=_hdr(key))
    assert r.status_code in (403, 404)
    assert sessions.get_meta("s-delete")["deleted"] is None

    r = api.get("/api/sessions/s-notify/notifications", headers=_hdr(key))
    assert r.status_code == 403


def test_s2_claim_self_and_access_flow(api):
    key = _mk_user("alice")
    _seed_anonymous("s-claim")

    r = _claim(api, key, "s-claim")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "owner": "alice"}
    assert sessions.get_meta("s-claim")["owner_id"] == "alice"
    rows = audit.query(action="session_claim")
    assert len(rows) == 1
    assert rows[0]["actor"] == "alice"
    assert rows[0]["target"] == "alice"
    assert "s-claim" in rows[0]["detail"]

    assert api.get("/api/sessions/s-claim/history",
                   headers=_hdr(key)).status_code == 200
    listed = api.get("/api/sessions", headers=_hdr(key)).json()["sessions"]
    assert "s-claim" in {s["session_id"] for s in listed}
    r = api.get("/api/sessions/s-claim/notifications", headers=_hdr(key))
    assert r.status_code == 200
    assert api.post("/api/chat", headers=_hdr(key),
                    json={"session_id": "s-claim", "message": "继续"}
                    ).status_code == 200
    assert [m["user_id"] for m in sessions.history("s-claim")[:1]] == ["anonymous"]


def test_s3_duplicate_and_third_party_claim(api):
    key_a = _mk_user("alice")
    key_b = _mk_user("bob")
    key_admin = _mk_user("root", role="admin")
    _seed_anonymous("s-idem")
    assert _claim(api, key_a, "s-idem").status_code == 200

    r = _claim(api, key_a, "s-idem")
    assert r.status_code == 200
    assert len(audit.query(action="session_claim")) == 1
    assert _claim(api, key_b, "s-idem").status_code == 404
    r = _claim(api, key_admin, "s-idem", owner="bob")
    assert r.status_code == 409
    assert r.json() == {"error": "会话已被认领", "owner": "alice"}
    r = _claim(api, key_admin, "s-idem")
    assert r.status_code == 409
    assert r.json()["owner"] == "alice"
    assert sessions.get_meta("s-idem")["owner_id"] == "alice"


def test_s3_claim_session_unit_and_concurrency():
    _seed_anonymous("s-race")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(
            lambda i: sessions.claim_session("s-race", f"user-{i}"), range(8)))
    assert results.count("ok") == 1
    assert results.count("taken") == 7
    assert sessions.claim_session("missing", "alice") == "missing"
    sessions.mark_deleted("s-race")
    assert sessions.claim_session("s-race", "alice") == "deleted"


def test_s4_admin_claims_for_existing_user(api):
    key_admin = _mk_user("root", role="admin")
    _mk_user("bob")
    _seed_anonymous("s-admin-claim")

    r = _claim(api, key_admin, "s-admin-claim", owner=" bob ")
    assert r.status_code == 200
    assert r.json()["owner"] == "bob"
    assert sessions.get_meta("s-admin-claim")["owner_id"] == "bob"
    rows = audit.query(action="session_claim")
    assert len(rows) == 1 and rows[0]["actor"] == "root"
    assert rows[0]["target"] == "bob"
    unread = notifications.list_unread("s-admin-claim", "bob")
    assert any(n["action"] == "claim" and n["admin_id"] == "root"
               for n in unread)


def test_s4_admin_target_validation(api):
    key_admin = _mk_user("root", role="admin")
    _mk_user("revoked")
    assert auth.revoke_user("revoked")
    _seed_anonymous("s-target")

    assert _claim(api, key_admin, "s-target", owner="missing").status_code == 404
    assert _claim(api, key_admin, "s-target", owner="revoked").status_code == 404
    assert _claim(api, key_admin, "s-target", owner="anonymous").status_code == 404
    assert sessions.get_meta("s-target")["owner_id"] == "anonymous"


def test_s5_non_admin_target_must_be_self(api):
    key_a = _mk_user("alice")
    key_ap = _mk_user("approver", role="approver")
    _seed_anonymous("s-self-only")

    assert _claim(api, key_a, "s-self-only", owner="bob").status_code == 403
    assert _claim(api, key_ap, "s-self-only", owner="bob").status_code == 403
    r = _claim(api, key_a, "s-self-only", owner="   ")
    assert r.status_code == 200 and r.json()["owner"] == "alice"


def test_s6_deleted_cannot_be_claimed_or_idempotent(api):
    key_a = _mk_user("alice")
    _seed_anonymous("s-gone")
    assert _claim(api, key_a, "s-gone").status_code == 200

    sessions.mark_deleted("s-gone")
    sessions.delete_session("s-gone")
    assert _claim(api, key_a, "s-gone").status_code == 404
    assert api.get("/api/sessions/s-gone/history",
                   headers=_hdr(key_a)).status_code == 404


def test_s7_mixed_anonymous_meta_normalizes_to_named_owner(api):
    key_a = _mk_user("alice")
    key_m = _mk_user("mallory")
    assert sessions.register_session("s-mixed", "anonymous") == "ok"
    sessions.append("s-mixed", "anonymous", "user", "遗留")
    sessions.append("s-mixed", "alice", "user", "真人")

    assert sessions.resolve_owner("s-mixed") == "alice"
    assert sessions.get_meta("s-mixed")["owner_id"] == "alice"
    assert _claim(api, key_m, "s-mixed").status_code == 404
    assert _claim(api, key_a, "s-mixed").status_code == 200
    listed = api.get("/api/sessions?owner=anonymous",
                     headers=_hdr(key_m)).json()["sessions"]
    assert "s-mixed" not in {s["session_id"] for s in listed}


def test_s7_mixed_legacy_notifications_use_effective_owner(api):
    key_a = _mk_user("alice")
    key_admin = _mk_user("root", role="admin")
    assert sessions.register_session("s-mixed-notify", "anonymous") == "ok"
    sessions.append("s-mixed-notify", "anonymous", "user", "遗留")
    sessions.append("s-mixed-notify", "alice", "user", "真人")

    # 直接查询通知也必须按有效归属放行，不能只看原始 meta.owner_id。
    r = api.get("/api/sessions/s-mixed-notify/notifications",
                headers=_hdr(key_a))
    assert r.status_code == 200

    r = api.get("/api/sessions/s-mixed-notify/history", headers=_hdr(key_admin))
    assert r.status_code == 200
    unread = notifications.list_unread("s-mixed-notify", "alice")
    assert any(n["action"] == "view" and n["admin_id"] == "root"
               for n in unread)
    rows = audit.query(action="admin_view_session")
    assert len(rows) == 1
    assert rows[0]["actor"] == "root"
    assert rows[0]["role"] == "admin"
    assert rows[0]["target"] == "alice"


def test_s7_mixed_legacy_list_uses_effective_owner():
    assert sessions.register_session("s-mixed-list", "anonymous") == "ok"
    sessions.append("s-mixed-list", "anonymous", "user", "遗留")
    sessions.append("s-mixed-list", "alice", "user", "真人")

    listed = sessions.list_sessions(user_id="alice")
    assert [s["session_id"] for s in listed] == ["s-mixed-list"]
    assert listed[0]["user_id"] == "alice"
    assert sessions.list_sessions(user_id="anonymous") == []


def test_s7_pure_anonymous_stays_claimable():
    sessions.append("s-pure", "anonymous", "user", "一")
    sessions.append("s-pure", "anonymous", "user", "二")
    assert sessions.resolve_owner("s-pure") == "anonymous"
    assert sessions.claim_session("s-pure", "alice") == "ok"


def test_s9_register_session_no_longer_reuses_anonymous():
    assert sessions.register_session("s-connector", "anonymous") == "ok"
    assert sessions.register_session("s-connector", "bob") == "taken"
    assert sessions.register_session("s-connector", "anonymous") == "ok"


def test_s10_open_mode_claim_401_and_list_unfiltered(api, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    sessions.append("s-open", "anonymous", "user", "演示")

    r = api.post("/api/sessions/s-open/claim", json={})
    assert r.status_code == 401
    listed = api.get("/api/sessions")
    assert listed.status_code == 200
    assert "s-open" in {s["session_id"] for s in listed.json()["sessions"]}


def test_s13_list_filters_by_effective_meta_owner_before_limit(api):
    key_a = _mk_user("alice")
    _seed_anonymous("s-old-alice")
    assert _claim(api, key_a, "s-old-alice").status_code == 200
    for i in range(8):
        _seed_anonymous(f"s-other-{i}", f"他人 {i}")

    listed = api.get("/api/sessions?limit=1", headers=_hdr(key_a)).json()["sessions"]
    assert [s["session_id"] for s in listed] == ["s-old-alice"]
    assert listed[0]["user_id"] == "alice"


def test_s14_mixed_is_not_in_anonymous_claim_pool(api):
    key_admin = _mk_user("root", role="admin")
    assert sessions.register_session("s-mix-pool", "anonymous") == "ok"
    sessions.append("s-mix-pool", "anonymous", "user", "遗留")
    sessions.append("s-mix-pool", "alice", "user", "真人")
    _seed_anonymous("s-pure-pool")

    listed = api.get("/api/sessions?owner=anonymous",
                     headers=_hdr(key_admin)).json()["sessions"]
    ids = {s["session_id"] for s in listed}
    assert "s-pure-pool" in ids
    assert "s-mix-pool" not in ids


def test_s15_admin_anonymous_filter_with_offset(api):
    key_admin = _mk_user("root", role="admin")
    for i in range(3):
        _seed_anonymous(f"s-anon-{i}", f"匿名 {i}")
    sessions.append("s-named", "alice", "user", "实名")
    sessions.resolve_owner("s-named")

    page1 = api.get("/api/sessions?owner=anonymous&limit=2&offset=0",
                    headers=_hdr(key_admin)).json()["sessions"]
    page2 = api.get("/api/sessions?owner=anonymous&limit=2&offset=2",
                    headers=_hdr(key_admin)).json()["sessions"]
    assert len(page1) == 2
    assert len(page2) == 1
    assert {s["session_id"] for s in page1 + page2} == {
        "s-anon-0", "s-anon-1", "s-anon-2"}
    assert all(s["user_id"] == "anonymous" for s in page1 + page2)

    normal = api.get("/api/sessions?owner=anonymous", headers=_hdr(
        _mk_user("bob"))).json()["sessions"]
    assert normal == []
