"""管理员 CLI：把 packs/<name> 打成 zip 发布到包市场索引目录（7.3）。

用法：
    python tools/pack_market_publish.py <pack-name>

打包前提（fail-closed，防分发未审计内容）：
- 强制模式（配置 PACK_SIGNING_KEY）：包必须已签名且 packsign.verify 通过，
  未通过验签拒绝入索引；
- 开放模式（未配密钥）：打印 warning 后允许（与手工放包同口径）。

产物：PACK_MARKET_INDEX_DIR/<name>-<version>.zip 与同目录 .sha256 旁车。
zip 内部布局：顶层单目录 <name>/（与 packs/<name> 同形）。
"""
import hashlib
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, packs, packsign  # noqa: E402
from server.skills import _SKILLPACK_TEXT_EXTS  # noqa: E402

# 打包时跳过的目录名（缓存/版本控制/系统残留，安装侧扩展名白名单也会拒绝）。
_SKIP_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache",
              ".ruff_cache", ".idea", ".vscode"}
# 打包时跳过的文件名（系统生成的隐藏文件）。
_SKIP_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}


def _collect_files(pack_dir: Path) -> tuple[list[Path], list[str]]:
    """收集待打包文件，返回 (files, rejected)。

    fail-closed：与安装侧 server/pack_market.py 的扩展名白名单同源，
    宁可发布时报错，也不产出装不进去的 zip（v0.36.0 修复：
    原实现把 tools/__pycache__/*.pyc 一并打包，导致安装时被拒）。
    """
    files: list[Path] = []
    rejected: list[str] = []
    for f in sorted(pack_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(pack_dir)
        if any(part in _SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if f.name in _SKIP_FILES or f.suffix.lower() in {".pyc", ".pyo"}:
            continue
        suffix = f.suffix.lower()
        if suffix and suffix not in _SKILLPACK_TEXT_EXTS:
            rejected.append(str(rel))
            continue
        files.append(f)
    return files, rejected


def _read_version(pack_dir: Path) -> str:
    for line in (pack_dir / "pack.yaml").read_text(encoding="utf-8").splitlines():
        m = line.strip()
        if m.startswith("version:"):
            return m.split(":", 1)[1].strip().strip("\"'")
    return "0.0.0"


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 1:
        print(__doc__)
        return 1
    name = args[0]
    pack_dir = config.PACKS_DIR / name
    if not pack_dir.is_dir() or not (pack_dir / "pack.yaml").is_file():
        print(f"错误：包不存在或缺 pack.yaml: {name}")
        return 1
    if packsign.is_enforced():
        sig = packsign.read_signature(pack_dir)
        if not sig:
            print(f"错误：包未签名，拒绝发布: {name}（先运行 tools/sign_pack.py）")
            return 1
        if not packsign.verify(pack_dir, sig):
            print(f"错误：包签名无效（内容可能被篡改），拒绝发布: {name}")
            return 1
        print(f"[验签通过] {name}")
    else:
        print(f"[警告] 开放模式未验签（未配置 PACK_SIGNING_KEY）: {name}")
    version = _read_version(pack_dir)
    idx_dir = Path(config.PACK_MARKET_INDEX_DIR)
    idx_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"{name}-{version}.zip"
    zip_path = idx_dir / zip_name
    files, rejected = _collect_files(pack_dir)
    if rejected:
        print(f"错误：包内含安装侧不支持的扩展名，拒绝发布: {name}")
        for rel in rejected[:20]:
            print(f"  - {rel}")
        if len(rejected) > 20:
            print(f"  ...（共 {len(rejected)} 个）")
        print(f"允许的扩展名：{', '.join(sorted(_SKILLPACK_TEXT_EXTS))}")
        return 1
    if not files:
        print(f"错误：包内没有可打包文件: {name}")
        return 1
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, arcname=str(f.relative_to(pack_dir.parent)))
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (idx_dir / (zip_name + ".sha256")).write_text(digest + "\n", encoding="utf-8")
    print(f"[已发布] {zip_name} → {idx_dir}（{len(files)} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
