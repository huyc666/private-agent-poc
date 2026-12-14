# Spec — liveness/readiness 与流量治理（v0.65）

> 状态：**已实现并验收**（2026-12-14）。S1–S15 全部通过；S14 已完成
> 两节点共享 PG + 负载均衡真实演练。
> 来源：`docs/PLAN.md` 9.5，依赖 9.2（多节点调度安全）与 9.4（文件资产共享化）。

## 1. 背景与问题

v0.64 已提供最小 `GET /api/readiness`，只检查 State DB 与三个共享文件根；
`GET /api/health` 始终 200，并在依赖异常时返回 `degraded`。当前问题：

1. 没有独立的轻量 liveness，进程存活与业务依赖被混在同一条探针上。
2. readiness 未覆盖 Usage DB、Postgres checkpointer、模型、沙箱和关键 worker，
   节点可能在核心依赖不可用时仍被负载均衡转发流量。
3. 各检查串行执行且缺少总超时，慢依赖会拖住探针本身。
4. 缺少按部署形态裁剪的必检项：Mock 模式不应要求模型，memory checkpointer
   不应要求 Postgres，本地沙箱模式不应要求沙箱服务，纯 API 节点可关闭调度。
5. 探针响应尚未形成稳定的负载均衡契约，也缺少未认证信息最小化约束。

目标：提供可被负载均衡直接消费的 liveness/readiness 契约，关键依赖失效时
节点自动摘流，恢复后自动接流；可选观测服务不得影响主链路。

## 2. 目标与非目标

### 2.1 目标

- 新增免认证、无业务依赖的 `GET /api/liveness`，只表达进程/事件循环可服务。
- 扩展 `GET /api/readiness`：并发检查 State DB、Usage DB、Postgres
  checkpointer、共享文件根、模型、沙箱、调度 worker 与审批 worker。
- 必检项由**现有有效配置**推导，不新增部署 profile：
  - `MOCK_LLM=true` 时模型检查为 `disabled`，非必检；
  - `CHECKPOINTER=memory` 时 checkpointer 检查为 `disabled`，非必检；
  - 沙箱仅在有效执行模式要求沙箱时必检；
  - `SCHEDULER_ENABLED=false` 时调度 worker 非必检；
  - `multi_worker()` 下调度 worker 未启动视为必检失败（该部署形态应显式关闭调度）。
- 任一必检项失败或超时，readiness 返回 503；全部必检项通过返回 200。
- 每个检查有短超时，readiness 有总超时；探针不得无限等待。
- 未认证响应只包含固定检查名与固定状态枚举，不泄露 URL、路径、模型名、
  凭据、异常文本或堆栈。
- Langfuse 等可选观测服务不进入必检项；其不可用不得让 readiness 失败。
- 文档化负载均衡探针契约，并保留真实断库、模型不可用、worker 停止/恢复演练证据。

### 2.2 非目标

- 不自动重启进程、不自动修复依赖、不实现熔断/限流（PLAN 9.7）。
- 不修改 `/api/health` 的既有语义：始终 200，未认证最小响应，认证后返回详细信息。
- 不在本项内引入新的负载均衡组件或改写现有部署拓扑。
- 不检查 LDAP、MCP、连接器和 Langfuse；这些不属于本轮关键请求链路。
- 不把 readiness 用作进程重启探针；进程重启只看 liveness。

## 3. 现状与影响面

| 组件 | 现状 | 本项影响 |
|---|---|---|
| `server/main.py` 认证中间件 | 白名单含 `/api/health`、`/api/readiness`、`/api/auth/login`；先解析身份再判断路径 | liveness/readiness 在身份解析前直接放行，避免探针被认证 DB 拖慢 |
| `GET /api/liveness` | 不存在 | 新增，固定 200 最小响应 |
| `GET /api/readiness` | 串行检查 State DB + 文件根；响应 `status/file_assets/database` | 改为并发、分项、带总超时；新增 `checks`，保留 `status` 与 `file_assets` |
| `server/db.py` | `probe(database)` 仅支持 `state/usage` | 新增按 Postgres URL 的短连接探测，供 checkpointer 使用 |
| `server/schedulers.py` | `_LOOP_TASK` 私有，无运行状态接口 | 新增 `is_running()` |
| `server/approval_worker.py` | `_loop_task` 私有，无运行状态接口 | 新增 `is_running()` |
| `server/custom_tools.py` | `_sandbox_up()` 带 5 秒缓存 | 暴露可绕过缓存的 readiness 探测入口 |
| `server/agent.py` | 真实模式创建 `ChatOpenAI`，无探活 | 模型探活放在 readiness 模块，不改变 Agent 装配 |
| `server/config.py` | 无探针超时配置 | 新增 `READINESS_CHECK_TIMEOUT`、`READINESS_TOTAL_TIMEOUT`、`LLM_READINESS_URL` |
| `tests/test_file_assets_shared.py:243-271` | 精确断言 v0.64 readiness 响应体 | 同步更新为校验状态码、`status`、`file_assets` 与 `checks` |
| `docs/DEPLOYMENT.md` | 只描述共享目录与 readiness | 增加负载均衡探针契约入口 |

## 4. 关键决策

| ID | 决策 | 理由与被否方案 |
|---|---|---|
| D1 | 不新增 `READINESS_PROFILE`，必检项由现有有效配置推导 | 避免部署多一套开关；现有 `MOCK_LLM/CHECKPOINTER/SANDBOX/CUSTOM_TOOLS_EXEC/SCHEDULER_ENABLED` 已完整表达形态。 |
| D2 | liveness 与 readiness 在认证中间件最前直接放行 | 探针不应因 Cookie/DB 身份解析失败而误判；两者都不返回用户数据，提前放行不扩大权限面。 |
| D3 | liveness 永远只做进程级判断 | liveness 失败会触发重启，不能因 DB/模型短暂抖动重启整节点。 |
| D4 | readiness 必检项失败返回 503，响应仍为 JSON | 负载均衡只需看状态码；运维可读 `checks` 定位。 |
| D5 | 响应使用固定 `checks` 字典，保留顶层 `status` 与 `file_assets` | `checks` 是新契约；保留 `file_assets` 兼容 v0.64 已接入的脚本。不返回 `database` 旧字段，避免形成第二套状态源。 |
| D6 | 检查状态固定为 `ok/unavailable/disabled`，超时归入 `unavailable` | 枚举稳定、信息最小；不对外区分 DNS/连接拒绝/认证失败/超时等内部原因。 |
| D7 | 每个检查独立超时，整体再设总超时 | 单依赖慢不拖垮整个探针；总超时兜底异常线程/网络。 |
| D8 | 网络探针不缓存结果 | readiness 要反映当前可接流状态；负载均衡周期通常 3–10 秒，探测频率可接受。 |
| D9 | 模型探活默认请求 `{LLM_BASE_URL}/models`，可用 `LLM_READINESS_URL` 覆盖（已批准） | OpenAI 兼容端点普遍支持；覆盖项兼容不实现 `/models` 的网关。只验证 HTTP 2xx，不请求推理。 |
| D10 | 沙箱只在有效执行模式为 `sandbox` 时必检 | `local` 明确不使用沙箱；`auto` 的本地回退是开发行为，不应在生产 readiness 中强制沙箱。 |
| D11 | 调度 worker 在 `SCHEDULER_ENABLED=true` 时必检，审批 worker 始终必检；多 worker 且开启调度时 fail-closed 503（已批准） | 调度关闭是显式选择；审批执行器承担批准后恢复，缺失会导致业务承诺失效。多 worker 与进程内单例调度器不兼容，需显式拆分角色。 |
| D12 | worker 检查只判断后台任务是否仍存活 | 避免把长审批执行误判为 worker 停止；worker 内部异常已有日志与下一轮重试，任务退出才视为不可用。 |
| D13 | Langfuse 不纳入 readiness | 可观测服务不可用不得摘掉主业务节点，符合 PLAN 9.5 约束。 |

## 5. 技术方案

### 5.1 接口契约

#### `GET /api/liveness`

- 认证：无。
- 依赖：无；不查 DB、不读文件、不访问模型/沙箱。
- 成功：`200 {"status":"alive"}`。
- 响应头：`Cache-Control: no-store`。
- 用途：容器/进程重启探针。只要事件循环还能处理请求即为 200。

#### `GET /api/readiness`

- 认证：无。
- 成功：全部必检项 `ok` 时 `200`。
- 失败：任一必检项 `unavailable`，或总超时，返回 `503`。
- 响应头：`Cache-Control: no-store`。
- 响应体：

```json
{
  "status": "ready",
  "file_assets": "ok",
  "checks": {
    "state_db": {"required": true, "status": "ok"},
    "usage_db": {"required": true, "status": "ok"},
    "checkpointer": {"required": false, "status": "disabled"},
    "file_assets": {"required": true, "status": "ok"},
    "model": {"required": false, "status": "disabled"},
    "sandbox": {"required": false, "status": "disabled"},
    "scheduler": {"required": true, "status": "ok"},
    "approval_worker": {"required": true, "status": "ok"}
  }
}
```

- `status` 仅 `ready/not_ready`；单项 `status` 仅 `ok/unavailable/disabled`。
- `required=false` 且 `unavailable` 不影响整体 200，例如 `auto` 模式下沙箱不可达。
- 顶层 `file_assets` 保留 v0.64 语义：`ok` 或首个异常根前缀；它同时反映在
  `checks.file_assets`。
- 不返回物理路径、数据库 URL、模型名、`LLM_BASE_URL`、`SANDBOX_URL`、
  异常消息或堆栈。

### 5.2 检查清单与适用形态

| 检查 | 必检条件 | 探测方式 | 超时 |
|---|---|---|---|
| `state_db` | 始终 | `db.probe("state")` | `READINESS_CHECK_TIMEOUT` |
| `usage_db` | 始终 | `db.probe("usage")` | `READINESS_CHECK_TIMEOUT` |
| `checkpointer` | `CHECKPOINTER=postgres` | 新增长连接 `SELECT 1` 到 `DATABASE_URL` | `READINESS_CHECK_TIMEOUT` |
| `file_assets` | 始终 | `file_assets.check_roots()` | `READINESS_CHECK_TIMEOUT` |
| `model` | `MOCK_LLM=false` | `GET LLM_READINESS_URL`（默认 `{LLM_BASE_URL}/models`），带 Bearer；HTTP 2xx 为 ok | `READINESS_CHECK_TIMEOUT` |
| `sandbox` | `custom_tools.exec_mode() == "sandbox"` | `GET {SANDBOX_URL}/health`，HTTP 200 为 ok；空 URL 为 unavailable | `READINESS_CHECK_TIMEOUT` |
| `scheduler` | `SCHEDULER_ENABLED=true` | `schedulers.is_running()` | 无网络 |
| `approval_worker` | 始终 | `approval_worker.is_running()` | 无网络 |

说明：

- `CHECKPOINTER=memory` 时 checkpointer 为 `disabled`、`required=false`。
- `MOCK_LLM=true` 时模型为 `disabled`、`required=false`。
- `CUSTOM_TOOLS_EXEC=local` 或 `auto`（未要求沙箱）时沙箱为 `disabled` 或
  非必检；只有有效模式 `sandbox` 时失败才影响整体。
- `SCHEDULER_ENABLED=false` 时调度 worker 为 `disabled`、`required=false`。
- 启动时 `instance.register()` 失败会 fail-closed 关闭调度/审批 worker：
  此时对应必检项为 `unavailable`，readiness 503。
- `WEB_CONCURRENCY>1` 且 `SCHEDULER_ENABLED=true` 时调度循环按现有逻辑拒启，
  readiness 将 503；部署应改为单进程或显式关闭调度，符合现有 fail-closed 约束。

### 5.3 执行模型

1. 计算检查清单（纯配置判断，无 I/O）。
2. 用 `asyncio.to_thread` 并发执行同步探测，用 `asyncio.wait_for` 包裹单项超时。
3. 用 `asyncio.wait_for(asyncio.gather(...), READINESS_TOTAL_TIMEOUT)` 兜底总超时。
4. 超时或异常统一映射为 `unavailable`，日志记录检查名与异常类型，不回传细节。
5. 汇总：所有 `required=true` 的检查均为 `ok` 时 200，否则 503。

默认值：

- `READINESS_CHECK_TIMEOUT=2.0`
- `READINESS_TOTAL_TIMEOUT=5.0`
- `LLM_READINESS_URL` 为空，默认派生 `LLM_BASE_URL + "/models"`

### 5.4 认证中间件

在 `auth_middleware` 解析 Bearer/Cookie/SSO 头之前判断路径：

```text
/api/liveness、/api/readiness -> 直接 call_next，request.state.user = None
```

原因：LB 探针不带凭据；提前放行可避免残留 Cookie 触发认证 DB 查询，使
readiness 的依赖面保持可控。两接口均不读取用户身份、不返回用户数据。

### 5.5 代码组织

- 新增 `server/readiness.py`：
  - 固定检查名 `CHECK_NAMES`；
  - 各依赖的短探测函数；
  - `snapshot()` 计算适用形态、并发执行并汇总状态码与响应体。
- `server/db.py` 新增 `probe_postgres(url: str, timeout: float = 2.0) -> bool`。
- `server/schedulers.py`、`server/approval_worker.py` 各新增只读 `is_running()`。
- `server/custom_tools.py` 新增 `sandbox_reachable(force: bool = False)`，
  readiness 使用 `force=True` 避免 5 秒缓存延迟恢复。
- `server/main.py` 只保留端点声明与中间件早放行，避免继续膨胀。

### 5.6 兼容与回滚

- `/api/health` 不改行为、不改字段。
- readiness 顶层 `status` 与 `file_assets` 保留；新增 `checks`。v0.64 的精确
  响应体测试需同步更新。
- 不再返回旧 `database` 字段；仓库内无消费方。若外部脚本依赖，应改用
  `checks.state_db.status`。
- 回滚只需移除新端点与 `checks`，保留 v0.64 readiness 实现；无数据库迁移、
  无持久化格式变化。

## 6. 验收 ledger

> 2026-12-14：红测试首次 **18 failed**，实现后 S1–S12 所属测试文件
> **18 passed**；全量 **2165 passed / 30 skipped**。

| ID | 验收标准 | 验证方式 | 证据 | 状态 |
|---|---|---|---|---|
| S1 | 未认证 `GET /api/liveness` 返回 200 `{"status":"alive"}`；state/usage DB、文件根、模型、沙箱全部不可用时仍 200 | 自动化：monkeypatch 所有依赖为失败；断言响应体仅含 `status` | `tests/test_health_readiness_v065.py`；`no-store` 与最小响应体实测 | 通过 |
| S2 | 全部必检项通过时 readiness 返回 200，`status=ready`，`checks` 含 8 个固定检查名且无敏感字段 | 自动化：默认 Mock/SQLite/memory 环境请求 readiness | 同文件；本地 uvicorn 7101 实测 200 与 8 项固定字段 | 通过 |
| S3 | State DB 不可用时 readiness 503，`checks.state_db.status=unavailable`，不返回路径/异常文本 | 自动化：monkeypatch `db.probe` 按库名失败 | `tests/test_health_readiness_v065.py` | 通过 |
| S4 | Usage DB 不可用时 readiness 503，`checks.usage_db.status=unavailable` | 自动化：仅 usage 探测失败 | `tests/test_health_readiness_v065.py` | 通过 |
| S5 | 共享文件根缺失时 readiness 503，`file_assets` 为首个异常根，`checks.file_assets` 同步 unavailable | 自动化：临时移除 uploads 根并恢复 | `tests/test_health_readiness_v065.py`、`tests/test_file_assets_shared.py` | 通过 |
| S6 | `CHECKPOINTER=postgres` 且 checkpointer 库不可用时 readiness 503；`memory` 时该项 `disabled` 且不影响 200 | 自动化：monkeypatch `db.probe_postgres` 与配置；两种形态各测一次 | `tests/test_health_readiness_v065.py` | 通过 |
| S7 | `MOCK_LLM=false` 且模型探测非 2xx/连接失败时 readiness 503；`MOCK_LLM=true` 时该项 `disabled` 且不影响 200 | 自动化：monkeypatch 模型 HTTP 探测；两种形态各测一次 | `tests/test_health_readiness_v065.py` | 通过 |
| S8 | 有效执行模式为 `sandbox` 且沙箱不可达时 readiness 503；`local` 时沙箱 `disabled`；`auto` 回退不摘流 | 自动化：monkeypatch `exec_mode_config`/`sandbox_reachable` 三形态 | `tests/test_health_readiness_v065.py` | 通过 |
| S9 | 调度 worker 停止且 `SCHEDULER_ENABLED=true` 时 readiness 503；审批 worker 停止时 readiness 503；重新启动后恢复 200 | 自动化：直接控制 `_LOOP_TASK`/`_loop_task` 状态，或调用 stop/start | `tests/test_health_readiness_v065.py`；`is_running()` 单元覆盖 | 通过 |
| S10 | 任一探测阻塞超过单项/总超时时，readiness 在总超时附近返回 503，不无限挂起 | 自动化：用 sleep 探针 + 缩短超时；断言耗时上界 | `tests/test_health_readiness_v065.py` | 通过 |
| S11 | 未认证 readiness 响应只含约定字段与固定枚举，不出现 URL、物理路径、模型名、凭据、异常文本 | 自动化：断言 JSON 键集合与字符串；故障场景重复断言 | `tests/test_health_readiness_v065.py` | 通过 |
| S12 | Langfuse 未启用/不可达时 readiness 仍 200；telemetry 不在 `checks` 中 | 自动化：monkeypatch telemetry 客户端失败 | `tests/test_health_readiness_v065.py` | 通过 |
| S13 | 负载均衡契约文档可执行：明确 liveness/readiness 周期、阈值、超时、认证要求及 200/503 语义 | 文档评审：`docs/HEALTH_READINESS.md` + `docs/DEPLOYMENT.md` 链接 | `docs/HEALTH_READINESS.md`、`docs/DEPLOYMENT.md` 步骤 5d | 通过 |
| S14 | 两节点共享 PG 环境真实演练：停 State DB、模型端点、审批 worker 后对应节点 readiness 503 且 LB 摘流；恢复后自动 200 并重新接流；另一节点在单节点故障期间持续服务 | 手工演练：记录命令、时间线、LB 后端状态、恢复结果 | 2026-12-14 两节点 + 真实 LB 演练：State DB/模型全局故障均双节点 503 并摘流，恢复后接流；停 app1 审批 worker 时 app1 503、app2 持续 200，LB 仅转发 app2；恢复后双节点接流 | 通过 |
| S15 | `/api/health` 回归：未认证仍 200 且最小字段不变；依赖故障不产生 5xx | 既有 `tests/test_reliability_v060.py`、`tests/test_main_api.py` | 全量回归覆盖；`tests/test_health_readiness_v065.py` 另断言 health 不因 readiness 故障 5xx | 通过 |

## 7. 实施顺序

1. 用户批准本 spec。
2. 先写失败测试：liveness、readiness 新契约、各必检项、超时、信息最小化、
   health 回归。
3. 实现 `server/readiness.py`、`db.probe_postgres`、worker `is_running()`、
   sandbox 探测入口与端点/中间件改动。
4. 更新 v0.64 精确 readiness 断言及相关文档。
5. 定向测试：readiness/liveness、文件资产、可靠性、主 API、调度、审批 worker。
6. 本地真实演练：停 State DB、停模型端口、停审批 worker，观察 503/恢复。
7. 两节点 LB 演练并记录证据。
8. 全量回归；更新 `docs/HANDOFF.md` 与版本记录。

## 8. 验证记录

### 2026-12-14 用户批准

- 多 worker（`WEB_CONCURRENCY>1`）且 `SCHEDULER_ENABLED=true`：按 fail-closed
  让 readiness 返回 503，部署需显式关闭调度或使用单进程调度节点。
- 真实模式模型探活默认请求 `{LLM_BASE_URL}/models`，允许
  `LLM_READINESS_URL` 覆盖为网关健康端点。

### 2026-12-14 红测试

- 首次运行 `python -m pytest tests/test_health_readiness_v065.py -q`
  → **18 failed**：`/api/liveness` 不存在、readiness 无 `checks`、
  Usage/checkpointer/model/sandbox/worker 未检查、无总超时。
- 测试侧仅修正 `config.LANGFUSE_ENABLED` 不存在导致的 monkeypatch 写法
  （`raising=False`），产品代码未为让测试变绿而放宽契约。

### 2026-12-14 实现与定向验证

- `tests/test_health_readiness_v065.py` → **18 passed**。
- readiness/liveness + 文件资产 + usage/health + auth/cookie +
  approval worker 定向组合 → **114 passed**。
- 本地真实 uvicorn（7101，Mock/SQLite/memory、调度关闭）：
  - `GET /api/liveness` → 200 `{"status":"alive"}`，`Cache-Control: no-store`；
  - `GET /api/readiness` → 200 `status=ready`，8 项 `checks` 固定字段，
    `checkpointer/model/scheduler` 为 `disabled`，`state_db/usage_db/
    file_assets/approval_worker` 为 `ok`，无路径或连接串。

### 2026-12-14 全量回归

```text
python -m pytest -q
2165 passed, 30 skipped, 4 warnings in 938.86s (0:15:38)
```

警告仍仅为 ldap3 与 LangGraph 弃用提示。全量覆盖 S1–S13、S15；
S14 由下节真实演练覆盖。

### 2026-12-14 S14 两节点 LB 演练

环境：`pap-replica:local` 两个应用节点 `app1:7201`、`app2:7202`，共享
`pap-replica-pg`（PostgreSQL）；活动健康检查反向代理 `LB:7300` 每秒探测
`/api/readiness`，仅转发健康节点。两节点配置 `CHECKPOINTER=postgres`、
`MOCK_LLM=false`、`SCHEDULER_ENABLED=true`、`CUSTOM_TOOLS_EXEC=local`。

- 初始：两节点 readiness 200，8 项 checks 全通过；`/__lb/status` 为
  `{"app1":true,"app2":true}`。
- 停 State DB：两节点 readiness 503，`state_db/usage_db/checkpointer`
  均为 `unavailable`；LB 后端状态变为两节点 false，LB 返回 503。
- 恢复 State DB：两节点 readiness 自动恢复 200，LB 恢复转发
  （实测 `X-S14-Backend: app1`）。
- 停模型端点：两节点 readiness 503，`model=unavailable`；LB 两节点
  false 并返回 503。重启 fake LLM 后两节点自动恢复 200。
- 停 app1 审批 worker：app1 readiness 503，仅
  `approval_worker=unavailable`；app2 仍 200 且所有 checks 正常。
  LB 状态为 `{"app1":false,"app2":true}`，连续 4 次请求均
  `200 / X-S14-Backend: app2`，单节点故障期间服务未中断。
- 重启 app1 审批 worker：app1 恢复 200，LB 状态恢复两节点 true。

演练响应均为最小字段，无 URL、路径、模型名、凭据或异常文本。
