"""Rerank 就绪探针（容器启动期使用，spec §3.3/§3.6）。

只依赖 stdlib 与挂载的 /app/kb_rerank.py：RERANK_ENABLED、端口与探活超时一律走
共享规范化函数，不自行实现另一套 env 解析。

退出码：0 = ready 或 disabled；1 = loading/超时/其他可重试失败（调用方每秒重试，
最多 30 次）；2 = 终态 model_unavailable（不再重试，主服务照常启动，检索退化为 RRF）。
"""

from __future__ import annotations

import http.client
import json
import sys

import kb_rerank

MAX_BODY = 1024 * 1024


def _health_target() -> tuple[str, int]:
    """由共享 base_url() 得出 (host, port)，不自行解析端口。"""
    target = kb_rerank.base_url().split("://", 1)[-1]
    host, _, port = target.partition(":")
    return host, int(port or kb_rerank.DEFAULT_PORT)


def probe() -> int:
    if not kb_rerank.enabled():
        return 0
    host, port = _health_target()
    try:
        conn = http.client.HTTPConnection(host, port, timeout=kb_rerank.probe_timeout())
        try:
            conn.request("GET", "/health")
            resp = conn.getresponse()
            status = resp.status
            raw = resp.read(MAX_BODY + 1)
        finally:
            conn.close()
    except (TimeoutError, OSError, http.client.HTTPException, ValueError):
        return 1
    if len(raw) > MAX_BODY:
        return 1
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        data = None
    if status == 200:
        if isinstance(data, dict) and data.get("ready") is True:
            return 0
        if isinstance(data, dict) and data.get("enabled") is False:
            return 0
        return 1
    if isinstance(data, dict) and data.get("error") == "model_unavailable":
        return 2
    return 1


def main() -> int:
    code = probe()
    if code == 0:
        print("[rerank] 就绪检查通过", file=sys.stderr)
    elif code == 1:
        print("[rerank] 模型仍在加载或服务尚未就绪", file=sys.stderr)
    else:
        print("[rerank] 模型服务不可用，检索将退化为 RRF", file=sys.stderr)
    sys.exit(code)


if __name__ == "__main__":
    main()
