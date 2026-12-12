# 整库宕机降级与恢复（v0.60）

## 1. 背景

生产 PostgreSQL（STATE_DB）掉线时，当前运行时行为不一致：

- `/api/health` 在认证模式未登录分支不查库，仍返回 `status=ok`；
  已登录分支查库失败直接 500，健康探针无法区分“进程活着”与“库不可用”；
- `/api/chat` 的锁外归属快查直接查库，异常未捕获 → HTTP 500；
- 已开流后的租约获取、归属终判、审批检查、消息落库任一环节断库，
  异常直接冒出 SSE 生成器，连接无 `error` 事件即中断；
- `SessionLease` 心跳只捕获 `CancelledError`，断库会让心跳任务静默死亡，
  租约 60s 后可能被其他进程接管；
- 流结束后的用量查询、assistant 落库失败会再次抛出，掩盖原始终态；
- 没有统一的“数据库不可用”异常类型，也没有可读的降级文案。

SQLite 单文件后端不在本次范围：其锁竞争由 `busy_timeout` 承担，
本 spec 的翻译与降级语义仅针对 `STATE_BACKEND=postgres`。

## 2. 目标与非目标

目标：

- PostgreSQL 运行期不可用被统一识别为 `db.DatabaseUnavailable`；
- 健康检查始终返回 200，健康时 `status=ok`，库不可用时 `status=degraded`；
- 对话在开流前断库返回可读 503，开流后断库以 SSE `error` 事件收尾；
- 心跳跨断库存活，恢复后继续续租；确认被接管才置 `lost`；
- 租约释放、assistant 落库、run 计量等收尾失败不再反向破坏终态；
- 数据库恢复后无需重启进程，健康检查与下一轮对话自动恢复。

非目标：

- 不做 PostgreSQL 主备、自动切库或连接串故障转移；
- 不做离线消息缓冲，断库期间不排队用户消息；
- 不修复断库造成的缺失数据（缺失的 run 计量、assistant 行不回填）；
- 不改变 SQLite 后端的锁与错误语义；
- 不改变审批后台执行器的重试/补偿策略。

## 3. 设计

### 3.1 统一异常与连接翻译

`server/db.py` 新增：

```python
class DatabaseUnavailable(RuntimeError):
    """数据库暂不可用；消息只用于服务端日志，不携带连接串。"""

UNAVAILABLE_USER_MESSAGE = "数据库暂不可用，请稍后重试。"
```

规则：

- `connect()` 的 PostgreSQL 分支任何建连/建表失败都转成
  `DatabaseUnavailable`，不再暴露 `DATABASE_URL` 或驱动原文；
- `_PostgresConnection` 的 `execute` / `executemany` / `commit` / 
  `rollback` 捕获 `psycopg.OperationalError` 与 `psycopg.InterfaceError`，
  标记连接损坏，关闭后归还连接池（psycopg_pool 3.3 的 `putconn()` 不接受
  `broken` 参数，坏连接必须先 close 让池丢弃并补建），再抛
  `DatabaseUnavailable`；SQL 语法错误、约束冲突等非连接错误保持原样；
- `close()` 的 rollback/归还失败一律吞掉，不能掩盖业务异常；
- 连接池使用 `check=ConnectionPool.check_connection`：PostgreSQL 重启后
  池中失效连接在取用时被丢弃并重建；
- checkpointer 不再使用单条 `AsyncConnection`（重启后永久失效），改为
  `AsyncConnectionPool` 承载，并启用 `AsyncConnectionPool.check_connection`；
- 新增 `probe(database) -> bool`：短超时取连接执行 `SELECT 1`，
  任何异常返回 `False`；供健康检查使用，不缓存失败状态。

不在请求路径加熔断器：连接池 checkout 本身有 5s 上限，健康检查已提供
外部信号；熔断状态在数据库恢复后反而需要额外探活才能解除。

### 3.2 健康检查

`GET /api/health` 永远返回 HTTP 200，避免探针把“依赖降级”误判为
“进程死亡”，同时通过 `status` 字段暴露依赖状态。

- 认证模式未登录：仍只返回最小字段
  `{"status": "ok"|"degraded", "auth_enabled": true}`；`degraded`
  当且仅当 STATE_DB 探测失败。不新增字段，不泄露内部拓扑。
- 已登录 / 开放模式：保留现有全量字段，新增
  `"state_db": "ok"|"unavailable"`、`"usage_db": "ok"|"unavailable"`；
  STATE_DB 不可用时 `status="degraded"`，`pending_approvals` 置 `None`
  （无法查库），包列表等非库字段继续返回。
- 用量库不可用不把整体状态判为 degraded：计量失败本就不阻塞对话。
- `pending_approvals` 查询失败不得让整个端点 500；恢复后下一次请求
  自动回到 `ok`。

### 3.3 对话链路

开流前（HTTP 响应头尚未发送）：

- 认证模式 `_chat_session_denied` 抛 `DatabaseUnavailable` 时返回
  HTTP 503：

  ```json
  {"error": "database_unavailable", "message": "数据库暂不可用，请稍后重试。"}
  ```

  并带 `Retry-After: 5`。此时不写 user 消息。

已开流后（只能以 SSE 事件收尾）：

- 统一错误事件：
  `{"type": "error", "code": "database_unavailable", "content": "数据库暂不可用，本轮回复已中止，请稍后重试。"}`；
- 覆盖租约获取、锁内归属终判、代际读取、审批检查、user 消息落库；
- `agent.stream_reply` 主循环遇到 `DatabaseUnavailable` 时优先于通用
  异常分支，产出同一 `code` 的错误事件后正常结束；
- `done` 前的 `run_usage` / `session_usage` 查询失败降级为空字典，
  仍发送 `done`，不把已完成的回复改判为失败；
- assistant 收尾落库失败只记 WARNING：若断库，本轮没有 assistant 行；
  若数据库已恢复则按现有“不完整回复”口径落库。落库失败不得再抛异常；
- `run_records` 仍为 best-effort，断库期间允许缺失；不做内存补写。

终局语义：

| 断库时点 | 用户可见 | 持久化 |
|---|---|---|
| 开流前 | HTTP 503 + 可读文案 | 本轮无写入 |
| 租约/终判/审批检查 | SSE error | 本轮无写入 |
| user 消息已写、模型中途失败 | SSE error | user 行保留；assistant best-effort |
| 模型完成、收尾落库失败 | 回复已展示 | assistant 可能缺失，仅日志 |

### 3.4 会话租约

`SessionLease` 调整：

- 心跳中 `renew` 抛 `DatabaseUnavailable`（或其它 DB 异常）时记
  WARNING 并继续下一拍，不退出任务、不置 `lost`；
- 只有 `renew` 返回 `False`（租约确已被接管）才置 `lost=True` 并退出；
- `__aexit__` 的 `release` 失败吞掉并记日志；租约按 TTL 自然过期；
- `__aenter__` 的数据库错误不重试到 120s 上限，直接抛
  `DatabaseUnavailable` 交给 chat 返回降级事件。

### 3.5 恢复与自愈

- PostgreSQL 恢复后，连接池通过 `check` 丢弃旧连接，新请求自动可用；
- schema 初始化仍由 `_INITIALIZED_URLS` 去重，不因池重建重复执行 DDL；
- 健康检查每次实时探测，不做失败缓存，恢复即回到 `ok`；
- 进程启动阶段仍 fail-fast（`lifespan` 初始化失败退出），
  这是部署错误而非运行期降级，不在本次改为延迟启动。

## 4. 验收标准（AC 账本）

| AC | 标准 | 证据 |
|---|---|---|
| AC1 | PG 建连失败抛 `DatabaseUnavailable`，消息不含连接串 | `test_db_connect_failure_maps_to_unavailable` |
| AC2 | 已建连接上的 OperationalError 翻译为 `DatabaseUnavailable` 且连接以 broken 归还 | `test_postgres_connection_operational_error_maps_to_unavailable` |
| AC3 | STATE_DB 探测失败时未登录健康检查 200 + `degraded`，恢复后回 `ok` | `test_health_unauth_degrades_and_recovers` |
| AC4 | 已登录健康检查在断库时 200、`state_db=unavailable`、`pending_approvals=None` | `test_health_auth_degraded_without_500` |
| AC5 | 开流前断库的对话返回 503 与固定文案 | `test_chat_preflight_db_outage_returns_503` |
| AC6 | 流中租约/写入断库产出带 `code=database_unavailable` 的 SSE error | `test_chat_stream_db_outage_emits_error_event` |
| AC7 | assistant 收尾落库失败不破坏已发送的 `done` 流 | `test_chat_assistant_persist_failure_keeps_stream` |
| AC8 | 心跳跨断库存活并继续续租，只有续租 False 才 lost | `test_session_lease_heartbeat_survives_db_outage` |
| AC9 | 租约释放失败不外溢 | `test_session_lease_release_failure_is_suppressed` |
| AC10 | 用量查询断库时仍发 `done`，usage 降级为空 | `test_agent_done_usage_outage_degrades_to_empty` |
| AC11 | 建表失败时坏连接先关闭再归还，避免启动期耗尽连接池 | `test_connect_returns_broken_connection_when_schema_init_fails` |
| AC12 | checkpointer 由可自愈连接池承载 | `test_postgres_checkpointer_uses_reconnecting_pool` |

## 5. 兼容性

- 健康检查成功响应字段只增不减；未登录最小响应的健康态形状保持不变；
- 现有客户端把 `status != "ok"` 视为告警即可，无需改解析；
- SSE 新增 `code` 字段，旧前端忽略未知字段；
- 503 仅出现在“开流前断库”，此前是 500，客户端按非 200 处理即可；
- SQLite 部署行为不变；PG 连接池参数仍可由既有环境配置控制。

## 6. 验证

AC 定向用例：

```text
python -m pytest tests/test_reliability_v060.py -q
12 passed
```

真实 PG 停启演练（kiri 两副本，7201/7202 共享 55432 PostgreSQL）：

1. 基线：两副本 `/api/health` 均 `status=ok`，chat 正常流式返回 `done`；
2. `kiri stop pap-replica-pg`：两副本健康检查 200 +
   `status=degraded`、`state_db=unavailable`、`usage_db=unavailable`、
   `pending_approvals=null`；
3. 断库期间 chat：HTTP 200 开流，收到
   `{"type":"error","code":"database_unavailable",...}`，无裸异常断流；
4. `kiri start pap-replica-pg`：无需重启应用，约 15s 内两副本恢复
   `status=ok`；随后 chat 正常返回 token 与 `done`。

演练中发现并修复两个连接池问题：

- 启动期建表失败时调用 `putconn(..., broken=True)` 触发 TypeError 且被吞掉，
  连接永久丢失，反复启动后池耗尽 → 改为关闭坏连接后 `putconn(raw)`；
- checkpointer 使用单条异步连接，PG 重启后 health 已恢复但 chat 仍报
  `the connection is closed` → 改用 `AsyncConnectionPool`。

全量回归：

```text
$env:EMBED_BACKEND='openai'; python -m pytest -q
2091 passed, 29 skipped, 4 warnings in 247.67s
```

4 条 warning 均为既有依赖弃用（ldap3、langgraph `create_react_agent`），
与本次改动无关。
