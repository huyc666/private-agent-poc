"""core-knowledge 平台包工具：search_common_knowledge。

检索公司通用知识库（kb/common），BM25 + 向量双通道混合排序（RRF 融合），
返回带来源标注的相关条文。索引由 tools/build_kb.py 生成；知识更新后重跑
建索引即可（数据在包外，不碰签名）。

混合检索：BM25（中文 bigram，k1=1.5/b=0.75）与语义向量（EMBED_BACKEND：
local=fastembed 进程内离线推理 / openai=外部 OpenAI 兼容 /v1/embeddings）
双通道各取 top20，RRF(k=60) 融合；单通道无结果自动退化另一通道；向量
通道不可用时退化为纯 BM25。

本文件是「知识库检索工具模板」：复制到其他领域包时只需改三处——
工具名、KB_DIR 环境变量名/默认目录、docstring 中的库说明。
包工具必须完全自包含：不 import server 任何模块（见 PACK_GUIDE.md）。
"""
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import urllib.error
import urllib.request

import kb_rerank
import kb_embed
import kb_doc_acl

# 数据目录：环境变量优先，默认 <项目根>/kb/common（本文件位于 packs/<包>/tools/ 下）
_KB_DIR = Path(os.environ.get(
    "KB_COMMON_DIR",
    str(Path(__file__).resolve().parents[3] / "kb" / "common")))
_KB_NAME = "common"  # 库名（pack.yaml knowledge_bases 声明一致；出处逻辑路径用）
_TOP_K = 3
_SNIPPET_MAX = 400
_TOPN = 20        # 每通道参与 RRF 融合的条数
_RRF_K = 60       # RRF 平滑常数

_CJK = re.compile(r"[一-鿿]")
_WORD = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    """与 tools/build_kb.py 相同的分词器（中文 bigram + 英文/数字单词）。"""
    text = text.lower()
    terms = list(_WORD.findall(text))
    buf: list[str] = []

    def flush():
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


# ---- 向量引擎（与 tools/build_kb.py 同一套 EMBED_* 配置；进程内缓存）----

_ENGINE = None
_ENGINE_ERROR = None
_WARNED = False


def _embed_model() -> str:
    return os.environ.get("EMBED_MODEL", "BAAI/bge-small-zh-v1.5")


def _get_engine():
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


def _embed_openai(texts: list[str]) -> list[list[float]]:
    import urllib.request
    base = os.environ.get("EMBED_API_BASE", "").rstrip("/")
    if not base:
        raise ValueError("EMBED_BACKEND=openai 需配置 EMBED_API_BASE")
    key = os.environ.get("EMBED_API_KEY", "")
    out: list[list[float]] = []
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    for i in range(0, len(texts), 32):
        req = urllib.request.Request(
            base + "/embeddings",
            data=json.dumps({"model": _embed_model(),
                             "input": texts[i:i + 32]}).encode("utf-8"),
            headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out.extend(item["embedding"] for item in data["data"])
    return out


def _embed_texts(texts: list[str]) -> list[list[float]] | None:
    """按 EMBED_BACKEND 向量化；任何失败返回 None（调用方退化为 BM25）。"""
    global _WARNED
    backend = os.environ.get("EMBED_BACKEND", "local").strip().lower()
    try:
        if backend == "openai":
            return _embed_openai(texts)
        return [v.tolist() if hasattr(v, "tolist") else list(v)
                for v in _get_engine().embed(list(texts), batch_size=32)]
    except Exception as e:
        if not _WARNED:
            print("WARNING：向量通道不可用，检索退化为 BM25"
                  f"（{kb_embed.describe_error(e)}）",
                  file=sys.stderr)
            _WARNED = True
        return None

# ---- 精排薄客户端（v0.87，PLAN P18.3）------------------------------------
# 服务地址/超时/候选数/校验/排序/错误码全部来自共享纯函数 kb_rerank；
# 本文件只负责 HTTP 与「失败即原序」的退化决策（不 partial order）。

_KNOWN_ERRORS = ("service_unavailable", "timeout", "model_unavailable",
                 "inference_error", "invalid_response", "invalid_score")
_RERANK_MAX_BODY = 1024 * 1024
_RERANK_WARNED = set()


def _rerank_warn(code) -> None:
    """每进程每错误码最多一条 WARNING（spec §3.5）；只含错误码，不含地址与堆栈。"""
    if not code or code in _RERANK_WARNED:
        return
    _RERANK_WARNED.add(code)
    print("WARNING：精排不可用，已退化为 RRF 顺序（错误码 %s）" % code,
          file=sys.stderr)


def _rerank_known(data):
    """从响应体提取已知错误码；loading 归 probe_failed（spec §3.5）。"""
    if isinstance(data, dict):
        err = data.get("error")
        if err == "loading":
            return "probe_failed"
        if isinstance(err, str) and err in _KNOWN_ERRORS:
            return err
    return None


def _rerank_exc_code(exc) -> str:
    """连接类异常归类：超时 → timeout，其余 → service_unavailable。"""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, TimeoutError):
            return "timeout"
    return "service_unavailable"


def _rerank_error_body(exc, default_code: str, deadline: float) -> str:
    """HTTPError 响应体里命中已知码即采用，否则用 default_code；读完复查共享 deadline（超时优先）。"""
    try:
        raw = exc.read(_RERANK_MAX_BODY + 1)
        if time.monotonic() >= deadline:
            return "timeout"
        if len(raw) > _RERANK_MAX_BODY:
            return default_code
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        if time.monotonic() >= deadline:
            return "timeout"
        return default_code
    return _rerank_known(data) or default_code


def _rerank_transport(query: str, documents: list):
    """直连 loopback 模型服务：先探活再推理，共享 deadline，不重试（spec §3.5/§3.6）。"""
    base = kb_rerank.base_url().rstrip("/")
    deadline = time.monotonic() + kb_rerank.timeout()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, "timeout"
    probe_timeout = min(kb_rerank.probe_timeout(), remaining)

    try:
        with urllib.request.urlopen(base + "/health", timeout=probe_timeout) as resp:
            raw = resp.read(_RERANK_MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        return None, _rerank_error_body(exc, "probe_failed", deadline)
    except Exception as exc:
        if time.monotonic() >= deadline:
            return None, "timeout"
        return None, _rerank_exc_code(exc)
    if len(raw) > _RERANK_MAX_BODY:
        return None, "probe_failed"
    try:
        health = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "probe_failed"
    if (not isinstance(health, dict) or health.get("enabled") is not True
            or health.get("ready") is not True):
        return None, _rerank_known(health) or "probe_failed"
    if time.monotonic() >= deadline:
        return None, "timeout"
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None, "timeout"

    body = json.dumps({"query": query, "documents": documents},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/rerank", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=remaining) as resp:
            raw = resp.read(_RERANK_MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        return None, _rerank_error_body(exc, "invalid_response", deadline)
    except Exception as exc:
        if time.monotonic() >= deadline:
            return None, "timeout"
        return None, _rerank_exc_code(exc)
    if len(raw) > _RERANK_MAX_BODY:
        return None, "invalid_response"
    if time.monotonic() >= deadline:
        return None, "timeout"
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "invalid_response"
    if not isinstance(payload, dict):
        return None, "invalid_response"
    known = _rerank_known(payload)
    if known:
        return None, known
    scores = payload.get("scores")
    if not isinstance(scores, list):
        return None, "invalid_response"
    return scores, None


def _rerank_hits(query: str, hits: list) -> list:
    """对 RRF 结果精排；未启用、单候选或任何失败一律返回原序并告警（每码一次）。"""
    if not kb_rerank.enabled() or len(hits) <= 1:
        return hits
    entries = [{"doc": doc, "heading": heading, "content": content,
                "anchor": anchor, "rank": index}
               for index, (doc, heading, content, anchor) in enumerate(hits, 1)]
    ordered, _ok, err = kb_rerank.rerank(
        query, entries, lambda entry: entry["content"],
        _rerank_transport, top_k=_TOP_K)
    if err:
        _rerank_warn(err)
    return [(entry["doc"], entry["heading"], entry["content"], entry["anchor"])
            for entry in ordered]


def _index_backend() -> str:
    """索引后端（P18.4）：KB_INDEX_BACKEND 空则跟随 STATE_BACKEND，默认 sqlite。"""
    raw = (os.environ.get("KB_INDEX_BACKEND", "").strip().lower()
           or os.environ.get("STATE_BACKEND", "").strip().lower() or "sqlite")
    return "postgres" if raw in ("postgres", "postgresql") else "sqlite"


def _acl_pool() -> int:
    """文档级可见范围启用时，先扩大原始候选池再过滤，避免受限文档
    占满 topN 后把可见文档挤掉（P19.6）。"""
    try:
        rules, error = kb_doc_acl.read_rules(_KB_DIR)
    except Exception:  # noqa: BLE001 - 规则读取异常按未启用处理
        return _TOPN
    return max(_TOPN, 200) if (error or rules) else _TOPN


def _acl_allowed(doc: str) -> bool:
    try:
        username, role, department = kb_doc_acl.current_identity()
        return kb_doc_acl.is_doc_allowed(_KB_DIR, doc, username, role, department)
    except Exception:  # noqa: BLE001 - 判定异常时 fail-closed
        return False


def _channels_sqlite(db: Path, terms: list[str], query: str, topn: int = _TOPN):
    """SQLite 索引的 BM25 / 向量双通道候选（原检索逻辑，行为保持不变）。"""
    conn = sqlite3.connect(str(db))
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
        has_vec = meta.get("has_vec") == "1"

        # ---- BM25 通道（k1=1.5, b=0.75）----
        bm25_top: list[tuple[float, int, str, str, str, str | None]] = []
        if terms:
            n_chunks = int(meta["n_chunks"])
            avgdl = float(meta["avgdl"])
            df = dict(conn.execute(
                f"SELECT term, n FROM df WHERE term IN ({','.join('?' * len(terms))})",
                terms))
            if df:
                rows = conn.execute(
                    f"SELECT rowid, doc, heading, content, dl, terms, anchor FROM chunks"
                    f" WHERE EXISTS (SELECT 1 FROM json_each(chunks.terms)"
                    f" WHERE json_each.key IN ({','.join('?' * len(terms))}))",
                    terms).fetchall()
                k1, b = 1.5, 0.75
                for rowid, doc, heading, content, dl, terms_json, anchor in rows:
                    tf = json.loads(terms_json)
                    score = 0.0
                    for t in terms:
                        if t not in tf or t not in df:
                            continue
                        idf = math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
                        score += idf * tf[t] * (k1 + 1) / (
                            tf[t] + k1 * (1 - b + b * dl / avgdl))
                    if score > 0:
                        bm25_top.append((score, rowid, doc, heading, content, anchor))
        bm25_top.sort(key=lambda x: -x[0])
        bm25_top = bm25_top[:topn]

        # ---- 向量通道（点积暴力检索）----
        vec_top: list[tuple[float, int, str, str, str, str | None]] = []
        if has_vec:
            qv = _embed_texts([query])
            if qv:
                vrows = conn.execute(
                    "SELECT rowid, doc, heading, content, vec, anchor FROM chunks"
                    " WHERE vec IS NOT NULL").fetchall()
                if vrows:
                    mat = np.frombuffer(b"".join(r[4] for r in vrows),
                                        dtype="<f4").reshape(len(vrows), -1)
                    q = np.asarray(qv[0], dtype="<f4")
                    if mat.shape[1] == len(q):
                        dots = mat @ q
                        order = np.argsort(-dots, kind="stable")[:topn]
                        vec_top = [(float(dots[i]), vrows[i][0], vrows[i][1],
                                    vrows[i][2], vrows[i][3], vrows[i][5])
                                   for i in order]
    finally:
        conn.close()
    return bm25_top, vec_top


def _channels_pg(query: str, terms: list[str], topn: int = _TOPN):
    """PG 索引（JSONB GIN + pgvector HNSW）双通道候选，打分口径与 SQLite 一致。"""
    import kb_index_pg

    bm25_top: list[tuple[float, int, str, str, str, str | None]] = []
    vec_top: list[tuple[float, int, str, str, str, str | None]] = []
    conn = kb_index_pg.connect()
    try:
        kb = _KB_NAME
        meta = kb_index_pg.read_meta(conn, kb)
        n_chunks = int(meta.get("n_chunks") or 0)
        avgdl = float(meta.get("avgdl") or 0) or 1.0
        df = kb_index_pg.read_df(conn, kb, terms)
        if df:
            if meta.get("index_format") == kb_index_pg.INDEX_FORMAT:
                idf = {t: math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
                       for t in terms if t in df}
                for row in kb_index_pg.bm25_scores(conn, kb, terms, idf, topn):
                    bm25_top.append((float(row["score"]), row["id"], row["doc"],
                                     row["heading"] or "", row["content"],
                                     row["anchor"]))
            else:
                k1, b = 1.5, 0.75
                for row in kb_index_pg.bm25_candidates(conn, kb, terms):
                    tf = row["terms"]
                    score = 0.0
                    for t in terms:
                        if t not in tf or t not in df:
                            continue
                        idf = math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
                        score += idf * tf[t] * (k1 + 1) / (
                            tf[t] + k1 * (1 - b + b * row["dl"] / avgdl))
                    if score > 0:
                        bm25_top.append((score, row["id"], row["doc"],
                                         row["heading"] or "", row["content"],
                                         row["anchor"]))
        bm25_top.sort(key=lambda x: -x[0])
        bm25_top = bm25_top[:topn]

        if meta.get("has_vec") == "1":
            qv = _embed_texts([query])
            if qv:
                for row in kb_index_pg.vector_candidates(conn, kb, qv[0], topn):
                    vec_top.append((-float(row["distance"]), row["id"], row["doc"],
                                    row["heading"] or "", row["content"],
                                    row["anchor"]))
    finally:
        conn.close()
    return bm25_top, vec_top


def search_common_knowledge(query: str) -> str:
    """检索公司通用制度知识库（信息安全、行政流程等全员适用的规定）。
    query 为自然语言问题或关键词，例如「长期离岗设备怎么处理」。
    返回带来源标注（文档名/章节）的相关条文，未检索到时会明确说明。"""
    backend = _index_backend()
    db = _KB_DIR / "kb.db"
    if backend == "sqlite" and not db.is_file():
        return (f"通用知识库索引不存在：{db}。"
                "请先用 tools/build_kb.py 建立索引（python tools/build_kb.py kb/common）")
    terms = list(dict.fromkeys(_tokenize(query)))
    if not terms:
        return "查询词无法分词，请换用更具体的表述"

    acl_pool = _acl_pool()
    if backend == "postgres":
        try:
            bm25_top, vec_top = _channels_pg(query, terms, acl_pool)
        except Exception as exc:  # noqa: BLE001 - PG 不可用即 fail-fast，不回退 SQLite
            return (f"知识库索引数据库不可用（{type(exc).__name__}），"
                    "请检查 PG 部署与 KB_INDEX_* 配置")
    else:
        bm25_top, vec_top = _channels_sqlite(db, terms, query, acl_pool)

    if acl_pool > _TOPN:
        bm25_top = [r for r in bm25_top if _acl_allowed(r[2])][:_TOPN]
        vec_top = [r for r in vec_top if _acl_allowed(r[2])][:_TOPN]

    # ---- RRF 融合（k=60）：单通道空 → 退化另一通道 ----
    def _rrf(channels):
        fused: dict[int, tuple[float, str, str, str, str | None]] = {}
        for ch in channels:
            for rank, entry in enumerate(ch, 1):
                _, rowid, doc, heading, content, anchor = entry
                s = fused[rowid][0] if rowid in fused else 0.0
                fused[rowid] = (s + 1.0 / (_RRF_K + rank), doc, heading, content, anchor)
        ordered = sorted(fused.values(), key=lambda x: -x[0])
        return [(doc, heading, content, anchor)
                for _, doc, heading, content, anchor in ordered]

    if bm25_top and vec_top:
        hits = _rrf([bm25_top, vec_top])
    elif bm25_top:
        hits = [(d, h, c, a) for _, _, d, h, c, a in bm25_top]
    elif vec_top:
        hits = [(d, h, c, a) for _, _, d, h, c, a in vec_top]
    else:
        return "知识库中未找到相关规定，可换用更口语化的关键词重试"

    hits = _rerank_hits(query, hits)

    # ---- 输出：人读条文（来源行在前，格式与 v0.17.0 一致）
    #      + 尾部机器可读出处块（v0.17.25：服务端解析后直推前端出处卡片，
    #      数据不经模型转写；人读文本不含该块，SSE 侧会剥离）----
    human_parts: list[str] = []
    cites: list[dict] = []
    for doc, heading, content, anchor_json in hits[:_TOP_K]:
        snippet = content if len(content) <= _SNIPPET_MAX else content[:_SNIPPET_MAX] + "……"
        item = {"kb": _KB_NAME, "doc": doc, "heading": heading,
                "label": f"{doc} · {heading}"}
        suffix = ""
        if anchor_json:
            try:
                a = json.loads(anchor_json)
            except Exception:
                a = None
            if isinstance(a, dict) and a.get("kind"):
                item["kind"] = a["kind"]
                item["a"] = a.get("a")
                if a.get("b") is not None:
                    item["b"] = a.get("b")
                if a.get("sheet"):
                    item["sheet"] = a["sheet"]
            else:
                suffix = "（无锚点）"
        else:
            suffix = "（无锚点）"
        human_parts.append(f"【来源：{doc} · {heading}】{suffix}\n{snippet}")
        cites.append(item)
    block = "<kb-citations>" + json.dumps(cites, ensure_ascii=False) + "</kb-citations>"
    return "\n\n".join(human_parts) + "\n\n" + block
