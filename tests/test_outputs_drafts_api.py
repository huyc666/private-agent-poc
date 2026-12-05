"""v0.34.0 新增的两个只读列表端点：产出文件清单 / 流程草稿清单。

产出文件：GET /api/outputs —— 与 /api/uploads 同构的分域口径（user 只见本域，
approver/admin/开放模式见全部域且相对名带 <域>/ 前缀）；只读，无删除端点。
流程草稿：GET /api/orchestration-drafts —— 与对话工具同口径（user 仅本域本人，
approver/admin 全部域）；字段走白名单，can_confirm/can_discard 由服务端判定，
global 域两个标志恒为假。
"""
import hashlib
import json
import time
from pathlib import Path

import pytest
import yaml

from server import auth, config


@pytest.fixture
def api(client_factory):
    with client_factory() as c:          # with 语义触发 lifespan（mock 模式装配）
        yield c


def _mk_user(username, role="user"):
    key = auth.add_user(username, role=role)
    assert key, f"创建用户 {username} 失败"
    return key


def _hdr(key):
    return {"Authorization": f"Bearer {key}"}


def _put_output(scope, name, content="产出内容"):
    d = Path(config.OUTPUTS_DIR) / scope
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(content, encoding="utf-8")
    return p


# ---------------------------------------------------------------- 产出文件

def test_outputs_list_is_domain_scoped(api):
    k1 = _mk_user("out-u1")
    k2 = _mk_user("out-u2")
    s1 = config.user_scope("out-u1")
    s2 = config.user_scope("out-u2")
    _put_output(s1, "report.md")
    _put_output(s2, "other.md")

    names1 = [i["name"] for i in api.get("/api/outputs", headers=_hdr(k1)).json()["outputs"]]
    # 相对名恒为「<域>/<文件名>」（与 /api/uploads 既有口径一致），
    # 但 user 只看到自己域内的条目——看不到 other.md 即隔离生效。
    assert names1 == [f"{s1}/report.md"]
    names2 = [i["name"] for i in api.get("/api/outputs", headers=_hdr(k2)).json()["outputs"]]
    assert names2 == [f"{s2}/other.md"]
    assert "other.md" not in " ".join(names1)


def test_outputs_list_global_view_has_scope_prefix(api):
    k_admin = _mk_user("out-admin", role="admin")
    s1 = config.user_scope("out-u3")
    _put_output(s1, "x.md")
    rows = api.get("/api/outputs", headers=_hdr(k_admin)).json()["outputs"]
    names = [r["name"] for r in rows]
    assert f"{s1}/x.md" in names, "全局视图相对名带 <域>/ 前缀"
    row = next(r for r in rows if r["name"] == f"{s1}/x.md")
    assert set(row) == {"name", "size", "mtime"}
    assert row["size"] > 0 and isinstance(row["mtime"], int)


def test_outputs_list_requires_identity(api):
    assert api.get("/api/outputs").status_code == 401


def test_outputs_have_no_delete_endpoint(api):
    """产出文件是交付物：不提供删除端点（DELETE 落到无匹配路由）。"""
    k1 = _mk_user("out-u4")
    _put_output(config.user_scope("out-u4"), "keep.md")
    r = api.delete("/api/outputs/keep.md", headers=_hdr(k1))
    assert r.status_code in (404, 405), r.status_code


# ---------------------------------------------------------------- 流程草稿

def _drafts_root():
    root = getattr(config, "ORCHESTRATION_DRAFTS_DIR", None)
    if root is None:
        root = Path(config.TOOL_WORKSPACE) / "orchestration_drafts"
    return Path(root)


def _definition(name):
    return {
        "name": name, "version": "1", "description": "文档生成流程",
        "roles": [
            {"id": "intake", "name": "受理", "prompt": "整理", "tools": ["calculator"]},
            {"id": "reviewer", "name": "审核", "prompt": "复核", "tools": []},
        ],
        "steps": [
            {"id": "intake", "role": "intake", "mode": "single"},
            {"id": "review", "role": "reviewer", "mode": "single", "inputs": ["intake"]},
        ],
    }


def _make_draft(*, username="alice", role="user", name="doc-flow",
                status="pending", scope=None, target_path="/srv/secret/target.yaml"):
    if scope is None:
        scope = config.user_scope(username) if role == "user" else "global"
    did = "drf-" + hashlib.sha256(
        f"{username}:{name}:{status}".encode()).hexdigest()[:12]
    raw = yaml.safe_dump(_definition(name), allow_unicode=True,
                         sort_keys=False).encode("utf-8")
    root = _drafts_root() / scope
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{did}.yaml").write_bytes(raw)
    meta = {
        "draft_id": did, "owner": username, "owner_role": role, "scope": scope,
        "source_path": f"uploads/{config.user_scope(username)}/制度.md",
        "source_sha256": "0" * 64, "source_chars": 42,
        "definition_name": name, "definition_version": "1",
        "definition_hash": hashlib.sha256(raw).hexdigest(),
        "status": status, "created_at": time.time(),
        "generation_notes": "按文档生成",
        "validation": {"status": "ok", "errors": []},
        "target_path": target_path,       # 服务端内部字段，不应透出
    }
    (root / f"{did}.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return {"draft_id": did, "scope": scope, "meta": meta}


def test_drafts_list_user_sees_only_own(api):
    mine = _make_draft(username="alice", role="user")
    _make_draft(username="bob", role="user")
    k = _mk_user("alice")
    rows = api.get("/api/orchestration-drafts", headers=_hdr(k)).json()["drafts"]
    ids = [r["draft_id"] for r in rows]
    assert ids == [mine["draft_id"]], "user 只列本域本人草稿"


def test_drafts_list_admin_sees_all_scopes(api):
    a = _make_draft(username="alice", role="user")
    b = _make_draft(username="bob", role="user")
    g = _make_draft(username="root", role="admin", scope="global")
    k = _mk_user("root-admin", role="admin")
    ids = {r["draft_id"] for r in
           api.get("/api/orchestration-drafts", headers=_hdr(k)).json()["drafts"]}
    assert {a["draft_id"], b["draft_id"], g["draft_id"]} <= ids


def test_drafts_list_flags_follow_server_permissions(api):
    mine = _make_draft(username="alice", role="user")
    others = _make_draft(username="bob", role="user")
    glob = _make_draft(username="root", role="admin", scope="global")
    k_alice = _mk_user("alice")
    own = {r["draft_id"]: r for r in
           api.get("/api/orchestration-drafts", headers=_hdr(k_alice)).json()["drafts"]}
    # 本人 pending：两个动作都允许
    assert own[mine["draft_id"]]["can_confirm"] is True
    assert own[mine["draft_id"]]["can_discard"] is True

    k = _mk_user("root-admin2", role="admin")
    rows = {r["draft_id"]: r for r in
            api.get("/api/orchestration-drafts", headers=_hdr(k)).json()["drafts"]}
    # 他人个人草稿：admin 只读
    assert rows[others["draft_id"]]["can_confirm"] is False
    assert rows[others["draft_id"]]["can_discard"] is False
    # global 域：确认/丢弃都必须走审批
    assert rows[glob["draft_id"]]["is_global"] is True
    assert rows[glob["draft_id"]]["can_confirm"] is False
    assert rows[glob["draft_id"]]["can_discard"] is False


def test_drafts_list_whitelists_fields(api):
    d = _make_draft(username="alice", role="user")
    k_other = _mk_user("alice-w")
    assert api.get("/api/orchestration-drafts",
                   headers=_hdr(k_other)).json()["drafts"] == []
    k = _mk_user("alice")
    rows = api.get("/api/orchestration-drafts", headers=_hdr(k)).json()["drafts"]
    row = rows[0]
    assert row["draft_id"] == d["draft_id"]
    assert "target_path" not in row, "服务端绝对路径不得透出"
    assert set(row) == {
        "draft_id", "owner", "owner_role", "scope", "definition_name",
        "definition_version", "status", "created_at", "confirmed_at",
        "discarded_at", "source_path", "is_global", "can_confirm", "can_discard",
    }


def test_drafts_list_requires_identity(api):
    assert api.get("/api/orchestration-drafts").status_code == 401
