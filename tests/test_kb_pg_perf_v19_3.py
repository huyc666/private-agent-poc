"""P19.3（spec docs/specs/19.3-kb-pg-perf.md）PG 检索性能与容量口径验收测试。"""
import ast
import os
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PG_URL = os.environ.get(
    "PG_URL",
    "postgresql://postgres:postgres@127.0.0.1:5432/agent_poc",
)
PG_TEST_MARK = pytest.mark.skipif(
    os.environ.get("RUN_PG_TESTS") != "1",
    reason="PostgreSQL 集成测试：设 RUN_PG_TESTS=1 并启动带 pgvector 的 PostgreSQL",
)
INDEX_PG = ROOT / "server" / "kb_index_pg.py"
PACK_TOOLS = (
    ROOT / "packs" / "core-knowledge" / "tools" / "search_common_knowledge.py",
    ROOT / "packs" / "kb-demo" / "tools" / "search_hr_knowledge.py",
    ROOT / "packs" / "kb-finance-demo" / "tools" / "search_finance_knowledge.py",
)

_SCHEMA_NAMES: set[str] = set()


def _mod():
    from server import kb_index_pg

    return kb_index_pg


def _func_source(path: Path, name: str) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    target = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(source, target) or ""


def _with_schema(url: str, schema: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}options=-c%20search_path%3D{schema}%2Cpublic"


def _create_schema(url: str = PG_URL) -> tuple[str, str]:
    import psycopg

    schema = f"pa_kb19_3_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
    _SCHEMA_NAMES.add(schema)
    return _with_schema(url, schema), schema


@pytest.fixture(scope="session", autouse=True)
def _cleanup_schemas():
    yield
    import psycopg

    for name in sorted(_SCHEMA_NAMES):
        try:
            with psycopg.connect(PG_URL, autocommit=True) as conn:
                conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
        except Exception:  # noqa: BLE001 - 清理尽力而为
            pass
    _SCHEMA_NAMES.clear()


@pytest.fixture
def pg_env(monkeypatch):
    url, schema = _create_schema()
    monkeypatch.setenv("KB_INDEX_DATABASE_URL", url)
    monkeypatch.setenv("KB_INDEX_VECTOR_DIM", "8")
    monkeypatch.setenv("KB_INDEX_BACKEND", "postgres")
    monkeypatch.setenv("EMBED_BACKEND", "openai")
    monkeypatch.setenv("EMBED_API_BASE", "")
    monkeypatch.delenv("KB_INDEX_HNSW_EF_SEARCH", raising=False)
    return {"url": url, "schema": schema}


def _chunks():
    return [
        ("a.md", "采购", "采购采购合同", 6,
         '{"采购": 2, "合同": 1}', None, None),
        ("b.md", "预算", "采购预算预算预算", 8,
         '{"采购": 1, "预算": 3}', None, None),
        ("c.md", "报销", "报销报销差旅", 6,
         '{"报销": 2, "差旅": 1}', None, None),
    ]


def _meta(n_chunks=3, avgdl="6.666666666666667"):
    return {"n_chunks": str(n_chunks), "avgdl": avgdl, "has_vec": "0",
            "dim": "0", "embed_backend": "local", "embed_model": "x",
            "n_docs": "3", "built_at": "100", "fingerprint_version": "1"}


def _fps(*docs):
    base = {"a.md": 1, "b.md": 2, "c.md": 3}
    return [(d, "0" * 63 + str(base.get(d, 9)), 10, 100) for d in docs]


# ------------------------------------------------------------------ AC1/AC4 向量

def test_ac1_pg_vector_sql_shape():
    body = _func_source(INDEX_PG, "vector_candidates")
    assert "vec::text" not in body
    assert "ORDER BY vec <#> %s::vector, id" not in body
    assert "ORDER BY vec <#> %s::vector LIMIT" in body


def test_ac1_hnsw_ef_search_config(monkeypatch):
    mod = _mod()
    monkeypatch.delenv("KB_INDEX_HNSW_EF_SEARCH", raising=False)
    assert mod.HNSW_EF_SEARCH_DEFAULT == 100
    assert mod.hnsw_ef_search() == 100
    monkeypatch.setenv("KB_INDEX_HNSW_EF_SEARCH", "64")
    assert mod.hnsw_ef_search() == 64
    for bad in ("0", "-5", "abc", "1.5"):
        monkeypatch.setenv("KB_INDEX_HNSW_EF_SEARCH", bad)
        with pytest.raises(mod.KbIndexConfigError):
            mod.hnsw_ef_search()


@PG_TEST_MARK
def test_ac4_vector_candidates_returns_ids_and_distance(pg_env):
    mod = _mod()
    conn = mod.connect(pg_env["url"])
    try:
        mod.ensure_schema(conn, 8)
        chunks = [
            ("a.md", "h", "甲", 1, '{"甲": 1}', [1.0, 0, 0, 0, 0, 0, 0, 0], None),
            ("b.md", "h", "乙", 1, '{"乙": 1}', [0.1, 0.9, 0, 0, 0, 0, 0, 0], None),
            ("c.md", "h", "丙", 1, '{"丙": 1}', [0.0, 0, 1, 0, 0, 0, 0, 0], None),
        ]
        mod.write_index(
            conn, "demo", chunks=chunks, df={"甲": 1, "乙": 1, "丙": 1},
            meta={"n_chunks": "3", "avgdl": "1", "has_vec": "1", "dim": "8",
                  "embed_backend": "local", "embed_model": "x", "n_docs": "3",
                  "built_at": "1", "fingerprint_version": "1"},
            fingerprints=_fps("a.md", "b.md", "c.md"), full=True)
        rows = mod.vector_candidates(conn, "demo", [1.0, 0, 0, 0, 0, 0, 0, 0], 2)
        assert [r["doc"] for r in rows] == ["a.md", "b.md"]
        assert all("vec" not in r for r in rows)
        assert rows[0]["distance"] <= rows[1]["distance"]
        assert mod.connect(pg_env["url"]).execute("SHOW hnsw.ef_search").fetchone()[0] == "100"
        mod.set_hnsw_ef_search(conn, 64)
        assert conn.execute("SHOW hnsw.ef_search").fetchone()[0] == "64"
        with pytest.raises(mod.KbIndexConfigError):
            mod.set_hnsw_ef_search(conn, 0)
    finally:
        conn.close()


# ------------------------------------------------------------------ AC2 BM25 下推

def test_ac2_postings_ddl():
    mod = _mod()
    sql = mod.ddl()
    assert "kb_postings" in sql
    assert "PRIMARY KEY (kb, term, chunk_id)" in sql
    assert mod.INDEX_FORMAT == "2"
    assert "DELETE FROM kb_postings" in INDEX_PG.read_text(encoding="utf-8")


@PG_TEST_MARK
def test_ac2_postings_write_incremental_and_inspect(pg_env):
    mod = _mod()
    conn = mod.connect(pg_env["url"])
    try:
        mod.ensure_schema(conn, 8)
        mod.write_index(conn, "demo", chunks=_chunks(),
                        df={"采购": 2, "合同": 1, "预算": 1, "报销": 1, "差旅": 1},
                        meta=_meta(), fingerprints=_fps("a.md", "b.md", "c.md"),
                        full=True)
        meta = mod.read_meta(conn, "demo")
        assert meta.get("index_format") == "2"
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM kb_postings WHERE kb = 'demo'")
            n_rows = cur.fetchone()[0]
            cur.execute(
                "SELECT COUNT(*) FROM kb_postings WHERE kb='demo' AND chunk_id IN "
                "(SELECT id FROM kb_chunks WHERE kb='demo' AND doc='c.md')")
            n_c = cur.fetchone()[0]
        conn.commit()
        assert n_rows == 6
        assert n_c == 2

        with conn.cursor() as cur:
            cur.execute("DELETE FROM kb_meta WHERE kb='demo' AND key='index_format'")
        conn.commit()
        info = mod.inspect(conn, "demo")
        assert not info["reusable"]
        assert info["reason"] == "index_format_mismatch"

        mod.write_index(conn, "demo", chunks=[_chunks()[1]],
                        df={"采购": 1, "预算": 3},
                        meta=_meta(n_chunks=2, avgdl="7"),
                        fingerprints=_fps("b.md"), full=False,
                        removed_docs=["c.md"], reset_df=True)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT c.doc, COUNT(*) FROM kb_postings p "
                "JOIN kb_chunks c ON c.id = p.chunk_id WHERE p.kb='demo' "
                "GROUP BY c.doc ORDER BY c.doc")
            counts = dict(cur.fetchall())
        conn.commit()
        assert counts == {"a.md": 2, "b.md": 2}
        assert mod.read_meta(conn, "demo").get("index_format") == "2"
    finally:
        conn.close()


@PG_TEST_MARK
def test_ac2_bm25_scores_sql_parity(pg_env):
    import math

    mod = _mod()
    conn = mod.connect(pg_env["url"])
    try:
        mod.ensure_schema(conn, 8)
        chunks = _chunks()
        df = {"采购": 2, "合同": 1, "预算": 1, "报销": 1, "差旅": 1}
        meta = _meta()
        mod.write_index(conn, "demo", chunks=chunks, df=df, meta=meta,
                        fingerprints=_fps("a.md", "b.md", "c.md"), full=True)
        terms = ["采购", "合同", "预算"]
        n_chunks = 3
        avgdl = float(meta["avgdl"])
        idf = {t: math.log((n_chunks - df[t] + 0.5) / (df[t] + 0.5) + 1.0)
               for t in terms if t in df}
        rows = mod.bm25_scores(conn, "demo", terms, idf, 10)
        # Python 同式复算
        k1, b = 1.5, 0.75
        expected = []
        for doc, _heading, _content, dl, tf_json, _vec, _anchor in chunks:
            import json
            tf = json.loads(tf_json)
            score = 0.0
            for t in terms:
                if t not in tf or t not in idf:
                    continue
                score += idf[t] * tf[t] * (k1 + 1) / (
                    tf[t] + k1 * (1 - b + b * dl / avgdl))
            if score > 0:
                expected.append((doc, score))
        expected.sort(key=lambda x: -x[1])
        assert [r["doc"] for r in rows] == [d for d, _ in expected]
        for row, (_d, score) in zip(rows, expected):
            assert abs(row["score"] - score) < 1e-9
        assert all(set(r) >= {"id", "doc", "heading", "content", "anchor", "score"}
                   for r in rows)
    finally:
        conn.close()


def test_ac2_preview_uses_sql_pushdown(monkeypatch):
    from server import kb_admin, kb_index_pg

    calls = {"scores": 0, "legacy": 0}

    class _Conn:
        def close(self):
            pass

    def fake_scores(conn, kb, terms, idf, limit):
        calls["scores"] += 1
        return [{"id": 1, "doc": "a.md", "heading": "h", "content": "采购内容",
                 "anchor": None, "score": 1.5}]

    def fake_legacy(conn, kb, terms, limit=None):
        calls["legacy"] += 1
        return []

    monkeypatch.setattr(kb_admin.retrieval, "_pg_connect", lambda: _Conn())
    monkeypatch.setattr(kb_index_pg, "bm25_scores", fake_scores)
    monkeypatch.setattr(kb_index_pg, "bm25_candidates", fake_legacy)
    monkeypatch.setattr(kb_index_pg, "read_meta",
                        lambda conn, kb: {"has_vec": "0", "n_chunks": "1",
                                          "avgdl": "2", "index_format": "2"})
    monkeypatch.setattr(kb_index_pg, "read_df", lambda conn, kb, terms: {"采购": 1})
    bm25, _vec, _err, _has_vec, content = kb_admin._preview_channels_pg(
        "demo", "采购", ["采购"], 5, lambda texts: [[0.0] * 8])
    assert calls == {"scores": 1, "legacy": 0}
    assert bm25[0]["doc"] == "a.md" and content[1] == "采购内容"

    monkeypatch.setattr(kb_index_pg, "read_meta",
                        lambda conn, kb: {"has_vec": "0", "n_chunks": "1",
                                          "avgdl": "2"})
    kb_admin._preview_channels_pg(
        "demo", "采购", ["采购"], 5, lambda texts: [[0.0] * 8])
    assert calls == {"scores": 1, "legacy": 1}


def test_ac2_pack_tools_use_postings():
    for path in PACK_TOOLS:
        source = path.read_text(encoding="utf-8")
        assert "bm25_scores" in source, path
        assert "index_format" in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] != "server", f"包工具不得导入 server：{name}"


# ------------------------------------------------------------------ AC5/AC8 容量

def _row(backend, docs, p95, index_seconds=10.0):
    return {"backend": backend, "docs": docs, "chunks": docs * 30,
            "index_seconds": index_seconds, "index_bytes": 1,
            "query": {"p50_ms": p95, "p95_ms": p95}}


def test_ac5_suggest_none_when_no_tier_qualifies():
    from tools import kb_capacity_probe as probe_mod

    results = [_row("sqlite", 100, 480.0), _row("sqlite", 300, 1300.0),
               _row("postgres", 100, 610.0),
               _row("postgres", 300, 1200.0)]
    suggest = probe_mod._suggest(results)
    assert suggest["sqlite"] is None and suggest["postgres"] is None
    md = probe_mod._render_markdown(results, suggest)
    assert "无达标档位" in md
    assert "改用 PG 后端" not in md
    assert "不超过 **100** 篇" not in md


def test_ac5_markdown_per_backend_hint():
    from tools import kb_capacity_probe as probe_mod

    results = [_row("sqlite", 100, 120.0), _row("sqlite", 300, 500.0),
               _row("postgres", 100, 100.0),
               _row("postgres", 300, 200.0)]
    suggest = probe_mod._suggest(results)
    assert suggest == {"sqlite": 100, "postgres": 300}
    md = probe_mod._render_markdown(results, suggest)
    sqlite_line = next(line for line in md.splitlines()
                       if line.startswith("- sqlite："))
    pg_line = next(line for line in md.splitlines()
                   if line.startswith("- postgres："))
    assert "评估切换 PG 后端" in sqlite_line
    assert "改用 PG 后端" not in pg_line
    assert "**300**" in pg_line and "**100**" in sqlite_line


def test_ac8_capacity_probe_label_and_ef_args(capsys):
    from tools import kb_capacity_probe as probe_mod

    with pytest.raises(SystemExit):
        probe_mod.main(["--help"])
    out = capsys.readouterr().out
    assert "--label" in out
    assert "--ef-search" in out
    source = (ROOT / "tools" / "kb_capacity_probe.py").read_text(encoding="utf-8")
    assert "hnsw_recall" in source
    assert "sql_bm25" in source
    assert "recall_at_k" in source


# ------------------------------------------------------------------ AC9 报告与文档

def test_ac9_report_19_3_artifacts():
    import json

    base = ROOT / "docs" / "reviews"
    report_json = base / "2026-12-26-plan-19.3-kb-capacity.json"
    report_md = base / "2026-12-26-plan-19.3-kb-capacity.md"
    assert report_json.is_file(), "缺少 19.3 容量报告 JSON"
    assert report_md.is_file(), "缺少 19.3 容量报告 Markdown"
    payload = json.loads(report_json.read_text(encoding="utf-8"))
    assert payload.get("label") == "19.3"
    assert payload.get("results")
    assert "suggest" in payload
    assert any("bench" in r and "hnsw_recall" in r["bench"]
               and "sql_bm25" in r["bench"] for r in payload["results"])
    md = report_md.read_text(encoding="utf-8")
    for frag in ("19.3", "对照", "选型"):
        assert frag in md, f"报告缺少 {frag}"
    assert ("无达标档位" in md) or ("建议单库文档数不超过" in md)
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    line = next((l for l in plan.splitlines() if l.startswith("| 19.3 |")), "")
    assert "✅" in line, "PLAN 19.3 未标记完成"
