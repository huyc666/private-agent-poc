"""知识库管理：库/文档/索引状态与增删改（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import contextlib
import io
import logging
import sqlite3
import time
from pathlib import Path

from server import config, file_assets, kb_index_pg, packs
from server.kb_admin.common import (
    DOC_EXTS, KB_NAME_RE, RESERVED_NAMES, KbAdminError, _library_dir,
    _lock_for, kb_home, safe_doc_name, valid_kb_name)
from tools import build_kb

logger = logging.getLogger("server.kb_admin")


def _library_dirs() -> list[Path]:
    home = kb_home()
    if not home.is_dir():
        return []
    return sorted((p for p in home.iterdir()
                   if p.is_dir() and KB_NAME_RE.match(p.name)),
                  key=lambda p: p.name)


def _doc_list(lib_dir: Path) -> list[dict]:
    docs = []
    for p in sorted(lib_dir.iterdir(), key=lambda x: x.name):
        if not p.is_file() or p.suffix.lower() not in DOC_EXTS:
            continue
        if p.name.lower() in RESERVED_NAMES:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        docs.append({"name": p.name, "size": st.st_size,
                     "mtime": int(st.st_mtime)})
    return docs


def _index_backend() -> str:
    """索引后端：KB_INDEX_BACKEND → STATE_BACKEND → sqlite（与 build_kb 同口径）。"""
    return kb_index_pg.resolve_backend()


def _pg_connect():
    """打开 PG 索引连接；不可用时转 KbAdminError（fail-fast，不回退 SQLite）。"""
    try:
        return kb_index_pg.connect()
    except kb_index_pg.KbIndexUnavailable as exc:
        raise KbAdminError("知识库索引数据库不可用，请稍后重试") from exc


def _meta_view(meta: dict) -> dict:
    """kb_meta 行 → 与 SQLite _read_meta 同字段口径。"""
    return {
        "n_chunks": _to_int(meta.get("n_chunks")),
        "has_vec": meta.get("has_vec") == "1",
        "dim": _to_int(meta.get("dim")) or 0,
        "embed_backend": meta.get("embed_backend", ""),
        "embed_model": meta.get("embed_model", ""),
        "n_docs": _to_int(meta.get("n_docs")),
        "built_at": _to_int(meta.get("built_at")),
    }


def _read_meta(db_path: Path) -> dict:
    """读 kb.db 的 meta 表；损坏/缺失返回 {'error': ...}。"""
    if not db_path.is_file():
        return {"error": "索引不存在"}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT key, value FROM meta").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {"error": "索引不可读或已损坏"}
    meta = {str(k): str(v) for k, v in rows}
    out: dict = {
        "n_chunks": _to_int(meta.get("n_chunks")),
        "has_vec": meta.get("has_vec") == "1",
        "dim": _to_int(meta.get("dim")) or 0,
        "embed_backend": meta.get("embed_backend", ""),
        "embed_model": meta.get("embed_model", ""),
        "n_docs": _to_int(meta.get("n_docs")),
        "built_at": _to_int(meta.get("built_at")),
    }
    return out


def _to_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def index_state(lib_dir: Path) -> dict:
    """索引状态：存在性、元数据、是否落后于文档（mtime 判定）。"""
    if _index_backend() == "postgres":
        return _index_state_pg(lib_dir)
    db = lib_dir / "kb.db"
    docs = _doc_list(lib_dir)
    exists = db.is_file()
    db_mtime = db.stat().st_mtime if exists else 0.0
    mtime = int(db_mtime)
    newer = ([p.name for p in sorted(lib_dir.iterdir(), key=lambda x: x.name)
              if p.is_file() and p.suffix.lower() in DOC_EXTS
              and p.name.lower() not in RESERVED_NAMES
              and p.stat().st_mtime > db_mtime]
             if exists else [])
    meta = _read_meta(db) if exists else {"error": "索引不存在"}
    return {
        "exists": exists,
        "size": db.stat().st_size if exists else 0,
        "mtime": mtime,
        "stale": (not exists) or bool(newer),
        "stale_docs": newer,
        "meta": meta,
    }


def _index_state_pg(lib_dir: Path) -> dict:
    """PG 索引状态：kb_meta 是否存在，built_at 是否落后于文档 mtime。"""
    kb = lib_dir.name
    docs = _doc_list(lib_dir)
    conn = _pg_connect()
    try:
        raw = kb_index_pg.read_meta(conn, kb)
        exists = bool(raw)
        size = kb_index_pg.total_size(conn, kb) if exists else 0
    finally:
        conn.close()
    mtime = (_to_int(raw.get("built_at")) or 0) if exists else 0
    newer = ([d["name"] for d in sorted(docs, key=lambda x: x["name"])
              if d["mtime"] > mtime] if exists else [])
    meta = _meta_view(raw) if exists else {"error": "索引不存在"}
    return {
        "exists": exists,
        "size": size,
        "mtime": mtime,
        "stale": (not exists) or bool(newer),
        "stale_docs": newer,
        "meta": meta,
    }


def list_libraries() -> dict:
    """库盘点：每个库的文档、索引、声明包；另列出包已声明但目录缺失的库。"""
    from server.kb_admin.retrieval import doc_chunk_counts
    from server.kb_admin.scope import _scope_of

    all_packs = packs.list_packs()
    libs = []
    seen = set()
    for lib_dir in _library_dirs():
        name = lib_dir.name
        seen.add(name)
        declaring = [_scope_of(p) for p in all_packs
                     if name in (p.get("knowledge_bases") or [])]
        active = [p for p in declaring if p["enabled"]]
        docs = _doc_list(lib_dir)
        index = index_state(lib_dir)
        if index["exists"]:
            counts = doc_chunk_counts(name)
            for doc in docs:
                doc["chunks"] = counts.get(doc["name"], 0)
        else:
            for doc in docs:
                doc["chunks"] = 0
        if not docs and not index["exists"]:
            status, status_text = "empty", "空库（无文档、无索引）"
        elif not index["exists"]:
            status, status_text = "unindexed", "未建索引"
        elif index["stale"]:
            status, status_text = "stale", "索引落后于文档"
        else:
            status, status_text = "ok", "就绪"
        libs.append({
            "name": name,
            "docs": docs,
            "doc_count": len(docs),
            "index": index,
            "packs": declaring,
            "active_packs": [p["name"] for p in active],
            "orphan": not declaring,
            "status": status,
            "status_text": status_text,
        })
    declared_missing = sorted({
        kb for p in all_packs for kb in (p.get("knowledge_bases") or [])
        if kb not in seen and valid_kb_name(kb)
    })
    return {
        "kb_home": str(kb_home()),
        "libraries": libs,
        "declared_missing": declared_missing,
        "supported_exts": list(DOC_EXTS),
        "scope_packs": [_scope_of(p) for p in all_packs
                        if p.get("knowledge_bases") and not p.get("platform")],
    }


def create_library(name: str) -> str:
    """新建知识库目录（幂等报错提示已存在）。"""
    if not valid_kb_name(name):
        raise KbAdminError("库名只允许小写字母/数字/连字符/下划线，≤64 字符")
    target = kb_home() / name
    if target.is_dir():
        raise KbAdminError(f"知识库「{name}」已存在")
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise KbAdminError(f"知识库「{name}」已存在") from exc
    except OSError as exc:
        raise KbAdminError("知识库目录创建失败（检查 KB_HOME 挂载与权限）") from exc
    return f"知识库「{name}」已创建（空库，上传文档后自动建索引）"


def rebuild_library(name: str) -> dict:
    """重建索引（阻塞；路由层用 to_thread 调用）。并发重建同一库直接报忙。"""
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    lock = _lock_for(name)
    if not lock.acquire(blocking=False):
        raise KbAdminError(f"知识库「{name}」正在重建索引，请稍后再试")
    try:
        started = time.time()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                stats = build_kb.build(lib_dir) or {}
            except build_kb.BuildBusyError as exc:
                raise KbAdminError(
                    f"知识库「{name}」正在重建索引，请稍后再试") from exc
        elapsed_ms = int((time.time() - started) * 1000)
        stats = dict(stats)
        stats["elapsed_ms"] = elapsed_ms
        stats["output"] = buf.getvalue().strip()
        return stats
    finally:
        lock.release()


def save_document(name: str, filename: str, data: bytes) -> str:
    """写入知识库文档（原始字节，供各解析器按锚点定位）；不触发重建。"""
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    safe = safe_doc_name(filename)
    if not data:
        raise KbAdminError("文档内容为空")
    limit = build_kb.kb_parsers.MAX_FILE_MB * 1024 * 1024
    if len(data) > limit:
        raise KbAdminError(
            f"文件超过单文件解析上限（{build_kb.kb_parsers.MAX_FILE_MB}MB）")
    target = lib_dir / safe
    try:
        file_assets.atomic_write_bytes(target, data)
    except OSError as exc:
        raise KbAdminError("文档写入失败（检查知识库目录权限）") from exc
    return safe


def delete_document(name: str, filename: str) -> str:
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    safe = (filename or "").strip()
    if not safe or "/" in safe or "\\" in safe or safe in (".", "..") \
            or safe.lower() in RESERVED_NAMES:
        raise KbAdminError("非法文档名")
    target = (lib_dir / safe).resolve()
    if target.parent != lib_dir.resolve() or not target.is_file():
        raise KbAdminError("文档不存在")
    try:
        target.unlink()
    except OSError as exc:
        raise KbAdminError("文档删除失败（检查知识库目录权限）") from exc
    return safe
