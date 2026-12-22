"""P18.3 宿主侧薄客户端：经沙箱代理调用精排服务（spec §3.5/§3.6）。

- 每次调用读取 ``config.SANDBOX_URL`` / ``config.SANDBOX_AUTH_TOKEN`` 运行时值；
- 先 ``GET {SANDBOX_URL}/rerank/health`` 探活，再 ``POST {SANDBOX_URL}/rerank``；
- 不重试、不部分排序；任何失败整批退化并返回错误码；
- 发送前与读取后都复查 monotonic deadline；响应体有大小上限（超限按 invalid_response）；
- 告警每进程每错误码最多一条，文案不含地址与堆栈。
"""
from __future__ import annotations

import http.client
import json
import logging
import math
import socket
import threading
import time
import urllib.parse

from . import config, kb_rerank

LOGGER = logging.getLogger("server.kb_rerank_client")

# 响应体大小上限（字节）：精排响应仅为 scores 数组，1 MiB 已远超正常需求。
MAX_RESPONSE_BYTES = 1024 * 1024

KNOWN_CODES = (
    "service_unavailable",
    "timeout",
    "model_unavailable",
    "inference_error",
    "invalid_response",
    "invalid_score",
)

_LOCK = threading.Lock()
_WARNED: set[str] = set()


def reset_warnings() -> None:
    with _LOCK:
        _WARNED.clear()


def _warn(code: str) -> None:
    with _LOCK:
        if code in _WARNED:
            return
        _WARNED.add(code)
    LOGGER.warning("rerank 精排不可用，已整批退化为 RRF 顺序（错误码 %s）", code)


def _split(url: str):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError("unsupported url")
    return parts.hostname, parts.port or 80


def _request(base: str, path: str, payload: dict | None, timeout: float):
    """返回 (status, raw)；响应体超限时 raw 为 None；传输层异常向上抛。"""
    host, port = _split(base)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers = {"Accept": "application/json"}
        token = (config.SANDBOX_AUTH_TOKEN or "").strip()
        if token:
            headers["X-Sandbox-Token"] = token
        body = None
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request("POST" if payload is not None else "GET", path, body=body,
                     headers=headers)
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return response.status, None
        return response.status, raw
    finally:
        conn.close()


def _parse(raw: bytes | None):
    if raw is None:
        return None, "invalid_response"
    try:
        return json.loads(raw.decode("utf-8")), None
    except (ValueError, UnicodeDecodeError):
        return None, "invalid_response"


def _known_error(payload) -> str | None:
    if isinstance(payload, dict):
        code = payload.get("error")
        if isinstance(code, str) and code in KNOWN_CODES:
            return code
    return None


def _probe(base: str, timeout: float) -> str | None:
    try:
        status, raw = _request(base, "/rerank/health", None, timeout)
    except (socket.timeout, TimeoutError):
        return "timeout"
    except (OSError, ValueError, http.client.HTTPException):
        return "service_unavailable"
    payload, parse_error = _parse(raw)
    if status == 200 and isinstance(payload, dict) and payload.get("enabled") and payload.get("ready"):
        return None
    code = _known_error(payload)
    if code:
        return code
    if parse_error:
        return "probe_failed"
    return "probe_failed"


def _infer(base: str, query: str, documents: list[str], timeout: float):
    payload = {"query": query, "documents": list(documents)}
    try:
        status, raw = _request(base, "/rerank", payload, timeout)
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except (OSError, ValueError, http.client.HTTPException):
        return None, "service_unavailable"
    body, parse_error = _parse(raw)
    if status == 200:
        if parse_error:
            return None, "invalid_response"
        if not isinstance(body, dict):
            return None, "invalid_response"
        scores = body.get("scores")
        if not isinstance(scores, list):
            return None, "invalid_response"
        # 先逐项校验（非法分数优先报 invalid_score），再核对数量。
        clean: list[float] = []
        for score in scores:
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                return None, "invalid_score"
            value = float(score)
            if not math.isfinite(value):
                return None, "invalid_score"
            clean.append(value)
        if len(clean) != len(documents):
            return None, "invalid_response"
        return clean, None
    if isinstance(body, dict) and body.get("error") == "loading":
        # 模型仍在加载：不是推理失败，按探活未就绪处理（spec §3.5）
        return None, "probe_failed"
    code = _known_error(body)
    if code:
        return None, code
    # spec §3.5：其余非 200 且无已识别 error 一律归 invalid_response
    return None, "invalid_response"


def transport(query: str, documents: list[str]):
    """探活 + 推理；返回 (scores|None, err|None)。"""
    base = (getattr(config, "SANDBOX_URL", "") or "").strip().rstrip("/")
    token = (getattr(config, "SANDBOX_AUTH_TOKEN", "") or "").strip()
    if not base or not token:
        _warn("probe_failed")
        return None, "probe_failed"

    deadline = time.monotonic() + kb_rerank.timeout()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _warn("timeout")
        return None, "timeout"
    probe_timeout = min(kb_rerank.probe_timeout(), remaining)
    code = _probe(base, probe_timeout)
    if code:
        _warn(code)
        return None, code
    if time.monotonic() >= deadline:
        _warn("timeout")
        return None, "timeout"

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _warn("timeout")
        return None, "timeout"
    scores, code = _infer(base, query, documents, remaining)
    # spec §3.6：读取后复查 deadline；读取期间已过 deadline 则丢弃结果并返回 timeout
    if time.monotonic() >= deadline:
        _warn("timeout")
        return None, "timeout"
    if code:
        _warn(code)
        return None, code
    return scores, None
