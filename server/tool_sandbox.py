"""自定义工具的沙箱探测、执行模式与沙箱/本地执行包装（24.5 自 custom_tools 拆出）。"""
import importlib.util
import inspect
import json
import logging
import sys
import urllib.request
from pathlib import Path

from server import config

logger = logging.getLogger("server.custom_tools")


_up_cache = {"t": 0.0, "v": False}


def _sandbox_up() -> bool:
    """沙箱可达性探测（5 秒 TTL 缓存，避免每轮对话都探测一次）。"""
    from server import custom_tools as _ct
    import time
    now = time.time()
    if now - _ct._up_cache["t"] < 5:
        return _ct._up_cache["v"]
    _ct._up_cache["t"] = now
    if not config.SANDBOX_URL:
        _ct._up_cache["v"] = False
        return False
    try:
        with urllib.request.urlopen(config.SANDBOX_URL.rstrip("/") + "/health", timeout=2) as resp:
            _ct._up_cache["v"] = resp.status == 200
    except Exception:
        _ct._up_cache["v"] = False
    return _ct._up_cache["v"]


def sandbox_reachable(force: bool = False) -> bool:
    """沙箱可达性（readiness 用 force 绕过 5 秒缓存，避免陈旧结果）。"""
    from server import custom_tools as _ct
    if force:
        _ct._up_cache["t"] = 0.0
    return _ct._sandbox_up()


_auto_warn_cache = {"t": 0.0}


def exec_mode_config() -> str:
    """解析配置的执行模式（不探测可达性；readiness 据此决定必检项）。"""
    from server import custom_tools as _ct
    mode = config.CUSTOM_TOOLS_EXEC or ("auto" if config.MOCK_LLM else "sandbox")
    if mode not in ("auto", "local", "sandbox"):
        import time
        now = time.time()
        if now - _ct._auto_warn_cache["t"] >= 60:
            _ct._auto_warn_cache["t"] = now
            logger.warning(f"[custom-tools] WARNING: CUSTOM_TOOLS_EXEC={mode!r} 不是"
                           "合法值（auto/local/sandbox），已按 sandbox 处理（fail-closed）："
                           "沙箱不可达时工具拒绝执行，请修正配置。")
        mode = "sandbox"
    if not config.MOCK_LLM and mode in ("auto", "local"):
        import time
        now = time.time()
        if now - _ct._auto_warn_cache["t"] >= 60:
            _ct._auto_warn_cache["t"] = now
            logger.warning(
                f"[custom-tools] WARNING: CUSTOM_TOOLS_EXEC={mode!r} 在真实"
                "模型模式下不生效，已强制按 sandbox 处理（fail-closed）；"
                "如需主进程执行仅限 Mock 开发模式。")
        mode = "sandbox"
    return mode


def exec_mode() -> str:
    """解析执行模式（SEC-3，v0.17.32）：显式配置 CUSTOM_TOOLS_EXEC=
    auto/local/sandbox 优先；未显式配置时按运行模式联动默认——Mock 模式
    （开发）= auto（沙箱优先，不可达回退本地），真实 LLM 模式 = sandbox
    （沙箱不可达 fail-closed：生产不得静默把工具代码放进主进程执行）。
    auto 回退本地不再静默：显著 WARNING + 60s 限频防刷屏。
    v0.17.33（复验 R3）：非法值白名单校验——不在 auto/local/sandbox 内的
    配置不再静默落 auto（拼错如 sandbxo 在沙箱不可达时回退本地，等于以
    拼写错误静默打开最大权限面），按 sandbox 处理 fail-closed（与身份头
    白名单缺失即忽略的处置惯例一致）。含 MOCK 开发模式：MOCK 只联动
    「未显式配置」时的默认值（宽松 auto），显式配了非法值不因开发模式
    放宽——沙箱不可达即 sandbox-down、本轮自定义工具全清空，这是本版
    有意的 fail-closed（评审 C4 明示，v0.17.32 该场景静默回退 local）。"""
    from server import custom_tools as _ct
    mode = _ct.exec_mode_config()
    up = _ct._sandbox_up()
    if mode == "local":
        return "local"
    if mode == "sandbox":
        return "sandbox" if up else "sandbox-down"
    if not up:
        import time
        now = time.time()
        if now - _ct._auto_warn_cache["t"] >= 60:
            _ct._auto_warn_cache["t"] = now
            logger.warning("[custom-tools] WARNING: CUSTOM_TOOLS_EXEC=auto 且沙箱不可达，"
                           "工具代码将在主进程执行（exec_module，拥有服务全部权限）——"
                           "仅限受控开发环境；生产请配置 SANDBOX_URL，或显式设置"
                           "CUSTOM_TOOLS_EXEC=sandbox 以 fail-closed。")
        return "local"
    return "sandbox"


def _sandbox_run_tool(name: str, args: dict, pack: str = "", env: dict | None = None,
                      code: str = "") -> str:
    """调用沙箱 /run_tool。code 非空时直传工具源码（专属工具场景，v0.17.12：
    沙箱侧只读挂载通用 custom_tools/，本人专属工具文件不在其中；沙箱按 /run
    同等隔离执行，不新增攻击面）。"""
    url = config.SANDBOX_URL.rstrip("/") + "/run_tool"
    body = {"name": name, "args": args, "pack": pack, "env": env or {}}
    if code:
        body["code"] = code
    data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config.SANDBOX_AUTH_TOKEN:
        headers["X-Sandbox-Token"] = config.SANDBOX_AUTH_TOKEN
    req = urllib.request.Request(url, data=data_bytes, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=config.SANDBOX_TIMEOUT + 5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        # 不向模型/用户回显原始异常文本（P1-3 约定），细节仅进服务端日志
        logger.error(f"[custom-tools] 沙箱调用失败: {e}")
        return f"沙箱调用失败（{type(e).__name__}），请检查沙箱服务状态"
    if data.get("ok"):
        return str(data.get("result", ""))
    return f"沙箱执行失败: {data.get('error', '未知错误')}"


def _make_sandbox_tool(meta: dict, pack: str = "", env: dict | None = None,
                       code: str = ""):
    """用 ast 提取的签名动态生成 args_schema，实际执行代理到沙箱服务。
    code 非空时随请求直传源码（专属工具场景）。"""
    from langchain_core.tools import StructuredTool
    from pydantic import create_model

    fields = {}
    for p in meta["params"]:
        fields[p["name"]] = (p["type"], ...) if p["required"] else (p["type"], p["default"])
    schema = create_model(f"{meta['name'].title().replace('_', '')}Args", **fields)
    tool_name = meta["name"]

    def _proxy(**kwargs):
        from server import custom_tools as _ct
        call_env = dict(env or {})
        try:
            from server import kb_doc_acl
            call_env.update(kb_doc_acl.identity_env())
        except Exception:  # noqa: BLE001 - 身份透传失败不阻塞沙箱调用
            pass
        return _ct._sandbox_run_tool(tool_name, kwargs, pack, call_env, code)

    return StructuredTool(name=tool_name, description=meta["description"],
                          args_schema=schema, func=_proxy)


def make_local_tool(path: Path):
    """local 模式：主进程内导入单个工具文件并包装为 StructuredTool。
    失败返回 None（调用方打印告警跳过）。领域包加载复用本函数。"""
    from langchain_core.tools import StructuredTool

    name = path.stem
    tool_dir = str(path.parent)
    # v0.87：领域包工具通过 `import kb_rerank` 复用共享精排模块，
    # 需要把仓库 server/ 目录也放进解析路径（加载后移除）。
    helper_dir = str(Path(__file__).resolve().parent)
    # 包工具以顶层模块名 `import kb_doc_acl` 复用共享模块；与 server 侧注册同一
    # 模块对象，保证 ContextVar 身份上下文在本地执行模式下共享（P19.6）。
    try:
        from server import kb_doc_acl as _shared_doc_acl
        sys.modules["kb_doc_acl"] = _shared_doc_acl
    except Exception:  # noqa: BLE001 - 旧环境无该模块时保持既有行为
        pass
    added = tool_dir not in sys.path
    added_helper = helper_dir not in sys.path
    try:
        if added:
            sys.path.insert(0, tool_dir)
        if added_helper:
            sys.path.insert(0, helper_dir)
        spec = importlib.util.spec_from_file_location(f"custom_tool_{name}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        fn = getattr(mod, name, None)
        if not callable(fn):
            return None
        if inspect.iscoroutinefunction(fn):
            return StructuredTool.from_function(
                coroutine=fn, name=name, description=fn.__doc__ or name)
        return StructuredTool.from_function(
            func=fn, name=name, description=fn.__doc__ or name)
    except Exception as e:
        logger.warning(f"[custom-tools] 加载 {name} 失败（跳过，不影响其他工具）: {e}")
        return None
    finally:
        for entry, flag in ((tool_dir, added), (helper_dir, added_helper)):
            if not flag:
                continue
            try:
                sys.path.remove(entry)
            except ValueError:
                pass
