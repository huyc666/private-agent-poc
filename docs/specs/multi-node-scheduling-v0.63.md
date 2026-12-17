# 多节点调度与滚动升级安全（v0.63）

日期：2026-12-13　来源：`docs/PLAN.md` P9 9.2（P0）
状态：**已实现；自动化验证与 M11/M12 两节点手工演练均通过**

流程档位：Full（跨进程并发、租约接管、启动恢复、SQLite/PostgreSQL 双后端）。
裁剪：不引入新依赖；不改变单机默认部署；不提供自动重放；不实现跨版本混跑。
依赖：`STATE_BACKEND=postgres`、`CHECKPOINTER=postgres` 为多节点前提（见
`docs/CONCURRENCY.md:107`、`docs/DEPLOYMENT.md:245`）。

## 1. 背景与目标

9.2 要解决的不是“请求能不能打到两台机器”，而是**两台机器同时运行后台任务时，
一台机器的启动/关机/崩溃不能破坏另一台机器正在执行的工作**。

当前实现仍是单进程前提：

| 位置 | 现状 | 多节点后果 |
|---|---|---|
| `server/schedulers.py:800` `sweep_stale_running` | 每次启动无条件清空所有 `workflow_schedules.running_*`，并把所有未终结的 `triggered` 尝试标 `abandoned` | 节点 B 启动会释放节点 A 正在执行的租约，随后 A 的结果被误判/覆盖 |
| `server/schedulers.py:630` `_acquire_run` | 运行租约只有 `running_since` + `running_trigger_id`，无所有者、无心跳、无到期接管 | 无法区分“活着的长任务”和“死进程遗留”；只能靠启动清扫，天然跨节点误伤 |
| `server/schedulers.py:873` `start_loop` | 只按 `WEB_CONCURRENCY` 拒绝多 worker，每个节点都启动定时循环 | 两台机器会同时扫描到点调度；虽然唯一触发键能防重复留痕，但没有明确的单领导者语义 |
| `server/main.py:68` | 每个节点启动都调用全局 `approval.cleanup_stale` / `reset_stale_resuming` | 节点 B 可能把节点 A 正在 resume 的审批改判失败 |
| `server/approval.py:369` `reset_stale_resuming` | 只按 `resumed_at + grace` 全局重置 `resuming` | 长任务超过 grace 会被另一节点误杀；进程崩溃与慢执行无法区分 |
| `server/approval.py:46` `WORKER_ID` | `hostname:pid`，无心跳、无实例登记 | 只能标识“谁写过”，不能判断该进程是否仍存活 |

目标：

- 每台服务进程有稳定、可判活的实例身份；
- 所有“清理遗留状态”的动作只处理**自己或已死亡实例**拥有的记录；
- 未过期租约绝不被接管；过期租约可以被原子接管；
- 同一触发键最多执行一次，接管后的旧任务不得继续写结果；
- 调度定时循环通过数据库租约选出单领导者；
- 审批 worker 的 resume 也采用所有权 + 心跳，不按全局时间误杀；
- 两节点共享 PostgreSQL 时，重启任一节点不影响另一节点在途任务；
- 单机 SQLite、开放模式与现有 API 行为保持兼容。

## 2. 范围与边界

### 2.1 做

- 新增实例登记与心跳：`cluster_instances`；
- 新增通用集群租约：`cluster_leases`，用于调度领导者；
- 调度运行租约增加所有者与心跳，启动/周期恢复改为 owner-aware；
- 调度定时循环改为“每节点可启动，数据库选主，仅领导者 claim 定时任务”；
- 工作流实例与触发尝试记录 owner，恢复时按 owner 精确处理；
- 审批 resume 增加 owner 心跳，`reset_stale_resuming` 改为 owner-aware；
- 两节点 PostgreSQL 验收、崩溃恢复演练、滚动升级演练；
- 更新 `docs/CONCURRENCY.md`、`docs/DEPLOYMENT.md`、`docs/HANDOFF.md`。

### 2.2 不做

- 不支持 SQLite 跨机多节点；SQLite 仍只保证同机多进程；
- 不实现跨版本混跑。滚动升级只支持 **v0.63+ 且使用同一集群协议**的节点之间；
  协议兼容的 v0.63.x/v0.64+ 可逐台滚动，协议不兼容时仍需维护窗口；
  从 v0.62 及更早版本升级必须先停旧节点或安排维护窗口（旧代码的全局启动
  清扫无法被新节点约束）；
- 不自动重放结果未知的任务；`abandoned` 仍是人工审计终态；
- 不改变审批 120s 执行上限，不改变“失败不自动重试”的产品语义；
- 不新增前端页面；运维观测以日志和数据库为准，必要时由部署文档给出查询 SQL；
- 不为调度单独引入消息队列、Redis、etcd 或新 Python 依赖。

### 2.3 前提与约束

- 多节点必须设置 `STATE_BACKEND=postgres`、`USAGE_BACKEND=postgres`、
  `CHECKPOINTER=postgres`；SQLite 下只允许单节点。
- 单节点仍要求 `WEB_CONCURRENCY=1`；多 worker 继续 fail-closed 拒绝启动
  调度循环。多节点通过“多个单 worker 进程 + 共享 PG”实现，不靠 uvicorn
  workers。
- 租约时间以数据库时间为准：PostgreSQL 使用
  `EXTRACT(EPOCH FROM clock_timestamp())`，SQLite 使用本机时间。部署机仍需
  NTP，允许偏差目标 ≤5s。
- 所有接管和恢复必须使用单条条件更新或显式事务，不允许先查后写。
- 审计/日志失败不得阻塞恢复主链路，但必须记录 `WARNING`。
- “同一集群协议”指：实例/领导者租约表结构、owner/heartbeat 字段语义、
  死实例判定与恢复规则、审批 resume 心跳语义均不变；任一变化都必须单独
  设计迁移与停窗方案，不能直接滚动。

## 3. 关键设计决策

| # | 决策点 | 方案 | 理由 |
|---|---|---|---|
| D1 | 实例身份 | `INSTANCE_ID = f"{hostname}:{pid}:{uuid4().hex[:8]}"`，进程启动生成，重启即新身份 | 仅 `hostname:pid` 会在 PID 复用后混淆新旧进程；UUID 保证代际隔离 |
| D2 | 判活方式 | `cluster_instances` 登记 + 每 10s 心跳；45s 无心跳视为死亡 | 比 wall-clock 猜测可靠；数据库是唯一共享事实源 |
| D3 | 调度领导者 | `cluster_leases(lease_name='scheduler')` 原子抢租约，每 20s 续约，失租即停止 claim | 定时器只应有一个扫描者；事件上传仍可由任意节点 claim |
| D4 | 运行租约 | `workflow_schedules` 增加 `running_owner`、`running_heartbeat`，按定义级互斥 | 复用现有 definition 级互斥，不引入新锁表 |
| D5 | 死亡恢复 | 只有 owner 属于已停止/心跳过期实例时才清理；旧版空 owner 保留长宽限 | 避免新节点启动误杀活节点 |
| D6 | 旧任务防写 | 执行期间心跳续租；续租失败立即中止本轮并按 run_id 标记失败 | 接管后旧任务不能继续产生结果 |
| D7 | 审批恢复 | `worker_id` 改为 `INSTANCE_ID`，增加 `resume_heartbeat`；只在 owner 死亡/心跳过期时重置 | 长 resume 不再因 `resumed_at` 过旧被误杀 |
| D8 | 审批执行者 | 每节点都可扫描，`claim_for_resume` 原子认领保证单次执行 | 无需审批领导者，单条审批天然可分摊 |
| D9 | 兼容升级 | 旧行 owner 为空时按 `running_since/created_at/resumed_at + grace` 兜底 | 支持从 v0.62 数据升级；但运行期混跑不保证 |
| D10 | 观测 | 结构化日志记录实例注册、选主、失租、接管、恢复数量 | 不新增管理页面，降低本轮面 |

## 4. 技术方案

### 4.1 实例登记与心跳

新增 `server/instance.py`：

```python
INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

def register() -> None: ...
def heartbeat() -> bool: ...
def live_ids(now: float | None = None) -> set[str]: ...
def stop() -> None: ...
```

表结构（SQLite / PostgreSQL 同名）：

```sql
CREATE TABLE IF NOT EXISTS cluster_instances (
    instance_id  TEXT PRIMARY KEY,
    hostname     TEXT NOT NULL DEFAULT '',
    pid          INTEGER NOT NULL DEFAULT 0,
    started_at   DOUBLE PRECISION NOT NULL,
    heartbeat_at DOUBLE PRECISION NOT NULL,
    stopped_at   DOUBLE PRECISION,
    version      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cluster_instances_heartbeat
    ON cluster_instances(heartbeat_at);
```

- `register` 为幂等 upsert；`heartbeat` 只更新自己的行；
- 心跳线程/异步任务每 `INSTANCE_HEARTBEAT_INTERVAL=10.0` 秒执行一次；
- `INSTANCE_TTL=45.0` 秒；`heartbeat_at < now - TTL` 且
  `stopped_at IS NULL` 视为死亡；
- PostgreSQL 的 `now`、TTL 比较与心跳写入使用
  `EXTRACT(EPOCH FROM clock_timestamp())`，不信任应用机时间；SQLite 使用
  本机 `time.time()`；实现上以 `db.now_sql()`/参数化辅助保持两套等价；
- 正常关机先 `stop()` 写 `stopped_at`，再退出；
- `register()` 失败时后台调度/审批 worker 不启动（fail-closed），API 仅返回
  数据库不可用；不得在未登记状态下执行可被其他节点接管的租约工作；
- 若心跳连续失败，进程记录 `ERROR` 并停止调度领导者 claim；不直接杀死所有
  请求，但运行中的任务在下一次租约续约失败时自行中止。

### 4.2 调度领导者

通用租约表：

```sql
CREATE TABLE IF NOT EXISTS cluster_leases (
    lease_name   TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    acquired_at  DOUBLE PRECISION NOT NULL,
    heartbeat_at DOUBLE PRECISION NOT NULL,
    expires_at   DOUBLE PRECISION NOT NULL
);
```

新增 `server/instance.py` 或 `server/cluster.py` 中的：

```python
def acquire_lease(name: str, owner: str, ttl: float) -> bool: ...
def renew_lease(name: str, owner: str, ttl: float) -> bool: ...
def release_lease(name: str, owner: str) -> None: ...
```

PostgreSQL 用单条 upsert 实现原子抢占：

```sql
INSERT INTO cluster_leases(lease_name, owner_id, acquired_at, heartbeat_at, expires_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT (lease_name) DO UPDATE SET
    owner_id = EXCLUDED.owner_id,
    acquired_at = EXCLUDED.acquired_at,
    heartbeat_at = EXCLUDED.heartbeat_at,
    expires_at = EXCLUDED.expires_at
WHERE cluster_leases.expires_at < EXCLUDED.heartbeat_at
   OR cluster_leases.owner_id = EXCLUDED.owner_id
```

SQLite 使用等价 `ON CONFLICT ... DO UPDATE ... WHERE`（当前 SQLite 版本支持）。
影响行数为 1 且回读 owner 为自己才算成功。

- 每个 `SCHEDULER_ENABLED=true` 的节点都启动一个
  `scheduler_coordinator_loop`：每 10s 尝试抢租约；只有持租约的领导者才执行
  `process_due` 定时扫描，非领导者保持待命并持续重试，不能只启动时抢一次；
- `SCHEDULER_LEADER_TTL=60.0`，每 `20.0s` 续约；
- 续约由独立的异步任务执行，不能依赖 `process_due` 循环空闲；每次 claim
  前检查本地 `leader_alive`，失租后不再开启新的 claim 事务；
- 续约失败立即停止 `process_due` claim，并在日志中写 `scheduler leader lost`，
  随后回到待命重试状态；
- 已派发的任务不因失主而取消：它们由自己的运行租约保护，失主后会在下次
  run heartbeat 失败时中止；
- 非领导者也保留上传事件入口；`on_file_uploaded` 的唯一触发键保证跨节点幂等；
- 正常关机释放领导者租约，下一节点在一个重试周期内接任；异常崩溃则由
  租约 TTL 兜底，其他节点在 TTL 到期后接任。

可选配置：`SCHEDULER_ENABLED=false` 允许纯 API 节点不参与选主。默认 `true`。

### 4.3 调度运行租约

`workflow_schedules` 增加：

```sql
ALTER TABLE workflow_schedules ADD COLUMN running_owner TEXT NOT NULL DEFAULT '';
ALTER TABLE workflow_schedules ADD COLUMN running_heartbeat DOUBLE PRECISION;
```

`workflow_trigger_attempts` 增加：

```sql
ALTER TABLE workflow_trigger_attempts ADD COLUMN owner_id TEXT NOT NULL DEFAULT '';
```

`workflow_instances` 增加：

```sql
ALTER TABLE workflow_instances ADD COLUMN owner_id TEXT NOT NULL DEFAULT '';
```

调度执行路径把 `INSTANCE_ID` 写入上述三类记录。`workflow_instances` 的
`owner_id` 对所有编排实例生效：`create_instance_row` 默认写当前
`INSTANCE_ID`，不仅限于定时触发；这样进程重启后，交互式工作流也不会留下
永远 `running` 的僵尸行。旧版空 owner 的行按启动时间宽限兜底。
`_acquire_run` 的判定改为：

1. 同一 `definition_name` 下，任何
   `running_trigger_id != ''` 且 `running_owner != ''` 且
   `running_heartbeat >= now - RUN_LEASE_TTL` 的行 = 活跃租约，拒绝；
2. 旧版空 owner 行按 `running_since >= now - STALE_RUNNING_GRACE` 视为活跃；
3. 已过期行在同一事务内先清理（owner/trigger/heartbeat 置空），再允许新租约；
4. 当前调度行以 CAS `WHERE running_trigger_id = ''` 写入
   `running_since/running_trigger_id/running_owner/running_heartbeat`；
5. PostgreSQL 继续使用 `pg_advisory_xact_lock(hashtext(definition_name))`；
   SQLite 使用 `BEGIN IMMEDIATE` + 进程锁。

新增运行期心跳：

- `RUN_HEARTBEAT_INTERVAL=15.0`，`RUN_LEASE_TTL=90.0`；
- `execute_job` 持有 `RunLease(schedule_id, trigger_id, owner_id)`；
- 续约 SQL：

```sql
UPDATE workflow_schedules
   SET running_heartbeat = ?
 WHERE schedule_id = ?
   AND running_trigger_id = ?
   AND running_owner = ?
```

- 行数为 0 即租约丢失；立即调用
  `orch.abort_instance_for_run(run_id, "运行租约被接管")`，尝试记 `abandoned`，
  然后停止本轮执行；
- `_release_run` 同样增加 `running_owner = ?` 条件，避免旧任务清掉新租约。

旧 owner 的结果写入必须有第二道栅栏，不能只依赖进程自己停止：

- 接管方在清理过期 schedule 租约的同一事务内，把旧
  `(schedule_id, running_trigger_id)` 对应的 `workflow_instances`
  `status='running'` 行标为 `failed`，错误 `运行租约被接管`；
- `orch.finish_instance_row` 与步骤进度写入增加
  `WHERE instance_id=? AND status='running' AND owner_id=?`，旧 owner 在接管后
  无法覆盖 failed 终态或继续写 `steps_json`；
- 若旧进程在接管前已写完终态，则以先写入者为准，接管方不得覆盖已有终态。

`RUN_LEASE_TTL > RUN_HEARTBEAT_INTERVAL * 3`，至少容忍两次心跳丢失。

### 4.4 启动与周期恢复

删除“启动即无条件清空”的语义，替换为：

```python
def recover_orphaned_runs(now=None) -> dict:
    """只处理 owner 已死亡/心跳过期的任务，返回各表处理数量。"""
```

启动顺序（`server/main.py` lifespan）：

1. `instance.register()`；
2. 启动实例心跳；
3. `recover_orphaned_runs()`；
4. 启动调度领导者协调循环；
5. 启动审批 worker 与审批扫描；
6. 正常关机：先停止派发并取消/等待本实例在途任务，再清理本实例拥有的
   运行租约/审批态，释放领导者租约，`instance.stop()`；不得先清租约再取消
   任务。

恢复规则：

- `live = instance.live_ids(now)`；`dead = 已登记但已停止或心跳过期`，
  且始终排除 `INSTANCE_ID` 自身；
- `workflow_instances`：只把 `status='running' AND owner_id IN dead` 的实例标
  `failed`，错误 `实例已失联`；
- `workflow_schedules`：只清理 `running_owner IN dead` 或
  `running_owner='' AND running_since <= now - STALE_RUNNING_GRACE` 的租约；
- `workflow_trigger_attempts`：只把 `result='triggered' AND outcome='' AND
  owner_id IN dead` 标 `abandoned`；旧版空 owner 仅在
  `created_at <= now - STALE_RUNNING_GRACE` 且没有活租约匹配该 trigger 时处理；
- 清理顺序固定为：先标记实例 failed，再清理 schedule 租约，最后终结 attempts；
  任一步失败只记日志并继续下一步，下一轮可重试；
- 周期恢复由调度领导者每 `RECOVERY_INTERVAL=30.0s` 执行一次；启动恢复每个
  节点都执行，但由于条件只命中 dead owner，是幂等的；
- 不删除 `cluster_instances` 历史行；由领导者按 7 天窗口低频清理。

### 4.5 触发执行至多一次边界

- `uq_wf_attempt_key(schedule_id, trigger_id)` 继续作为唯一执行闸门；
- claim 尝试在插入 `triggered` 后、拿到运行租约前崩溃：该 trigger 不会再次
  执行，只会被标 `abandoned`。这是有意的 at-most-once 语义，不自动重放；
- 两个节点同时看到到点调度：领导者租约保证只有一个节点执行 `process_due`；
  即便领导者在 claim 后失联，唯一键仍阻止第二条同 trigger 尝试；
- 运行租约接管只影响**下一条 trigger**；旧 trigger 已留痕，不会二次执行。

### 4.6 审批 worker 所有权

`approvals` 增加：

```sql
ALTER TABLE approvals ADD COLUMN resume_heartbeat DOUBLE PRECISION;
```

- `claim_for_resume(aid)` 写入 `worker_id = INSTANCE_ID`、
  `resumed_at = now`、`resume_heartbeat = now`；
- `resume_once` 持有 `ResumeLease(aid, INSTANCE_ID)`，每 `30s` 续约：

```sql
UPDATE approvals
   SET resume_heartbeat = ?
 WHERE aid = ?
   AND status = 'approved'
   AND resume_state = 'resuming'
   AND worker_id = ?
```

- 续约失败视为所有权丢失，停止本轮并标记失败；不得再写会话；
- 写回结果/说明前必须检查 `ResumeLease.lost`，并以
  `mark_resume_done/mark_resume_failed` 的条件更新结果为准；条件更新返回 0
  时不得 `append_fenced`；
- 结果消息落库与 `resume_state` 终态更新必须在同一事务内完成，或先用条件
  更新占用终态再写消息；禁止“先 append、后无条件 mark_done”的窗口；
- `mark_resume_done` / `mark_resume_failed` 增加
  `AND worker_id=? AND resume_state='resuming'`，防止旧 owner 覆盖已被接管/判死
  的审批终态；
- `reset_stale_resuming(grace, now=None)` 只处理：
  - `worker_id IN dead`，或
  - `resume_heartbeat IS NOT NULL` 且
    `resume_heartbeat <= now - APPROVAL_RESUME_LEASE_TTL`，或
  - `worker_id = ''` 且 `resumed_at <= now - grace`，或
  - `resume_heartbeat` 为空且 `resumed_at <= now - grace` 的旧版行；
- 活跃 owner 的 `resuming` 行即使 `resumed_at` 很旧也不重置；
- 启动时先登记实例并计算 dead 集合，再调用 owner-aware
  `reset_stale_resuming`；审批扫描循环使用同一口径；
- 正常关机取消在途 resume 时尽力写 `mark_resume_failed(aid, "停机取消")`；
  若数据库不可写，留给 owner 过期后的恢复流程处理。

### 4.7 配置与常量

保持模块常量风格，新增：

| 常量 | 默认值 | 含义 |
|---|---:|---|
| `INSTANCE_HEARTBEAT_INTERVAL` | 10s | 实例心跳周期 |
| `INSTANCE_TTL` | 45s | 实例判死阈值 |
| `SCHEDULER_LEADER_TTL` | 60s | 调度领导者租约 TTL |
| `SCHEDULER_LEADER_RENEW` | 20s | 领导者续约周期 |
| `RUN_HEARTBEAT_INTERVAL` | 15s | 运行租约心跳 |
| `RUN_LEASE_TTL` | 90s | 运行租约有效期 |
| `RECOVERY_INTERVAL` | 30s | 周期恢复扫描 |
| `APPROVAL_RESUME_HEARTBEAT` | 30s | 审批 resume 心跳 |
| `APPROVAL_RESUME_LEASE_TTL` | 120s | 审批 resume 心跳失效阈值 |

`SCHEDULER_ENABLED` 作为可选环境变量，默认 `true`。

## 5. 验收标准

| AC | Given / When / Then | 层级 |
|---|---|---|
| M1 | 两节点共享 PG，节点 A/B 均登记；B 启动恢复时 A 心跳新鲜 → A 的 running 实例、schedule 租约、triggered 尝试、resuming 审批均不被修改 | 集成/真实 PG |
| M2 | A 心跳超过 TTL 或 `stopped_at` 已写 → B 只清理 A 拥有的记录，不碰其他活节点与自己；重复执行恢复幂等 | 单元/集成 |
| M3 | 同一定义存在未过期运行租约 → 新触发 `skipped`；租约过期 → 新节点可在一个事务内接管，旧 owner 心跳续租失败并中止；旧 owner 无法再覆盖实例终态/步骤 | 单元/并发 |
| M4 | 两节点同时运行调度循环 → 只有一个持有 `scheduler` 租约并 claim 定时任务；领导者失联 TTL 后另一节点接任；事件上传仍可在非领导者节点幂等 claim | 集成 |
| M5 | 同一 `(schedule_id, trigger_id)` 在两节点重复派发 → 只产生一条 attempt、最多一次执行；接管不会重放旧 trigger | 单元/真实 PG |
| M6 | 节点 A 在途长任务运行中，节点 B 重启/执行恢复 → A 任务继续完成，结果与 attempt 终态正常；A 不因 B 启动被标 abandoned | 集成/真实 PG |
| M7 | 节点 A 崩溃（不写 stopped_at）→ TTL 内 B 不接管；TTL 后 B 接管租约并将 A 的实例/尝试按终态标记；A 若恢复心跳失败不得继续写结果，条件更新阻止其覆盖 failed | 集成/故障注入 |
| M8 | 审批行被 A 认领且心跳持续 → B 的启动/周期 `reset_stale_resuming` 不重置；A 心跳停止超过 `APPROVAL_RESUME_LEASE_TTL` → B 可重置为 failed；A 的迟到写回被条件更新拒绝 | 单元/集成 |
| M9 | 正常关机：释放领导者租约、清理本实例租约、写 `stopped_at`；在途调度任务取消并回写 cancelled，审批 resume 尽力写停机取消 | 单元/集成 |
| M10 | v0.62 旧库升级：新增列/表幂等；旧空 owner 行在宽限期内不被误清，超过宽限后可恢复；SQLite 单节点回归通过 | 迁移/回归 |
| M11 | 滚动升级演练（v0.63+ 同协议版本）：逐台停启，任意时刻另一台在途任务不受影响；记录命令、日志与结果 | 手工演练 |
| M12 | 崩溃恢复演练：kill -9 调度/审批节点，记录 TTL 内不接管、TTL 后接管、尝试与实例终态 | 手工演练 |
| M13 | `WEB_CONCURRENCY>1` 仍拒绝调度循环；`STATE_BACKEND=sqlite` 单机行为与升级前一致 | 回归 |

### AC 明细

**M1/M2（核心安全边界）**：Given 两实例已登记；When B 启动执行
`recover_orphaned_runs`；Then A 的所有在途记录保持不变。只有 A 的
`heartbeat_at` 过期或 `stopped_at` 非空时，B 才可清理；清理必须带 owner
条件，不得使用 `WHERE running_since IS NOT NULL` 这类全表条件。

**M3（租约接管）**：Given A 持有未过期租约；When B 尝试同 definition 触发；
Then B 拒绝且不清理 A。Given A 租约过期；When B 接管；Then B 在同一事务内
清除过期行并写入自己的 owner/trigger；A 的续约 CAS 返回 0，A 中止并只按
自己的 `run_id` 标记失败。

**M4（领导者）**：Given 两节点同时抢 `scheduler` 租约；Then 单条 upsert 只有
一个 owner 成功；另一个节点不执行 `process_due`。领导者进程崩溃后，在
`SCHEDULER_LEADER_TTL` 内无人接任，超过 TTL 后另一节点接任。

**M6（重启不误伤）**：Given A 在途任务心跳正常；When B 重启并完成
`instance.register`、`recover_orphaned_runs`、`start_loop`；Then A 的
`running_trigger_id`、`running_owner`、实例状态、attempt 终态均不变，A 最终
正常写 completed。

**M8（审批）**：Given A 认领审批并持续心跳；When B 启动或周期扫描；Then
`resuming` 保持。A 停止心跳超过 `APPROVAL_RESUME_LEASE_TTL` 后，B 才能把
该行转 failed，并写审计/日志。

**M11（滚动升级）**：演练至少两台单 worker 节点共享同一 PostgreSQL。逐台
停止、升级、启动；每次只动一台；另一台的调度任务、普通 chat、审批 resume
均不得中断。升级前记录 `cluster_instances`/`cluster_leases`/运行租约快照。

## 6. 测试计划

红测试先写，再实现：

- 新增 `tests/test_multi_node_runtime.py`：
  - 实例登记/心跳/判死；
  - 登记失败时后台循环 fail-closed；
  - 领导者抢占、续约、失租、TTL 接任；
  - 恢复 dead owner 的条件更新与幂等；
  - 空 owner 长宽限兼容。
- 更新 `tests/test_workflow_schedules.py`：
  - `test_ac14_startup_sweep_clears_leases_and_pending_attempts` 改为
    “只清理 dead owner，不碰活 owner”；
  - `test_ac15_active_long_task_not_taken_over` 改为“未过期不接管、过期可
    接管、旧 owner 续约失败”；
  - 新增两节点同 trigger 唯一执行、领导者失联、旧任务接管后不写结果，
    且 `finish_instance_row`/步骤写入不能覆盖接管方的 failed 终态。
- 更新 `tests/test_approval_worker.py`：
  - resume 心跳保活；
  - `resumed_at` 很旧但心跳新鲜不重置；
  - owner 死亡/心跳过期才重置；
  - 审批被判 failed 后旧 owner 的 `mark_resume_done/failed` 与消息写回均失败；
  - 结果消息与审批终态不会出现“消息已写、终态仍 resuming”或反之的裂缝；
  - 正常关机取消在途 resume 的回写。
- 更新 `tests/test_state_db_postgres.py`（`RUN_PG_TESTS=1`）：
  - 两连接/两进程共享实例登记、领导者租约、运行租约；
  - 真实 PG 上并发接管只有一个成功；
  - 重启一个连接不改变另一个活 owner 的记录；
  - 表清单为 19 张；`TRANSIENT_TABLES` 不参与数据复制。
- 回归：`tests/test_sessions.py`、`tests/test_monitoring.py`（若涉及调度状态）、
  全量 `python -m pytest -q`。

所有涉及租约时间的测试使用注入 `now` 参数，不依赖 `sleep` 等真实 TTL；
真实 PG 测试必须使用独立 schema/database 并清理。

## 7. 迁移与部署文档

- SQLite/PostgreSQL 均执行幂等 `ALTER TABLE ... ADD COLUMN` 和建表；
  PG `PG_DDL` 与 SQLite `_ensure_schema` 同步更新；
- `server/db.py:32 PG_TABLES` 纳入 `cluster_instances`、`cluster_leases`，
  逻辑表数由 17 变为 19；`tests/test_state_db_postgres.py` 的表清单断言同步；
- `tools/migrate_db.py` 将两张运行时表列为 `TRANSIENT_TABLES`：
  目标 schema 必须存在，但 SQLite→PostgreSQL 数据迁移不复制实例/租约行，
  避免把旧节点的活跃租约带入新库；迁移后从空闲状态启动；
- 旧 `workflow_schedules` 的空 `running_owner` 视为 legacy，不立即清理；
- 旧 `workflow_trigger_attempts` 的空 `owner_id` 视为 legacy，仅在长宽限后
  且无活租约时标 abandoned；
- 旧 `approvals.worker_id`（`hostname:pid`）不匹配任何新实例时，按
  `resumed_at + grace` 兜底；
- `docs/DEPLOYMENT.md` 增加多节点部署清单：
  - 共享 PG、PG checkpointer、每节点 `WEB_CONCURRENCY=1`；
  - 逐台滚动升级步骤与禁止事项；
  - kill -9 恢复演练命令与预期日志；
- `docs/CONCURRENCY.md` 更新：4.2 的“单进程无运行期接管”边界被 9.2
  取代，说明 owner-aware 接管与领导者租约；
- `docs/HANDOFF.md` 在实现完成后记录版本、测试与演练结果。

## 8. 已知边界与风险

- **跨版本混跑不支持**：v0.62 的启动清扫会全局清租约；升级必须先停旧节点。
  这是本轮明确的部署约束，不在代码中尝试兼容旧行为。
- **时钟偏差**：PG 模式使用数据库时间；SQLite 单机使用本机时间。部署仍需
  NTP，偏差过大可能导致租约提前/延迟接管。
- **at-most-once**：进程在 claim 后、执行前崩溃，trigger 会 abandoned，
  不自动重放；这是为满足“同一触发不执行两次”的有意取舍。
- **长任务仍受审批 120s 上限**：心跳只防止其他节点误杀，不延长业务超时。
- **恢复不是事务级全有或全无**：实例、租约、attempt 分步更新；任一步失败
  可在下一轮重试，必须保持条件更新幂等。
- **调度领导者单点**：领导者失联到 TTL 到期之间，定时触发会延迟；这是
  可用性换一致性的选择。上传事件不受影响。
- **FencedCheckpointer 多节点 TOCTOU 窗口**：tombstone 校验
  （`sessions.tombstoned`）与随后写入之间只有进程内同步 SQLite 单键
  SELECT，无 await，因此**只在单进程事件循环内原子**。多节点共享
  Postgres 时，另一节点可能在「校验通过 → 写入提交」之间执行 purge，
  产生一个窗口（v0.71 记录）。残余影响可接受：purge 语义是删除终局、
  tombstone 永不复用，该写入成为不可达孤儿数据；且 purge 后下一拍
  心跳失败即中止，不会形成持续写入。确定性单进程测试覆盖该栅栏，
  跨节点窗口不追求强一致（详见 `security-hardening-v0.17.38.md` §3.7）。
  **显式接受项（v0.76 / PLAN 10.6）**：该 TOCTOU 窗口为本项目主动接受的
  已知取舍，不通过加锁、分布式栅栏或跨库事务消除。接受理由是收益与
  成本不对称——窗口内最多产生一条不可达孤儿 checkpoint，purge 终局
  语义保证其永不复活、永不被读取，而强一致方案需在每次写入前引入
  跨节点协调（行锁或两阶段提交），代价是给所有正常会话写入增加
  一次网络往返。触发条件（写入与 purge 在同一亚毫秒区间交错）与
  影响范围（仅孤儿数据、无数据泄漏、无越权访问）均记录在此；
  若后续出现因该窗口导致的审计或合规问题，再重新评估。

## 9. 实施顺序

1. 写红测试：实例/领导者/owner-aware 恢复/审批心跳/两节点 PG；
2. 增 `server/instance.py` 与 schema/迁移；
3. 调度运行租约 owner + 心跳 + 接管；
4. 启动/周期恢复与领导者循环；
5. 审批 resume 心跳与 owner-aware 重置；
6. 单机与真实 PG 定向回归；
7. 两节点手工演练与滚动升级记录；
8. 全量回归，更新 `docs/CONCURRENCY.md`、`docs/DEPLOYMENT.md`、
   `docs/HANDOFF.md`。

## 10. 实施与验证记录

实现（2026-12-13）：

- 新增 `server/instance.py`：实例登记/心跳/判死、集群租约、数据库时钟、
  过期实例清理；启动登记失败时调度与审批后台执行器 fail-closed；
- `server/schedulers.py`：运行租约 owner + 心跳、过期接管、dead-owner
  恢复、调度领导者循环；不再在启动时全局清租约；
- `server/orchestration.py`：`workflow_instances.owner_id`，实例终态与步骤
  写入按 owner + `status='running'` 条件更新；
- `server/approval.py` / `server/approval_worker.py`：resume 心跳、owner
  fence、终态先占后写、正常停机取消；
- `server/db.py` / `tools/migrate_db.py`：PostgreSQL DDL、19 张逻辑表、
  `cluster_instances`/`cluster_leases` 为迁移瞬态表，不复制运行数据；
- `docs/CONCURRENCY.md`、`docs/DEPLOYMENT.md` 增加多节点约束、滚动升级
  步骤与故障演练说明。

自动化验证：

- `python -m pytest tests/test_multi_node_runtime.py tests/test_workflow_schedules.py tests/test_approval_worker.py tests/test_state_db_postgres.py -q`
  → **105 passed, 7 skipped**；
- `python -m pytest tests/test_state_db_postgres.py tests/test_approval.py tests/test_approval_worker.py tests/test_workflow_instances.py -q`
  → **65 passed, 7 skipped**；
- 全量 `python -m pytest -q` → **2137 passed, 30 skipped, 4 warnings**
  （635.63s）。警告仅为 ldap3 与 LangGraph 弃用提示。

M11/M12 两节点手工演练（2026-12-13，本地 Kiri + postgres:16 + 两节点
`pap-replica:local`，共享同一 PostgreSQL）：

- 运行中重启非 leader：app2 重启时 app1 上的任务继续执行并 completed，
  同一 trigger 仅一个实例；
- 优雅停 leader：app1 停机后约 8.1 秒 app2 接任 scheduler 租约；app1
  停止期间 app2 `/api/chat` 返回 200；
- `kill -9` 存活节点：前 55 秒未接管，约 60 秒判死后恢复；旧实例标
  `failed/实例已失联`，attempt 标 `abandoned/实例失联，执行结果未知`，
  实测恢复耗时 64.341 秒，被 kill 的 trigger 未重复执行；
- 审批悬挂边界：`resuming` 心跳超过 TTL 后由周期扫描改为 `failed`，
  日志记录“1 条悬挂的后台执行标记为 failed”；
- 恢复后 app1 继续持有 scheduler 租约并成功执行后续触发。

演练细节见 `.runtime/m11/evidence.txt`（本地临时记录，不纳入仓库）。
