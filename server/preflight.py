"""生产就绪自检（Production Preflight，v0.30.0，spec：
docs/specs/production-preflight-v0.30.0.md）。

设计要点：
- **只读**：不写 .env、不签包、不启停容器、不改任何运行时配置；
- 纯函数 + 现有模块的只读查询面（packs / connectors / auth / sandbox_build /
  packsig / errorlog 配置），不新增运行时状态；
- 网络探测统一 2 秒超时、异常吞掉转成 fail/skip，绝不抛出；
- 不输出密钥值：只报「已配置 / 未配置」，URL 去掉 userinfo 与 query。

CLI：`python tools/preflight.py [--json] [--strict] [--skip-network]`
HTTP：`POST /api/admin/preflight`（admin 专属，写审计）
"""
import hashlib
import importlib.util
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from . import (auth, config, connectors, custom_tools, packs, packsign,
               sandbox_build)

NETWORK_TIMEOUT = 2.0
_GATEWAY_CONFIG = config.PROJECT_ROOT / "gateway" / "litellm_config.yaml"
_REPO_ROOT = config.PROJECT_ROOT
_GATEWAY_DEFAULT_KEY = "sk-poc-gateway"


# ---------------------------------------------------------------- 结果模型

def _item(cid: str, group: str, level: str, status: str, title: str,
          detail: str = "", hint: str = "") -> dict:
    return {"id": cid, "group": group, "level": level, "status": status,
            "title": title, "detail": detail, "hint": hint}


def _pass(cid, group, level, title, detail="", hint="") -> dict:
    return _item(cid, group, level, "pass", title, detail, hint)


def _warn(cid, group, title, detail="", hint="") -> dict:
    return _item(cid, group, "warn", "warn", title, detail, hint)


def _fail(cid, group, title, detail="", hint="") -> dict:
    return _item(cid, group, "fail", "fail", title, detail, hint)


def _skip(cid, group, level, title, detail="", hint="") -> dict:
    return _item(cid, group, level, "skip", title, detail, hint)


# ---------------------------------------------------------------- 小工具

def _safe_url(url: str) -> str:
    """去掉 userinfo 与 query，避免把凭据写进自检结果。"""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def _http(url: str, method: str = "GET", body: bytes | None = None,
          headers: dict | None = None) -> tuple[int, bytes]:
    """发起一次探测请求，返回 (状态码, 响应体)。HTTP 错误按状态码返回。"""
    req = urllib.request.Request(url, data=body, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=NETWORK_TIMEOUT) as resp:
            return int(resp.status), resp.read(65536)
    except urllib.error.HTTPError as e:
        return int(e.code), b""


def _gateway_config() -> dict:
    if not _GATEWAY_CONFIG.is_file():
        return {}
    try:
        import yaml

        data = yaml.safe_load(_GATEWAY_CONFIG.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 配置文件坏了按「无网关配置」处理
        return {}


def _gateway_in_use() -> bool:
    """LLM_BASE_URL 是否指向本地 LiteLLM 网关（默认端口 4000）。"""
    try:
        parts = urlsplit(config.LLM_BASE_URL or "")
    except ValueError:
        return False
    return parts.port == 4000


# ---------------------------------------------------------------- 检查项

def _check_llm_mock(network: bool) -> dict:
    if config.MOCK_LLM:
        return _fail("llm.mock", "模型", "Mock 模式已开启（不调用真实模型）",
                     "MOCK_LLM=true", "生产必须设置 MOCK_LLM=false 并配置真实模型")
    return _pass("llm.mock", "模型", "fail", "已关闭 Mock 模式",
                 f"MOCK_LLM=false · {config.MODEL_NAME}")


def _check_llm_base_url(network: bool) -> dict:
    url = (config.LLM_BASE_URL or "").strip()
    if not url:
        return _fail("llm.base_url", "模型", "LLM_BASE_URL 为空",
                     hint="指向 vLLM（:8000/v1）或 LiteLLM 网关（:4000/v1）")
    shown = _safe_url(url)
    if not shown:
        return _fail("llm.base_url", "模型", "LLM_BASE_URL 不是合法 URL",
                     url[:120], "形如 http://<GPU机器>:8000/v1")
    return _pass("llm.base_url", "模型", "fail", "LLM_BASE_URL 已配置", shown)


def _check_llm_context_window(network: bool) -> dict:
    model = (config.MODEL_NAME or "").lower()
    tokens = int(config.CONTEXT_MAX_TOKENS or 0)
    if tokens <= 0:
        return _fail("llm.context_window", "模型", "CONTEXT_MAX_TOKENS 非法",
                     str(config.CONTEXT_MAX_TOKENS), "按模型真实上下文窗口设置")
    if "deepseek" in model and tokens <= 32768:
        return _warn("llm.context_window", "模型",
                     "长上下文模型仍按 32K 压缩阈值运行",
                     f"{config.MODEL_NAME} · CONTEXT_MAX_TOKENS={tokens}",
                     "DeepSeek 类模型上下文更大，建议上调 CONTEXT_MAX_TOKENS")
    return _pass("llm.context_window", "模型", "warn",
                 "上下文窗口配置合理",
                 f"{config.MODEL_NAME} · CONTEXT_MAX_TOKENS={tokens}")


def _check_llm_reachable(network: bool) -> dict:
    if not network:
        return _skip("llm.reachable", "模型", "warn", "跳过模型连通性探测",
                     hint="--skip-network / skip_network=true")
    url = _safe_url(config.LLM_BASE_URL)
    if not url:
        return _skip("llm.reachable", "模型", "warn", "无可用 LLM_BASE_URL")
    headers = {"Accept": "application/json"}
    if config.LLM_API_KEY and config.LLM_API_KEY != "EMPTY":
        headers["Authorization"] = f"Bearer {config.LLM_API_KEY}"
    try:
        status, _ = _http(url.rstrip("/") + "/models", headers=headers)
    except Exception as e:  # noqa: BLE001 - 探测失败不算检查器崩溃
        return _warn("llm.reachable", "模型", "模型端点不可达",
                     f"{url}（{type(e).__name__}）",
                     "确认模型服务已启动、端口与网络策略放通")
    if 200 <= status < 300:
        return _pass("llm.reachable", "模型", "warn", "模型端点可达",
                     f"{url} · HTTP {status}")
    return _warn("llm.reachable", "模型", "模型端点返回非 2xx",
                 f"{url} · HTTP {status}",
                 "检查模型服务状态与鉴权配置")


def _check_auth_enabled(network: bool) -> dict:
    if config.AUTH_ENABLED:
        return _pass("auth.enabled", "认证", "fail", "认证已开启",
                     f"AUTH_TOKEN_TTL_HOURS={config.AUTH_TOKEN_TTL_HOURS:g}")
    if config.MOCK_LLM:
        return _warn("auth.enabled", "认证", "Mock 模式未开启认证",
                     "AUTH_ENABLED=false", "仅开发期可接受；真实模型必须开启认证")
    return _fail("auth.enabled", "认证", "真实模型下认证被关闭",
                 "AUTH_ENABLED=false", "所有 /api/* 将无身份校验，必须置 true")


def _check_auth_admin_exists(network: bool) -> dict:
    try:
        users = auth.list_users()
    except Exception as e:  # noqa: BLE001 - 用户库不可读时报失败而非崩溃
        return _fail("auth.admin_exists", "认证", "无法读取用户表",
                     f"{type(e).__name__}", "检查 STATE_DB / 数据库连通性")
    admins = [u for u in users if u.get("role") == "admin" and not u.get("revoked")]
    if admins:
        return _pass("auth.admin_exists", "认证", "fail", "存在可用管理员账号",
                     f"{len(admins)} 个 admin · {admins[0]['username']}")
    return _fail("auth.admin_exists", "认证", "没有可用管理员账号",
                 f"共 {len(users)} 个用户", "用 manage_users.py add <名> --role admin 建管理员")


def _check_auth_bootstrap_admin(network: bool) -> dict:
    name = (config.AUTH_BOOTSTRAP_ADMIN or "").strip()
    if name:
        return _warn("auth.bootstrap_admin", "认证", "引导管理员变量仍保留",
                     f"AUTH_BOOTSTRAP_ADMIN={name}",
                     "引导完成后清空该变量，避免误建账号")
    return _pass("auth.bootstrap_admin", "认证", "warn", "未保留引导管理员变量")


def _check_auth_cookie_secure(network: bool) -> dict:
    if not config.AUTH_ENABLED:
        return _skip("auth.cookie_secure", "认证", "fail", "认证未开启，Cookie 不适用")
    if config.AUTH_COOKIE_SECURE:
        return _pass("auth.cookie_secure", "认证", "fail", "登录 Cookie 已启用 Secure")
    return _fail("auth.cookie_secure", "认证", "登录 Cookie 未启用 Secure",
                 "AUTH_COOKIE_SECURE=false",
                 "置于 HTTPS 反向代理之后并设 AUTH_COOKIE_SECURE=true")


def _check_auth_sso_whitelist(network: bool) -> dict:
    header = (config.AUTH_IDENTITY_HEADER or "").strip()
    allow = (config.AUTH_PROXY_ALLOWED_IPS or "").strip()
    if header and not allow:
        return _fail("auth.sso_whitelist", "认证",
                     "配置了 SSO 身份头但未配置受信代理白名单",
                     f"AUTH_IDENTITY_HEADER={header}",
                     "身份头会 fail-closed 失效；补 AUTH_PROXY_ALLOWED_IPS")
    if allow and not header:
        return _warn("auth.sso_whitelist", "认证",
                     "配置了代理白名单但未启用 SSO 身份头",
                     f"AUTH_PROXY_ALLOWED_IPS={allow}",
                     "如不使用 SSO 可清空白名单")
    if header and allow:
        return _pass("auth.sso_whitelist", "认证", "fail", "SSO 身份头与白名单齐备",
                     f"{header} · {allow}")
    return _pass("auth.sso_whitelist", "认证", "fail", "未使用 SSO 身份头")


def _check_auth_dept_header(network: bool) -> dict:
    dept = (config.AUTH_IDENTITY_DEPARTMENT_HEADER or "").strip()
    header = (config.AUTH_IDENTITY_HEADER or "").strip()
    if dept and not header:
        return _fail("auth.dept_header", "认证",
                     "配置了部门头但未配置身份头",
                     f"AUTH_IDENTITY_DEPARTMENT_HEADER={dept}",
                     "部门头依附身份头生效，需同时配置 AUTH_IDENTITY_HEADER")
    if dept:
        return _pass("auth.dept_header", "认证", "fail", "SSO 部门头已配置", dept)
    return _pass("auth.dept_header", "认证", "fail", "未使用 SSO 部门头")


def _check_pack_signing(network: bool) -> dict:
    if packsign.is_enforced():
        return _pass("secrets.pack_signing", "密钥", "fail", "包签名强制模式已启用")
    return _fail("secrets.pack_signing", "密钥", "未配置包签名密钥",
                 "PACK_SIGNING_KEY 为空（开放信任模式）",
                 "生产必须配置随机密钥并给全部包签名")


def _check_sandbox_token(network: bool) -> dict:
    if not config.SANDBOX_URL:
        return _skip("secrets.sandbox_token", "密钥", "fail", "未配置沙箱，令牌不适用")
    if config.SANDBOX_AUTH_TOKEN:
        return _pass("secrets.sandbox_token", "密钥", "fail", "沙箱共享令牌已配置")
    return _fail("secrets.sandbox_token", "密钥", "沙箱未配置共享令牌",
                 "SANDBOX_URL 已配置但 SANDBOX_AUTH_TOKEN 为空",
                 "生成随机值并与 docker-compose.sandbox.yml 保持一致")


def _check_gateway_master_key(network: bool) -> dict:
    data = _gateway_config()
    if not data:
        return _skip("secrets.gateway_master_key", "密钥", "fail",
                     "未找到网关配置，跳过", str(_GATEWAY_CONFIG))
    master = str((data.get("general_settings") or {}).get("master_key") or "")
    if not master:
        return _fail("secrets.gateway_master_key", "密钥",
                     "网关未配置 master_key", "general_settings.master_key 为空",
                     "生产必须配置随机 master key，并同步 .env 的 LLM_API_KEY")
    if master == _GATEWAY_DEFAULT_KEY:
        return _fail("secrets.gateway_master_key", "密钥",
                     "网关仍使用 POC 默认 master key",
                     f"master_key={_GATEWAY_DEFAULT_KEY}",
                     "生成随机密钥并同步 .env 的 LLM_API_KEY")
    return _pass("secrets.gateway_master_key", "密钥", "fail",
                 "网关 master key 已替换默认值")


def _check_residual_deepseek_key(network: bool) -> dict:
    value = os.environ.get("DEEPSEEK_API_KEY", "")
    if value.strip():
        return _fail("residual.deepseek_key", "密钥",
                     "环境中存在开发期 DeepSeek 密钥",
                     "DEEPSEEK_API_KEY 已设置（不显示值）",
                     "生产部署移除该变量，改用自建模型")
    return _pass("residual.deepseek_key", "密钥", "fail", "无开发期云端密钥残留")


def _check_gateway_fallback(network: bool) -> dict:
    data = _gateway_config()
    if not data:
        return _skip("residual.gateway_fallback", "密钥", "warn", "未找到网关配置")
    names = [str((m or {}).get("model_name") or "")
             for m in (data.get("model_list") or []) if isinstance(m, dict)]
    fallbacks = (data.get("router_settings") or {}).get("fallbacks") or []
    cloud = [n for n in names if "deepseek" in n.lower() or "gpt" in n.lower()]
    if cloud or fallbacks:
        return _fail("residual.gateway_fallback", "密钥",
                     "网关配置含云端模型或回退链",
                     f"模型：{', '.join(cloud) or '—'} · fallbacks={len(fallbacks)}",
                     "生产应删除云端模型与回退链，仅保留已批准的自建模型")
    return _pass("residual.gateway_fallback", "密钥", "fail",
                 "网关仅含自建模型，无云端回退")


def _check_packs_status(network: bool) -> dict:
    try:
        scanned = packs.scan_packs()
    except Exception as e:  # noqa: BLE001
        return _fail("packs.status", "领域包", "包扫描失败",
                     f"{type(e).__name__}", "检查 PACKS_DIR 权限与包清单")
    broken = [p["name"] for p in scanned
              if p["status"] != "ok" and packs.is_enabled(p)]
    if broken:
        detail = "、".join(broken[:5]) + ("…" if len(broken) > 5 else "")
        return _fail("packs.status", "领域包", "启用的领域包不可用", detail,
                     "查看 /api/admin/packs 的 error 字段逐项修复")
    enabled = [p for p in scanned if p["status"] == "ok" and packs.is_enabled(p)]
    return _pass("packs.status", "领域包", "fail", "全部启用包状态正常",
                 f"{len(enabled)} 个启用 / 共 {len(scanned)} 个")


def _check_packs_trust(network: bool) -> dict:
    if not packsign.is_enforced():
        return _skip("packs.trust", "领域包", "fail", "未启用强制验签",
                     hint="见 secrets.pack_signing")
    scanned = packs.scan_packs()
    bad = [p["name"] for p in scanned
           if packs.is_enabled(p) and p.get("trust") != "signed"]
    if bad:
        return _fail("packs.trust", "领域包", "启用包未通过签名校验",
                     "、".join(bad[:5]), "用 tools/sign_pack.py 重新签名")
    return _pass("packs.trust", "领域包", "fail", "全部启用包签名有效")


def _check_packs_platform(network: bool) -> dict:
    scanned = packs.scan_packs()
    platform = [p["name"] for p in scanned
                if p.get("platform") and p["status"] == "ok"]
    if platform:
        return _pass("packs.platform", "领域包", "warn", "存在平台包",
                     "、".join(platform))
    return _warn("packs.platform", "领域包", "没有可用的平台包",
                 hint="平台包提供通用知识库，缺失时问答能力受限")


def _check_sandbox_reachable(network: bool) -> dict:
    url = _safe_url(config.SANDBOX_URL)
    if not url:
        return _skip("sandbox.reachable", "沙箱", "fail", "未配置沙箱")
    if not network:
        return _skip("sandbox.reachable", "沙箱", "fail", "跳过沙箱连通性探测",
                     hint="--skip-network / skip_network=true")
    try:
        status, _ = _http(url.rstrip("/") + "/health")
    except Exception as e:  # noqa: BLE001
        return _fail("sandbox.reachable", "沙箱", "沙箱不可达",
                     f"{url}（{type(e).__name__}）",
                     "docker compose -f docker/docker-compose.sandbox.yml up -d")
    if 200 <= status < 300:
        return _pass("sandbox.reachable", "沙箱", "fail", "沙箱可达",
                     f"{url} · HTTP {status}")
    return _fail("sandbox.reachable", "沙箱", "沙箱健康检查失败",
                 f"{url} · HTTP {status}", "查看容器日志与端口映射")


def _check_sandbox_auth(network: bool) -> dict:
    url = _safe_url(config.SANDBOX_URL)
    if not url:
        return _skip("sandbox.auth", "沙箱", "fail", "未配置沙箱")
    if not network:
        return _skip("sandbox.auth", "沙箱", "fail", "跳过沙箱鉴权探测")
    body = json.dumps({"code": "print(1)"}).encode("utf-8")
    try:
        status, _ = _http(url.rstrip("/") + "/run", method="POST", body=body,
                          headers={"Content-Type": "application/json"})
    except Exception as e:  # noqa: BLE001
        return _skip("sandbox.auth", "沙箱", "fail", "沙箱不可达，无法探测鉴权",
                     f"{type(e).__name__}")
    if status in (401, 403, 503):
        return _pass("sandbox.auth", "沙箱", "fail", "沙箱拒绝无令牌调用",
                     f"HTTP {status}")
    if 200 <= status < 300:
        return _fail("sandbox.auth", "沙箱", "沙箱接受无令牌调用",
                     f"HTTP {status}",
                     "检查 SANDBOX_OPEN_MODE 与令牌注入是否一致")
    return _warn("sandbox.auth", "沙箱", "沙箱鉴权探测返回非预期状态",
                 f"HTTP {status}", "确认沙箱版本与镜像是否为当前版本")


def _check_sandbox_exec_mode(network: bool) -> dict:
    if config.MOCK_LLM:
        return _skip("sandbox.exec_mode", "沙箱", "fail", "Mock 模式不执行自定义代码")
    if not config.SANDBOX_URL:
        return _fail("sandbox.exec_mode", "沙箱", "未配置沙箱，工具将在主进程执行",
                     "SANDBOX_URL 为空",
                     "生产必须部署沙箱并设 CUSTOM_TOOLS_EXEC=sandbox")
    if not network:
        return _skip("sandbox.exec_mode", "沙箱", "fail", "跳过执行模式探测")
    mode = custom_tools.exec_mode()
    if mode == "sandbox":
        return _pass("sandbox.exec_mode", "沙箱", "fail", "自定义工具在沙箱执行")
    return _fail("sandbox.exec_mode", "沙箱", "自定义工具未走沙箱",
                 f"exec_mode={mode}", "沙箱不可达或 CUSTOM_TOOLS_EXEC 配置错误")


def _check_sandbox_local_exec(network: bool) -> dict:
    if config.MOCK_LLM:
        return _skip("sandbox.local_exec", "沙箱", "fail", "Mock 模式不执行自定义代码")
    raw = (config.CUSTOM_TOOLS_EXEC or "").strip().lower()
    if raw in ("local", "auto"):
        return _fail("sandbox.local_exec", "沙箱", "真实模式允许主进程执行",
                     f"CUSTOM_TOOLS_EXEC={raw}",
                     "生产必须设置 CUSTOM_TOOLS_EXEC=sandbox")
    return _pass("sandbox.local_exec", "沙箱", "fail",
                 "真实模式仅允许沙箱执行", f"CUSTOM_TOOLS_EXEC={raw or '未显式配置'}")


def _check_sandbox_local_packs(network: bool) -> dict:
    packs_local = sorted(config.SANDBOX_LOCAL_PACKS)
    if not packs_local:
        return _pass("sandbox.local_packs", "沙箱", "fail",
                     "未配置主进程执行例外")
    return _fail("sandbox.local_packs", "沙箱", "存在主进程执行例外",
                 "、".join(packs_local),
                 "清空 SANDBOX_LOCAL_PACKS 并重建包含 KB 依赖的沙箱镜像")


def _check_sandbox_kb_deps(network: bool) -> dict:
    try:
        kb_packs = [p for p in packs.scan_packs()
                    if p.get("status") == "ok" and packs.is_enabled(p)
                    and p.get("knowledge_bases")]
    except Exception as e:  # noqa: BLE001
        return _fail("sandbox.kb_deps", "沙箱", "知识库包扫描失败",
                     f"{type(e).__name__}", "检查 PACKS_DIR 与包清单")
    if not kb_packs:
        return _skip("sandbox.kb_deps", "沙箱", "fail", "没有启用的知识库包")
    if not config.SANDBOX_URL:
        return _fail("sandbox.kb_deps", "沙箱", "知识库包缺少沙箱",
                     "SANDBOX_URL 为空", "部署沙箱后才能验证 KB 检索")
    if not network:
        return _skip("sandbox.kb_deps", "沙箱", "fail", "跳过沙箱模块探测")
    required = ["numpy", "fastembed"]
    found = sandbox_build.sandbox_modules(required)
    if found is None:
        return _fail("sandbox.kb_deps", "沙箱", "无法确认沙箱 KB 依赖",
                     "沙箱不可达或镜像版本过旧",
                     "启动沙箱并确认 /modules 端点可用后重试")
    missing = [m for m in required if not found.get(m)]
    if missing:
        return _fail("sandbox.kb_deps", "沙箱", "沙箱缺少知识库依赖",
                     "、".join(missing),
                     "重建沙箱镜像（基础镜像已锁定 numpy/fastembed）")
    return _pass("sandbox.kb_deps", "沙箱", "fail",
                 "沙箱知识库依赖齐备",
                 "numpy、fastembed；启用 rerank 需模型服务就绪（/rerank/health）")


def _check_sandbox_deps(network: bool) -> dict:
    try:
        declared = sandbox_build.collect_requires_modules()
    except Exception as e:  # noqa: BLE001
        return _warn("sandbox.deps", "沙箱", "依赖汇总失败", f"{type(e).__name__}")
    if not declared:
        return _pass("sandbox.deps", "沙箱", "warn", "没有包声明 Python 依赖")
    if not network:
        return _skip("sandbox.deps", "沙箱", "warn", "跳过依赖口径探测",
                     f"{len(declared)} 个模块待确认")
    missing, mode = sandbox_build.missing_modules(list(declared.keys()))
    if not missing:
        return _pass("sandbox.deps", "沙箱", "warn", "包依赖齐备",
                     f"{len(declared)} 个模块 · 口径 {mode}")
    return _warn("sandbox.deps", "沙箱", "包依赖缺失",
                 f"{', '.join(missing[:6])} · 口径 {mode}",
                 "触发 POST /api/admin/sandbox/rebuild 重建镜像")


def _check_connectors_inbound(network: bool) -> dict:
    try:
        active = connectors.enabled()
    except Exception as e:  # noqa: BLE001
        return _fail("connectors.inbound_secret", "连接器", "连接器注册表不可读",
                     f"{type(e).__name__}")
    bad = []
    for c in active:
        inbound = c.get("inbound") or {}
        if not inbound.get("enabled"):
            continue
        env_name = str(inbound.get("secret_env") or "").strip()
        if not env_name or not os.environ.get(env_name):
            bad.append(c["name"])
    if bad:
        return _fail("connectors.inbound_secret", "连接器",
                     "入站连接器缺少共享密钥",
                     "、".join(bad[:5]),
                     "在 .env 设置对应 secret_env，否则入站端点一律 503")
    if not active:
        return _skip("connectors.inbound_secret", "连接器", "fail", "没有启用的连接器")
    return _pass("connectors.inbound_secret", "连接器", "fail",
                 "入站连接器密钥齐备")


def _check_connectors_outbound(network: bool) -> dict:
    try:
        active = connectors.enabled()
    except Exception as e:  # noqa: BLE001
        return _warn("connectors.outbound_url", "连接器", "连接器注册表不可读",
                     f"{type(e).__name__}")
    empty = [c["name"] for c in active
             if not str((c.get("outbound") or {}).get("url") or "").strip()]
    if empty:
        return _warn("connectors.outbound_url", "连接器",
                     "启用连接器未配置出站地址",
                     "、".join(empty[:5]),
                     "仅入站场景可忽略；需发消息/回调时补 outbound.url")
    if not active:
        return _skip("connectors.outbound_url", "连接器", "warn", "没有启用的连接器")
    return _pass("connectors.outbound_url", "连接器", "warn", "出站地址齐备")


def _check_ldap_tls(network: bool) -> dict:
    if not config.LDAP_ENABLED:
        return _skip("ldap.tls", "目录", "fail", "未启用目录认证")
    try:
        scheme = urlsplit(config.LDAP_SERVER_URL or "").scheme
    except ValueError:
        scheme = ""
    if scheme == "ldaps":
        return _pass("ldap.tls", "目录", "fail", "目录连接使用 LDAPS")
    if scheme == "ldap":
        return _fail("ldap.tls", "目录", "目录连接为明文 LDAP",
                     "LDAP_SERVER_URL 使用 ldap://",
                     "改用 ldaps://（636）或在受信内网段部署并评估风险")
    return _fail("ldap.tls", "目录", "LDAP_SERVER_URL 非法", scheme or "空",
                 "形如 ldaps://dc.example.com:636")


def _check_ldap_config(network: bool) -> dict:
    if not config.LDAP_ENABLED:
        return _skip("ldap.config", "目录", "fail", "未启用目录认证")
    missing = []
    if not (config.LDAP_BASE_DN or "").strip():
        missing.append("LDAP_BASE_DN")
    if not (config.LDAP_BIND_DN or "").strip():
        missing.append("LDAP_BIND_DN")
    if not (config.LDAP_BIND_PASSWORD or "").strip():
        missing.append("LDAP_BIND_PASSWORD")
    if config.LDAP_USER_FILTER and "{username}" not in config.LDAP_USER_FILTER:
        missing.append("LDAP_USER_FILTER（缺 {username} 占位符）")
    if missing:
        return _fail("ldap.config", "目录", "目录认证配置不完整",
                     "、".join(missing),
                     "配置不全时目录通道按未启用处理（fail-closed）")
    return _pass("ldap.config", "目录", "fail", "目录认证配置齐备",
                 f"base={config.LDAP_BASE_DN}")


def _check_ldap_tls_validate(network: bool) -> dict:
    if not config.LDAP_ENABLED:
        return _skip("ldap.tls_validate", "目录", "warn", "未启用目录认证")
    if config.LDAP_TLS_VALIDATE:
        return _pass("ldap.tls_validate", "目录", "warn", "目录证书校验已开启")
    return _warn("ldap.tls_validate", "目录", "目录证书校验被关闭",
                 "LDAP_TLS_VALIDATE=false", "仅自签证书的测试环境可接受")


def _check_db_state_backend(network: bool) -> dict:
    if (config.STATE_BACKEND or "sqlite").lower() == "postgres":
        return _pass("db.state_backend", "数据库", "warn", "业务状态库使用 Postgres")
    return _warn("db.state_backend", "数据库", "业务状态库使用单机 SQLite",
                 f"STATE_BACKEND={config.STATE_BACKEND}",
                 "跨机多节点部署需切 Postgres")


def _check_db_checkpointer(network: bool) -> dict:
    if (config.CHECKPOINTER or "memory").lower() == "memory":
        return _fail("db.checkpointer", "数据库", "Checkpointer 为内存模式",
                     "CHECKPOINTER=memory",
                     "重启丢失会话与审批中断现场；生产用 postgres")
    return _pass("db.checkpointer", "数据库", "fail", "Checkpointer 已持久化",
                 f"CHECKPOINTER={config.CHECKPOINTER}")


def _check_db_reachable(network: bool) -> dict:
    if (config.STATE_BACKEND or "sqlite").lower() != "postgres":
        return _skip("db.reachable", "数据库", "fail", "SQLite 模式无需探测")
    if not network:
        return _skip("db.reachable", "数据库", "fail", "跳过数据库连通性探测")
    from . import db

    conn = None
    try:
        conn = db.connect("state")
        db.execute(conn, "SELECT 1").fetchone()
    except Exception as e:  # noqa: BLE001
        return _fail("db.reachable", "数据库", "Postgres 连接失败",
                     f"{type(e).__name__}",
                     "检查 DATABASE_URL、容器状态与网络策略")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    return _pass("db.reachable", "数据库", "fail", "Postgres 连接正常")


def _check_backup_latest_verified(network: bool) -> dict:
    """升级门禁：PG 任一后端启用时要求存在新鲜、已校验的备份集。"""
    pg_enabled = any((
        (config.STATE_BACKEND or "sqlite").lower() == "postgres",
        (config.USAGE_BACKEND or "sqlite").lower() == "postgres",
        (config.CHECKPOINTER or "memory").lower() == "postgres",
    ))
    if not pg_enabled:
        return _skip("backup.latest_verified", "备份", "fail",
                     "未使用 PostgreSQL，无需备份门禁")
    try:
        from tools import pg_backup
        latest = pg_backup.latest_verified_set(config.BACKUP_DIR)
    except Exception as e:  # noqa: BLE001
        return _fail("backup.latest_verified", "备份",
                     "备份目录不可读", f"{type(e).__name__}",
                     "检查 BACKUP_DIR 权限与备份介质")
    if latest is None:
        return _fail("backup.latest_verified", "备份",
                     "没有已校验的 PostgreSQL 备份",
                     str(config.BACKUP_DIR),
                     "先执行 python tools/pg_backup.py --verify")
    path, manifest = latest
    verification = manifest.get("verification") or {}
    verified_at = verification.get("verified_at") or manifest.get("created_at")
    from datetime import datetime, timezone
    try:
        text = str(verified_at).replace("Z", "+00:00")
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - moment).total_seconds() / 3600
    except Exception:  # noqa: BLE001
        return _fail("backup.latest_verified", "备份",
                     "备份校验时间无效", path.name,
                     "重新执行 python tools/pg_backup.py --verify")
    max_age = int(config.BACKUP_MAX_AGE_HOURS or 24)
    if age_hours > max_age:
        return _fail("backup.latest_verified", "备份",
                     "最新已校验备份已过期",
                     f"{path.name} · {age_hours:.1f}h > {max_age}h",
                     "执行 python tools/pg_backup.py --verify")
    return _pass("backup.latest_verified", "备份", "fail",
                 "存在新鲜且已校验的备份", f"{path.name} · {age_hours:.1f}h")


def _check_logs_file_enabled(network: bool) -> dict:
    if config.LOG_FILE_ENABLED:
        return _pass("logs.file_enabled", "日志", "fail", "文件日志已启用",
                     f"{config.LOG_DIR} · 保留 {config.LOG_RETENTION_DAYS} 天")
    return _fail("logs.file_enabled", "日志", "文件日志被关闭",
                 "LOG_FILE_ENABLED=false",
                 "后台运行时日志会丢失，排障与审计缺依据")


def _check_logs_dir_writable(network: bool) -> dict:
    directory = Path(config.LOG_DIR)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".preflight-", dir=str(directory))
        os.close(fd)
        os.unlink(name)
    except OSError as e:
        return _fail("logs.dir_writable", "日志", "日志目录不可写",
                     f"{directory}（{type(e).__name__}）",
                     "修正目录属主/权限，或改 LOG_DIR 到可写路径")
    return _pass("logs.dir_writable", "日志", "fail", "日志目录可写", str(directory))


def _check_logs_retention(network: bool) -> dict:
    days = int(config.LOG_RETENTION_DAYS or 0)
    if days < 7:
        return _warn("logs.retention", "日志", "日志保留期偏短",
                     f"LOG_RETENTION_DAYS={days}",
                     "生产建议 ≥7 天，满足事后排障与审计")
    return _pass("logs.retention", "日志", "warn", "日志保留期充足",
                 f"{days} 天")


def _check_paths_data(network: bool) -> dict:
    targets = {Path(config.STATE_DB).parent, Path(config.USAGE_DB).parent}
    for directory in targets:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return _fail("paths.data", "存储", "数据目录不可创建",
                         f"{directory}（{type(e).__name__}）",
                         "检查磁盘挂载与目录权限")
    return _pass("paths.data", "存储", "fail", "数据目录可用",
                 "、".join(str(d) for d in sorted(targets)))


def _check_capacity_model_prices(network: bool) -> dict:
    from . import usage

    user_quota = float(config.USER_COST_QUOTA_24H or 0)
    global_quota = float(config.GLOBAL_COST_QUOTA_24H or 0)
    if user_quota <= 0 and global_quota <= 0:
        return _skip("capacity.model_prices", "容量", "fail", "未启用费用配额")
    if config.MODEL_NAME in usage._PRICES:
        return _pass("capacity.model_prices", "容量", "fail",
                     "当前模型已配置单价")
    return _fail("capacity.model_prices", "容量", "费用配额已启用但当前模型无单价",
                 f"MODEL_NAME={config.MODEL_NAME}",
                 "在 MODEL_PRICES 中补充当前模型单价，或关闭费用配额")


def _check_supply_lock(network: bool) -> dict:
    """供应链：锁文件必须存在、带哈希、且与 requirements.txt 指纹一致。

    纯本地静态校验（不联网、不跑 pip-audit）：preflight 契约是只读且快速，
    漏洞扫描交给 tools/supply_chain_check.py。
    """
    root = Path(__file__).resolve().parent.parent
    lock_path = root / "requirements.lock"
    source = root / "requirements.txt"
    if not lock_path.exists():
        return _fail("supply.lock", "供应链", "缺少依赖锁文件",
                     "requirements.lock 不存在",
                     "运行 python tools/lock_deps.py 生成并提交锁文件")
    if not source.exists():
        return _fail("supply.lock", "供应链", "缺少依赖清单",
                     "requirements.txt 不存在", "恢复 requirements.txt 后重锁")
    try:
        text = lock_path.read_text(encoding="utf-8")
    except OSError as e:
        return _fail("supply.lock", "供应链", "依赖锁不可读",
                     f"{type(e).__name__}", "检查 requirements.lock 权限")

    recorded = ""
    packages: dict[str, int] = {}
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            body = line.lstrip("# ").strip()
            if body.startswith("source-sha256:"):
                recorded = body.split(":", 1)[1].strip()
            continue
        if line.startswith("--hash=sha256:"):
            if current:
                packages[current] += 1
            continue
        if line.startswith("-"):
            continue
        spec = line.rstrip("\\").strip()
        if "==" in spec:
            current = spec.split("==", 1)[0].split(";")[0].strip().lower()
            packages.setdefault(current, 0)

    if not packages:
        return _fail("supply.lock", "供应链", "依赖锁内容为空",
                     "requirements.lock 未列出任何包", "重新运行 python tools/lock_deps.py")
    missing = sorted(name for name, count in packages.items() if count == 0)
    if missing:
        shown = "、".join(missing[:5]) + ("…" if len(missing) > 5 else "")
        return _fail("supply.lock", "供应链", "锁文件有包缺少哈希",
                     f"{len(missing)} 个包无 --hash：{shown}",
                     "重新运行 python tools/lock_deps.py 补齐哈希")

    actual = hashlib.sha256(source.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    if not recorded:
        return _fail("supply.lock", "供应链", "锁文件缺少源指纹",
                     "未记录 source-sha256", "重新运行 python tools/lock_deps.py")
    if recorded != actual:
        return _fail("supply.lock", "供应链", "锁文件与依赖清单不一致",
                     f"lock={recorded[:12]}… 当前={actual[:12]}…",
                     "requirements.txt 已改动，请重新运行 python tools/lock_deps.py")
    return _pass("supply.lock", "供应链", "fail", "依赖锁与清单一致",
                 f"{len(packages)} 个包，哈希齐全")


def _check_images_pins(network: bool) -> dict:
    """供应链：compose 里的镜像必须固定摘要，且与 docker/image-pins.json 一致。

    纯本地静态校验（不联网、不拉镜像）：上游是否漂移由
    `python tools/pin_images.py --check` 负责，preflight 只保证「部署产物本身自洽」。
    """
    compose_dir = _REPO_ROOT / "docker"
    pins_path = compose_dir / "image-pins.json"
    if not compose_dir.is_dir():
        return _skip("images.pins", "供应链", "fail", "未找到 docker/ 目录")
    if not pins_path.exists():
        return _fail("images.pins", "供应链", "缺少镜像摘要清单",
                     "docker/image-pins.json 不存在",
                     "运行 python tools/pin_images.py --write 生成并提交")
    try:
        payload = json.loads(pins_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return _fail("images.pins", "供应链", "镜像摘要清单不可读",
                     f"{type(e).__name__}", "检查 docker/image-pins.json")

    known = {p.get("index_digest") for p in payload.get("pins") or []}
    local = {b.get("reference") for b in payload.get("local_builds") or []}
    if not known:
        return _fail("images.pins", "供应链", "镜像摘要清单为空",
                     "docker/image-pins.json 未列出任何镜像",
                     "运行 python tools/pin_images.py --write")

    pattern = re.compile(r"^\s*image:\s*(\S+)\s*$")
    problems: list[str] = []
    checked = 0
    for path in sorted(compose_dir.glob("*.yml")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as e:
            problems.append(f"{path.name} 不可读（{type(e).__name__}）")
            continue
        for lineno, line in enumerate(lines, start=1):
            match = pattern.match(line)
            if not match:
                continue
            ref = match.group(1)
            if "@sha256:" not in ref:
                if ref in local:
                    continue
                problems.append(f"{path.name}:{lineno} 未固定摘要：{ref}")
                continue
            digest = ref.split("@", 1)[1]
            if digest not in known:
                problems.append(f"{path.name}:{lineno} 摘要不在清单中：{ref[:60]}")
                continue
            checked += 1

    if problems:
        shown = "；".join(problems[:3]) + ("…" if len(problems) > 3 else "")
        return _fail("images.pins", "供应链", "镜像摘要校验未通过",
                     f"{len(problems)} 项问题：{shown}",
                     "运行 python tools/pin_images.py --write 同步 compose 与清单")
    if not checked:
        return _fail("images.pins", "供应链", "未找到任何镜像引用",
                     "docker/*.yml 中没有 image: 行",
                     "检查 docker/ 下的 compose 文件是否完整")
    return _pass("images.pins", "供应链", "fail", "镜像摘要与清单一致",
                 f"{checked} 个引用已固定")


def _check_kb_index(network: bool) -> dict:
    """知识库索引就绪（v0.79）：启用包声明的每个库都必须有目录与 kb.db，
    且索引不落后于文档（文档 mtime 晚于 kb.db 即视为过期）。"""
    from . import kb_admin
    declared: dict[str, list[str]] = {}
    for p in packs.enabled_packs():
        for kb in p.get("knowledge_bases") or []:
            declared.setdefault(kb, []).append(p.get("name", ""))
    if not declared:
        return _skip("kb.index", "知识库", "warn", "没有启用包声明知识库")
    home = config.KB_HOME
    missing_dir: list[str] = []
    missing_index: list[str] = []
    stale: list[str] = []
    for kb in sorted(declared):
        lib_dir = home / kb
        if not lib_dir.is_dir():
            missing_dir.append(kb)
            continue
        state = kb_admin.index_state(lib_dir)
        if not state["exists"]:
            missing_index.append(kb)
        elif state["stale"]:
            stale.append(kb)
    if missing_dir or missing_index:
        parts = []
        if missing_dir:
            parts.append("目录缺失：" + "、".join(missing_dir))
        if missing_index:
            parts.append("未建索引：" + "、".join(missing_index))
        return _fail("kb.index", "知识库", "知识库索引缺失", detail="；".join(parts),
                     hint="在控制台「知识库」页签重建索引，或运行 "
                          "python tools/build_kb.py kb/<库名>")
    if stale:
        return _warn("kb.index", "知识库", "知识库索引落后于文档",
                     detail="需要重建：" + "、".join(stale),
                     hint="在控制台「知识库」页签点击「重建索引」")
    return _pass("kb.index", "知识库", "fail", "知识库索引就绪",
                 detail=f"{len(declared)} 个库：" + "、".join(sorted(declared)))


# id → (分组, 级别, 函数)。级别只用于渲染，实际状态由函数返回。

def _check_topology_multi_node(network: bool) -> dict:
    from . import topology_guard
    res = topology_guard.check_topology(strict=True, network=network)
    if not getattr(config, "MULTI_NODE_MODE", False):
        return _pass("topology.multi_node_guard", "部署拓扑", "fail",
                     "未启用多节点模式", "MULTI_NODE_MODE=false，单机门禁不启用")
    if res["ok"]:
        return _pass("topology.multi_node_guard", "部署拓扑", "fail",
                     "多节点拓扑门禁通过", f"{len(res['checks'])} 项检查全部通过")
    bad = [c["id"] for c in res["checks"] if not c["ok"]]
    return _fail("topology.multi_node_guard", "部署拓扑",
                 "多节点拓扑门禁未通过", ",".join(bad),
                 "核对 PG 三件套、PG KB 索引、共享目录 marker/volume_id 与连接预算")


CHECKS = [
    ("llm.mock", "模型", "fail", _check_llm_mock),
    ("llm.base_url", "模型", "fail", _check_llm_base_url),
    ("llm.context_window", "模型", "warn", _check_llm_context_window),
    ("llm.reachable", "模型", "warn", _check_llm_reachable),
    ("auth.enabled", "认证", "fail", _check_auth_enabled),
    ("auth.admin_exists", "认证", "fail", _check_auth_admin_exists),
    ("auth.bootstrap_admin", "认证", "warn", _check_auth_bootstrap_admin),
    ("auth.cookie_secure", "认证", "fail", _check_auth_cookie_secure),
    ("auth.sso_whitelist", "认证", "fail", _check_auth_sso_whitelist),
    ("auth.dept_header", "认证", "fail", _check_auth_dept_header),
    ("secrets.pack_signing", "密钥", "fail", _check_pack_signing),
    ("secrets.sandbox_token", "密钥", "fail", _check_sandbox_token),
    ("secrets.gateway_master_key", "密钥", "fail", _check_gateway_master_key),
    ("residual.deepseek_key", "密钥", "fail", _check_residual_deepseek_key),
    ("residual.gateway_fallback", "密钥", "warn", _check_gateway_fallback),
    ("packs.status", "领域包", "fail", _check_packs_status),
    ("packs.trust", "领域包", "fail", _check_packs_trust),
    ("packs.platform", "领域包", "warn", _check_packs_platform),
    ("sandbox.reachable", "沙箱", "fail", _check_sandbox_reachable),
    ("sandbox.auth", "沙箱", "fail", _check_sandbox_auth),
    ("sandbox.exec_mode", "沙箱", "fail", _check_sandbox_exec_mode),
    ("sandbox.local_exec", "沙箱", "fail", _check_sandbox_local_exec),
    ("sandbox.local_packs", "沙箱", "fail", _check_sandbox_local_packs),
    ("sandbox.kb_deps", "沙箱", "fail", _check_sandbox_kb_deps),
    ("sandbox.deps", "沙箱", "warn", _check_sandbox_deps),
    ("connectors.inbound_secret", "连接器", "fail", _check_connectors_inbound),
    ("connectors.outbound_url", "连接器", "warn", _check_connectors_outbound),
    ("ldap.tls", "目录", "fail", _check_ldap_tls),
    ("ldap.config", "目录", "fail", _check_ldap_config),
    ("ldap.tls_validate", "目录", "warn", _check_ldap_tls_validate),
    ("db.state_backend", "数据库", "warn", _check_db_state_backend),
    ("db.checkpointer", "数据库", "fail", _check_db_checkpointer),
    ("db.reachable", "数据库", "fail", _check_db_reachable),
    ("backup.latest_verified", "备份", "fail", _check_backup_latest_verified),
    ("logs.file_enabled", "日志", "fail", _check_logs_file_enabled),
    ("logs.dir_writable", "日志", "fail", _check_logs_dir_writable),
    ("logs.retention", "日志", "warn", _check_logs_retention),
    ("paths.data", "存储", "fail", _check_paths_data),
    ("capacity.model_prices", "容量", "fail", _check_capacity_model_prices),
    ("supply.lock", "供应链", "fail", _check_supply_lock),
    ("images.pins", "供应链", "fail", _check_images_pins),
    ("kb.index", "知识库", "fail", _check_kb_index),
    ("topology.multi_node_guard", "部署拓扑", "fail", _check_topology_multi_node),
]

CHECK_IDS = tuple(c[0] for c in CHECKS)


def run(checks: list[str] | None = None, network: bool = True) -> dict:
    """执行自检，返回 {"ok", "counts", "checks"}。

    checks 为 None 时跑全部；指定列表时只跑对应 id（未知 id 静默忽略）。
    network=False 时网络类检查标记 skip 且不发起任何请求。
    """
    wanted = set(checks) if checks else None
    results: list[dict] = []
    started = time.time()
    for cid, group, level, fn in CHECKS:
        if wanted is not None and cid not in wanted:
            continue
        try:
            item = fn(network)
        except Exception as e:  # noqa: BLE001 - 单个检查异常不拖垮整次自检
            item = _fail(cid, group, "检查执行异常", f"{type(e).__name__}",
                         "该检查有缺陷，请反馈并附带此 id")
        results.append(item)
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {
        "ok": counts["fail"] == 0,
        "counts": counts,
        "checks": results,
        "duration_ms": int((time.time() - started) * 1000),
    }


def exit_code(result: dict, strict: bool = False) -> int:
    """CLI 退出码：0 通过；1 有 fail（strict 时 warn 也算不通过）。"""
    if not result.get("ok"):
        return 1
    if strict and result["counts"].get("warn", 0):
        return 1
    return 0
