# Spec — 审批异步化：挂起 / 决议 / 后台恢复（v0.35.0）

状态：**已实现（v1.2，实现 + 自动测试 + 人工验收已完成）**
目标版本：v0.35.0（基线 v0.34.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：用户指示（m08826）「120 秒内在线审批时间有点短」、（m08827）「审批人一小时后或更长时间才处理的可能性更大」；用户指示（m08831）「写spec开工一期」

## 1. 背景与目标

### 1.1 现状核实（v0.34.0）

审批链路目前是**同步等待**的：`server/agent.py` 在 `astream_events` 跑出一轮 `interrupt` 后，
用 `approval.wait_decision(aid)` 阻塞轮询数据库，直到审批人点按钮、或者 120 秒超时。

| 环节 | 现状 | 问题 |
| --- | --- | --- |
| 等待窗口 | `APPROVAL_TIMEOUT = 120`（`server/approval.py:34`，模块常量，未进 config / `.env`） | 语义错位：120 秒是「等待协程存活期」，不是「审批人思考期」。审批人常在一小时后处理 → 审批必然过期，危险操作静默不执行 |
| 决议后执行 | 决议必须由**仍存活的那条 SSE 连接**携带 `Command(resume=...)` 续跑 | 审批人关掉页面 / 网络断开 / 服务重启，批准决议已落库但无人续跑 → 记 `abandoned`（`mark_abandoned`，v0.17.2 语义「批准但从未执行」） |
| 中断现场 | 存在 LangGraph checkpointer 里（`thread_id = session_id`） | `CHECKPOINTER=memory` 时进程重启即丢；`postgres` 模式可持久化 |
| 多进程 | 已有 `worker_id` / `executed_at` 列，仅用于事后归因 | 无「谁去执行」的认领机制 |

关键代码事实：

- `server/approval.py:326` `require_approval(tool, args, action, execute)` 的 `execute` 是**闭包**，
  依赖图上下文（工具实现、作用域、审批人身份等），脱离图无法重建。
  → 所以「决议后重新调工具」这条重放路线不成立，**必须走 checkpointer 的 resume**。
- `server/agent.py:805` `decision = await approval.wait_decision(aid)` 是本期唯一要拆掉的阻塞点。
- `server/main.py:37` `_approval_scan_loop()` 每 300 秒把「approved 且 `executed_at IS NULL`」标记为
  `abandoned`，宽限 = `APPROVAL_TIMEOUT + APPROVAL_SCAN_INTERVAL`。
  → 改造后这批记录正是**待执行队列**，该口径必须改。

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 审批有效期 | 120 秒 | `APPROVAL_TTL`，默认 7 天，可配置 |
| 挂起语义 | 连接不断就一直等 | **挂起即返回**：SSE 立刻结束本轮，中断现场留在 checkpointer |
| 决议后执行 | 依赖原连接 | 后台 worker 认领并 resume，与前端连接无关 |
| 执行认领 | 无 | 单条原子 UPDATE 抢占 `resume_state='resuming'` |
| 失败处理 | 无 | 置 `resume_state='failed'` + 审计，**不自动重试** |
| 会话互斥 | 无 | 会话存在未完成审批时，拒绝新消息（否则静默覆盖中断现场） |

### 1.3 非目标（明确不做）

- **不做自动重试**：resume 失败一次即终态。理由：危险操作重放的安全代价远高于人工重发一条消息；
  且失败原因（工具报错 / 状态被外部改动）通常重试也不会好。
- **不做 approved 记录重放式执行器**：见 §1.1，`execute` 闭包无法重建。
- **不做依赖调用方上下文的工具交后台**：worker 只有 `session_id` / `user_id` / `tool` / `args`，
  没有发起请求的 `Request` 对象、临时上传句柄、连接器回调通道。这类工具在后台 resume 时会自然
  失败并置 `failed`，属已知边界。
- **不改 14 处 `require_approval` 调用方**：签名与语义保持不变。
- **不做前端审批结果轮询**（二期）：一期只改侧栏那句已过期的「决议仅关闭记录，不会补执行」提示。
- **不做跨进程实时推送**：worker 轮询数据库，不引入消息队列。

## 2. 总体设计

### 2.1 流向

```
 用户发消息
    │
    ├─ routes/chat.py 拿 session_lock
    │    └─ 本会话有未完成审批? ──是──▶ 拒绝：请先处理待审批操作
    │
    └─ agent.stream_reply(...)  ──▶ astream_events
                                      │
                                      └─ interrupt(approval)
                                           │
                                           ├─ create_approval_fenced → status=pending
                                           ├─ yield approval_required
                                           └─ return            ← 挂起即返回（一期核心）

 审批人点按钮
    │
    └─ POST /api/approve → resolve() → status=approved
                                      │
                                      └─ 唤醒 worker（或等下一次轮询）

 approval_worker（每 APPROVAL_WORKER_INTERVAL 秒）
    │
    ├─ list_resumable() → 取 status=approved 且 resume_state IS NULL/pending 的记录
    ├─ claim_for_resume(aid)  ← 单条原子 UPDATE，抢不到就跳过
    ├─ stream_reply(..., resume_aid=aid)  ← 首个 payload = Command(resume={"approve": True})
    │     ├─ 图内继续执行 → 可能再 interrupt（二次审批）→ 再挂起
    │     ├─ 正常结束 → mark_executed + mark_resume_done
    │     └─ 异常     → mark_resume_failed（不重试）
    └─ 落一条会话通知（复用 notifications.create）
```

### 2.2 状态机

`status`（审批业务态）与 `resume_state`（执行态）正交：

```
status:        pending ──▶ approved
                  │  └──▶ rejected
                  ├─────▶ expired      (超过 APPROVAL_TTL)
                  └─────▶ abandoned    (保留：approved 且明确判定为无法执行)

resume_state:  (NULL) ──▶ resuming ──▶ done
                            └────────▶ failed
```

- 只有 `status='approved' AND resume_state IS NULL` 的记录可被认领。
- `resuming` 是租约态：worker 进程崩溃会留下悬挂的 `resuming`，由启动扫描按
  `APPROVAL_RESUME_TIMEOUT * 2` 宽限改判 `failed`（不重试，只收尾）。
- `done` 时同时写 `executed_at`，与既有 `mark_executed` 语义保持一致。

### 2.3 模块与函数签名

**`server/config.py`**（新增，置于 Checkpointer 段之后）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `APPROVAL_TTL` | `604800`（7 天） | pending 审批保留期；到期由 `cleanup_stale` 置 `expired` |
| `APPROVAL_RESUME_TIMEOUT` | `120` | 单次后台 resume 的墙钟上限 |
| `APPROVAL_WORKER_INTERVAL` | `30` | worker 轮询间隔（秒） |

**`server/approval.py`**

```python
def claim_for_resume(aid: str) -> bool
    # UPDATE approvals SET resume_state='resuming', worker_id=?, resumed_at=?
    #  WHERE aid=? AND status='approved' AND (resume_state IS NULL OR resume_state='')
    # 返回 rowcount > 0

def mark_resume_done(aid: str) -> None      # resume_state='done', executed_at=now
def mark_resume_failed(aid: str, reason: str = "") -> None
def list_resumable(limit: int = 20) -> list[dict]
    # status='approved' AND (resume_state IS NULL OR resume_state='')
    # ORDER BY decided ASC
def has_open_approval(session_id: str) -> bool
    # 本会话存在 status='pending' 或 (status='approved' AND resume_state 未终态)
def reset_stale_resuming(grace: float) -> int   # 启动时收尾悬挂 resuming（按 resumed_at 判断）
```

`resumed_at` 是 `claim_for_resume` 写入的认领时刻（REAL 类型）。悬挂判定必须用 `resumed_at` 而不是
`decided`：决议可能发生在几天前，用 `decided` 会让「刚认领就崩溃」的记录永远判不出悬挂。
SQLite 中 REAL 与 TEXT 比较恒小于，所以该列必须是 REAL，否则 `resumed_at <= ?` 永不成立。

`mark_abandoned` 口径改为：`status='approved' AND executed_at IS NULL AND resume_state='failed'`，
即「明确执行失败且不会再有 worker 接手」，不再把「待执行」误判为「已弃置」。
`cleanup_stale(grace)` 的第一个参数语义由「审批等待宽限」改为「TTL 之外的额外宽限」，
实际过期阈值 = `APPROVAL_TTL + grace`。

`wait_decision` **保留**（Mock 剧本、单测、以及 `require_approval` 的同步回退路径仍用），
默认参数改为 `timeout: float | None = None`，`None` 时取 `config.APPROVAL_TTL`。

**`server/approval_worker.py`**（新增）

```python
def start_loop() -> asyncio.Task
async def stop_loop() -> None
async def resume_once(aid: str) -> str      # "done" | "failed" | "skipped"
async def scan_once() -> int                # 返回本轮认领条数
```

`resume_once` 内：

1. `claim_for_resume(aid)`，失败返回 `"skipped"`。
2. `_resolve_identity_scope(owner)` 重建 `usage.Identity`：
   - owner 以 `connector:` 开头 → 从 `connectors.get(name)` 的 `inbound.role/department` 还原，
     防止 `inbound.role=approver` 的连接器在后台被降权成 `user`；
   - 否则走 `auth.user_by_name(owner)`，查不到即 `("user", "")` fail-closed。
3. `asyncio.timeout(config.APPROVAL_RESUME_TIMEOUT)` 包裹 `stream_reply(..., resume_aid=aid)`，
   期间持 `agent.session_lock(sid)` + `SessionLease(sid, f"apr-{aid}@{os.getpid()}")`，
   消费事件流但不向前端转发（只收集 token 落库 + 记录 error）。
4. 正常结束 → `mark_executed` + `mark_resume_done` + `notifications.create(..., "approval_done")`。
5. 异常 / 超时 → `mark_resume_failed(aid, reason)` + `notifications.create(..., "approval_failed")`
   + `audit.log("system", "system", "审批后台执行失败", target=aid)`。
6. 若 resume 过程中再次 `interrupt`（`approval_pending`），记为 break 但**不算失败**：
   新的审批已入库，等下一轮决议即可。

**`server/agent.py`**

```python
async def stream_reply(..., resume_aid: str = "") -> AsyncIterator[dict]
```

- `resume_aid` 非空时：跳过 `prepare_compaction` 之外的入参组装，首个 `payload` 直接是
  `Command(resume={"approve": True})`；`messages` 参数可为空列表。
- 审批轮里若 `resume_aid` 命中且再次 `interrupt`：照常 `create_approval_fenced` 生成新审批，
  然后**挂起即返回**（不 `wait_decision`）。
- 非 resume 路径同样在 `yield approval_required` 后直接 `return`，删除 `wait_decision` 调用。
- `mark_executed` 的时机不变：下一轮 `astream_events` 返回后标记上一轮批准的 aid。

**`server/routes/chat.py`**

在 `lease.__aenter__()` + `_chat_session_verdict` + `fence_value` 之后、`append_fenced(user)` 之前：

```python
if await asyncio.to_thread(approval.has_open_approval, session_id):
    yield {"type": "error", "message": "本会话有未完成的审批操作，请先在「记录 → 审批」中处理后再发送消息。"}
    return
```

**`server/routes/approvals.py`**

`resolve` 返回 `ok` 后，若 `req.approve` 为真则 `approval_worker.wake()`（置一个 `asyncio.Event`，
让 worker 立刻扫一轮，避免最多 30 秒延迟）。不在此处直接 resume：HTTP 请求协程不该承担长任务。

**`server/connectors.py`**（入站同一互斥）

`deliver_inbound` 在 `fence_value` 判空之后、`append_fenced(user)` 之前做同样的检查，
命中直接返回 `{"status": "error", "error": "本会话有未完成的审批操作，请先处理后再发送"}`（HTTP 400）。
事件识别由 `elif ev["type"] == "approval_required"` 扩为 `in ("approval_required", "approval_pending")`，
否则「挂起即返回」的新事件会让连接器误判为正常结束。

**`server/main.py`**

- lifespan 启动：`cleanup_stale(grace=0)`（阈值内部用 `APPROVAL_TTL`）+ `reset_stale_resuming(...)`
  + `approval_worker.start_loop()`。
- lifespan 关闭：`await approval_worker.stop_loop()`，置于 `close_checkpointer()` 之前。
- `_approval_scan_loop()` 只保留 `reset_stale_resuming` 与 `mark_abandoned`，间隔沿用 300 秒。

**`server/mock.py`**

Mock 剧本不走 worker 也不进真实图，保留同步 `wait_decision`，显式传
`timeout=MOCK_APPROVAL_WAIT`（120 秒），文案用 `{int(MOCK_APPROVAL_WAIT)}`。
批准后工具执行完调用 `_settle_sync_approval(aid)`（`claim_for_resume` 成功则 `mark_resume_done`），
否则 approved 记录会滞留待执行队列，被 worker 反复认领失败、制造审计噪音。

**`server/db.py`**

`PG_DDL` 建表语句加 `resume_state TEXT, resumed_at DOUBLE PRECISION`，并追加两条
`ALTER TABLE approvals ADD COLUMN IF NOT EXISTS ...;`。
SQLite 侧在 `_ensure_schema` 的迁移循环里加 `"resume_state"` 与 `"resumed_at REAL"`，并**重新取一次 `PRAGMA table_info`**
（现有实现两组循环复用同一个 `cols` 集合，直接追加会漏列）。

### 2.4 配置表（`.env.example`）

```ini
# ============ 审批异步化 ============
# pending 审批保留期（秒），默认 7 天
# APPROVAL_TTL=604800
# 单次后台 resume 的墙钟上限（秒）
# APPROVAL_RESUME_TIMEOUT=120
# 后台 worker 轮询间隔（秒）
# APPROVAL_WORKER_INTERVAL=30
```

### 2.5 会话互斥（硬前提）

已实测：会话处于 interrupt 挂起态时，若用户再发一条消息，`astream` 既不报错也不排队，
而是**静默覆盖挂起现场**，原来那轮工作被丢弃。异步化把这个窗口从 120 秒拉长到 7 天，
所以互斥从「锦上添花」变成「必须」。

拒绝条件（`has_open_approval`）：本会话存在 `status='pending'`，或
`status='approved'` 且 `resume_state` 不在 `('done','failed')`。
`rejected` / `expired` / `abandoned` 不阻塞——此时中断现场已作废，新消息覆盖是正确行为。

### 2.6 迁移与兼容

- 老库：`resume_state` 为 NULL。历史 `approved + executed_at IS NULL` 的记录会被 worker 当作
  待执行队列尝试一次；若对应 checkpointer 现场已不存在，resume 会失败并置 `failed`。
  这是可接受的：它们本来就无法执行，只是从「abandoned」换了个更准确的名字。
- 建议在升级说明里提示：先把存量 `approved + executed_at IS NULL` 手工置
  `resume_state='failed'`，可避免启动时一批无意义的失败审计。本期不自动做。
- `CHECKPOINTER=postgres` 是「跨重启可靠」的前置条件；memory 模式下 worker 仍能工作，
  但进程重启后待执行记录会全部 resume 失败（现场丢失），属已知限制，文档中标注。

## 3. 测试与验收

### 3.1 自动测试

新增 `tests/test_approval_worker.py`：

| 用例 | 断言 |
| --- | --- |
| `test_claim_for_resume_is_exclusive` | 两次 `claim_for_resume` 只有第一次 True |
| `test_claim_requires_approved` | `pending` / `rejected` 记录不可认领 |
| `test_resume_once_marks_done` | 假 `stream_reply` 正常结束 → `resume_state='done'` + `executed_at` 非空 |
| `test_resume_once_marks_failed` | 假 `stream_reply` 抛异常 → `failed`，且**不重试**（第二次 scan 不认领） |
| `test_resume_once_skips_claimed` | 已被认领的记录返回 `"skipped"` |
| `test_scan_once_orders_by_decided` | 多条待执行按决议时间升序 |
| `test_has_open_approval` | pending / approved-resuming 为真；rejected / done 为假 |
| `test_reset_stale_resuming` | 超过宽限的 `resuming` 改判 `failed` |
| `test_resume_once_restores_connector_inbound_role` | `connector:` 身份按连接器 `inbound.role/department` 还原 |
| `test_resolve_identity_scope_falls_back_for_unknown_user` | 未知用户 → `("user", "")` |

`tests/test_connectors.py` 新增 `test_inbound_blocked_while_approval_open`：会话有未完成审批时入站 400 且不落 user 消息。

改既有测试：

- `tests/test_approval.py`：`wait_decision` 默认 timeout 改 `None` 后，显式传参的用例不变；
  新增 `test_mark_abandoned_only_failed`；`test_cleanup_stale_*` 的 grace 语义改为 TTL 偏移。
- `tests/test_session_delete_concurrency.py:191`、`tests/test_usage_run_wallclock.py:241/640`：
  `fake_wait` 签名同步为 `timeout=None`。
- `tests/test_deny_paths.py:308-327`：`wait_decision(..., timeout=0)` 不变。
- 新增 `tests/test_approval_async_chat.py`：会话有 pending 审批时 `POST /api/chat` 返回 error 事件。

### 3.2 人工验收

1. 用 `fde_applicant` 发一条会触发审批的消息（如删除工作区文件），拿到审批卡片后**直接关闭页面**。
2. 用 `dept_manager` 登录，在「记录 → 审批」里批准该条。
3. 不打开原会话，等待 ≤ 35 秒；重新打开会话，应看到工具执行结果已追加在历史里，
   审批记录为 `approved / done`，且 `executed_at` 非空。
4. 在挂起期间用同一账号往该会话发新消息，应收到「本会话有未完成的审批操作」的拒绝提示。
5. 把 `APPROVAL_WORKER_INTERVAL` 调大、`APPROVAL_RESUME_TIMEOUT` 调成 1 秒，
   验证超时路径落 `failed` 且不再重试。

### 3.3 回归

全量 `pytest`，基线 1474 passed / 28 skipped，允许新增用例导致总数上升，不允许既有用例转红。

## 4. 实施清单

| # | 文件 | 动作 |
| --- | --- | --- |
| 1 | `server/config.py` | 新增三项配置 |
| 2 | `server/db.py` | `PG_DDL` + `ALTER TABLE` 加 `resume_state` |
| 3 | `server/approval.py` | 迁移列、认领/收尾函数、`mark_abandoned` 口径、`has_open_approval` |
| 4 | `server/approval_worker.py` | 新增 |
| 5 | `server/agent.py` | `resume_aid` 参数 + 删除 `wait_decision` |
| 6 | `server/routes/chat.py` | 会话互斥拒绝 |
| 7 | `server/routes/approvals.py` | 决议后 `wake()` |
| 8 | `server/main.py` | worker 启停 + 扫描口径 |
| 9 | `server/mock.py` | 显式 timeout + 文案 |
| 10 | `.env.example` | 三项 |
| 11 | `web/index.html:2171` | 改写「不会补执行」提示 |
| 12 | `tests/*` | 新增 worker 用例 + 同步 4 处替身 |
| 13 | `docs/DEPLOYMENT.md`、`docs/SECURITY.md`、`README.md:3`、`docs/FEATURES.md:3` | 同步 |
| 14 | `server/connectors.py` | 入站会话互斥 + `approval_pending` 事件识别 |
| 15 | `tests/conftest.py` | 隔离 `APPROVAL_TTL` / `APPROVAL_RESUME_TIMEOUT` / `APPROVAL_WORKER_INTERVAL` |

## 8. 评审记录

| 日期 | 决议 |
| --- | --- |
| 2026-12-06 | 方案定稿：拆 TTL / resume_state 正交 / 抢占式认领 / 复用 stream_reply / 会话互斥硬前提 / 不做自动重试 |
| 2026-12-06 | 实现期补充：新增 `resumed_at REAL` 专用于悬挂判定（不能用 `decided`）；worker 按 `connector:` 前缀还原连接器入站角色；连接器入站纳入同一会话互斥；Mock 路径批准后调 `_settle_sync_approval` 结算，避免滞留待执行队列 |
| 2026-12-06 | 自动测试与人工验收通过：全量 `pytest` **1497 passed / 28 skipped**（基线 1474 + 23）；真实模型验收（`fde_applicant` 发起删除 → 事件流 `approval_required` + `approval_pending` 后本轮即结束 → 同会话再发消息被拒 → `dept_manager` 批准 → 10s 内 `resume_state=done`、`executed_at` 非空、结果写回原会话、文件已删除、属主收到 `approval_done:delete_workspace_file` 通知） |

