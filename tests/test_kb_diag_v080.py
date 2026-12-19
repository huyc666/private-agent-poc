"""知识库诊断与批量运维（v0.80，PLAN P15）测试。

覆盖：检索预览的双通道打分与 RRF 融合、文档分块明细与计数、ZIP 批量导入的
安全约束（穿越/符号链接/条目数/总量/重名/覆盖/系统文件）、新增管理端点的
鉴权与审计、控制台诊断卡与文档记录。
"""
import io
import sqlite3
import zipfile
from pathlib import Path

import numpy as np
import pytest

from server import audit, auth, config, kb_admin, packs
from tools import build_kb

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"
MAIN_JS = ROOT / "web" / "assets" / "console" / "main.js"

DOC = (
    "# 考勤制度\n\n迟到三次扣绩效，早退按半天事假计。\n\n"
    "# 请假制度\n\n年假五天，需提前三个工作日申请。\n\n"
    "# 加班调休\n\n加班满四小时可申请调休半天。\n"
)


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    """默认不加载 fastembed 模型：索引与查询都走纯 BM25（确定性、零网络）。"""
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)


def _write_pack(name: str, extra: str, *, tools: list[str] | None = None) -> Path:
    pack_dir = config.PACKS_DIR / name
    (pack_dir / "tools").mkdir(parents=True, exist_ok=True)
    for tool in tools or []:
        (pack_dir / "tools" / tool).write_text("def run():\n    return 'ok'\n",
                                                encoding="utf-8")
    manifest = (f"name: {name}\nversion: 1.0.0\ncore_version: \">=0.12.0\"\n"
                + extra)
    if tools:
        manifest += "tools:\n" + "".join(f"  - tools/{t}\n" for t in tools)
    (pack_dir / "pack.yaml").write_text(manifest, encoding="utf-8")
    packs.invalidate_scan_cache()
    return pack_dir


def _hr_pack() -> Path:
    return _write_pack("kb-demo",
                       "knowledge_bases: [hr]\nallowed_departments: [hr]\n",
                       tools=["search_hr_knowledge.py"])


def _make_kb(name: str = "hr", docs: dict[str, str] | None = None) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in (docs or {}).items():
        (kb_dir / doc).write_text(text, encoding="utf-8")
    return kb_dir


def _indexed_kb(name: str = "hr") -> Path:
    kb_dir = _make_kb(name, {"制度.md": DOC})
    build_kb.build(kb_dir)
    return kb_dir


def _admin_client(client_factory):
    key = auth.add_user("kbroot", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ---------------------------------------------------------------- 检索预览

def test_search_preview_bm25_channel_and_rrf():
    _indexed_kb()
    data = kb_admin.search_preview("hr", "年假几天")
    assert data["kb"] == "hr" and data["query"] == "年假几天"
    assert data["terms"], "查询应被分词"
    assert data["has_vec"] is False
    assert data["mode"] == "bm25"
    assert data["vector"] == []
    assert data["bm25"], "BM25 通道应命中"
    top = data["bm25"][0]
    assert top["rank"] == 1 and top["score"] > 0
    assert "请假" in top["heading"]
    assert top["anchor"] and top["anchor"]["kind"]
    fused = data["fused"][0]
    assert fused["doc"] == top["doc"]
    assert fused["bm25_rank"] == 1 and fused["vector_rank"] is None
    assert fused["rrf"] == round(1.0 / 61, 6)
    assert data["elapsed_ms"] >= 0


def _plant_vectors(kb_dir: Path) -> None:
    """给索引塞 4 维假向量：含「年假」的块指向查询向量方向。"""
    conn = sqlite3.connect(str(kb_dir / "kb.db"))
    try:
        rows = conn.execute("SELECT rowid, content FROM chunks").fetchall()
        for rowid, content in rows:
            vec = ([1.0, 0.0, 0.0, 0.0] if "年假" in content
                   else [0.0, 1.0, 0.0, 0.0])
            conn.execute("UPDATE chunks SET vec = ? WHERE rowid = ?",
                         (np.asarray(vec, dtype="<f4").tobytes(), rowid))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('has_vec', '1')")
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('dim', '4')")
        conn.commit()
    finally:
        conn.close()


def test_search_preview_vector_channel_and_fusion():
    kb_dir = _indexed_kb()
    _plant_vectors(kb_dir)
    data = kb_admin.search_preview(
        "hr", "年假", embed_fn=lambda texts: [[1.0, 0.0, 0.0, 0.0]])
    assert data["has_vec"] is True
    assert data["mode"] == "hybrid"
    assert data["vector"] and data["vector"][0]["score"] == pytest.approx(1.0)
    top = data["fused"][0]
    assert top["bm25_rank"] == 1 and top["vector_rank"] == 1
    assert top["rrf"] == round(2.0 / 61, 6)
    assert data["vector_error"] is None


def test_search_preview_vector_failure_degrades_to_bm25():
    kb_dir = _indexed_kb()
    _plant_vectors(kb_dir)

    def boom(_texts):
        raise RuntimeError("embedding offline")

    data = kb_admin.search_preview("hr", "年假", embed_fn=boom)
    assert data["mode"] == "bm25"
    assert "RuntimeError" in data["vector_error"]
    assert data["bm25"], "向量失败不应影响 BM25 通道"


def test_search_preview_validation():
    _indexed_kb()
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.search_preview("nope", "年假")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.search_preview("hr", "   ")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.search_preview("hr", "年假" * 300)
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.search_preview("hr", "!!!")
    _make_kb("bare")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.search_preview("bare", "年假")


# ---------------------------------------------------------------- 分块明细

def test_doc_chunk_counts_and_doc_chunks():
    _indexed_kb()
    counts = kb_admin.doc_chunk_counts("hr")
    assert counts.get("制度.md", 0) >= 1
    data = kb_admin.doc_chunks("hr", "制度.md")
    assert data["total"] == counts["制度.md"]
    assert len(data["chunks"]) == data["total"]
    first = data["chunks"][0]
    assert first["heading"] and first["content"]
    assert first["chars"] == len(first["content"])
    assert first["dl"] > 0 and first["anchor"]["kind"]
    assert first["has_vec"] is False
    page = kb_admin.doc_chunks("hr", "制度.md", offset=1, limit=1)
    assert page["offset"] == 1 and len(page["chunks"]) == 1
    assert page["chunks"][0]["i"] == 1
    assert page["chunks"][0]["rowid"] != first["rowid"]
    _make_kb("bare")
    assert kb_admin.doc_chunk_counts("bare") == {}


def test_doc_chunks_errors():
    _make_kb("bare")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.doc_chunks("bare", "x.md")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.doc_chunks("nope", "x.md")
    _indexed_kb()
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.doc_chunks("hr", "")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.doc_chunks("hr", "不存在.md")


def test_list_libraries_reports_doc_chunk_counts():
    _indexed_kb()
    lib = {x["name"]: x for x in kb_admin.list_libraries()["libraries"]}["hr"]
    assert lib["docs"][0]["name"] == "制度.md"
    assert lib["docs"][0]["chunks"] >= 1
    _make_kb("bare", {"x.md": "内容\n"})
    lib = {x["name"]: x for x in kb_admin.list_libraries()["libraries"]}["bare"]
    assert lib["docs"][0]["chunks"] == 0


# ---------------------------------------------------------------- ZIP 导入

def test_import_zip_happy_path_with_subdir_and_skips():
    _make_kb("hr")
    data = _zip({
        "制度/考勤.md": "# 考勤\n\n迟到三次扣绩效。\n".encode("utf-8"),
        "制度/请假.txt": "年假五天。".encode("utf-8"),
        "__MACOSX/._考勤.md": b"junk",
        "readme.exe": b"MZ",
        ".DS_Store": b"x",
    })
    result = kb_admin.import_zip("hr", "batch.zip", data)
    assert {i["name"] for i in result["imported"]} == {"考勤.md", "请假.txt"}
    assert result["conflicts"] == []
    assert result["bytes"] > 0
    assert (config.KB_HOME / "hr" / "考勤.md").is_file()
    reasons = {s["name"]: s["reason"] for s in result["skipped"]}
    assert reasons["readme.exe"] == "不支持的文件类型"
    assert "__MACOSX/._考勤.md" in reasons
    assert ".DS_Store" in reasons


def test_import_zip_conflicts_and_overwrite():
    _make_kb("hr", {"考勤.md": "旧内容\n"})
    data = _zip({"考勤.md": "# 考勤\n\n新内容。\n".encode("utf-8")})
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "batch.zip", data)
    assert "同名" in str(exc.value)
    assert (config.KB_HOME / "hr" / "考勤.md").read_text(encoding="utf-8") == "旧内容\n"
    result = kb_admin.import_zip("hr", "batch.zip", data, overwrite=True)
    assert [i["name"] for i in result["imported"]] == ["考勤.md"]
    assert "新内容" in (config.KB_HOME / "hr" / "考勤.md").read_text(encoding="utf-8")


def test_import_zip_rejects_traversal_depth_and_symlink():
    _make_kb("hr")
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip", _zip({"../escape.md": b"x"}))
    assert "穿越" in str(exc.value)
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip", _zip({"a/b/c.md": b"x"}))
    assert "层级过深" in str(exc.value)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link.md")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip", buf.getvalue())
    assert "符号链接" in str(exc.value)
    assert not (config.KB_HOME / "escape.md").exists()


def test_import_zip_limits_and_bad_input():
    _make_kb("hr")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.import_zip("nope", "b.zip", b"x")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.import_zip("hr", "b.zip", b"")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.import_zip("hr", "b.zip", b"not a zip")
    too_many = {f"d{i}.md": b"x" for i in range(kb_admin.MAX_IMPORT_ENTRIES + 1)}
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip", _zip(too_many))
    assert "条目过多" in str(exc.value)
    # 压缩包体积超限（校验发生在解压之前）
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip",
                            b"PK\x03\x04" + b"\0" * kb_admin.MAX_IMPORT_BYTES)
    assert "超过上限" in str(exc.value)
    with pytest.raises(kb_admin.KbAdminError) as exc:
        kb_admin.import_zip("hr", "b.zip", _zip({"a.exe": b"x", "b.zip": b"x"}))
    assert "没有可导入" in str(exc.value)


def test_import_zip_dedupes_same_basename():
    _make_kb("hr")
    data = _zip({"a/制度.md": "# 甲\n\n内容甲。\n".encode("utf-8"),
                 "b/制度.md": "# 乙\n\n内容乙。\n".encode("utf-8")})
    result = kb_admin.import_zip("hr", "b.zip", data)
    assert len(result["imported"]) == 1
    assert result["skipped"][0]["reason"].startswith("包内重名")


# ---------------------------------------------------------------- 端点

def test_diag_endpoints_require_admin(client_factory):
    user_key = auth.add_user("plain", role="user")
    c = client_factory()
    assert c.get("/api/admin/kb/hr/search?q=x").status_code == 401
    c.headers.update({"Authorization": f"Bearer {user_key}"})
    assert c.get("/api/admin/kb/hr/search?q=x").status_code == 403
    assert c.get("/api/admin/kb/hr/chunks?doc=a.md").status_code == 403
    assert c.post("/api/admin/kb/hr/import", content=b"x").status_code == 403


def test_diag_endpoints_full_flow(client_factory):
    _hr_pack()
    c = _admin_client(client_factory)
    c.post("/api/admin/kb", json={"name": "hr"})
    r = c.post("/api/admin/kb/hr/import?overwrite=0",
               content=_zip({"a.md": DOC.encode("utf-8")}))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["imported"][0]["name"] == "a.md"
    assert body["rebuild"]["docs"] == 1

    r = c.get("/api/admin/kb/hr/search?q=年假&top_k=3")
    assert r.status_code == 200, r.text
    assert r.json()["fused"], r.text
    assert r.json()["mode"] == "bm25"

    r = c.get("/api/admin/kb/hr/chunks?doc=a.md&limit=2")
    assert r.status_code == 200, r.text
    assert r.json()["total"] >= 1
    assert c.get("/api/admin/kb/hr/chunks?doc=none.md").status_code == 400
    assert c.get("/api/admin/kb/nope/search?q=年假").status_code == 404
    assert c.post("/api/admin/kb/nope/import", content=b"x").status_code == 404

    actions = {row["action"] for row in audit.query(limit=100)}
    assert "知识库批量导入" in actions
    assert "重建知识库索引" in actions


def test_import_endpoint_rejects_bad_zip(client_factory):
    c = _admin_client(client_factory)
    c.post("/api/admin/kb", json={"name": "hr"})
    assert c.post("/api/admin/kb/hr/import", content=b"not a zip").status_code == 400


# ---------------------------------------------------------------- 控制台

def test_console_has_kb_diag_cards():
    html = CONSOLE.read_text(encoding="utf-8")
    for element_id in ("kbSearchQ", "kbSearchBtn", "kbSearchResult", "kbSearchMode",
                       "kbSearchRows", "kbSearchTopK",
                       "kbImportFile", "kbImportBtn",
                       "kbImportOverwrite", "kbImportResult", "kbChunkMask",
                       "kbChunkOk", "kbChunkTitle", "kbChunkBody", "kbChunkMeta"):
        assert f'id="{element_id}"' in html, element_id
    js = MAIN_JS.read_text(encoding="utf-8")
    for marker in ("/search?", "/chunks?", "/import?",
                   "function kbSearch(", "function kbShowChunks(",
                   "function kbImport(", "function renderKbSearch("):
        assert marker in js, marker


# ---------------------------------------------------------------- 文档

def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_docs_record_v080():
    guide = _read("docs/KB_GUIDE.md")
    for marker in ("/api/admin/kb/{name}/search", "/api/admin/kb/{name}/chunks",
                   "/api/admin/kb/{name}/import", "RRF", "ZIP 批量导入",
                   "MAX_IMPORT_ENTRIES", "符号链接"):
        assert marker in guide, marker
    console = _read("docs/CONSOLE_GUIDE.md")
    assert "检索预览" in console and "分块" in console
    plan = _read("docs/PLAN.md")
    assert "## P15" in plan and "15.1" in plan
    assert "**版本：v0.80**" in _read("README.md")
