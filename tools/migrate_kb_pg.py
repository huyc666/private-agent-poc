"""知识库索引 SQLite → PostgreSQL 迁移工具（PLAN P18.4 路径 B）。

把既有 ``kb.db`` 的 chunks / df / meta / doc_fingerprints 原样搬进 PG
（两侧 schema 一一映射，因此零 embed 成本）。搬前做前置校验，任何一项
不满足即拒搬，并提示改走路径 A：磁盘文档为真源、PG 全量重建
（``KB_INDEX_BACKEND=postgres python tools/build_kb.py kb/<name>``）。

用法：
    python tools/migrate_kb_pg.py --dry-run          # 只校验，不写 PG
    python tools/migrate_kb_pg.py --library hr       # 迁移单个库
    python tools/migrate_kb_pg.py                    # 迁移 KB_HOME 下全部库

迁移后请立刻跑一次 ``build_kb``：返回 ``reason=unchanged`` 或
``no_effective_changes`` 说明 PG 与磁盘文档完全对齐，迁移可信；若开始
增量补齐，说明旧索引本就落后文档，补齐即可。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import kb_index_pg  # noqa: E402
from tools import build_kb  # noqa: E402

_REQUIRED_TABLES = ("chunks", "df", "meta")


def _open_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def precheck(kb_dir: Path, *, dim: int | None = None,
             backend: str | None = None,
             model: str | None = None) -> dict:
    """迁移前置校验；返回 {ok, reasons, db, docs, chunks, has_vec, dim}。"""
    kb_dir = Path(kb_dir)
    db_path = kb_dir / "kb.db"
    out = {"ok": False, "reasons": [], "db": str(db_path), "docs": 0,
           "chunks": 0, "has_vec": False, "dim": 0}
    if not db_path.is_file():
        out["reasons"].append("索引文件不存在，请先按路径 A 全量重建")
        return out
    target_dim = kb_index_pg.vector_dim() if dim is None else int(dim)
    target_backend = (backend if backend is not None
                      else os.environ.get("EMBED_BACKEND", "local").strip().lower())
    target_model = build_kb._embed_model() if model is None else model
    conn = _open_ro(db_path)
    try:
        missing = [t for t in _REQUIRED_TABLES if t not in _tables(conn)]
        if missing:
            out["reasons"].append(
                f"旧索引缺少表：{', '.join(missing)}，请按路径 A 全量重建")
            return out
        meta = {str(k): str(v) for k, v in
                conn.execute("SELECT key, value FROM meta").fetchall()}
        out["docs"] = int(meta.get("n_docs") or 0)
        out["chunks"] = int(meta.get("n_chunks") or 0)
        out["has_vec"] = meta.get("has_vec") == "1"
        out["dim"] = int(meta.get("dim") or 0)
        fp_version = meta.get("fingerprint_version")
        if fp_version != build_kb.FINGERPRINT_VERSION:
            out["reasons"].append(
                f"旧库 fingerprint_version={fp_version!r} 与当前实现 "
                f"{build_kb.FINGERPRINT_VERSION!r} 不一致，请按路径 A 全量重建")
            return out
        if meta.get("embed_backend") != target_backend:
            out["reasons"].append(
                f"embed_backend 不一致（旧库 {meta.get('embed_backend')!r} / "
                f"当前 {target_backend!r}），请按路径 A 全量重建")
        if meta.get("embed_model") != target_model:
            out["reasons"].append(
                f"embed_model 不一致（旧库 {meta.get('embed_model')!r} / "
                f"当前 {target_model!r}），请按路径 A 全量重建")
        if out["has_vec"] and out["dim"] != target_dim:
            out["reasons"].append(
                f"向量维度不一致（旧库 {out['dim']} / 目标 "
                f"KB_INDEX_VECTOR_DIM {target_dim}），请按路径 A 全量重建")
    finally:
        conn.close()
    existing = build_kb._inspect_existing_index(db_path)
    if not existing["reusable"]:
        out["reasons"].append(
            f"旧索引不可增量复用（{existing['reason']}），请按路径 A 全量重建")
        return out
    out["ok"] = not out["reasons"]
    return out


def _read_chunks(conn: sqlite3.Connection) -> list[tuple]:
    rows = conn.execute(
        "SELECT doc, heading, content, dl, terms, vec, anchor"
        " FROM chunks ORDER BY rowid").fetchall()
    chunks = []
    for doc, heading, content, dl, terms, vec, anchor in rows:
        vector = (np.frombuffer(vec, dtype="<f4").tolist() if vec else None)
        chunks.append((doc, heading, content, int(dl or 0), terms, vector, anchor))
    return chunks


def migrate_library(kb_dir: Path, conn, *, dim: int | None = None,
                    dry_run: bool = False) -> dict:
    """搬单个库；dry_run 只校验。目标按 kb 覆盖写（幂等）。"""
    kb_dir = Path(kb_dir)
    info = precheck(kb_dir, dim=dim)
    result = {"kb": kb_dir.name, "ok": info["ok"], "reasons": info["reasons"],
              "docs": info["docs"], "chunks": info["chunks"],
              "has_vec": info["has_vec"], "migrated": False}
    if not info["ok"]:
        return result
    if dry_run:
        return result
    db_path = kb_dir / "kb.db"
    source = _open_ro(db_path)
    try:
        meta = {str(k): str(v) for k, v in
                source.execute("SELECT key, value FROM meta").fetchall()}
        df = {str(t): int(n) for t, n in
              source.execute("SELECT term, n FROM df").fetchall()}
        chunks = _read_chunks(source)
        fingerprints = [
            (str(doc), str(sha), int(size), int(indexed_at))
            for doc, sha, size, indexed_at in source.execute(
                "SELECT doc, sha256, size, indexed_at FROM doc_fingerprints")]
    finally:
        source.close()
    kb_index_pg.ensure_schema(conn, dim=dim)
    meta["built_at"] = str(int(time.time()))
    kb_index_pg.write_index(conn, kb_dir.name, chunks=chunks, df=df, meta=meta,
                            fingerprints=fingerprints, full=True)
    result["migrated"] = True
    return result


def _library_dirs(home: Path, only: list[str] | None) -> list[Path]:
    if not home.is_dir():
        return []
    dirs = sorted(p for p in home.iterdir()
                  if p.is_dir() and (p / "kb.db").is_file())
    if only:
        wanted = set(only)
        dirs = [p for p in dirs if p.name in wanted]
    return dirs


def migrate(kb_home: str | Path, libraries: list[str] | None = None, *,
            url: str | None = None, dry_run: bool = False) -> list[dict]:
    home = Path(kb_home).expanduser()
    targets = _library_dirs(home, libraries)
    if not targets:
        print(f"{home} 下没有可迁移的知识库索引")
        return []
    conn = None if dry_run else kb_index_pg.connect(url)
    results = []
    try:
        for kb_dir in targets:
            result = migrate_library(kb_dir, conn, dry_run=dry_run)
            results.append(result)
            if result["migrated"]:
                print(f"已迁移 {result['kb']}：{result['docs']} 份文档 / "
                      f"{result['chunks']} 块")
            elif result["ok"]:
                print(f"校验通过 {result['kb']}：{result['docs']} 份文档 / "
                      f"{result['chunks']} 块（--dry-run 未写入）")
            else:
                print(f"拒搬 {result['kb']}：")
                for reason in result["reasons"]:
                    print(f"  - {reason}")
    finally:
        if conn is not None:
            conn.close()
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="知识库索引 SQLite → PostgreSQL 迁移")
    parser.add_argument("--kb-home", default=None,
                        help="知识库根目录，默认读取 KB_HOME")
    parser.add_argument("--library", action="append", default=None,
                        help="只迁移指定库（可重复）")
    parser.add_argument("--url", default=None,
                        help="索引库连接串，默认读取 KB_INDEX_DATABASE_URL")
    parser.add_argument("--dry-run", action="store_true", help="只校验不写入")
    args = parser.parse_args(argv)
    home = args.kb_home or os.environ.get("KB_HOME", "").strip()
    if not home:
        parser.error("缺少知识库根目录（--kb-home 或环境变量 KB_HOME）")
    results = migrate(home, args.library, url=args.url, dry_run=args.dry_run)
    if any(not r["ok"] for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
