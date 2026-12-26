"""知识库检索质量离线评测（PLAN P19.1）。

读取金标集 ``tools/kb_eval/gold_set.json``，在临时目录里用 ``tools/build_kb.py``
对语料建索引，经 ``server.kb_admin.search_preview`` 跑完整检索链路（BM25 +
向量 + RRF + 可选精排），输出 Recall@10 / MRR / nDCG@10 / Citation@3 /
Refusal@3 五项指标与分类明细，并可与基线报告做「不劣化」门禁对比。

示例::

    python tools/eval_kb_retrieval.py --embed fake --rerank off \
        --backends sqlite --out /tmp/r.json --markdown /tmp/r.md

    python tools/eval_kb_retrieval.py --embed real --rerank off,stub,real \
        --backends sqlite,postgres --baseline docs/reviews/<baseline>.json

约定：
- 默认 ``--embed fake``（sha256 播种的 512 维确定性伪向量），零网络零模型依赖；
  ``--embed real`` 走 ``EMBED_BACKEND``（local/openai）的真实模型。
- ``--rerank stub`` 注入中文 bigram 词面交叉分作为本地替身精排；
  ``--rerank real`` 走 ``RERANK_ENABLED=1`` 的真实精排服务，不可用时该组合
  记为 skipped 并写入 skip_reason。
- PG 后端使用独立 schema，评测结束即 DROP；不可达时该组合 skipped。
- 评测全程在临时目录建库，不触碰仓库 ``kb/`` 与线上索引。
- 退出码：0 正常/门禁通过；1 全部组合被跳过；2 不劣化门禁未通过。
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import math
import os
import shutil
import sys
import tempfile
import time
import uuid
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_BACKENDS = ["sqlite"]
DEFAULT_RERANK = ["off"]
DEFAULT_EMBED = "fake"
DEFAULT_TOP_K = 10
DEFAULT_TOLERANCE = 0.01

FAKE_EMBED_DIM = 512
METRIC_KEYS = ("recall@10", "mrr", "ndcg@10", "citation@3", "refusal@3")
DEFAULT_CORPUS = ROOT / "tools" / "kb_eval" / "corpus"
DEFAULT_GOLD = ROOT / "tools" / "kb_eval" / "gold_set.json"
_EVAL_LIB = "eval"
_INDEX_ENV_KEYS = ("KB_INDEX_BACKEND", "KB_INDEX_DATABASE_URL", "KB_INDEX_VECTOR_DIM")
_VALID_BACKENDS = ("sqlite", "postgres")
_VALID_RERANK = ("off", "stub", "real")
_BACKEND_LABEL = {"sqlite": "SQLite", "postgres": "PostgreSQL"}


class _Skip(Exception):
    """整组组合跳过（原因写入 skip_reason）。"""


# ---------------------------------------------------------------- 指标函数

def dedupe_ranked(ranked):
    """按 (doc, heading) 去重，保留首次出现顺序。"""
    seen: set[tuple] = set()
    out: list[dict] = []
    for item in ranked or []:
        key = (item.get("doc"), item.get("heading") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _matches(item, exp) -> bool:
    if item.get("doc") != exp.get("doc"):
        return False
    want = exp.get("heading")
    if not want:
        return True
    return (item.get("heading") or "") == want


def recall_at_k(ranked, expected, k: int = DEFAULT_TOP_K) -> float:
    expected = list(expected or [])
    if not expected:
        return 0.0
    top = dedupe_ranked(ranked)[:max(0, int(k))]
    hit = sum(1 for exp in expected if any(_matches(it, exp) for it in top))
    return hit / len(expected)


def mrr(ranked, expected) -> float:
    expected = list(expected or [])
    if not expected:
        return 0.0
    for rank, item in enumerate(dedupe_ranked(ranked), 1):
        if any(_matches(item, exp) for exp in expected):
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked, expected, k: int = DEFAULT_TOP_K) -> float:
    expected = list(expected or [])
    if not expected:
        return 0.0
    top = dedupe_ranked(ranked)[:max(0, int(k))]
    gains = [1.0 if any(_matches(it, exp) for exp in expected) else 0.0
             for it in top]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains) if g > 0)
    ideal = min(len(expected), max(0, int(k)))
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal))
    return dcg / idcg if idcg > 0 else 0.0


def citation_at_3(ranked3, expected) -> float:
    expected = list(expected or [])
    top = dedupe_ranked(ranked3)[:3]
    return 1.0 if any(_matches(it, exp) for it in top for exp in expected) else 0.0


def refusal_at_3(ranked3, mode=None) -> float:
    """无答案类：Top-3 融合结果为空记 1（正确拒答），否则 0。"""
    return 1.0 if not (ranked3 or []) else 0.0


def _mean(values):
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def aggregate(records):
    """按记录聚合五项指标；records 字段：answerable/recall/mrr/ndcg/citation/refusal。"""
    records = list(records or [])
    ans = [r for r in records if r.get("answerable")]
    unans = [r for r in records if not r.get("answerable")]
    metrics = {
        "n_answerable": len(ans),
        "n_unanswerable": len(unans),
        "recall@10": _mean(r.get("recall") for r in ans),
        "mrr": _mean(r.get("mrr") for r in ans),
        "ndcg@10": _mean(r.get("ndcg") for r in ans),
        "citation@3": _mean(r.get("citation") for r in ans),
        "refusal@3": _mean(r.get("refusal") for r in unans),
    }
    by_category: dict[str, dict] = {}
    cats = sorted({r.get("category") for r in records if r.get("category")})
    for cat in cats:
        rows = [r for r in records if r.get("category") == cat]
        rows_ans = [r for r in rows if r.get("answerable")]
        rows_un = [r for r in rows if not r.get("answerable")]
        by_category[cat] = {
            "n": len(rows),
            "n_answerable": len(rows_ans),
            "n_unanswerable": len(rows_un),
            "recall@10": _mean(r.get("recall") for r in rows_ans),
            "mrr": _mean(r.get("mrr") for r in rows_ans),
            "ndcg@10": _mean(r.get("ndcg") for r in rows_ans),
            "citation@3": _mean(r.get("citation") for r in rows_ans),
            "refusal@3": _mean(r.get("refusal") for r in rows_un),
        }
    return {"metrics": metrics, "by_category": by_category}


def compare_baseline(current_report, baseline_report, tolerance: float = DEFAULT_TOLERANCE):
    """不劣化门禁：逐 (backend, rerank, 指标) 比较，delta = baseline - current。"""
    def _index(report):
        return {(r.get("backend"), r.get("rerank")): r
                for r in (report or {}).get("runs", [])}

    cur = _index(current_report)
    base = _index(baseline_report)
    deltas: dict[str, dict] = {}
    passed = True
    compared = 0
    for key in sorted(set(cur) & set(base)):
        c, b = cur[key], base[key]
        prefix = f"{key[0]}/{key[1]}"
        if b.get("skipped"):
            continue
        if c.get("skipped"):
            passed = False
            deltas[prefix] = {
                "baseline": b.get("metrics"), "current": None,
                "delta": -1.0, "tolerance": tolerance, "passed": False,
                "skipped": True,
                "reason": c.get("skip_reason") or "当前组合被跳过",
            }
            continue
        compared += 1
        for metric in METRIC_KEYS:
            bv = (b.get("metrics") or {}).get(metric)
            cv = (c.get("metrics") or {}).get(metric)
            if bv is None or cv is None:
                continue
            delta = round(float(bv) - float(cv), 6)
            ok = delta <= float(tolerance) + 1e-12
            deltas[f"{prefix}/{metric}"] = {
                "baseline": bv, "current": cv, "delta": delta,
                "tolerance": tolerance, "passed": ok,
            }
            if not ok:
                passed = False
    if compared == 0 and not deltas:
        passed = False
    return {"passed": passed, "compared_runs": compared,
            "tolerance": tolerance, "deltas": deltas}


# ---------------------------------------------------------------- 嵌入与精排替身

def fake_embed(texts, dim: int = FAKE_EMBED_DIM):
    """确定性伪向量：sha256(text) 播种标准正态向量并归一化。"""
    out = []
    for text in texts:
        seed = int(hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16], 16)
        vec = np.random.default_rng(seed).standard_normal(dim)
        norm = float(np.linalg.norm(vec)) or 1.0
        out.append((vec / norm).tolist())
    return out


def stub_transport(query: str, documents: list[str]):
    """本地精排替身：查询/文档中文 bigram 词面重叠率。"""
    from tools import build_kb

    q = set(build_kb.tokenize(query))
    if not q:
        return [0.0 for _ in documents], None
    scores = []
    for doc in documents:
        t = set(build_kb.tokenize(doc))
        scores.append(round(len(q & t) / len(q), 6))
    return scores, None


# ---------------------------------------------------------------- 索引环境

def _pg_base_url() -> str:
    for key in ("PG_URL", "KB_INDEX_DATABASE_URL", "DATABASE_URL"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    return "postgresql://agent:agent@127.0.0.1:5432/agent_poc"


def _with_schema(url: str, schema: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}options=-c%20search_path%3D{schema}%2Cpublic"


@contextlib.contextmanager
def _backend_index(backend: str, embed_choice: str, docs: list[Path]):
    """临时目录建库 + 环境切换；退出时恢复环境、DROP schema、删临时目录。"""
    from server import config
    from tools import build_kb

    old_kb_home = config.KB_HOME
    saved_env = {k: os.environ.get(k) for k in _INDEX_ENV_KEYS}
    tmp = Path(tempfile.mkdtemp(prefix="kb_eval_"))
    schema = None
    base_url = None
    try:
        if embed_choice == "fake":
            embed_fn = fake_embed
            dim = FAKE_EMBED_DIM
        else:
            embed_fn = build_kb._resolve_embed()
            try:
                probe = embed_fn(["知识库检索评测"])
                dim = len(probe[0]) if probe else 0
            except Exception as exc:  # noqa: BLE001 - 模型不可用即跳过该组合
                raise _Skip(
                    f"嵌入模型不可用：{type(exc).__name__}: {exc}"[:300]) from exc
            if dim <= 0:
                raise _Skip("嵌入模型返回空向量")

        lib = tmp / "kb" / _EVAL_LIB
        lib.mkdir(parents=True)
        for p in docs:
            shutil.copyfile(p, lib / p.name)

        if backend == "postgres":
            try:
                import psycopg
            except ImportError as exc:
                raise _Skip("psycopg 未安装，跳过 PG 后端") from exc
            base_url = _pg_base_url()
            schema = f"pa_kb_eval_{uuid.uuid4().hex[:12]}"
            try:
                with psycopg.connect(base_url, autocommit=True,
                                     connect_timeout=3) as conn:
                    conn.execute(f'CREATE SCHEMA "{schema}"')
            except Exception as exc:  # noqa: BLE001 - PG 不可达即跳过该组合
                schema = None
                raise _Skip(
                    f"PostgreSQL 不可达：{type(exc).__name__}: {exc}"[:300]) from exc
            os.environ["KB_INDEX_BACKEND"] = "postgres"
            os.environ["KB_INDEX_DATABASE_URL"] = _with_schema(base_url, schema)
            os.environ["KB_INDEX_VECTOR_DIM"] = str(dim)
        else:
            os.environ["KB_INDEX_BACKEND"] = "sqlite"
            os.environ.pop("KB_INDEX_DATABASE_URL", None)
            os.environ.pop("KB_INDEX_VECTOR_DIM", None)

        config.KB_HOME = tmp / "kb"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                build_kb.build(lib, embed_fn=embed_fn)
        except Exception as exc:  # noqa: BLE001 - 构建失败即跳过该后端
            raise _Skip(
                f"索引构建失败：{type(exc).__name__}: {exc}"[:300]) from exc
        yield {"backend": backend, "kb_name": _EVAL_LIB,
               "embed_fn": embed_fn, "dim": dim}
    finally:
        config.KB_HOME = old_kb_home
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if schema and base_url:
            try:
                import psycopg
                with psycopg.connect(base_url, autocommit=True,
                                     connect_timeout=3) as conn:
                    conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            except Exception:  # noqa: BLE001 - 清理尽力而为
                pass
        shutil.rmtree(tmp, ignore_errors=True)


def _skipped_run(backend: str, rerank: str, reason: str) -> dict:
    return {"backend": backend, "rerank": rerank, "skipped": True,
            "skip_reason": reason, "n_queries": 0, "metrics": {},
            "by_category": {}, "elapsed_ms": 0}


# ---------------------------------------------------------------- 单组合评测

def _evaluate_run(handle: dict, rerank: str, queries: list[dict],
                  top_k: int) -> dict:
    from server import kb_admin, kb_rerank_client

    kb_name = handle["kb_name"]
    embed_fn = handle["embed_fn"]
    saved_transport = kb_rerank_client.transport
    saved_rerank_env = os.environ.get("RERANK_ENABLED")

    records: list[dict] = []
    errors: set[str] = set()
    reranked_count = 0
    started = time.perf_counter()
    try:
        if rerank == "off":
            os.environ["RERANK_ENABLED"] = "0"
        elif rerank == "stub":
            os.environ["RERANK_ENABLED"] = "1"
            kb_rerank_client.transport = stub_transport
        elif rerank == "real":
            os.environ["RERANK_ENABLED"] = "1"
        else:
            raise _Skip(f"未知精排模式：{rerank}")

        for q in queries:
            expected = q.get("expected") or []
            answerable = bool(q.get("answerable"))
            res = kb_admin.search_preview(kb_name, q["query"], top_k=top_k,
                                          embed_fn=embed_fn)
            res3 = kb_admin.search_preview(kb_name, q["query"], top_k=3,
                                           embed_fn=embed_fn)
            ranked = res.get("fused") or []
            if rerank != "off":
                for r in (res, res3):
                    if r.get("rerank_error"):
                        errors.add(str(r["rerank_error"]))
                    elif r.get("reranked"):
                        reranked_count += 1
            if answerable:
                records.append({
                    "id": q.get("id"), "category": q.get("category"),
                    "answerable": True,
                    "recall": recall_at_k(ranked, expected, k=top_k),
                    "mrr": mrr(ranked, expected),
                    "ndcg": ndcg_at_k(ranked, expected, k=top_k),
                    "citation": citation_at_3(res3.get("fused") or [], expected),
                    "refusal": None,
                })
            else:
                records.append({
                    "id": q.get("id"), "category": q.get("category"),
                    "answerable": False,
                    "recall": None, "mrr": None, "ndcg": None, "citation": None,
                    "refusal": refusal_at_3(res3.get("fused") or []),
                })
    finally:
        kb_rerank_client.transport = saved_transport
        if saved_rerank_env is None:
            os.environ.pop("RERANK_ENABLED", None)
        else:
            os.environ["RERANK_ENABLED"] = saved_rerank_env
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    run = {"backend": handle["backend"], "rerank": rerank,
           "skipped": False, "skip_reason": None,
           "n_queries": len(queries), "elapsed_ms": elapsed_ms,
           "metrics": {}, "by_category": {}}
    if rerank != "off":
        if rerank == "real":
            run["rerank_available"] = bool(reranked_count and not errors)
        if errors:
            run["rerank_error"] = sorted(errors)[:5]
        if errors or reranked_count == 0:
            reason = (f"精排不可用：{'; '.join(sorted(errors))}" if errors
                      else "精排未生效（无候选进入精排）")
            run["skipped"] = True
            run["skip_reason"] = reason[:300]
    agg = aggregate(records)
    run["metrics"] = agg["metrics"]
    run["by_category"] = agg["by_category"]
    return run


# ---------------------------------------------------------------- 报表输出

def _fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def _render_markdown(report: dict) -> str:
    label = _BACKEND_LABEL
    lines = [
        "# 知识库检索质量评测基线报告（PLAN P19.1）",
        "",
        f"- 生成时间：{report.get('generated_at', '')}",
        f"- 金标集版本：{report.get('gold_version')}（{report.get('gold_queries')} 条）",
        f"- 语料版本：{report.get('corpus_version')}（{len(report.get('corpus_docs') or [])} 篇）",
        f"- 嵌入模式：{report.get('embed_mode')}"
        f"（{report.get('embed_model') or '—'}，{report.get('embed_dim') or '—'} 维）",
        f"- 评测口径：Recall@{report.get('top_k')} / MRR / nDCG@{report.get('top_k')}"
        f" / Citation@3 / Refusal@3（无答案类 Top-3 为空记 1）",
        "",
        "## 总览",
        "",
        "| 后端 | 精排 | Recall | MRR | nDCG | Citation@3 | Refusal@3 | 耗时(ms) | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for run in report.get("runs", []):
        m = run.get("metrics") or {}
        if run.get("skipped"):
            status = f"跳过：{run.get('skip_reason') or ''}"
            lines.append(
                f"| {label.get(run['backend'], run['backend'])} | {run['rerank']} |"
                " — | — | — | — | — | — | " + status.replace("|", "/") + " |")
        else:
            lines.append(
                f"| {label.get(run['backend'], run['backend'])} | {run['rerank']} |"
                f" {_fmt(m.get('recall@10'))} | {_fmt(m.get('mrr'))} |"
                f" {_fmt(m.get('ndcg@10'))} | {_fmt(m.get('citation@3'))} |"
                f" {_fmt(m.get('refusal@3'))} | {run.get('elapsed_ms', '—')} | 正常 |")
    lines += ["", "## 分类指标", ""]
    for run in report.get("runs", []):
        if run.get("skipped"):
            continue
        lines += [
            f"### {label.get(run['backend'], run['backend'])} · rerank={run['rerank']}",
            "",
            "| 类别 | n | Recall | MRR | nDCG | Citation@3 | Refusal@3 |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for cat, cm in (run.get("by_category") or {}).items():
            lines.append(
                f"| {cat} | {cm.get('n')} | {_fmt(cm.get('recall@10'))} |"
                f" {_fmt(cm.get('mrr'))} | {_fmt(cm.get('ndcg@10'))} |"
                f" {_fmt(cm.get('citation@3'))} | {_fmt(cm.get('refusal@3'))} |")
        lines.append("")
    gate = report.get("gate")
    if gate is not None:
        lines += ["## 不劣化门禁", "",
                  f"- 结论：{'通过' if gate.get('passed') else '未通过'}"
                  f"（容差 {gate.get('tolerance')}，对比组合 {gate.get('compared_runs')} 个）",
                  "", "| 项目 | 基线 | 当前 | delta | 结论 |",
                  "| --- | --- | --- | --- | --- |"]
        for key, d in (gate.get("deltas") or {}).items():
            delta = d.get("delta")
            delta_s = f"{delta:+.3f}" if isinstance(delta, (int, float)) else "—"
            lines.append(
                f"| {key} | {_fmt(d.get('baseline'))} | {_fmt(d.get('current'))} |"
                f" {delta_s} | {'通过' if d.get('passed') else '劣化'} |")
        lines.append("")
    lines += [
        "## 复现命令",
        "",
        "```",
        "python tools/eval_kb_retrieval.py --embed "
        f"{report.get('embed_mode')} --rerank off,stub,real --backends sqlite,postgres",
        "```",
        "",
        "## 口径说明",
        "",
        "- 检索链路复用 `server.kb_admin.search_preview`（BM25 + 向量 + RRF + 可选精排），"
        "与包内检索工具同口径。",
        "- Recall@k / MRR / nDCG@k / Citation@3 只对可回答题统计；Refusal@3 只对无答案题统计"
        "（Top-3 融合结果为空记 1）。",
        "- `--embed fake` 为确定性伪向量，用于离线回归与双后端对比；真实语义效果以"
        " `--embed real` 为准。",
        "- 每次评测在临时目录建索引，PG 使用独立 schema 并在结束后删除，不影响仓库 `kb/`。",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI

def _split_list(raw: str) -> list[str]:
    return [part.strip().lower() for part in str(raw or "").split(",") if part.strip()]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="知识库检索质量离线评测（PLAN P19.1）：Recall@10 / MRR / "
                    "nDCG@10 / Citation@3 / Refusal@3 与不劣化门禁")
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS,
                        help="语料目录（默认 tools/kb_eval/corpus）")
    parser.add_argument("--gold", type=Path, default=DEFAULT_GOLD,
                        help="金标集 JSON（默认 tools/kb_eval/gold_set.json）")
    parser.add_argument("--embed", choices=("fake", "real"), default=DEFAULT_EMBED,
                        help="嵌入模式：fake=确定性伪向量（默认），real=真实模型")
    parser.add_argument("--rerank", default=",".join(DEFAULT_RERANK),
                        help="精排模式列表，逗号分隔：off,stub,real（默认 off）")
    parser.add_argument("--backends", default=",".join(DEFAULT_BACKENDS),
                        help="索引后端列表，逗号分隔：sqlite,postgres（默认 sqlite）")
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K,
                        help="Recall/nDCG 的 k（默认 10）")
    parser.add_argument("--out", type=Path, default=None,
                        help="写 JSON 报告路径（可选）")
    parser.add_argument("--markdown", type=Path, default=None,
                        help="写 Markdown 报告路径（可选）")
    parser.add_argument("--baseline", type=Path, default=None,
                        help="基线 JSON 报告；给出后做不劣化门禁（失败退出码 2）")
    parser.add_argument("--tolerance", type=float, default=DEFAULT_TOLERANCE,
                        help=f"门禁容差（默认 {DEFAULT_TOLERANCE}）")
    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    backends = _split_list(args.backends)
    reranks = _split_list(args.rerank)
    bad_backends = [b for b in backends if b not in _VALID_BACKENDS]
    bad_rerank = [r for r in reranks if r not in _VALID_RERANK]
    if not backends or bad_backends:
        parser.error(f"--backends 仅支持 {','.join(_VALID_BACKENDS)}：{args.backends}")
    if not reranks or bad_rerank:
        parser.error(f"--rerank 仅支持 {','.join(_VALID_RERANK)}：{args.rerank}")
    if args.top_k < 1:
        parser.error("--top-k 须为正整数")
    if args.tolerance < 0:
        parser.error("--tolerance 须为非负数")

    from tools import build_kb

    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    queries = gold.get("queries") or []
    corpus = Path(args.corpus)
    docs = (sorted(p for p in corpus.iterdir()
                   if p.is_file() and p.suffix.lower() in build_kb.PARSE_EXTS)
            if corpus.is_dir() else [])
    if not docs:
        print(f"语料目录为空或不存在：{corpus}", file=sys.stderr)
        return 1
    if not queries:
        print(f"金标集为空：{args.gold}", file=sys.stderr)
        return 1

    runs: list[dict] = []
    dims: set[int] = set()
    for backend in backends:
        try:
            with _backend_index(backend, args.embed, docs) as handle:
                dims.add(int(handle["dim"]))
                for rerank in reranks:
                    try:
                        runs.append(_evaluate_run(handle, rerank, queries, args.top_k))
                    except _Skip as exc:
                        runs.append(_skipped_run(backend, rerank, str(exc)))
                    except Exception as exc:  # noqa: BLE001 - 单组合失败不拖垮整轮
                        runs.append(_skipped_run(
                            backend, rerank,
                            f"评测异常：{type(exc).__name__}: {exc}"[:300]))
        except _Skip as exc:
            for rerank in reranks:
                runs.append(_skipped_run(backend, rerank, str(exc)))
        except Exception as exc:  # noqa: BLE001 - 后端初始化失败记为跳过
            for rerank in reranks:
                runs.append(_skipped_run(
                    backend, rerank,
                    f"后端初始化失败：{type(exc).__name__}: {exc}"[:300]))

    if args.embed == "fake":
        embed_model = "fake-sha256"
    else:
        embed_model = os.environ.get("EMBED_MODEL") or build_kb._embed_model()
    report = {
        "spec": "19.1",
        "gold_version": gold.get("version"),
        "corpus_version": gold.get("corpus_version"),
        "embed_mode": "fake" if args.embed == "fake" else "real",
        "embed_model": embed_model,
        "embed_dim": sorted(dims)[0] if len(dims) == 1 else (sorted(dims) or None),
        "top_k": args.top_k,
        "tolerance": args.tolerance,
        "gold_queries": len(queries),
        "corpus_docs": [p.name for p in docs],
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "runs": runs,
    }

    gate = None
    if args.baseline is not None:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        gate = compare_baseline(report, baseline, tolerance=args.tolerance)
        report["gate"] = gate

    if args.out is not None:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
    if args.markdown is not None:
        md = Path(args.markdown)
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(_render_markdown(report), encoding="utf-8")

    for run in runs:
        label = _BACKEND_LABEL.get(run["backend"], run["backend"])
        if run.get("skipped"):
            print(f"[{label}/{run['rerank']}] 跳过：{run.get('skip_reason')}")
            continue
        m = run["metrics"]
        print(f"[{label}/{run['rerank']}] recall@10={_fmt(m.get('recall@10'))} "
              f"mrr={_fmt(m.get('mrr'))} ndcg@10={_fmt(m.get('ndcg@10'))} "
              f"citation@3={_fmt(m.get('citation@3'))} "
              f"refusal@3={_fmt(m.get('refusal@3'))} ({run.get('elapsed_ms')} ms)")
    if gate is not None:
        print("门禁：" + ("通过" if gate["passed"] else "未通过"))
        for key, d in gate.get("deltas", {}).items():
            if not d.get("passed"):
                print(f"  - {key}: baseline={d.get('baseline')} "
                      f"current={d.get('current')} delta={d.get('delta')}")

    if not any(not r.get("skipped") for r in runs):
        print("全部评测组合均被跳过", file=sys.stderr)
        return 1
    if gate is not None and not gate["passed"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
