"""P18.1（v0.85）知识库增量索引验收测试。

覆盖 spec docs/specs/18.1-kb-incremental-index.md §4 AC1~AC13 与
GUARD1~GUARD2；所有检索生效断言经 kb_admin.search_preview 端到端验证。
"""
import errno
import hashlib
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from server import audit, auth, config, db as server_db, kb_admin
from tools import build_kb

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "build_kb.py"


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    """默认不解析真实嵌入引擎：走确定性纯 BM25。"""
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)
    monkeypatch.delenv("EMBED_BACKEND", raising=False)
    monkeypatch.delenv("EMBED_MODEL", raising=False)


def _make_kb(name: str, docs: dict[str, str] | None = None) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in (docs or {}).items():
        target = kb_dir / doc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return kb_dir


def _real_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _make_embed(dim: int = 4, calls: list | None = None, fail: Exception | None = None):
    calls = calls if calls is not None else []

    def fn(texts):
        batch = list(texts)
        calls.append(batch)
        if fail is not None:
            raise fail
        return [[float((len(t) % 50) + j + 1) for j in range(dim)] for t in batch]

    fn.calls = calls
    return fn


def _flat(calls: list) -> list[str]:
    return [t for batch in calls for t in batch]


def _sql(db_path: Path, statement: str, params=()) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


def _replace_fp_schema(db_path: Path, ddl: str, keep=(
        "doc", "sha256", "size", "indexed_at")) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        cols = ", ".join(keep)
        rows = conn.execute(
            f"SELECT {cols} FROM doc_fingerprints").fetchall()
        conn.execute("DROP TABLE doc_fingerprints")
        conn.execute(ddl)
        marks = ",".join("?" for _ in keep)
        conn.executemany(
            f"INSERT INTO doc_fingerprints ({cols}) VALUES ({marks})", rows)
        conn.commit()
    finally:
        conn.close()


def _ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)


def _table_exists(db_path: Path, name: str) -> bool:
    conn = _ro(db_path)
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,)).fetchone() is not None
    finally:
        conn.close()


def _meta(db_path: Path) -> dict[str, str]:
    conn = _ro(db_path)
    try:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()


def _rows(db_path: Path) -> list[tuple]:
    conn = _ro(db_path)
    try:
        raw = conn.execute(
            "SELECT doc, heading, content, dl, terms, vec, anchor"
            " FROM chunks ORDER BY rowid").fetchall()
        return [(doc, heading, content, dl, terms,
                 bytes(vec) if vec is not None else None, anchor)
                for doc, heading, content, dl, terms, vec, anchor in raw]
    finally:
        conn.close()


def _all_contents(db_path: Path) -> list[str]:
    return [row[2] for row in _rows(db_path)]


def _df(db_path: Path) -> dict[str, int]:
    conn = _ro(db_path)
    try:
        return dict(conn.execute("SELECT term, n FROM df").fetchall())
    finally:
        conn.close()


def _fps(db_path: Path) -> dict[str, tuple[str, int, int]] | None:
    if not _table_exists(db_path, "doc_fingerprints"):
        return None
    conn = _ro(db_path)
    try:
        return {doc: (sha, size, indexed_at) for doc, sha, size, indexed_at
                in conn.execute(
                    "SELECT doc, sha256, size, indexed_at FROM doc_fingerprints")}
    finally:
        conn.close()


def _doc_vecs(db_path: Path) -> dict[str, list[tuple[str, bytes | None]]]:
    out: dict[str, list[tuple[str, bytes | None]]] = {}
    for doc, _heading, content, _dl, _terms, vec, _anchor in _rows(db_path):
        out.setdefault(doc, []).append((content, vec))
    return out


def _search_docs(name: str, query: str) -> list[str]:
    data = kb_admin.search_preview(name, query, embed_fn=None)
    return [item["doc"] for item in data["fused"]]


@contextmanager
def _hold_os_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+b")
    try:
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    env["EMBED_BACKEND"] = "openai"
    env["EMBED_API_BASE"] = ""
    env.pop("EMBED_MODEL", None)
    return env


def _run_cli(kb_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), str(kb_dir)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(ROOT), env=_cli_env(), timeout=90)


def _admin_client(client_factory):
    key = auth.add_user("kbroot", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


OCTET = {"Content-Type": "application/octet-stream"}


# ---------------------------------------------------------------- AC1

def test_ac1_add_single_doc_incremental():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    calls: list = []
    s1 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc1 = s1["incremental"]
    assert inc1["mode"] == "full" and inc1["reason"] == "no_index"
    assert inc1["added"] == ["a.md"] and inc1["rewritten"] is True
    assert s1["docs"] == 1 and s1["has_vec"] is True and s1["dim"] == 4
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)
    assert vecs_before["a.md"] and all(v is not None for _, v in vecs_before["a.md"])

    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    calls.clear()
    s2 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s2["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["added"] == ["b.md"]
    assert inc["updated"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 1 and inc["rewritten"] is True
    assert inc["rebuilt_chunks"] >= 1
    assert inc["embedded_chunks"] == inc["rebuilt_chunks"]
    assert inc["reused_chunks"] == len(vecs_before["a.md"])

    embedded = _flat(calls)
    assert len(embedded) == inc["embedded_chunks"]
    assert all("迟到" not in t and "考勤" not in t for t in embedded)
    assert any("年假" in t for t in embedded)

    vecs_after = _doc_vecs(db)
    assert vecs_after["a.md"] == vecs_before["a.md"]
    assert vecs_after["b.md"] and all(v is not None for _, v in vecs_after["b.md"])
    assert s2["docs"] == 2 and s2["has_vec"] is True and s2["dim"] == 4
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _meta(db)["n_docs"] == "2"
    assert set(_fps(db)) == {"a.md", "b.md"}


# ---------------------------------------------------------------- AC2

def test_ac2_update_single_doc_incremental():
    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 请假\n\n年假五天。\n",
    })
    calls: list = []
    build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)
    (kb / "a.md").write_text("# 考勤\n\n早退两次扣绩效。\n", encoding="utf-8")
    calls.clear()
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["updated"] == ["a.md"]
    assert inc["added"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 1 and inc["rewritten"] is True
    assert inc["reused_chunks"] == len(vecs_before["b.md"])
    assert inc["embedded_chunks"] == inc["rebuilt_chunks"] >= 1

    embedded = _flat(calls)
    assert len(embedded) == inc["embedded_chunks"]
    assert any("早退" in t for t in embedded)
    assert all("迟到" not in t and "年假" not in t for t in embedded)

    vecs_after = _doc_vecs(db)
    assert vecs_after["b.md"] == vecs_before["b.md"]
    assert any("早退" in c or "考勤" in c for c, _ in vecs_after["a.md"])
    assert all("迟到" not in c for c, _ in vecs_after["a.md"])
    assert _search_docs("hr", "迟到") == []
    assert _search_docs("hr", "早退") == ["a.md"]
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _meta(db)["n_docs"] == "2"


# ---------------------------------------------------------------- AC3

def test_ac3_delete_single_doc_incremental():
    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 请假\n\n年假五天。\n",
    })
    calls: list = []
    build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)
    (kb / "a.md").unlink()
    calls.clear()
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["deleted"] == ["a.md"]
    assert inc["added"] == [] and inc["updated"] == []
    assert inc["unchanged"] == 1
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert inc["reused_chunks"] == len(vecs_before["b.md"])
    assert inc["rewritten"] is True
    assert calls == []

    assert set(_doc_vecs(db)) == {"b.md"}
    assert _doc_vecs(db)["b.md"] == vecs_before["b.md"]
    assert set(_fps(db)) == {"b.md"}
    assert "迟到" not in _df(db)
    assert _search_docs("hr", "迟到") == []
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _meta(db)["n_docs"] == "1"


def test_ac3_delete_last_doc_writes_empty_index():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert _meta(db)["has_vec"] == "1"
    (kb / "a.md").unlink()
    calls: list = []
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["deleted"] == ["a.md"] and inc["rewritten"] is True
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert calls == []
    assert s["skipped"] is False
    assert s["docs"] == 0 and s["chunks"] == 0 and s["terms"] == 0
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["n_chunks"] == "0" and m["n_docs"] == "0" and m["avgdl"] == "0"
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert m["embed_backend"] == "local"
    assert m["embed_model"] == "BAAI/bge-small-zh-v1.5"
    assert _rows(db) == []
    assert _df(db) == {}
    assert _fps(db) == {}
    assert _search_docs("hr", "迟到") == []

    db_bytes = db.read_bytes()
    mtime = db.stat().st_mtime_ns
    s2 = build_kb.build(kb, embed_fn=_make_embed(4))
    inc2 = s2["incremental"]
    assert s2["skipped"] is True
    assert inc2["mode"] == "noop" and inc2["reason"] == "no_docs"
    assert inc2["rewritten"] is False
    assert inc2["added"] == [] and inc2["deleted"] == []
    assert db.read_bytes() == db_bytes and db.stat().st_mtime_ns == mtime


def test_ac3_delete_to_empty_embed_disabled(monkeypatch, capsys):
    monkeypatch.setenv("EMBED_BACKEND", "openai")
    monkeypatch.setenv("EMBED_MODEL", "cur-model")
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    m0 = _meta(db)
    assert m0["has_vec"] == "1" and m0["dim"] == "4"
    assert m0["embed_backend"] == "openai" and m0["embed_model"] == "cur-model"

    monkeypatch.setenv("EMBED_BACKEND", "local")
    monkeypatch.setenv("EMBED_MODEL", "now-model")
    (kb / "a.md").unlink()
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=None)
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["deleted"] == ["a.md"] and inc["rewritten"] is True
    assert inc["embedded_chunks"] == 0 and inc["rebuilt_chunks"] == 0
    assert s["skipped"] is False
    assert s["docs"] == 0 and s["chunks"] == 0
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert m["n_chunks"] == "0" and m["n_docs"] == "0"
    assert m["embed_backend"] == "local" and m["embed_model"] == "now-model"
    assert "向量引擎不可用" not in capsys.readouterr().out
    assert _search_docs("hr", "迟到") == []


def test_ac3_delete_to_empty_config_mismatch(monkeypatch):
    monkeypatch.setenv("EMBED_BACKEND", "local")
    monkeypatch.setenv("EMBED_MODEL", "old-model")
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert _meta(db)["embed_model"] == "old-model"

    monkeypatch.setenv("EMBED_MODEL", "new-model")
    (kb / "a.md").unlink()
    calls: list = []
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["deleted"] == ["a.md"] and inc["embedded_chunks"] == 0
    assert inc["rewritten"] is True and calls == []
    assert s["skipped"] is False and s["docs"] == 0 and s["chunks"] == 0
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert m["n_chunks"] == "0" and m["n_docs"] == "0"
    assert m["embed_backend"] == "local" and m["embed_model"] == "new-model"
    assert _search_docs("hr", "迟到") == []


# ---------------------------------------------------------------- AC4

def test_ac4_unchanged_no_rewrite():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    before = db.read_bytes()
    mtime = db.stat().st_mtime_ns
    assert not (kb / "kb.db.bak").exists()
    calls: list = []
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "noop" and inc["reason"] == "unchanged"
    assert inc["rewritten"] is False
    assert inc["added"] == [] and inc["updated"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 1
    assert inc["reused_chunks"] == s["chunks"]
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert s["skipped"] is False
    assert s["docs"] == 1
    assert s["chunks"] == int(_meta(db)["n_chunks"])
    assert s["terms"] == len(_df(db))
    assert s["has_vec"] is False and s["dim"] == 0
    assert calls == []
    assert db.read_bytes() == before
    assert db.stat().st_mtime_ns == mtime
    assert not (kb / "kb.db.bak").exists()
    assert not list(kb.glob("kb.db.tmp*"))
    assert _search_docs("hr", "迟到") == ["a.md"]


# ---------------------------------------------------------------- AC5

def test_ac5_fingerprint_change_accuracy():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    fps0 = _fps(db)
    doc = kb / "a.md"
    raw = doc.read_bytes()
    assert fps0["a.md"][0] == hashlib.sha256(raw).hexdigest()
    assert fps0["a.md"][1] == len(raw)

    # touch 只改 mtime → 未变
    before = db.read_bytes()
    stamp = time.time() + 3600
    os.utime(doc, (stamp, stamp))
    s_touch = build_kb.build(kb, embed_fn=None)
    inc = s_touch["incremental"]
    assert inc["mode"] == "noop" and inc["reason"] == "unchanged"
    assert inc["rewritten"] is False
    assert db.read_bytes() == before

    # 同字节数不同内容 → 更新
    old_text = "# 考勤\n\n迟到三次扣绩效。\n"
    new_text = "# 考勤\n\n早退三次扣绩效。\n"
    assert len(old_text.encode("utf-8")) == len(new_text.encode("utf-8"))
    doc.write_text(new_text, encoding="utf-8")
    s_upd = build_kb.build(kb, embed_fn=None)
    inc = s_upd["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["updated"] == ["a.md"] and inc["rewritten"] is True
    new_raw = doc.read_bytes()
    assert _fps(db)["a.md"][0] == hashlib.sha256(new_raw).hexdigest()
    assert _fps(db)["a.md"][1] == len(new_raw)
    assert _search_docs("hr", "早退") == ["a.md"]
    assert _search_docs("hr", "迟到") == []

    # 复制保留旧 mtime（新文件名）→ added，原文档仍未变
    copy_path = kb / "b.md"
    shutil.copy2(doc, copy_path)
    s_copy = build_kb.build(kb, embed_fn=None)
    inc = s_copy["incremental"]
    assert inc["mode"] == "incremental"
    assert inc["added"] == ["b.md"]
    assert inc["updated"] == []
    assert inc["deleted"] == []
    assert inc["unchanged"] == 1
    assert set(_fps(db)) == {"a.md", "b.md"}

    # 重命名 → 删旧 + 增新
    renamed = kb / "c.md"
    os.replace(copy_path, renamed)
    s_ren = build_kb.build(kb, embed_fn=None)
    inc = s_ren["incremental"]
    assert inc["mode"] == "incremental"
    assert inc["added"] == ["c.md"] and inc["deleted"] == ["b.md"]
    assert inc["updated"] == []
    assert inc["unchanged"] == 1
    assert set(_fps(db)) == {"a.md", "c.md"}
    assert set(_doc_vecs(db)) == {"a.md", "c.md"}
    assert _search_docs("hr", "早退") == ["a.md", "c.md"]


# ---------------------------------------------------------------- AC6

def test_ac6_parse_failure_skips_and_sanitizes(monkeypatch, capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    before = db.read_bytes()
    mtime = db.stat().st_mtime_ns
    (kb / "bad.docx").write_bytes(b"PK\x03\x04not-a-real-docx")
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=None)
    inc = s["incremental"]
    assert inc["mode"] == "noop" and inc["reason"] == "no_effective_changes"
    assert inc["added"] == ["bad.docx"] and inc["rewritten"] is False
    assert inc["updated"] == [] and inc["deleted"] == []
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert s["skipped"] is False
    failed = {name: reason for name, reason in s["failed"]}
    assert "bad.docx" in failed and failed["bad.docx"]
    assert str(kb) not in failed["bad.docx"]
    out = capsys.readouterr().out
    assert "WARNING" in out and "bad.docx" in out
    assert str(kb) not in out
    assert db.read_bytes() == before and db.stat().st_mtime_ns == mtime
    assert not (kb / "kb.db.bak").exists()
    assert not list(kb.glob("kb.db.tmp*"))
    assert set(_fps(db)) == {"a.md"}
    assert _search_docs("hr", "迟到") == ["a.md"]

    (kb / "bad.docx").unlink()
    (kb / "abs.pdf").write_bytes(b"%PDF broken")

    def boom(path):
        raise RuntimeError(f"解析失败：{path}")

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", boom)
    capsys.readouterr()
    s2 = build_kb.build(kb, embed_fn=None)
    failed2 = {name: reason for name, reason in s2["failed"]}
    assert "abs.pdf" in failed2
    assert "解析失败" in failed2["abs.pdf"]
    assert str(kb) not in failed2["abs.pdf"]
    out2 = capsys.readouterr().out
    assert "abs.pdf" in out2 and str(kb) not in out2
    assert s2["incremental"]["mode"] == "noop"
    assert s2["incremental"]["reason"] == "no_effective_changes"
    assert db.read_bytes() == before


def test_ac6_failed_update_removes_old_chunks(monkeypatch):
    kb = _make_kb("hr", {"a.pdf": "old-bytes", "b.md": "# 请假\n\n年假五天。\n"})

    def first_parse(path):
        return ("# 考勤\n\n迟到三次扣绩效。\n", [])

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", first_parse)
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert set(_doc_vecs(db)) == {"a.pdf", "b.md"}
    assert "迟到" in _df(db)
    vecs_before = _doc_vecs(db)

    (kb / "a.pdf").write_bytes(b"corrupted-new-bytes")

    def broken(path):
        raise RuntimeError("文档损坏")

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", broken)
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["updated"] == ["a.pdf"]
    assert inc["added"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 1 and inc["rewritten"] is True
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    failed = {name: reason for name, reason in s["failed"]}
    assert failed.get("a.pdf") == "文档损坏"
    assert s["docs"] == 1
    assert set(_doc_vecs(db)) == {"b.md"}
    assert _doc_vecs(db)["b.md"] == vecs_before["b.md"]
    assert set(_fps(db)) == {"b.md"}
    assert "迟到" not in _df(db)
    assert _meta(db)["n_docs"] == "1"
    assert _search_docs("hr", "迟到") == []
    assert _search_docs("hr", "年假") == ["b.md"]
    assert not list(kb.glob("kb.db.tmp*"))


def test_ac6_unstable_doc_during_parse_skipped(monkeypatch, capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n", "u.pdf": "initial"})

    def stable(path):
        return ("# 文档\n\n初始内容甲。\n", [])

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", stable)
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)

    state = {"n": 0}

    def always_mutate(path):
        state["n"] += 1
        path.write_bytes(f"mutated-{state['n']}".encode("utf-8"))
        return (f"# 文档\n\n变化后的章节{state['n']}。\n", [])

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", always_mutate)
    (kb / "u.pdf").write_bytes(b"v2-trigger")
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=None)
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["updated"] == ["u.pdf"]
    assert inc["unchanged"] == 1 and inc["rewritten"] is True
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert state["n"] == 2
    failed = {name: reason for name, reason in s["failed"]}
    assert failed.get("u.pdf") == "文档在解析期间被修改"
    out = capsys.readouterr().out
    assert "WARNING" in out and "u.pdf" in out
    assert str(kb) not in out
    assert set(_fps(db)) == {"a.md"}
    assert set(_doc_vecs(db)) == {"a.md"}
    assert _doc_vecs(db)["a.md"] == vecs_before["a.md"]
    assert _search_docs("hr", "变化后的章节") == []
    assert _search_docs("hr", "迟到") == ["a.md"]

    # 重试一次即稳定：成功入库，指纹按最终字节记录
    (kb / "u.pdf").unlink()
    v = kb / "v.pdf"
    v.write_bytes(b"v-initial-bytes")
    v_state = {"n": 0}

    def mutate_once(path):
        if path.name != "v.pdf":
            return ("# 其他\n\n其他内容。\n", [])
        v_state["n"] += 1
        if v_state["n"] == 1:
            path.write_bytes(b"v-final-bytes")
        return ("# 稳定\n\n重试成功内容。\n", [])

    monkeypatch.setattr(build_kb.kb_parsers, "parse_document", mutate_once)
    s2 = build_kb.build(kb, embed_fn=None)
    inc2 = s2["incremental"]
    assert inc2["mode"] == "incremental" and inc2["reason"] == "changes"
    assert inc2["added"] == ["v.pdf"] and inc2["updated"] == []
    assert inc2["rewritten"] is True and v_state["n"] == 2
    assert {name: reason for name, reason in s2["failed"]} == {}
    assert "v.pdf" in _fps(db)
    assert _fps(db)["v.pdf"][0] == hashlib.sha256(b"v-final-bytes").hexdigest()
    assert _search_docs("hr", "重试成功") == ["v.pdf"]


def test_ac6_hash_oserror_treated_as_deleted(monkeypatch, capsys):
    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 请假\n\n年假五天。\n",
    })
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)

    def unreadable(path):
        if Path(path).name == "a.md":
            raise OSError(f"读取失败：{path}")
        return _real_sha(Path(path))

    monkeypatch.setattr(build_kb, "sha256_file", unreadable)
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["deleted"] == ["a.md"]
    assert inc["added"] == [] and inc["updated"] == []
    assert inc["unchanged"] == 1
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert inc["rewritten"] is True
    failed = {name: reason for name, reason in s["failed"]}
    assert "a.md" in failed
    assert str(kb) not in failed["a.md"]
    out = capsys.readouterr().out
    assert str(kb) not in out
    assert set(_doc_vecs(db)) == {"b.md"}
    assert _doc_vecs(db)["b.md"] == vecs_before["b.md"]
    assert set(_fps(db)) == {"b.md"}
    assert _search_docs("hr", "迟到") == []
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _meta(db)["n_docs"] == "1"
    assert _meta(db)["has_vec"] == "1"


def test_ac6_only_new_unreadable_no_effective_changes(monkeypatch, capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    before = db.read_bytes()
    mtime = db.stat().st_mtime_ns
    vecs_before = _doc_vecs(db)
    (kb / "c.md").write_text("# 新\n\n新文档内容。\n", encoding="utf-8")

    def unreadable(path):
        if Path(path).name == "c.md":
            raise OSError(f"读取失败：{path}")
        return _real_sha(Path(path))

    monkeypatch.setattr(build_kb, "sha256_file", unreadable)
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    inc = s["incremental"]
    assert inc["mode"] == "noop" and inc["reason"] == "no_effective_changes"
    assert s["skipped"] is False and inc["rewritten"] is False
    assert inc["added"] == [] and inc["updated"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 1
    assert inc["reused_chunks"] == s["chunks"]
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    failed = {name: reason for name, reason in s["failed"]}
    assert "c.md" in failed and failed["c.md"]
    assert str(kb) not in failed["c.md"]
    out = capsys.readouterr().out
    assert "c.md" in out and str(kb) not in out
    assert db.read_bytes() == before and db.stat().st_mtime_ns == mtime
    assert not (kb / "kb.db.bak").exists()
    assert not list(kb.glob("kb.db.tmp*"))
    assert _doc_vecs(db) == vecs_before
    assert set(_fps(db)) == {"a.md"}
    assert _search_docs("hr", "迟到") == ["a.md"]
    assert _search_docs("hr", "新文档") == []


def test_ac6_zero_chunk_doc_fingerprinted_no_chunks():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    (kb / "blank.md").write_text(" \n\t\n", encoding="utf-8")
    calls: list = []
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["added"] == ["blank.md"] and inc["unchanged"] == 1
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert inc["rewritten"] is True and calls == []
    assert s["docs"] == 2
    assert set(_fps(db)) == {"a.md", "blank.md"}
    assert set(_doc_vecs(db)) == {"a.md"}
    m = _meta(db)
    assert m["n_docs"] == "2" and m["n_chunks"] == "1"

    before = db.read_bytes()
    s2 = build_kb.build(kb, embed_fn=None)
    inc2 = s2["incremental"]
    assert inc2["mode"] == "noop" and inc2["reason"] == "unchanged"
    assert inc2["rewritten"] is False and inc2["unchanged"] == 2
    assert db.read_bytes() == before

    (kb / "blank.md").write_text("# 空白\n\n补充内容乙。\n", encoding="utf-8")
    s3 = build_kb.build(kb, embed_fn=None)
    inc3 = s3["incremental"]
    assert inc3["mode"] == "incremental"
    assert inc3["updated"] == ["blank.md"] and inc3["unchanged"] == 1
    assert inc3["rebuilt_chunks"] >= 1 and inc3["rewritten"] is True
    assert set(_fps(db)) == {"a.md", "blank.md"}
    assert _search_docs("hr", "补充内容") == ["blank.md"]
    assert _meta(db)["n_docs"] == "2"

    (kb / "blank.md").write_text(" \n\t\n", encoding="utf-8")
    s4 = build_kb.build(kb, embed_fn=None)
    inc4 = s4["incremental"]
    assert inc4["mode"] == "incremental"
    assert inc4["updated"] == ["blank.md"]
    assert inc4["rebuilt_chunks"] == 0 and inc4["rewritten"] is True
    assert set(_fps(db)) == {"a.md", "blank.md"}
    assert set(_doc_vecs(db)) == {"a.md"}
    assert _search_docs("hr", "补充内容") == []
    assert _meta(db)["n_docs"] == "2"


# ---------------------------------------------------------------- AC7

def test_ac7_embed_unavailable_degrades_bm25(capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    capsys.readouterr()

    def broken(texts):
        raise RuntimeError("模型加载失败")

    s = build_kb.build(kb, embed_fn=broken)
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["added"] == ["b.md"] and inc["unchanged"] == 1
    assert inc["rebuilt_chunks"] >= 1
    assert inc["embedded_chunks"] == 0 and inc["rewritten"] is True
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert m["embed_backend"] == "local"
    assert m["embed_model"] == "BAAI/bge-small-zh-v1.5"
    assert m["n_docs"] == "2"
    assert all(vec is None for *_rest, vec, _anchor in _rows(db))
    out = capsys.readouterr().out
    assert "WARNING：向量引擎不可用，本次仅建 BM25 索引（RuntimeError）" in out
    assert _search_docs("hr", "迟到") == ["a.md"]
    assert _search_docs("hr", "年假") == ["b.md"]


def test_ac7_embed_disabled_degrades_whole_index(capsys):
    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 请假\n\n年假五天。\n",
    })
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert all(row[5] is not None for row in _rows(db))
    (kb / "a.md").write_text("# 考勤\n\n早退两次扣绩效。\n", encoding="utf-8")
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=None)
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["updated"] == ["a.md"] and inc["unchanged"] == 1
    assert inc["embedded_chunks"] == 0 and inc["rewritten"] is True
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert all(row[5] is None for row in _rows(db))
    out = capsys.readouterr().out
    assert "WARNING" in out and "向量引擎不可用" in out
    assert _search_docs("hr", "早退") == ["a.md"]
    assert _search_docs("hr", "年假") == ["b.md"]


def test_ac7_default_engine_unavailable_stays_incremental(monkeypatch, capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    s0 = build_kb.build(kb, embed_fn=None)
    assert s0["incremental"]["mode"] == "full" and s0["has_vec"] is False
    db = kb / "kb.db"
    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")

    def bad_embed(texts):
        raise ImportError("fastembed 不可用")

    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: bad_embed)
    capsys.readouterr()
    s = build_kb.build(kb)
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["reason"] == "changes"
    assert inc["added"] == ["b.md"]
    assert inc["updated"] == [] and inc["deleted"] == []
    assert inc["embedded_chunks"] == 0 and inc["rewritten"] is True
    assert s["has_vec"] is False and s["dim"] == 0
    assert _meta(db)["has_vec"] == "0"
    assert all(row[5] is None for row in _rows(db))
    out = capsys.readouterr().out
    assert "WARNING：向量引擎不可用，本次仅建 BM25 索引（ImportError）" in out
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _search_docs("hr", "迟到") == ["a.md"]


def test_ac7_embed_recovery_full_rebuild():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")

    def broken(texts):
        raise RuntimeError("down")

    s1 = build_kb.build(kb, embed_fn=broken)
    inc1 = s1["incremental"]
    assert inc1["mode"] == "incremental" and inc1["added"] == ["b.md"]
    assert s1["has_vec"] is False and _meta(db)["has_vec"] == "0"

    (kb / "c.md").write_text("# 报销\n\n差旅报销标准。\n", encoding="utf-8")
    calls: list = []
    s2 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc2 = s2["incremental"]
    assert inc2["mode"] == "full" and inc2["reason"] == "embed_config_changed"
    assert inc2["added"] == ["c.md"] and inc2["updated"] == []
    assert inc2["deleted"] == [] and inc2["unchanged"] == 2
    assert inc2["reused_chunks"] == 0
    assert inc2["rewritten"] is True
    assert s2["has_vec"] is True and s2["dim"] == 4
    total = s2["chunks"]
    assert inc2["rebuilt_chunks"] == total
    assert inc2["embedded_chunks"] == total
    embedded = _flat(calls)
    assert any("迟到" in t for t in embedded)
    assert any("年假" in t for t in embedded)
    assert any("差旅" in t for t in embedded)
    # 探测成功结果丢弃，随后 full 全量重嵌入
    assert sum(1 for t in embedded if "差旅" in t) >= 2
    m = _meta(db)
    assert m["has_vec"] == "1" and m["dim"] == "4" and m["n_docs"] == "3"
    assert all(row[5] is not None and len(row[5]) == 16 for row in _rows(db))
    assert _search_docs("hr", "差旅") == ["c.md"]


# ---------------------------------------------------------------- AC8

def test_ac8_vector_dim_mismatch_degrades(capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert all(row[5] is not None for row in _rows(db))
    (kb / "a.md").write_text("# 考勤\n\n年假五天。\n\n# 请假\n\n病假证明。\n",
                             encoding="utf-8")
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=_make_embed(3))
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["updated"] == ["a.md"]
    assert inc["embedded_chunks"] == 0 and inc["rewritten"] is True
    assert s["has_vec"] is False and s["dim"] == 0
    m = _meta(db)
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert all(row[5] is None for row in _rows(db))
    out = capsys.readouterr().out
    assert "WARNING：向量引擎不可用，本次仅建 BM25 索引（ValueError）" in out
    assert _search_docs("hr", "年假") == ["a.md"]
    assert _search_docs("hr", "病假") == ["a.md"]
    assert _search_docs("hr", "迟到") == []

    # 批内长度不一致（BM25-only 探测阶段）：保持增量 BM25-only，无部分向量
    (kb / "a.md").write_text("# 考勤\n\n早退两次。\n\n# 请假\n\n事假一天。\n",
                             encoding="utf-8")

    def inconsistent(texts):
        return [[1.0, 2.0, 3.0, 4.0] if i == 0 else [1.0, 2.0, 3.0]
                for i, _ in enumerate(texts)]

    capsys.readouterr()
    s2 = build_kb.build(kb, embed_fn=inconsistent)
    inc2 = s2["incremental"]
    assert inc2["mode"] == "incremental" and inc2["updated"] == ["a.md"]
    assert inc2["embedded_chunks"] == 0 and s2["has_vec"] is False
    assert all(row[5] is None for row in _rows(db))
    out2 = capsys.readouterr().out
    assert "WARNING：向量引擎不可用，本次仅建 BM25 索引（ValueError）" in out2
    assert _search_docs("hr", "早退") == ["a.md"]


def test_ac8_only_changed_chunks_embedded():
    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 请假\n\n年假五天。\n",
    })
    calls: list = []
    build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    db = kb / "kb.db"
    vecs_before = _doc_vecs(db)
    calls.clear()
    (kb / "b.md").write_text("# 请假\n\n病假三天。\n", encoding="utf-8")
    s = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc = s["incremental"]
    texts = _flat(calls)
    assert inc["mode"] == "incremental" and inc["updated"] == ["b.md"]
    assert inc["unchanged"] == 1
    assert inc["rebuilt_chunks"] == inc["embedded_chunks"] == len(texts) >= 1
    assert any("病假" in t for t in texts)
    assert all("迟到" not in t and "考勤" not in t and "年假" not in t
               for t in texts)
    vecs_after = _doc_vecs(db)
    assert vecs_after["a.md"] == vecs_before["a.md"]
    assert all(v is not None and len(v) == 16 for _, v in vecs_after["b.md"])
    assert _search_docs("hr", "病假") == ["b.md"]
    assert _search_docs("hr", "年假") == []


# ---------------------------------------------------------------- AC9

def test_ac9_legacy_index_upgrades_full_then_incremental(capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    _sql(db, "DROP TABLE doc_fingerprints")
    _sql(db, "DELETE FROM meta WHERE key = 'fingerprint_version'")
    old_bytes = db.read_bytes()
    capsys.readouterr()

    s = build_kb.build(kb, embed_fn=_make_embed(4))
    inc = s["incremental"]
    assert inc["mode"] == "full" and inc["reason"] == "legacy_index"
    assert inc["added"] == ["a.md"] and inc["updated"] == []
    assert inc["deleted"] == [] and inc["unchanged"] == 0
    assert inc["reused_chunks"] == 0
    assert inc["rebuilt_chunks"] == s["chunks"] == inc["embedded_chunks"]
    assert inc["rewritten"] is True
    assert "legacy_index" in capsys.readouterr().out
    assert (kb / "kb.db.bak").read_bytes() == old_bytes
    assert _table_exists(db, "doc_fingerprints")
    assert _meta(db)["fingerprint_version"] == "1"
    assert set(_fps(db)) == {"a.md"}
    assert _fps(db)["a.md"][0] == hashlib.sha256(
        (kb / "a.md").read_bytes()).hexdigest()

    s2 = build_kb.build(kb, embed_fn=_make_embed(4))
    assert s2["incremental"]["mode"] == "noop"
    assert s2["incremental"]["reason"] == "unchanged"
    assert s2["incremental"]["rewritten"] is False

    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    calls: list = []
    s3 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc3 = s3["incremental"]
    assert inc3["mode"] == "incremental" and inc3["reason"] == "changes"
    assert inc3["added"] == ["b.md"] and inc3["unchanged"] == 1
    assert inc3["embedded_chunks"] == inc3["rebuilt_chunks"] == len(_flat(calls))
    assert _search_docs("hr", "年假") == ["b.md"]


def test_ac9_corrupt_fingerprint_falls_back_full(capsys):
    cases = [
        ("fp_bad_sha", "fingerprint_corrupt",
         lambda db: _sql(db, "UPDATE doc_fingerprints SET sha256 = 'zz'"
                         " WHERE doc = 'a.md'")),
        ("fp_count", "fingerprint_corrupt",
         lambda db: _sql(db, "UPDATE meta SET value = '2'"
                         " WHERE key = 'n_docs'")),
        ("fp_ghost_chunk", "fingerprint_corrupt",
         lambda db: (_sql(db, "DELETE FROM doc_fingerprints"),
                     _sql(db, "UPDATE meta SET value = '0'"
                              " WHERE key = 'n_docs'"))),
        ("fp_schema_missing_col", "fingerprint_corrupt",
         lambda db: _replace_fp_schema(
             db, "CREATE TABLE doc_fingerprints ("
                 "doc TEXT PRIMARY KEY, sha256 TEXT NOT NULL,"
                 " size INTEGER NOT NULL)",
             ("doc", "sha256", "size"))),
        ("fp_schema_bad_type", "fingerprint_corrupt",
         lambda db: _replace_fp_schema(
             db, "CREATE TABLE doc_fingerprints ("
                 "doc TEXT PRIMARY KEY, sha256 TEXT NOT NULL,"
                 " size TEXT NOT NULL,"
                 " indexed_at INTEGER NOT NULL)")),
        ("fp_schema_no_pk", "fingerprint_corrupt",
         lambda db: _replace_fp_schema(
             db, "CREATE TABLE doc_fingerprints ("
                 "doc TEXT NOT NULL, sha256 TEXT NOT NULL,"
                 " size INTEGER NOT NULL,"
                 " indexed_at INTEGER NOT NULL)")),
        ("fp_schema_nullable", "fingerprint_corrupt",
         lambda db: _replace_fp_schema(
             db, "CREATE TABLE doc_fingerprints ("
                 "doc TEXT PRIMARY KEY, sha256 TEXT,"
                 " size INTEGER NOT NULL,"
                 " indexed_at INTEGER NOT NULL)")),
        ("fp_schema_extra_col", "fingerprint_corrupt",
         lambda db: _replace_fp_schema(
             db, "CREATE TABLE doc_fingerprints ("
                 "doc TEXT PRIMARY KEY, sha256 TEXT NOT NULL,"
                 " size INTEGER NOT NULL,"
                 " indexed_at INTEGER NOT NULL, extra TEXT)")),
        ("fp_vec_null", "vector_state_invalid",
         lambda db: _sql(db, "UPDATE chunks SET vec = NULL")),
        ("fp_vec_len", "vector_state_invalid",
         lambda db: _sql(db, "UPDATE chunks SET vec = zeroblob(5)")),
    ]
    for name, reason, mutate in cases:
        kb = _make_kb(name, {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
        first = build_kb.build(kb, embed_fn=_make_embed(4))
        assert first["has_vec"] is True
        db = kb / "kb.db"
        mutate(db)
        capsys.readouterr()
        s = build_kb.build(kb, embed_fn=_make_embed(4))
        inc = s["incremental"]
        assert inc["mode"] == "full" and inc["reason"] == reason, name
        assert inc["added"] == ["a.md"] and inc["updated"] == []
        assert inc["deleted"] == [] and inc["unchanged"] == 0
        assert inc["reused_chunks"] == 0
        assert inc["rebuilt_chunks"] == s["chunks"] == inc["embedded_chunks"]
        assert inc["rewritten"] is True
        assert s["has_vec"] is True and s["dim"] == 4
        out = capsys.readouterr().out
        assert reason in out
        m = _meta(db)
        assert m["has_vec"] == "1" and m["dim"] == "4"
        assert m["n_docs"] == "1" and m["n_chunks"] == str(s["chunks"])
        fps = _fps(db)
        assert fps is not None and set(fps) == {"a.md"}
        sha = fps["a.md"][0]
        assert len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)
        rows = _rows(db)
        assert rows and all(len(row[5]) == 16 for row in rows)
        assert _search_docs(name, "迟到") == ["a.md"]


def test_ac9_corrupt_index_falls_back_full(capsys):
    cases = [
        ("ci_chunks", lambda db: _sql(db, "DROP TABLE chunks")),
        ("ci_df", lambda db: _sql(db, "DROP TABLE df")),
        ("ci_meta", lambda db: _sql(db, "DROP TABLE meta")),
        ("ci_no_nchunks", lambda db: _sql(
            db, "DELETE FROM meta WHERE key = 'n_chunks'")),
        ("ci_no_hasvec", lambda db: _sql(
            db, "DELETE FROM meta WHERE key = 'has_vec'")),
        ("ci_nchunks_mismatch", lambda db: _sql(
            db, "UPDATE meta SET value = '999' WHERE key = 'n_chunks'")),
        ("ci_avgdl_bad", lambda db: _sql(
            db, "UPDATE meta SET value = 'abc' WHERE key = 'avgdl'")),
        ("ci_vec_null", lambda db: _sql(
            db, "UPDATE chunks SET vec = NULL")),
    ]
    for name, mutate in cases:
        kb = _make_kb(name, {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
        first = build_kb.build(kb, embed_fn=_make_embed(4))
        assert first["has_vec"] is True
        db = kb / "kb.db"
        mutate(db)
        capsys.readouterr()
        s = build_kb.build(kb, embed_fn=_make_embed(4))
        inc = s["incremental"]
        expected = ("vector_state_invalid" if name == "ci_vec_null"
                    else "index_corrupt")
        assert inc["mode"] == "full" and inc["reason"] == expected, name
        assert inc["added"] == ["a.md"] and inc["updated"] == []
        assert inc["deleted"] == [] and inc["unchanged"] == 0
        assert inc["reused_chunks"] == 0
        assert inc["rebuilt_chunks"] == s["chunks"] == inc["embedded_chunks"]
        assert inc["rewritten"] is True
        assert inc["reason"] in capsys.readouterr().out
        assert s["has_vec"] is True and s["dim"] == 4
        assert _meta(db)["n_chunks"] == str(s["chunks"])
        assert set(_fps(db)) == {"a.md"}
        assert _search_docs(name, "迟到") == ["a.md"]


def test_ac9_embed_config_change_forces_full(monkeypatch, capsys):
    monkeypatch.setenv("EMBED_BACKEND", "local")
    monkeypatch.setenv("EMBED_MODEL", "old-model")
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert _meta(db)["embed_model"] == "old-model"

    monkeypatch.setenv("EMBED_MODEL", "new-model")
    (kb / "a.md").write_text("# 考勤\n\n早退两次扣绩效。\n", encoding="utf-8")
    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    calls: list = []
    capsys.readouterr()
    s2 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc2 = s2["incremental"]
    assert inc2["mode"] == "full" and inc2["reason"] == "embed_config_changed"
    assert inc2["added"] == ["b.md"] and inc2["updated"] == ["a.md"]
    assert inc2["deleted"] == [] and inc2["unchanged"] == 0
    assert inc2["reused_chunks"] == 0
    assert inc2["rebuilt_chunks"] == s2["chunks"] == inc2["embedded_chunks"]
    assert inc2["rewritten"] is True
    assert "embed_config_changed" in capsys.readouterr().out
    m2 = _meta(db)
    assert m2["embed_model"] == "new-model" and m2["embed_backend"] == "local"
    assert m2["has_vec"] == "1" and m2["dim"] == "4"
    assert all(row[5] is not None and len(row[5]) == 16 for row in _rows(db))
    assert _search_docs("hr", "早退") == ["a.md"]
    assert _search_docs("hr", "年假") == ["b.md"]
    assert _search_docs("hr", "迟到") == []

    # 仅删除（无新块）且配置再次变化：仍走 incremental，保留旧向量与旧 model
    vecs_before = _doc_vecs(db)
    monkeypatch.setenv("EMBED_MODEL", "third-model")
    (kb / "b.md").unlink()
    calls.clear()
    s3 = build_kb.build(kb, embed_fn=_make_embed(4, calls=calls))
    inc3 = s3["incremental"]
    assert inc3["mode"] == "incremental" and inc3["reason"] == "changes"
    assert inc3["deleted"] == ["b.md"]
    assert inc3["added"] == [] and inc3["updated"] == []
    assert inc3["unchanged"] == 1
    assert inc3["embedded_chunks"] == 0 and calls == []
    m3 = _meta(db)
    assert m3["embed_model"] == "new-model" and m3["has_vec"] == "1"
    assert m3["dim"] == "4"
    assert _doc_vecs(db)["a.md"] == vecs_before["a.md"]

def test_ac9_unusable_index_no_docs_writes_empty_full():
    kb = _make_kb("hr_legacy", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    (kb / "a.md").unlink()
    _sql(db, "DROP TABLE doc_fingerprints")
    old_bytes = db.read_bytes()

    s = build_kb.build(kb, embed_fn=None)
    inc = s["incremental"]
    assert inc["mode"] == "full" and inc["reason"] == "legacy_index"
    assert inc["added"] == [] and inc["updated"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 0 and inc["reused_chunks"] == 0
    assert inc["rebuilt_chunks"] == 0 and inc["embedded_chunks"] == 0
    assert inc["rewritten"] is True
    assert s["skipped"] is False
    assert s["docs"] == 0 and s["chunks"] == 0 and s["terms"] == 0
    assert s["dim"] == 0 and s["has_vec"] is False
    assert (kb / "kb.db.bak").read_bytes() == old_bytes
    m = _meta(db)
    assert m["n_chunks"] == "0" and m["n_docs"] == "0" and m["avgdl"] == "0"
    assert m["has_vec"] == "0" and m["dim"] == "0"
    assert m["fingerprint_version"] == "1"
    assert _fps(db) == {}
    assert _search_docs("hr_legacy", "迟到") == []

    before = db.read_bytes()
    s2 = build_kb.build(kb, embed_fn=None)
    inc2 = s2["incremental"]
    assert s2["skipped"] is True and inc2["mode"] == "noop"
    assert inc2["reason"] == "no_docs" and inc2["rewritten"] is False
    assert db.read_bytes() == before

    kb2 = _make_kb("hr_bad", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb2, embed_fn=None)
    db2 = kb2 / "kb.db"
    (kb2 / "a.md").unlink()
    _sql(db2, "UPDATE meta SET value = '999' WHERE key = 'n_chunks'")
    s3 = build_kb.build(kb2, embed_fn=None)
    inc3 = s3["incremental"]
    assert inc3["mode"] == "full" and inc3["reason"] == "index_corrupt"
    assert inc3["rewritten"] is True and s3["skipped"] is False
    assert s3["docs"] == 0 and s3["chunks"] == 0
    assert _meta(db2)["n_chunks"] == "0" and _meta(db2)["n_docs"] == "0"
    assert (kb2 / "kb.db.bak").is_file()


def test_ac9_duplicate_doc_names_fallback_full(capsys):
    kb = _make_kb("hr", {
        "sub1/x.md": "# 甲\n\n苹果香蕉仅甲。\n",
        "sub2/x.md": "# 乙\n\n葡萄西瓜仅乙。\n",
        "c.md": "# 丙\n\n柠檬芒果仅丙。\n",
    })
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    inc = s["incremental"]
    assert inc["mode"] == "full" and inc["reason"] == "duplicate_doc_names"
    assert inc["added"] == ["c.md", "x.md"]
    assert inc["updated"] == [] and inc["deleted"] == []
    assert inc["unchanged"] == 0 and inc["reused_chunks"] == 0
    assert inc["rebuilt_chunks"] == s["chunks"]
    assert inc["embedded_chunks"] == s["chunks"]
    assert inc["rewritten"] is True
    out = capsys.readouterr().out
    assert "WARNING" in out and ("同名" in out or "重名" in out)
    assert _fps(db) is None
    assert not _table_exists(db, "doc_fingerprints")
    m = _meta(db)
    assert "fingerprint_version" not in m
    assert m["n_docs"] == "3"
    assert s["docs"] == 3
    assert _search_docs("hr", "苹果") == ["x.md"]
    assert _search_docs("hr", "葡萄") == ["x.md"]
    assert _search_docs("hr", "柠檬") == ["c.md"]

    s2 = build_kb.build(kb, embed_fn=_make_embed(4))
    inc2 = s2["incremental"]
    assert inc2["mode"] == "full" and inc2["reason"] == "duplicate_doc_names"
    assert inc2["added"] == ["c.md", "x.md"] and inc2["unchanged"] == 0
    assert inc2["rewritten"] is True
    assert _fps(db) is None


def test_ac9_fingerprint_version_bump_forces_full(monkeypatch, capsys):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    assert _meta(db)["fingerprint_version"] == "1"
    monkeypatch.setattr(build_kb, "FINGERPRINT_VERSION", "2")
    capsys.readouterr()
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    inc = s["incremental"]
    assert inc["mode"] == "full" and inc["reason"] == "fingerprint_version_mismatch"
    assert inc["added"] == ["a.md"] and inc["updated"] == []
    assert inc["deleted"] == [] and inc["unchanged"] == 0
    assert inc["reused_chunks"] == 0
    assert inc["rebuilt_chunks"] == s["chunks"] == inc["embedded_chunks"]
    assert inc["rewritten"] is True
    assert "fingerprint_version_mismatch" in capsys.readouterr().out
    assert _meta(db)["fingerprint_version"] == "2"
    assert set(_fps(db)) == {"a.md"}
    assert _search_docs("hr", "迟到") == ["a.md"]


# ---------------------------------------------------------------- AC10

def test_ac10_concurrent_rebuild_guarded(client_factory):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    c = _admin_client(client_factory)

    lock = kb_admin._lock_for("hr")
    assert lock.acquire(False) is True
    try:
        with pytest.raises(kb_admin.KbAdminError, match="正在重建"):
            kb_admin.rebuild_library("hr")
        r = c.post("/api/admin/kb/hr/rebuild")
        assert r.status_code == 409
    finally:
        lock.release()

    with _hold_os_lock(kb / "kb.lock"):
        with pytest.raises(build_kb.BuildBusyError, match="正在重建"):
            build_kb.build(kb, embed_fn=None)
        with pytest.raises(kb_admin.KbAdminError, match="正在重建"):
            kb_admin.rebuild_library("hr")
        r = c.post("/api/admin/kb/hr/rebuild")
        assert r.status_code == 409

    assert "kb.lock" in kb_admin.RESERVED_NAMES
    assert (kb / "kb.lock").is_file()
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.delete_document("hr", "kb.lock")
    assert (kb / "kb.lock").is_file()
    r = c.delete("/api/admin/kb/hr/docs/kb.lock")
    assert r.status_code == 400
    assert (kb / "kb.lock").is_file()


def test_ac10_cli_busy_nonzero():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    before = db.read_bytes()
    with _hold_os_lock(kb / "kb.lock"):
        proc = _run_cli(kb)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "正在重建" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert db.read_bytes() == before
    assert not list(kb.glob("kb.db.tmp*"))


def test_ac10_lock_held_through_replace(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    (kb / "a.md").write_text("# 考勤\n\n早退两次扣绩效。\n", encoding="utf-8")
    seen: dict = {}
    real_replace = build_kb.os.replace

    def hooked(src, dst):
        if str(src).endswith("kb.db.tmp") and str(dst).endswith("kb.db"):
            proc = _run_cli(kb)
            seen["probe"] = (proc.returncode, proc.stderr)
        return real_replace(src, dst)

    monkeypatch.setattr(build_kb.os, "replace", hooked)
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    assert "probe" in seen
    rc, stderr = seen["probe"]
    assert rc != 0
    assert "正在重建" in stderr
    assert "Traceback" not in stderr
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["updated"] == ["a.md"]
    assert _search_docs("hr", "早退") == ["a.md"]
    assert _search_docs("hr", "迟到") == []
    assert not list(kb.glob("kb.db.tmp*"))


def test_ac10_lock_error_fails_closed(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    db = kb / "kb.db"
    before = db.read_bytes()

    def boom_lock(path):
        raise OSError(errno.ENOLCK, "no lock support")

    with monkeypatch.context() as m:
        m.setattr(build_kb, "_acquire_file_lock", boom_lock)
        with pytest.raises(RuntimeError, match="知识库锁不可用") as exc_info:
            build_kb.build(kb, embed_fn=None)
    assert not isinstance(exc_info.value, build_kb.BuildBusyError)
    assert db.read_bytes() == before
    assert not list(kb.glob("kb.db.tmp*"))
    assert not (kb / "kb.db.bak").exists()

    def boom_locking(*args, **kwargs):
        raise OSError(errno.ENOLCK, "no lock support")

    with monkeypatch.context() as m:
        if os.name == "nt":
            m.setattr(build_kb.msvcrt, "locking", boom_locking)
        else:
            m.setattr(build_kb.fcntl, "flock", boom_locking)
        with pytest.raises(RuntimeError, match="知识库锁不可用") as exc_info2:
            build_kb.build(kb, embed_fn=None)
    assert not isinstance(exc_info2.value, build_kb.BuildBusyError)
    assert db.read_bytes() == before
    assert not list(kb.glob("kb.db.tmp*"))


def test_ac10_readonly_not_blocked():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=None)
    assert (kb / "kb.lock").is_file()
    assert (kb / "kb.lock").stat().st_size == 1
    with _hold_os_lock(kb / "kb.lock"):
        assert _search_docs("hr", "迟到") == ["a.md"]
        chunks = kb_admin.doc_chunks("hr", "a.md")
        assert chunks["total"] >= 1

    kb2 = _make_kb("hr2", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb2, embed_fn=None)
    (kb2 / "kb.lock").unlink()
    db2 = kb2 / "kb.db"
    before = db2.read_bytes()
    mtime = db2.stat().st_mtime_ns
    assert _search_docs("hr2", "迟到") == ["a.md"]
    assert kb_admin.doc_chunks("hr2", "a.md")["total"] >= 1
    assert not (kb2 / "kb.lock").exists()
    assert db2.read_bytes() == before and db2.stat().st_mtime_ns == mtime


# ---------------------------------------------------------------- AC11

def test_ac11_incremental_atomic_replace(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    old_bytes = db.read_bytes()
    (kb / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    seen: dict = {"calls": 0}
    real_replace = build_kb.os.replace

    def hooked(src, dst):
        if str(src).endswith("kb.db.tmp") and str(dst).endswith("kb.db"):
            seen["calls"] += 1
            seen["bytes_unchanged"] = db.read_bytes() == old_bytes
            seen["old_search"] = _search_docs("hr", "迟到")
            seen["new_absent"] = _search_docs("hr", "年假") == []
            seen["tmp_exists"] = (kb / "kb.db.tmp").is_file()
        return real_replace(src, dst)

    monkeypatch.setattr(build_kb.os, "replace", hooked)
    s = build_kb.build(kb, embed_fn=_make_embed(4))
    assert seen["calls"] == 1
    assert seen["bytes_unchanged"] is True
    assert seen["old_search"] == ["a.md"]
    assert seen["new_absent"] is True
    assert seen["tmp_exists"] is True
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["added"] == ["b.md"]
    assert inc["rewritten"] is True
    assert _search_docs("hr", "年假") == ["b.md"]
    assert db.read_bytes() != old_bytes
    assert not (kb / "kb.db.tmp").exists()


def test_ac11_replace_retry_and_fail_keeps_old(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n初始甲方案。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    bak = kb / "kb.db.bak"
    (kb / "a.md").write_text("# 考勤\n\n第二乙方案。\n", encoding="utf-8")
    real_replace = build_kb.os.replace
    state = {"n": 0, "sleeps": 0}

    def flaky(src, dst):
        if str(src).endswith("kb.db.tmp") and str(dst).endswith("kb.db"):
            state["n"] += 1
            if state["n"] == 1:
                raise OSError("busy")
        return real_replace(src, dst)

    def fake_sleep(_seconds):
        state["sleeps"] += 1

    with monkeypatch.context() as m:
        m.setattr(build_kb.os, "replace", flaky)
        m.setattr(time, "sleep", fake_sleep)
        s = build_kb.build(kb, embed_fn=_make_embed(4))
    assert state["n"] == 2
    assert state["sleeps"] >= 1
    inc = s["incremental"]
    assert inc["mode"] == "incremental" and inc["updated"] == ["a.md"]
    assert _search_docs("hr", "乙方") == ["a.md"]
    assert _search_docs("hr", "甲方") == []
    assert not (kb / "kb.db.tmp").exists()
    v2_bytes = db.read_bytes()

    (kb / "a.md").write_text("# 考勤\n\n第三丙方案。\n", encoding="utf-8")
    fail_state = {"n": 0}

    def always_fail(src, dst):
        if str(src).endswith("kb.db.tmp") and str(dst).endswith("kb.db"):
            fail_state["n"] += 1
            raise OSError("replace blocked")
        return real_replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(build_kb.os, "replace", always_fail)
        m.setattr(time, "sleep", lambda _s: None)
        with pytest.raises(OSError, match="replace blocked"):
            build_kb.build(kb, embed_fn=_make_embed(4))
    assert fail_state["n"] == 3
    assert db.read_bytes() == v2_bytes
    assert bak.is_file() and bak.read_bytes() == v2_bytes
    assert _search_docs("hr", "乙方") == ["a.md"]
    assert _search_docs("hr", "丙方") == []
    assert not (kb / "kb.db.tmp").exists()


def test_ac11_connect_or_write_failure_keeps_old(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n初始甲方案。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    old_bytes = db.read_bytes()
    (kb / "a.md").write_text("# 考勤\n\n第二乙方案。\n", encoding="utf-8")
    real_connect = sqlite3.connect

    def boom_connect(*args, **kwargs):
        if str(args[0]).endswith("kb.db.tmp"):
            raise RuntimeError("注入失败：connect")
        return real_connect(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(build_kb.sqlite3, "connect", boom_connect)
        with pytest.raises(RuntimeError, match="注入失败：connect"):
            build_kb.build(kb, embed_fn=_make_embed(4))
    assert db.read_bytes() == old_bytes
    assert not (kb / "kb.db.tmp").exists()
    assert not (kb / "kb.db.bak").exists()
    assert _search_docs("hr", "乙方") == []
    assert _search_docs("hr", "甲方") == ["a.md"]

    state = {"closed": False, "executemany": 0}

    class BoomConn:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, *args, **kwargs):
            return self._inner.execute(*args, **kwargs)

        def executemany(self, *args, **kwargs):
            state["executemany"] += 1
            raise RuntimeError("注入失败：executemany")

        def commit(self):
            return self._inner.commit()

        def close(self):
            state["closed"] = True
            return self._inner.close()

        def __getattr__(self, name):
            return getattr(self._inner, name)

    def wrap_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        if str(args[0]).endswith("kb.db.tmp"):
            return BoomConn(conn)
        return conn

    with monkeypatch.context() as m:
        m.setattr(build_kb.sqlite3, "connect", wrap_connect)
        with pytest.raises(RuntimeError, match="注入失败：executemany"):
            build_kb.build(kb, embed_fn=_make_embed(4))
    assert state["closed"] is True and state["executemany"] >= 1
    assert db.read_bytes() == old_bytes
    assert not (kb / "kb.db.tmp").exists()
    assert not (kb / "kb.db.bak").exists()
    assert _search_docs("hr", "乙方") == []
    assert _search_docs("hr", "甲方") == ["a.md"]

    s = build_kb.build(kb, embed_fn=_make_embed(4))
    assert s["incremental"]["mode"] == "incremental"
    assert s["incremental"]["updated"] == ["a.md"]
    assert _search_docs("hr", "乙方") == ["a.md"]
    assert _search_docs("hr", "甲方") == []


def test_ac11_keyboard_interrupt_keeps_db(monkeypatch):
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n初始甲方案。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    bak = kb / "kb.db.bak"
    old_bytes = db.read_bytes()
    (kb / "a.md").write_text("# 考勤\n\n第二乙方案。\n", encoding="utf-8")
    real_replace = build_kb.os.replace

    def interrupt(src, dst):
        if str(src).endswith("kb.db.tmp") and str(dst).endswith("kb.db"):
            raise KeyboardInterrupt()
        return real_replace(src, dst)

    monkeypatch.setattr(build_kb.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        build_kb.build(kb, embed_fn=_make_embed(4))
    assert db.read_bytes() == old_bytes
    assert bak.is_file()
    assert _search_docs("hr", "甲方") == ["a.md"]
    assert _search_docs("hr", "乙方") == []
    assert not (kb / "kb.db.tmp").exists()


# ---------------------------------------------------------------- AC12

def test_ac12_bak_single_previous_version():
    kb = _make_kb("hr", {"a.md": "# 考勤\n\n甲方案内容。\n"})
    build_kb.build(kb, embed_fn=_make_embed(4))
    db = kb / "kb.db"
    bak = kb / "kb.db.bak"
    assert not bak.exists()

    (kb / "a.md").write_text("# 考勤\n\n乙方案内容。\n", encoding="utf-8")
    s2 = build_kb.build(kb, embed_fn=_make_embed(4))
    assert s2["incremental"]["mode"] == "incremental"
    assert bak.is_file()
    bak_contents = _all_contents(bak)
    assert any("甲方案" in c for c in bak_contents)
    assert not any("乙方案" in c for c in bak_contents)

    (kb / "a.md").write_text("# 考勤\n\n丙方案内容。\n", encoding="utf-8")
    s3 = build_kb.build(kb, embed_fn=_make_embed(4))
    assert s3["incremental"]["mode"] == "incremental"
    bak_contents = _all_contents(bak)
    assert any("乙方案" in c for c in bak_contents)
    assert not any("丙方案" in c for c in bak_contents)
    assert any("丙方案" in c for c in _all_contents(db))
    assert sorted(p.name for p in kb.glob("kb.db.bak*")) == ["kb.db.bak"]
    assert not list(kb.glob("kb.db.tmp*"))


# ---------------------------------------------------------------- AC13

def test_ac13_endpoint_changes_searchable_immediately(client_factory):
    c = _admin_client(client_factory)
    assert c.post("/api/admin/kb", json={"name": "hr"}).status_code == 200
    doc1 = "# 考勤\n\n迟到三次扣绩效。\n".encode("utf-8")
    r = c.post("/api/admin/kb/hr/docs?doc=考勤.md", content=doc1, headers=OCTET)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rebuild"]["skipped"] is False
    assert body["rebuild"]["incremental"]["mode"] == "full"
    r = c.get("/api/admin/kb/hr/search?q=迟到")
    assert r.status_code == 200
    assert [x["doc"] for x in r.json()["fused"]] == ["考勤.md"]
    r = c.get("/api/admin/kb/hr/chunks?doc=考勤.md")
    assert r.status_code == 200 and r.json()["total"] >= 1

    doc1b = "# 考勤\n\n年假五天。\n".encode("utf-8")
    r = c.post("/api/admin/kb/hr/docs?doc=考勤.md", content=doc1b, headers=OCTET)
    assert r.status_code == 200, r.text
    reb = r.json()["rebuild"]["incremental"]
    assert reb["mode"] == "incremental" and reb["updated"] == ["考勤.md"]
    assert c.get("/api/admin/kb/hr/search?q=迟到").json()["fused"] == []
    assert [x["doc"] for x in c.get("/api/admin/kb/hr/search?q=年假").json()["fused"]] == ["考勤.md"]

    doc2 = "# 请假\n\n请假流程说明。\n".encode("utf-8")
    r = c.post("/api/admin/kb/hr/docs?doc=请假.md", content=doc2, headers=OCTET)
    assert r.status_code == 200, r.text
    r = c.delete("/api/admin/kb/hr/docs/考勤.md")
    assert r.status_code == 200, r.text
    reb = r.json()["rebuild"]["incremental"]
    assert reb["mode"] == "incremental" and reb["deleted"] == ["考勤.md"]
    assert c.get("/api/admin/kb/hr/search?q=年假").json()["fused"] == []
    assert [x["doc"] for x in c.get("/api/admin/kb/hr/search?q=请假流程").json()["fused"]] == ["请假.md"]
    assert c.get("/api/admin/kb/hr/chunks?doc=考勤.md").status_code == 400

    r = c.delete("/api/admin/kb/hr/docs/请假.md")
    assert r.status_code == 200, r.text
    reb = r.json()["rebuild"]
    assert reb["skipped"] is False and reb["docs"] == 0 and reb["chunks"] == 0
    assert reb["incremental"]["mode"] == "incremental"
    assert reb["incremental"]["rewritten"] is True
    r = c.get("/api/admin/kb/hr/search?q=请假流程")
    assert r.status_code == 200
    assert r.json()["fused"] == [] and r.json()["mode"] == "empty"

    actions = {row["action"] for row in audit.query(limit=100)}
    for expected in ("新建知识库", "知识库文档上传", "知识库文档删除",
                     "重建知识库索引"):
        assert expected in actions, expected


def test_ac13_import_single_incremental_rebuild(client_factory, monkeypatch):
    c = _admin_client(client_factory)
    assert c.post("/api/admin/kb", json={"name": "hr"}).status_code == 200
    existing_text = "# 现有\n\n苹果香蕉。\n"
    new_text = "# 新增\n\n葡萄柚子。\n"
    old_text = "# 旧版\n\n冬瓜西瓜。\n"
    updated_text = "# 旧版\n\n南瓜北瓜。\n"
    for name, text in (("existing.md", existing_text), ("old.md", old_text)):
        r = c.post(f"/api/admin/kb/hr/docs?doc={name}",
                   content=text.encode("utf-8"), headers=OCTET)
        assert r.status_code == 200, r.text
    db = config.KB_HOME / "hr" / "kb.db"
    existing_rows_before = [row for row in _rows(db) if row[0] == "existing.md"]
    existing_fp_before = _fps(db)["existing.md"]

    calls = {"n": 0}
    orig_rebuild = kb_admin.rebuild_library

    def counted(name):
        calls["n"] += 1
        return orig_rebuild(name)

    monkeypatch.setattr(kb_admin, "rebuild_library", counted)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("existing.md", existing_text)
        zf.writestr("new.md", new_text)
        zf.writestr("old.md", updated_text)
    r = c.post("/api/admin/kb/hr/import?overwrite=1", content=buf.getvalue(),
               headers=OCTET)
    assert r.status_code == 200, r.text
    body = r.json()
    assert calls["n"] == 1, "整批导入只能触发一次 rebuild"
    assert len(body["imported"]) == 3
    reb = body["rebuild"]["incremental"]
    assert reb["mode"] == "incremental" and reb["reason"] == "changes"
    assert reb["added"] == ["new.md"] and reb["updated"] == ["old.md"]
    assert reb["deleted"] == [] and reb["unchanged"] == 1
    assert reb["reused_chunks"] == len(existing_rows_before)
    assert reb["rebuilt_chunks"] == 2 and reb["embedded_chunks"] == 0
    assert reb["rewritten"] is True
    existing_rows_after = [row for row in _rows(db) if row[0] == "existing.md"]
    assert existing_rows_after == existing_rows_before
    assert _fps(db)["existing.md"] == existing_fp_before

    assert [x["doc"] for x in c.get("/api/admin/kb/hr/search?q=苹果").json()["fused"]] == ["existing.md"]
    assert [x["doc"] for x in c.get("/api/admin/kb/hr/search?q=葡萄").json()["fused"]] == ["new.md"]
    assert [x["doc"] for x in c.get("/api/admin/kb/hr/search?q=南瓜").json()["fused"]] == ["old.md"]
    assert c.get("/api/admin/kb/hr/search?q=冬瓜").json()["fused"] == []


# ---------------------------------------------------------------- GUARD

def test_guard1_search_and_readonly_unchanged():
    assert build_kb.tokenize("迟到三次 Test123") == ["test123", "迟到", "到三", "三次"]
    assert build_kb.chunk_markdown("# 标题\n\n正文一\n\n## 小节\n\n正文二\n") == [
        ("标题", "正文一"), ("小节", "正文二")]
    assert build_kb.CHUNK_MAX == 500
    assert build_kb._EMBED_BATCH == 32
    assert kb_admin._RRF_K == 60
    assert kb_admin._SEARCH_TOPN == 20

    kb = _make_kb("hr", {
        "a.md": "# 考勤\n\n迟到三次扣绩效。\n",
        "b.md": "# 考勤\n\n迟到一次扣绩效。\n",
    })
    build_kb.build(kb, embed_fn=None)
    (kb / "kb.lock").unlink(missing_ok=True)
    db = kb / "kb.db"
    before = db.read_bytes()
    mtime = db.stat().st_mtime_ns
    first = _search_docs("hr", "迟到")
    second = _search_docs("hr", "迟到")
    assert first == second and set(first) == {"a.md", "b.md"}
    chunks = kb_admin.doc_chunks("hr", "a.md")
    assert chunks["total"] >= 1
    assert not (kb / "kb.lock").exists()
    assert db.read_bytes() == before and db.stat().st_mtime_ns == mtime
    s = build_kb.build(kb, embed_fn=None)
    assert s["skipped"] is False and s["docs"] == 2
    assert _search_docs("hr", "迟到") == first


def test_guard2_kb_regression_suite():
    assert "doc_fingerprints" not in server_db.PG_TABLES
    psycopg = pytest.importorskip("psycopg")
    assert psycopg is not None
    from tools import migrate_db
    assert "doc_fingerprints" not in migrate_db.STATE_TABLES
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for banned in ("filelock", "portalocker"):
        assert banned not in req
    source = Path(build_kb.__file__).read_text(encoding="utf-8").lower()
    for banned in ("filelock", "portalocker"):
        assert f"import {banned}" not in source
        assert f"from {banned}" not in source
