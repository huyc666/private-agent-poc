#!/usr/bin/env python
"""知识库索引容量基线探针（PLAN P18.4 / AC8）。

按文档量阶梯合成语料，分别用 SQLite 与 PostgreSQL(pgvector) 两种后端建索引，
测量「全量建索引耗时 / 查询 p50·p95 延迟 / 索引体积」，输出 report.json 与
report.md（曲线表 + 建议上限），落 docs/reviews/。

用法：
    python tools/kb_capacity_probe.py --docs 100,500
    python tools/kb_capacity_probe.py --docs 100 --backends sqlite --queries 10

口径说明：
- 合成语料走与生产同一套分块/分词（tools/build_kb.py），两条后端共用同一份
  chunk 数据，差异只来自索引与检索实现；
- 向量通道用 sha256 播种的确定性伪随机向量替代真实 embedding，探针不依赖
  外部模型服务，只测索引与检索本身的开销；
- 查询延迟走生产检索路径 server.kb_admin.search_preview（含 RRF 融合），
  精排未配置时自动跳过。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import kb_index_pg  # noqa: E402
from tools import build_kb  # noqa: E402

_VOCAB = ("采购", "合同", "审批", "预算", "接待", "费用", "报销", "供应商",
          "风险", "合规", "流程", "岗位", "培训", "档案", "资产")
_PG_TABLES = ("kb_chunks", "kb_df", "kb_meta", "kb_doc_fingerprints", "kb_postings")
_PROBE_KB = "probe"


def _normalize_backend(name: str) -> str:
    """后端别名归一：pg / postgres / postgresql 统一为 postgres，其余原样返回。"""
    value = (name or "").strip().lower()
    return "postgres" if value in ("pg", "postgres", "postgresql") else value


def _fake_embed(dim: int):
    """确定性伪随机向量（sha256 播种），替代真实 embedding 以隔离模型开销。"""
    def embed(texts):
        out = []
        for text in texts:
            seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)
            vec = np.random.default_rng(seed).standard_normal(dim)
            norm = float(np.linalg.norm(vec)) or 1.0
            out.append((vec / norm).astype("<f4").tolist())
        return out
    return embed


def _synth_docs(root: Path, docs: int, chunks_per_doc: int,
                seed: int = 7) -> Path:
    """合成 docs 篇制度类 Markdown，每篇约 chunks_per_doc 个二级标题块。"""
    kb_dir = root / _PROBE_KB
    kb_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    for i in range(docs):
        lines = [f"# 制度文档 {i:05d}"]
        for j in range(chunks_per_doc):
            word = rng.choice(_VOCAB)
            lines.append(f"## 第{j + 1}节 {word}管理")
            body: list[str] = []
            k = 0
            while sum(len(x) for x in body) < 400:
                k += 1
                body.append(f"第{i + 1:05d}号制度第{k}条 关于{word}的{word}要求：各部门应在{word}事项发生时"
                            f"按流程登记，由责任人复核并留存记录，确保{word}过程可追溯、"
                            f"可审计，并与年度{word}计划保持一致。")
            lines.extend(body)
        (kb_dir / f"doc_{i:05d}.md").write_text("\n".join(lines), encoding="utf-8")
    return kb_dir


def _index_sqlite(kb_dir: Path, embed_fn) -> dict:
    started = time.perf_counter()
    result = build_kb.build(kb_dir, embed_fn=embed_fn)
    elapsed = time.perf_counter() - started
    db = kb_dir / "kb.db"
    return {"seconds": elapsed, "bytes": db.stat().st_size if db.is_file() else 0,
            "chunks": int(result.get("chunks") or 0),
            "docs": int(result.get("docs") or 0),
            "dim": int(result.get("dim") or 0)}


def _index_postgres(kb_dir: Path, embed_fn, dim: int, conn) -> dict:
    started = time.perf_counter()
    parsed: list[dict] = []
    for path in sorted(kb_dir.glob("*.md")):
        rows, sha, size, err = build_kb._load_document(path, kb_dir)
        if err is not None:
            print(f"WARNING：{path.name} 解析失败：{err}")
            continue
        parsed.append({"doc": path.name, "rows": rows, "sha": sha, "size": size})
    flat = [row for entry in parsed for row in entry["rows"]]
    vecs = embed_fn([row[2] for row in flat]) if flat else []
    chunks = [(row[0], row[1], row[2], row[3], row[4],
               None if not vecs else vecs[i], row[5])
              for i, row in enumerate(flat)]
    df = build_kb._df_from_chunk_rows(flat)
    n_chunks = len(flat)
    has_vec = "1" if (vecs and n_chunks) else "0"
    meta = {
        "n_chunks": str(n_chunks),
        "avgdl": build_kb._format_avgdl(sum(row[3] for row in flat), n_chunks),
        "has_vec": has_vec,
        "dim": str(dim if has_vec == "1" else 0),
        "embed_backend": "probe",
        "embed_model": "sha256-pseudo",
        "n_docs": str(len(parsed)),
        "built_at": str(int(time.time())),
        "fingerprint_version": build_kb.FINGERPRINT_VERSION,
    }
    fingerprints = [(entry["doc"], entry["sha"], entry["size"], int(time.time()))
                    for entry in parsed]
    kb_index_pg.ensure_schema(conn, dim=dim)
    kb_index_pg.write_index(conn, _PROBE_KB, chunks=chunks, df=df, meta=meta,
                            fingerprints=fingerprints, full=True)
    total = 0
    with conn.cursor() as cur:
        for table in _PG_TABLES:
            cur.execute(f"SELECT pg_total_relation_size('{table}')")
            total += int(cur.fetchone()[0] or 0)
    conn.commit()
    return {"seconds": time.perf_counter() - started, "bytes": total,
            "chunks": n_chunks, "docs": len(parsed), "dim": int(meta["dim"])}


def _measure_queries(kb_root: Path, embed_fn, queries: int, *, top_k: int = 5,
                     seed: int = 11) -> dict:
    """走生产检索路径（kb_admin.search_preview）测查询延迟。"""
    from server import config, kb_admin
    rng = random.Random(seed)
    samples: list[float] = []
    error = None
    old_home = config.KB_HOME
    config.KB_HOME = kb_root
    try:
        for _ in range(max(1, queries)):
            query = "".join(rng.sample(_VOCAB, 2)) + "管理要求"
            started = time.perf_counter()
            kb_admin.search_preview(_PROBE_KB, query, top_k=top_k, embed_fn=embed_fn)
            samples.append((time.perf_counter() - started) * 1000.0)
    except Exception as exc:  # noqa: BLE001 - 探针记录错误而不是中断
        error = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        config.KB_HOME = old_home
    if not samples:
        return {"p50_ms": None, "p95_ms": None, "mean_ms": None, "error": error}
    ordered = sorted(samples)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "p50_ms": round(statistics.median(ordered), 1),
        "p95_ms": round(ordered[idx], 1),
        "mean_ms": round(statistics.fmean(ordered), 1),
        "error": error,
    }


def _summarise(samples: list[float]) -> dict:
    ordered = sorted(samples)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {"p50_ms": round(statistics.median(ordered), 2),
            "p95_ms": round(ordered[idx], 2)}


def _recall_at_k(got, expected, k: int | None = None) -> float:
    """Recall@k：命中真值数 / 真值数（未给 k 时按真值集合全量计）。"""
    truth = set(expected)
    if k is not None:
        truth = set(list(truth)[:k])
    if not truth:
        return 1.0
    return len(set(got) & truth) / len(truth)


def _bench_pg_methods(kb: str, dim: int, conn, queries: int, *,
                      top_k: int = 20, seed: int = 13,
                      ef_values=(40, 100, 200)) -> dict:
    """基准对照：HNSW vs numpy 暴力（含 Recall@k）、原生 tsvector vs SQL/应用 BM25。"""
    rng = random.Random(seed)
    qtexts = ["".join(rng.sample(_VOCAB, 2)) + "管理要求"
              for _ in range(max(1, queries))]
    qvecs = _fake_embed(dim)(qtexts)
    hnsw: list[float] = []
    brute: list[float] = []
    native: list[float] = []
    applied: list[float] = []
    sql_bm25: list[float] = []
    meta = kb_index_pg.read_meta(conn, kb)
    n_chunks = int(meta.get("n_chunks") or 0)
    avgdl = float(meta.get("avgdl") or 0) or 1.0
    for qv, qtext in zip(qvecs, qtexts):
        started = time.perf_counter()
        kb_index_pg.vector_candidates(conn, kb, qv, top_k)
        hnsw.append((time.perf_counter() - started) * 1000.0)
        terms = build_kb.tokenize(qtext)
        started = time.perf_counter()
        kb_index_pg.native_tsquery_candidates(conn, kb, terms, top_k)
        native.append((time.perf_counter() - started) * 1000.0)
        started = time.perf_counter()
        df = kb_index_pg.read_df(conn, kb, terms)
        idf = {t: math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
               for t in terms if t in df}
        kb_index_pg.bm25_scores(conn, kb, terms, idf, top_k)
        sql_bm25.append((time.perf_counter() - started) * 1000.0)
        started = time.perf_counter()
        rows = kb_index_pg.bm25_candidates(conn, kb, terms)
        df = kb_index_pg.read_df(conn, kb, terms)
        k1, b = 1.5, 0.75
        scored: list[float] = []
        for row in rows:
            tf = row["terms"]
            dl = row["dl"] or 0
            score = 0.0
            for term, freq in tf.items():
                if term not in df:
                    continue
                idf = math.log((n_chunks - df[term] + 0.5) / (df[term] + 0.5) + 1.0)
                score += idf * freq * (k1 + 1) / (freq + k1 * (1 - b + b * dl / avgdl))
            if score > 0:
                scored.append(score)
        scored.sort(reverse=True)
        applied.append((time.perf_counter() - started) * 1000.0)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, vec::text FROM kb_chunks WHERE kb = %s AND vec IS NOT NULL",
            (kb,))
        vec_rows = cur.fetchall()
    ids = [int(r[0]) for r in vec_rows]
    mat = np.asarray([kb_index_pg.parse_vec_text(r[1]) for r in vec_rows], dtype="<f4")
    truth: list[set[int]] = []
    for qv in qvecs:
        q = np.asarray(qv, dtype="<f4")
        started = time.perf_counter()
        dots = mat @ q
        order = np.argsort(-dots, kind="stable")[:top_k]
        brute.append((time.perf_counter() - started) * 1000.0)
        truth.append({ids[i] for i in order})
    hnsw_recall: list[dict] = []
    default_ef = kb_index_pg.hnsw_ef_search()
    try:
        for ef in ef_values:
            kb_index_pg.set_hnsw_ef_search(conn, int(ef))
            samples: list[float] = []
            recalls: list[float] = []
            for qv, expected in zip(qvecs, truth):
                started = time.perf_counter()
                rows = kb_index_pg.vector_candidates(conn, kb, qv, top_k)
                samples.append((time.perf_counter() - started) * 1000.0)
                got = {int(r["id"]) for r in rows}
                recalls.append(_recall_at_k(got, expected))
            item = {"ef_search": int(ef)}
            item.update(_summarise(samples))
            item["recall_at_20"] = round(statistics.fmean(recalls), 4)
            hnsw_recall.append(item)
    finally:
        try:
            kb_index_pg.set_hnsw_ef_search(conn, default_ef)
        except Exception:  # noqa: BLE001 - 恢复失败不影响基准结果
            pass
    return {"kb": kb, "queries": len(qtexts), "rows": int(mat.shape[0]),
            "top_k": top_k, "hnsw": _summarise(hnsw),
            "numpy_bruteforce": _summarise(brute),
            "native_tsvector": _summarise(native),
            "app_bm25": _summarise(applied),
            "sql_bm25": _summarise(sql_bm25),
            "hnsw_recall": hnsw_recall}


def probe(docs: int, *, backend: str = "sqlite", chunks_per_doc: int = 30,
          queries: int = 20, dim: int | None = None, url: str | None = None,
          seed: int = 7, ef_values=None) -> dict:
    """跑一档文档量的容量测量，返回该档指标（失败时带 error 键）。"""
    backend = _normalize_backend(backend)
    dim = kb_index_pg.vector_dim() if dim is None else int(dim)
    embed_fn = _fake_embed(dim)
    root = Path(tempfile.mkdtemp(prefix=f"kbprobe-{backend}-{docs}-"))
    env_backup = os.environ.get("KB_INDEX_BACKEND")
    url_backup = os.environ.get("KB_INDEX_DATABASE_URL")
    os.environ["KB_INDEX_BACKEND"] = backend
    if url:
        os.environ["KB_INDEX_DATABASE_URL"] = url
    conn = None
    try:
        kb_dir = _synth_docs(root, docs, chunks_per_doc, seed)
        if backend == "sqlite":
            index = _index_sqlite(kb_dir, embed_fn)
        else:
            conn = kb_index_pg.connect(url)
            index = _index_postgres(kb_dir, embed_fn, dim, conn)
        latency = _measure_queries(root, embed_fn, queries)
        bench = None
        if backend != "sqlite" and conn is not None:
            bench = _bench_pg_methods(
                _PROBE_KB, dim, conn, queries, seed=seed,
                ef_values=ef_values or (40, 100, 200))
        payload = {
            "backend": backend, "docs": docs,
            "chunks_per_doc": chunks_per_doc, "chunks": index["chunks"],
            "index_seconds": round(index["seconds"], 2),
            "index_bytes": index["bytes"], "vector_dim": index["dim"],
            "queries": queries, "query": latency,
        }
        if bench is not None:
            payload["bench"] = bench
        return payload
    finally:
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    for table in _PG_TABLES:
                        cur.execute(f"DELETE FROM {table} WHERE kb = %s", (_PROBE_KB,))
                conn.commit()
            except Exception:  # noqa: BLE001 - 清理失败不影响测量结论
                pass
            conn.close()
        if env_backup is None:
            os.environ.pop("KB_INDEX_BACKEND", None)
        else:
            os.environ["KB_INDEX_BACKEND"] = env_backup
        if url_backup is None:
            os.environ.pop("KB_INDEX_DATABASE_URL", None)
        else:
            os.environ["KB_INDEX_DATABASE_URL"] = url_backup
        shutil.rmtree(root, ignore_errors=True)


def _fmt_bytes(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}GB"


def _suggest(results: list[dict]) -> dict:
    """建议上限：取「查询 p95 ≤ 300ms 且 建索引 ≤ 600s」的最大达标档；无达标档为 None。"""
    out: dict[str, int | None] = {}
    for backend in sorted({r.get("backend", "") for r in results}):
        rows = sorted((r for r in results
                       if r.get("backend") == backend and "error" not in r),
                      key=lambda r: r["docs"])
        if not rows:
            out[backend] = None
            continue
        ok = [r["docs"] for r in rows
              if (r["query"].get("p95_ms") or float("inf")) <= 300
              and float(r["index_seconds"]) <= 600]
        out[backend] = max(ok) if ok else None
    return out


def _machine_text() -> str:
    return f"{platform.platform()} / {os.cpu_count() or 0} vCPU / Python {platform.python_version()}"


def _render_markdown(results: list[dict], suggest: dict, *,
                     label: str = "19.3", baseline: dict | None = None) -> str:
    lines = [
        f"# 知识库索引容量基线（PLAN {label}）",
        "",
        f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 运行机器：{_machine_text()}",
        "- 语料：合成制度类文档（约 500 字/块），向量为 sha256 播种的确定性伪随机向量",
        "- 查询：走生产检索路径（BM25 + 向量 + RRF 融合），精排未配置时跳过",
        "- 判据：查询 p95 ≤ 300ms 且全量建索引 ≤ 600s（单库单实例口径）",
        "",
        "## 测量结果",
        "",
        "| 后端 | 文档数 | chunk 数 | 建索引(s) | 索引体积 | 查询 p50(ms) | 查询 p95(ms) | 备注 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for item in results:
        if "error" in item:
            lines.append(f"| {item.get('backend', '')} | {item.get('docs', '')} | - | - | - | - | - | 失败：{item['error']} |")
            continue
        query = item.get("query") or {}
        note = query.get("error") or ""
        lines.append(
            f"| {item['backend']} | {item['docs']} | {item['chunks']} | "
            f"{item['index_seconds']} | {_fmt_bytes(item['index_bytes'])} | "
            f"{query.get('p50_ms')} | {query.get('p95_ms')} | {note} |")
    lines.extend(["", "## 曲线", ""])
    for backend in sorted({r.get("backend", "") for r in results}):
        rows = [r for r in results
                if r.get("backend") == backend and "error" not in r]
        if not rows:
            continue
        lines.append(f"### {backend}")
        lines.append("")
        lines.append("```")
        lines.append("文档数   建索引(s)        查询p95(ms)")
        for row in sorted(rows, key=lambda r: r["docs"]):
            seconds = float(row["index_seconds"])
            p95 = (row["query"] or {}).get("p95_ms") or 0.0
            lines.append(f"{row['docs']:>6}  {seconds:>8.2f} {'#' * min(40, int(seconds)):<40} "
                         f"{p95:>8.1f} {'#' * min(40, int(float(p95))):<40}")
        lines.append("```")
        lines.append("")
    bench_rows = [r for r in results if r.get("bench")]
    if bench_rows:
        lines.extend(["## 基准对照", "",
                      "同一语料下对比 pgvector HNSW 与 numpy 暴力点积、"
                      "PostgreSQL 原生 tsvector、SQL BM25 下推与应用侧 BM25 的单次查询耗时（ms）：", ""])
        lines.append("| 文档数 | chunk 数 | HNSW p50/p95 | SQL BM25 p50/p95 | 应用 BM25 p50/p95 | numpy 暴力 p50/p95 | 原生 tsvector p50/p95 |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in sorted(bench_rows, key=lambda r: r["docs"]):
            bench = row["bench"]
            def cell(key):
                item = bench.get(key) or {}
                return f"{item.get('p50_ms')} / {item.get('p95_ms')}"
            lines.append(
                f"| {row['docs']} | {row['chunks']} | {cell('hnsw')} | "
                f"{cell('sql_bm25')} | {cell('app_bm25')} | "
                f"{cell('numpy_bruteforce')} | {cell('native_tsvector')} |")
        lines.extend(["", "### HNSW Recall@20（ef_search 扫描）", "",
                      "| 文档数 | chunk 数 | ef_search | p50(ms) | p95(ms) | Recall@20 |",
                      "|---|---|---|---|---|---|"])
        for row in sorted(bench_rows, key=lambda r: r["docs"]):
            for item in row["bench"].get("hnsw_recall") or []:
                lines.append(
                    f"| {row['docs']} | {row['chunks']} | {item.get('ef_search')} | "
                    f"{item.get('p50_ms')} | {item.get('p95_ms')} | "
                    f"{item.get('recall_at_20')} |")
        lines.extend(["",
                      "口径说明：HNSW 走 pgvector 索引只回传 top-N 与距离；SQL BM25 走"
                      "kb_postings 物化倒排并在库内聚合取 top-N；应用 BM25 为旧路径对照，"
                      "需回传全部候选。Recall@20 以同库 numpy 暴力点积 top-20 为真值；"
                      "本探针向量为 sha256 播种的确定性伪随机向量，数值仅用于索引路径对比，"
                      "不代表真实 embedding 分布下的绝对召回。原生 tsvector 仅为对照，"
                      "不进入生产检索路径。", ""])
    lines.extend(["## 相对 18.4 基线对照", ""])
    old_map: dict[tuple[str, int], dict] = {}
    if baseline:
        for item in baseline.get("results") or []:
            if "error" not in item:
                old_map[(item.get("backend"), int(item.get("docs") or 0))] = item
    if old_map:
        lines.append("| 后端 | 文档数 | 18.4 chunk | 18.4 p50/p95(ms) | "
                     f"{label} chunk | {label} p50/p95(ms) | p95 变化 |")
        lines.append("|---|---|---|---|---|---|---|")
        for row in results:
            if "error" in row:
                continue
            key = (row.get("backend"), int(row.get("docs") or 0))
            old = old_map.get(key)
            if not old:
                continue
            old_q = old.get("query") or {}
            new_q = row.get("query") or {}
            old_p95 = old_q.get("p95_ms")
            new_p95 = new_q.get("p95_ms")
            delta = ("-" if old_p95 is None or new_p95 is None
                     else f"{new_p95 - old_p95:+.1f}")
            lines.append(
                f"| {row['backend']} | {row['docs']} | {old.get('chunks')} | "
                f"{old_q.get('p50_ms')} / {old_p95} | {row.get('chunks')} | "
                f"{new_q.get('p50_ms')} / {new_p95} | {delta} |")
        lines.append("")
    else:
        lines.extend(["- 未找到可对照的 18.4 基线报告。", ""])
    lines.extend(["## 选型结论", ""])
    for backend, docs in sorted(suggest.items()):
        if docs is None:
            if backend == "sqlite":
                lines.append(
                    f"- {backend}：无达标档位。单实例单文件检索在本轮最小档即未满足判据；"
                    "如需更大规模，应扩容实例或评估切换 PG 后端。")
            else:
                lines.append(
                    f"- {backend}：无达标档位。请优化检索路径、扩容实例、拆分知识库或升级硬件。")
        else:
            hint = ("超出后应扩容实例或评估切换 PG 后端"
                    if backend == "sqlite"
                    else "超出后应扩容实例、拆分知识库或升级硬件")
            lines.append(
                f"- {backend}：达标档位上限 **{docs}** 篇；{hint}。")
    lines.extend(["", "## 建议上限", ""])
    if suggest:
        for backend, docs in sorted(suggest.items()):
            if docs is None:
                lines.append(
                    f"- {backend}：无达标档位（判据：查询 p95 ≤ 300ms 且全量建索引 ≤ 600s；"
                    "最小档亦未达标，请优化检索路径、扩容实例、拆分知识库或升级硬件）")
            else:
                hint = ("超出后应扩容实例或评估切换 PG 后端"
                        if backend == "sqlite"
                        else "超出后应扩容实例、拆分知识库或升级硬件")
                lines.append(
                    f"- {backend}：建议单库文档数不超过 **{docs}** 篇"
                    f"（判据：查询 p95 ≤ 300ms 且全量建索引 ≤ 600s；{hint}）")
    else:
        lines.append("- 未取得有效样本，无法给出建议上限")
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="知识库索引容量基线探针")
    parser.add_argument("--docs", default="100,500",
                        help="文档量阶梯（逗号分隔，默认 100,500）")
    parser.add_argument("--chunks-per-doc", type=int, default=30,
                        help="每篇文档的目标分块数（默认 30）")
    parser.add_argument("--queries", type=int, default=20,
                        help="每档查询次数（默认 20）")
    parser.add_argument("--dim", type=int, default=None,
                        help="向量维度，默认读取 KB_INDEX_VECTOR_DIM")
    parser.add_argument("--backends", default="sqlite,postgres",
                        help="后端列表（逗号分隔，默认 sqlite,postgres）")
    parser.add_argument("--url", default=None,
                        help="索引库连接串，默认读取 KB_INDEX_DATABASE_URL")
    parser.add_argument("--label", default="18.4",
                        help="报告编号标签（默认 18.4；19.3 复测用 19.3）")
    parser.add_argument("--ef-search", default="40,100,200",
                        help="HNSW Recall@k 扫描的 ef_search 列表（逗号分隔，默认 40,100,200）")
    parser.add_argument("--outdir", default=str(ROOT / "docs" / "reviews"))
    args = parser.parse_args(argv)

    tiers = [int(x) for x in args.docs.split(",") if x.strip()]
    backends = [_normalize_backend(x) for x in args.backends.split(",") if x.strip()]
    ef_values = tuple(int(x) for x in args.ef_search.split(",") if x.strip())
    results: list[dict] = []
    for backend in backends:
        for docs in tiers:
            print(f"[probe] backend={backend} docs={docs} ...", flush=True)
            try:
                item = probe(docs, backend=backend,
                             chunks_per_doc=args.chunks_per_doc,
                             queries=args.queries, dim=args.dim, url=args.url,
                             ef_values=ef_values)
            except Exception as exc:  # noqa: BLE001 - 单档失败不阻塞其余阶梯
                item = {"backend": backend, "docs": docs,
                        "error": f"{type(exc).__name__}: {exc}"[:300]}
            results.append(item)
            print(f"[probe] {json.dumps(item, ensure_ascii=False)}", flush=True)

    suggest = _suggest(results)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    payload = {"generated_at": int(time.time()), "machine": _machine_text(),
               "label": args.label, "docs_tiers": tiers,
               "results": results, "suggest": suggest}
    if args.label == "18.4":
        stem = f"{time.strftime('%Y-%m-%d')}-plan-18.4-kb-capacity"
    else:
        stem = f"{time.strftime('%Y-%m-%d')}-plan-{args.label}-kb-capacity"
    report_json = outdir / f"{stem}.json"
    report_md = outdir / f"{stem}.md"
    baseline = None
    if args.label != "18.4":
        candidates = sorted(outdir.glob("*-plan-18.4-kb-capacity.json"))
        if candidates:
            try:
                baseline = json.loads(candidates[-1].read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - 基线损坏不阻塞本次报告
                baseline = None
    report_json.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    report_md.write_text(
        _render_markdown(results, suggest, label=args.label, baseline=baseline),
        encoding="utf-8")
    print(f"已生成 {report_json} 与 {report_md}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
