# Spec — 容量规划与扩容口径（v0.76）

> 状态：**已实现**（2026-12-17）。来源：`docs/PLAN.md` 10.6。
> 前置：v0.75 已完成（镜像摘要、镜像门禁、离线制品）。

## 1. 背景与问题

v0.63 多节点、v0.67 容量治理、v0.75 离线交付相继落地后，扩容口径仍散在
多处且缺一个可执行公式：

- 每个实例固定持有三个 `max_size=8` 的连接池（状态库、用量库、
  checkpointer），但部署文档只写了「共享同一 PostgreSQL」，没有给出
  `max_connections` 与实例数的换算，容易在加节点时把 PG 打满，
  表现为入口 `503 service_unavailable`（池 `timeout=5` 取不到连接）。
- 调度 executor 在 v0.75 及之前**没有并发闸门**：`_dispatch` 直接
  `create_task`，一轮 `process_due` 返回多少作业就同时跑多少，模型侧
  并发不可控，也没有可配置项可供纵向扩容。
- `FencedCheckpointer` 的多节点 TOCTOU 窗口在 v0.71 只作为「已知边界」
  记录，未明确写成**主动接受的取舍**，评审无法判断是否还会被修复。

## 2. 目标与非目标

### 2.1 目标

1. `docs/DEPLOYMENT.md` 新增「步骤 5f：容量规划与扩容」，含
   `max_connections >= 实例数 × 单实例峰值 + 余量` 公式、单实例峰值
   16/24 的推导与实例数换算示例。
2. 调度执行并发度可配置（`SCHEDULER_MAX_CONCURRENT`，默认 2），
   超限作业在内存排队，并给出纵向/横向扩容口径。
3. 对话并发槽的集群语义（全局值而非单节点值）与模型侧总并发估算公式
   一并写入同一节。
4. TOCTOU 窗口在 `multi-node-scheduling-v0.63.md` §8 写成显式接受项，
   含接受理由、触发条件与影响范围。

### 2.2 非目标

- 不改连接池上限（`max_size=8` 保持），不引入动态池伸缩。
- 不把调度作业接入对话并发槽：两者语义不同（槽位有 TTL 与心跳，
  面向请求入口；调度作业是长任务且已有运行租约互斥）。
- 不实现调度作业的跨节点横向分摊（同一数据库只有一个领导者），
  只在文档中说明替代路径。
- 不为 TOCTOU 加分布式锁或跨库事务。

## 3. 设计

### 3.1 调度执行闸门

`server/schedulers/runtime.py` 新增进程内 `asyncio.Semaphore`：

```python
_GATE: asyncio.Semaphore | None = None
_GATE_LOOP: asyncio.AbstractEventLoop | None = None
_GATE_LIMIT: int | None = None

def _gate() -> asyncio.Semaphore:
    global _GATE, _GATE_LOOP, _GATE_LIMIT
    loop = asyncio.get_running_loop()
    limit = config.SCHEDULER_MAX_CONCURRENT
    if _GATE is None or _GATE_LOOP is not loop or _GATE_LIMIT != limit:
        _GATE = asyncio.Semaphore(limit)
        _GATE_LOOP = loop
        _GATE_LIMIT = limit
    return _GATE
```

`_dispatch(job)` 改为 `create_task(_run_gated(job))`，`_TASKS` 与
done 回调语义不变，因此 `stop_loop()` 仍能取消排队与在途任务。

按事件循环惰性重建的理由：`asyncio.Semaphore` 在首次阻塞时绑定运行
循环，而测试与嵌套 app 实例会反复新建循环；沿用旧闸门会抛
「bound to a different event loop」。上限变化同样重建，便于测试与
热改配置后的下一次派发生效。

### 3.2 排队取消的终态补偿

排队中的作业被 `stop_loop()` 取消时，从未进入 `execute_job`，
不会走到它内部的 `except CancelledError` 分支。若不管，attempt 会停在
`result='triggered'`、`outcome=''`，要等实例判死（`INSTANCE_TTL=45s`）
后由恢复清扫写成 `abandoned`（语义为「执行结果未知」）。

`_run_gated` 因此区分「已进入执行」与「仍在排队」：

```python
started = False
try:
    async with _gate():
        started = True
        await _executor.execute_job(job)
except asyncio.CancelledError:
    if not started:
        _claims._finish_attempt(
            job.get("schedule_id", ""), job.get("trigger_id", ""),
            "cancelled", "停机取消（排队未执行）")
    raise
```

语义更准确（确实没执行），也不依赖恢复清扫的 45s 延迟。

### 3.3 积压告警

`_dispatch` 在任务集合深度达到 `SCHEDULER_MAX_CONCURRENT × 8` 的整数倍时
输出一次 WARNING（含当前深度与上限），提示检查模型侧排队或调大上限。
只在倍数点触发，避免每轮 tick 刷屏。

### 3.4 配置项

```python
SCHEDULER_MAX_CONCURRENT = _env_num(
    "SCHEDULER_MAX_CONCURRENT", 2, int, minimum=1)
```

默认 2 的推导：单作业内部并行度 = `min(扇出上限, max_parallel,
GLOBAL_MAX_PARALLEL=4)`，2 个作业约 8 路模型调用，与
`CHAT_GLOBAL_CONCURRENCY=8` 对齐。非法值/小于 1 回退默认并告警
（沿用 `_env_num` 既有行为）。

## 4. 验收

| 验收 | 方式 | 结果 |
|---|---|---|
| AC1 部署文档含连接预算公式 | `tests/test_capacity_scaling_v076.py` 断言步骤 5f 含公式、16/24 峰值、纵向/横向口径 | 通过 |
| AC2 并发度可配置且闸门生效 | 5 个作业、上限 2 → 同时在跑 2 个、`_TASKS` 5 个；上限 1 → 严格串行 | 通过 |
| AC2 停机取消排队作业 | 排队作业被 `stop_loop` 取消并落 `cancelled` / 「排队未执行」 | 通过 |
| AC2 闸门按循环/上限重建 | 两次 `asyncio.run` 得到不同闸门；改上限后重建 | 通过 |
| AC3 TOCTOU 显式接受项 | spec §8 含「显式接受项」「孤儿」「10.6」 | 通过 |

回归：`tests/test_workflow_schedules.py tests/test_module_boundaries_v068.py`
→ 73 passed / 1 skipped；`tests/test_capacity_scaling_v076.py` → 12 passed；
全量 `python -m pytest -q` → **2311 passed / 32 skipped / 864.75s**。

## 5. 已知边界

- 闸门是**进程内**的：多实例部署时每个节点各自 `SCHEDULER_MAX_CONCURRENT`，
  但只有领导者节点真正派发，因此集群口径等于领导者单节点的值。
- 排队只在内存：进程崩溃时排队作业随进程消失，attempt 由恢复清扫写
  `abandoned`（与「claim 后崩溃」同一取舍，不重放）。
- 积压告警是日志而非指标，未接入 Prometheus；需要时再按
  `len(_TASKS)` 暴露。
- 连接池上限仍硬编码 8，未做环境变量化；扩容只能靠加实例或改代码，
  公式已给出换算口径。
