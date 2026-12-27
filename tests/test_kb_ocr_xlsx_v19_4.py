"""PLAN 19.4：扫描件离线 OCR 与表格结构保留（v0.92）。"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_kb, kb_parsers


@pytest.fixture(autouse=True)
def _kb_ocr_env(monkeypatch):
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")
    monkeypatch.setenv("KB_OCR_ENABLED", "1")
    monkeypatch.setenv("KB_OCR_MIN_CONFIDENCE", "0.60")
    monkeypatch.setenv("KB_OCR_MAX_PAGES", "50")
    monkeypatch.setenv("KB_OCR_RENDER_SCALE", "2.0")
    monkeypatch.delenv("KB_OCR_MODEL_DIR", raising=False)


def _mk_pdf(path: Path, pages_text: list[str]) -> Path:
    from tests.test_kb_ingestion import _mk_pdf as make_pdf
    make_pdf(path, pages_text)
    return path


def _fake_pdf_ocr(monkeypatch, responses, *, rendered=None):
    """替换 PDF 渲染与 OCR；responses 为按调用顺序消费的 (text, confidence)。"""
    from PIL import Image

    queue = list(responses)
    calls = {"render": [], "ocr": 0}

    def render(path, page_no, scale):
        calls["render"].append((int(page_no), float(scale)))
        if rendered is not None:
            rendered.append(int(page_no))
        return Image.new("RGB", (16, 16), "white")

    def ocr(image):
        calls["ocr"] += 1
        if not queue:
            raise AssertionError("fake OCR responses exhausted")
        return queue.pop(0)

    monkeypatch.setattr(kb_parsers, "_render_pdf_page", render)
    monkeypatch.setattr(kb_parsers, "_ocr_page_image", ocr)
    return calls


def _make_xlsx(path: Path) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "假期额度"
    ws.append(["部门", "假别", "天数"])
    ws.append(["研发部", "年假", 5])
    ws.append(["研发部", "病假", 10])
    ws.merge_cells("A2:A3")
    wb.save(path)
    return path


def test_ac01_scanned_pdf_fake_ocr(tmp_path, monkeypatch):
    pdf = _mk_pdf(tmp_path / "scan.pdf", [""])
    calls = _fake_pdf_ocr(
        monkeypatch, [("年假五天带薪", 0.95), ("年假五天带薪", 0.95)])
    res = kb_parsers.parse_document_report(pdf)
    assert "## 第1页" in res.text
    assert "年假五天带薪" in res.text
    assert res.warnings == []
    assert calls["ocr"] == 1
    assert calls["render"] == [(1, 2.0)]
    lines = res.text.splitlines()
    assert len(lines) == len(res.anchors)
    content_idx = lines.index("年假五天带薪")
    assert res.anchors[content_idx] == {"kind": "page", "a": 1}
    text, anchors = kb_parsers.parse_document(pdf)
    assert text == res.text and anchors == res.anchors


def test_ac02_scanned_pdf_build_searchable(tmp_path, monkeypatch):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    _mk_pdf(kb_dir / "scan.pdf", [""])
    _fake_pdf_ocr(monkeypatch, [("年假五天带薪", 0.95)])
    stats = build_kb.build(kb_dir, embed_fn=None)
    assert stats["docs"] == 1
    assert stats["failed"] == []
    assert "warnings" in stats and stats["warnings"] == []
    conn = sqlite3.connect(kb_dir / "kb.db")
    try:
        rows = conn.execute(
            "SELECT content, anchor FROM chunks WHERE doc='scan.pdf'").fetchall()
    finally:
        conn.close()
    assert rows and any("年假五天带薪" in r[0] for r in rows)
    assert any(json.loads(r[1])["kind"] == "page" for r in rows if r[1])


def test_ac03_mixed_pdf_page_level_and_empty_ocr(tmp_path, monkeypatch):
    pdf = _mk_pdf(tmp_path / "mixed.pdf", ["text page one", "", ""])
    calls = _fake_pdf_ocr(monkeypatch, [("OCR第二页", 0.9), ("", 0.0)])
    res = kb_parsers.parse_document_report(pdf)
    assert "text page one" in res.text
    assert "OCR第二页" in res.text
    assert "## 第3页" not in res.text
    assert calls["ocr"] == 2
    assert len(res.warnings) == 1
    assert "第3页" in res.warnings[0] and "未识别" in res.warnings[0]


def test_ac04_all_blank_and_low_confidence(tmp_path, monkeypatch):
    blank = _mk_pdf(tmp_path / "blank.pdf", [""])
    _fake_pdf_ocr(monkeypatch, [("", 0.0)])
    with pytest.raises(kb_parsers.KbParseError) as exc:
        kb_parsers.parse_document(blank)
    assert "扫描件" in str(exc.value)

    low = _mk_pdf(tmp_path / "low.pdf", [""])
    _fake_pdf_ocr(monkeypatch, [("模糊文本内容", 0.42)])
    res = kb_parsers.parse_document_report(low)
    assert "模糊文本内容" in res.text
    assert len(res.warnings) == 1
    msg = res.warnings[0]
    assert "第1页" in msg and "置信度" in msg
    assert "0.42" in msg and "0.60" in msg and "人工核对" in msg


def test_ac05_ocr_disabled_and_unavailable_degrade(tmp_path, monkeypatch):
    mixed = _mk_pdf(tmp_path / "mixed.pdf", ["text page", ""])
    monkeypatch.setenv("KB_OCR_ENABLED", "0")
    res = kb_parsers.parse_document_report(mixed)
    assert "text page" in res.text
    assert len(res.warnings) == 1
    assert "第2页" in res.warnings[0] and "OCR" in res.warnings[0]

    monkeypatch.setenv("KB_OCR_ENABLED", "1")
    monkeypatch.setattr(
        kb_parsers, "_get_ocr_engine",
        lambda: (_ for _ in ()).throw(
            kb_parsers._OcrUnavailable("缺少依赖 rapidocr-onnxruntime")))
    _fake_pdf_ocr(monkeypatch, [])
    monkeypatch.setattr(
        kb_parsers, "_ocr_page_image",
        lambda image: kb_parsers._get_ocr_engine())
    res2 = kb_parsers.parse_document_report(mixed)
    assert "text page" in res2.text
    assert len(res2.warnings) == 1
    assert "第2页" in res2.warnings[0] and "OCR 不可用" in res2.warnings[0]
    assert "rapidocr-onnxruntime" in res2.warnings[0]

    blank = _mk_pdf(tmp_path / "blank.pdf", [""])
    res3 = kb_parsers.parse_document_report(blank)
    assert res3.text == ""
    assert "扫描件" in res3.warnings[0]


def test_ac06_ocr_page_limit_and_render_scale(tmp_path, monkeypatch):
    pdf = _mk_pdf(tmp_path / "many.pdf", ["", "", ""])
    monkeypatch.setenv("KB_OCR_MAX_PAGES", "2")
    monkeypatch.setenv("KB_OCR_RENDER_SCALE", "1.5")
    calls = _fake_pdf_ocr(monkeypatch, [("第一页", 0.9), ("第二页", 0.9)])
    res = kb_parsers.parse_document_report(pdf)
    assert "第一页" in res.text and "第二页" in res.text
    assert [p for p, _ in calls["render"]] == [1, 2]
    assert all(scale == 1.5 for _, scale in calls["render"])
    joined = "\n".join(res.warnings)
    assert "上限" in joined and "3" in joined


def test_ac07_xlsx_structured_table_and_merged(tmp_path):
    xlsx = _make_xlsx(tmp_path / "假期额度.xlsx")
    res = kb_parsers.parse_document_report(xlsx)
    text = res.text
    assert "## 假期额度" in text
    assert "工作表：假期额度" in text
    assert "第1行（表头）：A列=部门｜B列=假别｜C列=天数" in text
    assert "第2行：A列（部门）=研发部｜B列（假别）=年假｜C列（天数）=5" in text
    assert "第3行：A列（部门）=研发部｜B列（假别）=病假｜C列（天数）=10" in text
    lines = text.splitlines()
    for row_no in (1, 2, 3):
        idx = next(i for i, ln in enumerate(lines) if ln.startswith(f"第{row_no}行"))
        assert res.anchors[idx] == {
            "kind": "sheet", "sheet": "假期额度", "a": row_no}


def test_ac08_xlsx_multisheet_no_header_and_empty_header(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "单列"
    ws.append(["备注"])
    ws.append(["内容甲"])
    ws2 = wb.create_sheet("双表")
    ws2.append(["名称", None, "备注"])
    ws2.append(["甲", "乙", "丙"])
    wb.create_sheet("空白")
    path = tmp_path / "sheets.xlsx"
    wb.save(path)
    res = kb_parsers.parse_document_report(path)
    assert "## 单列" in res.text and "## 双表" in res.text
    assert "## 空白" not in res.text
    assert "第1行：A列=备注" in res.text
    assert "第2行：A列=内容甲" in res.text
    assert "第1行（表头）：A列=名称｜B列=列B｜C列=备注" in res.text
    assert "第2行：A列（名称）=甲｜B列（列B）=乙｜C列（备注）=丙" in res.text
    sheet_anchors = [a for a in res.anchors if a]
    assert {a["sheet"] for a in sheet_anchors} == {"单列", "双表"}


def test_ac09_xlsx_citation_anchors_compat(tmp_path):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    _make_xlsx(kb_dir / "假期额度.xlsx")
    stats = build_kb.build(kb_dir, embed_fn=None)
    assert stats["docs"] == 1
    conn = sqlite3.connect(kb_dir / "kb.db")
    try:
        anchors = [json.loads(r[0]) for r in conn.execute(
            "SELECT anchor FROM chunks WHERE doc='假期额度.xlsx'").fetchall() if r[0]]
    finally:
        conn.close()
    assert anchors
    assert all(a["kind"] == "sheet" and a["sheet"] == "假期额度" for a in anchors)
    assert any(a["a"] <= 3 <= a.get("b", a["a"]) for a in anchors)
    text, parsed_anchors = kb_parsers.parse_document(kb_dir / "假期额度.xlsx")
    preview = [
        ln for ln, a in zip(text.splitlines(), parsed_anchors)
        if a and a.get("sheet") == "假期额度" and 1 <= a["a"] <= 3
    ]
    assert any("年假" in ln and "5" in ln for ln in preview)


def test_ac10_build_warnings_full_and_noop(tmp_path, monkeypatch, capsys):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    (kb_dir / "good.md").write_text("# 制度\n\n正常内容。\n", encoding="utf-8")
    _mk_pdf(kb_dir / "mixed.pdf", ["文本页", ""])
    _fake_pdf_ocr(monkeypatch, [("", 0.0)])
    stats = build_kb.build(kb_dir, embed_fn=None)
    assert stats["docs"] == 2
    assert "warnings" in stats
    assert any(w[0] == "mixed.pdf" and "第2页" in w[1] for w in stats["warnings"])
    out = capsys.readouterr().out
    assert "WARNING" in out and "解析告警" in out
    assert "mixed.pdf" in out and "第2页" in out
    stats2 = build_kb.build(kb_dir, embed_fn=None)
    assert stats2["skipped"] is False
    assert stats2["incremental"]["mode"] == "noop"
    assert "warnings" in stats2 and stats2["warnings"] == []


def test_ac11_requirements_lock_and_sbom():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "rapidocr-onnxruntime" in req
    assert "pypdfium2" in req
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "lock_deps.py"), "--check"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    sbom = (ROOT / "docs" / "sbom" / "pap-0.74.cdx.json").read_text(
        encoding="utf-8").lower()
    assert "rapidocr-onnxruntime" in sbom and "pypdfium2" in sbom
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("KB_OCR_ENABLED", "KB_OCR_MIN_CONFIDENCE",
                "KB_OCR_MAX_PAGES", "KB_OCR_RENDER_SCALE",
                "KB_OCR_MODEL_DIR"):
        assert key in env_example


def test_ac12_offline_ocr_no_socket(tmp_path, monkeypatch):
    pdf = _mk_pdf(tmp_path / "scan.pdf", [""])
    _fake_pdf_ocr(monkeypatch, [("离线识别成功", 0.9)])
    calls = []

    def _deny(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("解析期不得访问网络")

    monkeypatch.setattr(socket, "create_connection", _deny)
    res = kb_parsers.parse_document_report(pdf)
    assert "离线识别成功" in res.text
    assert calls == []


def _make_text_image_pdf(path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 360), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((40, 110), "ANNUAL LEAVE 2026", fill="black", font=font)
    img.save(path, "PDF", resolution=150.0)
    return path


def test_ac13_real_ocr_smoke(tmp_path, monkeypatch):
    pytest.importorskip("rapidocr_onnxruntime")
    pytest.importorskip("pypdfium2")
    from tests.test_kb_ingestion import _block_network

    monkeypatch.setenv("KB_OCR_MIN_CONFIDENCE", "0.0")
    pdf = _make_text_image_pdf(tmp_path / "scan.pdf")
    _block_network(monkeypatch)
    res = kb_parsers.parse_document_report(pdf)
    upper = res.text.upper()
    assert "2026" in upper
    assert "ANNUAL" in upper or "LEAVE" in upper


def test_ac14_eval_baseline_no_regression(tmp_path):
    baseline_path = (
        ROOT / "docs" / "reviews" / "2026-12-26-plan-19.1-kb-eval-baseline.json")
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    base_run = next(r for r in baseline["runs"]
                    if r["backend"] == "sqlite" and r["rerank"] == "off")
    out_json = tmp_path / "report.json"
    out_md = tmp_path / "report.md"
    env = {**os.environ, "PYTHONUTF8": "1"}
    for key in list(env):
        if key.startswith("CODEBUDDY_") or key.startswith("KB_INDEX_"):
            env.pop(key)
    env["KB_INDEX_BACKEND"] = "sqlite"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "eval_kb_retrieval.py"),
         "--corpus", str(ROOT / "tools" / "kb_eval" / "corpus"),
         "--gold", str(ROOT / "tools" / "kb_eval" / "gold_set.json"),
         "--embed", "fake", "--rerank", "off", "--backends", "sqlite",
         "--out", str(out_json), "--markdown", str(out_md)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(out_json.read_text(encoding="utf-8"))
    run = next(r for r in report["runs"]
               if r["backend"] == "sqlite" and r["rerank"] == "off")
    assert run["skipped"] is False
    for metric in ("recall@10", "mrr", "ndcg@10",
                   "citation" + "@" + "3", "refusal" + "@" + "3"):
        assert run["metrics"][metric] >= base_run["metrics"][metric] - 0.001


def test_ac15_docs_and_plan_updated():
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    line = next(ln for ln in plan.splitlines() if ln.startswith("| 19.4 |"))
    assert "✅" in line and "19.4-kb-ocr-xlsx.md" in line
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0.92**" in readme
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "v0.92" in handoff and "19.4" in handoff
    kb_guide = (ROOT / "docs" / "KB_GUIDE.md").read_text(encoding="utf-8")
    assert "KB_OCR_ENABLED" in kb_guide and "工作表" in kb_guide
    deployment = (ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "OCR" in deployment
    spec = (ROOT / "docs" / "specs" / "19.4-kb-ocr-xlsx.md").read_text(
        encoding="utf-8")
    for heading in ("## 6 红运行记录", "## 7 收敛结论", "## 8 评审整改记录"):
        assert heading in spec
    sampled = spec.split("## 6 红运行记录", 1)[1]
    assert "待补" not in sampled
