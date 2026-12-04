"""沙箱镜像自动构建（PLAN 7.4）。

问题：领域包在 pack.yaml 声明 ``requires_modules`` 后，模块必须存在于**执行
环境**——local 模式是 Agent 进程，sandbox 模式是沙箱容器。此前只有前者被
检查（``importlib.util.find_spec``），后者永远缺失，只能由部署侧手工改
``sandbox/Dockerfile`` 再重建镜像。

本模块做两件事：

1. **构建**：汇总全部已启用包的 ``requires_modules`` → 规范化/去重 → 原子
   写入 ``sandbox/requirements.pack.txt``（构建上下文内）→ 调
   ``docker compose build``（可选 ``up -d`` 让新镜像生效）。
2. **校验口径对齐**：沙箱模式下按沙箱 ``/modules`` 端点的真实结果判定依赖，
   而不是主进程的 ``find_spec``；沙箱不可达时 fail-closed（依赖无法确认即
   视为不可用），绝不静默降级。

安全约束：

- 模块名白名单正则（``^[A-Za-z_][A-Za-z0-9_.\\-]*$``）——依赖清单是写进
  pip requirements 文件的文本，任何换行/选项注入（``-r``、``--index-url``）
  都会被拒绝。
- 清单写入使用「临时文件 + 原子替换」，避免构建读到半截文件。
- 构建命令用参数列表（不经 shell），超时与输出上限显式设定。
"""
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, custom_tools

logger = logging.getLogger(__name__)

# requirements 行白名单：字母/数字/下划线/点/连字符，首字符不能是 - 或 .
_MODULE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_MAX_OUTPUT = 4000
_modules_cache: dict = {"key": None, "t": 0.0, "value": {}}
_MODULES_TTL = 30.0


def normalize_modules(raw) -> list[str]:
    """规范化模块名列表：去空白、去重、排序；非法名直接剔除（fail-closed）。"""
    out: set[str] = set()
    for item in raw or []:
        if item is None:
            continue
        name = str(item).strip()
        if not name:
            continue
        if not _MODULE_PATTERN.match(name):
            logger.warning(f"[sandbox-build] 忽略非法模块名: {name!r}")
            continue
        out.add(name)
    return sorted(out)


def collect_requires_modules() -> dict[str, list[str]]:
    """汇总已启用包的依赖声明 → {模块名: [声明它的包名, ...]}。

    覆盖 status 非 ok 的包：因缺模块而 unavailable 的包正是本功能要修复的
    对象，不能因为「当前不可用」就把它声明的依赖漏掉。
    """
    from . import packs

    result: dict[str, list[str]] = {}
    for p in packs.scan_packs():
        if not packs.is_enabled(p):
            continue
        for mod in normalize_modules(p.get("requires_modules") or []):
            result.setdefault(mod, []).append(p["name"])
    return {k: sorted(set(v)) for k, v in sorted(result.items())}


def requirements_text(modules: list[str]) -> str:
    lines = [
        "# 由 PLAN 7.4 沙箱镜像自动构建生成，请勿手工编辑。",
        "# 来源：packs/*/pack.yaml 的 requires_modules（仅已启用包）。",
        "# 修改依赖请改包清单后重新触发构建（管理端点 /api/admin/sandbox/rebuild）。",
    ]
    lines.extend(modules)
    return "\n".join(lines) + "\n"


def write_requirements(modules: list[str] | None = None,
                       path: Path | None = None) -> tuple[list[str], Path]:
    """原子写入依赖清单，返回 (规范化模块列表, 文件路径)。"""
    mods = normalize_modules(modules) if modules is not None \
        else normalize_modules(collect_requires_modules().keys())
    target = Path(path or config.SANDBOX_REQUIREMENTS_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".requirements.", suffix=".tmp",
                               dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(requirements_text(mods))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return mods, target


def read_requirements(path: Path | None = None) -> list[str]:
    target = Path(path or config.SANDBOX_REQUIREMENTS_FILE)
    if not target.is_file():
        return []
    out = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


# ------------------------------------------------------------ 校验口径对齐

def _sandbox_headers() -> dict:
    headers = {"Accept": "application/json"}
    if config.SANDBOX_AUTH_TOKEN:
        headers["X-Sandbox-Token"] = config.SANDBOX_AUTH_TOKEN
    return headers


def sandbox_modules(names: list[str]) -> dict[str, bool] | None:
    """查询沙箱内模块可用性；沙箱不可达返回 None（调用方 fail-closed）。

    结果按模块名集合缓存 30 秒：包扫描在启动与每次热重载时都会跑，避免每包
    一次 HTTP 往返。
    """
    wanted = sorted(set(names))
    if not wanted:
        return {}
    if not config.SANDBOX_URL:
        return None
    key = tuple(wanted)
    now = time.time()
    if _modules_cache["key"] == key and now - _modules_cache["t"] < _MODULES_TTL:
        return dict(_modules_cache["value"])
    query = urllib.parse.urlencode({"names": ",".join(wanted)})
    url = config.SANDBOX_URL.rstrip("/") + "/modules?" + query
    try:
        req = urllib.request.Request(url, headers=_sandbox_headers())
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        mods = data.get("modules")
        if not isinstance(mods, dict):
            return None
        value = {str(k): bool(v) for k, v in mods.items()}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # 旧镜像没有 /modules 端点：报「不可达」会误导运维去查网络，
            # 实际原因只有一个——镜像版本落后，需要重建（正是本功能的入口）。
            logger.warning("[sandbox-build] 沙箱镜像缺少 /modules 端点"
                           "（镜像版本过旧，请重建沙箱镜像）")
        else:
            logger.warning(f"[sandbox-build] 沙箱模块探测失败（fail-closed）: {e}")
        return None
    except Exception as e:
        logger.warning(f"[sandbox-build] 沙箱模块探测失败（fail-closed）: {e}")
        return None
    _modules_cache.update({"key": key, "t": now, "value": value})
    return dict(value)


def invalidate_modules_cache() -> None:
    _modules_cache.update({"key": None, "t": 0.0, "value": {}})


def missing_modules(modules: list[str]) -> tuple[list[str], str]:
    """按当前执行模式判定缺失模块，返回 (缺失列表, 口径)。

    口径 ∈ ``local``（Agent 进程）/ ``sandbox``（容器内实际结果）/
    ``sandbox-down``（沙箱不可达，无法确认依赖 → 全部视为缺失，fail-closed）。
    """
    mods = normalize_modules(modules)
    if not mods:
        return [], "local"
    mode = custom_tools.exec_mode()
    if mode in ("sandbox", "sandbox-down"):
        if mode == "sandbox-down":
            return mods, "sandbox-down"
        found = sandbox_modules(mods)
        if found is None:
            return mods, "sandbox-down"
        return [m for m in mods if not found.get(m, False)], "sandbox"
    import importlib.util

    missing = []
    for m in mods:
        try:
            if importlib.util.find_spec(m) is None:
                missing.append(m)
        except (ImportError, ValueError):
            missing.append(m)
    return missing, "local"


# ---------------------------------------------------------------- 镜像构建

def docker_available() -> bool:
    return shutil.which("docker") is not None


def _run(cmd: list[str], timeout: float) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, cwd=str(config.PROJECT_ROOT))
    except subprocess.TimeoutExpired:
        return -1, f"命令超时（>{int(timeout)}s）：{' '.join(cmd)}"
    except Exception as e:
        logger.error(f"[sandbox-build] 构建命令失败: {e}")
        return -1, f"构建命令启动失败（{type(e).__name__}）"
    output = ((proc.stdout or "") + (proc.stderr or ""))[-_MAX_OUTPUT:]
    return proc.returncode, output


def build_image(dry_run: bool = True, recreate: bool = True) -> dict:
    """按包依赖重建沙箱镜像。

    dry_run=True（默认）只汇总并写清单，不调 docker；真实构建需要显式
    dry_run=False。返回结构化结果，失败时 status=error 且 message 可读。
    """
    mapping = collect_requires_modules()
    modules = sorted(mapping)
    result = {
        "status": "ok",
        "dry_run": dry_run,
        "modules": modules,
        "declared_by": mapping,
        "requirements_file": str(config.SANDBOX_REQUIREMENTS_FILE),
        "image": "poc-sandbox:latest",
    }
    try:
        mods, path = write_requirements(modules)
    except OSError as e:
        logger.error(f"[sandbox-build] 依赖清单写入失败: {e}")
        result.update(status="error", message="依赖清单写入失败（详见服务日志）")
        return result
    result["modules"] = mods
    if dry_run:
        result["message"] = (
            f"已生成依赖清单（{len(mods)} 个模块）；未执行构建。"
            "如需生效请以 dry_run=false 触发。")
        return result
    if not docker_available():
        result.update(status="error",
                      message="未找到 docker 命令，无法构建沙箱镜像")
        return result
    base = ["docker", "compose", "-f", str(config.SANDBOX_COMPOSE_FILE)]
    code, output = _run([*base, "build",
                         "--build-arg",
                         f"SANDBOX_PIP_INDEX_URL={config.SANDBOX_PIP_INDEX_URL}"],
                        config.SANDBOX_BUILD_TIMEOUT)
    result["output"] = output
    if code != 0:
        result.update(status="error",
                      message=f"镜像构建失败（退出码 {code}，详见 output）")
        return result
    if recreate:
        code, output = _run([*base, "up", "-d"], 120)
        result["output"] = (result.get("output", "") + "\n" + output)[-_MAX_OUTPUT:]
        if code != 0:
            result.update(status="error",
                          message=f"镜像已构建但容器重启失败（退出码 {code}）")
            return result
    invalidate_modules_cache()
    result["message"] = (f"沙箱镜像已重建并重启（{len(modules)} 个包依赖模块）。")
    return result
