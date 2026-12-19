# 调度运维手册（SCHEDULER_OPS）

- 适用版本：v0.84（PLAN P17.1 失败留痕可诊断 + P17.2 控制台页签与失败审计 + P17.3 外发告警）
- 相关：`docs/specs/4.2-scheduled-triggers.md`、`docs/specs/multi-node-scheduling-v0.63.md`、`docs/CONCURRENCY.md`

## 1. 现状与边界

调度（定时 / 文件上传事件触发）在每次触发、跳过或拒绝时都会写一行
`workflow_trigger_attempts`，并在编排执行结束后回写终态。**失败有留痕、可查看，
尚无主动外发**：

- v0.82（17.1）：留痕补齐到可诊断——日志带 schedule_id / 定义名 / 异常消息，尝试表
  `reason` 带异常消息，`list_trigger_attempts` 输出终态与耗时。
- v0.83（17.2）：控制台新增「调度」页签与两个管理端点，`failed` / `abandoned`
  终态写审计「调度执行失败」，可按连续失败次数识别持续出错的调度。
- v0.84（17.3）：外发 webhook 告警——`SCHEDULER_ALERT_WEBHOOK` 非空时，同一调度
  连续失败达到 `SCHEDULER_ALERT_THRESHOLD` 次后 POST 一条 JSON 到 webhook；窗口
  `SCHEDULER_ALERT_WINDOW_SECONDS` 内去重（best-effort），发送失败只 WARNING，
  不阻断调度。配置为空时行为与 v0.83 完全相同（不建表、不发送、不告警）。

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
- 写入点（三条 abandoned/failed 路径都汇入 `claims._audit_failure()`）：
  `claims._finish_attempt()`（仅当 UPDATE 实际改到行，即本次调用首次把该
  attempt 置为终态时写，重复调用不重复写）；`claims.recover_orphaned_runs()`
  （启动清扫写入 `abandoned` 时逐条写）；`claims._acquire_run()`（v0.84 / VR-01：
  接管过期运行租约把旧尝试置 `abandoned` 且 UPDATE 命中行时，提交并离开锁后
  逐条写；回滚路径不写）。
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

### 6.1 外发告警（v0.84 / PLAN 17.3）

配置（均可留空/缺省；`.env.example` 有注释模板）：

| 配置项 | 默认 | 含义 |
|---|---|---|
| `SCHEDULER_ALERT_WEBHOOK` | 空 | Webhook URL；空 = 关闭告警（不建表、不发送、不告警）。仅接受 http/https 且主机有效的 URL；非法时 WARNING 一次（不含 URL 原文）并禁用 |
| `SCHEDULER_ALERT_THRESHOLD` | `3` | 连续失败阈值（最小 1；非数字/小于下限回退默认；nan/inf 回退默认） |
| `SCHEDULER_ALERT_WINDOW_SECONDS` | `3600` | 同一调度两次外发的最小间隔秒数；`0` = 不去重 |
| `SCHEDULER_ALERT_TIMEOUT` | `5.0` | 单次 POST 超时秒数（最小 0.5） |
| `SCHEDULER_ALERT_HEADERS` | 空 | 可选附加请求头 JSON 对象（如 `{"Authorization": "Bearer xxx"}`）；非 JSON 对象、键名含非 `[A-Za-z0-9-]`、值非字符串或含 CR/LF 时整体忽略并 WARNING 一次（不含原值） |

- **触发口径**：与 §4 的连续失败口径一致（`store.admin_list_schedules` 同规则：
  `result=triggered` 且 `outcome` 非空的尝试按 `created_at DESC, attempt_id DESC`
  遍历，`failed`/`abandoned` 计数 +1，`completed`/`cancelled` 截断）。失败事件发生
  时同步做一次短 DB 读固化快照；`streak >= THRESHOLD` 才派发。阈值以下不发送，
  不写状态行（捕获时会确保表存在）。
- **请求体**（POST，`Content-Type: application/json`，13 个键）：
  `event`（固定 `scheduler_failure`）、`schedule_id`、`definition_name`、`creator`、
  `owner_id`、`outcome`（`failed`/`abandoned`）、`reason_code`、`run_id`、
  `consecutive_failures`、`threshold`、`window_seconds`、`ts`、`text`。
  **不含 `reason` 原文**：异常文本可能带 token/URL/用户输入，`reason_code` 只取
  4 个枚举值——`abandoned`（outcome 为 abandoned）、`exception`（reason 以
  `执行异常（` 开头）、`instance_status`（reason 以 `执行失败（实例状态：` 开头）、
  `other`。
- **去重与租约**：状态表 `workflow_scheduler_alerts`（state 库，7 列：`schedule_id`
  主键、`last_alert_at`、`last_streak`、`last_outcome`、`last_run_id`、`claim_token`、
  `claim_until`）。发送前用条件 upsert 原子占位（`claim_until = now + TIMEOUT + 5s`）；
  发送成功后 CAS 写 `last_alert_at`；失败则 CAS 释放占位（不碰 `last_alert_at`），
  下一次失败可立即重试。`last_alert_at` 距现在不足窗口秒数时不再发送；`window_seconds=0`
  时不去重。崩溃遗留的占位在 `claim_until` 过期后可被重占。窗口内去重是
  **best-effort / at-least-once**：进程暂停、网络超时或跨节点时钟偏差下可能重复
  发送一次，多节点部署须 NTP 同步时钟。
- **HTTP 语义**：不跟随 3xx 重定向（3xx 按失败处理）；`200 <= 状态码 < 300` 为成功，
  其余（含 300、4xx、5xx）、连接失败、超时均为失败。失败只 WARNING（含
  `schedule_id` 与状态码/异常类型名，不含 URL、头值、响应体），不影响调度执行。
- **线程模型**：`claims._audit_failure()` 调 `scheduler_alerts.notify_failure()`——
  调用方线程只做配置检查与快照读，HTTP 在后台 daemon 线程中执行（进程内最多 4 个
  在途，超出则跳过本次派发并 WARNING）；线程创建失败只 WARNING、不影响审计与调度。
- **表登记**：`db.PG_TABLES`（共 22 张）与 `db.PG_DDL` 含该表；`tools/migrate_db.py`
  的 `STATE_TABLES` 与 `OPTIONAL_TABLES` 含该表（旧 SQLite 源缺该表不阻断迁移）。

告警排障：

| 现象 | 检查 |
|---|---|
| 完全不发 | `SCHEDULER_ALERT_WEBHOOK` 是否非空；日志是否出现「调度告警 webhook url 非法」；`consecutive_failures` 是否达到 `SCHEDULER_ALERT_THRESHOLD` |
| 第一次发之后不再发 | 是否还在 `SCHEDULER_ALERT_WINDOW_SECONDS` 窗口内（改 `0` 关闭去重）；查 `workflow_scheduler_alerts` 的 `last_alert_at` 与 `claim_until` |
| 日志有「调度告警发送失败（<id>，status=NNN）」 | 对端返回非 2xx（3xx 不跟随）；核对 webhook 地址与鉴权头（`SCHEDULER_ALERT_HEADERS`） |
| 日志有「调度告警发送失败（<id>，URLError/TimeoutError）」 | 网络不可达或超过 `SCHEDULER_ALERT_TIMEOUT`；占位已释放，下一次失败会重试 |
| 日志有「调度告警并发已满」 | 在途发送已达 4 个；确认 webhook 响应是否过慢 |
| 想确认哪些调度告过警 | 查 state 库 `workflow_scheduler_alerts`：`last_alert_at` / `last_streak` / `last_outcome` / `last_run_id` |

## 7. 巡检节奏

- **每日**：grep 一次 `自动触发执行失败|触发跳过|触发拒绝|运行租约已被接管`；
  对 `outcome=failed` 的 `run_id` 查实例终态。
- **每周**：按调度抽一条 `list_trigger_attempts(schedule_id=...)` 确认最近一轮
  `outcome=completed`、耗时无异常增长；核对 `workflow_trigger_attempts` 行数是否
  接近 10 万上限（接近时先导出留存再清理）。
- **变更后**：改动流程定义或调度参数后，手工触发一次并确认新尝试 `outcome` 为
  `completed`；重启后确认启动日志无 `recover_orphaned_runs` 清扫异常。
- **告警**：v0.84 起配置 `SCHEDULER_ALERT_WEBHOOK` 后，连续失败达阈值会自动外发
  （见 §6.1）；未配置时仍需人工巡检——在控制台「调度」页签看「连续失败」与
  「最近尝试」，点「尝试明细」看 `run_id` / 原因；也可在「审计日志」页签按动作
  「调度执行失败」筛选。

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
- [ ] 如需外发告警：已配置 `SCHEDULER_ALERT_WEBHOOK`（及阈值/窗口/超时/附加头），
      人为制造连续失败达阈值后 webhook 收到 1 条 JSON（含 `schedule_id`、
      `definition_name`、`consecutive_failures`、`run_id`、`reason_code`，不含异常
      原文），窗口内再次失败不重复发送；webhook 不可达时调度执行与审计不受影响。
