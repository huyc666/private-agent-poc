"""Rerank 模型服务（沙箱容器内常驻，仅监听 loopback）。

设计约束（见 docs/specs/18.3-rerank.md §3.3/§3.6/§3.7）：
- 单线程 stdlib HTTPServer，主线程 serve_forever；模型在 1 个启动期 daemon 线程里加载，
  加载期间 /health 返回 503 loading，加载失败进入 model_missing 且不阻塞主服务。
- 只从本地缓存加载（local_files_only=True, lazy_load=False, threads=1），不联网。
- 任何请求体里的模型名都被忽略；模型名只由 RERANK_MODEL 决定。
- 端口只绑 loopback，不向宿主机发布；宿主经沙箱 /rerank 代理访问。
"""

from __future__ import annotations

import json
import numbers
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import kb_rerank

MODEL = kb_rerank.model()
CACHE_DIR = kb_rerank.cache_dir()
HOST = kb_rerank.host()
PORT = kb_rerank.port()

_ENCODER = None
_STATE = "loading" if kb_rerank.enabled() else "disabled"
_ERROR = None
_LOCK = threading.Lock()
MAX_BODY_BYTES = 1024 * 1024


class _InvalidScore(Exception):
    """模型返回的分数不合法（数量 != 1 / 非实数 / bool / 非有限）→ 422 invalid_score。"""


def _validate_score(raw) -> float:
    if isinstance(raw, bool) or not isinstance(raw, numbers.Real):
        raise _InvalidScore("score must be a real number")
    value = float(raw)
    if not (value == value and value not in (float("inf"), float("-inf"))):
        raise _InvalidScore("non-finite score")
    return value


def _build_encoder():
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder(
        model_name=MODEL,
        cache_dir=CACHE_DIR,
        local_files_only=True,
        lazy_load=False,
        threads=1,
    )


def _load_once() -> None:
    global _ENCODER, _STATE, _ERROR
    with _LOCK:
        if _STATE == "ready" and _ENCODER is not None:
            return
        _STATE = "loading"
        _ERROR = None
        try:
            _ENCODER = _build_encoder()
        except OSError:
            _ENCODER = None
            _STATE = "model_missing"
            _ERROR = "model_unavailable"
            print("[rerank] 模型不可用（本地缓存缺失或不可读），/rerank 返回 503", file=sys.stderr)
            return
        except Exception as exc:  # 初始化异常同样按不可用处理，不阻塞服务
            _ENCODER = None
            _STATE = "model_missing"
            _ERROR = "model_unavailable"
            print(f"[rerank] 模型初始化失败（{type(exc).__name__}）", file=sys.stderr)
            return
        _STATE = "ready"


def _health_payload() -> dict:
    state = _STATE
    if state == "disabled":
        return {"enabled": False, "ready": False, "model": MODEL, "error": None}
    if state == "ready":
        return {"enabled": True, "ready": True, "model": MODEL, "error": None}
    error = "loading" if state == "loading" else (_ERROR or "model_unavailable")
    return {"enabled": True, "ready": False, "model": MODEL, "error": error}


def _status_for(state: str) -> int:
    return 200 if state in ("disabled", "ready") else 503


def _scores_for(query: str, documents: list[str]) -> list[float]:
    encoder = _ENCODER
    if encoder is None:
        raise RuntimeError("encoder not ready")
    scores: list[float] = []
    for doc in documents:
        ranked = list(encoder.rerank(query, [doc], batch_size=1))
        if len(ranked) != 1:
            raise _InvalidScore("unexpected rerank output length")
        scores.append(_validate_score(ranked[0]))
    return scores


class _Handler(BaseHTTPRequestHandler):
    server_version = "pap-rerank/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默：沙箱日志只保留错误
        return

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] == "/health":
            self._send(_status_for(_STATE), _health_payload())
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path.split("?")[0] != "/rerank":
            self._send(404, {"error": "not found"})
            return
        if _STATE == "loading":
            self._send(503, {"error": "loading"})
            return
        if _STATE != "ready" or _ENCODER is None:
            self._send(503, {"error": "model_unavailable"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, {"error": "invalid_response"})
            return
        if length > MAX_BODY_BYTES:
            self._send(413, {"error": "invalid_response"})
            return
        try:
            raw = self.rfile.read(length) if length > 0 else b""
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"error": "invalid_response"})
            return
        if not isinstance(payload, dict):
            self._send(400, {"error": "invalid_response"})
            return
        query = payload.get("query")
        documents = payload.get("documents")
        if not isinstance(query, str) or not isinstance(documents, list) or not documents:
            self._send(400, {"error": "invalid_response"})
            return
        if any(not isinstance(doc, str) for doc in documents):
            self._send(400, {"error": "invalid_response"})
            return
        try:
            scores = _scores_for(query, documents)
        except _InvalidScore:
            self._send(422, {"error": "invalid_score"})
            return
        except Exception:
            # 编码器调用抛出的任何异常（含 ValueError）都是推理异常 → 500
            self._send(500, {"error": "inference_error"})
            return
        self._send(200, {"scores": scores})


def main() -> int:
    httpd = HTTPServer((HOST, PORT), _Handler)
    if kb_rerank.enabled():
        threading.Thread(target=_load_once, name="rerank-init", daemon=True).start()
    print(f"[rerank] 监听 {HOST}:{PORT}（状态 {_STATE}）", file=sys.stderr, flush=True)
    httpd.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
