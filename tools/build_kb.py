#!/usr/bin/env python
"""知识库建索引工具（v0.17.24）：文档目录 → BM25 + 向量混合检索索引（SQLite 单文件）。

用法（在 agent-poc 目录下）：
    python tools/build_kb.py kb/common     # 通用知识库（平台包用）
    python tools/build_kb.py kb/hr         # HR 领域知识库（kb-demo 包用）

支持格式：.md/.txt/.docx/.pdf/.xlsx/.pptx/.html/.htm（解析器见 tools/kb_parsers.py，
统一转伪 Markdown 后分块）；.doc/.xls/.ppt 老格式明确报错提示转存 OOXML；
扫描件 PDF（无文本层）跳过 + WARNING；单文档失败不阻塞整库索引。

切块规则：按 Markdown 标题分层，段落合并到 ~500 字以内；
分词：中文按二元组（bigram）、英文/数字按单词——中文制度类文档检索够用，
零第三方依赖，完全离线可解释。知识更新后重跑本脚本即可（不碰包签名）。

向量通道（EMBED_BACKEND 配置化，与包内检索工具同一套配置）：
    local  （默认）fastembed + BAAI/bge-small-zh-v1.5，进程内离线推理，
           模型文件本地缓存（EMBED_CACHE_DIR 可指向预置目录，全程不联网）
    openai 外部 OpenAI 兼容 /v1/embeddings 服务（EMBED_API_BASE/EMBED_API_KEY）
引擎不可用（未装 fastembed/缺模型文件）时自动退化为纯 BM25 索引 + WARNING。

索引与查询两侧使用同一套分词；查询侧代码内嵌在各包的检索工具里
（包工具必须自包含，见 docs/PACK_GUIDE.md）。
"""
import errno
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Callable

import numpy as np

if os.name == "nt":
    import msvcrt
else:
    import fcntl

try:
    from tools import kb_parsers          # 作为模块导入（测试/被 import 场景）
except ImportError:                        # 脚本直跑：sys.path[0] = tools/
    import kb_parsers

try:
    from server import kb_embed
except ImportError:                        # 脚本直跑：补 server/ 到导入路径
    _SERVER_DIR = str(Path(__file__).resolve().parent.parent / "server")
    if _SERVER_DIR not in sys.path:
        sys.path.insert(0, _SERVER_DIR)
    import kb_embed

CHUNK_MAX = 500  # 每块目标最大字符数

PARSE_EXTS = (".md", ".txt", ".docx", ".pdf", ".xlsx", ".pptx", ".html", ".htm")
_LEGACY_EXTS = (".doc", ".xls", ".ppt")  # 老二进制格式：明确报错提示转存
_EMBED_BATCH = 32

_CJK = re.compile(r"[一-鿿]")
_WORD = re.compile(r"[a-z0-9]+")

_UNSET = object()  # build() 的 embed_fn 缺省哨兵：区分「未指定（走 env）」与「显式关闭」

FINGERPRINT_VERSION = "1"
_SQLITE_CONNECT = sqlite3.connect  # 预捕获：现役库只读校验不受 sqlite3.connect monkeypatch 影响

_BUSY_ERRNOS = {getattr(errno, name) for name in
                ("EACCES", "EDEADLK", "EAGAIN", "EWOULDBLOCK")
                if hasattr(errno, name)}


class BuildBusyError(RuntimeError):
    """跨进程重建锁被占用。"""


class _FileLockHandle:
    def __init__(self, fh):
        self._fh = fh
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        fh = self._fh
        try:
            try:
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        finally:
            try:
                fh.close()
            except OSError:
                pass


def _acquire_file_lock(lock_path: Path):
    """跨进程非阻塞文件锁：占用抛 BuildBusyError，锁不可用 fail-closed。"""
    fh = None
    locking = False
    try:
        fh = open(lock_path, "a+b")
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        fh.seek(0)
        locking = True
        if os.name == "nt":
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        winerror = getattr(exc, "winerror", None)
        if locking and (isinstance(exc, BlockingIOError)
                        or exc.errno in _BUSY_ERRNOS or winerror == 33):
            raise BuildBusyError("知识库正在重建索引，请稍后再试") from exc
        raise RuntimeError(
            f"知识库锁不可用（文件系统可能不支持文件锁）：{exc}") from exc
    return _FileLockHandle(fh)


def sha256_file(path: Path) -> str:
    """流式计算原始字节 sha256（64 位小写十六进制）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()

# ---------------------------------------------------------------- 向量引擎


_ENGINE = None
_ENGINE_ERROR = None


def _embed_model() -> str:
    return os.environ.get("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")


def _get_engine():
    """fastembed 引擎懒加载 + 本地优先 + 短超时；失败缓存供后续快速返回。"""
    global _ENGINE, _ENGINE_ERROR
    if _ENGINE is not None:
        return _ENGINE
    if _ENGINE_ERROR is not None:
        raise _ENGINE_ERROR
    try:
        _ENGINE = kb_embed.load_text_embedding(
            _embed_model(), os.environ.get("EMBED_CACHE_DIR") or None)
    except kb_embed.EmbedUnavailable as exc:
        _ENGINE_ERROR = exc
        raise
    return _ENGINE


def _embed_local(texts: list[str]) -> list[list[float]]:
    return [v.tolist() if hasattr(v, "tolist") else list(v)
            for v in _get_engine().embed(list(texts), batch_size=_EMBED_BATCH)]


def _embed_openai(texts: list[str]) -> list[list[float]]:
    """外部 OpenAI 兼容 /v1/embeddings（内网可调外部服务时按需配置）。"""
    import urllib.request
    base = os.environ.get("EMBED_API_BASE", "").rstrip("/")
    if not base:
        raise ValueError("EMBED_BACKEND=openai 需配置 EMBED_API_BASE")
    key = os.environ.get("EMBED_API_KEY", "")
    out: list[list[float]] = []
    for i in range(0, len(texts), _EMBED_BATCH):
        batch = texts[i:i + _EMBED_BATCH]
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(
            base + "/embeddings",
            data=json.dumps({"model": _embed_model(), "input": batch}).encode("utf-8"),
            headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out.extend(item["embedding"] for item in data["data"])
    return out


def _resolve_embed() -> Callable[[list[str]], list[list[float]]]:
    if os.environ.get("EMBED_BACKEND", "local").strip().lower() == "openai":
        return _embed_openai
    return _embed_local


# ---------------------------------------------------------------- 分词与分块


def tokenize(text: str) -> list[str]:
    """中文 bigram（连续汉字段内两两组合）+ 英文/数字单词。
    索引与查询必须用同一个分词器。"""
    text = text.lower()
    terms = list(_WORD.findall(text))
    buf: list[str] = []

    def flush() -> None:
        if len(buf) == 1:
            terms.append(buf[0])
        else:
            for i in range(len(buf) - 1):
                terms.append(buf[i] + buf[i + 1])
        buf.clear()

    for ch in text:
        if _CJK.match(ch):
            buf.append(ch)
        else:
            flush()
    flush()
    return terms


def chunk_markdown(text: str) -> list[tuple[str, str]]:
    """按标题切块，返回 (标题路径, 块内容)。小段落向标题块内合并。"""
    chunks: list[tuple[str, str]] = []
    heading = "（前言）"
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            chunks.append((heading, body))

    for line in text.splitlines():
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            flush()
            buf = []
            heading = m.group(2).strip()
        else:
            buf.append(line)
            if sum(len(x) for x in buf) > CHUNK_MAX:
                flush()
                buf = []
    flush()
    # 二次合并过小的块（同标题下）
    merged: list[tuple[str, str]] = []
    for h, c in chunks:
        if merged and merged[-1][0] == h and len(merged[-1][1]) + len(c) <= CHUNK_MAX:
            merged[-1] = (h, merged[-1][1] + "\n" + c)
        else:
            merged.append((h, c))
    return merged


def _agg_anchor(vals: list) -> dict | None:
    """把一块内的行锚点聚合为单一定位锚点（min~max 区间；xlsx 取首个 Sheet）。"""
    vals = [v for v in vals if v]
    if not vals:
        return None
    kind = vals[0]["kind"]
    if kind == "sheet":
        sheet = vals[0].get("sheet", "")
        vals = [v for v in vals if v.get("sheet") == sheet]
    nums = [n for v in vals for n in (v["a"], v.get("b", v["a"]))]
    agg = {"kind": kind, "a": min(nums), "b": max(nums)}
    if kind == "sheet":
        agg["sheet"] = vals[0].get("sheet", "")
    return agg


def chunk_markdown_anchored(text: str, anchors: list) -> list[tuple[str, str, dict | None]]:
    """锚点版分块：与 chunk_markdown 同算法（标题分层 + 二次合并），
    返回 (标题路径, 块内容, 聚合锚点 dict 或 None)。锚点由 chunk 内首末行的
    行锚点聚合而来（见 kb_parsers 锚点约定），无锚点行（空行/分隔行）忽略。"""
    lines = text.splitlines()
    groups: list[tuple[str, list[int]]] = []  # (标题, 块内行号列表)
    heading = "（前言）"
    buf: list[int] = []

    def flush() -> None:
        idxs = list(buf)
        buf.clear()
        if any(lines[i].strip() for i in idxs):
            groups.append((heading, idxs))

    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            flush()
            heading = m.group(2).strip()
        else:
            buf.append(i)
            if sum(len(lines[j]) for j in buf) > CHUNK_MAX:
                flush()
    flush()
    # 二次合并过小的块（同标题下）——与 chunk_markdown 同规则
    merged: list[tuple[str, list[int]]] = []
    for h, idxs in groups:
        if merged and merged[-1][0] == h:
            prev = "\n".join(lines[j] for j in merged[-1][1]).strip()
            cur = "\n".join(lines[j] for j in idxs).strip()
            if len(prev) + len(cur) <= CHUNK_MAX:
                merged[-1] = (h, merged[-1][1] + idxs)
                continue
        merged.append((h, idxs))
    out: list[tuple[str, str, dict | None]] = []
    for h, idxs in merged:
        content = "\n".join(lines[j] for j in idxs).strip()
        anchor = _agg_anchor([anchors[j] for j in idxs if 0 <= j < len(anchors)])
        out.append((h, content, anchor))
    return out


# ---------------------------------------------------------------- 建索引


def _legacy_skipped_stats(kb_dir: Path) -> dict:
    return {
        "skipped": True, "docs": 0, "chunks": 0, "terms": 0, "dim": 0,
        "has_vec": False, "failed": [], "warnings": [],
        "db": str(kb_dir / "kb.db"),
        "incremental": {
            "mode": "noop", "reason": "no_docs",
            "added": [], "updated": [], "deleted": [], "unchanged": 0,
            "reused_chunks": 0, "rebuilt_chunks": 0,
            "embedded_chunks": 0, "rewritten": False,
        },
    }


def _print_failed(failed: list[tuple[str, str]]) -> None:
    if not failed:
        return
    print(f"WARNING：{len(failed)} 份文档未能入库：")
    for name, reason in failed:
        print(f"  - {name}：{reason}")


def _print_warnings(warnings: list[tuple[str, str]]) -> None:
    if not warnings:
        return
    print(f"WARNING：{len(warnings)} 条解析告警（相关文档已部分入库或跳过，请人工核对）：")
    for name, msg in warnings:
        print(f"  - {name}：{msg}")


def _format_avgdl(total_dl: int, n_chunks: int) -> str:
    if n_chunks <= 0 or total_dl == 0:
        return "0"
    return str(total_dl / n_chunks)


def _chunk_rows(doc_name: str, text: str, anchors: list) -> list[tuple]:
    try:
        chunked = chunk_markdown_anchored(text, anchors)
    except Exception as e:
        print(f"WARNING：{doc_name} 锚点分块失败，降级无锚点入库"
              f"（{type(e).__name__}）")
        chunked = [(h, c, None) for h, c in chunk_markdown(text)]
    rows: list[tuple] = []
    for heading, content, anchor in chunked:
        terms = tokenize(content)
        if not terms:
            continue
        tf: dict[str, int] = {}
        for t in terms:
            tf[t] = tf.get(t, 0) + 1
        rows.append((doc_name, heading, content, len(terms),
                     json.dumps(tf, ensure_ascii=False),
                     json.dumps(anchor, ensure_ascii=False) if anchor else None))
    return rows


def _load_document(p: Path, kb_dir: Path, expected_sha: str | None = None,
                   warnings: list[tuple[str, str]] | None = None):
    """解析+分块单文档；返回 (rows, sha256, size, error)。"""
    try:
        limit = kb_parsers.MAX_FILE_MB * 1024 * 1024
        if p.stat().st_size > limit:
            raise kb_parsers.KbParseError(
                f"超过单文件解析上限 {kb_parsers.MAX_FILE_MB}MB，已跳过")
        baseline = expected_sha
        for _attempt in range(2):
            sha_before = sha256_file(p)
            size = p.stat().st_size
            doc_warnings: list[str] = []
            if p.suffix.lower() in (".md", ".txt"):
                text = p.read_text(encoding="utf-8")
                anchors = [{"kind": "line", "a": i + 1}
                           for i in range(len(text.splitlines()))]
            else:
                result = kb_parsers.parse_document_for_build(p)
                text, anchors = result.text, result.anchors
                doc_warnings = list(result.warnings)
                if not text.strip():
                    raise kb_parsers.KbParseError(
                        doc_warnings[0] if doc_warnings else "未提取到有效内容")
            rows = _chunk_rows(p.name, text, anchors)
            sha_after = sha256_file(p)
            if (sha_after == sha_before
                    and (baseline is None or sha_before == baseline)):
                if warnings is not None:
                    warnings.extend((p.name, msg) for msg in doc_warnings)
                return rows, sha_before, size, None
            baseline = None
        return [], "", 0, "文档在解析期间被修改"
    except Exception as e:
        msg = str(e).replace(str(kb_dir), "") or type(e).__name__
        return [], "", 0, msg


def _df_from_chunk_rows(rows: list[tuple]) -> dict[str, int]:
    df: dict[str, int] = {}
    for row in rows:
        for term in json.loads(row[4]).keys():
            df[term] = df.get(term, 0) + 1
    return df


def _inspect_existing_index(db_path: Path) -> dict:
    info = {
        "reusable": False, "reason": "no_index", "fingerprints": None,
        "meta": {}, "n_chunks": 0, "n_terms": 0, "n_docs": 0,
        "has_vec": False, "dim": 0,
    }
    if not db_path.is_file():
        return info
    conn = None
    try:
        try:
            conn = _SQLITE_CONNECT(f"file:{db_path}?mode=ro", uri=True)
        except (sqlite3.Error, OSError):
            info["reason"] = "index_corrupt"
            return info
        try:
            def _fetchall(sql, params=()):
                return conn.execute(sql, params).fetchall()

            try:
                table_rows = _fetchall(
                    "SELECT name FROM sqlite_master WHERE type='table'")
                tables = {row[0] for row in table_rows}
            except (sqlite3.Error, OSError):
                info["reason"] = "index_corrupt"
                return info
            if not {"chunks", "df", "meta"}.issubset(tables):
                info["reason"] = "index_corrupt"
                return info
            try:
                meta_rows = _fetchall("SELECT key, value FROM meta")
                meta = {key: value for key, value in meta_rows}
                chunks_count_rows = _fetchall("SELECT COUNT(*) FROM chunks")
                n_chunks = int(chunks_count_rows[0][0]) if chunks_count_rows else 0
                df_count_rows = _fetchall("SELECT COUNT(*) FROM df")
                n_terms = int(df_count_rows[0][0]) if df_count_rows else 0
            except (sqlite3.Error, OSError):
                info["reason"] = "index_corrupt"
                return info
            required = ("n_chunks", "avgdl", "has_vec", "dim",
                        "embed_backend", "embed_model", "n_docs", "built_at")
            if any(key not in meta for key in required):
                info["reason"] = "index_corrupt"
                return info

            def _nonneg_int(value) -> bool:
                return (isinstance(value, str)
                        and re.fullmatch(r"\d+", value) is not None)

            if not all(_nonneg_int(meta[key]) for key in
                       ("n_chunks", "n_docs", "dim", "built_at")):
                info["reason"] = "index_corrupt"
                return info
            try:
                avgdl = float(meta["avgdl"])
                if not math.isfinite(avgdl) or avgdl < 0:
                    raise ValueError
            except (TypeError, ValueError):
                info["reason"] = "index_corrupt"
                return info
            if (meta["has_vec"] not in ("0", "1")
                    or not isinstance(meta["embed_backend"], str)
                    or not isinstance(meta["embed_model"], str)):
                info["reason"] = "index_corrupt"
                return info
            if int(meta["n_chunks"]) != n_chunks:
                info["reason"] = "index_corrupt"
                return info
            if "doc_fingerprints" not in tables or "fingerprint_version" not in meta:
                info["reason"] = "legacy_index"
                return info
            if meta["fingerprint_version"] != FINGERPRINT_VERSION:
                info["reason"] = "fingerprint_version_mismatch"
                return info
            try:
                fp_cols = _fetchall("PRAGMA table_info(doc_fingerprints)")
                fp_rows = _fetchall(
                    "SELECT doc, sha256, size, indexed_at FROM doc_fingerprints")
                chunk_doc_rows = _fetchall("SELECT DISTINCT doc FROM chunks")
            except (sqlite3.Error, OSError):
                info["reason"] = "fingerprint_corrupt"
                return info
            expected_cols = {
                "doc": ("TEXT", 0, 1),
                "sha256": ("TEXT", 1, 0),
                "size": ("INTEGER", 1, 0),
                "indexed_at": ("INTEGER", 1, 0),
            }
            # PRAGMA table_info: (cid, name, type, notnull, dflt_value, pk)
            if (len(fp_cols) != len(expected_cols)
                    or any(row[1] not in expected_cols
                           or str(row[2] or "").upper()
                           != expected_cols[row[1]][0]
                           or int(row[3] or 0) != expected_cols[row[1]][1]
                           or int(row[5] or 0) != expected_cols[row[1]][2]
                           for row in fp_cols)):
                info["reason"] = "fingerprint_corrupt"
                return info
            fps: dict[str, str] = {}
            fp_ok = True
            for doc, sha, size, indexed_at in fp_rows:
                if (not isinstance(doc, str) or not doc
                        or not isinstance(sha, str)
                        or re.fullmatch(r"[0-9a-f]{64}", sha) is None
                        or not isinstance(size, int) or isinstance(size, bool)
                        or size < 0
                        or not isinstance(indexed_at, int)
                        or isinstance(indexed_at, bool) or indexed_at < 0):
                    fp_ok = False
                    break
                fps[doc] = sha
            chunk_docs = {row[0] for row in chunk_doc_rows}
            if (not fp_ok or len(fp_rows) != int(meta["n_docs"])
                    or not chunk_docs.issubset(fps.keys())):
                info["reason"] = "fingerprint_corrupt"
                return info
            has_vec = meta["has_vec"] == "1"
            dim = int(meta["dim"])
            try:
                if has_vec:
                    if dim <= 0:
                        info["reason"] = "vector_state_invalid"
                        return info
                    null_rows = _fetchall(
                        "SELECT COUNT(*) FROM chunks WHERE vec IS NULL")
                    bad_len = _fetchall(
                        "SELECT COUNT(*) FROM chunks "
                        "WHERE vec IS NOT NULL AND length(vec) != ?",
                        (dim * 4,))
                    if ((null_rows and null_rows[0][0])
                            or (bad_len and bad_len[0][0])):
                        info["reason"] = "vector_state_invalid"
                        return info
                else:
                    if dim != 0:
                        info["reason"] = "vector_state_invalid"
                        return info
                    non_null = _fetchall(
                        "SELECT COUNT(*) FROM chunks WHERE vec IS NOT NULL")
                    if non_null and non_null[0][0]:
                        info["reason"] = "vector_state_invalid"
                        return info
            except (sqlite3.Error, OSError):
                info["reason"] = "vector_state_invalid"
                return info
            info.update({
                "reusable": True, "reason": None, "fingerprints": fps,
                "meta": meta, "n_chunks": n_chunks, "n_terms": n_terms,
                "n_docs": int(meta["n_docs"]), "has_vec": has_vec, "dim": dim,
            })
            return info
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    except (sqlite3.Error, OSError):
        info["reason"] = "index_corrupt"
        return info


def _noop_result(kb_dir: Path, existing: dict, *, reason: str,
                 skipped: bool = False, added=None, updated=None,
                 deleted=None, unchanged: int | None = None,
                 failed=None, warnings=None) -> dict:
    n_chunks = existing["n_chunks"]
    n_docs = existing["n_docs"]
    has_vec = existing["has_vec"]
    dim = existing["dim"] if has_vec else 0
    failed = failed or []
    warnings = warnings or []
    return {
        "skipped": skipped, "docs": n_docs, "chunks": n_chunks,
        "terms": existing["n_terms"], "dim": dim, "has_vec": has_vec,
        "failed": [[name, reason_] for name, reason_ in failed],
        "warnings": [[name, msg] for name, msg in warnings],
        "db": str(kb_dir / "kb.db"),
        "incremental": {
            "mode": "noop", "reason": reason,
            "added": list(added or []), "updated": list(updated or []),
            "deleted": list(deleted or []),
            "unchanged": n_docs if unchanged is None else unchanged,
            "reused_chunks": n_chunks, "rebuilt_chunks": 0,
            "embedded_chunks": 0, "rewritten": False,
        },
    }


def _backup_and_replace(db_path: Path, tmp_path: Path, bak_path: Path) -> None:
    if db_path.exists():
        try:
            shutil.copy2(db_path, bak_path)
        except OSError as e:
            print(f"WARNING：旧索引备份 kb.db.bak 失败（继续替换，旧版不保留）: {e}")
    for attempt in range(3):
        try:
            os.replace(tmp_path, db_path)
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.1)


def _parse_and_embed(kb_dir: Path, docs: list[Path], embed_fn) -> dict:
    """解析文档并（可选）生成向量；SQLite 与 PG 两种后端共用。"""
    parsed: list[dict] = []
    failed: list[tuple[str, str]] = []
    warnings: list[tuple[str, str]] = []
    for p in docs:
        rows, sha, size, err = _load_document(p, kb_dir, warnings=warnings)
        if err is not None:
            failed.append((p.name, err))
            continue
        parsed.append({"doc": p.name, "rows": rows, "sha": sha, "size": size})

    chunks_all = [row for entry in parsed for row in entry["rows"]]
    resolved_embed = _resolve_embed() if embed_fn is _UNSET else embed_fn
    vecs = None
    dim = 0
    embedded_chunks = 0
    if resolved_embed is not None and chunks_all:
        try:
            vecs = resolved_embed([c[2] for c in chunks_all])
            if not vecs:
                raise ValueError("返回向量维度不一致")
            dim = len(vecs[0])
            if len(vecs) != len(chunks_all) or any(len(v) != dim for v in vecs):
                raise ValueError("返回向量维度不一致")
            embedded_chunks = len(chunks_all)
        except Exception as e:
            print("WARNING：向量通道不可用，索引/检索退化为 BM25"
                  f"（{kb_embed.describe_error(e)}）")
            vecs = None
            dim = 0
            embedded_chunks = 0
    return {"parsed": parsed, "failed": failed, "warnings": warnings,
            "chunks": chunks_all, "vecs": vecs, "dim": dim,
            "embedded_chunks": embedded_chunks}


def _full_rebuild(kb_dir: Path, docs: list[Path], reason: str, embed_fn,
                  *, write_fingerprints: bool = True,
                  changed_stats: dict | None = None) -> dict:
    if reason == "duplicate_doc_names":
        print("WARNING：存在同名文档，回退全量重建（duplicate_doc_names），"
              "请重命名后启用增量")
    elif reason != "no_index":
        print(f"WARNING：增量状态不可用，回退全量重建（{reason}）")

    scanned_names = sorted({p.name for p in docs})
    if reason == "embed_config_changed" and changed_stats is not None:
        added = list(changed_stats.get("added", []))
        updated = list(changed_stats.get("updated", []))
        deleted = list(changed_stats.get("deleted", []))
        unchanged = int(changed_stats.get("unchanged", 0))
    else:
        added, updated, deleted, unchanged = scanned_names, [], [], 0

    built = _parse_and_embed(kb_dir, docs, embed_fn)
    parsed = built["parsed"]
    failed = built["failed"]
    warnings = built["warnings"]
    chunks_all = built["chunks"]
    vecs = built["vecs"]
    dim = built["dim"]
    embedded_chunks = built["embedded_chunks"]

    db_path = kb_dir / "kb.db"
    tmp_path = kb_dir / "kb.db.tmp"
    bak_path = kb_dir / "kb.db.bak"
    tmp_path.unlink(missing_ok=True)
    n_chunks = len(chunks_all)
    df = _df_from_chunk_rows(chunks_all)
    total_dl = sum(row[3] for row in chunks_all)
    avgdl = _format_avgdl(total_dl, n_chunks)
    backend = os.environ.get("EMBED_BACKEND", "local").strip().lower()
    model = _embed_model()
    if n_chunks == 0 or vecs is None:
        has_vec = "0"
        dim_str = "0"
        final_dim = 0
    else:
        has_vec = "1"
        dim_str = str(dim)
        final_dim = dim
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            conn.execute("CREATE TABLE chunks (doc TEXT, heading TEXT, content TEXT,"
                         " dl INTEGER, terms TEXT, vec BLOB, anchor TEXT)")
            conn.execute("CREATE TABLE df (term TEXT PRIMARY KEY, n INTEGER)")
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            if write_fingerprints:
                conn.execute(
                    "CREATE TABLE doc_fingerprints (doc TEXT PRIMARY KEY,"
                    " sha256 TEXT NOT NULL, size INTEGER NOT NULL,"
                    " indexed_at INTEGER NOT NULL)")
            for i, row in enumerate(chunks_all):
                vec_blob = (None if vecs is None
                            else np.asarray(vecs[i], dtype="<f4").tobytes())
                conn.execute(
                    "INSERT INTO chunks VALUES (?,?,?,?,?,?,?)",
                    (row[0], row[1], row[2], row[3], row[4], vec_blob, row[5]))
            if write_fingerprints:
                now = int(time.time())
                fp_rows = [(entry["doc"], entry["sha"], entry["size"], now)
                           for entry in parsed]
                if fp_rows:
                    conn.executemany(
                        "INSERT INTO doc_fingerprints VALUES (?,?,?,?)", fp_rows)
            conn.executemany("INSERT INTO df VALUES (?,?)", list(df.items()))
            meta_rows = [
                ("n_chunks", str(n_chunks)),
                ("avgdl", avgdl),
                ("has_vec", has_vec),
                ("dim", dim_str),
                ("embed_backend", backend),
                ("embed_model", model),
                ("n_docs", str(len(parsed))),
                ("built_at", str(int(time.time()))),
            ]
            if write_fingerprints:
                meta_rows.append(("fingerprint_version", FINGERPRINT_VERSION))
            conn.executemany("INSERT INTO meta VALUES (?,?)", meta_rows)
            conn.commit()
            check = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
        if not check or check[0] != "ok":
            raise RuntimeError(f"新索引完整性校验失败: {check}")
        _backup_and_replace(db_path, tmp_path, bak_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    vec_info = (f"，向量 {final_dim} 维" if has_vec == "1"
                else "（未启用向量，仅 BM25）")
    print(f"已建索引（{kb_dir.name}）：{len(parsed)} 份文档入库 → "
          f"{n_chunks} 块，{len(df)} 个词项{vec_info}")
    _print_failed(failed)
    _print_warnings(warnings)
    return {
        "skipped": False, "docs": len(parsed), "chunks": n_chunks,
        "terms": len(df), "dim": final_dim, "has_vec": has_vec == "1",
        "failed": [[name, reason_] for name, reason_ in failed],
        "warnings": [[name, msg] for name, msg in warnings],
        "db": str(db_path),
        "incremental": {
            "mode": "full", "reason": reason,
            "added": added, "updated": updated, "deleted": deleted,
            "unchanged": unchanged, "reused_chunks": 0,
            "rebuilt_chunks": n_chunks, "embedded_chunks": embedded_chunks,
            "rewritten": True,
        },
    }


def _incremental_rebuild(kb_dir: Path, existing: dict, docs_by_name: dict,
                         added: list[str], updated: list[str],
                         deleted: list[str], disk: dict[str, str],
                         embed_fn, failed: list[tuple[str, str]]) -> dict:
    resolved_embed = _resolve_embed() if embed_fn is _UNSET else embed_fn
    old_meta = existing["meta"]
    old_has_vec = existing["has_vec"]
    old_dim = existing["dim"]
    backend = os.environ.get("EMBED_BACKEND", "local").strip().lower()
    model = _embed_model()
    old_fps = existing["fingerprints"] or {}
    unchanged = sum(1 for n in disk
                    if n in old_fps and disk[n] == old_fps[n])
    changed_stats = {"added": added, "updated": updated,
                     "deleted": deleted, "unchanged": unchanged}
    all_docs = sorted(docs_by_name.values(),
                      key=lambda p: str(p.relative_to(kb_dir)))

    parsed: list[dict] = []
    warnings: list[tuple[str, str]] = []
    for name in sorted(set(added) | set(updated)):
        p = docs_by_name.get(name)
        if p is None:
            continue
        rows, sha, size, err = _load_document(
            p, kb_dir, expected_sha=disk.get(name), warnings=warnings)
        if err is not None:
            failed.append((name, err))
            continue
        parsed.append({"doc": name, "rows": rows, "sha": sha, "size": size})
    new_chunks = [row for entry in parsed for row in entry["rows"]]
    effective = bool(deleted or updated or parsed)
    if not effective:
        _print_failed(failed)
        _print_warnings(warnings)
        return _noop_result(
            kb_dir, existing, reason="no_effective_changes", skipped=False,
            added=added, updated=updated, deleted=deleted,
            unchanged=unchanged, failed=failed, warnings=warnings)

    embed_new = False
    degrade = False
    if old_has_vec:
        if new_chunks:
            if resolved_embed is None:
                degrade = True
                print("WARNING：向量引擎不可用，本次仅建 BM25 索引（RuntimeError）")
            elif (old_meta.get("embed_backend") != backend
                  or old_meta.get("embed_model") != model):
                return _full_rebuild(
                    kb_dir, all_docs, "embed_config_changed", resolved_embed,
                    changed_stats=changed_stats)
            else:
                embed_new = True
    elif new_chunks and resolved_embed is not None:
        probe_texts = [c[2] for c in new_chunks[:_EMBED_BATCH]]
        try:
            probe_vecs = resolved_embed(probe_texts)
            if not probe_vecs or len(probe_vecs) != len(probe_texts):
                raise ValueError("返回向量维度不一致")
            pdim = len(probe_vecs[0])
            if pdim <= 0 or any(len(v) != pdim for v in probe_vecs):
                raise ValueError("返回向量维度不一致")
        except Exception as e:
            print(f"WARNING：向量引擎不可用，本次仅建 BM25 索引（{type(e).__name__}）")
            degrade = True
        else:
            return _full_rebuild(
                kb_dir, all_docs, "embed_config_changed", resolved_embed,
                changed_stats=changed_stats)

    db_path = kb_dir / "kb.db"
    tmp_path = kb_dir / "kb.db.tmp"
    bak_path = kb_dir / "kb.db.bak"
    tmp_path.unlink(missing_ok=True)
    rebuilt_chunks = len(new_chunks)
    embedded_chunks = 0
    reused_chunks = 0
    try:
        shutil.copy2(db_path, tmp_path)
        conn = sqlite3.connect(str(tmp_path))
        try:
            remove_docs = sorted(set(updated) | set(deleted))
            if remove_docs:
                placeholders = ",".join("?" for _ in remove_docs)
                conn.execute(
                    f"DELETE FROM chunks WHERE doc IN ({placeholders})", remove_docs)
                conn.execute(
                    f"DELETE FROM doc_fingerprints WHERE doc IN ({placeholders})",
                    remove_docs)
            reused_rows = conn.execute("SELECT COUNT(*) FROM chunks").fetchall()
            reused_chunks = int(reused_rows[0][0]) if reused_rows else 0
            inserted: list[tuple[int, str]] = []
            for entry in parsed:
                for row in entry["rows"]:
                    cur = conn.execute(
                        "INSERT INTO chunks (doc, heading, content, dl, terms,"
                        " vec, anchor) VALUES (?,?,?,?,?,NULL,?)",
                        (row[0], row[1], row[2], row[3], row[4], row[5]))
                    inserted.append((cur.lastrowid, row[2]))
            if parsed:
                now = int(time.time())
                conn.executemany(
                    "INSERT INTO doc_fingerprints VALUES (?,?,?,?)",
                    [(entry["doc"], entry["sha"], entry["size"], now)
                     for entry in parsed])
            if embed_new and inserted:
                try:
                    all_vecs: list[list[float]] = []
                    for i in range(0, len(inserted), _EMBED_BATCH):
                        batch = inserted[i:i + _EMBED_BATCH]
                        texts = [content for _, content in batch]
                        vecs_batch = resolved_embed(texts)
                        if not vecs_batch or len(vecs_batch) != len(texts):
                            raise ValueError("返回向量维度不一致")
                        if any(len(v) != old_dim for v in vecs_batch):
                            raise ValueError("返回向量维度不一致")
                        all_vecs.extend(vecs_batch)
                    for (rowid, _content), vec in zip(inserted, all_vecs):
                        conn.execute(
                            "UPDATE chunks SET vec=? WHERE rowid=?",
                            (np.asarray(vec, dtype="<f4").tobytes(), rowid))
                    embedded_chunks = len(inserted)
                except Exception as e:
                    print(f"WARNING：向量引擎不可用，本次仅建 BM25 索引（{type(e).__name__}）")
                    degrade = True
                    embedded_chunks = 0
            if degrade:
                conn.execute("UPDATE chunks SET vec = NULL")
                embedded_chunks = 0
            chunk_rows = conn.execute("SELECT dl, terms FROM chunks").fetchall()
            n_chunks = len(chunk_rows)
            total_dl = 0
            df: dict[str, int] = {}
            for dl, terms_json in chunk_rows:
                total_dl += int(dl or 0)
                for term in json.loads(terms_json).keys():
                    df[term] = df.get(term, 0) + 1
            conn.execute("DELETE FROM df")
            conn.executemany("INSERT INTO df VALUES (?,?)", list(df.items()))
            n_docs_rows = conn.execute(
                "SELECT COUNT(*) FROM doc_fingerprints").fetchall()
            n_docs = int(n_docs_rows[0][0]) if n_docs_rows else 0
            avgdl = _format_avgdl(total_dl, n_chunks)
            if n_chunks == 0:
                final_has_vec, final_dim_str = "0", "0"
                final_backend, final_model = backend, model
            elif degrade:
                final_has_vec, final_dim_str = "0", "0"
                final_backend, final_model = backend, model
            elif embedded_chunks > 0:
                final_has_vec, final_dim_str = "1", str(old_dim)
                final_backend, final_model = backend, model
            else:
                final_has_vec = old_meta.get("has_vec", "0")
                final_dim_str = old_meta.get("dim", "0")
                final_backend = old_meta.get("embed_backend", backend)
                final_model = old_meta.get("embed_model", model)
            meta_rows = [
                ("n_chunks", str(n_chunks)),
                ("avgdl", avgdl),
                ("has_vec", final_has_vec),
                ("dim", final_dim_str),
                ("embed_backend", final_backend),
                ("embed_model", final_model),
                ("n_docs", str(n_docs)),
                ("built_at", str(int(time.time()))),
                ("fingerprint_version", FINGERPRINT_VERSION),
            ]
            conn.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", meta_rows)
            conn.commit()
            check = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
        if not check or check[0] != "ok":
            raise RuntimeError(f"新索引完整性校验失败: {check}")
        _backup_and_replace(db_path, tmp_path, bak_path)
    finally:
        tmp_path.unlink(missing_ok=True)

    final_dim = int(final_dim_str) if final_has_vec == "1" else 0
    vec_info = (f"，向量 {final_dim} 维" if final_has_vec == "1"
                else "（未启用向量，仅 BM25）")
    print(f"已建索引（{kb_dir.name}）：{n_docs} 份文档入库 → "
          f"{n_chunks} 块，{len(df)} 个词项{vec_info}")
    _print_failed(failed)
    _print_warnings(warnings)
    return {
        "skipped": False, "docs": n_docs, "chunks": n_chunks,
        "terms": len(df), "dim": final_dim, "has_vec": final_has_vec == "1",
        "failed": [[name, reason_] for name, reason_ in failed],
        "warnings": [[name, msg] for name, msg in warnings],
        "db": str(db_path),
        "incremental": {
            "mode": "incremental", "reason": "changes",
            "added": added, "updated": updated, "deleted": deleted,
            "unchanged": unchanged,
            "reused_chunks": reused_chunks,
            "rebuilt_chunks": rebuilt_chunks,
            "embedded_chunks": embedded_chunks, "rewritten": True,
        },
    }


# ---------------------------------------------------------------- PostgreSQL 后端（P18.4）


def _pg_module():
    """取出共享索引模块 kb_index_pg（仓库内走 server 包，沙箱内走顶层模块）。"""
    try:
        from server import kb_index_pg as pg
        return pg
    except ImportError:
        pass
    try:
        import kb_index_pg as pg
        return pg
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from server import kb_index_pg as pg
        return pg


def _index_backend() -> str:
    """索引后端：KB_INDEX_BACKEND → STATE_BACKEND → sqlite（与 kb_index_pg 同口径）。"""
    return _pg_module().resolve_backend()


def _pg_full_rebuild(conn, kb_dir: Path, docs: list[Path], reason: str, embed_fn,
                     *, write_fingerprints: bool = True,
                     changed_stats: dict | None = None) -> dict:
    """PG 全量重建：解析 + 向量 + 单事务写入（等价 SQLite 的临时库原子替换）。"""
    if reason == "duplicate_doc_names":
        print("WARNING：存在同名文档，回退全量重建（duplicate_doc_names），"
              "请重命名后启用增量")
    elif reason != "no_index":
        print(f"WARNING：增量状态不可用，回退全量重建（{reason}）")

    scanned_names = sorted({p.name for p in docs})
    if reason == "embed_config_changed" and changed_stats is not None:
        added = list(changed_stats.get("added", []))
        updated = list(changed_stats.get("updated", []))
        deleted = list(changed_stats.get("deleted", []))
        unchanged = int(changed_stats.get("unchanged", 0))
    else:
        added, updated, deleted, unchanged = scanned_names, [], [], 0

    built = _parse_and_embed(kb_dir, docs, embed_fn)
    parsed = built["parsed"]
    failed = built["failed"]
    warnings = built["warnings"]
    chunks_all = built["chunks"]
    vecs = built["vecs"]
    dim = built["dim"]
    embedded_chunks = built["embedded_chunks"]

    n_chunks = len(chunks_all)
    df = _df_from_chunk_rows(chunks_all)
    avgdl = _format_avgdl(sum(row[3] for row in chunks_all), n_chunks)
    backend = os.environ.get("EMBED_BACKEND", "local").strip().lower()
    model = _embed_model()
    if n_chunks == 0 or vecs is None:
        has_vec, dim_str, final_dim = "0", "0", 0
    else:
        has_vec, dim_str, final_dim = "1", str(dim), dim
    chunk_rows = [(row[0], row[1], row[2], row[3], row[4],
                   None if vecs is None else list(vecs[i]), row[5])
                  for i, row in enumerate(chunks_all)]
    now = int(time.time())
    meta = {
        "n_chunks": str(n_chunks), "avgdl": avgdl, "has_vec": has_vec,
        "dim": dim_str, "embed_backend": backend, "embed_model": model,
        "n_docs": str(len(parsed)), "built_at": str(now),
    }
    if write_fingerprints:
        meta["fingerprint_version"] = FINGERPRINT_VERSION
    fps = ([(entry["doc"], entry["sha"], entry["size"], now)
            for entry in parsed] if write_fingerprints else [])
    pg = _pg_module()
    pg.ensure_schema(conn, dim=final_dim if has_vec == "1" else None)
    pg.write_index(conn, kb_dir.name, chunks=chunk_rows, df=df, meta=meta,
                   fingerprints=fps, full=True)

    vec_info = (f"，向量 {final_dim} 维" if has_vec == "1"
                else "（未启用向量，仅 BM25）")
    print(f"已建索引（{kb_dir.name}，postgres）：{len(parsed)} 份文档入库 → "
          f"{n_chunks} 块，{len(df)} 个词项{vec_info}")
    _print_failed(failed)
    _print_warnings(warnings)
    return {
        "skipped": False, "docs": len(parsed), "chunks": n_chunks,
        "terms": len(df), "dim": final_dim, "has_vec": has_vec == "1",
        "failed": [[name, reason_] for name, reason_ in failed],
        "warnings": [[name, msg] for name, msg in warnings],
        "db": f"postgres:{kb_dir.name}",
        "incremental": {
            "mode": "full", "reason": reason,
            "added": added, "updated": updated, "deleted": deleted,
            "unchanged": unchanged, "reused_chunks": 0,
            "rebuilt_chunks": n_chunks,
            "embedded_chunks": embedded_chunks, "rewritten": True,
        },
    }


def _pg_incremental_rebuild(conn, kb_dir: Path, existing: dict, docs_by_name: dict,
                            added: list[str], updated: list[str],
                            deleted: list[str], disk: dict[str, str],
                            embed_fn, failed: list[tuple[str, str]],
                            warnings: list[tuple[str, str]] | None = None) -> dict:
    """PG 增量重建：只解析变更文档，df/meta 全量重算后单事务写入。"""
    pg = _pg_module()
    kb = kb_dir.name
    resolved_embed = _resolve_embed() if embed_fn is _UNSET else embed_fn
    old_meta = existing["meta"]
    old_has_vec = existing["has_vec"]
    old_dim = existing["dim"]
    backend = os.environ.get("EMBED_BACKEND", "local").strip().lower()
    model = _embed_model()
    old_fps = existing["fingerprints"] or {}
    unchanged = sum(1 for n in disk if n in old_fps and disk[n] == old_fps[n])
    changed_stats = {"added": added, "updated": updated,
                     "deleted": deleted, "unchanged": unchanged}
    all_docs = sorted(docs_by_name.values(),
                      key=lambda p: str(p.relative_to(kb_dir)))

    parsed: list[dict] = []
    warnings = warnings if warnings is not None else []
    for name in sorted(set(added) | set(updated)):
        p = docs_by_name.get(name)
        if p is None:
            continue
        rows, sha, size, err = _load_document(
            p, kb_dir, expected_sha=disk.get(name), warnings=warnings)
        if err is not None:
            failed.append((name, err))
            continue
        parsed.append({"doc": name, "rows": rows, "sha": sha, "size": size})
    new_chunks = [row for entry in parsed for row in entry["rows"]]
    effective = bool(deleted or updated or parsed)
    if not effective:
        _print_failed(failed)
        _print_warnings(warnings)
        return _noop_result(
            kb_dir, existing, reason="no_effective_changes", skipped=False,
            added=added, updated=updated, deleted=deleted,
            unchanged=unchanged, failed=failed, warnings=warnings)

    embed_new = False
    degrade = False
    if old_has_vec:
        if new_chunks:
            if resolved_embed is None:
                degrade = True
                print("WARNING：向量引擎不可用，本次仅建 BM25 索引（RuntimeError）")
            elif (old_meta.get("embed_backend") != backend
                  or old_meta.get("embed_model") != model):
                return _pg_full_rebuild(
                    conn, kb_dir, all_docs, "embed_config_changed",
                    resolved_embed, changed_stats=changed_stats)
            else:
                embed_new = True
    elif new_chunks and resolved_embed is not None:
        probe_texts = [c[2] for c in new_chunks[:_EMBED_BATCH]]
        try:
            probe_vecs = resolved_embed(probe_texts)
            if not probe_vecs or len(probe_vecs) != len(probe_texts):
                raise ValueError("返回向量维度不一致")
            pdim = len(probe_vecs[0])
            if pdim <= 0 or any(len(v) != pdim for v in probe_vecs):
                raise ValueError("返回向量维度不一致")
        except Exception as e:
            print(f"WARNING：向量引擎不可用，本次仅建 BM25 索引（{type(e).__name__}）")
            degrade = True
        else:
            return _pg_full_rebuild(
                conn, kb_dir, all_docs, "embed_config_changed",
                resolved_embed, changed_stats=changed_stats)

    embedded_chunks = 0
    new_vecs: list[list[float]] | None = None
    if embed_new and new_chunks:
        collected: list[list[float]] = []
        try:
            for i in range(0, len(new_chunks), _EMBED_BATCH):
                batch = new_chunks[i:i + _EMBED_BATCH]
                vecs_batch = resolved_embed([c[2] for c in batch])
                if not vecs_batch or len(vecs_batch) != len(batch):
                    raise ValueError("返回向量维度不一致")
                if any(len(v) != old_dim for v in vecs_batch):
                    raise ValueError("返回向量维度不一致")
                collected.extend(vecs_batch)
            new_vecs = collected
            embedded_chunks = len(collected)
        except Exception as e:
            print(f"WARNING：向量引擎不可用，本次仅建 BM25 索引（{type(e).__name__}）")
            degrade = True
            new_vecs = None
            embedded_chunks = 0
    if degrade:
        new_vecs = None

    remove_docs = sorted(set(updated) | set(deleted))
    stats = pg.chunk_stats(conn, kb, exclude_docs=remove_docs)
    n_chunks = len(stats) + len(new_chunks)
    total_dl = sum(dl for dl, _ in stats) + sum(row[3] for row in new_chunks)
    df: dict[str, int] = {}
    for _dl, terms_dict in stats:
        for term in terms_dict.keys():
            df[term] = df.get(term, 0) + 1
    for row in new_chunks:
        for term in json.loads(row[4]).keys():
            df[term] = df.get(term, 0) + 1
    n_docs = max(0, int(existing["n_docs"]) - len(remove_docs) + len(parsed))
    avgdl = _format_avgdl(total_dl, n_chunks)
    chunk_rows = [(row[0], row[1], row[2], row[3], row[4],
                   None if new_vecs is None else list(new_vecs[i]), row[5])
                  for i, row in enumerate(new_chunks)]
    if n_chunks == 0 or degrade:
        final_has_vec, final_dim_str = "0", "0"
        final_backend, final_model = backend, model
    elif embedded_chunks > 0:
        final_has_vec, final_dim_str = "1", str(old_dim)
        final_backend, final_model = backend, model
    else:
        final_has_vec = old_meta.get("has_vec", "0")
        final_dim_str = old_meta.get("dim", "0")
        final_backend = old_meta.get("embed_backend", backend)
        final_model = old_meta.get("embed_model", model)
    now = int(time.time())
    meta = {
        "n_chunks": str(n_chunks), "avgdl": avgdl, "has_vec": final_has_vec,
        "dim": final_dim_str, "embed_backend": final_backend,
        "embed_model": final_model, "n_docs": str(n_docs),
        "built_at": str(now), "fingerprint_version": FINGERPRINT_VERSION,
    }
    fps = [(entry["doc"], entry["sha"], entry["size"], now) for entry in parsed]
    pg.write_index(conn, kb, chunks=chunk_rows, df=df, meta=meta,
                   fingerprints=fps, full=False, removed_docs=remove_docs,
                   clear_vec=degrade, reset_df=True)

    final_dim = int(final_dim_str) if final_has_vec == "1" else 0
    vec_info = (f"，向量 {final_dim} 维" if final_has_vec == "1"
                else "（未启用向量，仅 BM25）")
    print(f"已建索引（{kb_dir.name}，postgres）：{n_docs} 份文档入库 → "
          f"{n_chunks} 块，{len(df)} 个词项{vec_info}")
    _print_failed(failed)
    _print_warnings(warnings)
    return {
        "skipped": False, "docs": n_docs, "chunks": n_chunks,
        "terms": len(df), "dim": final_dim, "has_vec": final_has_vec == "1",
        "failed": [[name, reason_] for name, reason_ in failed],
        "warnings": [[name, msg] for name, msg in warnings],
        "db": f"postgres:{kb}",
        "incremental": {
            "mode": "incremental", "reason": "changes",
            "added": added, "updated": updated, "deleted": deleted,
            "unchanged": unchanged,
            "reused_chunks": len(stats),
            "rebuilt_chunks": len(new_chunks),
            "embedded_chunks": embedded_chunks, "rewritten": True,
        },
    }


def _build_pg(kb_dir: Path, embed_fn=_UNSET) -> dict:
    """PG 后端的 build()：advisory 锁由 write_index 承担，不再使用 kb.lock。"""
    exts = "/".join(PARSE_EXTS + _LEGACY_EXTS)
    if not kb_dir.is_dir():
        print(f"{kb_dir.name} 下没有可入库的文档（支持：{exts}）")
        return _legacy_skipped_stats(kb_dir)
    pg = _pg_module()
    try:
        conn = pg.connect()
    except Exception as exc:
        raise RuntimeError(f"知识库索引数据库不可用：{exc}") from exc
    try:
        docs = sorted(p for p in kb_dir.rglob("*")
                      if p.is_file()
                      and p.suffix.lower() in PARSE_EXTS + _LEGACY_EXTS)
        dup: set[str] = set()
        seen: set[str] = set()
        for p in docs:
            if p.name in seen:
                dup.add(p.name)
            else:
                seen.add(p.name)
        if dup:
            return _pg_full_rebuild(conn, kb_dir, docs, "duplicate_doc_names",
                                    embed_fn, write_fingerprints=False)
        existing = pg.inspect(conn, kb_dir.name)
        if not docs and not existing["reusable"]:
            print(f"{kb_dir.name} 下没有可入库的文档（支持：{exts}）")
            return _legacy_skipped_stats(kb_dir)
        if existing["reusable"]:
            old = existing["fingerprints"]
            disk: dict[str, str] = {}
            failed: list[tuple[str, str]] = []
            warnings: list[tuple[str, str]] = []
            hash_failed_new: set[str] = set()
            for p in docs:
                try:
                    disk[p.name] = sha256_file(p)
                except OSError as exc:
                    msg = str(exc).replace(str(kb_dir), "") or type(exc).__name__
                    failed.append((p.name, msg))
                    if p.name not in old:
                        hash_failed_new.add(p.name)
            added = sorted(set(disk) - set(old))
            deleted = sorted(set(old) - set(disk))
            updated = sorted(n for n in set(disk) & set(old)
                             if disk[n] != old[n])
            unchanged = sum(1 for n in disk
                            if n in old and disk[n] == old[n])
            if not added and not updated and not deleted:
                if hash_failed_new:
                    _print_failed(failed)
                    return _noop_result(
                        kb_dir, existing, reason="no_effective_changes",
                        skipped=False, added=[], updated=[], deleted=[],
                        unchanged=unchanged, failed=failed)
                if not docs and not old:
                    return _noop_result(
                        kb_dir, existing, reason="no_docs", skipped=True,
                        unchanged=0)
                return _noop_result(
                    kb_dir, existing, reason="unchanged", skipped=False,
                    unchanged=unchanged)
            docs_by_name = {p.name: p for p in docs}
            return _pg_incremental_rebuild(
                conn, kb_dir, existing, docs_by_name, added, updated, deleted,
                disk, embed_fn, failed, warnings=warnings)
        reason = existing["reason"] or "index_corrupt"
        return _pg_full_rebuild(conn, kb_dir, docs, reason, embed_fn,
                                write_fingerprints=True)
    finally:
        conn.close()


def build(kb_dir: Path, embed_fn=_UNSET) -> dict:
    """扫描 kb_dir 全部支持格式的文档，建 BM25 +（可选）向量索引（v0.85 增量）。"""
    kb_dir = Path(kb_dir)
    exts = "/".join(PARSE_EXTS + _LEGACY_EXTS)
    if not kb_dir.is_dir():
        print(f"{kb_dir.name} 下没有可入库的文档（支持：{exts}）")
        return _legacy_skipped_stats(kb_dir)
    if _index_backend() == "postgres":
        return _build_pg(kb_dir, embed_fn)
    try:
        lock_handle = _acquire_file_lock(kb_dir / "kb.lock")
    except BuildBusyError:
        raise
    except OSError as exc:
        raise RuntimeError(
            f"知识库锁不可用（文件系统可能不支持文件锁）：{exc}") from exc
    try:
        docs = sorted(p for p in kb_dir.rglob("*")
                      if p.is_file()
                      and p.suffix.lower() in PARSE_EXTS + _LEGACY_EXTS)
        dup: set[str] = set()
        seen: set[str] = set()
        for p in docs:
            if p.name in seen:
                dup.add(p.name)
            else:
                seen.add(p.name)
        db_path = kb_dir / "kb.db"
        if not docs and not db_path.exists():
            print(f"{kb_dir.name} 下没有可入库的文档（支持：{exts}）")
            return _legacy_skipped_stats(kb_dir)
        if dup:
            return _full_rebuild(kb_dir, docs, "duplicate_doc_names",
                                 embed_fn, write_fingerprints=False)
        existing = _inspect_existing_index(db_path)
        if existing["reusable"]:
            old = existing["fingerprints"]
            disk: dict[str, str] = {}
            failed: list[tuple[str, str]] = []
            hash_failed_new: set[str] = set()
            for p in docs:
                try:
                    disk[p.name] = sha256_file(p)
                except OSError as exc:
                    msg = str(exc).replace(str(kb_dir), "") or type(exc).__name__
                    failed.append((p.name, msg))
                    if p.name not in old:
                        hash_failed_new.add(p.name)
            added = sorted(set(disk) - set(old))
            deleted = sorted(set(old) - set(disk))
            updated = sorted(n for n in set(disk) & set(old)
                             if disk[n] != old[n])
            unchanged = sum(1 for n in disk if n in old and disk[n] == old[n])
            if not added and not updated and not deleted:
                if hash_failed_new:
                    _print_failed(failed)
                    return _noop_result(
                        kb_dir, existing, reason="no_effective_changes",
                        skipped=False, added=[], updated=[], deleted=[],
                        unchanged=unchanged, failed=failed)
                if not docs and not old:
                    return _noop_result(
                        kb_dir, existing, reason="no_docs", skipped=True,
                        unchanged=0)
                return _noop_result(
                    kb_dir, existing, reason="unchanged", skipped=False,
                    unchanged=unchanged)
            docs_by_name = {p.name: p for p in docs}
            return _incremental_rebuild(
                kb_dir, existing, docs_by_name, added, updated, deleted,
                disk, embed_fn, failed)
        reason = existing["reason"] or "index_corrupt"
        return _full_rebuild(kb_dir, docs, reason, embed_fn,
                             write_fingerprints=True)
    finally:
        lock_handle.release()


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="构建知识库索引")
    parser.add_argument("kb_dir", nargs="?", type=Path,
                        help="知识库目录（兼容旧用法）")
    parser.add_argument("--kb-home", type=Path,
                        help="待构建的知识库目录，默认读取 KB_HOME")
    args = parser.parse_args(argv)
    target = args.kb_dir or args.kb_home
    if target is None:
        env_home = os.environ.get("KB_HOME", "").strip()
        if env_home:
            target = Path(env_home)
    if target is None:
        print(__doc__)
        return 1
    try:
        build(Path(target).expanduser())
    except BuildBusyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except RuntimeError as exc:
        if "知识库锁不可用" in str(exc):
            print(str(exc), file=sys.stderr)
            return 1
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
