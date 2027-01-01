#!/usr/bin/env python
"""P24.2/P24.3 前端供应链门禁与证据生成。

用法（在项目根目录）：
    python tools/frontend_supply.py --check              # 离线校验 lock 与构建产物
    python tools/frontend_supply.py --sbom               # 生成 docs/sbom/frontend-<ver>.cdx.json
    python tools/frontend_supply.py --audit              # 运行 npm audit 并写 docs/sbom/frontend-audit-<ver>.json
    python tools/frontend_supply.py --audit --registry https://registry.npmjs.org

判定口径（docs/specs/24.2-frontend-build-browser-baseline.md §6）：
- lock 必须 lockfileVersion 3，根依赖与 package.json 一致，全部传递包有 version/integrity，
  且不得来自 http://、git、file 等非 HTTPS registry 来源。
- 构建产物必须与 manifest 哈希一致、无缺件/篡改/多余文件、源码哈希未漂移；
  产物不得含 sourcemap 引用或外部 http(s) 链接。
- npm audit 网络失败、结果不可解析或缺少漏洞数据一律判“未完成/失败”，不得记为通过；
  直接依赖命中任何已知漏洞即阻断，传递依赖 high/critical 阻断，其余显式记录。

退出码：0 通过；1 校验失败/未完成；2 用法错误。
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = Path("web/assets/dist")
MANIFEST = DIST_DIR / "manifest.json"
LEGACY_SSE = Path("web/assets/chat/sse.js")
MEMORY_JS = Path("web/assets/dist/memory.js")
MAIN_JS = Path("web/assets/console/main.js")
CONSOLE_CSS = Path("web/assets/console/console.css")
MEMORY_SOURCES_DIR = Path("web/ui/memory")
EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
SEVERITIES = {"info", "low", "moderate", "high", "critical"}
BLOCKING_TRANSITIVE = {"high", "critical"}
BAD_SOURCE_PREFIXES = ("http://", "git+", "git:", "github:", "file:", "link:")
REQUIRED_FILES = ("sse.js", "memory.js")
MEMORY_RAW_BUDGET = 480 * 1024
MEMORY_GZIP_BUDGET = 150 * 1024
MAIN_JS_BASELINE = 151092
CSS_BASELINE = 31551
CSS_INCREASE_BUDGET = 8 * 1024
BARE_VUE_IMPORT = re.compile(
    r"""(?:from\s*|import\s*\(\s*|import\s+)['"]vue['"]""")
# Vue runtime 自带的非网络字符串字面量：w3.org 的 XML 命名空间标识符
# （createElementNS 使用）与生产错误提示里的文档链接（只拼进错误文案，从不请求）。
# 除这些字面量外，memory.js 中出现任何外部 URL 仍然失败。
FRAMEWORK_NON_NETWORK_LITERALS = (
    "http://www.w3.org/2000/svg",
    "http://www.w3.org/1998/Math/MathML",
    "http://www.w3.org/1999/xlink",
    "https://vuejs.org/error-reference/#runtime-",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _direct_dependencies(package: dict) -> dict[str, str]:
    merged: dict[str, str] = {}
    for group in ("dependencies", "devDependencies"):
        value = package.get(group) or {}
        if not isinstance(value, dict):
            raise ValueError(f"package.json {group} 必须是对象")
        merged.update(value)
    return merged


def check_package(root: Path) -> list[str]:
    errors: list[str] = []
    package = _load_json(root / "package.json")
    nvmrc = root / ".nvmrc"
    if not nvmrc.is_file() or nvmrc.read_text(encoding="utf-8").strip() != "24.22.0":
        errors.append(".nvmrc 必须固定 Node 24.22.0")
    if package.get("packageManager") != "npm@12.2.1":
        errors.append("packageManager 必须固定 npm@12.2.1")
    if package.get("engines") != {"node": "24.22.0", "npm": "12.2.1"}:
        errors.append("engines 必须固定 node 24.22.0 / npm 12.2.1")
    try:
        direct = _direct_dependencies(package)
    except ValueError as exc:
        return errors + [str(exc)]
    if not direct:
        errors.append("package.json 缺少依赖声明")
    for name, version in sorted(direct.items()):
        if not isinstance(version, str) or not EXACT_VERSION.fullmatch(version):
            errors.append(f"直接依赖版本未精确固定: {name}={version!r}")
    return errors


def check_lock(root: Path) -> list[str]:
    errors: list[str] = []
    package = _load_json(root / "package.json")
    direct = _direct_dependencies(package)
    lock = _load_json(root / "package-lock.json")
    if lock.get("lockfileVersion") != 3:
        errors.append("package-lock.json lockfileVersion 必须为 3")
    packages = lock.get("packages")
    if not isinstance(packages, dict) or not packages:
        return errors + ["package-lock.json 缺少 packages 映射"]
    root_entry = packages.get("") or {}
    for group in ("dependencies", "devDependencies"):
        expected = package.get(group) or {}
        actual = root_entry.get(group) or {}
        if actual != expected:
            errors.append(f"lock 根 {group} 与 package.json 不一致")
    for name, version in sorted(direct.items()):
        entry = packages.get(f"node_modules/{name}")
        if not entry:
            errors.append(f"lock 缺少直接依赖: {name}")
        elif entry.get("version") != version:
            errors.append(
                f"lock 直接依赖版本漂移: {name} lock={entry.get('version')} "
                f"package.json={version}")
    for key, entry in sorted(packages.items()):
        if key == "" or not isinstance(entry, dict) or entry.get("link"):
            continue
        name = key.split("node_modules/")[-1]
        if not entry.get("version"):
            errors.append(f"lock 缺 version: {key}")
        if not entry.get("integrity"):
            errors.append(f"lock 缺 integrity: {key}")
        resolved = str(entry.get("resolved") or "")
        if resolved and not resolved.startswith("https://"):
            errors.append(f"lock 来源非 HTTPS: {key} -> {resolved}")
        if resolved.startswith(BAD_SOURCE_PREFIXES) or "://" in resolved and not resolved.startswith("https://"):
            errors.append(f"lock 来源被禁止: {key} -> {resolved}")
    return errors


def check_artifacts(root: Path) -> list[str]:
    errors: list[str] = []
    dist = root / DIST_DIR
    manifest_path = root / MANIFEST
    if not manifest_path.is_file():
        return [f"缺少构建产物清单: {MANIFEST.as_posix()}"]
    try:
        manifest = _load_json(manifest_path)
    except (OSError, ValueError) as exc:
        return [f"产物清单不可解析: {exc}"]
    if manifest.get("version") != 2:
        errors.append("产物清单 version 必须为 2")
    files = manifest.get("files")
    if not isinstance(files, dict):
        errors.append("产物清单 files 必须是对象")
        files = {}
    for name in REQUIRED_FILES:
        if name not in files:
            errors.append(f"产物清单必须登记运行时资产 {name}")
    for name in sorted(files):
        if name not in REQUIRED_FILES:
            errors.append(f"产物清单登记了未许可的产物: {name}")
    if "manifest.json" in files:
        errors.append("产物清单不得登记自身哈希: manifest.json")
    sources = manifest.get("sources")
    if not isinstance(sources, dict) or not sources:
        errors.append("产物清单必须登记源码哈希")
        sources = sources if isinstance(sources, dict) else {}
    for name, digest in sorted(files.items()):
        target = dist / name
        if not target.is_file():
            errors.append(f"产物缺件: {name}")
            continue
        if _sha256(target) != digest:
            errors.append(f"产物哈希不匹配（篡改或过期）: {name}")
        if _sha256(dist / "manifest.json") == digest:
            errors.append("产物清单不得登记自身哈希")
    if dist.is_dir():
        listed = set(files) | {"manifest.json"}
        for item in sorted(dist.rglob("*")):
            if item.is_file() and item.relative_to(dist).as_posix() not in listed:
                errors.append(f"产物目录存在未登记文件: {item.relative_to(dist).as_posix()}")
    for rel, digest in sorted(sources.items()):
        source = root / rel
        if not source.is_file():
            errors.append(f"产物来源文件缺失: {rel}")
        elif _sha256(source) != digest:
            errors.append(f"构建产物已过期: {rel} 已变更，请重新 npm run build")
    for name in sorted(files):
        target = dist / name
        if not target.is_file():
            continue
        text = target.read_text(encoding="utf-8", errors="replace")
        if "sourceMappingURL" in text:
            errors.append(f"产物含 sourcemap 引用: {name}")
        external_text = text
        for literal in FRAMEWORK_NON_NETWORK_LITERALS:
            external_text = external_text.replace(literal, "")
        if re.search(r"https?://", external_text):
            errors.append(f"产物含外部 URL: {name}")
    if "web/ui/sse.ts" not in sources:
        errors.append("产物清单必须登记源码 web/ui/sse.ts")
    if "web/ui/memory/main.ts" not in sources:
        errors.append("产物清单必须登记源码 web/ui/memory/main.ts")
    memory_dir = root / MEMORY_SOURCES_DIR
    actual_sources: set[str] = set()
    if memory_dir.is_dir():
        for item in memory_dir.rglob("*"):
            if item.is_file():
                actual_sources.add(item.relative_to(root).as_posix())
    listed_sources = {key for key in sources if key.startswith("web/ui/memory/")}
    if actual_sources != listed_sources:
        errors.append(
            "memory 源码清单不一致: 未登记="
            + repr(sorted(actual_sources - listed_sources))
            + " 多余=" + repr(sorted(listed_sources - actual_sources)))
    memory_path = root / MEMORY_JS
    if memory_path.is_file():
        raw = memory_path.read_bytes()
        if len(raw) > MEMORY_RAW_BUDGET:
            errors.append(
                f"memory.js 原始体积预算超限: {len(raw)} > {MEMORY_RAW_BUDGET}")
        gzipped = len(gzip.compress(raw, compresslevel=9))
        if gzipped > MEMORY_GZIP_BUDGET:
            errors.append(
                f"memory.js gzip 体积预算超限: {gzipped} > {MEMORY_GZIP_BUDGET}")
        text = raw.decode("utf-8", errors="replace")
        if BARE_VUE_IMPORT.search(text):
            errors.append("memory.js 不得含未打包的 vue 裸导入")
    main_js = root / MAIN_JS
    if not main_js.is_file():
        errors.append("缺少 web/assets/console/main.js")
    elif main_js.stat().st_size >= MAIN_JS_BASELINE:
        errors.append(
            f"web/assets/console/main.js 未小于 24.2 基线: "
            f"{main_js.stat().st_size} >= {MAIN_JS_BASELINE}")
    css = root / CONSOLE_CSS
    if not css.is_file():
        errors.append("缺少 web/assets/console/console.css")
    elif css.stat().st_size > CSS_BASELINE + CSS_INCREASE_BUDGET:
        errors.append(
            f"web/assets/console/console.css 增幅预算超限: {css.stat().st_size} > "
            f"{CSS_BASELINE + CSS_INCREASE_BUDGET}")
    legacy = root / LEGACY_SSE
    if not legacy.is_file() or "'/assets/dist/sse.js'" not in legacy.read_text(encoding="utf-8"):
        errors.append("web/assets/chat/sse.js 必须保留兼容路径并 re-export /assets/dist/sse.js")
    return errors


def check_all(root: Path = ROOT) -> list[str]:
    return check_package(root) + check_lock(root) + check_artifacts(root)


def _project_version(root: Path) -> str:
    package = _load_json(root / "package.json")
    version = str(package.get("version") or "").strip()
    if not version:
        raise ValueError("package.json 缺少 version")
    return version


def _run(cmd: list[str], root: Path, timeout: int = 300) -> subprocess.CompletedProcess:
    executable = shutil.which(cmd[0])
    if not executable:
        raise OSError(f"找不到命令: {cmd[0]}")
    return subprocess.run([executable, *cmd[1:]], cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def _normalize_purl(purl: str) -> str:
    return str(purl or "").split("?", 1)[0]


def generate_sbom(root: Path = ROOT) -> Path:
    version = _project_version(root)
    out = root / "docs" / "sbom" / f"frontend-{version}.cdx.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp.json")
    try:
        proc = _run([
            "npx", "--no-install", "cyclonedx-npm", "--package-lock-only",
            "--output-format", "JSON", "--spec-version", "1.5",
            "--output-file", str(tmp),
        ], root)
    except (OSError, subprocess.TimeoutExpired) as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"cyclonedx-npm 生成 SBOM 失败: {exc}") from exc
    if proc.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            "cyclonedx-npm 生成 SBOM 失败: " + (proc.stderr or proc.stdout).strip()[-400:])
    data = json.loads(tmp.read_text(encoding="utf-8"))
    tmp.unlink(missing_ok=True)
    data.pop("serialNumber", None)
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        metadata.pop("timestamp", None)
    components = data.get("components") or []
    for component in components:
        component["purl"] = _normalize_purl(component.get("purl", ""))
        props = {item.get("name"): item.get("value")
                 for item in component.get("properties") or []
                 if isinstance(item, dict)}
        if props.get("cdx:npm:package:development") == "true":
            component["scope"] = "optional"
        elif not component.get("scope"):
            component["scope"] = "required"
    data["components"] = sorted(
        components, key=lambda item: (str(item.get("purl", "")), str(item.get("bom-ref", ""))))
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    return out


def evaluate_audit(payload: dict, direct_names: set[str]) -> tuple[bool, list[str], list[str]]:
    if not isinstance(payload, dict):
        return False, ["audit 结果不可解析"], []
    if "metadata" not in payload or "vulnerabilities" not in payload:
        return False, ["audit 结果缺少漏洞数据"], []
    vulns = payload.get("vulnerabilities")
    meta = payload.get("metadata", {}).get("vulnerabilities")
    if not isinstance(vulns, dict) or not isinstance(meta, dict) or "total" not in meta:
        return False, ["audit 漏洞数据不完整"], []
    blocking: list[str] = []
    recorded: list[str] = []
    for name, info in sorted(vulns.items()):
        if not isinstance(info, dict):
            return False, [f"audit 记录不可解析: {name}"], []
        severity = str(info.get("severity", "")).lower()
        if severity not in SEVERITIES:
            return False, [f"audit 严重级别未知: {name}={severity!r}"], []
        is_direct = bool(info.get("isDirect")) or name in direct_names
        text = (f"{name} range={info.get('range')} severity={severity} "
                f"direct={str(is_direct).lower()}")
        if is_direct or severity in BLOCKING_TRANSITIVE:
            blocking.append(text)
        else:
            recorded.append(text)
    return (not blocking), blocking, recorded


def run_audit(root: Path = ROOT, registry: str = "") -> int:
    version = _project_version(root)
    out = root / "docs" / "sbom" / f"frontend-audit-{version}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["npm", "audit", "--json"]
    if registry:
        cmd.append(f"--registry={registry}")
    try:
        proc = _run(cmd, root, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"前端 audit 未完成: {exc}", file=sys.stderr)
        return 1
    raw = (proc.stdout or "").strip()
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        fallback = root / "docs" / "sbom" / f"frontend-audit-{version}.raw.txt"
        fallback.write_text((raw + "\n" + (proc.stderr or "")).strip() + "\n",
                            encoding="utf-8")
        print("前端 audit 未完成：输出不可解析（网络/registry 错误），"
              f"原始输出见 {fallback.relative_to(root).as_posix()}", file=sys.stderr)
        return 1
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    package = _load_json(root / "package.json")
    direct_names = set(_direct_dependencies(package))
    ok, blocking, recorded = evaluate_audit(payload, direct_names)
    if not ok:
        message = "；".join(blocking) if blocking else "缺少漏洞数据"
        print(f"前端 audit 未通过/未完成: {message}", file=sys.stderr)
        return 1
    total = payload.get("metadata", {}).get("vulnerabilities", {}).get("total", 0)
    print(f"前端 audit 通过: total={total} blocking=0 recorded={len(recorded)} "
          f"-> {out.relative_to(root).as_posix()}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="P24.2 前端供应链门禁")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="校验 lock 与确定性产物")
    group.add_argument("--sbom", action="store_true", help="生成前端 CycloneDX SBOM")
    group.add_argument("--audit", action="store_true", help="运行 npm audit 并判定")
    parser.add_argument("--registry", default="", help="npm audit 使用的 registry URL")
    args = parser.parse_args()
    if args.sbom:
        try:
            out = generate_sbom()
        except (OSError, ValueError, RuntimeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"已生成前端 SBOM: {out.relative_to(ROOT).as_posix()}")
        return 0
    if args.audit:
        return run_audit(registry=args.registry)
    errors = check_all()
    if errors:
        for error in errors:
            print("FAIL: " + error)
        return 1
    print("前端供应链与构建产物校验通过（lock / manifest / 源码哈希一致）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
