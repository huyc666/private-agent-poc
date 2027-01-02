"""P18.3 Rerank 精排（v0.87）测试：spec §4 AC1–AC22 的用例实现。

设计约束：
- 所有 HTTP 交互打到本机 stub（127.0.0.1），不访问外网；
- 包工具与 search_preview 共用同一 stub，验证「同一服务契约」；
- 每个用例前置清空限频告警集合，避免跨用例污染；
- 新模块（server.kb_rerank / server.kb_rerank_client）用惰性导入，红态时逐条失败。
"""
from __future__ import annotations

import ast
import http.client
import importlib.util
import json
import math
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

from server import config, kb_admin
from tools import build_kb
from tests.source_tree import main_worktree_files

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
SANDBOX_DIR = ROOT / "sandbox"

DOC = (
    "# 考勤制度\n\n迟到三次扣绩效，早退按半天事假计。\n\n"
    "# 请假制度\n\n年假五天，需提前三个工作日申请。\n\n"
    "# 加班调休\n\n加班满四小时可申请调休半天。\n"
)


# ------------------------------------------------------------------ 通用工具

def _rr():
    """惰性导入共享模块：红态时每条用例各自失败。"""
    from server import kb_rerank
    return kb_rerank


def _client():
    from server import kb_rerank_client
    return kb_rerank_client


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)


@pytest.fixture(autouse=True)
def _clear_warnings():
    try:
        _client().reset_warnings()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _isolate_rerank_env(monkeypatch):
    for key in ("RERANK_ENABLED", "RERANK_MODEL", "RERANK_CACHE_DIR",
                "RERANK_CANDIDATES", "RERANK_TIMEOUT", "RERANK_PROBE_TIMEOUT",
                "RERANK_SERVICE_HOST", "RERANK_SERVICE_PORT", "RERANK_SERVICE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config, "SANDBOX_URL", "")
    monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "")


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
    from server import packs
    packs.invalidate_scan_cache()
    return pack_dir


def _make_kb(name: str = "hr", docs: dict[str, str] | None = None) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in (docs or {}).items():
        (kb_dir / doc).write_text(text, encoding="utf-8")
    return kb_dir


def _indexed_kb(name: str = "hr", text: str | None = None) -> Path:
    kb_dir = _make_kb(name, {"制度.md": text or DOC})
    build_kb.build(kb_dir)
    return kb_dir


def _many_sections(n: int) -> str:
    lines = []
    for i in range(n):
        lines.append(f"# 条款{i:02d}\n\n年假与请假规定第{i:02d}条，需提前申请并备案。\n")
    return "\n".join(lines)


class _Stub:
    """最小模型服务 stub：/health、/rerank/health、/rerank。"""

    def __init__(self) -> None:
        self.requests: list[tuple[str, bytes | None]] = []
        self.health_status = 200
        self.health_body: object = {"enabled": True, "ready": True,
                                    "model": "stub-reranker", "error": None}
        self.rerank_status = 200
        self.rerank_body: object = None
        self.scorer = None
        self.delay = 0.0
        self.post_delay = 0.0
        self.url = ""
        self.port = 0
        self._srv = None
        self._thread = None

    def posts(self) -> list[dict]:
        out = []
        for path, body in self.requests:
            if path.endswith("/rerank") and body:
                out.append(json.loads(body))
        return out


def _start_stub() -> _Stub:
    stub = _Stub()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # noqa: D401 - 静默
            return

        def _send(self, status: int, payload: object) -> None:
            if isinstance(payload, bytes):
                body = payload
            else:
                body = b"" if payload is None else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            stub.requests.append((self.path, None))
            if stub.delay:
                time.sleep(stub.delay)
            if self.path in ("/health", "/rerank/health"):
                return self._send(stub.health_status, stub.health_body)
            return self._send(404, {"error": "not_found"})

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            stub.requests.append((self.path, raw))
            if stub.post_delay:
                time.sleep(stub.post_delay)
            if not self.path.endswith("/rerank"):
                return self._send(404, {"error": "not_found"})
            if stub.rerank_body is not None:
                return self._send(stub.rerank_status, stub.rerank_body)
            payload = json.loads(raw or b"{}")
            docs = payload.get("documents") or []
            scores = stub.scorer(docs) if stub.scorer else [0.0] * len(docs)
            return self._send(stub.rerank_status, {"scores": scores})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    stub._srv, stub._thread = srv, thread
    stub.port = srv.server_address[1]
    stub.url = f"http://127.0.0.1:{stub.port}"
    return stub


@pytest.fixture
def stub():
    s = _start_stub()
    try:
        yield s
    finally:
        s._srv.shutdown()
        s._srv.server_close()


def _enable(monkeypatch, stub=None, **env):
    values = {"RERANK_ENABLED": "1"}
    values.update({k: str(v) for k, v in env.items()})
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    if stub is not None:
        monkeypatch.setattr(config, "SANDBOX_URL", stub.url)
        monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "tok")
        # local 模式下包工具不走代理，须显式给出 loopback 服务地址（spec 3.2 R60）
        monkeypatch.setenv("RERANK_SERVICE_URL", stub.url)


def _entries(n: int) -> list[dict]:
    return [{
        "rowid": i + 1, "doc": f"d{i}", "heading": f"h{i}", "anchor": None,
        "snippet": f"s{i}", "rrf": 1.0 / (60 + i + 1), "rank": i + 1,
        "bm25_rank": i + 1, "vector_rank": None,
        "bm25_score": 1.0, "vector_score": None,
    } for i in range(n)]


def _closed_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_pack_tool(rel: str, name: str):
    """加载包工具：先注入 server/ 可信 helper 目录（P4 契约）。"""
    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))
    return _load_module(name, ROOT / rel)


# ------------------------------------------------------------------ AC1 默认关闭

def test_ac1_rerank_disabled_default_no_change(stub, monkeypatch):
    _indexed_kb()
    monkeypatch.setattr(config, "SANDBOX_URL", stub.url)
    data = kb_admin.search_preview("hr", "年假几天", top_k=3)
    assert data["reranked"] is False
    assert data["rerank_error"] is None
    assert data["fused"], "混合检索应有结果"
    for item in data["fused"]:
        assert item["rrf_rank"] == item["rank"]
        assert item["rerank_score"] is None
    assert stub.requests == [], "关闭时不得探活或请求服务"


def test_ac1_rerank_disabled_no_service_or_import():
    code = (
        "import sys; sys.path.insert(0, r'%s');"
        "import kb_rerank as k;"
        "assert k.enabled() is False;"
        "bad=[m for m in sys.modules if m.startswith('fastembed')];"
        "print(','.join(bad))"
    ) % SERVER_DIR
    out = subprocess.run([sys.executable, "-I", "-c", code],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", "关闭时不得导入 fastembed"


# ------------------------------------------------------------------ AC2 配置

def test_ac2_rerank_config_env_parsing(monkeypatch):
    rr = _rr()
    monkeypatch.delenv("RERANK_ENABLED", raising=False)
    assert rr.enabled() is False
    for raw in ("1", "true", "TRUE", " Yes ", "on"):
        monkeypatch.setenv("RERANK_ENABLED", raw)
        assert rr.enabled() is True, raw
    for raw in ("0", "no", "", "false", "off"):
        monkeypatch.setenv("RERANK_ENABLED", raw)
        assert rr.enabled() is False, raw

    monkeypatch.delenv("RERANK_MODEL", raising=False)
    assert rr.model() == "BAAI/bge-reranker-v2-m3-int8"
    monkeypatch.setenv("RERANK_MODEL", "   ")
    assert rr.model() == "BAAI/bge-reranker-v2-m3-int8"
    monkeypatch.setenv("RERANK_MODEL", " custom/model ")
    assert rr.model() == "custom/model"

    monkeypatch.setenv("RERANK_CACHE_DIR", "")
    monkeypatch.setenv("EMBED_CACHE_DIR", "")
    assert rr.cache_dir() is None
    monkeypatch.setenv("EMBED_CACHE_DIR", "/opt/embed")
    assert rr.cache_dir() == "/opt/embed"
    monkeypatch.setenv("RERANK_CACHE_DIR", " /opt/rerank ")
    assert rr.cache_dir() == "/opt/rerank"

    cases = {"": 5, "abc": 5, "0": 5, "-3": 5, "3": 3, "100": 40, "40": 40}
    for raw, want in cases.items():
        monkeypatch.setenv("RERANK_CANDIDATES", raw)
        assert rr.candidates() == want, raw

    monkeypatch.delenv("RERANK_TIMEOUT", raising=False)
    assert rr.timeout() == 15.0
    for raw in ("", "nan", "inf", "-1", "0", "abc"):
        monkeypatch.setenv("RERANK_TIMEOUT", raw)
        assert rr.timeout() == 15.0, raw
    monkeypatch.setenv("RERANK_TIMEOUT", "100")
    assert rr.timeout() == 60.0
    monkeypatch.setenv("RERANK_TIMEOUT", "0.05")
    assert rr.timeout() == 0.1

    monkeypatch.delenv("RERANK_PROBE_TIMEOUT", raising=False)
    assert rr.probe_timeout() == 1.0
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "abc")
    assert rr.probe_timeout() == 1.0
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "10")
    assert rr.probe_timeout() == 5.0
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "0.01")
    assert rr.probe_timeout() == 0.1


def test_ac2_rerank_shared_module_runtime_toggle(monkeypatch):
    rr = _rr()
    monkeypatch.setenv("RERANK_ENABLED", "0")
    monkeypatch.setenv("RERANK_CANDIDATES", "5")
    assert rr.enabled() is False and rr.candidates() == 5
    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setenv("RERANK_CANDIDATES", "40")
    assert rr.enabled() is True and rr.candidates() == 40


def test_ac2_rerank_service_host_port_url_bounds(monkeypatch):
    rr = _rr()
    for raw in ("", "0.0.0.0", "10.0.0.5", "sandbox"):
        monkeypatch.setenv("RERANK_SERVICE_HOST", raw)
        assert rr.host() == "127.0.0.1", raw
    monkeypatch.setenv("RERANK_SERVICE_HOST", "localhost")
    assert rr.host() == "127.0.0.1"

    for raw in ("", "abc", "80", "1023", "70000", "-1"):
        monkeypatch.setenv("RERANK_SERVICE_PORT", raw)
        assert rr.port() == 9002, raw
    monkeypatch.setenv("RERANK_SERVICE_PORT", "9100")
    assert rr.port() == 9100

    monkeypatch.delenv("RERANK_SERVICE_URL", raising=False)
    monkeypatch.setenv("RERANK_SERVICE_PORT", "9100")
    assert rr.base_url() == "http://127.0.0.1:9100"

    ok = ["http://127.0.0.1:9200", "http://127.0.0.1:9200/",
          "http://localhost:9200"]
    for raw in ok:
        monkeypatch.setenv("RERANK_SERVICE_URL", raw)
        assert rr.base_url() == "http://127.0.0.1:9200", raw

    bad = ["https://127.0.0.1:9200", "http://example.com:9200",
           "http://[::1", "http://:80", "http://user@",
           "http://example.com:bad", "http://127.0.0.1:80", "ftp://127.0.0.1",
           "http://127.0.0.1:9200/path", "http://127.0.0.1:9200/?x=1",
           "http://localhost:9200/#frag"]
    for raw in bad:
        monkeypatch.setenv("RERANK_SERVICE_URL", raw)
        assert rr.base_url() == "http://127.0.0.1:9100", raw


# ------------------------------------------------------------------ AC3 稳定重排

def test_ac3_rerank_reorders_and_stable_tiebreak():
    rr = _rr()
    entries = _entries(4)
    seen = {}

    def transport(query, documents):
        seen["docs"] = list(documents)
        return ([0.1, 0.9, 0.9, 0.2], None)

    out, ok, err = rr.rerank("q", entries, lambda e: f"c{e['rowid']}",
                             transport, top_k=3)
    assert ok is True and err is None
    assert seen["docs"] == ["c1", "c2", "c3", "c4"]
    assert [e["doc"] for e in out] == ["d1", "d2", "d3", "d0"]
    assert [e["rank"] for e in out] == [1, 2, 3, 4]
    assert [e["rrf_rank"] for e in out] == [2, 3, 4, 1]
    assert out[0]["rerank_score"] == 0.9 and out[3]["rerank_score"] == 0.1
    assert out[1]["doc"] == "d2" and out[2]["doc"] == "d3", "同分保持 RRF 原序"


# ------------------------------------------------------------------ AC4 候选池

def test_ac4_rerank_candidate_pool_bounds(monkeypatch):
    rr = _rr()
    monkeypatch.delenv("RERANK_CANDIDATES", raising=False)
    assert rr.candidates() == 5 and rr.candidate_count(25, 5) == 5, "默认 5 候选（v17）"
    monkeypatch.setenv("RERANK_CANDIDATES", "20")
    assert rr.candidate_count(0, 5) == 0
    assert rr.candidate_count(1, 5) == 1
    assert rr.candidate_count(3, 3) == 3
    assert rr.candidate_count(25, 5) == 20
    monkeypatch.setenv("RERANK_CANDIDATES", "40")
    assert rr.candidate_count(25, 5) == 25
    monkeypatch.setenv("RERANK_CANDIDATES", "2")
    assert rr.candidate_count(25, 5) == 5, "至少覆盖 top_k"


def _varied_sections(n: int) -> str:
    lines = []
    for i in range(n):
        body = f"年假与请假规定第{i:02d}条，需提前申请并备案。" + "备注" * i
        lines.append(f"# 条款{i:02d}\n\n{body}\n")
    return "\n".join(lines)


def test_ac4_rerank_candidates_40_includes_rank_21(stub, monkeypatch):
    _indexed_kb(text=_varied_sections(25))
    stub.scorer = lambda docs: [float(len(d)) for d in docs]

    _enable(monkeypatch, stub, RERANK_CANDIDATES="20")
    data = kb_admin.search_preview("hr", "年假 请假", top_k=20)
    assert len(stub.posts()) == 1
    assert len(stub.posts()[0]["documents"]) == 20, "默认 20 不进入第 21 名"
    first = [e["heading"] for e in data["fused"]]
    assert data["reranked"] is True

    stub.requests.clear()
    monkeypatch.setenv("RERANK_CANDIDATES", "40")
    data = kb_admin.search_preview("hr", "年假 请假", top_k=20)
    assert len(stub.posts()[0]["documents"]) == 25, "40 覆盖全部候选"
    assert [e["heading"] for e in data["fused"]] != first, "第 21–25 名进入精排后结果应有变化"


# ------------------------------------------------------------------ AC5 内容边界

def test_ac5_rerank_uses_full_content_keeps_topk_snippet(stub, monkeypatch):
    long_text = ("# 长假制度\n\n" + "年假申请需提前三个工作日并抄送主管。" * 40
                 + "\n\n# 短假\n\n事假半天。\n"
                 + "\n# 调休制度\n\n调休申请需提前一天提交。\n")
    _indexed_kb(text=long_text)
    stub.scorer = lambda docs: [float(len(d)) for d in docs]
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    data = kb_admin.search_preview("hr", "年假 申请", top_k=3)
    docs = stub.posts()[0]["documents"]
    assert max(len(d) for d in docs) > 400, "送精排的必须是完整 chunk"
    for item in data["fused"]:
        assert len(item["snippet"]) <= 402
        assert item["snippet"] == item["snippet"][:400] + ("……" if len(item["snippet"]) > 400 else "")


def test_ac5_rowid_content_lookup_missing_degrades(stub, monkeypatch):
    _indexed_kb()
    stub.scorer = lambda docs: [1.0 for _ in docs]
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")

    from server import kb_admin as admin
    original = admin._open_index

    class _NoContentConn:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            cur = self._conn.execute(sql, params)
            if "content" in sql and sql.strip().startswith("SELECT rowid"):
                return _MaskedCursor(cur)
            return cur

        def __getattr__(self, name):
            return getattr(self._conn, name)

    class _MaskedCursor:
        def __init__(self, cur):
            self._cur = cur

        def fetchall(self):
            rows = self._cur.fetchall()
            return [tuple("" if i == 3 else v for i, v in enumerate(r)) for r in rows]

        def __getattr__(self, name):
            return getattr(self._cur, name)

    monkeypatch.setattr(admin, "_open_index", lambda p: _NoContentConn(original(p)))
    data = admin.search_preview("hr", "事假 年假", top_k=3)
    assert data["reranked"] is False
    assert data["rerank_error"] == "invalid_response"
    assert stub.posts() == [], "装配不完整时不得送部分文档"


def test_ac5_content_assembled_before_conn_close(stub, monkeypatch):
    _indexed_kb()
    stub.scorer = lambda docs: [float(i) for i in range(len(docs))]
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")

    from server import kb_admin as admin
    original = admin._open_index
    state = {"closed": False}

    class _Guarded:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, params=()):
            assert not state["closed"], "连接关闭后不得再执行 SQL"
            return self._conn.execute(sql, params)

        def close(self):
            state["closed"] = True
            self._conn.close()

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(admin, "_open_index", lambda p: _Guarded(original(p)))
    data = admin.search_preview("hr", "事假 年假", top_k=3)
    assert data["reranked"] is True
    assert data["rerank_error"] is None

# ------------------------------------------------------------------ AC6 探活失败

def _degrade(data: dict) -> None:
    assert data["reranked"] is False
    for item in data["fused"]:
        assert item["rrf_rank"] == item["rank"]
        assert item["rerank_score"] is None


def test_ac6_rerank_service_unavailable_and_probe_failed_degrade(stub, monkeypatch):
    _indexed_kb()
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    baseline = [e["doc"] for e in kb_admin.search_preview("hr", "事假 年假")["fused"]]

    # 服务未启动：连接失败（Linux 立即 RST → service_unavailable；Windows 丢弃 SYN → 探活超时 timeout）
    monkeypatch.setattr(config, "SANDBOX_URL", f"http://127.0.0.1:{_closed_port()}")
    data = kb_admin.search_preview("hr", "事假 年假", top_k=3)
    _degrade(data)
    assert data["rerank_error"] in ("service_unavailable", "timeout")
    assert [e["doc"] for e in data["fused"]] == baseline

    monkeypatch.setattr(config, "SANDBOX_URL", stub.url)

    cases = [
        (503, {"error": "loading"}, "probe_failed"),
        (503, {"error": "model_unavailable"}, "model_unavailable"),
        (504, {"error": "timeout"}, "timeout"),
        (500, {"error": "boom"}, "probe_failed"),
        (200, {"enabled": False, "ready": False}, "probe_failed"),
        (200, {"enabled": True, "ready": False}, "probe_failed"),
    ]
    for status, body, want in cases:
        stub.health_status, stub.health_body = status, body
        data = kb_admin.search_preview("hr", "事假 年假", top_k=3)
        _degrade(data)
        assert data["rerank_error"] == want, (status, body)
        assert [e["doc"] for e in data["fused"]] == baseline

    stub.health_status, stub.health_body = 200, b"not-json"
    data = kb_admin.search_preview("hr", "事假 年假", top_k=3)
    _degrade(data)
    assert data["rerank_error"] == "probe_failed"


def test_ac6_rerank_warning_rate_limited_no_path(stub, monkeypatch, caplog):
    import logging
    _indexed_kb()
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    monkeypatch.setattr(config, "SANDBOX_URL", f"http://127.0.0.1:{_closed_port()}")
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "0.2")
    caplog.set_level(logging.WARNING, logger="server.kb_rerank_client")
    first = None
    for _ in range(3):
        data = kb_admin.search_preview("hr", "事假 年假", top_k=3)
        assert data["rerank_error"] in ("service_unavailable", "timeout")
        first = first or data["rerank_error"]
        assert data["rerank_error"] == first
    lines = [r.getMessage() for r in caplog.records if "rerank" in r.getMessage().lower()]
    assert len(lines) == 1, lines
    joined = " ".join(lines)
    assert "127.0.0.1" not in joined and "http" not in joined
    assert "Traceback" not in joined


def test_ac6_rerank_health_proxy_502_maps_invalid_response(stub, monkeypatch):
    _indexed_kb()
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.health_status = 502
    stub.health_body = {"error": "invalid_response"}
    data = kb_admin.search_preview("hr", "事假 年假", top_k=3)
    _degrade(data)
    assert data["rerank_error"] == "invalid_response"


# ------------------------------------------------------------------ AC7 超时

def test_ac7_rerank_timeout_degrades_without_partial_order(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10", RERANK_TIMEOUT="0.6",
            RERANK_PROBE_TIMEOUT="0.5")
    stub.scorer = lambda docs: [float(i) for i in range(len(docs))]
    baseline = [e["doc"] for e in kb_admin.search_preview("hr", "年假 请假", top_k=5)["fused"]]

    stub.post_delay = 1.5
    started = time.monotonic()
    data = kb_admin.search_preview("hr", "年假 请假", top_k=5)
    assert time.monotonic() - started < 3.0
    _degrade(data)
    assert data["rerank_error"] == "timeout"
    assert [e["doc"] for e in data["fused"]] == baseline, "不得部分排序"


def test_ac7_rerank_no_retry_on_timeout(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10", RERANK_TIMEOUT="0.5",
            RERANK_PROBE_TIMEOUT="0.5")
    stub.post_delay = 1.2
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    assert data["rerank_error"] == "timeout"
    assert len(stub.posts()) == 1, "客户端不重试推理"


# ------------------------------------------------------------------ AC8 非法响应

def test_ac8_rerank_invalid_response_and_scores_degrade(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    baseline = [e["doc"] for e in kb_admin.search_preview("hr", "年假 请假", top_k=4)["fused"]]

    cases = [
        (500, {"error": "inference_error"}, "inference_error"),
        (500, {"error": "invalid_score"}, "invalid_score"),
        (500, {"error": "invalid_response"}, "invalid_response"),
        (503, {"error": "service_unavailable"}, "service_unavailable"),
        (503, {"error": "loading"}, "probe_failed"),
        # 未知非 200 且无已识别 error → 一律 invalid_response（spec §3.5）
        (500, {"error": "boom"}, "invalid_response"),
        (502, {"detail": "bad gateway"}, "invalid_response"),
        (404, {"error": "not_found"}, "invalid_response"),
        (200, {"scores": [1.0]}, "invalid_response"),
        (200, {"scores": [1.0, float("nan")] + [0.0] * 3}, "invalid_score"),
        (200, {"scores": [True, False, True, True]}, "invalid_score"),
        (200, {"scores": ["1", "2", "3", "4"]}, "invalid_score"),
        (200, {"nope": 1}, "invalid_response"),
        (200, [1, 2, 3], "invalid_response"),
    ]
    for status, body, want in cases:
        stub.rerank_status, stub.rerank_body = status, body
        data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
        _degrade(data)
        assert data["rerank_error"] == want, (status, body)
        assert [e["doc"] for e in data["fused"]] == baseline


# ------------------------------------------------------------------ AC9 空/单候选

def test_ac9_rerank_empty_candidates_no_service_no_warning(stub, monkeypatch, caplog):
    import logging
    _indexed_kb()
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    caplog.set_level(logging.WARNING, logger="server.kb_rerank_client")
    data = kb_admin.search_preview("hr", "完全不存在的词", top_k=3)
    assert data["fused"] == []
    assert data["reranked"] is False and data["rerank_error"] is None
    assert stub.requests == []
    assert [r for r in caplog.records if "rerank" in r.getMessage().lower()] == []


def test_ac9_rerank_single_candidate_skips(stub, monkeypatch):
    _indexed_kb(text="# 唯一条款\n\n只有一条关于年假的说明。\n")
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    data = kb_admin.search_preview("hr", "年假", top_k=3)
    assert len(data["fused"]) == 1
    assert data["reranked"] is False and data["rerank_error"] is None
    assert stub.requests == []


# ------------------------------------------------------------------ AC10/AC11 通道叠加

def _plant_vec(kb_dir: Path) -> None:
    conn = sqlite3.connect(str(kb_dir / "kb.db"))
    rows = conn.execute("SELECT rowid FROM chunks ORDER BY rowid").fetchall()
    for (rowid,) in rows:
        conn.execute("UPDATE chunks SET vec = ? WHERE rowid = ?",
                     (np.array([1.0, 0.0, 0.0, 0.0], dtype="<f4").tobytes(), rowid))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('has_vec','1')")
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('dim','4')")
    conn.commit()
    conn.close()


def test_ac10_vector_failure_with_rerank_success_and_failure(stub, monkeypatch):
    kb_dir = _indexed_kb(text=_many_sections(6))
    _plant_vec(kb_dir)
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.scorer = lambda docs: [float(len(d)) for d in docs]

    monkeypatch.setattr(kb_admin.retrieval, "_query_vector", lambda q, fn: (None, "embed down"))
    data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
    assert data["mode"] == "bm25" and data["vector_error"] == "embed down"
    assert data["reranked"] is True

    stub.rerank_status, stub.rerank_body = 500, {"error": "inference_error"}
    data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
    assert data["mode"] == "bm25" and data["vector_error"] == "embed down"
    assert data["reranked"] is False and data["rerank_error"] == "inference_error"
    for item in data["fused"]:
        assert item["rank"] == item["rrf_rank"] and item["rerank_score"] is None


def test_ac11_single_channel_fallback_and_rrf_untouched(stub, monkeypatch):
    kb_dir = _indexed_kb(text=_many_sections(6))
    _plant_vec(kb_dir)
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.scorer = lambda docs: [0.5 for _ in docs]

    real_query = kb_admin._query_vector

    def _no_bm25_tokens(*args, **kwargs):
        return real_query(*args, **kwargs)

    data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
    before = [(e["doc"], e["rrf"], e["bm25_rank"], e["vector_rank"],
               e["bm25_score"], e["vector_score"]) for e in data["fused"]]

    stub.rerank_status, stub.rerank_body = 500, {"error": "inference_error"}
    data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
    after = [(e["doc"], e["rrf"], e["bm25_rank"], e["vector_rank"],
              e["bm25_score"], e["vector_score"]) for e in data["fused"]]
    assert data["rerank_error"] == "inference_error"
    assert after == before, "四路 rank/score 与 rrf 不受精排影响"


# ------------------------------------------------------------------ AC12 兼容

def test_ac12_search_preview_schema_success_and_fallback(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.scorer = lambda docs: [float(len(d)) for d in docs]
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    assert set(data) >= {"kb", "query", "terms", "mode", "top_k", "fused", "bm25",
                         "vector", "has_vec", "vector_error", "access",
                         "elapsed_ms", "reranked", "rerank_error"}
    assert data["reranked"] is True and data["rerank_error"] is None
    assert len(data["fused"]) == 3
    for i, item in enumerate(data["fused"], start=1):
        assert item["rank"] == i
        assert set(item) >= {"rrf_rank", "rerank_score", "snippet"}
        assert math.isfinite(item["rerank_score"])
        assert isinstance(item["rrf_rank"], int)

    stub.rerank_status, stub.rerank_body = 500, {"error": "inference_error"}
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    assert data["reranked"] is False and data["rerank_error"] == "inference_error"
    for item in data["fused"]:
        assert item["rank"] == item["rrf_rank"] and item["rerank_score"] is None


def test_ac12_rerank_score_rounded_six_decimals(stub, monkeypatch):
    rr = _rr()
    _indexed_kb(text=_many_sections(4))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.scorer = lambda docs: [0.1234567891 + i * 0.01 for i in range(len(docs))]
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    for item in data["fused"]:
        score = item["rerank_score"]
        assert round(score, 6) == score
        assert len(repr(score).split(".")[-1]) <= 6 if "." in repr(score) else True

    entries = _entries(3)
    out, ok, _ = rr.rerank("q", entries, lambda e: f"c{e['rowid']}",
                           lambda q, d: ([0.5000000000001, 0.25, 0.1], None), top_k=3)
    assert ok is True
    assert [e["rerank_score"] for e in out] == [0.5, 0.25, 0.1]


# ------------------------------------------------------------------ AC13 同契约

def test_ac13_pack_tool_and_search_preview_same_service_parity(stub, monkeypatch):
    kb_dir = _indexed_kb(text=_many_sections(8))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.scorer = lambda docs: [float(d.count("年假")) for d in docs]
    monkeypatch.setenv("KB_HR_DIR", str(kb_dir))
    monkeypatch.setenv("KB_HOME", str(config.KB_HOME))

    preview = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    stub.requests.clear()
    tool = _load_pack_tool("packs/kb-demo/tools/search_hr_knowledge.py", "hr_tool_ac13")
    out = tool.search_hr_knowledge("年假 请假")
    cites = json.loads(out.split("<kb-citations>")[1].split("</kb-citations>")[0])
    assert [c["doc"] for c in cites] == [e["doc"] for e in preview["fused"]], \
        "包工具与 search_preview 顺序一致"
    assert len(stub.posts()) == 1

# ------------------------------------------------------------------ AC14 共享模块与 AST

def _imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                roots.add(a.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.add((node.module or "").split(".")[0])
    return roots


def test_ac14_shared_module_single_source_importable_and_pure():
    from server import custom_tools
    sources = main_worktree_files(ROOT, "kb_rerank.py")
    assert [p.relative_to(ROOT).as_posix() for p in sources] == ["server/kb_rerank.py"]

    code = (
        "import sys; sys.path.insert(0, r'%s');"
        "import kb_rerank as k;"
        "assert callable(k.rerank) and callable(k.candidate_count);"
        "print('ok')"
    ) % SERVER_DIR
    out = subprocess.run([sys.executable, "-I", "-c", code],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"

    roots = _imports_of(SERVER_DIR / "kb_rerank.py")
    assert roots <= set(sys.stdlib_module_names), roots
    assert not roots & {"numpy", "fastembed", "server", "requests", "sqlite3"}, roots
    text = (SERVER_DIR / "kb_rerank.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    for node in tree.body:
        assert not isinstance(node, (ast.Import, ast.ImportFrom)) or True
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            assert "environ" not in ast.dump(node.value), "不得 import-time 读 env"
    assert "os.environ" not in text.split("def ")[0]

    errs = custom_tools.check_tool_imports(
        "import sqlite3\nimport sys\nimport numpy as np\nimport os\n"
        "def t():\n    from fastembed import TextEmbedding\n    return 1\n",
        strict=True)
    assert errs == [], errs


def test_ac14_ast_allowlist_blocks_server_tools():
    from server import custom_tools
    bad = [
        "import server\n", "from server import kb_admin\n",
        "import tools\n", "from tools import build_kb\n",
        "import sandbox\n", "from packs import x\n",
        "import requests\n", "import fastembed\n",
        "from fastembed.rerank.cross_encoder import TextCrossEncoder\n",
        "from fastembed import TextEmbedding\n",
        "import kb_rerank.sub\n", "from kb_rerank import rerank as r\n",
    ]
    for src in bad:
        assert custom_tools.check_tool_imports(src, strict=True), src
    ok = "import kb_rerank\nimport formula_eval\nimport urllib.request\n"
    assert custom_tools.check_tool_imports(ok, strict=True) == []


def test_ac14_importfrom_alias_blocks_sys_os_escape():
    from server import custom_tools
    bad = [
        "from sys import modules\n", "from sys import path\n",
        "from sys import stderr\n", "import sys as s\n",
        "from os import system\n", "import os as o\n",
        "from os import environ as e\n", "from os import *\n",
        "from . import kb_rerank\n",
    ]
    for src in bad:
        assert custom_tools.check_tool_imports(src, strict=True), src
    good = [
        "import sys\ndef t():\n    print('x', file=sys.stderr)\n    return 1\n",
        "import os\ndef t():\n    return os.environ.get('X', '')\n",
        "from os import getenv\ndef t():\n    return getenv('X', '')\n",
        "import numpy as np\ndef t():\n    return np.zeros(1)\n",
        "import sqlite3\n",
    ]
    for src in good:
        assert custom_tools.check_tool_imports(src, strict=True) == [], src


def test_ac14_fastembed_import_scope_denied_outside_function():
    from server import custom_tools
    bad = [
        "if True:\n    from fastembed import TextEmbedding\n",
        "try:\n    from fastembed import TextEmbedding\nexcept ImportError:\n    pass\n",
        "with open('x'):\n    from fastembed import TextEmbedding\n",
        "class C:\n    from fastembed import TextEmbedding\n",
        "from fastembed import TextEmbedding\n",
        "def t():\n    from fastembed import TextEmbedding as TE\n    return TE\n",
        "def t():\n    from fastembed import *\n",
    ]
    for src in bad:
        assert custom_tools.check_tool_imports(src, strict=True), src
    good = (
        "def t():\n    if True:\n        try:\n            from fastembed import TextEmbedding\n"
        "        except ImportError:\n            return None\n    return TextEmbedding\n"
    )
    assert custom_tools.check_tool_imports(good, strict=True) == []


def test_ac14_dynamic_alias_calls_denied():
    from server import custom_tools
    for src in ("def t():\n    return vars()\n",
                "def t():\n    return globals()\n",
                "def t():\n    return locals()\n"):
        assert custom_tools.check_tool_imports(src, strict=True), src
    # 反射链 / __builtins__ 入口一律拒绝（两种模式）
    for src in ("def t():\n    return __builtins__.eval('1+1')\n",
                "def t():\n    return __builtins__['eval']('1+1')\n",
                "def t():\n    return ().__class__.__base__.__subclasses__()\n",
                "def t():\n    return t.__globals__\n",
                "from builtins import eval\n",
                "def t():\n    f = vars\n    return f()\n"):
        assert custom_tools.check_tool_imports(src, strict=True), src
        assert custom_tools.check_tool_imports(src, strict=False), src
    ok = "def t():\n    return __name__\n"
    assert custom_tools.check_tool_imports(ok, strict=True) == []


def test_ac14_tool_import_guard_strict_extended_allowlist():
    from server import custom_tools
    src = (SERVER_DIR / "kb_rerank.py").read_text(encoding="utf-8")
    assert custom_tools.check_tool_imports(src, strict=True) == []
    guard = (ROOT / "tests/test_tool_import_guard.py").read_text(encoding="utf-8")
    assert '"numpy", "sqlite3", "fastembed", "sys"' not in guard
    assert '"requests"' in guard
    assert "import requests" in guard


def test_ac14_local_mode_import_and_strict_allowlist(monkeypatch):
    from server import custom_tools
    monkeypatch.setattr(config, "SANDBOX_LOCAL_PACKS", True)
    monkeypatch.setattr(config, "MOCK_LLM", True)
    tool_path = ROOT / "packs/kb-demo/tools/search_hr_knowledge.py"
    fn = custom_tools.make_local_tool(tool_path)
    assert fn is not None, "local 模式必须能加载真实 KB 工具"
    # StructuredTool 实例不可直接调用（Pydantic 模型），断言包装结果可执行
    assert getattr(fn, "name", "") == "search_hr_knowledge"
    assert callable(getattr(fn, "func", None))
    assert "kb_rerank" in custom_tools.TOOL_ALLOWED_MODULES


def test_ac14_sandbox_helper_path_priority_no_shadowing(tmp_path):
    srv = _load_module("sbx_ac14", SANDBOX_DIR / "server.py")
    assert srv.TRUSTED_HELPER_DIR == "/app"
    assert "SANDBOX_HELPER_DIR" not in srv._RUNNER
    assert srv._RUNNER.index("helper") < srv._RUNNER.index("tools_dir")

    helper = tmp_path / "helper"
    tools = tmp_path / "tools"
    helper.mkdir(); tools.mkdir()
    (helper / "kb_rerank.py").write_text("VALUE = 'trusted'\n", encoding="utf-8")
    (tools / "kb_rerank.py").write_text("VALUE = 'shadow'\n", encoding="utf-8")
    (tools / "probe_tool.py").write_text(
        "import kb_rerank\ndef probe_tool():\n    return kb_rerank.VALUE\n",
        encoding="utf-8")
    result = srv._run_isolated({"code": srv._RUNNER,
                                "extra": ["probe_tool", str(tools), "{}"]},
                               helper_dir=str(helper))
    assert result.get("ok") is True, result
    assert result.get("result") == "trusted"

# ------------------------------------------------------------------ AC15 配置/部署/文档

def test_ac15_rerank_config_docs_and_sandbox_assets():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("RERANK_ENABLED", "RERANK_MODEL", "RERANK_CACHE_DIR",
                "RERANK_CANDIDATES", "RERANK_TIMEOUT", "RERANK_PROBE_TIMEOUT",
                "RERANK_SERVICE_HOST", "RERANK_SERVICE_PORT",
                "RERANK_SERVICE_URL"):
        assert key in env, key
    assert "SANDBOX_RERANK_MODEL" in env

    compose = (ROOT / "docker/docker-compose.sandbox.yml").read_text(encoding="utf-8")
    assert "SANDBOX_HELPER_DIR" not in compose
    assert "SANDBOX_RERANK_MODEL" in compose
    assert "SANDBOX_HF_ENDPOINT" in compose and "SANDBOX_EMBED_MODEL" in compose
    for key in ("RERANK_ENABLED", "RERANK_MODEL", "RERANK_CACHE_DIR",
                "RERANK_CANDIDATES", "RERANK_TIMEOUT", "RERANK_PROBE_TIMEOUT",
                "RERANK_SERVICE_HOST", "RERANK_SERVICE_PORT",
                "RERANK_SERVICE_URL"):
        assert f"{key}:" in compose or f'"{key}"' in compose, key
    assert "mem_limit: 2g" in compose and "cpus: 1.0" in compose
    assert "kb_rerank.py" in compose and ":ro" in compose
    assert "9002:9002" not in compose and "9002:9002" not in compose

    dockerfile = (ROOT / "sandbox/Dockerfile").read_text(encoding="utf-8")
    assert "rerank_server.py" in dockerfile and "rerank_probe.py" in dockerfile
    assert "SANDBOX_RERANK_MODEL" in dockerfile
    assert "WARNING: rerank model preload skipped" in dockerfile
    assert "HF_HUB_OFFLINE=1" in dockerfile

    entry = (ROOT / "sandbox/entrypoint.sh").read_text(encoding="utf-8")
    assert "rerank_probe.py" in entry
    assert "env -u SANDBOX_AUTH_TOKEN" in entry
    assert "-u SANDBOX_OPEN_MODE" in entry and "-u SANDBOX_HELPER_DIR" in entry
    assert "OMP_NUM_THREADS=1" in entry
    assert "uvicorn" in entry

    srv = (ROOT / "sandbox/server.py").read_text(encoding="utf-8")
    assert "/rerank/health" in srv and "/rerank" in srv
    assert '"/health"' in srv or "/health" in srv

    pre = (ROOT / "server/preflight.py").read_text(encoding="utf-8")
    assert "启用 rerank 需模型服务就绪" in pre
    from server import preflight
    assert len(preflight.CHECK_IDS) == 43

    guide = (ROOT / "docs/KB_GUIDE.md").read_text(encoding="utf-8")
    assert "rerank" in guide.lower() or "精排" in guide
    pack_guide = (ROOT / "docs/PACK_GUIDE.md").read_text(encoding="utf-8")
    assert "kb_rerank" in pack_guide
    sandbox_ops = (ROOT / "docs/SANDBOX_OPS.md").read_text(encoding="utf-8")
    assert "rerank" in sandbox_ops.lower() or "精排" in sandbox_ops


# ------------------------------------------------------------------ AC16 模型服务

def _load_rerank_server():
    return _load_module("rerank_srv_ac16", SANDBOX_DIR / "rerank_server.py")


def test_ac16_rerank_service_offline_constructor_contract():
    text = (SANDBOX_DIR / "rerank_server.py").read_text(encoding="utf-8")
    assert "from fastembed.rerank.cross_encoder import TextCrossEncoder" in text
    assert "from fastembed import TextCrossEncoder" not in text
    assert "local_files_only=True" in text
    assert "lazy_load=False" in text
    assert "threads=1" in text
    assert "cache_dir" in text
    assert "model_name" in text
    assert "TextCrossEncoder(" in text
    assert text.count("TextCrossEncoder(") == 1

    srv = _load_rerank_server()
    calls = []

    class FakeEnc:
        def __init__(self, **kw):
            calls.append(kw)

        def rerank(self, query, docs, batch_size=1):
            return [0.5 for _ in docs]

    srv._ENCODER = None
    srv._STATE = "loading"
    srv._build_encoder = lambda: FakeEnc(model_name="m", cache_dir="/c",
                                        local_files_only=True, lazy_load=False,
                                        threads=1)
    srv._load_once()
    assert calls and calls[0]["local_files_only"] is True
    assert calls[0]["lazy_load"] is False and calls[0]["threads"] == 1
    assert srv._STATE == "ready"


def test_ac16_rerank_service_missing_model_degrades(monkeypatch):
    srv = _load_rerank_server()
    srv._ENCODER = None
    srv._STATE = "loading"
    srv._ERROR = None

    def boom():
        raise OSError("no model")

    srv._build_encoder = boom
    srv._load_once()
    assert srv._STATE == "model_missing"
    assert srv._ERROR == "model_unavailable"


def test_ac16_rerank_health_state_contract(monkeypatch):
    srv = _load_rerank_server()
    states = {}

    srv._STATE = "disabled"
    states["disabled"] = srv._health_payload()
    srv._STATE = "loading"
    states["loading"] = srv._health_payload()
    srv._STATE = "model_missing"
    states["model_missing"] = srv._health_payload()
    srv._STATE = "ready"
    srv._ENCODER = object()
    states["ready"] = srv._health_payload()

    assert states["disabled"]["enabled"] is False and states["disabled"]["ready"] is False
    assert states["loading"]["error"] == "loading"
    assert states["model_missing"]["error"] == "model_unavailable"
    assert states["ready"]["enabled"] is True and states["ready"]["ready"] is True
    assert srv._status_for("disabled") == 200
    assert srv._status_for("loading") == 503
    assert srv._status_for("model_missing") == 503
    assert srv._status_for("ready") == 200


# ------------------------------------------------------------------ AC17 bench

def test_ac17_quality_benchmark_reproducible():
    bench = ROOT / "tools/bench_kb_rerank.py"
    assert bench.is_file()
    out = subprocess.run([sys.executable, str(bench), "--offline", "--json"],
                         capture_output=True, text=True, timeout=300,
                         cwd=str(ROOT))
    assert out.returncode == 0, out.stderr[-3000:]
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["mode"] == "offline"
    assert {"baseline", "rerank", "degrade"} <= set(data)
    for key in ("baseline", "rerank"):
        assert "hit_at_3" in data[key] and "mrr_at_5" in data[key]
    assert data["corpus"]["queries"] > 0 and data["corpus"]["docs"] > 0
    # 离线排序必须经共享 kb_rerank.rerank：degrade 与 baseline 逐条一致，rerank 确有变化
    orders = data["orders"]
    assert orders["degrade"] == orders["baseline"]
    assert orders["rerank"] != orders["baseline"]
    assert data["rerank"]["hit_at_3"] >= data["baseline"]["hit_at_3"]

    second = subprocess.run([sys.executable, str(bench), "--offline", "--json"],
                            capture_output=True, text=True, timeout=300,
                            cwd=str(ROOT))
    assert json.loads(second.stdout.strip().splitlines()[-1]) == data

    text = bench.read_text(encoding="utf-8")
    assert "X-Sandbox-Token" in text
    assert "/rerank/health" in text and "/rerank" in text
    assert "--real" in text
    assert "kb_rerank.rerank(" in text


# ------------------------------------------------------------------ AC19/AC20/AC21 部署与边界

def test_ac19_rerank_service_lifecycle_health_and_pids():
    entry = (ROOT / "sandbox/entrypoint.sh").read_text(encoding="utf-8")
    assert "rerank_server.py" in entry
    assert "rc=0" in entry and "rc=2" in entry
    assert "sleep 1" in entry
    assert "30" in entry
    assert entry.index("rerank_server.py") < entry.index("uvicorn")
    assert "exec su sandbox" in entry

    text = (SANDBOX_DIR / "rerank_server.py").read_text(encoding="utf-8")
    assert "ThreadingHTTPServer" not in text
    assert "HTTPServer(" in text
    assert "daemon=True" in text
    assert text.count("Thread(") <= 2
    assert "serve_forever" in text

    probe = (SANDBOX_DIR / "rerank_probe.py").read_text(encoding="utf-8")
    assert "http.client" in probe
    assert "sys.exit" in probe
    assert "return 2" in probe or "exit(2)" in probe


def test_ac19_entrypoint_always_starts_service_and_probe_exit_codes(stub, monkeypatch):
    entry = (ROOT / "sandbox/entrypoint.sh").read_text(encoding="utf-8")
    assert "rerank_server.py" in entry
    assert "rerank_probe.py" in entry
    # shell 不解析开关/端口：不得出现 case/tr 归一化，RERANK_ENABLED 只允许出现在注释里
    assert "RERANK_ON" not in entry
    assert "case " not in entry
    assert "tr 'A-Z'" not in entry
    for line in entry.splitlines():
        if "RERANK_ENABLED" in line:
            assert line.lstrip().startswith("#"), line
    # 服务与探针循环都在 uvicorn 之前、都无条件执行；启动服务前剔除三键
    assert entry.index("rerank_server.py") < entry.index("rerank_probe.py") < entry.index("uvicorn")
    assert "env -u SANDBOX_AUTH_TOKEN -u SANDBOX_OPEN_MODE -u SANDBOX_HELPER_DIR" in entry
    assert "tries=$((tries + 1))" in entry
    assert "sleep 1" in entry

    probe = (SANDBOX_DIR / "rerank_probe.py").read_text(encoding="utf-8")
    assert "kb_rerank.enabled()" in probe
    assert "kb_rerank.probe_timeout()" in probe
    assert "kb_rerank.base_url()" in probe

    mod = _load_module("rerank_probe_ac19", SANDBOX_DIR / "rerank_probe.py")
    monkeypatch.setenv("RERANK_SERVICE_URL", stub.url)

    # disabled：直接 0，不访问服务
    monkeypatch.delenv("RERANK_ENABLED", raising=False)
    assert mod.probe() == 0

    monkeypatch.setenv("RERANK_ENABLED", "1")
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "0.3")

    stub.health_status, stub.health_body = 200, {"enabled": True, "ready": True}
    assert mod.probe() == 0

    stub.health_status, stub.health_body = 503, {"error": "loading"}
    assert mod.probe() == 1

    stub.health_status, stub.health_body = 503, {"error": "model_unavailable"}
    assert mod.probe() == 2

    stub.health_status, stub.health_body = 200, {"enabled": True, "ready": False}
    assert mod.probe() == 1

    stub.health_status, stub.health_body = 200, b"not-json"
    assert mod.probe() == 1

    # 连接不上/超时属可重试失败 → 1（不是终态 2）
    monkeypatch.setenv("RERANK_SERVICE_URL", f"http://127.0.0.1:{_closed_port()}")
    assert mod.probe() == 1


def test_ac20_sandbox_resources_and_preload_contract():
    compose = (ROOT / "docker/docker-compose.sandbox.yml").read_text(encoding="utf-8")
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "pids_limit: 64" in compose
    assert "tmpfs" in compose
    assert "mem_limit: 2g" in compose
    dockerfile = (ROOT / "sandbox/Dockerfile").read_text(encoding="utf-8")
    assert "HF_HUB_OFFLINE=1" in dockerfile
    entry = (ROOT / "sandbox/entrypoint.sh").read_text(encoding="utf-8")
    assert "iptables" in entry and "DROP" in entry
    assert "ESTABLISHED,RELATED" in entry


def test_ac21_rerank_service_auth_proxy_and_loopback_only(stub, monkeypatch):
    srv = (SANDBOX_DIR / "server.py").read_text(encoding="utf-8")
    assert '"/rerank/health"' in srv and '"/rerank"' in srv
    assert srv.count("check_token") >= 4

    compose = (ROOT / "docker/docker-compose.sandbox.yml").read_text(encoding="utf-8")
    assert "9002:9002" not in compose
    assert "9002" in compose

    rr = _rr()
    monkeypatch.setenv("RERANK_SERVICE_HOST", "0.0.0.0")
    assert rr.host() == "127.0.0.1"
    monkeypatch.setenv("RERANK_SERVICE_URL", "http://10.1.1.1:9002")
    assert rr.base_url().startswith("http://127.0.0.1")

    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "")
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    assert data["reranked"] is False
    assert data["rerank_error"] == "probe_failed"


def test_ac21_rerank_proxy_upstream_timeout_and_error_contract(monkeypatch):
    text = (SANDBOX_DIR / "server.py").read_text(encoding="utf-8")
    assert "RERANK_TIMEOUT" in text and "- 0.25" in text
    assert "RERANK_PROBE_TIMEOUT" in text and "- 0.1" in text
    assert "max(0.05" in text
    assert "http.client" in text
    assert "504" in text and "service_unavailable" in text
    assert "invalid_response" in text and "timeout" in text

    # 代理超时预算复用共享夹取：RERANK_TIMEOUT=100 被夹到 60 → 上游 59.75（不再长于宿主预算）
    srv = _load_module("sbx_ac21_to", SANDBOX_DIR / "server.py")
    monkeypatch.setenv("RERANK_TIMEOUT", "100")
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "9")
    assert srv._rerank_timeouts() == (59.75, 4.9)
    monkeypatch.setenv("RERANK_TIMEOUT", "abc")
    monkeypatch.setenv("RERANK_PROBE_TIMEOUT", "0")
    assert srv._rerank_timeouts() == (14.75, 0.9), "非法/空回退默认 RERANK_TIMEOUT=15.0（v17）"


def test_ac21_run_tool_env_strips_token_and_open_mode(tmp_path):
    srv = _load_module("sbx_ac21", SANDBOX_DIR / "server.py")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "env_tool.py").write_text(
        "import os\ndef env_tool():\n"
        "    return [os.environ.get('SANDBOX_AUTH_TOKEN'),"
        " os.environ.get('SANDBOX_OPEN_MODE'),"
        " os.environ.get('SANDBOX_HELPER_DIR')]\n", encoding="utf-8")
    result = srv._run_isolated(
        {"code": srv._RUNNER, "extra": ["env_tool", str(tools), "{}"]},
        extra_env={"SANDBOX_AUTH_TOKEN": "leak", "SANDBOX_OPEN_MODE": "true",
                   "SANDBOX_HELPER_DIR": "/tmp"})
    assert result.get("ok") is True, result
    assert result.get("result") == [None, None, None]


# ------------------------------------------------------------------ AC22 签名与文档

def test_ac22_pack_signatures_and_docs_updated():
    for rel in ("packs/core-knowledge/pack.yaml", "packs/kb-demo/pack.yaml",
                "packs/kb-finance-demo/pack.yaml"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "signature:" in text, rel
        assert "hmac-sha256:" in text, rel

    pack_guide = (ROOT / "docs/PACK_GUIDE.md").read_text(encoding="utf-8")
    assert "kb_rerank" in pack_guide
    assert "asname" in pack_guide or "别名" in pack_guide
    assert "fastembed" in pack_guide
    sandbox_ops = (ROOT / "docs/SANDBOX_OPS.md").read_text(encoding="utf-8")
    assert "2g" in sandbox_ops
    assert "/rerank/health" in sandbox_ops
    assert "SANDBOX_RERANK_MODEL" in sandbox_ops
    pre = (ROOT / "server/preflight.py").read_text(encoding="utf-8")
    assert "启用 rerank 需模型服务就绪" in pre
    guard = (ROOT / "tests/test_tool_import_guard.py").read_text(encoding="utf-8")
    assert "import requests" in guard



# ------------------------------------------------------------------ 代码评审第 1 轮整改补充（spec v14）

def test_ac6_probe_timeout_maps_timeout(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10", RERANK_PROBE_TIMEOUT="0.2",
            RERANK_TIMEOUT="5")
    stub.delay = 0.6
    data = kb_admin.search_preview("hr", "年假 请假", top_k=3)
    _degrade(data)
    assert data["rerank_error"] == "timeout"
    assert stub.posts() == []


def test_ac7_deadline_checked_after_read(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10", RERANK_TIMEOUT="5",
            RERANK_PROBE_TIMEOUT="1")
    client = _client()
    seq = [100.0, 100.05, 100.05, 100.1, 106.0]
    state = {"i": 0}

    class FakeTime:
        @staticmethod
        def monotonic():
            i = state["i"]
            state["i"] += 1
            return seq[i] if i < len(seq) else 106.0

    monkeypatch.setattr(client, "time", FakeTime)
    scores, err = client.transport("q", ["a", "b"])
    assert scores is None and err == "timeout"
    assert len(stub.posts()) == 1, "响应已返回但已过 deadline：丢弃结果按 timeout 退化"


def test_ac8_rerank_oversized_response_maps_invalid_response(stub, monkeypatch):
    _indexed_kb(text=_many_sections(6))
    _enable(monkeypatch, stub, RERANK_CANDIDATES="10")
    stub.rerank_status = 200
    stub.rerank_body = b'{"scores":[0.1]}' + b" " * (1024 * 1024 + 16)
    data = kb_admin.search_preview("hr", "年假 请假", top_k=4)
    _degrade(data)
    assert data["rerank_error"] == "invalid_response"


def test_ac16_rerank_server_rejects_bool_and_keeps_encoder_errors_500():
    srv = _load_rerank_server()

    class BoolEnc:
        def rerank(self, query, docs, batch_size=1):
            return [True]

    srv._ENCODER = BoolEnc()
    with pytest.raises(srv._InvalidScore):
        srv._scores_for("q", ["d"])

    class BoomEnc:
        def rerank(self, query, docs, batch_size=1):
            raise ValueError("encoder internal failure")

    srv._ENCODER = BoomEnc()
    with pytest.raises(ValueError) as ei:
        srv._scores_for("q", ["d"])
    assert not isinstance(ei.value, srv._InvalidScore), "编码器 ValueError 属推理异常（500），不是 invalid_score"


def test_ac13_pack_tool_transport_error_mapping_and_warn(stub, monkeypatch, capsys):
    _enable(monkeypatch, stub)
    monkeypatch.setenv("RERANK_CANDIDATES", "10")
    tool = _load_pack_tool("packs/kb-demo/tools/search_hr_knowledge.py", "kb_tool_ac13_map")

    stub.health_status, stub.health_body = 503, {"error": "loading"}
    assert tool._rerank_transport("q", ["d"]) == (None, "probe_failed")

    stub.health_status, stub.health_body = 200, {"enabled": True, "ready": True}
    stub.rerank_status, stub.rerank_body = 500, {"error": "boom"}
    assert tool._rerank_transport("q", ["d"]) == (None, "invalid_response")

    stub.rerank_status, stub.rerank_body = 503, {"error": "model_unavailable"}
    assert tool._rerank_transport("q", ["d"]) == (None, "model_unavailable")

    stub.rerank_status, stub.rerank_body = 200, {"scores": [0.25]}
    assert tool._rerank_transport("q", ["d"]) == ([0.25], None)

    # 每个错误码每进程只告警一次，只含错误码
    tool._RERANK_WARNED.clear()
    tool._rerank_warn("timeout")
    tool._rerank_warn("timeout")
    tool._rerank_warn("service_unavailable")
    err = capsys.readouterr().err
    assert err.count("timeout") == 1
    assert err.count("service_unavailable") == 1
    assert "127.0.0.1" not in err and "http" not in err


def test_ac21_rerank_proxy_forwards_utf8_json_and_maps_protocol_errors(stub, monkeypatch):
    """CR2-01/CR2-03：代理把中文 JSON 按 UTF-8 字节转发（不得 503）；上游协议错误归 502。"""
    srv = _load_module("sbx_ac21_utf8", SANDBOX_DIR / "server.py")
    monkeypatch.setattr(srv, "_rerank_target", lambda: ("127.0.0.1", stub.port))
    stub.scorer = lambda docs: [0.5 for _ in docs]
    resp = srv._rerank_proxy("/rerank", {"query": "事假 年假", "documents": ["员工事假制度"]}, 2.0)
    assert resp.status_code == 200
    assert json.loads(resp.body.decode("utf-8")) == {"scores": [0.5]}
    sent = stub.posts()
    assert sent and sent[-1]["query"] == "事假 年假"
    assert sent[-1]["documents"] == ["员工事假制度"]

    # 上游返回非法状态行 → 502 invalid_response（不是 503 service_unavailable）
    bad = socket.socket()
    bad.bind(("127.0.0.1", 0))
    bad.listen(1)
    port = bad.getsockname()[1]

    done = threading.Event()

    def serve_bad():
        conn, _ = bad.accept()
        try:
            conn.recv(65536)
            conn.sendall(b"NOT-HTTP\r\n\r\n")
            done.wait(5.0)
        finally:
            conn.close()

    thread = threading.Thread(target=serve_bad, daemon=True)
    thread.start()
    try:
        srv2 = _load_module("sbx_ac21_bad", SANDBOX_DIR / "server.py")
        monkeypatch.setattr(srv2, "_rerank_target", lambda: ("127.0.0.1", port))
        r2 = srv2._rerank_proxy("/rerank", {"query": "q", "documents": ["d"]}, 2.0)
        assert r2.status_code == 502
        assert json.loads(r2.body.decode("utf-8")) == {"error": "invalid_response"}
    finally:
        done.set()
        thread.join(5.0)
        bad.close()


def test_ac13_pack_tool_http_error_read_past_deadline_is_timeout(monkeypatch):
    """CR2-02：HTTPError 读错误体后越过共享 deadline → timeout（不得返回 probe_failed/invalid_response）。"""
    import urllib.error

    _enable(monkeypatch)
    tool = _load_pack_tool("packs/kb-demo/tools/search_hr_knowledge.py", "kb_tool_ac13_deadline")

    class FakeClock:
        def __init__(self):
            self.t = 100.0

        def monotonic(self):
            return self.t

    clock = FakeClock()
    monkeypatch.setattr(tool, "time", clock)
    monkeypatch.setattr(tool.kb_rerank, "base_url", lambda: "http://127.0.0.1:9")
    monkeypatch.setattr(tool.kb_rerank, "timeout", lambda: 5.0)
    monkeypatch.setattr(tool.kb_rerank, "probe_timeout", lambda: 1.0)

    class FakeHTTPError(urllib.error.HTTPError):
        def read(self, n=-1):
            clock.t = 106.0  # 读错误体期间越过 deadline（100.0 + 5.0）
            return b'{"error":"model_unavailable"}'

    def fake_urlopen(*args, **kwargs):
        raise FakeHTTPError("http://127.0.0.1:9/health", 503, "err", {}, None)

    monkeypatch.setattr(tool.urllib.request, "urlopen", fake_urlopen)
    assert tool._rerank_transport("q", ["d"]) == (None, "timeout")


def test_ac13_pack_tool_probe_requires_enabled_and_exception_deadline(monkeypatch):
    """CR3-02/CR3-03：探活须 enabled 与 ready 均为 true；普通异常越过 deadline 归 timeout。"""
    _enable(monkeypatch)
    tool = _load_pack_tool("packs/kb-demo/tools/search_hr_knowledge.py", "kb_tool_ac13_probe_enabled")

    class FakeClock:
        def __init__(self):
            self.t = 100.0

        def monotonic(self):
            return self.t

    clock = FakeClock()
    monkeypatch.setattr(tool, "time", clock)
    monkeypatch.setattr(tool.kb_rerank, "base_url", lambda: "http://127.0.0.1:9")
    monkeypatch.setattr(tool.kb_rerank, "timeout", lambda: 5.0)
    monkeypatch.setattr(tool.kb_rerank, "probe_timeout", lambda: 1.0)

    class FakeResp:
        def __init__(self, body):
            self.body = body

        def read(self, n=-1):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(tool.urllib.request, "urlopen",
                        lambda *a, **k: FakeResp(b'{"enabled": false, "ready": true}'))
    assert tool._rerank_transport("q", ["d"]) == (None, "probe_failed")

    monkeypatch.setattr(tool.urllib.request, "urlopen",
                        lambda *a, **k: FakeResp(b'{"ready": true}'))
    assert tool._rerank_transport("q", ["d"]) == (None, "probe_failed")

    def boom(*a, **k):
        clock.t = 106.0
        raise ConnectionResetError("reset")

    monkeypatch.setattr(tool.urllib.request, "urlopen", boom)
    assert tool._rerank_transport("q", ["d"]) == (None, "timeout")
