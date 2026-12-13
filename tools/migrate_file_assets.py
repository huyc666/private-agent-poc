"""一次性迁移本地文件资产到共享根（v0.64）。

默认不覆盖目标同名文件，冲突时返回非 0；``--force`` 才覆盖。
迁移只复制、不删除源目录，便于回滚与双跑核对。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import uuid
from pathlib import Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _skip(rel: Path) -> bool:
    name = rel.name
    return name in ("kb.db.tmp", "kb.db.bak")


def _iter_files(source: Path):
    if not source.is_dir():
        return
    for path in sorted(source.rglob("*")):
        if path.is_file() and not _skip(path.relative_to(source)):
            yield path, path.relative_to(source)


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.pap-tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def migrate_pair(source: Path, target: Path, *, dry_run: bool, force: bool,
                 verify: str) -> tuple[int, int, int]:
    copied = skipped = conflicts = 0
    for src, rel in _iter_files(source):
        dst = target / rel
        if dst.exists():
            same = dst.stat().st_size == src.stat().st_size
            if same and verify == "sha256":
                same = _sha256(dst) == _sha256(src)
            if same:
                skipped += 1
                continue
            if not force:
                conflicts += 1
                print(f"冲突：目标已存在且内容不同 {dst}", file=sys.stderr)
                continue
        copied += 1
        if dry_run:
            print(f"[dry-run] {src} -> {dst}")
            continue
        _copy_atomic(src, dst)
        if verify == "sha256" and _sha256(src) != _sha256(dst):
            raise RuntimeError(f"校验失败：{src}")
    return copied, skipped, conflicts


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        # 与 Windows 子进程默认的 locale 解码保持一致，避免中文提示乱码/解码失败。
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="gbk", errors="replace")
            except (AttributeError, OSError):
                pass
    ap = argparse.ArgumentParser(description="迁移上传/产出/知识库文件到共享根")
    for name in ("uploads", "outputs", "kb"):
        ap.add_argument(f"--source-{name}", type=Path)
        ap.add_argument(f"--target-{name}", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify", choices=("sha256",), default="")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    pairs = 0
    for name in ("uploads", "outputs", "kb"):
        source = getattr(args, f"source_{name}")
        target = getattr(args, f"target_{name}")
        if (source is None) != (target is None):
            ap.error(f"--source-{name} 与 --target-{name} 必须同时提供")
        if source is not None:
            pairs += 1
    if pairs == 0:
        ap.error("至少提供一组 --source-<资产> 与 --target-<资产>")

    total_conflicts = 0
    for name in ("uploads", "outputs", "kb"):
        source = getattr(args, f"source_{name}")
        target = getattr(args, f"target_{name}")
        if source is None or target is None:
            continue
        copied, skipped, conflicts = migrate_pair(
            source, target, dry_run=args.dry_run, force=args.force,
            verify=args.verify)
        total_conflicts += conflicts
        print(f"{name}: copied={copied} skipped={skipped} conflicts={conflicts}")
    return 1 if total_conflicts else 0


if __name__ == "__main__":
    raise SystemExit(main())
