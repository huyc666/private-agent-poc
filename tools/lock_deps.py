#!/usr/bin/env python
"""依赖锁定生成与校验（v0.74，spec：docs/specs/supply-chain-lock-v0.74.md）。

用法（在项目根目录，用已装好运行时的 venv 解释器执行）：
    python tools/lock_deps.py              # 重新生成 requirements.lock / requirements-dev.lock
    python tools/lock_deps.py --check      # 校验 lock 与源清单一致（不联网）
    python tools/lock_deps.py --only runtime

设计要点：
- 版本来自**当前解释器已安装**的发行版，而不是重新解析：锁出来的一定是
  跑过回归的那一套组合；不做升级/降级。
- 依赖闭包按 win32 / linux / darwin 三种 sys_platform 各算一次，只在一个平台
  出现的包写入环境标记，使同一份 lock 可在 Windows 与 Linux 部署机上使用。
- 哈希取自 PyPI JSON API 中该版本的**全部** wheel 与 sdist，因此各平台都能
  `pip install --require-hashes`；结果缓存在 `.runtime/pypi-cache/`。
- lock 头部写 `# source-sha256:`，源清单改动而未重锁时 `--check` 立即失败。

退出码：0 成功/一致；1 校验失败；2 用法错误。
"""
import argparse
import collections
import hashlib
import importlib.metadata as metadata
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / ".runtime" / "pypi-cache"

RUNTIME_SOURCE = "requirements.txt"
RUNTIME_LOCK = "requirements.lock"
DEV_SOURCE = "requirements-dev.txt"
DEV_LOCK = "requirements-dev.lock"

# 生成 lock 时覆盖的平台；顺序决定标记的书写顺序。
PLATFORMS = ("win32", "linux", "darwin")

_HEADER_KEYS = ("source-sha256", "generated-at", "generator", "python", "hash-algorithm")


# ---------------------------------------------------------------- 源清单解析

def _read_requirements(path: Path) -> list[Requirement]:
    reqs: list[Requirement] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        reqs.append(Requirement(line))
    return reqs


def _source_digest(path: Path) -> str:
    """源清单指纹：按 LF 规范化后计算，避免 core.autocrlf 让指纹随检出而变。"""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- 依赖闭包

def _installed() -> dict[str, object]:
    found: dict[str, object] = {}
    for dist in metadata.distributions():
        name = canonicalize_name(dist.metadata["Name"] or "")
        if name:
            found.setdefault(name, dist)
    return found


def _env_for(platform: str) -> dict[str, str]:
    env = default_environment()
    if platform == "win32":
        env.update(sys_platform="win32", platform_system="Windows",
                   os_name="nt", platform_machine="AMD64")
    elif platform == "linux":
        env.update(sys_platform="linux", platform_system="Linux",
                   os_name="posix", platform_machine="x86_64")
    else:
        env.update(sys_platform="darwin", platform_system="Darwin",
                   os_name="posix", platform_machine="arm64")
    return env


def _remote_version(name: str, specifiers: list[str]) -> str:
    """当前平台缺装（只在别的平台需要）的包，按 PyPI 上满足约束的最高版本补位。"""
    payload = _pypi_json(name)
    allowed = [SpecifierSet(s) for s in specifiers if s]
    candidates = []
    for version, files in (payload.get("releases") or {}).items():
        if not files or all(f.get("yanked") for f in files):
            continue
        try:
            parsed = Version(version)
        except InvalidVersion:
            continue
        if parsed.is_prerelease:
            continue
        if all(parsed in spec for spec in allowed):
            candidates.append(parsed)
    if not candidates:
        raise SystemExit(f"{name} 在 PyPI 上找不到满足 {specifiers} 的版本")
    return str(max(candidates))


def _requires_of(name: str, version: str, dists: dict[str, object]) -> list[str]:
    dist = dists.get(name)
    if dist is not None and dist.version == version:
        return list(dist.requires or [])
    info = _pypi_json(name, version).get("info") or {}
    return list(info.get("requires_dist") or [])


def _closure(direct: list[Requirement], env: dict[str, str],
             dists: dict[str, object]) -> dict[str, str]:
    """计算在某平台下实际需要的包 → 版本。

    标记按「不启用任何 extra」与「启用已声明的 extra」两种情况求值，
    与 pip 的解析规则一致（extra 只在父需求声明时才生效）。当前平台缺装
    的包（例如 Linux 专用的 uvloop）按 PyPI 元数据补位。
    """
    chosen: dict[str, str] = {}
    specs: dict[str, list[str]] = collections.defaultdict(list)
    extras_done: dict[str, frozenset[str]] = {}
    queue: collections.deque[tuple[Requirement, frozenset[str]]] = collections.deque(
        (r, frozenset()) for r in direct)
    while queue:
        req, inherited = queue.popleft()
        name = canonicalize_name(req.name)
        extras = frozenset(req.extras) | inherited
        specs[name].append(str(req.specifier))
        if name in chosen and extras <= extras_done.get(name, frozenset()) \
                and Version(chosen[name]) in SpecifierSet(str(req.specifier)):
            continue
        dist = dists.get(name)
        if dist is not None and Version(dist.version) in SpecifierSet(str(req.specifier)):
            version = dist.version
        else:
            version = _remote_version(name, specs[name])
        chosen[name] = version
        extras = extras | extras_done.get(name, frozenset())
        extras_done[name] = extras
        for raw in _requires_of(name, version, dists):
            child = Requirement(raw)
            if child.marker is None:
                queue.append((child, frozenset()))
                continue
            for extra in ("",) + tuple(sorted(extras)):
                if child.marker.evaluate({**env, "extra": extra}):
                    queue.append((child, frozenset()))
                    break
    return chosen


def _check_constraints(direct: list[Requirement], versions: dict[str, str]) -> list[str]:
    problems = []
    for req in direct:
        name = canonicalize_name(req.name)
        if name not in versions:
            problems.append(f"{req} 未被解析进闭包")
            continue
        if req.specifier and versions[name] not in req.specifier:
            problems.append(f"{req} 与已安装版本 {versions[name]} 冲突")
    return problems


# ---------------------------------------------------------------- 哈希抓取

def _pypi_json(name: str, version: str | None = None) -> dict:
    """取 PyPI 元数据并缓存；version 为 None 时取项目级（含全部发布版本）。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / (f"{name}-{version}.json" if version else f"{name}.json")
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    base = os.environ.get("LOCK_DEPS_PYPI_JSON_BASE", "https://pypi.org/pypi").rstrip("/")
    url = f"{base}/{name}/{version}/json" if version else f"{base}/{name}/json"
    last = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                payload = json.load(resp)
            path.write_text(json.dumps(payload), encoding="utf-8")
            return payload
        except (urllib.error.URLError, OSError, ValueError) as e:  # noqa: PERF203
            last = e
            time.sleep(2.0 * (attempt + 1))
    label = f"{name}=={version}" if version else name
    raise SystemExit(f"获取 {label} 的 PyPI 元数据失败：{type(last).__name__}: {last}")


def _hashes_for(name: str, version: str) -> list[str]:
    payload = _pypi_json(name, version)
    digests = set()
    for item in payload.get("urls", []):
        if item.get("yanked") or item.get("packagetype") not in ("bdist_wheel", "sdist"):
            continue
        digest = (item.get("digests") or {}).get("sha256")
        if digest:
            digests.add(digest)
    if not digests:
        raise SystemExit(f"{name}=={version} 在 PyPI 上没有可用的 sha256 制品")
    return sorted(digests)


# ---------------------------------------------------------------- 渲染

def _marker(platforms: set[str]) -> str:
    if platforms >= set(PLATFORMS):
        return ""
    missing = [p for p in PLATFORMS if p not in platforms]
    if len(missing) < len(platforms):
        if len(missing) == 1:
            return f'sys_platform != "{missing[0]}"'
        return " and ".join(f'sys_platform != "{p}"' for p in missing)
    if len(platforms) == 1:
        return f'sys_platform == "{next(iter(platforms))}"'
    return " or ".join(f'sys_platform == "{p}"' for p in PLATFORMS if p in platforms)


def _render(name: str, source: Path, source_digest: str, entries: list[tuple[str, str, str]],
            hashes: dict[str, list[str]], constraint: str = "") -> str:
    # 头部一律用 ASCII：pip-audit / pip-requirements-parser 在中文 Windows 上
    # 会按 GBK 解码 lock 文件，非 ASCII 注释会直接抛 UnicodeDecodeError。
    lines = [
        f"# {name} lockfile - generated by tools/lock_deps.py; do not edit by hand.",
        f"# source: {source.name}",
        f"# source-sha256: {source_digest}",
        f"# generated-at: {time.strftime('%Y-%m-%dT%H:%M:%S%z')}",
        f"# generator: tools/lock_deps.py (v0.74)",
        f"# python: {sys.version.split()[0]}",
        "# hash-algorithm: sha256",
        "# install: pip install --require-hashes -r "
        + (RUNTIME_LOCK if name == "runtime" else DEV_LOCK),
    ]
    if constraint:
        lines.append(f"# constraint: -c {constraint}")
    lines.append("")
    if constraint:
        lines.append(f"-c {constraint}")
        lines.append("")
    for pkg_name, version, marker in entries:
        suffix = f" ; {marker}" if marker else ""
        lines.append(f"{pkg_name}=={version}{suffix} \\")
        digests = hashes[pkg_name]
        for index, digest in enumerate(digests):
            tail = "" if index == len(digests) - 1 else " \\"
            lines.append(f"    --hash=sha256:{digest}{tail}")
    lines.append("")
    return "\n".join(lines)


def _build(scope: str, dists: dict[str, object], constraint: str = "") -> tuple[str, int]:
    if scope == "runtime":
        source = ROOT / RUNTIME_SOURCE
        lock_name = RUNTIME_LOCK
        extra_direct: list[Requirement] = []
    else:
        source = ROOT / DEV_SOURCE
        lock_name = DEV_LOCK
        extra_direct = _read_requirements(source)
    direct = _read_requirements(ROOT / RUNTIME_SOURCE) + extra_direct

    per_platform = {p: _closure(direct, _env_for(p), dists) for p in PLATFORMS}
    problems = []
    for platform, versions in per_platform.items():
        problems.extend(f"[{platform}] {msg}" for msg in _check_constraints(direct, versions))
    if problems:
        raise SystemExit("版本约束不满足：\n  " + "\n  ".join(problems))

    # dev lock 只列开发工具链自身的包，运行时部分由 -c requirements.lock 约束。
    if scope == "dev":
        runtime_only = _read_requirements(ROOT / RUNTIME_SOURCE)
        runtime_names = set()
        for platform in PLATFORMS:
            runtime_names.update(_closure(runtime_only, _env_for(platform), dists))
        per_platform = {p: {k: v for k, v in per_platform[p].items() if k not in runtime_names}
                        for p in PLATFORMS}

    names = sorted({n for versions in per_platform.values() for n in versions})
    versions: dict[str, str] = {}
    markers: dict[str, str] = {}
    for name in names:
        present = {p for p in PLATFORMS if name in per_platform[p]}
        found = {per_platform[p][name] for p in present}
        if len(found) > 1:
            raise SystemExit(f"{name} 在不同平台解析到不同版本：{sorted(found)}")
        versions[name] = found.pop()
        markers[name] = _marker(present)

    with ThreadPoolExecutor(max_workers=8) as pool:
        hashes = dict(zip(names, pool.map(lambda n: _hashes_for(n, versions[n]), names)))

    entries = [(n, versions[n], markers[n]) for n in names]
    text = _render(scope, source, _source_digest(source), entries, hashes, constraint)
    (ROOT / lock_name).write_text(text, encoding="utf-8", newline="\n")
    return lock_name, len(entries)


# ---------------------------------------------------------------- 校验

def _parse_lock(path: Path) -> tuple[dict[str, str], dict[str, int], dict[str, str]]:
    """返回 (header, 包→版本, 包→哈希数)。"""
    header: dict[str, str] = {}
    versions: dict[str, str] = {}
    hashes: dict[str, int] = {}
    current = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            body = line.lstrip("# ").strip()
            if ":" in body:
                key, value = body.split(":", 1)
                if key.strip() in _HEADER_KEYS:
                    header[key.strip()] = value.strip()
            continue
        if line.startswith("--hash=sha256:"):
            if current:
                hashes[current] = hashes.get(current, 0) + 1
            continue
        if line.startswith("-"):
            continue
        spec = line.rstrip("\\").strip()
        if "==" not in spec:
            continue
        name, rest = spec.split("==", 1)
        name = canonicalize_name(name.split(";")[0].strip())
        version = rest.split()[0].split(";")[0].strip()
        versions[name] = version
        hashes.setdefault(name, 0)
        current = name
    return header, versions, hashes


def _check(scope: str, dists: dict[str, object], constraint: str = "") -> list[str]:
    lock_path = ROOT / (RUNTIME_LOCK if scope == "runtime" else DEV_LOCK)
    if not lock_path.exists():
        return [f"{lock_path.name} 不存在，请先运行 python tools/lock_deps.py"]
    source = ROOT / (RUNTIME_SOURCE if scope == "runtime" else DEV_SOURCE)
    header, locked, hashes = _parse_lock(lock_path)
    problems = []

    expected = _source_digest(source)
    if header.get("source-sha256") != expected:
        problems.append(
            f"{lock_path.name} 的源指纹与 {source.name} 不一致"
            f"（lock={header.get('source-sha256') or '缺失'}，当前={expected}），"
            "请重新运行 python tools/lock_deps.py")

    missing_hash = sorted(n for n, count in hashes.items() if count == 0)
    if missing_hash:
        problems.append(f"{lock_path.name} 中以下包缺少哈希：{', '.join(missing_hash)}")

    runtime_direct = _read_requirements(ROOT / RUNTIME_SOURCE)
    if scope == "dev":
        dev_direct = runtime_direct + _read_requirements(ROOT / DEV_SOURCE)
    else:
        dev_direct = runtime_direct

    # lock 覆盖全部目标平台，校验也按平台并集比对，避免把别的平台专用包当成多余。
    versions: dict[str, str] = {}
    runtime_names: set[str] = set()
    for platform in PLATFORMS:
        env = _env_for(platform)
        base = _closure(runtime_direct, env, dists)
        runtime_names.update(base)
        for name, version in _closure(dev_direct, env, dists).items():
            if scope == "dev" and name in base:
                continue
            if versions.setdefault(name, version) != version:
                problems.append(f"{name} 在不同平台解析到不同版本：{versions[name]} / {version}")

    for name, version in sorted(versions.items()):
        if name not in locked:
            problems.append(f"{lock_path.name} 缺少 {name}=={version}")
        elif locked[name] != version:
            problems.append(f"{name} 锁定为 {locked[name]}，当前环境为 {version}")
    stale = sorted(set(locked) - set(versions))
    if stale:
        problems.append(f"{lock_path.name} 含当前闭包不需要的包：{', '.join(stale)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="依赖锁定生成与校验（v0.74）")
    parser.add_argument("--check", action="store_true", help="只校验，不生成")
    parser.add_argument("--only", choices=("runtime", "dev"), default=None,
                        help="只处理运行时或开发工具链")
    args = parser.parse_args(argv)

    scopes = [args.only] if args.only else ["runtime", "dev"]
    dists = _installed()

    if args.check:
        failed = False
        for scope in scopes:
            problems = _check(scope, dists)
            if problems:
                failed = True
                print(f"[{scope}] 校验失败：", file=sys.stderr)
                for item in problems:
                    print(f"  - {item}", file=sys.stderr)
            else:
                print(f"[{scope}] 一致")
        return 1 if failed else 0

    for scope in scopes:
        constraint = RUNTIME_LOCK if scope == "dev" else ""
        name, count = _build(scope, dists, constraint)
        print(f"[{scope}] 已生成 {name}（{count} 个包）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
