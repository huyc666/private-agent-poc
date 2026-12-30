"""知识库管理面（v0.79 / v0.80，PLAN P14/P15）。

v0.79：库盘点、索引重建、文档增删、包授权编辑。
v0.80：检索预览（BM25 + 向量双通道与 RRF 明细）、文档分块明细、
ZIP 批量导入（单层目录、防穿越/符号链接/炸弹、重名与覆盖策略）。

叶子模块：只依赖 config / file_assets / packs / packsign / tools.build_kb，
不反向引用 main 或 routes。所有写盘动作都在调用方（路由）以
``asyncio.to_thread`` 执行，本模块函数均为同步阻塞实现。
"""
from __future__ import annotations

import contextlib
import io
import json
import logging
import math
import re
import sqlite3
import stat
import threading
import time
import zipfile
from pathlib import Path

import numpy as np
import yaml

from . import (config, custom_tools, file_assets, kb_access, kb_embed,
               kb_doc_acl, kb_index_pg, kb_rerank, kb_rerank_client,
               kb_search_audit, packs, packsign)
from tools import build_kb

logger = logging.getLogger(__name__)

# 库名与 store.KB_NAME_PATTERN 同口径（pack.yaml knowledge_bases 校验）
KB_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# 可入库格式（不含 .doc/.xls/.ppt 旧格式；旧格式仅命令行可探测）
DOC_EXTS = tuple(build_kb.PARSE_EXTS)
MAX_DOC_NAME = 120
_WIN_BAD_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')
_WIN_RESERVED = {"con", "prn", "aux", "nul",
                 *(f"com{i}" for i in range(1, 10)),
                 *(f"lpt{i}" for i in range(1, 10))}
RESERVED_NAMES = {"kb.db", "kb.db.bak", "kb.db.tmp", "kb.lock", "doc_acl.json"}
VALID_ROLES = ("user", "approver", "admin")
SCOPE_KEYS = ("knowledge_bases", "allowed_roles", "allowed_departments")

_SEARCH_TOPN = 20      # 每通道参与 RRF 融合的条数（与包内检索工具同口径）
_RRF_K = 60            # RRF 平滑常数
_SNIPPET_MAX = 400
MAX_IMPORT_ENTRIES = 500
MAX_IMPORT_BYTES = 200 * 1024 * 1024
_UNSET = object()      # search_preview 的 embed_fn 缺省哨兵

_REBUILD_LOCKS: dict[str, threading.Lock] = {}
_REBUILD_LOCKS_GUARD = threading.Lock()
_VEC_WARNED: set[str] = set()


class KbAdminError(ValueError):
    """校验失败（路由映射 400）。"""


def kb_home() -> Path:
    """知识库根目录（测试经 config.KB_HOME monkeypatch 注入）。"""
    return config.KB_HOME


def valid_kb_name(name: str) -> bool:
    return bool(KB_NAME_RE.match(name or ""))


def safe_doc_name(raw: str) -> str:
    """校验并归一化知识库文档名；非法抛 KbAdminError。"""
    name = (raw or "").strip()
    if not name:
        raise KbAdminError("文档名不能为空")
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or name in (".", "..") or name.startswith("."):
        raise KbAdminError("非法文档名")
    if len(name) > MAX_DOC_NAME:
        raise KbAdminError(f"文档名过长（上限 {MAX_DOC_NAME} 字）")
    if _WIN_BAD_NAME.search(name) or name.endswith("."):
        raise KbAdminError("文档名含非法字符")
    if name.split(".", 1)[0].lower() in _WIN_RESERVED:
        raise KbAdminError("文档名是系统保留名")
    if name.lower() in RESERVED_NAMES:
        raise KbAdminError("文档名与索引文件冲突")
    suffix = Path(name).suffix.lower()
    if suffix not in DOC_EXTS:
        raise KbAdminError(
            f"不支持的文档格式（支持：{'/'.join(DOC_EXTS)}）")
    return name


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


def _scope_of(pack: dict) -> dict:
    return {
        "name": pack.get("name", ""),
        "platform": bool(pack.get("platform")),
        "status": pack.get("status", ""),
        "enabled": bool(pack.get("enabled")),
        "allowed_roles": list(pack.get("allowed_roles") or []),
        "allowed_departments": list(pack.get("allowed_departments") or []),
        "knowledge_bases": list(pack.get("knowledge_bases") or []),
    }


def list_libraries() -> dict:
    """库盘点：每个库的文档、索引、声明包；另列出包已声明但目录缺失的库。"""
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


def _library_dir(name: str) -> Path | None:
    if not valid_kb_name(name):
        return None
    target = kb_home() / name
    return target if target.is_dir() else None


def _lock_for(name: str) -> threading.Lock:
    with _REBUILD_LOCKS_GUARD:
        lock = _REBUILD_LOCKS.get(name)
        if lock is None:
            lock = threading.Lock()
            _REBUILD_LOCKS[name] = lock
        return lock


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


# ---------------------------------------------------------------- 索引读取

def _open_index(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _parse_anchor(raw) -> dict | None:
    if not raw:
        return None
    try:
        anchor = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return anchor if isinstance(anchor, dict) and anchor.get("kind") else None


def _snippet(text: str, limit: int = _SNIPPET_MAX) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "……"


def doc_chunk_counts(name: str) -> dict[str, int]:
    """各文档在索引中的分块数（供文档列表展示；索引缺失返回空字典）。"""
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    if _index_backend() == "postgres":
        conn = _pg_connect()
        try:
            return kb_index_pg.doc_chunk_counts(conn, name)
        finally:
            conn.close()
    db_path = lib_dir / "kb.db"
    if not db_path.is_file():
        return {}
    try:
        conn = _open_index(db_path)
        try:
            rows = conn.execute(
                "SELECT doc, COUNT(*) FROM chunks GROUP BY doc").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {str(doc): int(n) for doc, n in rows}


def doc_chunks(name: str, doc: str, *, offset: int = 0,
               limit: int = 50) -> dict:
    """按文档名读取索引分块明细（含锚点），用于核对切分质量。"""
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    if _index_backend() == "postgres":
        return _doc_chunks_pg(name, doc, offset=offset, limit=limit)
    db_path = lib_dir / "kb.db"
    if not db_path.is_file():
        raise KbAdminError("该知识库尚未建立索引，请先重建索引")
    doc = (doc or "").strip()
    if not doc:
        raise KbAdminError("缺少文档名")
    offset = max(0, int(offset or 0))
    limit = min(200, max(1, int(limit or 50)))
    try:
        conn = _open_index(db_path)
        try:
            total = conn.execute(
                "SELECT COUNT(*) FROM chunks WHERE doc = ?", (doc,)).fetchone()[0]
            rows = conn.execute(
                "SELECT rowid, heading, content, dl, anchor, vec IS NOT NULL"
                " FROM chunks WHERE doc = ? ORDER BY rowid LIMIT ? OFFSET ?",
                (doc, limit, offset)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise KbAdminError("索引不可读或已损坏，请重建索引") from exc
    if not total:
        raise KbAdminError(f"索引中没有文档「{doc}」的分块，可能尚未重建")
    chunks = []
    for i, (rowid, heading, content, dl, anchor, has_vec) in enumerate(rows):
        chunks.append({
            "i": offset + i,
            "rowid": int(rowid),
            "heading": heading or "",
            "dl": int(dl or 0),
            "chars": len(content or ""),
            "content": content or "",
            "anchor": _parse_anchor(anchor),
            "has_vec": bool(has_vec),
        })
    return {"kb": name, "doc": doc, "total": int(total), "offset": offset,
            "limit": limit, "chunks": chunks}


def _doc_chunks_pg(name: str, doc: str, *, offset: int = 0,
                   limit: int = 50) -> dict:
    """PG 后端的分块明细（字段口径与 SQLite 分支一致）。"""
    doc = (doc or "").strip()
    if not doc:
        raise KbAdminError("缺少文档名")
    offset = max(0, int(offset or 0))
    limit = min(200, max(1, int(limit or 50)))
    conn = _pg_connect()
    try:
        total = kb_index_pg.doc_chunk_total(conn, name, doc)
        rows = kb_index_pg.doc_chunks(conn, name, doc,
                                      offset=offset, limit=limit)
    finally:
        conn.close()
    if not total:
        raise KbAdminError(f"索引中没有文档「{doc}」的分块，可能尚未重建")
    chunks = []
    for i, row in enumerate(rows):
        content = row.get("content") or ""
        chunks.append({
            "i": offset + i,
            "rowid": int(row["rowid"]),
            "heading": row.get("heading") or "",
            "dl": int(row.get("dl") or 0),
            "chars": len(content),
            "content": content,
            "anchor": _parse_anchor(row.get("anchor")),
            "has_vec": bool(row.get("has_vec")),
        })
    return {"kb": name, "doc": doc, "total": int(total), "offset": offset,
            "limit": limit, "chunks": chunks}


def _query_vector(query: str, embed_fn) -> tuple[list[float] | None, str | None]:
    """取查询向量；失败返回 (None, 原因)。向量通道不可用时检索退化 BM25。"""
    try:
        fn = build_kb._resolve_embed() if embed_fn is _UNSET else embed_fn
        if fn is None:
            return None, "未启用向量通道"
        vecs = fn([query])
    except Exception as exc:  # noqa: BLE001 - 任何后端异常都退化为 BM25
        return None, kb_embed.describe_error(exc)
    if not vecs:
        return None, "向量服务返回空结果"
    return list(vecs[0]), None


def _warn_vec_error(reason: str) -> None:
    if reason in _VEC_WARNED:
        return
    _VEC_WARNED.add(reason)
    logger.warning("向量通道不可用，检索退化为 BM25（%s）", reason)


def _preview_channels_sqlite(db_path: Path, query: str, terms: list[str],
                             pool: int, embed_fn,
                             doc_allowed=None) -> tuple:
    """SQLite 索引的双通道候选（bm25/向量/RRF 之前的原始通道结果）。"""
    bm25: list[dict] = []
    vec: list[dict] = []
    vec_error: str | None = None
    has_vec = False
    content_by_rowid: dict[int, str] = {}
    try:
        conn = _open_index(db_path)
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta"))
            has_vec = meta.get("has_vec") == "1"
            n_chunks = int(meta.get("n_chunks") or 0)
            avgdl = float(meta.get("avgdl") or 0) or 1.0
            df = dict(conn.execute(
                f"SELECT term, n FROM df WHERE term IN ({','.join('?' * len(terms))})",
                terms))
            if df:
                rows = conn.execute(
                    "SELECT rowid, doc, heading, content, dl, terms, anchor"
                    " FROM chunks WHERE EXISTS (SELECT 1 FROM json_each(chunks.terms)"
                    f" WHERE json_each.key IN ({','.join('?' * len(terms))}))",
                    terms).fetchall()
                k1, b = 1.5, 0.75
                scored = []
                for rowid, doc, heading, content, dl, terms_json, anchor in rows:
                    if doc_allowed is not None and not doc_allowed(doc):
                        continue
                    tf = json.loads(terms_json)
                    score = 0.0
                    for t in terms:
                        if t not in tf or t not in df:
                            continue
                        idf = math.log(
                            (n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
                        score += idf * tf[t] * (k1 + 1) / (
                            tf[t] + k1 * (1 - b + b * dl / avgdl))
                    if score > 0:
                        scored.append((score, rowid, doc, heading, content, anchor))
                scored.sort(key=lambda x: -x[0])
                for rank, (score, rowid, doc, heading, content, anchor) in \
                        enumerate(scored[:pool], 1):
                    content_by_rowid[int(rowid)] = content
                    bm25.append({
                        "rank": rank, "score": round(score, 6), "rowid": int(rowid),
                        "doc": doc, "heading": heading or "",
                        "anchor": _parse_anchor(anchor),
                        "snippet": _snippet(content),
                    })
            if has_vec:
                qv, vec_error = _query_vector(query, embed_fn)
                if qv:
                    vrows = conn.execute(
                        "SELECT rowid, doc, heading, content, vec, anchor"
                        " FROM chunks WHERE vec IS NOT NULL").fetchall()
                    if vrows:
                        mat = np.frombuffer(b"".join(r[4] for r in vrows),
                                            dtype="<f4").reshape(len(vrows), -1)
                        q = np.asarray(qv, dtype="<f4")
                        if mat.shape[1] == len(q):
                            dots = mat @ q
                            order = np.argsort(-dots, kind="stable")
                            picked = []
                            for i in order:
                                if doc_allowed is not None and not doc_allowed(vrows[i][1]):
                                    continue
                                picked.append(int(i))
                                if len(picked) >= pool:
                                    break
                            for rank, i in enumerate(picked, 1):
                                content_by_rowid[int(vrows[i][0])] = vrows[i][3]
                                vec.append({
                                    "rank": rank,
                                    "score": round(float(dots[i]), 6),
                                    "rowid": int(vrows[i][0]),
                                    "doc": vrows[i][1],
                                    "heading": vrows[i][2] or "",
                                    "anchor": _parse_anchor(vrows[i][5]),
                                    "snippet": _snippet(vrows[i][3]),
                                })
                        else:
                            vec_error = (f"向量维度不一致（索引 {mat.shape[1]} / "
                                         f"查询 {len(q)}），请重建索引")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise KbAdminError("索引不可读或已损坏，请重建索引") from exc
    return bm25, vec, vec_error, has_vec, content_by_rowid


def _preview_channels_pg(name: str, query: str, terms: list[str],
                         pool: int, embed_fn, doc_allowed=None) -> tuple:
    """PG 索引的双通道候选（GIN 词项候选 + 应用侧同式 BM25；pgvector 顺序）。"""
    bm25: list[dict] = []
    vec: list[dict] = []
    vec_error: str | None = None
    has_vec = False
    content_by_rowid: dict[int, str] = {}
    conn = _pg_connect()
    try:
        meta = kb_index_pg.read_meta(conn, name)
        if not meta:
            raise KbAdminError("该知识库尚未建立索引，请先重建索引")
        has_vec = meta.get("has_vec") == "1"
        n_chunks = int(meta.get("n_chunks") or 0)
        avgdl = float(meta.get("avgdl") or 0) or 1.0
        df = kb_index_pg.read_df(conn, name, terms)
        if df:
            idf = {t: math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
                   for t in terms if t in df}
            if meta.get("index_format") == kb_index_pg.INDEX_FORMAT:
                fetch_limit = max(pool, 200) if doc_allowed is not None else pool
                scored = [(float(row["score"]), row) for row in
                          kb_index_pg.bm25_scores(conn, name, terms, idf, fetch_limit)]
            else:
                k1, b = 1.5, 0.75
                scored = []
                for row in kb_index_pg.bm25_candidates(conn, name, terms):
                    tf = row.get("terms") or {}
                    dl = int(row.get("dl") or 0)
                    score = 0.0
                    for t in terms:
                        if t not in tf or t not in df:
                            continue
                        score += idf[t] * tf[t] * (k1 + 1) / (
                            tf[t] + k1 * (1 - b + b * dl / avgdl))
                    if score > 0:
                        scored.append((score, row))
            scored.sort(key=lambda x: -x[0])
            for score, row in scored:
                if doc_allowed is not None and not doc_allowed(row.get("doc") or ""):
                    continue
                rowid = int(row["id"])
                content = row.get("content") or ""
                content_by_rowid[rowid] = content
                bm25.append({
                    "rank": len(bm25) + 1, "score": round(score, 6), "rowid": rowid,
                    "doc": row.get("doc"), "heading": row.get("heading") or "",
                    "anchor": _parse_anchor(row.get("anchor")),
                    "snippet": _snippet(content),
                })
                if len(bm25) >= pool:
                    break
        if has_vec:
            qv, vec_error = _query_vector(query, embed_fn)
            if qv:
                dim = kb_index_pg.column_dim(conn)
                if dim != len(qv):
                    vec_error = (f"向量维度不一致（索引 {dim} / "
                                 f"查询 {len(qv)}），请重建索引")
                else:
                    fetch_limit = max(pool, 200) if doc_allowed is not None else pool
                    picked = []
                    for row in kb_index_pg.vector_candidates(
                            conn, name, qv, fetch_limit):
                        if doc_allowed is not None and not doc_allowed(row.get("doc") or ""):
                            continue
                        picked.append(row)
                        if len(picked) >= pool:
                            break
                    for rank, row in enumerate(picked, 1):
                        rowid = int(row["id"])
                        content = row.get("content") or ""
                        content_by_rowid[rowid] = content
                        vec.append({
                            "rank": rank,
                            "score": round(-float(row["distance"]), 6),
                            "rowid": rowid,
                            "doc": row.get("doc"),
                            "heading": row.get("heading") or "",
                            "anchor": _parse_anchor(row.get("anchor")),
                            "snippet": _snippet(content),
                        })
    except KbAdminError:
        raise
    except kb_index_pg.KbIndexUnavailable as exc:
        raise KbAdminError("知识库索引数据库不可用，请稍后重试") from exc
    except Exception as exc:  # noqa: BLE001 - PG 侧异常统一转管理面错误
        raise KbAdminError("索引不可读或已损坏，请重建索引") from exc
    finally:
        conn.close()
    return bm25, vec, vec_error, has_vec, content_by_rowid


def search_preview(name: str, query: str, *, top_k: int = 5,
                   embed_fn=_UNSET, as_role: str | None = None,
                   as_department: str | None = None,
                   actor_username: str | None = None,
                   actor_role: str | None = None,
                   actor_department: str | None = None) -> dict:
    """检索预览：复现包内检索工具的双通道打分与 RRF 融合，输出可解释明细。

    只读，不写任何文件；仅用于控制台核对「为什么这条被检索到」。
    as_role / as_department（v0.81）：按某个模拟身份跑一遍授权判定，
    结果放在 access 段——用来核对「这个角色/部门到底能不能检索到该库」，
    不改变检索结果本身（检索始终以索引为准）。

    v0.87（P18.3）：RRF 融合后按 RERANK_CANDIDATES 取候选送精排服务重排；
    未启用或任何失败整批退化为 RRF 原序，并回填 reranked / rerank_error。

    v0.90（PLAN 19.2）：传入 actor_username/actor_role/actor_department 且目标库
    启用成员管理（kb_members 有该库任意行）时校验成员状态（统一走
    kb_access.kb_recall_allowed），非 active 成员 fail-closed 抛 KbAdminError；
    不传 actor（内部脚本/评测）或未启用成员管理的库保持既有行为。
    """
    if _actor_recall_denied(name, actor_username, actor_role, actor_department):
        raise KbAdminError(_ACTOR_DENIED)
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    db_path = lib_dir / "kb.db"
    backend = _index_backend()
    if backend == "sqlite" and not db_path.is_file():
        raise KbAdminError("该知识库尚未建立索引，请先重建索引")
    query = (query or "").strip()
    if not query:
        raise KbAdminError("请输入检索词")
    if len(query) > 500:
        raise KbAdminError("检索词过长（上限 500 字）")
    top_k = min(20, max(1, int(top_k or 5)))
    terms = list(dict.fromkeys(build_kb.tokenize(query)))
    if not terms:
        raise KbAdminError("检索词无法分词（需包含汉字、字母或数字）")
    if as_department is not None and as_role is None:
        raise KbAdminError("模拟身份需同时指定角色")
    access = (_access_report(name, as_role, as_department)
              if as_role is not None else None)

    enforced = actor_username is not None or actor_role is not None
    doc_allowed = None
    allowed_docs: list[str] = []
    denied_docs: list[str] = []
    if enforced:
        all_docs = [d["name"] for d in _doc_list(lib_dir)]
        allowed_docs, denied_docs = kb_doc_acl.split_docs(
            lib_dir, all_docs, actor_username, actor_role, actor_department)
        allowed_set = set(allowed_docs)
        doc_allowed = lambda doc: doc in allowed_set
    else:
        allowed_docs = [d["name"] for d in _doc_list(lib_dir)]

    # 精排候选池可超过单通道默认 top20（spec AC4：CANDIDATES=40 时第 21–40 名进入精排）。
    # 通道内多取的条目只影响精排池，不影响 top_k 内的 RRF 分数（RRF 只累加命中项）。
    pool = max(_SEARCH_TOPN, kb_rerank.candidates()) if kb_rerank.enabled() else _SEARCH_TOPN

    started = time.time()
    if backend == "postgres":
        bm25, vec, vec_error, has_vec, content_by_rowid = _preview_channels_pg(
            name, query, terms, pool, embed_fn, doc_allowed=doc_allowed)
    else:
        bm25, vec, vec_error, has_vec, content_by_rowid = _preview_channels_sqlite(
            db_path, query, terms, pool, embed_fn, doc_allowed=doc_allowed)
    if vec_error:
        _warn_vec_error(vec_error)

    fused: dict[int, dict] = {}
    for channel, entries in (("bm25", bm25), ("vector", vec)):
        for e in entries:
            slot = fused.setdefault(e["rowid"], {
                "rowid": e["rowid"], "doc": e["doc"], "heading": e["heading"],
                "anchor": e["anchor"], "snippet": e["snippet"],
                "rrf": 0.0, "bm25_rank": None, "vector_rank": None,
                "bm25_score": None, "vector_score": None,
            })
            slot["rrf"] += 1.0 / (_RRF_K + e["rank"])
            slot[f"{channel}_rank"] = e["rank"]
            slot[f"{channel}_score"] = e["score"]
    ranked = sorted(fused.values(), key=lambda x: -x["rrf"])
    for i, item in enumerate(ranked, 1):
        item["rank"] = i
        item["rrf"] = round(item["rrf"], 6)

    reranked = False
    rerank_error: str | None = None
    if ranked and kb_rerank.enabled():
        def _content(item: dict) -> str:
            return content_by_rowid.get(int(item["rowid"]), "")

        try:
            from server import capacity_metrics
            capacity_metrics.inc("rerank_requests_total")
        except Exception:
            pass
        ranked, reranked, rerank_error = kb_rerank.rerank(
            query, ranked, _content, kb_rerank_client.transport, top_k=top_k)
        if rerank_error and not reranked:
            try:
                from server import capacity_metrics
                capacity_metrics.record_rerank_fallback()
            except Exception:
                pass
    else:
        for item in ranked:
            item["rrf_rank"] = item["rank"]
            item["rerank_score"] = None
    mode = "hybrid" if bm25 and vec else ("bm25" if bm25 else
                                          ("vector" if vec else "empty"))
    if enforced:
        hit_docs: list[str] = []
        for item in ranked[:top_k]:
            doc = item.get("doc")
            if doc and doc not in hit_docs:
                hit_docs.append(doc)
        try:
            kb_search_audit.log(
                actor_username or "", actor_role or "",
                actor_department or "", name, "preview", query,
                "ok" if ranked[:top_k] else "empty", "",
                hit_docs=hit_docs, denied_docs=denied_docs)
        except Exception:  # noqa: BLE001 - 审计失败不影响检索
            logger.warning("检索审计写入失败（preview）")
    return {
        "kb": name, "query": query, "terms": terms, "mode": mode,
        "top_k": top_k, "fused": ranked[:top_k], "bm25": bm25, "vector": vec,
        "has_vec": has_vec, "vector_error": vec_error,
        "vec_error": vec_error,
        "access": access,
        "doc_acl": {"enforced": enforced, "allowed_docs": allowed_docs,
                    "denied_docs": denied_docs},
        "reranked": reranked, "rerank_error": rerank_error,
        "elapsed_ms": int((time.time() - started) * 1000),
    }


# ---------------------------------------------------------------- 文档级可见范围

def _doc_acl_lib(name: str) -> Path:
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    return lib_dir


def _doc_acl_doc(raw: str) -> str:
    text = (raw or "").strip()
    if not text or "/" in text or "\\" in text or text in (".", "..") \
            or text.lower() in RESERVED_NAMES:
        raise KbAdminError("非法文档名")
    return safe_doc_name(text)


def get_doc_acl(name: str) -> dict:
    lib_dir = _doc_acl_lib(name)
    snapshot = kb_doc_acl.load_snapshot(lib_dir)
    rules = snapshot.get("docs") or {}
    docs = []
    for doc in sorted(rules):
        rule = rules.get(doc)
        if not isinstance(rule, dict):
            rule = {}
        classification = rule.get("classification") or "inherit"
        docs.append({
            "doc": doc,
            "classification": classification
            if isinstance(classification, str) else "inherit",
            "allow_users": [str(x) for x in rule.get("allow_users") or []]
            if isinstance(rule.get("allow_users"), list) else [],
            "allow_roles": [str(x) for x in rule.get("allow_roles") or []]
            if isinstance(rule.get("allow_roles"), list) else [],
            "allow_departments": [str(x) for x in rule.get("allow_departments") or []]
            if isinstance(rule.get("allow_departments"), list) else [],
        })
    result = {"kb": name, "rules": rules, "docs": docs}
    if snapshot.get("error"):
        result["error"] = snapshot["error"]
    return result


def set_doc_acl(name: str, doc: str, *, classification: str = "internal",
                allow_users=None, allow_roles=None,
                allow_departments=None) -> dict:
    lib_dir = _doc_acl_lib(name)
    safe = _doc_acl_doc(doc)
    try:
        rule = kb_doc_acl.validate_rule(
            classification, allow_users, allow_roles, allow_departments)
        kb_doc_acl.write_rule(lib_dir, safe, rule)
    except ValueError as exc:
        raise KbAdminError(str(exc)) from exc
    return {"doc": safe, "rule": rule}


def clear_doc_acl(name: str, doc: str) -> dict:
    lib_dir = _doc_acl_lib(name)
    safe = _doc_acl_doc(doc)
    try:
        kb_doc_acl.write_rule(lib_dir, safe, None)
    except ValueError as exc:
        raise KbAdminError(str(exc)) from exc
    return {"doc": safe, "removed": True}


# ---------------------------------------------------------------- ZIP 批量导入

def _zip_entry_name(info: zipfile.ZipInfo) -> str:
    """取 zip 条目的相对路径（反斜杠归一化），并拒绝符号链接条目。"""
    mode = (info.external_attr >> 16) & 0o170000
    if stat.S_ISLNK(mode):
        raise KbAdminError(f"压缩包含符号链接条目：{info.filename}")
    return info.filename.replace("\\", "/").strip("/")


def _import_rel_name(raw: str) -> str:
    """把 zip 内路径压成单层文档名；超过一层子目录视为不合法。"""
    parts = [p for p in raw.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise KbAdminError(f"压缩包含路径穿越条目：{raw}")
    if not parts:
        raise KbAdminError(f"压缩包含空路径条目：{raw}")
    if len(parts) > 2:
        raise KbAdminError(f"压缩包目录层级过深（最多一层子目录）：{raw}")
    return parts[-1]


def import_zip(name: str, filename: str, data: bytes, *,
               overwrite: bool = False) -> dict:
    """把 zip 内的文档批量导入知识库（不触发重建，由路由层统一重建）。

    安全约束：条目数 ≤ MAX_IMPORT_ENTRIES、解压总量 ≤ MAX_IMPORT_BYTES、
    拒绝符号链接与 ``..``、只接受单层子目录、只导入 DOC_EXTS 后缀。
    返回 imported / skipped / conflicts 三张清单，便于前端逐条说明。
    """
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    if not data:
        raise KbAdminError("压缩包内容为空")
    if len(data) > MAX_IMPORT_BYTES:
        raise KbAdminError(
            f"压缩包超过上限（{MAX_IMPORT_BYTES // (1024 * 1024)}MB）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise KbAdminError("不是有效的 zip 压缩包") from exc

    imported: list[dict] = []
    skipped: list[dict] = []
    conflicts: list[dict] = []
    seen: dict[str, str] = {}
    total_bytes = 0
    try:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_IMPORT_ENTRIES:
            raise KbAdminError(
                f"压缩包条目过多（{len(infos)} > {MAX_IMPORT_ENTRIES}）")
        for info in infos:
            raw = _zip_entry_name(info)
            if not raw:
                continue
            base = raw.rsplit("/", 1)[-1]
            if base.startswith(".") or "__MACOSX" in raw or base.lower() in (
                    "thumbs.db", "desktop.ini"):
                skipped.append({"name": raw, "reason": "系统/隐藏文件"})
                continue
            doc_name = _import_rel_name(raw)
            if Path(doc_name).suffix.lower() not in DOC_EXTS:
                skipped.append({"name": raw, "reason": "不支持的文件类型"})
                continue
            try:
                safe = safe_doc_name(doc_name)
            except KbAdminError as exc:
                skipped.append({"name": raw, "reason": str(exc)})
                continue
            if safe in seen:
                skipped.append({"name": raw,
                                "reason": f"包内重名（已按 {seen[safe]} 处理）"})
                continue
            total_bytes += info.file_size
            if total_bytes > MAX_IMPORT_BYTES:
                raise KbAdminError(
                    f"解压后总量超过上限（{MAX_IMPORT_BYTES // (1024 * 1024)}MB）")
            target = lib_dir / safe
            if target.exists() and not overwrite:
                conflicts.append({"name": safe, "reason": "同名文档已存在"})
                continue
            with zf.open(info) as src:
                payload = src.read(MAX_IMPORT_BYTES + 1)
            if len(payload) > MAX_IMPORT_BYTES:
                raise KbAdminError(f"条目解压后超过上限：{raw}")
            try:
                file_assets.atomic_write_bytes(target, payload)
            except OSError as exc:
                raise KbAdminError("文档写入失败（检查知识库目录权限）") from exc
            seen[safe] = raw
            imported.append({"name": safe, "bytes": len(payload), "source": raw})
    finally:
        zf.close()
    if not imported:
        reason = "压缩包内没有可导入的文档"
        if conflicts:
            reason = "压缩包内文档全部同名（勾选覆盖后可重试）"
        raise KbAdminError(reason)
    return {"kb": name, "zip": filename or "", "imported": imported,
            "skipped": skipped, "conflicts": conflicts,
            "bytes": sum(i["bytes"] for i in imported)}


# ---------------------------------------------------------------- 包授权编辑

def _yaml_scalar(value: str) -> str:
    """JSON 字符串是合法的 YAML 双引号标量（中文/冒号/井号均无需转义）。"""
    return json.dumps(value, ensure_ascii=False)


def set_yaml_list(text: str, key: str, values: list[str]) -> str:
    """在 pack.yaml 文本中替换/删除顶层列表键，保留其余行与注释（v0.79）。

    values 非空：替换整块（含内联写法与缩进续行）为规范块列表；键不存在则
    追加到文件末尾。values 为空：整块删除（键缺失 = 该维度不限制）。
    """
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}\s*:", line):
            start = i
            break
    if start is None:
        if not values:
            return text
        body = lines[:]
        while body and not body[-1].strip():
            body.pop()
        block = [f"{key}:"] + [f"  - {_yaml_scalar(v)}" for v in values]
        return "\n".join(body + [""] + block) + "\n"
    end = start + 1
    while end < len(lines):
        nxt = lines[end]
        if nxt.startswith((" ", "\t")) or not nxt.strip():
            end += 1
            continue
        break
    block_end = end
    while block_end > start + 1 and not lines[block_end - 1].strip():
        block_end -= 1
    replacement = ([f"{key}:"] + [f"  - {_yaml_scalar(v)}" for v in values]
                   if values else [])
    return "\n".join(lines[:start] + replacement + lines[block_end:]) + "\n"


def validate_scope(*, knowledge_bases: list[str] | None,
                   allowed_roles: list[str] | None,
                   allowed_departments: list[str] | None) -> dict:
    """校验并归一化三类授权字段；不合法抛 KbAdminError。"""
    out: dict = {}
    if knowledge_bases is not None:
        if not isinstance(knowledge_bases, list):
            raise KbAdminError("knowledge_bases 必须是库名列表")
        names = sorted({str(k).strip().lower() for k in knowledge_bases if str(k).strip()})
        bad = [k for k in names if not valid_kb_name(k)]
        if bad:
            raise KbAdminError(f"非法库名：{', '.join(bad)}")
        missing = [k for k in names if not (kb_home() / k).is_dir()]
        if missing:
            raise KbAdminError(
                f"知识库不存在：{', '.join(missing)}（请先在「知识库」页签新建）")
        out["knowledge_bases"] = names
    if allowed_roles is not None:
        if not isinstance(allowed_roles, list):
            raise KbAdminError("allowed_roles 必须是角色列表")
        roles = []
        for r in allowed_roles:
            r = str(r).strip()
            if r not in VALID_ROLES:
                raise KbAdminError(
                    f"非法角色「{r}」（合法值: {' / '.join(VALID_ROLES)}）")
            if r not in roles:
                roles.append(r)
        out["allowed_roles"] = sorted(roles, key=VALID_ROLES.index)
    if allowed_departments is not None:
        if not isinstance(allowed_departments, list):
            raise KbAdminError("allowed_departments 必须是部门列表")
        depts = []
        for d in allowed_departments:
            d = str(d).strip()
            if not d:
                continue
            if len(d) > 64 or any(ord(c) < 32 for c in d):
                raise KbAdminError("部门名非法（≤64 字、不含控制字符）")
            if d not in depts:
                depts.append(d)
        if len(depts) > 64:
            raise KbAdminError("部门数量过多（上限 64）")
        out["allowed_departments"] = sorted(depts)
    return out


def update_pack_scope(pack_name: str, *, knowledge_bases: list[str] | None = None,
                      allowed_roles: list[str] | None = None,
                      allowed_departments: list[str] | None = None) -> tuple[str, str]:
    """改写领域包 pack.yaml 的授权字段（文本级，保留注释与键序）。

    返回 (状态, 文案)，状态 ∈ ok / not_found / refused / invalid / error。
    写后校验：重新扫描包必须 status=ok，否则回滚原文。强制签名模式下自动重签。
    """
    name = (pack_name or "").strip().lower()
    info = {p["name"]: p for p in packs.list_packs()}.get(name)
    if info is None:
        return ("not_found", f"领域包「{pack_name}」不存在")
    if info.get("platform"):
        return ("refused", f"平台包「{name}」不提供授权编辑（跨领域基础能力，始终全角色可用）")
    try:
        clean = validate_scope(knowledge_bases=knowledge_bases,
                               allowed_roles=allowed_roles,
                               allowed_departments=allowed_departments)
    except KbAdminError as exc:
        return ("invalid", str(exc))
    if not clean:
        return ("invalid", "没有可更新的授权字段")
    pack_dir = config.PACKS_DIR / name
    manifest = pack_dir / "pack.yaml"
    if not manifest.is_file():
        return ("not_found", f"领域包「{pack_name}」的 pack.yaml 不存在")
    original = manifest.read_text(encoding="utf-8", errors="replace")
    text = original
    for key in SCOPE_KEYS:
        if key in clean:
            text = set_yaml_list(text, key, clean[key])
    # 写前自检：改写后必须仍是合法 YAML 且三字段与请求一致
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return ("error", "改写后的 pack.yaml 不是合法 YAML，已放弃写入")
    if not isinstance(data, dict):
        return ("error", "改写后的 pack.yaml 结构异常，已放弃写入")
    for key, values in clean.items():
        if list(data.get(key) or []) != values:
            return ("error", f"改写校验失败（{key}），已放弃写入")

    def _apply(body: str) -> None:
        file_assets.atomic_write_text(manifest, body)
        if packsign.is_enforced():
            packsign.sign_pack_files(pack_dir)
        packs.invalidate_scan_cache()

    _apply(text)
    after = {p["name"]: p for p in packs.list_packs()}.get(name)
    if after is None or after.get("status") != "ok":
        # 回滚：原文 + 原签名
        try:
            file_assets.atomic_write_text(manifest, original)
            packs.invalidate_scan_cache()
        except OSError:
            logger.warning("[kb] 授权回滚写盘失败：%s", name)
        reason = (after or {}).get("error") or "包校验未通过"
        return ("error", f"授权未生效：{reason}")
    signed = "（已自动重签）" if packsign.is_enforced() else ""
    summary = []
    if "knowledge_bases" in clean:
        summary.append("知识库=" + (",".join(clean["knowledge_bases"])))
    if "allowed_roles" in clean:
        summary.append("角色=" + (",".join(clean["allowed_roles"]) or "全部"))
    if "allowed_departments" in clean:
        summary.append("部门=" + (",".join(clean["allowed_departments"]) or "全部"))
    return ("ok", f"领域包「{name}」授权已更新：{'；'.join(summary)}{signed}")


# ---------------------------------------------------------------- 使用侧可见性

def visible_libraries(role: str | None, department: str | None = None,
                      username: str | None = None) -> dict:
    """当前身份可见的知识库（v0.81）：非管理员的使用侧只读视图。

    判定完全复用 kb_access.kb_allowed（与 /api/kb/source 同一条链路），
    因此「控制台能看到」与「对话里检索工具能用」永远一致。
    返回的库不含文档清单与授权细节，只给库名、文档数、索引状态与声明包名。
    """
    all_packs = packs.list_packs()
    libs = []
    for lib_dir in _library_dirs():
        name = lib_dir.name
        if not kb_access.kb_allowed(name, role, department or "",
                                    packs_list=all_packs, username=username):
            continue
        declaring = [p for p in all_packs
                     if name in (p.get("knowledge_bases") or [])]
        active = [p for p in declaring if p.get("enabled")]
        index = index_state(lib_dir)
        meta = index.get("meta") or {}
        desc = next(((p.get("description") or "").strip()
                     for p in active if (p.get("description") or "").strip()), "")
        libs.append({
            "name": name,
            "doc_count": len(_doc_list(lib_dir)),
            "chunks": int(meta.get("n_chunks") or 0),
            "has_vec": bool(meta.get("has_vec")),
            "indexed": bool(index["exists"]),
            "stale": bool(index.get("stale")),
            "packs": [p["name"] for p in active] or [p["name"] for p in declaring],
            "description": desc or f"知识库「{name}」",
        })
    return {"libraries": libs, "count": len(libs)}


# ---------------------------------------------------------------- 按包视角模拟

def _actor_recall_denied(kb: str, actor_username: str | None,
                         actor_role: str | None,
                         actor_department: str | None) -> bool:
    """actor 召回校验（v0.90 / PLAN 19.2）：未传 actor 或库未启用成员管理 → 放行；
    启用成员管理 → 以 kb_allowed 为准（成员行先行：active 放行 / removed 否决，
    无成员行回退包 RBAC，保留全局 admin 对声明库的既有预览视图）；查询异常
    fail-closed。对话包工具路径仍用更严格的 kb_recall_allowed（非成员一律拒绝）。"""
    if actor_role is None and actor_username is None:
        return False
    try:
        from . import kb_members
        managed = kb_members.has_members(kb)
    except Exception:
        return True
    if not managed:
        return False
    try:
        return not kb_access.kb_allowed(
            kb, actor_role, actor_department or "",
            username=actor_username or None)
    except Exception:
        return True


_ACTOR_DENIED = "知识库不存在或无权访问"


def _access_report(kb: str, role: str | None, department: str | None,
                   username: str | None = None) -> dict:
    """按包视角模拟 RBAC：逐声明包给出角色/部门两维判定与最终放行结果。

    与 kb_access.kb_allowed 同口径（多包 OR），但把中间结果摊开，
    用于回答「为什么这个身份能/不能检索这个库」。
    """
    if role is None:
        return {"mode": "open", "allowed": True, "packs": [],
                "reason": "开放模式（AUTH_ENABLED=false）：不做身份判定"}
    entries = []
    for pack in packs.enabled_packs():
        if kb not in (pack.get("knowledge_bases") or []):
            continue
        allowed_roles = list(pack.get("allowed_roles") or [])
        allowed_depts = list(pack.get("allowed_departments") or [])
        role_msg = custom_tools.pack_role_denied(
            pack.get("name", kb), allowed_roles, role=role)
        scope_msg = custom_tools.pack_scope_denied(
            pack.get("name", kb), allowed_roles, allowed_depts,
            role=role, department=department or "")
        entries.append({
            "pack": pack.get("name", ""),
            "allowed_roles": allowed_roles,
            "allowed_departments": allowed_depts,
            "role_denied": role_msg,
            "denied": scope_msg,
            "allowed": scope_msg is None,
        })
    allowed = any(e["allowed"] for e in entries)
    if not entries:
        reason = "没有任何启用的领域包声明该知识库"
    elif allowed:
        hits = [e["pack"] for e in entries if e["allowed"]]
        reason = "放行（" + "、".join(hits) + "）"
    else:
        reason = entries[0]["denied"] or "无权限"
    report = {"mode": "acl", "allowed": allowed, "packs": entries,
              "reason": reason}
    if username is not None:
        try:
            from . import kb_members
            report["member"] = kb_members.member_snapshot(kb, username)
        except Exception:
            report["member"] = {"managed": None, "state": "error", "role": None}
    return report
