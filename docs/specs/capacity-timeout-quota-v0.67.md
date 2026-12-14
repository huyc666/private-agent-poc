# Spec — 容量、超时与配额治理（v0.67）

> 状态：**已批准**（2026-12-14）。来源：`docs/PLAN.md` 9.7。
> 依赖：无；前置能力为现有多节点 STATE_DB、Token 计量和 SSE 对话链路。

## 1. 背景与问题

PLAN 9.7 要求在请求入口补容量边界：聊天消息长度上限、模型请求显式超时/
重试、整轮墙钟预算、客户端断连取消，以及全 API 速率限制、用户/全局并发
上限和费用配额。当前系统已有限流以外的零散保护，但缺少统一契约：

1. `/api/chat` 不限制消息长度；超长输入会直接进入会话写入、上下文压缩和
   模型调用，可能拖垮单轮请求或挤占其他用户容量。
2. `ChatOpenAI` 使用 SDK 默认超时/重试，部署侧无法显式配置；模型网关挂起
   时单次调用可能长时间占用连接。
3. `stream_reply` 没有整轮墙钟预算；模型、工具和压缩链路异常时只能依赖
   客户端断开或进程退出。客户端断连虽有 `aclosing` 和 `cancelled` 落账，
   但缺少“底层模型/工具任务确实被取消”的回归证据。
4. 只有登录失败次数锁定，没有覆盖全 `/api/*` 的入口速率限制；同机多进程
   或多节点的计数也不一致。
5. 没有用户/全局并发上限；多个用户或多标签页可以同时占用模型和工具资源。
6. `usage_records` 已有 token 与金额字段，但没有按时间窗口的费用配额检查和
   拒绝契约；超额只能事后在报表里看到。
7. 缺少并发压测与容量阈值证据，无法判断默认并发、速率限制和超时值是否
   适合单节点部署。

## 2. 目标与非目标

### 2.1 目标

- `/api/chat` 在写入会话或调用模型前拒绝超过 `CHAT_MAX_MESSAGE_CHARS` 的
  消息，返回固定 `413` JSON 契约。
- 为 `STATE.llm` 显式设置模型请求超时和最大重试次数；最终失败沿用现有
  SSE `error` 事件，不泄露异常文本、URL、密钥或路径。
- 为对话执行增加整轮墙钟预算；超时和客户端断连都必须取消在途任务、释放
  会话租约/并发槽，并按 `timeout`/`cancelled` 落账。
- 在认证中间件之后、路由之前对 `/api/*` 做统一速率限制；探针端点
  `/api/liveness`、`/api/readiness` 豁免，避免负载均衡探针被限流误摘。
- 增加用户/全局对话并发上限；超限请求在开流前返回 `429`，后台审批续跑
  拿不到槽时延后重试，不把审批误标为永久失败。
- 增加滚动 24 小时用户/全局费用配额；默认关闭，配置后按现有
  `MODEL_PRICES` 币种（元）检查 `usage_records` 的 `prompt_cost +
  completion_cost`。
- 提供可复现的容量压测手段，记录吞吐、p50/p95、错误率、并发峰值、队列
  深度和事件循环延迟，并据此确认默认阈值。

### 2.2 非目标

- 不实现多租户账单、充值、管理员配额管理界面或动态配额 API。
- 不实现精确的费用预留/结算；配额是入口 + 模型调用前的软上限，允许在途
  请求造成有界超额。
- 不改变现有登录失败锁定策略；新速率限制与账号锁定叠加，不互相替代。
- 不限制静态文件、探针和 WebSocket（当前无 WebSocket）；不改负载均衡。
- 不对定时工作流增加新的“工作流并发槽”；其模型调用仍计入费用配额，
  现有 `max_parallel` 和编排调用次数上限继续生效。
- 不把 `/api/health` 的响应语义改成 429/503；容量拒绝只发生在新增限制点。

## 3. 现状与影响面

| 组件 | 现状 | 本项影响 |
|---|---|---|
| `server/webdeps.py` `ChatRequest` | `message: str` 无长度约束 | 保留模型定义，在 chat 路由入口按配置检查，避免改 Pydantic 全局行为 |
| `server/routes/chat.py` | 开流前做会话归属、审批、写库；无长度/配额/并发预检 | 增加入口检查；并发槽在 SSE 生命周期内持有并释放 |
| `server/agent.py` | `_ReasoningChatOpenAI` 未传 `timeout/max_retries`；`stream_reply` 无总超时 | 注入超时/重试；增加墙钟预算、取消屏障和错误映射 |
| `server/main.py` 认证中间件 | 已解析身份并做 401/CSRF；无全 API 限流 | 在身份解析后、`call_next` 前做速率限制；探针提前豁免 |
| `server/config.py` | 无容量/配额配置 | 新增聊天长度、模型超时/重试、整轮预算、速率、并发、费用配额变量 |
| `server/db.py` | `PG_TABLES/PG_DDL` 管理 State/Usage 表 | 增加限流表、并发槽表及 `usage_records(ts)` 索引 |
| `server/usage.py` | 有 `record`/`summary`/金额折算；无“最近窗口费用”查询 | 新增只读窗口费用查询；配额检查不写业务表 |
| `server/approval_worker.py` | 已有 `APPROVAL_RESUME_TIMEOUT` 和租约；无并发槽 | 在续跑前尝试获取槽；拿不到时保留审批待重试 |
| `server/connectors.py` 入站对话 | 调用 `stream_reply`，无容量入口 | 与 `/api/chat` 共用长度/配额/并发入口契约 |
| `server/preflight.py` | 已有生产自检注册表 | 配额启用但当前模型无单价时 fail |
| `web/index.html` | run 状态显示完成/失败/已取消，未知状态降级 | 增加“超时”文案，其他错误沿用现有 error 事件 |
| `tests/perf_baseline.py` | 单请求时延基线，不含并发 | 新增独立容量压测脚本/用例，不修改现有基线口径 |

## 4. 关键决策

| ID | 决策 | 理由与被否方案 |
|---|---|---|
| D1 | `CHAT_MAX_MESSAGE_CHARS` 默认 **8000** 个 Unicode 码点；超过返回 `413` | 消息需与现有 `CONTEXT_RECENT_TOKENS=8000` 的近期窗口大致匹配，避免单条输入被上下文压缩截断；长文引导走文件上传。按码点而非字节，避免中文用户被字节数误伤。 |
| D2 | 输入长度在 `/api/chat` 的会话 ID 生成之后、任何会话/审批/usage 写入之前检查 | 保证超长请求零副作用；不把长度校验放进 Pydantic 固定模型，便于部署侧调整和返回明确 `max_chars`。 |
| D3 | `STATE.llm` 显式设置 `LLM_REQUEST_TIMEOUT=60.0` 秒、`LLM_MAX_RETRIES=2` 次 | OpenAI 兼容客户端支持 `timeout/max_retries`；重试仅由 SDK 对连接错误、429、5xx 等瞬态错误执行，推理调用本身无业务副作用。 |
| D4 | `CHAT_TURN_TIMEOUT=300.0` 秒，从 `stream_reply` 开始执行业务工作时计时 | 覆盖热加载、压缩、多轮模型/工具和最终落账；不把同会话排队等锁时间算进模型预算（租约已有 120 秒独立上限）。 |
| D5 | 墙钟超时映射为 SSE `error.code=turn_timeout`，run 状态记 `timeout`；客户端断连记 `cancelled` | 两者原因不同，前端和审计需要区分；不把超时伪装成普通模型失败。 |
| D6 | 超时/断连必须取消底层 `astream_events` 消费任务，而不只是停止向客户端 yield | 仅停止外层循环可能让模型/工具继续后台消耗资源；用 `aclosing` + 显式任务取消/等待建立可测试的取消屏障。 |
| D7 | 全 API 速率限制默认 `API_RATE_LIMIT_PER_MINUTE=120`，按认证用户名；无身份时按客户端 IP | 覆盖登录后的全部 API，同时不把多个用户合并成一个全局桶；探针豁免。登录失败锁定继续保留。 |
| D8 | 速率限制使用 STATE_DB 的固定 60 秒窗口表，跨进程/跨节点共享 | 内存计数器在多节点下会放大 N 倍；State DB 已是多节点协作前提。固定窗口实现简单、可观测；允许边界瞬时双倍突发。 |
| D9 | 对话并发默认 `CHAT_GLOBAL_CONCURRENCY=8`、`CHAT_USER_CONCURRENCY=2`，使用 STATE_DB 槽位表 | 槽位覆盖 `/api/chat`、连接器入站对话和审批续跑；跨节点一致。默认值先按单节点 8 路流式模型估算，S14 压测后确认或下调。 |
| D10 | HTTP 对话拿不到槽立即 `429`；审批 worker 拿不到槽不认领/释放后下轮重试 | 交互请求应快速失败而不是无限排队；后台审批不能被误标为永久失败。 |
| D11 | 费用配额采用滚动 24 小时，`USER_COST_QUOTA_24H`/`GLOBAL_COST_QUOTA_24H` 默认 `0`（关闭），单位元 | 复用现有 `MODEL_PRICES` 与 `usage_records`，不引入账单系统；滚动窗口避免时区边界。 |
| D12 | 配额在对话入口和每次模型调用前检查；超限入口返回 `429`，在途流返回 SSE `error.code=quota_exceeded` | 防止新请求继续消耗，同时让已开始的请求在下一轮模型调用前停止。 |
| D13 | 配额是软上限，允许在途调用造成有界超额；并发上限即超额边界 | 精确预留需要估算每次调用的最大费用并在多节点事务中结算，超出 9.7 范围；软上限配合 8/2 并发足以满足企业内控。 |
| D14 | 配额启用但当前 `MODEL_NAME` 不在 `MODEL_PRICES` 时，preflight fail | 否则费用恒为 0，配额形同虚设；默认配额关闭时不改变既有部署。 |
| D15 | 所有容量拒绝返回固定错误码，不回显内部配置值；`413` 仅返回 `max_chars` | 与 v0.65/v0.66 的最小信息原则一致；`max_chars` 是用户可理解且非敏感的限制。 |
| D16 | 压测验收以“无意外 5xx、并发上限被遵守、槽位归零、超额被 429 拒绝”为硬门槛；吞吐和 p95 记录实测值 | 绝对吞吐依赖硬件，不能写死；但资源释放和拒绝契约必须确定。若 p95/事件循环延迟超阈值，则下调默认并发。 |

## 5. 技术方案

### 5.1 新增配置

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CHAT_MAX_MESSAGE_CHARS` | `8000` | 单条聊天消息最大 Unicode 码点数；`<=0` 视为非法并回退默认值，WARNING |
| `LLM_REQUEST_TIMEOUT` | `60.0` | 单次模型 HTTP 请求超时（秒）；`<=0` 回退默认值 |
| `LLM_MAX_RETRIES` | `2` | SDK 最大重试次数；`<0` 回退默认值 |
| `CHAT_TURN_TIMEOUT` | `300.0` | 单轮对话墙钟上限（秒）；`<=0` 回退默认值 |
| `API_RATE_LIMIT_PER_MINUTE` | `120` | 每用户/IP 每分钟 API 请求数；`0` 表示显式关闭（仅测试/应急） |
| `CHAT_GLOBAL_CONCURRENCY` | `8` | 全节点同时执行的交互对话上限；`<1` 回退默认值 |
| `CHAT_USER_CONCURRENCY` | `2` | 单用户同时执行的交互对话上限；`<1` 回退默认值 |
| `USER_COST_QUOTA_24H` | `0` | 单用户滚动 24 小时费用上限（元）；`0` 关闭 |
| `GLOBAL_COST_QUOTA_24H` | `0` | 全节点滚动 24 小时费用上限（元）；`0` 关闭 |

配置解析集中在 `server/config.py`；非法值记录 WARNING 后回退默认，不因单个
环境变量拼写错误让服务无法启动。配额启用且当前模型无单价由 preflight 拦截。

### 5.2 聊天消息长度

`POST /api/chat`：

- 在 `session_id`/`run_id` 生成后、任何会话归属写库/审批检查/模型调用前，
  执行 `len(req.message) > config.CHAT_MAX_MESSAGE_CHARS` 判断。
- 超限返回：

```json
{
  "error": "message_too_long",
  "message": "消息过长，请缩短后重试或使用文件上传",
  "max_chars": 8000
}
```

- HTTP 状态 `413`，响应头 `Cache-Control: no-store`。
- 不创建会话、不写 messages、不创建审批、不产生 usage/run 记录。
- 连接器入站对话使用同一上限；超限按连接器已有错误响应结构返回 400
  （连接器不是浏览器聊天契约，不新增 413）。

### 5.3 模型请求超时与重试

在 `server/agent.py` 创建 `_ReasoningChatOpenAI` 时传入：

```python
timeout=config.LLM_REQUEST_TIMEOUT,
max_retries=config.LLM_MAX_RETRIES,
```

- 主 Agent、上下文摘要、编排、草稿、多 Agent worker 共用 `STATE.llm`，因此
  自动继承同一超时/重试设置。
- `server/memories.py` 的语义判重保持现有 `MEMORY_DEDUP_TIMEOUT` 和
  `max_retries=0`：它是非关键旁路，失败按 `uncertain` 降级，不应放大重试。
- SDK 只重试瞬态错误；认证失败、参数错误等 4xx 不重试。最终失败仍由
  `stream_reply` 的通用异常分支返回固定 SSE `error` 文案，日志只记录
  异常类型，不回显响应体或连接串。

### 5.4 整轮墙钟预算与取消

在 `stream_reply` 的真实模型分支中，用 `asyncio.timeout(config.CHAT_TURN_TIMEOUT)`
包裹业务执行段。计时起点为通过输入/预算预检并开始 `stream_reply` 之后，
不包括 `/api/chat` 内等待会话锁/租约的时间（该等待已有
`LEASE_ACQUIRE_TIMEOUT`）。

- 正常完成：现有 `done`。
- 审批挂起：现有 `approval_pending`，不等待审批人，因此不消耗后续墙钟。
- 墙钟超时：取消在途 `astream_events` 消费任务，停止模型/工具推进；
  `_record_run(..., "timeout")` 后 yield：

```json
{"type":"error","code":"turn_timeout","content":"本轮处理超过时间上限，已中止，请缩小问题范围后重试。"}
```

- 客户端断连：外层 `StreamingResponse` 关闭 `stream_reply`，通过
  `contextlib.aclosing` 和显式任务取消/await 屏障确保底层异步生成器退出；
  `_record_run(..., "cancelled")`，保留既有“已产出部分回复落库并标注不完整”
  行为。
- 取消/超时后必须释放会话租约、并发槽和排队等待；异常退出也要落终态。
- `web/index.html` 的 run 状态文案增加 `timeout → 超时`；未知状态仍降级。

### 5.5 全 API 速率限制

中间件顺序：

1. `/api/liveness`、`/api/readiness` 直接放行。
2. 认证模式解析身份；开放模式身份为空。
3. 对 `/api/*` 执行速率限制；`/api/liveness`、`/api/readiness` 已在第 1 步
   豁免。
4. 原有 401/CSRF 与路由处理。

键与窗口：

- 有身份：`user:<username>`；无身份：`ip:<request.client.host>`。
- 固定 60 秒窗口，`window_start = floor(now / 60) * 60`。
- `API_RATE_LIMIT_PER_MINUTE=0` 时跳过检查（WARNING 一次）。

存储：

- STATE_DB 新增 `api_rate_limits(bucket_key TEXT PRIMARY KEY,
  window_start DOUBLE PRECISION NOT NULL, count INTEGER NOT NULL)`。
- 原子 UPSERT：窗口过期则重置为 1，否则 `count + 1`，返回当前计数。
- SQLite 用 `BEGIN IMMEDIATE` 包裹；PostgreSQL 用单条
  `INSERT ... ON CONFLICT ... DO UPDATE ... RETURNING`，避免先读后写竞态。
- 超过上限返回 `429`：

```json
{"error":"rate_limited","message":"请求过于频繁，请稍后重试"}
```

响应头 `Retry-After` 为距离当前窗口结束的整数秒。State DB 不可用且限流
启用时 fail-closed 返回 `503 {"error":"service_unavailable"}`；探针端点
不经过该检查。

登录端点同时受本限制和现有账号失败锁定；限流不替代锁定，锁定也不替代全
API 限流。

### 5.6 用户/全局并发

- 适用范围：`/api/chat`、连接器入站对话、审批 worker 的后台 resume。
- STATE_DB 新增：

```sql
CREATE TABLE concurrency_slots (
    scope TEXT NOT NULL,
    slot INTEGER NOT NULL,
    owner TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (scope, slot)
)
```

- 每次对话同时申请两个 scope：`global`（槽位 `0..CHAT_GLOBAL_CONCURRENCY-1`）
  和 `user:<user_id>`（槽位 `0..CHAT_USER_CONCURRENCY-1`）。
- 申请在一个事务内完成：先删除 `expires_at < now` 的过期行，再选空闲槽位
  插入；任一 scope 无空闲槽则回滚并返回失败。
- 槽位 `owner = INSTANCE_ID + ":" + run_id`；心跳每 15 秒续期，TTL 60 秒。
  正常结束/断连/超时在 `finally` 删除自己的槽位；进程崩溃由 TTL 回收。
- HTTP 入口拿不到槽：在写消息/开流前返回
  `429 {"error":"concurrency_limit","message":"当前请求过多，请稍后重试"}`，
  `Retry-After: 1`。
- 审批 worker 拿不到槽：不认领该审批或释放已认领租约，等待下一轮
  `APPROVAL_WORKER_INTERVAL`；审批保持 pending，不标 failed。
- 槽位总数被用于压测的并发峰值和资源饱和度指标。

### 5.7 费用配额

计费口径：

- 复用 `usage_records.prompt_cost + completion_cost`；单价由现有
  `MODEL_PRICES` 在落账时固化。
- 窗口：`ts >= now - 86400` 的滚动 24 小时。
- 用户配额按 `user_id` 聚合；全局配额按全表聚合。
- `0` 表示关闭；负数视为非法并回退 0，WARNING。

检查点：

1. `/api/chat`、连接器入站对话开流前：若用户或全局已超限，返回
   `429 {"error":"quota_exceeded","message":"费用配额已用尽，请联系管理员"}`。
2. 每次 `STATE.llm` 调用前（覆盖主图、编排、草稿、多 Agent）：
   在 `_ReasoningChatOpenAI` 的 `_agenerate`/`_astream` 入口检查；
   超限抛 `QuotaExceeded`。`stream_reply` 和编排执行器捕获后分别映射为
   SSE `error.code=quota_exceeded` 或流程中止原因。
3. 配额关闭时检查立即返回，不查询 USAGE_DB，不改变现有性能。

失败语义：

- 配额启用且 USAGE_DB 不可用：入口 fail-closed 503；在途模型调用前抛
  `QuotaExceeded` 并中止，避免无审计地继续消费。
- 配额启用但当前模型无单价：preflight `capacity.model_prices` fail。
- 并发请求可能造成“已用额度略超上限”的短暂窗口；由
  `CHAT_USER_CONCURRENCY=2` 和 `CHAT_GLOBAL_CONCURRENCY=8` 限定最大超额。

性能：

- 为 `usage_records(ts)` 增加索引（SQLite 与 PostgreSQL DDL 同步）。
- 窗口查询只读，不写 usage 表；每次模型调用一次，配额关闭时零查询。

### 5.8 错误契约汇总

| 场景 | HTTP/事件 | 错误码 | 备注 |
|---|---|---|---|
| 消息超长 | `413` | `message_too_long` | 返回 `max_chars` |
| 全 API 限流 | `429` | `rate_limited` | `Retry-After` |
| 对话并发超限 | `429` | `concurrency_limit` | `Retry-After: 1` |
| 入口费用超限 | `429` | `quota_exceeded` | 无内部额度细节 |
| 在途费用超限 | SSE `error` | `quota_exceeded` | 中止本轮 |
| 整轮墙钟超时 | SSE `error` | `turn_timeout` | run 状态 `timeout` |
| 客户端断连 | 无响应 | — | run 状态 `cancelled` |
| 容量依赖库不可用 | `503` | `service_unavailable` | 仅限已启用检查 |

所有新增响应不包含数据库 URL、模型地址、密钥、绝对路径、堆栈或原始异常文本。

### 5.9 Preflight

新增 `capacity.model_prices`：

- 当 `USER_COST_QUOTA_24H > 0` 或 `GLOBAL_COST_QUOTA_24H > 0`，且当前
  `MODEL_NAME` 不在 `MODEL_PRICES` 中时 fail，提示配置当前模型单价。
- 配额关闭时 skip，不改变既有部署。

可在同一检查中附带 timeout/并发配置的合法性提示；非法值已由配置回退，
本项不重复 fail。

### 5.10 容量压测

新增 `tools/capacity_probe.py`（或 `tests/perf_capacity_v067.py`，实施时按
仓库现有脚本习惯落位）：

- 用临时 STATE_DB/USAGE_DB 和本地假 OpenAI 兼容服务启动 uvicorn；假服务
  支持固定延迟和分块流式响应。
- 参数：并发用户数、每用户请求数、模型延迟、消息长度。
- 输出：
  - 总请求数、成功数、429 数、意外 5xx 数；
  - 吞吐（请求/秒）；
  - 成功请求 p50/p95 端到端时延；
  - `concurrency_slots` 峰值、请求结束后残留槽位数；
  - 事件循环延迟 p95（用 `asyncio` 定时器测量）；
  - 可选进程 RSS/CPU（平台支持时）。
- 通过门槛：
  - 意外 5xx = 0；
  - 并发峰值不超过 `CHAT_GLOBAL_CONCURRENCY`，单用户不超过
    `CHAT_USER_CONCURRENCY`；
  - 结束后槽位 = 0；
  - 超过并发/速率/配额的请求按对应 429 拒绝；
  - 成功请求 p95 和事件循环延迟记录在 spec 验证记录中；若事件循环延迟
    p95 > 100ms，下调默认全局并发后再复测。

默认阈值 8/2/120 先作为初始值；S14 的实测数据是最终依据，若单节点压测
显示吞吐不足或事件循环饱和，允许在 spec 中记录后调整默认值。

## 6. 验收 ledger

| ID | 验收项 | 验证方式 |
|---|---|---|
| S1 | 等于 `CHAT_MAX_MESSAGE_CHARS` 的消息正常进入；超 1 个码点返回 413 且无任何会话/usage 写入 | 自动化：chat 端点 + SQLite 计数 |
| S2 | 中文/emoji 按 Unicode 码点计数，不按 UTF-8 字节 | 自动化：边界样本 |
| S3 | `STATE.llm` 收到配置的 `timeout/max_retries`；最终超时返回固定 SSE error | 自动化：构造 ChatOpenAI 参数/假客户端 |
| S4 | 整轮超时取消在途模型/工具任务，返回 `turn_timeout`，run 状态 `timeout` | 自动化：阻塞假模型 + 低超时 |
| S5 | 客户端断连导致底层任务取消、run 状态 `cancelled`、租约/槽位释放 | 自动化：关闭流后检查取消事件与槽位表 |
| S6 | 第 120 次 API 请求通过，第 121 次返回 429 + Retry-After；窗口重置后恢复 | 自动化：固定时钟/直接调用限流模块 |
| S7 | 限流按用户隔离；无身份按 IP；liveness/readiness 不计入 | 自动化：多身份/探针请求 |
| S8 | 多进程/多节点共享 STATE_DB 时计数一致（同一窗口不各算 120） | 自动化：两个连接/两个限流实例 |
| S9 | 全局并发 8、单用户 2；超额 HTTP 429，审批 worker 延后不失败 | 自动化：占满槽位后调用 |
| S10 | 槽位在正常完成、异常、超时、断连后均释放；过期槽位可回收 | 自动化：TTL/心跳/失败路径 |
| S11 | 用户/全局费用配额超限：入口 429，在途下一轮模型调用前中止 | 自动化：预置 usage_records + 假模型 |
| S12 | 配额关闭时不查询 USAGE_DB；启用且 USAGE_DB 不可用时 fail-closed | 自动化：替换连接/探测调用计数 |
| S13 | 配额启用但当前模型无单价时 preflight fail；关闭时 skip | 自动化：preflight 单测 |
| S14 | 真实压测输出吞吐、p50/p95、错误率、并发峰值、槽位残留和事件循环延迟 | 手工/脚本证据，记录命令与结果 |
| S15 | 错误响应不泄露 URL/路径/密钥/异常文本；普通聊天、审批、连接器回归通过 | 自动化 + 相邻回归 |
| S16 | `.env.example`、部署文档和 runbook 记录新配置、429/413 契约和默认值依据 | 文档检查 |

## 7. 实施顺序

1. 写红测试：S1–S13、S15 的自动化部分先失败。
2. 配置与 `server/limits.py`：长度、限流表、槽位、配额查询和错误类型。
3. `server/db.py`/`server/usage.py`：新增表/索引和窗口费用查询。
4. `server/main.py`：认证后速率限制；chat/连接器入口长度、配额、并发预检。
5. `server/agent.py`：模型 timeout/max_retries、整轮预算、取消屏障和终态映射。
6. `server/approval_worker.py`：并发槽延后重试；保留现有 timeout 语义。
7. `server/preflight.py` 与前端状态文案。
8. 容量压测脚本，执行 S14 并记录结果；必要时调整默认阈值。
9. 定向回归、相邻回归、全量回归；更新 `.env.example`、`docs/DEPLOYMENT.md`、
   `docs/DEPLOY_RUNBOOK.md`、`docs/HANDOFF.md`。

## 8. 验证记录

### 8.1 红测试（spec-first）

- 命令：`python -m pytest -q tests/test_capacity_timeout_quota_v067.py`
- 结果：`13 failed, 9 errors in 5.95s`
- 失败原因符合预期缺口：`server/config.py` 缺少 v0.67 配置项、`server.limits`
  模块不存在、preflight 缺少 `capacity.model_prices`、路由/agent/worker/connectors
  尚未接入长度、限流、并发与配额契约。

### 8.2 定向与相邻回归

- 新增与 preflight：`python -m pytest -q tests/test_capacity_timeout_quota_v067.py tests/test_preflight.py`
  → `69 passed, 3 warnings`
- 语义相邻回归：
  `python -m pytest -q tests/test_capacity_timeout_quota_v067.py tests/test_preflight.py tests/test_connectors.py tests/test_approval_worker.py tests/test_agent_llm.py tests/test_reliability_v060.py tests/test_config.py tests/test_main_api.py tests/test_auth.py tests/test_auth_cookie.py tests/test_session_lock.py tests/test_usage.py tests/test_usage_run_wallclock.py tests/test_usage_pricing.py`
  → `280 passed, 5 warnings in 80.68s`
- S16 文档检查：`.env.example`、`docs/DEPLOYMENT.md`、`docs/DEPLOY_RUNBOOK.md`
  已记录 9 个配置默认值、413/429/503 错误契约、费用配额 preflight 和压测命令。

### 8.3 S14 容量压测证据

- 环境：Microsoft Windows 10 专业版；Intel Core i7-10710U（6 核 12 线程）；
  15.8GB RAM；Python 3.12.10。
- 配置：默认 `CHAT_GLOBAL_CONCURRENCY=8`、`CHAT_USER_CONCURRENCY=2`、
  `API_RATE_LIMIT_PER_MINUTE=120`；4 个用户 × 每用户 6 请求，
  假模型延迟 250ms，消息 200 字符。
- 命令：`python tools/capacity_probe.py --users 4 --requests-per-user 6 --model-delay 0.25 --message-length 200`
- 结果（PASS）：
  - requests=24，ok=8，429=16（全部 `concurrency_limit`），意外 5xx=0；
  - 吞吐 7.46 req/s，成功请求 p50=1490.3ms、p95=1533.2ms；
  - 并发槽峰值 global=8、user=2，结束后残留槽位=0；
  - 事件循环延迟 p95=31.7ms（门槛 ≤100ms）；总耗时 3.22s。
- 结论：事件循环延迟与槽位峰值均低于门槛，默认 8/2/120 不变。

### 8.4 全量回归

- 首轮全量：`3 failed, 2194 passed, 31 skipped, 7 warnings`（667.49s）。
  两个失败为新表未归类到 `tools/migrate_db.py` 迁移来源，已把
  `api_rate_limits`、`concurrency_slots` 加入 `STATE_TABLES` 与
  `TRANSIENT_TABLES`，并同步 PG 表数断言为 21；另一个为既有
  `test_ac5_concurrent_confirm_only_one_succeeds` 受限流中间件时序影响
  （单测循环 4/20 偶现两次 200，关闭限流 0/20）；已用 `threading.Barrier`
  保证两个确认请求真正并发进入，复测 20/20 通过。
- 修复后全量：`2197 passed, 31 skipped, 7 warnings in 648.50s (0:10:48)`。
- 警告仅为 ldap3 与 LangGraph 弃用提示。
