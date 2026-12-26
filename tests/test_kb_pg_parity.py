"""P18.4（spec docs/specs/18.4-kb-pg-backend.md）PG 层验收测试。

覆盖 §5.2：双后端检索一致（AC1）、PG 构建事务原子性与增量范围（AC3）、
SQLite→PG 迁移一致性（AC4）、PG 不可达 fail-fast（AC6）、包工具双后端
citations 一致（AC7）。默认跳过；`RUN_PG_TESTS=1` 且本机有 PostgreSQL
（带 pgvector 扩展）时执行。

隔离方式沿用状态库集成测试：每个用例建独立 schema，连接串 search_path
同时带 public（pgvector 扩展装在 public，否则 vector 类型解析不到）。
"""
import hashlib
import os
import sqlite3
import uuid
from pathlib import Path

import numpy as np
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

DIM = 8
_SCHEMA_NAMES: set[str] = set()

_DOCS = {
    "leave.md": "# 离岗管理\n\n离岗人员需要回收设备并登记，设备回收由行政统一保管。\n",
    "reimburse.md": "# 费用报销\n\n差旅报销需在费用发生后三十日内提交，超期不予受理。\n",
    "asset.md": "# 资产领用\n\n办公设备领用需登记，离岗时须归还设备。\n",
}


# ------------------------------------------------------------------ 环境准备

def _with_schema(url: str, schema: str) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}options=-c%20search_path%3D{schema}%2Cpublic"


def _create_schema(url: str = PG_URL) -> tuple[str, str]:
    import psycopg

    schema = f"pa_kb_test_{uuid.uuid4().hex[:12]}"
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
def kb_pg(monkeypatch):
    """独立 schema 的 PG 索引环境（KB_INDEX_* 指向该 schema）。"""
    url, schema = _create_schema()
    monkeypatch.setenv("KB_INDEX_DATABASE_URL", url)
    monkeypatch.setenv("KB_INDEX_VECTOR_DIM", str(DIM))
    monkeypatch.setenv("EMBED_BACKEND", "local")
    monkeypatch.delenv("KB_INDEX_BACKEND", raising=False)
    return {"url": url, "schema": schema}


def _use_sqlite(monkeypatch):
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")


def _use_pg(monkeypatch):
    monkeypatch.setenv("KB_INDEX_BACKEND", "postgres")


def _embed(texts):
    """确定性伪向量：同一文本恒定同维向量，隔离模型与网络。"""
    out = []
    for text in texts:
        seed = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)
        vec = np.random.default_rng(seed).standard_normal(DIM)
        norm = float(np.linalg.norm(vec)) or 1.0
        out.append((vec / norm).tolist())
    return out


def _make_library(name: str = "demo", docs: dict | None = None) -> Path:
    from server import config

    lib = config.KB_HOME / name
    lib.mkdir(parents=True, exist_ok=True)
    for doc_name, text in (docs or _DOCS).items():
        (lib / doc_name).write_text(text, encoding="utf-8")
    return lib


def _cmp(entries: list[dict]) -> list[tuple]:
    return [(e["doc"], e["heading"]) for e in entries]


# ------------------------------------------------------------------ AC1 一致性

@PG_TEST_MARK
def test_ac1_sqlite_pg_search_parity(kb_pg, monkeypatch):
    """AC1：同语料同查询，双后端 BM25/向量/RRF 顺序与分数一致（浮点容差）。"""
    from server import kb_admin
    from tools import build_kb

    lib = _make_library()
    _use_sqlite(monkeypatch)
    sqlite_stats = build_kb.build(lib, embed_fn=_embed)
    assert (lib / "kb.db").is_file()
    assert sqlite_stats["has_vec"]

    _use_pg(monkeypatch)
    pg_stats = build_kb.build(lib, embed_fn=_embed)
    assert pg_stats["chunks"] == sqlite_stats["chunks"]
    assert pg_stats["terms"] == sqlite_stats["terms"]
    assert pg_stats["has_vec"] == sqlite_stats["has_vec"]

    query = "离岗设备回收"
    _use_sqlite(monkeypatch)
    a = kb_admin.search_preview("demo", query, top_k=5, embed_fn=_embed)
    _use_pg(monkeypatch)
    b = kb_admin.search_preview("demo", query, top_k=5, embed_fn=_embed)

    assert a["mode"] == b["mode"] == "hybrid"
    assert a["terms"] == b["terms"]
    for channel in ("bm25", "vector"):
        assert _cmp(a[channel]) == _cmp(b[channel]), channel
        for x, y in zip(a[channel], b[channel]):
            assert abs(x["score"] - y["score"]) < 1e-4, channel
            assert x["snippet"] == y["snippet"], channel
    assert _cmp(a["fused"]) == _cmp(b["fused"])
    for x, y in zip(a["fused"], b["fused"]):
        assert abs(x["rrf"] - y["rrf"]) < 1e-6
        assert x["bm25_rank"] == y["bm25_rank"]
        assert x["vector_rank"] == y["vector_rank"]


# ------------------------------------------------------- AC3 事务与增量范围

@PG_TEST_MARK
def test_ac3_incremental_only_changed_doc(kb_pg, monkeypatch):
    """AC3：只改一份文档时增量重建，未变文档的分块原样复用。"""
    from server import kb_admin
    from tools import build_kb

    lib = _make_library()
    _use_pg(monkeypatch)
    first = build_kb.build(lib, embed_fn=_embed)
    before = first["chunks"]
    counts = kb_admin.doc_chunk_counts("demo")
    changed_chunks = counts["leave.md"]

    (lib / "leave.md").write_text(
        "# 离岗管理\n\n离岗人员三日内完成设备回收与门禁卡交接。\n",
        encoding="utf-8")
    second = build_kb.build(lib, embed_fn=_embed)
    inc = second["incremental"]
    assert inc["mode"] == "incremental"
    assert inc["updated"] == ["leave.md"]
    assert inc["added"] == [] and inc["deleted"] == []
    assert inc["reused_chunks"] == before - changed_chunks

    after = kb_admin.doc_chunk_counts("demo")
    assert after["reimburse.md"] == counts["reimburse.md"]
    assert after["asset.md"] == counts["asset.md"]
    hit = kb_admin.search_preview("demo", "差旅报销", top_k=3, embed_fn=_embed)
    assert any(e["doc"] == "reimburse.md" for e in hit["fused"])


@PG_TEST_MARK
def test_ac3_failed_build_keeps_previous_index(kb_pg, monkeypatch):
    """AC3：写入失败整事务回滚，旧索引保持可检索。"""
    from server import kb_index_pg
    from tools import build_kb

    lib = _make_library()
    _use_pg(monkeypatch)
    build_kb.build(lib, embed_fn=_embed)

    conn = kb_index_pg.connect()
    try:
        before = kb_index_pg.inspect(conn, "demo")
        assert before["reusable"] and before["n_chunks"] > 0
        bad_vec = [0.1] * (DIM + 3)
        with pytest.raises(Exception):
            kb_index_pg.write_index(
                conn, "demo",
                chunks=[("bad.md", "h", "正文", 2, '{"正文": 1}', bad_vec, None)],
                df={"正文": 1},
                meta={"n_chunks": "1", "avgdl": "2", "has_vec": "1",
                      "dim": str(DIM + 3), "embed_backend": "local",
                      "embed_model": "x", "n_docs": "1", "built_at": "2",
                      "fingerprint_version": "1"},
                fingerprints=[("bad.md", "0" * 64, 4, 2)],
                full=True)
        after = kb_index_pg.inspect(conn, "demo")
        assert after["reusable"]
        assert after["n_chunks"] == before["n_chunks"]
        assert after["n_docs"] == before["n_docs"]
    finally:
        conn.close()


# ------------------------------------------------------------------ AC4 迁移

@PG_TEST_MARK
def test_ac4_migrate_sqlite_to_pg_parity(kb_pg, monkeypatch):
    """AC4：路径 B 搬迁后 chunk/df/meta 与检索结果和 SQLite 一致。"""
    from server import kb_admin, kb_index_pg
    from tools import build_kb, migrate_kb_pg

    lib = _make_library()
    _use_sqlite(monkeypatch)
    sqlite_stats = build_kb.build(lib, embed_fn=_embed)
    sqlite_meta = kb_admin._read_meta(lib / "kb.db")

    pre = migrate_kb_pg.precheck(lib)
    assert pre["ok"], pre["reasons"]
    conn = kb_index_pg.connect(kb_pg["url"])
    try:
        out = migrate_kb_pg.migrate_library(lib, conn)
        assert out["ok"] and out["migrated"], out
        pg_meta = kb_index_pg.read_meta(conn, "demo")
    finally:
        conn.close()
    assert int(pg_meta["n_chunks"]) == sqlite_meta["n_chunks"] == sqlite_stats["chunks"]
    assert int(pg_meta["n_docs"]) == sqlite_meta["n_docs"]
    assert int(pg_meta["dim"]) == sqlite_meta["dim"]
    assert pg_meta["has_vec"] == ("1" if sqlite_meta["has_vec"] else "0")

    query = "离岗设备回收"
    _use_sqlite(monkeypatch)
    a = kb_admin.search_preview("demo", query, top_k=5, embed_fn=_embed)
    _use_pg(monkeypatch)
    b = kb_admin.search_preview("demo", query, top_k=5, embed_fn=_embed)
    assert _cmp(a["fused"]) == _cmp(b["fused"])
    assert _cmp(a["bm25"]) == _cmp(b["bm25"])
    assert _cmp(a["vector"]) == _cmp(b["vector"])


@PG_TEST_MARK
def test_ac4_migrate_dry_run_and_precheck(kb_pg, monkeypatch):
    """AC4：--dry-run 不写库；脏库（fingerprint_version 不符）拒搬。"""
    from server import kb_index_pg
    from tools import build_kb, migrate_kb_pg

    lib = _make_library()
    _use_sqlite(monkeypatch)
    build_kb.build(lib, embed_fn=_embed)

    conn = kb_index_pg.connect(kb_pg["url"])
    try:
        out = migrate_kb_pg.migrate_library(lib, conn, dry_run=True)
        assert out["ok"] and not out["migrated"], out
        assert kb_index_pg.read_meta(conn, "demo") == {}
        assert kb_index_pg.inspect(conn, "demo")["reason"] == "no_index"
    finally:
        conn.close()

    db = lib / "kb.db"
    raw = sqlite3.connect(str(db))
    try:
        raw.execute("UPDATE meta SET value = '0' WHERE key = 'fingerprint_version'")
        raw.commit()
    finally:
        raw.close()
    pre = migrate_kb_pg.precheck(lib)
    assert not pre["ok"]
    assert any("fingerprint_version" in r for r in pre["reasons"]), pre["reasons"]
    conn = kb_index_pg.connect(kb_pg["url"])
    try:
        out = migrate_kb_pg.migrate_library(lib, conn)
    finally:
        conn.close()
    assert not out["ok"] and not out["migrated"]


# ------------------------------------------------------- AC6 故障注入不回退

@PG_TEST_MARK
def test_ac6_pg_down_during_search_no_fallback(kb_pg, monkeypatch):
    """AC6：进入 PG 模式后库不可达必须 fail-fast，不得偷偷回退读 kb.db。"""
    from server import kb_admin
    from tools import build_kb

    lib = _make_library()
    _use_sqlite(monkeypatch)
    build_kb.build(lib, embed_fn=_embed)
    assert (lib / "kb.db").is_file()

    _use_pg(monkeypatch)
    monkeypatch.setenv("KB_INDEX_DATABASE_URL",
                       "postgresql://nobody:nobody@127.0.0.1:1/absent")
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.search_preview("demo", "离岗", top_k=3, embed_fn=_embed)
    assert "不可用" in str(exc.value)


# ------------------------------------------------------ AC7 包工具双后端一致

def _sources(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("【来源：")]


@PG_TEST_MARK
def test_ac7_pack_tool_parity(kb_pg, monkeypatch):
    """AC7：包检索工具在 PG 与 SQLite 两种后端输出相同 citations。"""
    import importlib.util
    import sys

    from tools import build_kb

    lib = _make_library("hr")
    monkeypatch.setenv("KB_HR_DIR", str(lib))
    _use_sqlite(monkeypatch)
    build_kb.build(lib, embed_fn=_embed)
    _use_pg(monkeypatch)
    build_kb.build(lib, embed_fn=_embed)

    sys.path.insert(0, str(ROOT / "server"))
    path = ROOT / "packs" / "kb-demo" / "tools" / "search_hr_knowledge.py"
    spec = importlib.util.spec_from_file_location("search_hr_knowledge_parity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._embed_texts = lambda texts: _embed(list(texts))
    module._embed_openai = lambda texts: _embed(list(texts))

    _use_sqlite(monkeypatch)
    a = module.search_hr_knowledge("离岗设备回收")
    _use_pg(monkeypatch)
    b = module.search_hr_knowledge("离岗设备回收")
    assert _sources(a) == _sources(b) and _sources(a)
    assert a.split("<kb-citations>")[0] == b.split("<kb-citations>")[0]
