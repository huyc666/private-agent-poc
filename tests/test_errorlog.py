"""PLAN 6.9 系统错误日志：文件 handler、保留策略、查询、全局异常、端点权限。"""
import asyncio
import logging
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import audit, auth, config, errorlog


def _today_file() -> Path:
    return Path(config.LOG_DIR) / f"pap-{time.strftime('%Y%m%d')}.log"


def _root_file_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger().handlers
            if isinstance(h, errorlog.DailyFileHandler)]


@pytest.fixture
def log_env():
    """装配文件日志并在用例结束后摘除（避免 handler 指向已删除的 tmp 目录）。"""
    path = errorlog.setup()
    assert path is not None
    yield path
    errorlog.shutdown()


def test_setup_is_idempotent_and_writes_daily_file(log_env):
    assert log_env == _today_file()
    logger = logging.getLogger("test.errorlog")
    logger.info("第一条记录")
    logger.warning("第二条记录")

    errorlog.setup()  # 重复装配不得叠加 handler
    assert len(_root_file_handlers()) == 1

    text = _today_file().read_text(encoding="utf-8")
    assert "第一条记录" in text and "第二条记录" in text
    assert "WARNING" in text


def test_retention_prunes_files_outside_window(log_env):
    logs = Path(config.LOG_DIR)
    logs.mkdir(parents=True, exist_ok=True)
    old = logs / "pap-20200101.log"
    old.write_text("old\n", encoding="utf-8")
    unrelated = logs / "unrelated.log"
    unrelated.write_text("keep me\n", encoding="utf-8")
    keep = logs / f"pap-{time.strftime('%Y%m%d')}.log"

    logging.getLogger("test.errorlog").info("触发一次写入与清理")

    assert keep.exists(), "写入后当天文件必须存在"
    assert not old.exists(), "超出保留窗口的按日文件应被删除"
    assert unrelated.exists(), "非 pap-*.log 文件不在清理范围内"


def test_query_filters_level_time_keyword_and_pagination(log_env):
    logger = logging.getLogger("test.query")
    logger.info("普通消息 alpha")
    for i in range(3):
        logger.error("失败消息 boom-%d", i)

    only_error = errorlog.query(level="ERROR")
    assert only_error["total"] == 3
    assert {r["level"] for r in only_error["items"]} == {"ERROR"}

    now = int(time.time() * 1000)
    assert errorlog.query(since_ms=now + 60_000)["total"] == 0
    assert errorlog.query(since_ms=now - 60_000)["total"] == 4

    keyword = errorlog.query(keyword="ALPHA")
    assert keyword["total"] == 1
    assert "alpha" in keyword["items"][0]["message"]

    page2 = errorlog.query(page=2, size=3)
    assert page2["total"] == 4
    assert page2["size"] == 3
    assert len(page2["items"]) == 1
    # size 收敛到上限，防止大响应
    assert errorlog.query(size=10_000)["size"] == 200
    assert errorlog.query(page=0)["page"] == 1


def test_query_merges_traceback_continuation_lines(log_env):
    try:
        raise ValueError("boom-detail")
    except ValueError:
        logging.getLogger("test.exc").exception("捕获后记录")

    result = errorlog.query(keyword="boom-detail")
    assert result["total"] == 1
    message = result["items"][0]["message"]
    assert "Traceback (most recent call last)" in message
    assert "ValueError: boom-detail" in message


def test_query_truncates_oversized_message(log_env, monkeypatch):
    monkeypatch.setattr(config, "LOG_MAX_ITEM_CHARS", 200, raising=False)
    logging.getLogger("test.long").info("x" * 1000)

    item = errorlog.query(keyword="xxxx")["items"][0]
    assert len(item["message"]) <= 200 + len("\n…（已截断）")
    assert item["message"].endswith("…（已截断）")


def test_uncaught_exception_returns_request_id_and_writes_log_and_audit(log_env):
    app = FastAPI()
    errorlog.install(app)

    @app.get("/boom")
    async def boom():
        raise RuntimeError("未处理的测试异常")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/boom", headers={"X-Request-Id": "req-abc"})
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"] == "internal error"
    assert body["request_id"] == "req-abc"
    assert "Traceback" not in resp.text, "响应体不得泄露栈"

    text = _today_file().read_text(encoding="utf-8")
    assert "未处理异常" in text
    assert "RuntimeError: 未处理的测试异常" in text
    assert "req-abc" in text

    records = audit.query(action="系统错误", limit=100)
    assert records, "CRITICAL 级错误必须同步写 audit_log"
    assert "未处理的测试异常" in records[0]["detail"]


def test_uncaught_exception_generates_request_id_when_header_missing(log_env):
    app = FastAPI()
    errorlog.install(app)

    @app.get("/boom2")
    async def boom2():
        raise RuntimeError("无请求头")

    resp = TestClient(app, raise_server_exceptions=False).get("/boom2")
    rid = resp.json()["request_id"]
    assert rid and rid != "-"
    assert rid in _today_file().read_text(encoding="utf-8")


def test_logs_endpoint_requires_admin(client_factory):
    client = client_factory()
    assert client.get("/api/admin/logs").status_code == 401

    user_key = auth.add_user("log-user", role="user")
    assert client.get("/api/admin/logs",
                      headers={"Authorization": f"Bearer {user_key}"}
                      ).status_code == 403

    admin_key = auth.add_user("log-admin", role="admin")
    resp = client.get("/api/admin/logs?level=ERROR&size=5",
                      headers={"Authorization": f"Bearer {admin_key}"})
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"total", "page", "size", "items", "files"}
    assert data["size"] == 5


def test_query_reads_isolated_tmp_directory():
    # conftest 逐用例把 LOG_DIR 指到 tmp_path：绝不能读到仓库 logs/
    assert Path(config.LOG_DIR) != Path(config.PROJECT_ROOT) / "logs"


def test_query_on_missing_directory_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "nope", raising=False)
    result = asyncio.run(asyncio.to_thread(errorlog.query))
    assert result["total"] == 0
    assert result["items"] == []
    assert result["files"] == []
