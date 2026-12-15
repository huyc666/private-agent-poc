#!/usr/bin/env python
"""生成 CycloneDX SBOM（v0.74，spec：docs/specs/supply-chain-lock-v0.74.md）。

用法（在项目根目录）：
    python tools/gen_sbom.py                  # 输出 docs/sbom/pap-<version>.cdx.json
    python tools/gen_sbom.py --out path.json  # 指定输出路径
    python tools/gen_sbom.py --version 0.74   # 覆盖自动识别的版本号

数据来源：
- 版本与哈希来自 `requirements.lock`（即实际部署安装的那一套），
  而不是当前解释器里碰巧装了哪些包——这样 SBOM 与锁文件始终同源。
- 许可证与依赖关系取自本机已安装发行版的元数据；未安装的包（例如
  Linux 专用包）只记录名称/版本/哈希，不臆造许可证。

退出码：0 成功；1 锁文件缺失或解析失败；2 用法错误。
"""
import argparse
import json
import re
import sys
from pathlib import Path

from cyclonedx.model import HashAlgorithm, HashType
from cyclonedx.model.bom import Bom
from cyclonedx.model.component import Component, ComponentType
from cyclonedx.model.license import DisjunctiveLicense, LicenseExpression
from cyclonedx.output.json import JsonV1Dot6
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packageurl import PackageURL

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
SOURCE = ROOT / "requirements.txt"
OUT_DIR = ROOT / "docs" / "sbom"
_PACKAGE_LINE = re.compile(r"^([A-Za-z0-9_.\-]+)==([^ ;\\]+)(.*)$")
_HASH_LINE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_VERSION_LINE = re.compile(r"^\*\*版本：v(\d+\.\d+(?:\.\d+)?)\*\*", re.M)


def _project_version() -> str:
    """从 README 顶部读取产品版本号（仓库唯一权威版本标识）。"""
    try:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = _VERSION_LINE.search(text)
    return match.group(1) if match else "0.0.0"


def _parse_lock(path: Path) -> dict[str, dict]:
    """解析锁文件 → {规范化包名: {"version", "hashes"}}。"""
    entries: dict[str, dict] = {}
    current = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        hash_match = _HASH_LINE.search(line)
        if hash_match:
            if current:
                current["hashes"].append(hash_match.group(1))
            continue
        if line.startswith("-"):
            continue
        match = _PACKAGE_LINE.match(line.rstrip("\\").strip())
        if not match:
            continue
        name = canonicalize_name(match.group(1))
        current = {"version": match.group(2), "hashes": []}
        entries[name] = current
    return entries


def _direct_names() -> list[str]:
    """requirements.txt 的直接依赖名（SBOM 里作为根组件的直接依赖）。"""
    names = []
    for raw in SOURCE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        try:
            names.append(canonicalize_name(Requirement(line).name))
        except Exception:  # noqa: BLE001 - 解析失败不阻塞 SBOM 生成
            continue
    return names


def _installed_metadata() -> dict[str, dict]:
    """本机已安装发行版的许可证与依赖声明（未安装的包不在结果里）。"""
    import importlib.metadata as metadata

    result: dict[str, dict] = {}
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        license_expression = (dist.metadata.get("License-Expression") or "").strip()
        requires = list(dist.requires or [])
        result[canonicalize_name(name)] = {
            "license": license_expression,
            "requires": requires,
        }
    return result


def _license_of(info: dict):
    expression = info.get("license") or ""
    if not expression:
        return []
    try:
        return [LicenseExpression(expression)]
    except ValueError:
        return [DisjunctiveLicense(name=expression)]


def _dependencies_of(name: str, info: dict, known: set[str]) -> set[str]:
    """该包在本锁内实际生效的依赖（按当前环境求值 marker）。"""
    deps = set()
    for raw in info.get("requires") or []:
        try:
            requirement = Requirement(raw)
        except Exception:  # noqa: BLE001
            continue
        if requirement.marker is not None and not requirement.marker.evaluate():
            continue
        target = canonicalize_name(requirement.name)
        if target in known:
            deps.add(target)
    return deps


def build(version: str, lock: dict[str, dict], meta: dict[str, dict]) -> Bom:
    bom = Bom()
    root = Component(
        name="private-agent-platform",
        type=ComponentType.APPLICATION,
        version=version,
    )
    bom.metadata.component = root

    components: dict[str, Component] = {}
    for name in sorted(lock):
        entry = lock[name]
        hashes = []
        if entry["hashes"]:
            hashes.append(HashType(alg=HashAlgorithm.SHA_256, content=entry["hashes"][0]))
        info = meta.get(name) or {}
        component = Component(
            name=name,
            type=ComponentType.LIBRARY,
            version=entry["version"],
            purl=PackageURL(type="pypi", name=name, version=entry["version"]),
            hashes=hashes,
            licenses=_license_of(info),
        )
        components[name] = component
        bom.components.add(component)

    known = set(components)
    bom.register_dependency(
        root, [components[n] for n in _direct_names() if n in components])
    for name, component in components.items():
        deps = _dependencies_of(name, meta.get(name) or {}, known)
        bom.register_dependency(
            component, [components[d] for d in sorted(deps) if d != name])
    return bom


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 CycloneDX SBOM（v0.74）")
    parser.add_argument("--out", help="输出文件路径（默认 docs/sbom/pap-<version>.cdx.json）")
    parser.add_argument("--version", help="覆盖自动识别的产品版本号")
    args = parser.parse_args(argv)

    if not LOCK.exists():
        print(f"锁文件不存在：{LOCK}，请先运行 python tools/lock_deps.py", file=sys.stderr)
        return 1
    version = args.version or _project_version()
    lock = _parse_lock(LOCK)
    if not lock:
        print(f"锁文件解析结果为空：{LOCK}", file=sys.stderr)
        return 1

    bom = build(version, lock, _installed_metadata())
    payload = JsonV1Dot6(bom).output_as_string()
    target = Path(args.out) if args.out else OUT_DIR / f"pap-{version}.cdx.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(json.loads(payload), indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8", newline="\n")
    print(f"已生成 {target}（{len(lock)} 个组件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
