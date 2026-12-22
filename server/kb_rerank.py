"""P18.3 共享纯函数模块：配置解析、候选裁剪、稳定排序与退化决策。

约束（spec §3.3）：
- 只读环境变量，不 import server/tools/sandbox，不加载模型、不发 HTTP、不碰 DB；
- 只用绝对 stdlib 导入，可作为 ``server.kb_rerank`` 与顶层 ``kb_rerank`` 双重导入；
- 无 import-time 常量与副作用：所有配置都在函数调用时读取。

错误码（spec §3.5）：service_unavailable / probe_failed / timeout /
model_unavailable / inference_error / invalid_response / invalid_score。
"""
from __future__ import annotations

import json
import math
import os
import urllib.parse

DEFAULT_MODEL = "BAAI/bge-reranker-v2-m3-int8"
DEFAULT_CANDIDATES = 5
DEFAULT_TIMEOUT = 15.0
DEFAULT_PROBE_TIMEOUT = 1.0
DEFAULT_PORT = 9002

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
_TRUE_VALUES = ("1", "true", "yes", "on")


def _expanduser(raw: str) -> str:
    """展开 `~`，不触碰 os.path（沙箱工具白名单只放行 os.environ/os.getenv）。"""
    if raw == "~" or raw.startswith("~/") or raw.startswith("~\\"):
        home = os.environ.get("HOME") or os.environ.get("USERPROFILE") or ""
        if home:
            return home.rstrip("/\\") + raw[1:].replace("\\", "/")
    return raw


def _env(name: str) -> str:
    """读取并规范化环境变量（缺失/空白 → 空串）。"""
    return (os.environ.get(name) or "").strip()


def _env_int(name: str, default: int, low: int, high: int) -> int:
    raw = _env(name)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return max(low, min(high, value))


def _env_float(name: str, default: float, low: float, high: float) -> float:
    raw = _env(name)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return max(low, min(high, value))


def enabled() -> bool:
    """RERANK_ENABLED 仅接受 1/true/yes/on（strip + lower）。"""
    return _env("RERANK_ENABLED").lower() in _TRUE_VALUES


def model() -> str:
    return _env("RERANK_MODEL") or DEFAULT_MODEL


def cache_dir() -> str | None:
    raw = _env("RERANK_CACHE_DIR") or _env("EMBED_CACHE_DIR")
    return _expanduser(raw) if raw else None


def candidates() -> int:
    return _env_int("RERANK_CANDIDATES", DEFAULT_CANDIDATES, 1, 40)


def timeout() -> float:
    return _env_float("RERANK_TIMEOUT", DEFAULT_TIMEOUT, 0.1, 60.0)


def probe_timeout() -> float:
    return _env_float("RERANK_PROBE_TIMEOUT", DEFAULT_PROBE_TIMEOUT, 0.1, 5.0)


def host() -> str:
    """服务监听地址只允许 loopback（localhost 归一 127.0.0.1）。"""
    raw = _env("RERANK_SERVICE_HOST").lower()
    if raw in _LOOPBACK_HOSTS:
        return "127.0.0.1"
    return "127.0.0.1"


def port() -> int:
    raw = _env("RERANK_SERVICE_PORT")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_PORT
    return value if 1024 <= value <= 65535 else DEFAULT_PORT


def _loopback_url(raw: str) -> str | None:
    try:
        parts = urllib.parse.urlsplit(raw)
        parsed_port = parts.port
    except ValueError:
        return None
    if parts.scheme != "http":
        return None
    if parts.username or parts.password:
        return None
    if (parts.hostname or "") not in _LOOPBACK_HOSTS:
        return None
    if parts.path or parts.query or parts.fragment:
        return None
    if parsed_port is None or not 1024 <= parsed_port <= 65535:
        return None
    return f"http://127.0.0.1:{parsed_port}"


def base_url() -> str:
    """RERANK_SERVICE_URL 只接受 loopback http；非法值回退 host:port 计算值。"""
    raw = _env("RERANK_SERVICE_URL").rstrip("/")
    if raw:
        parsed = _loopback_url(raw)
        if parsed:
            return parsed
    return f"http://{host()}:{port()}"


def candidate_count(total: int, top_k: int) -> int:
    """精排候选数：min(总数, max(top_k, RERANK_CANDIDATES))。"""
    if total <= 0:
        return 0
    try:
        want_top = int(top_k or 0)
    except (TypeError, ValueError):
        want_top = 0
    return min(int(total), max(want_top, candidates()))


def rerank(query: str, entries: list[dict], content_fn, transport, top_k: int = 5):
    """对 entries 前 candidate_n 条精排；返回 (结果副本, ok, err)。

    ok=False 且 err=None 表示「未启用/空候选/单候选」的正常跳过；
    ok=False 且 err 非空表示整批退化（保持原序，不部分排序）。
    """
    items = [dict(entry) for entry in entries]
    for item in items:
        item["rrf_rank"] = item.get("rank")
        item["rerank_score"] = None
    total = candidate_count(len(items), top_k)
    if total <= 1:
        for index, item in enumerate(items, 1):
            item["rank"] = index
        return items, False, None

    documents: list[str] = []
    for item in items[:total]:
        try:
            content = content_fn(item)
        except Exception:  # noqa: BLE001 - 取内容失败一律视为装配不完整
            content = None
        if not isinstance(content, str) or not content.strip():
            return items, False, "invalid_response"
        documents.append(content)

    try:
        scores, err = transport(query, documents)
    except Exception:  # noqa: BLE001 - 客户端异常不得影响检索主链路
        return items, False, "service_unavailable"
    if err:
        return items, False, str(err)
    if not isinstance(scores, (list, tuple)) or len(scores) != total:
        return items, False, "invalid_response"

    clean: list[float] = []
    for score in scores:
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            return items, False, "invalid_score"
        value = float(score)
        if not math.isfinite(value):
            return items, False, "invalid_score"
        clean.append(value)

    for index, item in enumerate(items[:total]):
        item["rerank_score"] = round(clean[index], 6)
    order = sorted(range(total), key=lambda i: (-clean[i], i))
    ordered = [items[i] for i in order] + items[total:]
    for index, item in enumerate(ordered, 1):
        item["rank"] = index
    return ordered, True, None
