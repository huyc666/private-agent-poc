"""企业连接器（PLAN 7.1）：声明式注册表 + 出站工具 + 入站触发。

设计要点（spec: docs/specs/7.1-enterprise-connectors.md）：
- 注册表是 CONNECTORS_DIR 下的 *.json，每个文件一个连接器；损坏/非法条目
  逐条跳过并告警，绝不影响其他连接器或服务启动（fail-open 于可用性，
  fail-closed 于安全校验）。
- type=http：主进程用 stdlib urllib 调 outbound.url，工具参数由 JSON 里的
  params 经 pydantic.create_model 生成 args_schema；执行前做连接器级
  角色/部门校验，可选审批门，调用后写审计。
- type=mcp：注册表只提供连接参数，工具由 agent.load_mcp_tools 逐 Server
  拉起（stdio / streamable_http）。
- 入站：POST /api/connectors/inbound/{name}，HMAC-SHA256 共享密钥 +
  时间戳窗口 + 常量时间比较；触发一轮 agent.stream_reply 并按需回调。

注意：MCP Server 是独立进程，取不到主进程的 contextvars 用户身份，
因此连接器级 RBAC 必须在主进程侧包装（guard_mcp_tool）。
"""
import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import approval, audit, auth, config, sessions, usage

logger = logging.getLogger(__name__)

NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
_PARAM_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TYPE_MAP = {"string": str, "integer": int, "number": float, "boolean": bool}
_MAX_RESPONSE_BYTES = 64 * 1024
_MAX_TOOL_RESULT = 4000

_cache: dict = {"sig": None, "items": []}


def invalidate_cache() -> None:
    _cache["sig"] = None
    _cache["items"] = []


def _entry_signature() -> tuple:
    base = Path(config.CONNECTORS_DIR)
    if not base.is_dir():
        return ()
    entries = []
    try:
        for f in base.iterdir():
            if f.is_file() and f.suffix == ".json":
                st = f.stat()
                entries.append((f.name, st.st_mtime, st.st_size))
    except OSError:
        return ()
    return tuple(sorted(entries))


def signature() -> tuple:
    """注册表内容签名（文件名 + mtime + size）：并入 Agent 热重载检测。"""
    return _entry_signature()


def _norm_dept(value: str | None) -> str:
    return (value or "").strip().casefold()


def _check_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _normalize_command(cmd: str) -> str:
    if not cmd:
        return sys.executable
    if cmd.strip().lower() in ("python", "python3", "py"):
        return sys.executable
    return cmd


def _resolve_args(args) -> list:
    out = []
    for a in args or []:
        s = str(a)
        if s.endswith(".py") and not os.path.isabs(s):
            out.append(str(config.PROJECT_ROOT / s))
        else:
            out.append(s)
    return out


def _normalize_tools(raw) -> list:
    tools = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or not _PARAM_PATTERN.match(name):
            logger.warning(f"[connectors] 工具名非法，跳过: {name!r}")
            continue
        params = {}
        bad = False
        for pname, spec in (item.get("params") or {}).items():
            if not isinstance(spec, dict) or not _PARAM_PATTERN.match(str(pname)):
                bad = True
                break
            ptype = str(spec.get("type") or "string")
            if ptype not in _TYPE_MAP:
                bad = True
                break
            params[str(pname)] = spec
        if bad:
            logger.warning(f"[connectors] 工具「{name}」参数定义非法，跳过")
            continue
        tools.append({
            "name": name,
            "description": str(item.get("description") or name),
            "params": params,
            "approval": bool(item.get("approval")),
        })
    return tools


def _load_one(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning(f"[connectors] 配置文件损坏，跳过 {path.name}: {e}")
        return None
    if not isinstance(raw, dict):
        logger.warning(f"[connectors] 配置不是 JSON 对象，跳过 {path.name}")
        return None
    name = str(raw.get("name") or "").strip()
    if not NAME_PATTERN.match(name):
        logger.warning(f"[connectors] name 非法，跳过 {path.name}: {name!r}")
        return None
    if path.stem != name:
        logger.warning(f"[connectors] name 与文件名不一致，跳过 {path.name}")
        return None
    ctype = str(raw.get("type") or "").strip().lower()
    if ctype not in ("http", "mcp"):
        logger.warning(f"[connectors] type 非法，跳过 {path.name}: {ctype!r}")
        return None
    conn = {
        "name": name,
        "type": ctype,
        "enabled": bool(raw.get("enabled")),
        "description": str(raw.get("description") or ""),
        "allowed_roles": [str(r) for r in (raw.get("allowed_roles") or [])],
        "allowed_departments": [str(d) for d in (raw.get("allowed_departments") or [])],
        "outbound": raw.get("outbound") if isinstance(raw.get("outbound"), dict) else {},
        "inbound": raw.get("inbound") if isinstance(raw.get("inbound"), dict) else {},
        "tools": _normalize_tools(raw.get("tools")),
        "transport": str(raw.get("transport") or "stdio").strip().lower(),
        "command": str(raw.get("command") or ""),
        "args": raw.get("args") if isinstance(raw.get("args"), list) else [],
        "env": raw.get("env") if isinstance(raw.get("env"), dict) else {},
        "url": str(raw.get("url") or ""),
        "headers": raw.get("headers") if isinstance(raw.get("headers"), dict) else {},
    }
    if conn["outbound"].get("url") and not _check_url(str(conn["outbound"]["url"])):
        logger.warning(f"[connectors] outbound.url 非法，已忽略 {path.name}")
        conn["outbound"] = {}
    if ctype == "mcp":
        if conn["transport"] not in ("stdio", "streamable_http"):
            logger.warning(f"[connectors] mcp transport 非法，跳过 {path.name}")
            return None
        if conn["transport"] == "stdio" and not conn["command"]:
            logger.warning(f"[connectors] stdio 连接器缺 command，跳过 {path.name}")
            return None
        if conn["transport"] == "streamable_http" and not _check_url(conn["url"]):
            logger.warning(f"[connectors] streamable_http 连接器 url 非法，跳过 {path.name}")
            return None
    return conn


def scan() -> list:
    """扫描注册表；条目集签名一致时复用缓存。"""
    sig = _entry_signature()
    if sig == _cache["sig"]:
        return list(_cache["items"])
    items = []
    base = Path(config.CONNECTORS_DIR)
    for name, _mtime, _size in sig:
        conn = _load_one(base / name)
        if conn is not None:
            items.append(conn)
    _cache["sig"] = sig
    _cache["items"] = items
    return list(items)


def list_connectors() -> list:
    """只读视图（脱敏）：供 /api/connectors 与健康检查使用。"""
    return [{
        "name": c["name"],
        "type": c["type"],
        "enabled": c["enabled"],
        "description": c["description"],
        "allowed_roles": c["allowed_roles"],
        "allowed_departments": c["allowed_departments"],
        "tools": [t["name"] for t in c["tools"]],
        "inbound": bool((c.get("inbound") or {}).get("enabled")),
    } for c in scan()]


def get(name: str) -> dict | None:
    for c in scan():
        if c["name"] == name:
            return c
    return None


def enabled() -> list:
    if not config.CONNECTORS_ENABLED:
        return []
    return [c for c in scan() if c["enabled"]]


def mcp_servers() -> dict:
    """type=mcp 的连接器 → MultiServerMCPClient 的 server 配置。"""
    servers = {}
    for c in enabled():
        if c["type"] != "mcp":
            continue
        if c["transport"] == "streamable_http":
            cfg = {"transport": "streamable_http", "url": c["url"]}
            if c["headers"]:
                cfg["headers"] = {str(k): str(v) for k, v in c["headers"].items()}
        else:
            env = {**os.environ}
            env.update({str(k): str(v) for k, v in c["env"].items()})
            cfg = {
                "transport": "stdio",
                "command": _normalize_command(c["command"]),
                "args": _resolve_args(c["args"]),
                "env": env,
            }
        servers[c["name"]] = cfg
    return servers


# ---------------------------------------------------------------- 执行侧 RBAC

def _scope_denied(conn: dict, role: str | None = None,
                  department: str | None = None) -> str | None:
    """连接器级角色/部门双维校验（两维 AND，语义对齐 pack_scope_denied）。"""
    roles = conn.get("allowed_roles") or []
    depts = conn.get("allowed_departments") or []
    if role is None:
        role = auth.current_role()
    if role == "admin":
        return None
    if roles and role not in roles:
        return (f"连接器「{conn['name']}」仅限 {'、'.join(roles)} 角色使用，"
                "当前身份无权限调用")
    if not depts:
        return None
    if department is None:
        department = auth.current_department()
    norm = _norm_dept(department)
    if norm and norm in {_norm_dept(d) for d in depts}:
        return None
    return (f"连接器「{conn['name']}」仅限 {'、'.join(depts)} 部门使用，"
            "当前身份无权限调用")


def guard_mcp_tool(tool, conn: dict):
    """MCP 工具执行前校验（MCP 子进程拿不到 contextvars 身份，须主进程包装）。"""
    if tool is None or not (conn.get("allowed_roles") or conn.get("allowed_departments")):
        return tool
    if getattr(tool, "coroutine", None) is not None:
        orig_coro = tool.coroutine

        async def _guarded_async(*args, **kwargs):
            denied = _scope_denied(conn)
            if denied:
                return denied
            return await orig_coro(*args, **kwargs)

        tool.coroutine = _guarded_async
    if getattr(tool, "func", None) is not None:
        orig = tool.func

        def _guarded(*args, **kwargs):
            denied = _scope_denied(conn)
            if denied:
                return denied
            return orig(*args, **kwargs)

        tool.func = _guarded
    return tool


# ---------------------------------------------------------------- HTTP 出站

def _post_json(conn: dict, payload: dict, event: str = "") -> str:
    out = conn.get("outbound") or {}
    url = str(out.get("url") or "")
    if not _check_url(url):
        return f"连接器「{conn['name']}」未配置可用的出站地址"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    headers.update({str(k): str(v) for k, v in (out.get("headers") or {}).items()})
    if event:
        headers["X-PAP-Connector-Event"] = event
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    timeout = float(out.get("timeout") or config.CONNECTOR_TIMEOUT)
    req = Request(url, data=data, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_RESPONSE_BYTES:
                raw = raw[:_MAX_RESPONSE_BYTES]
            text = raw.decode("utf-8", errors="replace").strip()
            return text[:_MAX_TOOL_RESULT] or "连接器已接收请求"
    except Exception as e:
        logger.warning(f"[connectors] 出站调用失败 {conn['name']}: {type(e).__name__}: {e}")
        return f"连接器调用失败（{type(e).__name__}），请稍后重试或联系管理员"


def _build_args_model(tool_name: str, params: dict):
    from pydantic import Field, create_model

    fields = {}
    for pname, spec in params.items():
        ptype = _TYPE_MAP.get(str(spec.get("type") or "string"), str)
        desc = str(spec.get("description") or "")
        if "default" in spec:
            fields[pname] = (ptype, Field(default=spec["default"], description=desc))
        else:
            fields[pname] = (ptype, Field(..., description=desc))
    return create_model(f"{tool_name}_args", **fields)


def _execute_http_tool(conn: dict, tcfg: dict, kwargs: dict) -> str:
    denied = _scope_denied(conn)
    if denied:
        return denied
    actor = usage.current_user.get() or "anonymous"
    role = auth.current_role()

    def _do() -> str:
        payload = {"connector": conn["name"], "tool": tcfg["name"], **kwargs}
        return _post_json(conn, payload)

    if tcfg.get("approval"):
        result = approval.require_approval(
            tcfg["name"], kwargs, f"连接器「{conn['name']}」调用", _do)
    else:
        result = _do()
    try:
        audit.log(actor, role, f"连接器调用 {tcfg['name']}",
                  conn["name"], json.dumps(kwargs, ensure_ascii=False)[:200])
    except Exception:
        pass
    return result


def http_tools() -> list:
    """把 type=http 连接器声明的工具构建为 LangChain StructuredTool。"""
    from langchain_core.tools import StructuredTool

    tools = []
    for c in enabled():
        if c["type"] != "http":
            continue
        for tcfg in c["tools"]:
            try:
                schema = _build_args_model(tcfg["name"], tcfg["params"])
            except Exception as e:
                logger.warning(f"[connectors] 工具「{tcfg['name']}」schema 构建失败: {e}")
                continue

            async def _run(_conn=c, _tcfg=tcfg, **kwargs):
                return await asyncio.to_thread(_execute_http_tool, _conn, _tcfg, kwargs)

            tools.append(StructuredTool.from_function(
                coroutine=_run, name=tcfg["name"],
                description=tcfg["description"], args_schema=schema))
    return tools


# ---------------------------------------------------------------- 入站

def verify_inbound(conn: dict, timestamp: str, signature: str,
                   body: bytes) -> str | None:
    """返回 None=通过；否则返回错误类别：secret / timestamp / signature。"""
    inbound = conn.get("inbound") or {}
    secret_env = str(inbound.get("secret_env") or "")
    secret = os.environ.get(secret_env, "") if secret_env else ""
    if not secret:
        return "secret"
    try:
        ts = int(str(timestamp).strip())
    except (TypeError, ValueError):
        return "timestamp"
    if abs(time.time() - ts) > config.CONNECTOR_INBOUND_WINDOW:
        return "timestamp"
    sig = str(signature or "").strip().lower()
    if sig.startswith("sha256="):
        sig = sig[7:]
    expect = hmac.new(secret.encode("utf-8"),
                      f"{ts}\n".encode("utf-8") + body,
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, sig):
        return "signature"
    return None


def send_callback(conn: dict, payload: dict) -> None:
    """入站回复回调（失败只告警，不影响已生成的对话结果）。"""
    if not (conn.get("inbound") or {}).get("reply"):
        return
    _post_json(conn, payload, event="reply")


async def deliver_inbound(name: str, text: str, session_id: str = "",
                          user: str = "") -> dict:
    """把外部消息作为一轮用户对话送入 Agent，返回回复文本。

    复用 chat 端点的会话串行化与代际栅栏：session_lock + SessionLease +
    fence_value + append_fenced；审批中断立即终止（不自动批准）。
    """
    from . import agent, db, limits, session_lock

    conn = get(name)
    if conn is None or not conn["enabled"]:
        return {"status": "error", "error": "连接器不存在或未启用"}
    inbound = conn.get("inbound") or {}
    if not inbound.get("enabled"):
        return {"status": "error", "error": "连接器未开启入站"}
    role = str(inbound.get("role") or "user")
    department = str(inbound.get("department") or "")
    denied = _scope_denied(conn, role=role, department=department)
    if denied:
        return {"status": "error", "error": denied}
    if len(text) > config.CHAT_MAX_MESSAGE_CHARS:
        return {
            "status": "error",
            "error": "消息过长，请缩短后重试或使用文件上传",
            "code": "message_too_long",
            "http_status": 400,
        }

    sid = session_id.strip()[:64] or \
        f"{inbound.get('session_prefix') or 'conn'}-{secrets.token_hex(6)}"
    # 入站会话一律挂在连接器命名空间下：外部系统无法用 user 字段冒认平台
    # 账号去读写他人会话（即便持有共享密钥，也只能碰自己命名空间里的会话）。
    owner = f"connector:{name}"
    if user.strip():
        owner = f"{owner}:{user.strip()}"[:64]
    try:
        await asyncio.to_thread(limits.check_quota, owner)
    except limits.QuotaExceeded:
        return {
            "status": "error",
            "error": "费用配额已用尽，请联系管理员",
            "code": "quota_exceeded",
            "http_status": 429,
        }
    except db.DatabaseUnavailable:
        return {
            "status": "error",
            "error": "service_unavailable",
            "code": "service_unavailable",
            "http_status": 503,
        }
    run_id = f"conn-{secrets.token_hex(6)}"
    slot_lease = limits.SlotLease(owner, run_id)
    try:
        await slot_lease.__aenter__()
    except limits.ConcurrencyLimit:
        return {
            "status": "error",
            "error": "当前请求过多，请稍后重试",
            "code": "concurrency_limit",
            "http_status": 429,
        }
    except db.DatabaseUnavailable:
        return {
            "status": "error",
            "error": "service_unavailable",
            "code": "service_unavailable",
            "http_status": 503,
        }
    try:
        return await _deliver_inbound_with_slot(
            name, conn, text, sid, owner, role, department, run_id)
    finally:
        await slot_lease.__aexit__(None, None, None)


async def _deliver_inbound_with_slot(
        name: str, conn: dict, text: str, sid: str, owner: str, role: str,
        department: str, run_id: str) -> dict:
    from . import agent, session_lock

    verdict = sessions.register_session(sid, owner)
    if verdict == "deleted":
        return {"status": "error", "error": "会话已删除"}
    if verdict == "taken":
        meta = sessions.get_meta(sid)
        if (meta or {}).get("owner_id") != owner:
            return {"status": "error", "error": "会话归属冲突"}

    identity = usage.Identity(username=owner, role=role,
                              department=department, auth_source="connector")
    collected: list[str] = []
    approval_id = ""
    status = "ok"
    try:
        async with asyncio.timeout(config.CONNECTOR_INBOUND_TIMEOUT):
            async with agent.session_lock(sid):
                lease = session_lock.SessionLease(sid, f"{run_id}@{os.getpid()}")
                try:
                    await lease.__aenter__()
                except session_lock.LeaseTimeout as e:
                    return {"status": "error", "error": str(e)}
                try:
                    gen = await asyncio.to_thread(sessions.fence_value, sid)
                    if gen is None:
                        return {"status": "error", "error": "会话已删除"}
                    # 与 chat 路径同口径：挂起中的审批现场不能被新消息覆盖
                    # （v0.35.0 起挂起窗口从 120s 拉长到 APPROVAL_TTL，风险面变大）。
                    if await asyncio.to_thread(approval.has_open_approval, sid):
                        return {"status": "error",
                                "error": "本会话有未完成的审批操作，请先处理后再发送"}
                    ok = await asyncio.to_thread(
                        sessions.append_fenced, sid, gen, owner, "user", text)
                    if not ok:
                        return {"status": "error", "error": "会话已删除"}
                    async with contextlib.aclosing(agent.stream_reply(
                            [{"role": "user", "content": text}],
                            session_id=sid, user_id=owner, run_id=run_id,
                            generation=gen, identity=identity)) as agen:
                        async for ev in agen:
                            if lease.lost:
                                status = "error"
                                break
                            if ev["type"] == "token":
                                collected.append(ev["content"])
                            elif ev["type"] in ("approval_required", "approval_pending"):
                                approval_id = str(ev.get("approval_id") or "")
                                status = "approval_pending"
                                break
                            elif ev["type"] == "error":
                                status = "error"
                                collected.append(str(ev.get("content") or ""))
                                break
                    reply = "".join(collected).strip()
                    if status == "ok" and reply:
                        await asyncio.to_thread(
                            sessions.append_fenced, sid, gen, owner,
                            "assistant", reply)
                finally:
                    await lease.__aexit__()
    except TimeoutError:
        return {"status": "error", "error": "连接器入站处理超时"}
    except Exception as e:
        logger.warning(f"[connectors] 入站处理失败 {name}: {type(e).__name__}: {e}")
        return {"status": "error", "error": "入站处理失败"}

    reply = "".join(collected).strip()
    result = {"status": status, "session_id": sid, "reply": reply}
    if approval_id:
        result["approval_id"] = approval_id
    if status == "ok":
        await asyncio.to_thread(
            send_callback, conn,
            {"connector": name, "session_id": sid, "text": text, "reply": reply})
    return result
