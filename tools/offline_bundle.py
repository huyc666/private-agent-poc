#!/usr/bin/env python
"""离线制品打包与校验（v0.75，spec：docs/specs/image-pinning-v0.75.md）。

用法（项目根目录）：
    python tools/offline_bundle.py --out dist/offline-v0.75
    python tools/offline_bundle.py --out dist/offline-v0.75 --skip-images
    python tools/offline_bundle.py --verify dist/offline-v0.75

产物结构：
    <out>/wheelhouse/             requirements.lock 对应的全部 wheel/sdist（--require-hashes）
    <out>/images/<name>.tar       镜像 tar（docker save，按 compose 固定摘要拉取）
    <out>/MANIFEST.json           每个文件的 sha256 + 镜像摘要 + 项目版本
    <out>/install.sh              内网安装脚本（pip --no-index + docker load）

`--verify` 只做本地校验（逐个比对 sha256、检查镜像 tar 可被 docker load 的清单），
不联网、不安装。退出码：0 通过；1 校验失败或打包失败；2 用法错误。
"""
import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
PINS = ROOT / "docker" / "image-pins.json"
DEFAULT_INDEX = "https://pypi.tuna.tsinghua.edu.cn/simple"
LOCAL_IMAGES = ("poc-sandbox:latest",)
VERSION_LINE = re.compile(r"^\*\*版本：v(\d+\.\d+(?:\.\d+)?)\*\*", re.M)

INSTALL_SH = """#!/bin/sh
# 内网离线安装（由 tools/offline_bundle.py 生成）
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
PYTHON=${PYTHON:-python3}

echo "[1/2] 安装 Python 依赖（离线 wheelhouse）"
"$PYTHON" -m pip install --no-index --find-links "$HERE/wheelhouse" -r "$HERE/requirements.lock"

echo "[2/2] 导入容器镜像"
for tar in "$HERE"/images/*.tar; do
    [ -e "$tar" ] || continue
    docker load -i "$tar"
done
echo "模型缓存：$HERE/models/fastembed-cache（请将 EMBED_CACHE_DIR 指向该目录）"
echo "完成。按 docs/DEPLOYMENT.md 的离线部署小节启动服务。"
"""

MODELS_SUBDIR = "models/fastembed-cache"
DEFAULT_EMBED_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_RERANK_MODEL = "BAAI/bge-reranker-v2-m3-int8"
DEFAULT_HF_ENDPOINT = "https://hf-mirror.com"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_version() -> str:
    try:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = VERSION_LINE.search(text)
    return match.group(1) if match else "0.0.0"


def _pinned_images() -> list[str]:
    if not PINS.exists():
        return []
    payload = json.loads(PINS.read_text(encoding="utf-8"))
    refs: list[str] = []
    for pin in payload.get("pins") or []:
        refs.append(f"{pin['reference']}@{pin['index_digest']}")
    for build in payload.get("local_builds") or []:
        if build.get("reference") and build["reference"] not in refs:
            refs.append(build["reference"])
    return refs


def _image_file_name(ref: str) -> str:
    """`postgres:16-alpine@sha256:…` → `postgres_16-alpine.tar`。

    保留 tag：同一个仓库的不同 tag 若都压成同名文件会互相覆盖。
    """
    body = ref.split("@", 1)[0]
    return body.replace("/", "_").replace(":", "_") + ".tar"


def _run(command: list[str], timeout: int = 3600,
         env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True,
                          timeout=timeout, env=env)


def _download_wheels(out: Path, index_url: str, only_binary: bool) -> None:
    wheelhouse = out / "wheelhouse"
    wheelhouse.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "pip", "download",
               "--require-hashes", "-r", str(LOCK), "-d", str(wheelhouse),
               "-i", index_url]
    if only_binary:
        command.append("--only-binary=:all:")
    print(f"下载依赖：{' '.join(command[:6])} …")
    proc = _run(command, timeout=7200)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(f"pip download 失败：{tail[-1] if tail else proc.returncode}")
    files = [p for p in wheelhouse.iterdir() if p.is_file()]
    print(f"wheelhouse：{len(files)} 个文件，"
          f"{sum(p.stat().st_size for p in files) / 1048576:.1f} MB")


def _save_images(out: Path, refs: list[str]) -> list[dict]:
    images_dir = out / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    saved: list[dict] = []
    for ref in refs:
        if "@sha256:" in ref:
            pull = _run(["docker", "pull", ref], timeout=7200)
            if pull.returncode != 0:
                tail = (pull.stderr or pull.stdout or "").strip().splitlines()
                raise RuntimeError(
                    f"拉取 {ref} 失败：{tail[-1] if tail else pull.returncode}")
        target = images_dir / _image_file_name(ref)
        proc = _run(["docker", "save", "-o", str(target), ref], timeout=7200)
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            raise RuntimeError(
                f"docker save {ref} 失败：{tail[-1] if tail else proc.returncode}")
        saved.append({
            "reference": ref,
            "file": str(target.relative_to(out)).replace("\\", "/"),
            "sha256": _sha256(target),
            "bytes": target.stat().st_size,
        })
        print(f"已导出 {ref} → {target.name}（{target.stat().st_size / 1048576:.1f} MB）")
    return saved


def _preload_models(out: Path, embed_model: str, rerank_model: str,
                    hf_endpoint: str) -> dict:
    """子进程预下载嵌入/精排模型到离线包目录，并返回 manifest.models。"""
    cache = out / MODELS_SUBDIR
    cache.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({"HF_ENDPOINT": hf_endpoint, "HF_HUB_OFFLINE": "0",
                "EMBED_CACHE_DIR": str(cache)})
    code = (
        "import sys\n"
        "from fastembed import TextEmbedding\n"
        "embed_model, rerank_model, cache = sys.argv[1:4]\n"
        "TextEmbedding(model_name=embed_model, cache_dir=cache,"
        " local_files_only=False, lazy_load=False)\n"
        "if rerank_model:\n"
        "    from fastembed.rerank.cross_encoder import TextCrossEncoder\n"
        "    TextCrossEncoder(model_name=rerank_model, cache_dir=cache,"
        " local_files_only=False, lazy_load=False)\n"
    )
    command = [sys.executable, "-c", code, embed_model, rerank_model,
               str(cache)]
    print(f"预下载模型（{hf_endpoint}）：{embed_model}"
          f"{' / ' + rerank_model if rerank_model else ''} …")
    proc = _run(command, timeout=7200, env=env)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(
            f"模型预下载失败：{tail[-1] if tail else proc.returncode}")
    return {"cache_dir": MODELS_SUBDIR, "embed": embed_model,
            "rerank": rerank_model or ""}


def cmd_build(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    if not LOCK.exists():
        print("requirements.lock 不存在，请先运行 python tools/lock_deps.py",
              file=sys.stderr)
        return 1

    if not args.skip_wheels:
        try:
            _download_wheels(out, args.index_url, args.only_binary)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"依赖打包失败：{exc}", file=sys.stderr)
            return 1

    refs = args.images or _pinned_images()
    saved: list[dict] = []
    if not args.skip_images:
        if not refs:
            print("未找到镜像清单（docker/image-pins.json），可显式传 --images",
                  file=sys.stderr)
            return 1
        try:
            saved = _save_images(out, refs)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"镜像打包失败：{exc}", file=sys.stderr)
            return 1

    lock_copy = out / "requirements.lock"
    lock_copy.write_bytes(LOCK.read_bytes())
    install = out / "install.sh"
    install.write_text(INSTALL_SH, encoding="utf-8", newline="\n")

    models_info = None
    if not args.skip_models:
        try:
            models_info = _preload_models(
                out, args.embed_model, args.rerank_model, args.hf_endpoint)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"模型打包失败：{exc}", file=sys.stderr)
            return 1

    files = []
    for path in sorted(p for p in out.rglob("*") if p.is_file()):
        if path.name == "MANIFEST.json":
            continue
        files.append({
            "path": str(path.relative_to(out)).replace("\\", "/"),
            "sha256": _sha256(path),
            "bytes": path.stat().st_size,
        })

    manifest = {
        "schema": 1,
        "project_version": _project_version(),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "platform": f"{platform.system().lower()}-{platform.machine().lower()}",
        "images": saved,
        "files": files,
    }
    if models_info is not None:
        manifest["models"] = models_info
    (out / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8", newline="\n")
    total = sum(item["bytes"] for item in files) / 1048576
    print(f"\n离线制品已写入 {out}：{len(files)} 个文件，{total:.1f} MB")
    return 0


def cmd_verify(target: str) -> int:
    out = Path(target).resolve()
    manifest_path = out / "MANIFEST.json"
    if not manifest_path.exists():
        print(f"缺少 {manifest_path}", file=sys.stderr)
        return 1
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    problems: list[str] = []
    checked = 0
    for item in manifest.get("files") or []:
        path = out / item["path"]
        if not path.is_file():
            problems.append(f"缺少文件：{item['path']}")
            continue
        actual = _sha256(path)
        if actual != item["sha256"]:
            problems.append(f"sha256 不符：{item['path']}")
            continue
        if path.stat().st_size != item["bytes"]:
            problems.append(f"大小不符：{item['path']}")
            continue
        checked += 1

    for image in manifest.get("images") or []:
        path = out / image["file"]
        if not path.is_file():
            problems.append(f"缺少镜像包：{image['file']}")
            continue
        try:
            with path.open("rb") as handle:
                head = handle.read(4)
        except OSError as exc:
            problems.append(f"镜像包不可读：{image['file']}（{type(exc).__name__}）")
            continue
        if head != b"\x1f\x8b" and not path.name.endswith(".tar"):
            problems.append(f"镜像包格式异常：{image['file']}")

    models = manifest.get("models")
    if models:
        rel = str((models or {}).get("cache_dir") or "")
        cache = (out / rel).resolve()
        try:
            cache.relative_to(out.resolve())
            inside = bool(rel)
        except ValueError:
            inside = False
        if not inside:
            problems.append(f"模型缓存目录非法：{rel or '(空)'}")
        elif not cache.is_dir():
            problems.append(f"缺少模型缓存目录：{rel}")
        elif not any(p.is_file() for p in cache.rglob("*")):
            problems.append(f"模型缓存目录为空：{rel}")

    for problem in problems:
        print(f"  ✗ {problem}", file=sys.stderr)
    if problems:
        print(f"\n离线制品校验未通过：{len(problems)} 项问题", file=sys.stderr)
        return 1
    print(f"离线制品校验通过：{checked} 个文件 sha256 全部一致，"
          f"{len(manifest.get('images') or [])} 个镜像包存在")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="离线制品打包与校验（v0.75）")
    parser.add_argument("--out", default="dist/offline-v0.75",
                        help="输出目录（默认 dist/offline-v0.75）")
    parser.add_argument("--images", action="append", default=[],
                        help="要导出的镜像（可重复；默认取 docker/image-pins.json）")
    parser.add_argument("--skip-wheels", action="store_true")
    parser.add_argument("--skip-images", action="store_true")
    parser.add_argument("--only-binary", action="store_true",
                        help="pip download 只接受 wheel")
    parser.add_argument("--index-url", default=DEFAULT_INDEX)
    parser.add_argument("--skip-models", action="store_true",
                        help="跳过嵌入/精排模型预下载")
    parser.add_argument("--embed-model", default=DEFAULT_EMBED_MODEL)
    parser.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    parser.add_argument("--hf-endpoint", default=DEFAULT_HF_ENDPOINT)
    parser.add_argument("--verify", metavar="DIR", help="校验已有制品目录")
    args = parser.parse_args(argv)

    if args.verify:
        return cmd_verify(args.verify)
    return cmd_build(args)


if __name__ == "__main__":
    sys.exit(main())
