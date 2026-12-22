"""代码执行沙箱服务。

⚠️ 安全前提：本服务只能运行在按 docker/docker-compose.sandbox.yml 锁定的容器内
（无网络、只读文件系统、CPU/内存/PID 限额、no-new-privileges）。
不要直接在宿主机上运行它来执行不可信代码。

两个端点：
- POST /run       执行任意 Python 代码片段（run_python_code 工具）
- POST /run_tool  执行 custom_tools 目录中已审批的自定义工具（tools 目录以只读卷挂载）

另有只读探测端点：
- GET /rerank/health  精排模型服务健康（经代理转发到容器内 loopback:9002）
- POST /rerank         精排推理（同上，需 X-Sandbox-Token）
- GET /health     存活与超时配置
- GET /modules    探测镜像内 Python 模块是否可用（PLAN 7.4：Agent 侧按执行
                  环境的真实结果校验领域包 requires_modules，而非主进程口径）
"""
import hmac
import http.client
import importlib.util
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

try:  # 共享精排纯函数（/app/kb_rerank.py 只读挂载；缺失时退回内置解析）
    import kb_rerank
except Exception:  # pragma: no cover - 旧镜像未挂载时保持可启动
    kb_rerank = None

logger = logging.getLogger(__name__)

app = FastAPI(title="poc-sandbox")

RUN_TIMEOUT = int(os.environ.get("SANDBOX_RUN_TIMEOUT", "15"))
MAX_OUTPUT = 8000
TOOLS_DIR = os.environ.get("SANDBOX_TOOLS_DIR", "/tools")
PACKS_DIR = os.environ.get("SANDBOX_PACKS_DIR", "/packs")
# 共享令牌（Agent 侧 SANDBOX_AUTH_TOKEN 配置同一个值才启用鉴权）。
# 未配置令牌时默认拒绝执行（fail-closed，v0.17.4 安全审计 F3）：
# 仅显式设置 SANDBOX_OPEN_MODE=true 才放行，兼容未启用鉴权的既有部署。
SANDBOX_AUTH_TOKEN = os.environ.get("SANDBOX_AUTH_TOKEN", "")
SANDBOX_OPEN_MODE = os.environ.get("SANDBOX_OPEN_MODE", "false").lower() in ("1", "true", "yes")
# 可信 helper 目录（v0.87）：固定常量，不读环境变量，避免请求侧用 env
# 把不可信目录插到 sys.path 前面顶替共享模块。
TRUSTED_HELPER_DIR = "/app"
_TOOL_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,49}$")
_PACK_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,49}$")
_MODULE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,127}$")


def check_token(x_sandbox_token: str = Header(default="")) -> None:
    """共享令牌鉴权（fail-closed）：
    1) 配置了 SANDBOX_AUTH_TOKEN → 强制校验 X-Sandbox-Token，不匹配 401；
    2) 未配置令牌 → 默认拒绝（503），仅 SANDBOX_OPEN_MODE=true 时放行
       （兼容既有未启用鉴权的部署）。"""
    if SANDBOX_AUTH_TOKEN:
        # 常数时间比较（架构评审 P3）：普通 != 会短路，比较耗时随前缀匹配
        # 长度变化，理论上可被计时侧信道逐字节猜出令牌；与 Agent 侧 HMAC
        # 校验口径保持一致，统一用 hmac.compare_digest。
        if not hmac.compare_digest(x_sandbox_token, SANDBOX_AUTH_TOKEN):
            raise HTTPException(status_code=401, detail="unauthorized")
        return
    if not SANDBOX_OPEN_MODE:
        raise HTTPException(status_code=503, detail="sandbox auth token not configured")

# 在隔离子进程里加载工具文件并调用同名函数，结果以标记行输出
# argv: helper_dir（由 _run_isolated 注入）, name, 工具文件所在目录, args_json
# helper_dir 必须排在 tools_dir 之前：领域包 tools/ 目录随包可写，不能顶替
# 共享模块（kb_rerank / formula_eval）。
_RUNNER = r'''
import importlib.util, json, sys
helper_dir, name, tools_dir, args_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
if helper_dir and helper_dir not in sys.path:
    sys.path.insert(0, helper_dir)
if tools_dir and tools_dir not in sys.path:
    sys.path.insert(1, tools_dir)
spec = importlib.util.spec_from_file_location("ct_" + name, tools_dir + "/" + name + ".py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
fn = getattr(mod, name)
args = json.loads(args_json)
try:
    r = fn(**args)
except Exception as e:
    print("__RESULT__" + json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
else:
    # 字符串原样回传；结构化结果（list/dict/bool/None）保留类型；
    # 其余标量沿用历史上的 str() 口径（工具作者按文本消费返回值）。
    if not isinstance(r, (str, list, dict, bool, type(None))):
        r = str(r)
    print("__RESULT__" + json.dumps({"ok": True, "result": r}, ensure_ascii=False))
'''


class RunRequest(BaseModel):
    code: str


class ToolRequest(BaseModel):
    name: str
    args: dict = {}
    pack: str = ""   # 领域包名；空 = custom_tools 目录
    env: dict = {}   # 包级环境变量（注入隔离子进程，仅接受合法变量名）
    code: str = ""   # 工具源码直传（v0.17.12 专属工具：Agent 侧用户专属工具
                     # 文件不在只读挂载的通用 custom_tools/ 中；与 /run 同等
                     # 隔离执行，不新增攻击面；与 pack 互斥）


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "timeout": RUN_TIMEOUT,
            "tools_dir": TOOLS_DIR, "packs_dir": PACKS_DIR}


@app.get("/modules")
def modules(names: str = "") -> dict:
    """探测镜像内模块可用性：names 为逗号分隔的模块名（最多 64 个）。

    只返回布尔结果，不泄露版本/路径；端口仅绑定 127.0.0.1，且属只读能力探测，
    与 /health 同级不要求令牌。非法名一律返回 False（fail-closed）。
    """
    wanted = [n.strip() for n in names.split(",") if n.strip()][:64]
    result: dict[str, bool] = {}
    for name in wanted:
        if not _MODULE_NAME.match(name):
            result[name] = False
            continue
        try:
            result[name] = importlib.util.find_spec(name) is not None
        except Exception:
            result[name] = False
    return {"modules": result}


_STRIPPED_ENV_KEYS = ("SANDBOX_AUTH_TOKEN", "SANDBOX_OPEN_MODE",
                     "SANDBOX_HELPER_DIR")


def _run_isolated(argv: list[str], extra_env: dict | None = None,
                  helper_dir: str | None = None) -> dict:
    """把脚本写入临时文件后在 -I 隔离子进程中执行。extra_env 为附加环境变量。
    子进程环境剔除沙箱自身的鉴权配置（SANDBOX_AUTH_TOKEN 等）——执行的是
    不可信代码，令牌只应留在服务进程，不能让代码读走后伪造合法调用方。"""
    path = None
    try:
        with tempfile.NamedTemporaryFile(
                "w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(argv["code"])
            path = f.name
        child_env = {k: v for k, v in os.environ.items()
                     if k not in _STRIPPED_ENV_KEYS}
        merged = {**child_env, **(extra_env or {})}
        for key in _STRIPPED_ENV_KEYS:   # 合并后再剔一次：请求侧不能回灌
            merged.pop(key, None)
        extra = [helper_dir or TRUSTED_HELPER_DIR] + list(argv.get("extra", []))
        proc = subprocess.run(
            [sys.executable, "-I", path] + extra,
            capture_output=True, text=True, timeout=RUN_TIMEOUT,
            cwd=tempfile.gettempdir(),
            env=merged,
        )
        output = (proc.stdout + proc.stderr)[-MAX_OUTPUT:]
        result: dict = {"output": output, "returncode": proc.returncode}
        # 子进程用 __RESULT__ 标记行回传工具返回值；就地解析，
        # 调用方（/run_tool 与集成测试）直接拿 ok/result。
        for line in output.splitlines():
            if not line.startswith("__RESULT__"):
                continue
            try:
                parsed = json.loads(line[len("__RESULT__"):])
            except json.JSONDecodeError:
                break
            if isinstance(parsed, dict):
                result.update(parsed)
            break
        return result
    except subprocess.TimeoutExpired:
        return {"error": f"执行超时（>{RUN_TIMEOUT}s），已终止"}
    except Exception as e:
        # 异常原文可能携带服务器绝对路径，只落服务端日志，不回传调用方
        # （该字段会经 tools_builtin 透传给模型/用户）
        logger.error("[sandbox] _run_isolated 内部错误: %s", e)
        return {"error": "沙箱内部错误（已终止，详情见服务端日志）"}
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


# ---- 精排代理（v0.87，PLAN P18.3）------------------------------------------
# 模型服务只在容器 loopback 上监听，宿主无法直连；Agent 经本代理访问。
# 代理本身不解析语义，只做鉴权 + 转发 + 传输层错误映射：
#   上游连接失败/不可达        -> 503 service_unavailable
#   上游读超时                -> 504 timeout
#   上游协议错误/非法响应/其它 -> 502 invalid_response
# 上游 socket 超时比客户端预算略小（- 0.25 / - 0.1），让客户端先拿到明确错误码。

_RERANK_MAX_BODY = 1024 * 1024


def _rerank_target() -> tuple[str, int]:
    host = kb_rerank.host() if kb_rerank is not None else "127.0.0.1"
    port = kb_rerank.port() if kb_rerank is not None else 9002
    return host, port


def _rerank_timeouts() -> tuple[float, float]:
    """(推理, 探活) 的上游 socket 超时。

    预算取自共享 kb_rerank（RERANK_TIMEOUT / RERANK_PROBE_TIMEOUT 的夹取结果，
    推理 0.1..60.0、探活 0.1..5.0），保证上游超时严格短于宿主对应预算。
    """
    if kb_rerank is not None:
        rerank_budget = kb_rerank.timeout()
        probe_budget = kb_rerank.probe_timeout()
    else:  # 旧镜像未挂载共享模块时的保守兜底
        rerank_budget, probe_budget = 5.0, 1.0
    return max(0.05, rerank_budget - 0.25), max(0.05, probe_budget - 0.1)


def _rerank_proxy(path: str, payload: dict | None, timeout: float) -> JSONResponse:
    host, port = _rerank_target()
    if payload is None:
        method, body = "GET", None
    else:
        method = "POST"
        try:
            # 必须编码为 UTF-8 字节：http.client 对 str 请求体按 latin-1 编码，中文会抛 UnicodeEncodeError
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError):
            return JSONResponse(status_code=502, content={"error": "invalid_response"})
    headers = {} if body is None else {"Content-Type": "application/json"}
    conn = None
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(_RERANK_MAX_BODY + 1)
        status = resp.status
    except (socket.timeout, TimeoutError):
        return JSONResponse(status_code=504, content={"error": "timeout"})
    except http.client.HTTPException as e:
        # 上游协议错误（坏状态行/截断响应等）→ 502 invalid_response
        logger.warning("[sandbox] rerank 代理上游协议错误: %s", type(e).__name__)
        return JSONResponse(status_code=502, content={"error": "invalid_response"})
    except OSError as e:
        # 连接失败/不可达 → 503 service_unavailable
        logger.warning("[sandbox] rerank 代理上游不可达: %s", type(e).__name__)
        return JSONResponse(status_code=503, content={"error": "service_unavailable"})
    except Exception as e:
        logger.warning("[sandbox] rerank 代理内部错误: %s", type(e).__name__)
        return JSONResponse(status_code=502, content={"error": "invalid_response"})
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if len(raw) > _RERANK_MAX_BODY:
        return JSONResponse(status_code=502, content={"error": "invalid_response"})
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=502, content={"error": "invalid_response"})
    if not isinstance(data, dict):
        return JSONResponse(status_code=502, content={"error": "invalid_response"})
    return JSONResponse(status_code=status, content=data)


@app.get("/rerank/health", dependencies=[Depends(check_token)])
def rerank_health() -> JSONResponse:
    """精排模型服务健康（四态：disabled/loading/model_missing/ready）。"""
    probe_timeout, _ = _rerank_timeouts()[::-1]
    return _rerank_proxy("/health", None, probe_timeout)


@app.post("/rerank", dependencies=[Depends(check_token)])
def rerank(req: dict) -> JSONResponse:
    """转发精排请求；请求体原样透传（服务端只认 query/documents）。"""
    if len(json.dumps(req, ensure_ascii=False).encode("utf-8")) > _RERANK_MAX_BODY:
        return JSONResponse(status_code=413, content={"error": "invalid_response"})
    rerank_timeout, _ = _rerank_timeouts()
    return _rerank_proxy("/rerank", req, rerank_timeout)


@app.post("/run", dependencies=[Depends(check_token)])
def run(req: RunRequest) -> dict:
    if len(req.code) > 20_000:
        return {"error": "代码过长（>20KB），已拒绝"}
    return _run_isolated({"code": req.code})


@app.post("/run_tool", dependencies=[Depends(check_token)])
def run_tool(req: ToolRequest) -> dict:
    """执行工具。工具代码来自 Agent 侧人工审批落盘的文件（只读挂载卷），
    或专属工具场景随请求直传的源码（v0.17.12，与 /run 同等隔离执行）。
    此处只做名称合法性/存在性/大小校验，执行本身走与 /run 相同的隔离子进程。
    pack 为空时从 custom_tools 目录取，否则从领域包的 tools/ 子目录取。"""
    if not _TOOL_NAME.match(req.name):
        return {"error": "非法工具名"}
    if req.code:
        if req.pack:
            return {"error": "code 与 pack 不能同时指定"}
        if len(req.code.encode("utf-8")) > 20_000:
            return {"error": "代码过长（>20KB），已拒绝"}
    # 入参校验全部通过后才创建临时目录（审查问题2修复：此前以下 4 个提前
    # return 位于 mkdtemp 之后、try/finally 之外，会泄漏含未审批源码的
    # sbx_tool_* 临时目录）
    try:
        args_json = json.dumps(req.args, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        return {"error": f"参数无法序列化: {e}"}
    if len(args_json) > 8000:
        return {"error": "参数过大（>8KB），已拒绝"}
    # 包级环境变量：只接受合法变量名，限制数量与值长度（防注入/防滥用）
    env_extra = {}
    _ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for k, v in (req.env or {}).items():
        if not _ENV_KEY.match(str(k)):
            return {"error": f"非法环境变量名: {k}"}
        if str(k) in _STRIPPED_ENV_KEYS:
            return {"error": f"环境变量 {k} 由沙箱保留，不可覆盖"}
        env_extra[str(k)] = str(v)[:2000]
    if len(env_extra) > 50:
        return {"error": "环境变量过多（>50），已拒绝"}
    if req.pack:
        if not _PACK_NAME.match(req.pack):
            return {"error": "非法领域包名"}
        tool_dir = os.path.join(PACKS_DIR, req.pack, "tools")
        if not os.path.isfile(os.path.join(tool_dir, req.name + ".py")):
            return {"error": f"工具「{req.name}」不存在"}
    elif req.code:
        tool_dir = tempfile.mkdtemp(prefix="sbx_tool_")   # 直传源码落临时目录
        try:
            with open(os.path.join(tool_dir, req.name + ".py"),
                      "w", encoding="utf-8") as f:
                f.write(req.code)
        except OSError:
            shutil.rmtree(tool_dir, ignore_errors=True)   # 落盘失败不残留
            return {"error": "工具源码落盘失败"}
    else:
        tool_dir = TOOLS_DIR
        if not os.path.isfile(os.path.join(tool_dir, req.name + ".py")):
            return {"error": f"工具「{req.name}」不存在"}
    try:
        res = _run_isolated({"code": _RUNNER, "extra": [req.name, tool_dir, args_json]},
                            extra_env=env_extra)
    finally:
        if req.code:
            # 直传源码的临时目录用后即删（不残留未审批代码）
            try:
                shutil.rmtree(tool_dir, ignore_errors=True)
            except OSError:
                pass
    if "ok" in res:
        out = {"ok": res["ok"]}
        if "result" in res:
            out["result"] = res["result"]
        if "error" in res:
            out["error"] = res["error"]
        return out
    if "error" in res:
        return {"error": res["error"]}
    for line in res.get("output", "").splitlines():
        if line.startswith("__RESULT__"):
            try:
                return json.loads(line[len("__RESULT__"):])
            except json.JSONDecodeError:
                break
    return {"error": f"工具未返回结果（输出: {res.get('output', '')[-500:]}）"}
