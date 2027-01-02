"""知识库管理：索引读取、分块明细与检索预览（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import time
from pathlib import Path

import numpy as np

from server import (kb_doc_acl, kb_embed, kb_index_pg, kb_rerank,
                    kb_rerank_client, kb_search_audit)
from server.kb_admin.common import (
    KbAdminError, _RRF_K, _SEARCH_TOPN, _SNIPPET_MAX, _UNSET, _library_dir)
from server.kb_admin.scope import (
    _ACTOR_DENIED, _access_report, _actor_recall_denied)
from server.kb_admin.store import _doc_list, _index_backend, _pg_connect
from tools import build_kb

logger = logging.getLogger("server.kb_admin")

_VEC_WARNED: set[str] = set()


def _open_index_via_pkg(db_path: Path) -> sqlite3.Connection:
    """经包属性取 ``_open_index``，保持 ``monkeypatch.setattr(kb_admin, ...)`` 生效。"""
    from server import kb_admin as _pkg

    return _pkg._open_index(db_path)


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
        conn = _open_index_via_pkg(db_path)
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
        conn = _open_index_via_pkg(db_path)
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
        conn = _open_index_via_pkg(db_path)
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
