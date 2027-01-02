"""知识库管理：包授权范围、使用侧可见性与按包视角模拟（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import yaml

from server import config, custom_tools, file_assets, kb_access, packs, packsign
from server.kb_admin.common import (
    SCOPE_KEYS, VALID_ROLES, KbAdminError, kb_home, valid_kb_name)
from server.kb_admin.store import _doc_list, _library_dirs, index_state

logger = logging.getLogger("server.kb_admin")


def _scope_of(pack: dict) -> dict:
    return {
        "name": pack.get("name", ""),
        "platform": bool(pack.get("platform")),
        "status": pack.get("status", ""),
        "enabled": bool(pack.get("enabled")),
        "allowed_roles": list(pack.get("allowed_roles") or []),
        "allowed_departments": list(pack.get("allowed_departments") or []),
        "knowledge_bases": list(pack.get("knowledge_bases") or []),
    }


def _yaml_scalar(value: str) -> str:
    """JSON 字符串是合法的 YAML 双引号标量（中文/冒号/井号均无需转义）。"""
    return json.dumps(value, ensure_ascii=False)


def set_yaml_list(text: str, key: str, values: list[str]) -> str:
    """在 pack.yaml 文本中替换/删除顶层列表键，保留其余行与注释（v0.79）。

    values 非空：替换整块（含内联写法与缩进续行）为规范块列表；键不存在则
    追加到文件末尾。values 为空：整块删除（键缺失 = 该维度不限制）。
    """
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}\s*:", line):
            start = i
            break
    if start is None:
        if not values:
            return text
        body = lines[:]
        while body and not body[-1].strip():
            body.pop()
        block = [f"{key}:"] + [f"  - {_yaml_scalar(v)}" for v in values]
        return "\n".join(body + [""] + block) + "\n"
    end = start + 1
    while end < len(lines):
        nxt = lines[end]
        if nxt.startswith((" ", "\t")) or not nxt.strip():
            end += 1
            continue
        break
    block_end = end
    while block_end > start + 1 and not lines[block_end - 1].strip():
        block_end -= 1
    replacement = ([f"{key}:"] + [f"  - {_yaml_scalar(v)}" for v in values]
                   if values else [])
    return "\n".join(lines[:start] + replacement + lines[block_end:]) + "\n"


def validate_scope(*, knowledge_bases: list[str] | None,
                   allowed_roles: list[str] | None,
                   allowed_departments: list[str] | None) -> dict:
    """校验并归一化三类授权字段；不合法抛 KbAdminError。"""
    out: dict = {}
    if knowledge_bases is not None:
        if not isinstance(knowledge_bases, list):
            raise KbAdminError("knowledge_bases 必须是库名列表")
        names = sorted({str(k).strip().lower() for k in knowledge_bases if str(k).strip()})
        bad = [k for k in names if not valid_kb_name(k)]
        if bad:
            raise KbAdminError(f"非法库名：{', '.join(bad)}")
        missing = [k for k in names if not (kb_home() / k).is_dir()]
        if missing:
            raise KbAdminError(
                f"知识库不存在：{', '.join(missing)}（请先在「知识库」页签新建）")
        out["knowledge_bases"] = names
    if allowed_roles is not None:
        if not isinstance(allowed_roles, list):
            raise KbAdminError("allowed_roles 必须是角色列表")
        roles = []
        for r in allowed_roles:
            r = str(r).strip()
            if r not in VALID_ROLES:
                raise KbAdminError(
                    f"非法角色「{r}」（合法值: {' / '.join(VALID_ROLES)}）")
            if r not in roles:
                roles.append(r)
        out["allowed_roles"] = sorted(roles, key=VALID_ROLES.index)
    if allowed_departments is not None:
        if not isinstance(allowed_departments, list):
            raise KbAdminError("allowed_departments 必须是部门列表")
        depts = []
        for d in allowed_departments:
            d = str(d).strip()
            if not d:
                continue
            if len(d) > 64 or any(ord(c) < 32 for c in d):
                raise KbAdminError("部门名非法（≤64 字、不含控制字符）")
            if d not in depts:
                depts.append(d)
        if len(depts) > 64:
            raise KbAdminError("部门数量过多（上限 64）")
        out["allowed_departments"] = sorted(depts)
    return out


def update_pack_scope(pack_name: str, *, knowledge_bases: list[str] | None = None,
                      allowed_roles: list[str] | None = None,
                      allowed_departments: list[str] | None = None) -> tuple[str, str]:
    """改写领域包 pack.yaml 的授权字段（文本级，保留注释与键序）。

    返回 (状态, 文案)，状态 ∈ ok / not_found / refused / invalid / error。
    写后校验：重新扫描包必须 status=ok，否则回滚原文。强制签名模式下自动重签。
    """
    name = (pack_name or "").strip().lower()
    info = {p["name"]: p for p in packs.list_packs()}.get(name)
    if info is None:
        return ("not_found", f"领域包「{pack_name}」不存在")
    if info.get("platform"):
        return ("refused", f"平台包「{name}」不提供授权编辑（跨领域基础能力，始终全角色可用）")
    try:
        clean = validate_scope(knowledge_bases=knowledge_bases,
                               allowed_roles=allowed_roles,
                               allowed_departments=allowed_departments)
    except KbAdminError as exc:
        return ("invalid", str(exc))
    if not clean:
        return ("invalid", "没有可更新的授权字段")
    pack_dir = config.PACKS_DIR / name
    manifest = pack_dir / "pack.yaml"
    if not manifest.is_file():
        return ("not_found", f"领域包「{pack_name}」的 pack.yaml 不存在")
    original = manifest.read_text(encoding="utf-8", errors="replace")
    text = original
    for key in SCOPE_KEYS:
        if key in clean:
            text = set_yaml_list(text, key, clean[key])
    # 写前自检：改写后必须仍是合法 YAML 且三字段与请求一致
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return ("error", "改写后的 pack.yaml 不是合法 YAML，已放弃写入")
    if not isinstance(data, dict):
        return ("error", "改写后的 pack.yaml 结构异常，已放弃写入")
    for key, values in clean.items():
        if list(data.get(key) or []) != values:
            return ("error", f"改写校验失败（{key}），已放弃写入")

    def _apply(body: str) -> None:
        file_assets.atomic_write_text(manifest, body)
        if packsign.is_enforced():
            packsign.sign_pack_files(pack_dir)
        packs.invalidate_scan_cache()

    _apply(text)
    after = {p["name"]: p for p in packs.list_packs()}.get(name)
    if after is None or after.get("status") != "ok":
        # 回滚：原文 + 原签名
        try:
            file_assets.atomic_write_text(manifest, original)
            packs.invalidate_scan_cache()
        except OSError:
            logger.warning("[kb] 授权回滚写盘失败：%s", name)
        reason = (after or {}).get("error") or "包校验未通过"
        return ("error", f"授权未生效：{reason}")
    signed = "（已自动重签）" if packsign.is_enforced() else ""
    summary = []
    if "knowledge_bases" in clean:
        summary.append("知识库=" + (",".join(clean["knowledge_bases"])))
    if "allowed_roles" in clean:
        summary.append("角色=" + (",".join(clean["allowed_roles"]) or "全部"))
    if "allowed_departments" in clean:
        summary.append("部门=" + (",".join(clean["allowed_departments"]) or "全部"))
    return ("ok", f"领域包「{name}」授权已更新：{'；'.join(summary)}{signed}")


def visible_libraries(role: str | None, department: str | None = None,
                      username: str | None = None) -> dict:
    """当前身份可见的知识库（v0.81）：非管理员的使用侧只读视图。

    判定完全复用 kb_access.kb_allowed（与 /api/kb/source 同一条链路），
    因此「控制台能看到」与「对话里检索工具能用」永远一致。
    返回的库不含文档清单与授权细节，只给库名、文档数、索引状态与声明包名。
    """
    all_packs = packs.list_packs()
    libs = []
    for lib_dir in _library_dirs():
        name = lib_dir.name
        if not kb_access.kb_allowed(name, role, department or "",
                                    packs_list=all_packs, username=username):
            continue
        declaring = [p for p in all_packs
                     if name in (p.get("knowledge_bases") or [])]
        active = [p for p in declaring if p.get("enabled")]
        index = index_state(lib_dir)
        meta = index.get("meta") or {}
        desc = next(((p.get("description") or "").strip()
                     for p in active if (p.get("description") or "").strip()), "")
        libs.append({
            "name": name,
            "doc_count": len(_doc_list(lib_dir)),
            "chunks": int(meta.get("n_chunks") or 0),
            "has_vec": bool(meta.get("has_vec")),
            "indexed": bool(index["exists"]),
            "stale": bool(index.get("stale")),
            "packs": [p["name"] for p in active] or [p["name"] for p in declaring],
            "description": desc or f"知识库「{name}」",
        })
    return {"libraries": libs, "count": len(libs)}


def _actor_recall_denied(kb: str, actor_username: str | None,
                         actor_role: str | None,
                         actor_department: str | None) -> bool:
    """actor 召回校验（v0.90 / PLAN 19.2）：未传 actor 或库未启用成员管理 → 放行；
    启用成员管理 → 以 kb_allowed 为准（成员行先行：active 放行 / removed 否决，
    无成员行回退包 RBAC，保留全局 admin 对声明库的既有预览视图）；查询异常
    fail-closed。对话包工具路径仍用更严格的 kb_recall_allowed（非成员一律拒绝）。"""
    if actor_role is None and actor_username is None:
        return False
    try:
        from server import kb_members
        managed = kb_members.has_members(kb)
    except Exception:
        return True
    if not managed:
        return False
    try:
        return not kb_access.kb_allowed(
            kb, actor_role, actor_department or "",
            username=actor_username or None)
    except Exception:
        return True


_ACTOR_DENIED = "知识库不存在或无权访问"


def _access_report(kb: str, role: str | None, department: str | None,
                   username: str | None = None) -> dict:
    """按包视角模拟 RBAC：逐声明包给出角色/部门两维判定与最终放行结果。

    与 kb_access.kb_allowed 同口径（多包 OR），但把中间结果摊开，
    用于回答「为什么这个身份能/不能检索这个库」。
    """
    if role is None:
        return {"mode": "open", "allowed": True, "packs": [],
                "reason": "开放模式（AUTH_ENABLED=false）：不做身份判定"}
    entries = []
    for pack in packs.enabled_packs():
        if kb not in (pack.get("knowledge_bases") or []):
            continue
        allowed_roles = list(pack.get("allowed_roles") or [])
        allowed_depts = list(pack.get("allowed_departments") or [])
        role_msg = custom_tools.pack_role_denied(
            pack.get("name", kb), allowed_roles, role=role)
        scope_msg = custom_tools.pack_scope_denied(
            pack.get("name", kb), allowed_roles, allowed_depts,
            role=role, department=department or "")
        entries.append({
            "pack": pack.get("name", ""),
            "allowed_roles": allowed_roles,
            "allowed_departments": allowed_depts,
            "role_denied": role_msg,
            "denied": scope_msg,
            "allowed": scope_msg is None,
        })
    allowed = any(e["allowed"] for e in entries)
    if not entries:
        reason = "没有任何启用的领域包声明该知识库"
    elif allowed:
        hits = [e["pack"] for e in entries if e["allowed"]]
        reason = "放行（" + "、".join(hits) + "）"
    else:
        reason = entries[0]["denied"] or "无权限"
    report = {"mode": "acl", "allowed": allowed, "packs": entries,
              "reason": reason}
    if username is not None:
        try:
            from server import kb_members
            report["member"] = kb_members.member_snapshot(kb, username)
        except Exception:
            report["member"] = {"managed": None, "state": "error", "role": None}
    return report
