# 调度运维手册（SCHEDULER_OPS）

- 适用版本：v0.83（PLAN P17.1 失败留痕可诊断 + P17.2 控制台页签与失败审计）
- 相关：`docs/specs/4.2-scheduled-triggers.md`、`docs/specs/multi-node-scheduling-v0.63.md`、`docs/CONCURRENCY.md`

## 1. 现状与边界

调度（定时 / 文件上传事件触发）在每次触发、跳过或拒绝时都会写一行
`workflow_trigger_attempts`，并在编排执行结束后回写终态。**失败有留痕、可查看，
尚无主动外发**：

- v0.82（17.1）：留痕补齐到可诊断——日志带 schedule_id / 定义名 / 异常消息，尝试表
  `reason` 带异常消息，`list_trigger_attempts` 输出终态与耗时。
- v0.83（17.2）：控制台新增「调度」页签与两个管理端点，`failed` / `abandoned`
  终态写审计「调度执行失败」，可按连续失败次数识别持续出错的调度。
- 未交付（17.3）：外发 webhook 告警（`SCHEDULER_ALERT_WEBHOOK`）——目前需要人
  打开控制台或查审计才能发现失败。

## 2. 数据模型：`workflow_trigger_attempts`

表定义见 `server/schedulers/schema.py:77`。容量上限 `ATTEMPT_CAPACITY = 100_000`，
超限时同事务裁到 `ATTEMPT_TRIM_RATIO = 0.9`（保留 9 万条，删最旧 1 万条）。

| 字段 | 含义 |
|---|---|
| `attempt_id` | 尝试 ID（`wft-` 前缀） |
| `schedule_id` / `trigger_id` | 调度 ID 与本次触发 ID |
| `trigger_source` | `scheduled` / `event` |
| `definition_name` | 流程定义名 |
| `creator` | 调度创建者（触发时重查身份） |
| `result` | 触发结果：`triggered`（已接单）/ `skipped`（同定义运行中互斥）/ `denied`（创建者失效或无权限） |
| `outcome` | 执行终态：`completed` / `failed` / `cancelled`（停机取消）/ `abandoned`（租约被接管）/ 空（尚未终结） |
| `reason` | 跳过/拒绝/失败原因；v0.82 起执行异常会带异常消息（≤200 字） |
| `finished_at` | 终态回写时间（`time.time()`） |
| `run_id` | 本次执行实例 ID（`wfr-` 前缀），关联 `workflow_instances` |
| `owner_id` | 执行节点 `INSTANCE_ID` |
| `payload_json` | 触发载荷（事件触发的文件路径等） |
| `created_at` | 尝试创建时间 |

写入口：`claims._insert_attempt()` 建行（`result` 三值），`claims._finish_attempt()`
只回写 `outcome = ''` 的行（避免覆盖启动清扫写入的 `abandoned`）。

## 3. 日志口径

调度日志统一带 `[scheduler]` 前缀，出现异常时按下面的关键字 grep：

| 关键字 | 级别 | 含义 |
|---|---|---|
| `自动触发执行失败 schedule=` | ERROR / WARNING | 编排执行异常（ERROR）或实例终态非 completed（WARNING）；同一行含 `definition=<定义名>`、异常类型与截断后的异常消息 |
| `运行租约已被接管` | WARNING | 心跳发现运行租约已被其他节点接管，当前执行会被取消并回写 `abandoned` |
| `触发跳过` | WARNING | 同名流程上一轮仍在执行（运行中互斥） |
| `触发拒绝` | WARNING | 调度创建者已失效（被吊销/删除） |
| `触发任务失败` | WARNING | `_run_gated` 包裹的任务抛出未捕获异常（防御性兜底） |
| `单轮触发失败` | WARNING | 调度循环一轮抛出异常，下一轮重试 |
| `调度队列积压` | WARNING | 在途作业数达到 `SCHEDULER_MAX_CONCURRENT × 8` 的整数倍 |
| `上传事件处理失败` | WARNING | 上传事件钩子异常，上传本身不受影响 |
| `触发作业派发失败` | WARNING | 单个作业派发失败，其余继续 |

PowerShell 示例：

```powershell
Select-String -Path logs\pap-*.log -Pattern "自动触发执行失败|触发跳过|触发拒绝|运行租约已被接管"
```

## 4. 查询入口

对话工具 `list_trigger_attempts(schedule_id="", limit=20)`（`server/tools_admin.py:592`
→ `server/schedulers/store.py:201`）按 `created_at` 倒序返回最近尝试（`limit` 夹在 1–100，
非数字回落 20）。认证模式下 `user` 角色只能看到自己创建的调度尝试；`approver` / `admin`
可见全部。输出一行一次尝试，v0.82 起格式为：

```text
- wft-1a2b3c4d5e6f [triggered] sched-demo 调度：wfs-0a1b2c3d4e5f 2026-12-19 08:00
  终态：failed 耗时：12.3s run_id：wfr-9f8e7d6c5b4a 原因：执行异常（RuntimeError）：编排爆炸
```

- `耗时` 为 `finished_at - created_at`：不足 1 秒显示 `Nms`，否则 `N.Ns`；未终结或
  时间戳损坏时不显示。
- `run_id` 可用于在 `workflow_instances` 中定位本轮实例与节点状态。
- 同文件另有 `list_schedules()`（`server/schedulers/store.py:180`）列出调度登记、
  触发方式与下次触发时间。

管理员另有两条只读 HTTP 入口（`server/routes/schedules.py`，`_admin_guard` 门禁，
开放模式 400 / 未登录 401 / 非管理员 403）：

| 端点 | 返回 |
|---|---|
| `GET /api/admin/schedules` | `{"schedules":[...]}`：全部未删除调度（含 `status='paused'` 等），每行原列 + `params_summary`、`created_at_text`、`next_run_text`、`running`、`consecutive_failures`、`attempt_count`、`fail_count`、`recent_attempts`（≤5）、`last_attempt`；查询失败返回 `{"schedules":[],"error":"调度查询失败"}` |
| `GET /api/admin/schedules/{schedule_id}/attempts?limit=100` | `{schedule_id, schedule, attempts, total, limit, consecutive_failures}`；`limit` 夹在 1–500；调度不存在返回 404 `{"error":"调度不存在"}`；`attempts[]` 每项含原列 + `duration_ms` |

**连续失败口径**（`store.admin_list_schedules` / `admin_list_attempts` 同一规则）：
按 `created_at DESC, attempt_id DESC` 遍历，`result != 'triggered'` 或 `outcome` 为空
的尝试跳过（不计入也不截断）；`outcome ∈ failed/abandoned` 计数 +1；
`outcome ∈ completed/cancelled` 停止计数；`skipped/denied` 不打断。`fail_count` 则是
全部历史里 `failed/abandoned` 的条数（非连续）。

### 4.1 失败审计

- 动作名：`调度执行失败`（审计容量 10 万条，超出裁剪最旧；`detail` 截断 200 字）。
- 写入点：`claims._finish_attempt()`（仅当 UPDATE 实际改到行，即本次调用首次把该
  attempt 置为终态时写，重复调用不重复写）与 `claims.recover_orphaned_runs()`
  （启动清扫写入 `abandoned` 时逐条写）。
- 字段：`actor` = 调度创建者（缺失时为 `scheduler`），`role` 空，`target` =
  `schedule_id`，`detail` = `<outcome> · run_id=<run_id> · <reason>`（`run_id` 为空
  则写 `run_id=-`）。
- 不写审计的终态：`completed`、`cancelled`。
- 查询：控制台「审计日志」页签按动作「调度执行失败」筛选；脚本用
  `GET /api/audit?action=调度执行失败`（需管理员或按 actor 过滤）。

## 5. 失败形态分诊

| attempt 形态 | 含义 | 处置 |
|---|---|---|
| `result=denied`，`outcome` 空 | 触发时创建者身份重解析失败（被吊销或删除） | 用新账号重建调度，或恢复账号 |
| `result=skipped` | 同名流程上一轮仍在执行（运行中互斥） | 确认上一轮实例是否卡住；卡住按「abandoned」处理 |
| `outcome=failed`，reason `执行失败（实例状态：X）` | 编排执行结束但实例状态非 completed（failed/aborted 等） | 用 `run_id` 查 `workflow_instances` 与节点日志定位失败节点 |
| `outcome=failed`，reason `执行异常（异常类型）：消息` | 编排执行抛异常 | 按异常消息与堆栈定位；定义/参数错误改定义后重新触发 |
| `outcome=abandoned` | 运行租约被另一节点接管（`RUN_LEASE_TTL = 90s` 内无心跳） | 排查原节点是否卡死/网络分区；确认新实例接手结果 |
| `outcome=cancelled` | 服务停机取消（`stop_loop` 取消在途任务） | 非故障；重启后按 `next_run` 正常触发 |
| `result=triggered`，`outcome` 空 且长时间不终结 | 崩溃遗留（进程被杀） | 启动时 `recover_orphaned_runs()` 会清扫为 `abandoned`；查启动日志 |

## 6. 运行机制与配置

| 项 | 值 / 位置 |
|---|---|
| 开关 | `SCHEDULER_ENABLED`（默认 `true`）；`false` 时本节点不参与调度选主 |
| 节点内并发 | `SCHEDULER_MAX_CONCURRENT`（默认 `2`）；单作业扇出受 `min(扇出, max_parallel, 4)` 限制 |
| 轮询周期 | `SCHED_LOOP_INTERVAL = 30.0` 秒（`server/schedulers/schema.py:21`） |
| 最小间隔 | `MIN_INTERVAL_SECONDS = 60` 秒（`server/schedulers/schema.py:19`） |
| 运行租约 | `RUN_LEASE_TTL = 90.0` 秒（`server/instance.py:23`）；心跳间隔 `RUN_HEARTBEAT_INTERVAL = 15.0` 秒（`server/instance.py:22`） |
| 选主 | `instance.acquire_lease("scheduler", INSTANCE_ID, ...)`，多节点共享 `STATE_DB` 时只有一个节点跑调度循环 |
| 启动清扫 | `recover_orphaned_runs()`（`server/main.py` lifespan 内）；`STALE_RUNNING_GRACE = 3600s` |
| 积压告警阈值 | `SCHEDULER_MAX_CONCURRENT × 8`（`server/schedulers/runtime.py:67`） |

## 7. 巡检节奏

- **每日**：grep 一次 `自动触发执行失败|触发跳过|触发拒绝|运行租约已被接管`；
  对 `outcome=failed` 的 `run_id` 查实例终态。
- **每周**：按调度抽一条 `list_trigger_attempts(schedule_id=...)` 确认最近一轮
  `outcome=completed`、耗时无异常增长；核对 `workflow_trigger_attempts` 行数是否
  接近 10 万上限（接近时先导出留存再清理）。
- **变更后**：改动流程定义或调度参数后，手工触发一次并确认新尝试 `outcome` 为
  `completed`；重启后确认启动日志无 `recover_orphaned_runs` 清扫异常。
- **告警（17.3 交付前）**：暂无主动外发，巡检需人工执行；v0.83 起在控制台
  「调度」页签看「连续失败」与「最近尝试」，点「尝试明细」看 `run_id` / 原因；
  也可在「审计日志」页签按动作「调度执行失败」筛选。

## 8. 上线核对

- [ ] `SCHEDULER_ENABLED=true` 且仅预期节点持有调度租约（`cluster_instances` 中
      `lease` 记录为 scheduler）。
- [ ] 已用 grep 确认日志带 `[scheduler]` 前缀且轮询周期正常（30s）。
- [ ] `list_schedules()` 能看到全部登记，`list_trigger_attempts()` 能查到最近一次
      成功尝试（`终态：completed`）。
- [ ] 人为制造一次失败（如定义校验失败），确认日志一行含 `schedule_id` 与定义名，
      且 `list_trigger_attempts()` 显示 `终态：failed 耗时：... 原因：执行异常（...）`。
- [ ] 触发历史容量与保留策略已告知运维（10 万条上限，超限自动裁剪最旧 10%）。
- [ ] 管理员登录控制台「调度」页签能看到该调度，连续失败数在人为制造一次失败后
      变为 1，「审计日志」按动作「调度执行失败」能查到对应 `schedule_id` 与 `run_id`；
      恢复定义并成功触发一轮后连续失败数归零。
