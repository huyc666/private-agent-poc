"""P19.1（spec docs/specs/19.1-kb-retrieval-eval.md）验收测试。

覆盖 §4 AC 账本：金标集与语料校验、指标函数、离线端到端评测、
不劣化门禁、基线报告结构、语料中性措辞与文档回填。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "tools" / "eval_kb_retrieval.py"
CORPUS = ROOT / "tools" / "kb_eval" / "corpus"
GOLD = ROOT / "tools" / "kb_eval" / "gold_set.json"
BASELINE_JSON = (ROOT / "docs" / "reviews" /
                 "2026-12-26-plan-19.1-kb-eval-baseline.json")
BASELINE_MD = (ROOT / "docs" / "reviews" /
               "2026-12-26-plan-19.1-kb-eval-baseline.md")

CATEGORIES = ("verbatim", "paraphrase", "cross_term", "distractor",
              "unanswerable")
SENSITIVE_WORDS = (
    "中共中央", "国务院", "政治局", "党委", "纪委", "监委", "监察委",
    "人民政府", "红头文件", "中共中央办公厅", "习近平总书记",
)


def _ev():
    from tools import eval_kb_retrieval
    return eval_kb_retrieval


def _headings(path: Path) -> list[str]:
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^#{1,4}\s+(.*)", line)
        if m:
            found.append(m.group(1).strip())
    return found


def _item(doc, heading, rowid=None):
    return {"rowid": rowid if rowid is not None else hash((doc, heading)) % 10000,
            "doc": doc, "heading": heading}


def _clean_env(extra=None):
    env = dict(os.environ)
    for key in ("CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR", "CODEBUDDY_TOOL_CALL_ID",
                "KB_INDEX_BACKEND", "KB_INDEX_DATABASE_URL", "KB_INDEX_VECTOR_DIM"):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def _mini_corpus(tmp_path: Path):
    """3 篇短文档的迷你语料与金标，用于子进程端到端冒烟。"""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "甲制度.md").write_text(
        "# 甲制度\n\n## 报销时限\n\n费用发生后十五个工作日内提交报销单。\n\n"
        "## 审批权限\n\n单笔五千元以下由部门负责人审批。\n",
        encoding="utf-8")
    (corpus / "乙制度.md").write_text(
        "# 乙制度\n\n## 年假天数\n\n司龄满十年的每年年假十天。\n\n"
        "## 打卡补卡\n\n忘记打卡须在三个工作日内提交补卡申请。\n",
        encoding="utf-8")
    (corpus / "丙制度.md").write_text(
        "# 丙制度\n\n## 会议室预约\n\n会议室最早可提前七个工作日预订。\n",
        encoding="utf-8")
    gold = {
        "version": "test", "corpus_version": "test", "created": "2026-12-26",
        "description": "mini",
        "queries": [
            {"id": "q001", "category": "verbatim",
             "query": "费用发生后十五个工作日内提交报销单",
             "expected": [{"doc": "甲制度.md", "heading": "报销时限"}],
             "answerable": True},
            {"id": "q002", "category": "paraphrase",
             "query": "部门负责人审批单笔五千元以下",
             "expected": [{"doc": "甲制度.md", "heading": "审批权限"}],
             "answerable": True},
            {"id": "q003", "category": "cross_term",
             "query": "年假天数司龄满十年",
             "expected": [{"doc": "乙制度.md", "heading": "年假天数"}],
             "answerable": True},
            {"id": "q004", "category": "unanswerable",
             "query": "公司股票期权行权价格是多少",
             "expected": [], "answerable": False},
        ],
    }
    gold_path = tmp_path / "gold.json"
    gold_path.write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")
    return corpus, gold_path


# ---------------------------------------------------------------- AC1 金标集

def test_ac1_gold_set_schema_and_coverage():
    """AC1：金标 ≥100 条，五类齐全各 ≥8，id 唯一，answerable 与 expected 一致。"""
    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    assert gold["version"]
    assert gold["corpus_version"]
    queries = gold["queries"]
    assert len(queries) >= 100
    counts = {c: 0 for c in CATEGORIES}
    ids = set()
    for q in queries:
        assert q["id"] not in ids, f"duplicate id {q['id']}"
        ids.add(q["id"])
        assert q["category"] in counts
        counts[q["category"]] += 1
        assert isinstance(q["query"], str) and 0 < len(q["query"]) <= 500
        if q["category"] == "unanswerable":
            assert q["answerable"] is False
            assert q["expected"] == []
        else:
            assert q["answerable"] is True
            assert len(q["expected"]) >= 1
    for c in CATEGORIES:
        assert counts[c] >= 8, f"{c} only {counts[c]}"
    assert counts["verbatim"] == 30
    assert counts["paraphrase"] == 30
    assert counts["cross_term"] == 20
    assert counts["distractor"] == 12
    assert counts["unanswerable"] == 10


def test_ac1_gold_expected_labels_exist_in_corpus():
    """AC1：金标 expected 的 doc 与 heading 必须在语料中真实存在。"""
    gold = json.loads(GOLD.read_text(encoding="utf-8"))
    docs = {p.name: p for p in CORPUS.glob("*.md")}
    assert len(docs) >= 12
    for q in gold["queries"]:
        for exp in q["expected"]:
            assert exp["doc"] in docs, f"{q['id']} doc missing: {exp['doc']}"
            if exp.get("heading"):
                assert exp["heading"] in _headings(docs[exp["doc"]]), (
                    f"{q['id']} heading missing: {exp['doc']} / {exp['heading']}")


def test_ac7_corpus_and_gold_neutral_wording():
    """AC7：语料与金标措辞中性脱敏，无敏感表述。"""
    for path in list(CORPUS.glob("*.md")) + [GOLD]:
        text = path.read_text(encoding="utf-8")
        for word in SENSITIVE_WORDS:
            assert word not in text, f"{path.name} contains {word}"


# ---------------------------------------------------------------- AC3 指标函数

def test_ac3_metric_primitives_hand_computed():
    """AC3：Recall@k / MRR / nDCG@k / Citation@3 手算样例。"""
    ev = _ev()
    exp = [{"doc": "A.md", "heading": "H1"}, {"doc": "B.md", "heading": "H2"}]
    ranked = [
        _item("X.md", "不知"),        # rank1 irrelevant
        _item("A.md", "H1"),         # rank2 relevant
        _item("A.md", "H1"),         # duplicate label -> deduped
        _item("Y.md", "无关"),        # rank3 irrelevant
        _item("B.md", "H2"),         # rank4 relevant
        _item("Z.md", "无关"),        # rank5 irrelevant
    ]
    deduped = ev.dedupe_ranked(ranked)
    assert len(deduped) == 5
    assert ev.recall_at_k(ranked, exp, k=10) == pytest.approx(1.0)
    assert ev.recall_at_k(ranked, exp, k=1) == pytest.approx(0.0)
    assert ev.recall_at_k(ranked, exp, k=2) == pytest.approx(0.5)
    assert ev.mrr(ranked, exp) == pytest.approx(0.5)
    # nDCG: rel at deduped ranks 2 and 4
    dcg = 1 / 1.0 + 0  # placeholder replaced below
    import math
    dcg = (1 / math.log2(2 + 1)) + (1 / math.log2(4 + 1))
    idcg = 1 / math.log2(1 + 1) + 1 / math.log2(2 + 1)
    assert ev.ndcg_at_k(ranked, exp, k=10) == pytest.approx(dcg / idcg)
    # 无命中
    assert ev.mrr([_item("X.md", "n")], exp) == 0.0
    assert ev.ndcg_at_k([_item("X.md", "n")], exp, k=10) == 0.0
    # Citation@3：top-3 去重后含期望 label（A.md/H1 在 rank2）
    assert ev.citation_at_3(ranked[:3], exp) == 1.0
    ranked_miss = [_item("X.md", "a"), _item("Y.md", "b"), _item("Z.md", "c")]
    assert ev.citation_at_3(ranked_miss, exp) == 0.0
    # doc 级期望（不给 heading）任意小节都算命中
    assert ev.recall_at_k(ranked, [{"doc": "B.md"}], k=10) == pytest.approx(1.0)


def test_ac3_refusal_and_aggregate_by_category():
    """AC3：Refusal@3 与按类别聚合。"""
    ev = _ev()
    assert ev.refusal_at_3([]) == 1.0
    assert ev.refusal_at_3([_item("X.md", "h")]) == 0.0
    assert ev.refusal_at_3([], mode="empty") == 1.0
    records = [
        {"id": "q1", "category": "verbatim", "answerable": True,
         "recall": 1.0, "mrr": 1.0, "ndcg": 1.0, "citation": 1.0, "refusal": None},
        {"id": "q2", "category": "verbatim", "answerable": True,
         "recall": 0.0, "mrr": 0.0, "ndcg": 0.0, "citation": 0.0, "refusal": None},
        {"id": "q3", "category": "paraphrase", "answerable": True,
         "recall": 0.5, "mrr": 0.5, "ndcg": 0.5, "citation": 1.0, "refusal": None},
        {"id": "q4", "category": "unanswerable", "answerable": False,
         "recall": None, "mrr": None, "ndcg": None, "citation": None,
         "refusal": 0.0},
    ]
    agg = ev.aggregate(records)
    m = agg["metrics"]
    assert m["n_answerable"] == 3 and m["n_unanswerable"] == 1
    assert m["recall@10"] == pytest.approx((1 + 0 + 0.5) / 3)
    assert m["mrr"] == pytest.approx((1 + 0 + 0.5) / 3)
    assert m["ndcg@10"] == pytest.approx((1 + 0 + 0.5) / 3)
    assert m["citation@3"] == pytest.approx((1 + 0 + 1) / 3)
    assert m["refusal@3"] == pytest.approx(0.0)
    assert agg["by_category"]["verbatim"]["n"] == 2
    assert agg["by_category"]["paraphrase"]["recall@10"] == pytest.approx(0.5)


# ---------------------------------------------------------------- AC5 门禁

def test_ac5_gate_passes_and_fails_on_regression():
    """AC5：指标不劣化通过；任一指标下降超容差失败并输出 deltas。"""
    ev = _ev()
    base = {"runs": [{"backend": "sqlite", "rerank": "off",
                      "metrics": {"recall@10": 0.8, "mrr": 0.7, "ndcg@10": 0.75,
                                  "citation@3": 0.6, "refusal@3": 0.2}}]}
    same = json.loads(json.dumps(base))
    ok = ev.compare_baseline(same, base, tolerance=0.01)
    assert ok["passed"] is True
    regressed = json.loads(json.dumps(base))
    regressed["runs"][0]["metrics"]["recall@10"] = 0.7
    bad = ev.compare_baseline(regressed, base, tolerance=0.01)
    assert bad["passed"] is False
    assert any(abs(d["delta"]) > 0.01 for d in bad["deltas"].values())


# ---------------------------------------------------------------- AC2/AC6/AC8 端到端

def test_ac2_cli_and_defaults():
    """AC2：脚本存在、--help 可用、默认值符合 Q8 裁决。"""
    assert SCRIPT.is_file()
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT),
        env=_clean_env(), timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "--backends" in proc.stdout and "--gold" in proc.stdout


def test_ac2_ac6_ac8_offline_end_to_end_deterministic(tmp_path):
    """AC2/AC6/AC8：离线端到端可跑、两次结果一致、不污染仓库 kb/。"""
    ev = _ev()
    assert ev.DEFAULT_BACKENDS == ["sqlite"]
    assert ev.DEFAULT_RERANK == ["off"]
    assert ev.DEFAULT_EMBED == "fake"
    assert ev.DEFAULT_TOP_K == 10
    assert ev.DEFAULT_TOLERANCE == 0.01

    kb_dir = ROOT / "kb"
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
              for p in kb_dir.iterdir() if p.is_file()}

    corpus, gold = _mini_corpus(tmp_path)
    out1, md1 = tmp_path / "r1.json", tmp_path / "r1.md"
    out2, md2 = tmp_path / "r2.json", tmp_path / "r2.md"
    args = [sys.executable, str(SCRIPT),
            "--corpus", str(corpus), "--gold", str(gold),
            "--embed", "fake", "--rerank", "off", "--backends", "sqlite",
            "--out", str(out1), "--markdown", str(md1)]
    p1 = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                        cwd=str(ROOT), env=_clean_env(), timeout=180)
    assert p1.returncode == 0, p1.stdout + p1.stderr
    r1 = json.loads(out1.read_text(encoding="utf-8"))
    assert r1["spec"] == "19.1"
    run = r1["runs"][0]
    assert run["backend"] == "sqlite" and run["rerank"] == "off"
    for key in ("recall@10", "mrr", "ndcg@10", "citation@3", "refusal@3"):
        assert key in run["metrics"]
        assert 0.0 <= run["metrics"][key] <= 1.0
    assert md1.is_file() and "#" in md1.read_text(encoding="utf-8")

    p2 = subprocess.run(args[:-4] + ["--out", str(out2), "--markdown", str(md2)],
                        capture_output=True, text=True, encoding="utf-8",
                        cwd=str(ROOT), env=_clean_env(), timeout=180)
    assert p2.returncode == 0, p2.stdout + p2.stderr
    r2 = json.loads(out2.read_text(encoding="utf-8"))
    assert r1["runs"][0]["metrics"] == r2["runs"][0]["metrics"]

    # 用 r1 做基线，指标不变 → 通过退出码 0
    p3 = subprocess.run(args[:-4] + ["--out", str(out2), "--markdown", str(md2),
                                     "--baseline", str(out1), "--tolerance", "0.01"],
                        capture_output=True, text=True, encoding="utf-8",
                        cwd=str(ROOT), env=_clean_env(), timeout=180)
    assert p3.returncode == 0, p3.stdout + p3.stderr
    # 构造退化基线 → 退出码 2
    bad = json.loads(out1.read_text(encoding="utf-8"))
    # 迷你语料上 recall@10 / mrr 已可能满分：把首个未饱和指标抬到 1.0，
    # 得到一个严格优于当前结果的基线，触发不劣化门禁。
    bad_metrics = bad["runs"][0]["metrics"]
    bumped = [key for key in ("recall@10", "mrr", "ndcg@10", "citation@3",
                              "refusal@3")
              if bad_metrics.get(key) is not None
              and bad_metrics[key] < 1.0 - 0.01]
    assert bumped, bad_metrics
    bad_metrics[bumped[0]] = 1.0
    bad_path = tmp_path / "bad_baseline.json"
    bad_path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    p4 = subprocess.run(args[:-4] + ["--out", str(out2), "--markdown", str(md2),
                                     "--baseline", str(bad_path), "--tolerance", "0.01"],
                        capture_output=True, text=True, encoding="utf-8",
                        cwd=str(ROOT), env=_clean_env(), timeout=180)
    assert p4.returncode == 2, p4.stdout + p4.stderr

    after = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in kb_dir.iterdir() if p.is_file()}
    assert before == after


# ---------------------------------------------------------------- AC4 基线报告

def test_ac4_baseline_report_structure():
    """AC4：版本化基线报告（JSON + Markdown）入库且结构合法。"""
    assert BASELINE_JSON.is_file(), "baseline json missing"
    assert BASELINE_MD.is_file(), "baseline md missing"
    report = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    assert report["spec"] == "19.1"
    assert report["gold_version"]
    assert report["corpus_version"]
    assert report["embed_mode"] in ("fake", "real")
    runs = report["runs"]
    assert len(runs) >= 1
    combos = {(r["backend"], r["rerank"]) for r in runs}
    assert ("sqlite", "off") in combos
    for r in runs:
        assert "skipped" in r
        if not r["skipped"]:
            for key in ("recall@10", "mrr", "ndcg@10", "citation@3"):
                assert key in r["metrics"]
    md = BASELINE_MD.read_text(encoding="utf-8")
    assert "Recall" in md and "MRR" in md and "nDCG" in md
    assert "SQLite" in md


# ---------------------------------------------------------------- AC10 文档回填

def test_ac9_docs_updated():
    """AC9/AC10：PLAN/KB_GUIDE/spec 回填。"""
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    line = [ln for ln in plan.splitlines() if ln.startswith("| 19.1 |")]
    assert line and "✅" in line[0]
    guide = (ROOT / "docs" / "KB_GUIDE.md").read_text(encoding="utf-8")
    assert "eval_kb_retrieval" in guide
    spec = (ROOT / "docs" / "specs" / "19.1-kb-retrieval-eval.md").read_text(
        encoding="utf-8")
    assert "红运行记录" in spec and "待补" not in spec.split("## 6 红运行记录")[1]
