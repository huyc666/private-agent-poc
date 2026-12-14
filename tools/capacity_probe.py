"""容量压测脚本（PLAN 9.7 / v0.67，S14）。

在临时目录建库，并用本地假 OpenAI 兼容服务启动真实 FastAPI/uvicorn 服务，
测量对话并发上限、吞吐、时延、槽位残留和事件循环延迟。

用法：
    python tools/capacity_probe.py --users 4 --requests-per-user 6
"""
import argparse
import asyncio
import json
import os
import socket
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_http(url: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"服务未就绪: {url}")


class _ThreadServer:
    def __init__(self, application, port: int):
        self.loop = asyncio.new_event_loop()
        config = uvicorn.Config(
            application, host="127.0.0.1", port=port, log_level="warning",
            access_log=False)
        self.server = uvicorn.Server(config)
        self.port = port
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self.server.serve())

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
        try:
            self.loop.call_soon_threadsafe(self.loop.stop)
        except Exception:
            pass


def _fake_llm_app(delay: float) -> FastAPI:
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        body = await request.json()
        await asyncio.sleep(delay)
        model = body.get("model") or "fake-model"
        if not body.get("stream"):
            return JSONResponse({
                "id": "chatcmpl-probe",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }],
                "usage": {
                    "prompt_tokens": 8,
                    "completion_tokens": 2,
                    "total_tokens": 10,
                },
            })

        async def stream():
            created = int(time.time())
            base = {
                "id": "chatcmpl-probe", "object": "chat.completion.chunk",
                "created": created, "model": model,
            }
            first = dict(base)
            first["choices"] = [{
                "index": 0,
                "delta": {"role": "assistant", "content": "ok"},
                "finish_reason": None,
            }]
            yield f"data: {json.dumps(first)}\n\n"
            await asyncio.sleep(0.005)
            last = dict(base)
            last["choices"] = [{
                "index": 0, "delta": {}, "finish_reason": "stop",
            }]
            last["usage"] = {
                "prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10,
            }
            yield f"data: {json.dumps(last)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, int(len(ordered) * 0.95) - 1)
    return ordered[index]


async def _drive_requests(base_url: str, users: int, per_user: int,
                          message_length: int, results: list) -> None:
    limits = httpx.Limits(max_connections=max(32, users * per_user),
                          max_keepalive_connections=32)
    message = "测" * message_length
    async with httpx.AsyncClient(timeout=60.0, limits=limits) as client:
        async def one(user: int, index: int) -> None:
            started = time.perf_counter()
            status = 0
            error_code = ""
            try:
                async with client.stream(
                        "POST", f"{base_url}/api/chat",
                        json={"message": message,
                              "user_id": f"probe-user-{user}"}) as resp:
                    status = resp.status_code
                    body = await resp.aread()
                    if status == 429:
                        try:
                            error_code = str(json.loads(body).get("error") or "")
                        except Exception:
                            error_code = ""
            except Exception as e:
                error_code = type(e).__name__
            elapsed = (time.perf_counter() - started) * 1000.0
            results.append({
                "user": user, "index": index, "status": status,
                "error": error_code, "ms": elapsed,
            })

        await asyncio.gather(*[
            one(user, index)
            for user in range(users)
            for index in range(per_user)
        ])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=4)
    parser.add_argument("--requests-per-user", type=int, default=6)
    parser.add_argument("--model-delay", type=float, default=0.25)
    parser.add_argument("--message-length", type=int, default=200)
    parser.add_argument("--rate-limit", type=int, default=120)
    args = parser.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="capacity-probe-"))
    fake_port = _free_port()
    app_port = _free_port()
    os.environ.update({
        "MOCK_LLM": "false",
        "LLM_BASE_URL": f"http://127.0.0.1:{fake_port}/v1",
        "LLM_API_KEY": "probe-key",
        "MODEL_NAME": "fake-model",
        "AUTH_ENABLED": "false",
        "CHECKPOINTER": "memory",
        "STATE_DB": str(tmp / "state.db"),
        "USAGE_DB": str(tmp / "usage.db"),
        "TOOL_WORKSPACE": str(tmp / "ws"),
        "UPLOADS_DIR": str(tmp / "ws" / "uploads"),
        "OUTPUTS_DIR": str(tmp / "ws" / "outputs"),
        "SKILLS_DIR": str(tmp / "skills"),
        "PERSONAL_SKILLS_DIR": str(tmp / "skills_personal"),
        "CUSTOM_TOOLS_DIR": str(tmp / "custom_tools"),
        "PERSONAL_CUSTOM_TOOLS_DIR": str(tmp / "custom_tools_personal"),
        "PACKS_DIR": str(tmp / "packs"),
        "LANGFUSE_ENABLED": "false",
        "SANDBOX_URL": "",
        "SANDBOX_AUTO_BUILD": "false",
        "PACK_SIGNING_KEY": "",
        "AUTH_BOOTSTRAP_ADMIN": "",
        "MCP_ENABLED": "false",
        "CONNECTORS_ENABLED": "false",
        "SCHEDULER_ENABLED": "false",
        "API_RATE_LIMIT_PER_MINUTE": str(args.rate_limit),
        "CHAT_GLOBAL_CONCURRENCY": "8",
        "CHAT_USER_CONCURRENCY": "2",
    })

    from server.main import app  # noqa: E402  (须在设置环境变量后导入)

    fake = _ThreadServer(_fake_llm_app(args.model_delay), fake_port)
    server = _ThreadServer(app, app_port)
    fake.start()
    server.start()
    try:
        _wait_http(f"http://127.0.0.1:{fake_port}/docs")
        _wait_http(f"http://127.0.0.1:{app_port}/api/liveness")

        stop = threading.Event()
        peaks = {"global": 0, "user": 0}

        def watch_slots() -> None:
            while not stop.is_set():
                try:
                    conn = sqlite3.connect(os.environ["STATE_DB"], timeout=0.5)
                    try:
                        rows = conn.execute(
                            "SELECT scope, COUNT(*) FROM concurrency_slots "
                            "WHERE expires_at >= ? GROUP BY scope",
                            (time.time(),)).fetchall()
                    finally:
                        conn.close()
                    for scope, count in rows:
                        key = "global" if scope == "global" else "user"
                        peaks[key] = max(peaks[key], int(count))
                except sqlite3.Error:
                    pass
                time.sleep(0.015)

        watcher = threading.Thread(target=watch_slots, daemon=True)
        watcher.start()

        lags: list[float] = []
        lag_stop = threading.Event()

        def watch_loop() -> None:
            next_tick = time.perf_counter() + 0.05
            while not lag_stop.is_set():
                time.sleep(max(0.0, next_tick - time.perf_counter()))
                target = next_tick
                next_tick += 0.05
                if time.perf_counter() - target > 0.5:
                    next_tick = time.perf_counter() + 0.05

                async def ping() -> None:
                    await asyncio.sleep(0)

                future = asyncio.run_coroutine_threadsafe(ping(), server.loop)
                try:
                    future.result(timeout=2.0)
                    lags.append(max(0.0, (time.perf_counter() - target) * 1000))
                except Exception:
                    pass

        lag_watcher = threading.Thread(target=watch_loop, daemon=True)
        lag_watcher.start()

        results: list[dict] = []
        started = time.perf_counter()
        asyncio.run(_drive_requests(
            f"http://127.0.0.1:{app_port}", args.users,
            args.requests_per_user, args.message_length, results))
        elapsed = time.perf_counter() - started
        time.sleep(0.3)
        stop.set()
        lag_stop.set()
        watcher.join(timeout=1.0)
        lag_watcher.join(timeout=1.0)

        conn = sqlite3.connect(os.environ["STATE_DB"])
        try:
            residual = conn.execute(
                "SELECT COUNT(*) FROM concurrency_slots").fetchone()[0]
        finally:
            conn.close()

        ok = [r for r in results if r["status"] == 200]
        status_429 = [r for r in results if r["status"] == 429]
        unexpected_5xx = [r for r in results if r["status"] >= 500
                          or r["status"] == 0]
        latencies = [r["ms"] for r in ok]
        summary = {
            "requests": len(results),
            "ok": len(ok),
            "status_429": len(status_429),
            "status_429_by_error": {
                code: sum(1 for r in status_429 if r["error"] == code)
                for code in sorted({r["error"] for r in status_429})
            },
            "unexpected_5xx": len(unexpected_5xx),
            "throughput_rps": round(len(results) / elapsed, 2) if elapsed else 0,
            "ok_p50_ms": round(statistics.median(latencies), 1) if latencies else 0,
            "ok_p95_ms": round(_p95(latencies), 1),
            "peak_global_slots": peaks["global"],
            "peak_user_slots": peaks["user"],
            "residual_slots": residual,
            "loop_lag_p95_ms": round(_p95(lags), 1),
            "elapsed_s": round(elapsed, 2),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))

        passed = (
            summary["unexpected_5xx"] == 0
            and summary["peak_global_slots"] <= 8
            and summary["peak_user_slots"] <= 2
            and summary["residual_slots"] == 0
            and summary["status_429"] > 0
            and summary["loop_lag_p95_ms"] <= 100.0
        )
        print("PASS" if passed else "FAIL")
        return 0 if passed else 1
    finally:
        fake.stop()
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
