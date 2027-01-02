# PAP 架构基线

- 对应：PLAN P24.1 / 全局 96
- 基线：v0.105 行为，24.1 只补契约与文档，不改变业务协议
- 形态：FastAPI 模块化单体；浏览器与 API 同源；SQLite/PostgreSQL 双状态后端
- 全应用快照：89 个 path、96 个 HTTP operation（19 个路由模块 88 个，`server/main.py` 8 个）

## 1. 运行时拓扑

```text
web/chat、web/console
        │ 同源 HTTP / SSE / HttpOnly Cookie
        ▼
FastAPI app（server/main.py）
        │ server/routes/__init__.py 集中注册
        ▼
19 个资源路由 ──► server/webdeps.py 请求模型与身份依赖
        │
        ├─► server/agent/ ──► 模型网关、工具、会话检查点、模型准入
        ├─► server/orchestration/ ──► 多智能体编排与执行
        ├─► server/schedulers/ ──► 定时任务与后台工作
        ├─► server/packs/、server/pack_draft/ ──► 领域包与草稿
        ├─► server/db/（连接/事务原语）与 server/repositories/（领域 SQL）──► SQLite / PostgreSQL
        └─► KB / 文件 / 连接器 / 沙箱 / 精排 / 审计等适配模块
```

`server/main.py` 负责应用创建、中间件、少量页面与健康入口；lifespan 的启动/关闭/回滚编排在
`server/bootstrap/`（24.5 起，`main.py` 仅显式重导出 `lifespan` 与既有测试锚点）；路由不得反向导入它们。
数据访问自 24.6 起：`server/db/` 包（`errors`/`sql`/`schema`/`connection`/`transaction` + `__init__` 显式门面，
包内可补丁名经 `_pkg` 属性访问）负责连接/池、schema 注册表、方言翻译与 `transaction()`/`read()` 原语；
领域 SQL 在 `server/repositories/`（首参 `conn`，不做事务控制、不 commit/rollback/close），
业务模块拥有连接与事务生命周期；其余带 DDL 的模块暂未迁移，`translate_sql` 语义不变。
生产部署可由反向代理终止 TLS，但代理、高可用、共享存储和真实模型拓扑属于部署验收，不因本文档而视为已完成。

## 2. 公开路由清单

| 路由模块 | 责任 | 主要下游依赖 |
|---|---|---|
| `server/routes/auth.py` | 登录、注销、Cookie 与短期令牌 | `server/auth.py`、审计 |
| `server/routes/admin_users.py` | 用户、角色、部门与凭据管理 | `server/auth.py`、审计 |
| `server/routes/usage.py` | 用量、费用与统计查询 | `server/usage.py` |
| `server/routes/files.py` | 上传、产出、下载与删除 | 文件资产、ACL |
| `server/routes/sessions.py` | 会话列表、历史、归属与删除 | `server/sessions.py`、检查点 |
| `server/routes/kb.py` | 使用侧知识库、原文与消毒 | KB 检索、文件资产、ACL |
| `server/routes/kb_admin.py` | 知识库管理、索引、检索诊断与 ACL（薄路由：守卫/校验/状态码） | `server/kb_admin/`（用例层与存储/检索）、领域包 |
| `server/routes/approvals.py` | 审批列表、决议与人工重试 | `server/approval.py`、审批 worker |
| `server/routes/chat.py` | 聊天 SSE、会话归属与背压 | `server/agent/`、会话、准入 |
| `server/routes/memories.py` | 记忆查询、维护与合并 | 记忆存储 |
| `server/routes/orchestration_drafts.py` | 编排草稿与发布流程 | `server/orchestration/` |
| `server/routes/pack_drafts.py` | 领域包草稿、校验与发布 | `server/pack_draft/` |
| `server/routes/packs.py` | 领域包列表、启停与配置 | `server/packs/` |
| `server/routes/workflow_tasks.py` | 工作流任务查询与控制 | 编排执行、任务存储 |
| `server/routes/pack_market.py` | 包市场索引与安装流程 | 包市场、签名与审批 |
| `server/routes/connectors.py` | 企业连接器配置与测试 | 连接器注册与执行 |
| `server/routes/logs.py` | 日志与诊断查询 | 错误日志、审计 |
| `server/routes/schedules.py` | 定时任务定义与执行控制 | `server/schedulers/` |
| `server/routes/capacity_metrics.py` | 容量快照、阶段账本与 Prometheus 指标 | `server/capacity_metrics.py` |

详细字段与状态以 `docs/api/openapi.json` 为机器基线。24.1 详细建模 12 个核心操作，其余操作仍受路径、方法、状态、媒体类型和现有 schema 的兼容检查，不伪造完整领域模型。

## 3. 领域模块与依赖方向

| 模块 | 责任边界 |
|---|---|
| `server/contracts/` | 纯 Pydantic HTTP/SSE 契约；不得导入其他 `server` 运行模块 |
| `server/agent/` | 主对话图、流式事件、模型调用、压缩与运行时装配 |
| `server/orchestration/` | 多智能体编排、执行与恢复 |
| `server/schedulers/` | 调度、后台执行与告警 |
| `server/packs/` | 领域包解析、信任、加载与运行 |
| `server/pack_draft/` | 草稿生成、校验和发布边界 |
| `server/bootstrap/` | lifespan 分阶段启动（日志/集群/存储/配置告警/连接器/沙箱/Agent/后台 workers/采样）、失败回滚与正常关闭；不导入 `server.routes` 或 `server.main` |
| `server/kb_admin/` | 知识库管理包（`common`/`store`/`retrieval`/`acl`/`importer`/`scope`/`audit_trail`/`maintenance`）；包 `__init__` 显式重导出既有公开名与私有锚点，维护动作经包命名空间属性调用可补丁协作者 |
| `server/custom_tools.py` + `server/tool_import_guard.py`/`tool_scope_guard.py`/`tool_sandbox.py` | 自定义工具注册与专属域编排；import 白名单静态校验、包级 RBAC/知识库授权守卫、沙箱探测与执行模式分别拆到三个 `tool_*` 模块，`custom_tools` 静态重导出，沙箱协作者经 `custom_tools` 属性访问以保持 monkeypatch 锚点 |

允许的主要方向是“HTTP 路由 → 领域服务 → 存储/外部适配器”。契约包处于叶子位置，只依赖 Python 类型和 Pydantic。
24.5（v0.108）只做职责拆分与启动编排显式化：端点、schema、错误文案、审计口径与执行模式判定均不变。
既有 AST 门禁继续负责领域包无环与包结构；`tests/test_architecture_baseline_v24_1.py` 增加路由不反向导入主应用、契约包不依赖运行模块的检查。

## 4. 五条核心链路定位

| 链路 | 前端消费者 | HTTP/SSE 入口 | 领域与外部依赖 |
|---|---|---|---|
| 登录与身份 | `web/assets/chat/main.js`、`web/assets/console/main.js` | `/api/health`、`/api/auth/login`、`/api/auth/logout` | 认证中间件、`server/auth.py`、Cookie/CSRF |
| 聊天 | `web/assets/chat/main.js` | `POST /api/chat` | `server/agent/`、模型网关、检查点、会话锁与模型准入 |
| 知识库 | `web/assets/console/main.js` | `/api/kb/mine`、`/api/admin/kb`、检索预览 | KB 索引、文档 ACL、领域包、精排 |
| 审批 | 两个前端主模块 | `/api/approvals`、`/api/approve`、人工重试 | 审批存储、worker、审计与执行 fencing |
| 容量观测 | `web/assets/console/capacity.js` | `/api/admin/capacity/metrics` | 业务/模型准入、PG 池、调度、vLLM 指标与内存账本 |

前端实际读取字段及兼容规则见 `docs/api/COMPATIBILITY.md`。SSE 11 类事件及框架格式见 `server/contracts/chat.py`；生产 token 热路径不执行 Pydantic 校验，离线样本和流式集成测试负责逐事件验证。

## 5. 契约边界与已知限制

- 普通 dict 返回可使用 FastAPI `response_model`；直接返回 `JSONResponse` 的端点主要依靠 OpenAPI 声明和真实负载契约测试，不声称框架自动运行时校验。
- 已知稳定字段显式建模，模型 `extra="allow"` 保留现有扩展字段；动态卡片、工具参数、锚点和指标字典保留 `dict[str, Any]`。
- `GET /api/health` 保持公开/完整两种变体；登录继续同时返回兼容 token 并设置 HttpOnly Cookie。
- `GET /api/approvals` 的真实响应是 `{approvals: [...]}`；部分审批业务失败继续返回 HTTP 200 + `error`。
- 422 继续使用 FastAPI `detail`，管理端既有错误继续使用 `error`；本阶段不迁移 RFC 9457。

## 6. P24 阶段责任边界

| 阶段 | 负责 | 明确不在 24.1 实施 |
|---|---|---|
| 24.1 | 架构清单、12 个核心契约、全量 OpenAPI 基线与兼容 diff | 已完成本文档及自动测试范围 |
| 24.2 | Node LTS、Vue/TS/Vite、Vitest/Playwright 与离线构建基线 | 不安装前端框架、不引入 Node 生产运行时 |
| 24.3–24.4 | 控制台和聊天页垂直切片渐进迁移 | 不重写页面、不改变 SSE/RBAC/XSS 防线 |
| 24.5 | lifespan 启动装配、`kb_admin.py`/`custom_tools.py` 热点职责拆分 | 不按行数机械拆文件 |
| 24.6 | `server/db/` 连接、schema、SQL 翻译与 repository/事务边界 | 不全面 ORM 化，不改租约/fencing 语义 |
| 24.7 | 公开接口测试与六个动态 `_FacadeModule` 收敛 | 不在契约批夹带删除兼容层 |

后端继续采用 FastAPI 模块化单体，不拆微服务。P24 是可维护性治理，不替代真实模型质量、生产 preflight、灾备和 22.6 容量门禁。
