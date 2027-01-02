"""v0.76 / PLAN 10.6：容量与扩容文档化 + 调度执行并发闸门。

AC1：DEPLOYMENT 含 PG 连接预算公式与实例数换算示例；
AC2：调度 executor 单实例并发度可配置（SCHEDULER_MAX_CONCURRENT），
      超限作业在内存排队，stop_loop 能取消排队与在途任务；
AC3：FencedCheckpointer 多节点 TOCTOU 窗口写入 spec 的显式接受项。
"""
import asyncio
import logging
from pathlib import Path

import pytest

from server import config
from server.schedulers import runtime as schedulers_runtime
from server.schedulers import claims as schedulers_claims
from server.schedulers import executor as schedulers_executor

ROOT = Path(__file__).resolve().parents[1]


def _sched():
    from server import schedulers
    return schedulers


@pytest.fixture(autouse=True)
def _reset_gate():
    yield
    try:
        from server import schedulers
        runtime = __import__("server.schedulers.runtime", fromlist=["x"])
        runtime._GATE = None
        runtime._GATE_LOOP = None
        runtime._GATE_LIMIT = None
        schedulers._TASKS.clear()
        schedulers_runtime._LOOP_TASK = None
    except ImportError:
        pass


# ---------------------------------------------------------------- AC2 配置项


def test_ac2_default_concurrency_is_two(monkeypatch):
    monkeypatch.delenv("SCHEDULER_MAX_CONCURRENT", raising=False)
    assert config._env_num("SCHEDULER_MAX_CONCURRENT", 2, int,
                           minimum=1) == 2


def test_ac2_invalid_and_out_of_range_fall_back(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="server.config"):
        monkeypatch.setenv("SCHEDULER_MAX_CONCURRENT", "abc")
        assert config._env_num("SCHEDULER_MAX_CONCURRENT", 2, int,
                               minimum=1) == 2
        monkeypatch.setenv("SCHEDULER_MAX_CONCURRENT", "0")
        assert config._env_num("SCHEDULER_MAX_CONCURRENT", 2, int,
                               minimum=1) == 2
    assert "SCHEDULER_MAX_CONCURRENT" in caplog.text


def test_ac2_env_example_documents_setting():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "SCHEDULER_MAX_CONCURRENT=2" in text


# ---------------------------------------------------------------- AC2 闸门


def test_ac2_gate_caps_concurrent_jobs(monkeypatch):
    S = _sched()
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 2)
    release = asyncio.Event()
    state = {"inflight": 0, "peak": 0}

    async def fake_execute(job):
        state["inflight"] += 1
        state["peak"] = max(state["peak"], state["inflight"])
        try:
            await release.wait()
        finally:
            state["inflight"] -= 1

    monkeypatch.setattr(schedulers_executor, "execute_job", fake_execute)

    async def main():
        tasks = [S._dispatch({"schedule_id": f"wfs-{i}"}) for i in range(5)]
        await asyncio.sleep(0.05)
        assert state["inflight"] == 2          # 只有上限个作业真正开跑
        assert len(S._TASKS) == 5              # 其余 3 个在闸门处排队
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(main())
    assert state["peak"] == 2
    assert not S._TASKS


def test_ac2_gate_serializes_when_limit_is_one(monkeypatch):
    S = _sched()
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 1)
    order = []

    async def fake_execute(job):
        order.append(("start", job["schedule_id"]))
        await asyncio.sleep(0.01)
        order.append(("end", job["schedule_id"]))

    monkeypatch.setattr(schedulers_executor, "execute_job", fake_execute)

    async def main():
        await asyncio.gather(*[S._dispatch({"schedule_id": str(i)})
                               for i in range(3)])

    asyncio.run(main())
    assert [kind for kind, _ in order] == ["start", "end"] * 3


def test_ac2_stop_loop_cancels_queued_jobs(monkeypatch):
    S = _sched()
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 1)
    started = asyncio.Event()

    async def slow(job):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(schedulers_executor, "execute_job", slow)

    async def main():
        S.start_loop()
        running = S._dispatch({"schedule_id": "wfs-run"})
        await started.wait()
        queued = [S._dispatch({"schedule_id": f"wfs-q{i}"}) for i in range(2)]
        await S.stop_loop()
        return running, queued

    running, queued = asyncio.run(main())
    assert running.cancelled() or running.done()
    assert all(t.cancelled() or t.done() for t in queued)
    assert not S._TASKS


def test_ac2_gate_rebuilds_per_loop_and_limit(monkeypatch):
    runtime = __import__("server.schedulers.runtime", fromlist=["x"])
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 2)

    async def first():
        return runtime._gate()

    gate_a = asyncio.run(first())
    gate_b = asyncio.run(first())              # 新事件循环 → 新闸门
    assert gate_a is not gate_b

    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 5)

    async def second():
        return runtime._gate()

    assert asyncio.run(second()) is not gate_b  # 上限变化 → 重建


def test_ac2_queued_job_marked_cancelled_on_shutdown(monkeypatch):
    S = _sched()
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 1)
    started = asyncio.Event()
    finished = []
    monkeypatch.setattr(schedulers_claims, "_finish_attempt",
                        lambda *a, **kw: finished.append((a, kw)))

    async def slow(job):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(schedulers_executor, "execute_job", slow)

    async def main():
        S.start_loop()
        S._dispatch({"schedule_id": "wfs-run", "trigger_id": "t-run"})
        await started.wait()
        queued = S._dispatch({"schedule_id": "wfs-q", "trigger_id": "t-q"})
        await S.stop_loop()
        return queued

    queued = asyncio.run(main())
    assert queued.cancelled() or queued.done()
    reasons = [a[2] for a, _ in finished]
    assert "cancelled" in reasons
    assert any("排队未执行" in a[3] for a, _ in finished if len(a) > 3)


def test_ac2_gate_defaults_without_env(monkeypatch):
    S = _sched()
    monkeypatch.setattr(config, "SCHEDULER_MAX_CONCURRENT", 2)
    seen = []

    async def fake_execute(job):
        seen.append(job)

    monkeypatch.setattr(schedulers_executor, "execute_job", fake_execute)

    async def main():
        await S._dispatch({"schedule_id": "wfs-1"})

    asyncio.run(main())
    assert seen == [{"schedule_id": "wfs-1"}]


# ---------------------------------------------------------------- AC1 文档


def test_ac1_deployment_has_connection_budget_formula():
    text = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    section = text.split("### 步骤 5f", 1)[1].split("### 步骤 6", 1)[0]
    assert "max_connections >= 实例数 × 单实例峰值 + 余量" in section
    assert "min_size=1, max_size=8" in section or "上限均为 8" in section
    assert "SCHEDULER_MAX_CONCURRENT" in section
    assert "CHAT_GLOBAL_CONCURRENCY" in section
    # 纵向/横向两种扩容口径都要有结论
    assert "纵向" in section and "横向" in section
    assert "不提升定时触发吞吐" in section


def test_ac1_deployment_pool_limits_match_code():
    text = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    section = text.split("### 步骤 5f", 1)[1].split("### 步骤 6", 1)[0]
    db_src = (ROOT / "server/db/connection.py").read_text(encoding="utf-8")
    cp_src = (ROOT / "server/agent/checkpointer.py").read_text(
        encoding="utf-8")
    from server import config as _cfg
    assert "max_size=" in db_src and "max_size=" in cp_src
    assert _cfg.PG_POOL_MAX_SIZE == 8 and _cfg.PG_CHECKPOINTER_POOL_MAX == 8
    assert "24" in section and "16" in section   # 三池 / 两池峰值


def test_ac3_toctou_explicit_acceptance_recorded():
    text = (ROOT / "docs/specs/multi-node-scheduling-v0.63.md").read_text(
        encoding="utf-8")
    section = text.split("## 8. 已知边界与风险", 1)[1].split("## 9.", 1)[0]
    assert "显式接受项" in section
    assert "孤儿" in section
    assert "10.6" in section
