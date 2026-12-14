# Spec — 高复杂度模块治理（v0.68）

> 状态：**已批准**（2026-12-14）。来源：`docs/PLAN.md` 9.8。
> 依赖：9.2（多节点调度安全）与 9.7（容量、超时与配额治理）均已完成。

## 1. 背景与问题

PLAN 9.8 要求在**不夹带行为变更**的前提下，按职责拆分高复杂度模块，先补
模块边界与契约测试，再小步迁移，收口循环依赖与重复状态。当前基线：

| 文件 | 行数 | 主要混杂职责 |
|---|---:|---|
| `server/orchestration.py` | 3241 | 定义校验/加载、附件裁剪、人工节点、工具装配与守卫、步骤执行、实例/进度、触发运行、文档生成草稿与确认 |
| `server/schedulers.py` | 1111 | 建表、调度 CRUD、触发尝试、租约/心跳/恢复、任务执行、上传事件、后台循环生命周期 |
| `server/agent.py` | 979 | MCP 加载、图构建与热重载、checkpointer 生命周期、进程内会话锁/压缩缓存、摘要、SSE 流式编排 |
| `web/index.html` | 2402 | 聊天页 HTML + 内联 CSS + 内联业务 JS |
| `web/console.html` | 3988 | 管理台 HTML + 内联 CSS + 内联业务 JS |

具体问题：

1. **职责边界不清**：`orchestration.py` 同时承担定义、执行、持久化、草稿生成四类
   变化原因；`schedulers.py` 同时包含 SQL 存取、租约算法和事件循环生命周期；
   `agent.py` 同时拥有运行图、存储生命周期和流协议。
2. **循环依赖靠延迟导入维持**：`agent` 模块级导入 `connectors`，`connectors.py:434/506`
   在函数内导入 `agent`；`approval_worker.py:169` 也延迟导入 `agent`。导入顺序与
   测试 monkeypatch 面因此变得脆弱。
3. **可变状态分散**：`orchestration.py` 有工具缓存、人工任务表、草稿锁等模块级
   状态，`schedulers.py` 有 `_TASKS`/`_LOOP_TASK`，`agent.py` 有
   `_session_locks`/`_compact_cache`，`approval_worker.py` 有 `_ACTIVE_RESUMES`；
   同一运行期概念缺少唯一属主，测试只能直接改内部变量。
4. **前端无法分工演进**：样式、请求封装、鉴权、SSE 解析、会话/审批/面板逻辑全部
   挤在单个 HTML 文件中，修改局部功能必须触碰数千行文件。
5. **缺少边界护栏**：没有自动化测试约束目标模块的导入方向、兼容导出、SSE 事件
   序列和静态资源白名单，后续改动容易重新引入耦合。

## 2. 目标与非目标

### 2.1 目标

- 把 `orchestration.py`、`schedulers.py`、`agent.py` 拆成按职责组织的包，同时保留
  原导入路径作为薄 facade，既有调用方无需改写。
- 消除 `agent` ↔ `connectors` 的循环导入；把连接器入站对话编排放到上层入口模块，
  使工具提供者不反向依赖 Agent 运行时。
- 为每类进程级可变状态指定唯一属主；保留 `server.state.STATE` 作为图、模型、
  checkpointer 与工具清单的唯一运行时状态容器。
- 把 `index.html` 与 `console.html` 的内联 CSS/JS 拆成无需构建链的原生静态资源，
  通过白名单路由提供，页面 DOM 标识、交互和接口调用保持不变。
- 先建立自动化边界与契约测试，再分阶段迁移；每个阶段独立可回滚，最终全量回归
  与真实启动冒烟通过。

### 2.2 非目标

- 不改变任何 HTTP 路径、请求/响应字段、状态码、SSE 事件类型/顺序/负载、错误文案、
  审计/用量记账语义、RBAC 判定、并发/配额/超时阈值。
- 不改变数据库表结构、迁移编号、配置项默认值、`.env` 契约或部署拓扑。
- 不改写编排/调度/对话的业务算法；不引入新框架、打包器、Node 运行时或新依赖。
- 不做全仓库分层重写；`main.py` 的路由拆分已在编码规范批 4 完成，本轮只迁移
  目标模块及相关导入点。
- 不改变前端视觉、文案和 DOM 结构；不新增页面功能。
- 不接受“仅测试全绿”替代真实启动验收；本项仍须执行 Web 启动冒烟。

## 3. 现状与影响面

| 组件 | 现状 | 本项影响 |
|---|---|---|
| `server/orchestration.py` | 单文件 3241 行；外部按 `orchestration.<name>` 调用 | 变为 `server/orchestration/` 包，`__init__.py` 重导出全部既有公开符号与测试用常量 |
| `server/schedulers.py` | 单文件 1111 行；`main`/`readiness`/`tools_admin`/`files` 调用公开函数 | 变为 `server/schedulers/` 包，保持同名导出；循环与任务集合由单一运行时对象持有 |
| `server/agent.py` | 单文件 979 行；调用方使用 `stream_reply`、`session_lock`、`STATE` 等 | 变为 `server/agent/` 包，facade 保持同名导出及 monkeypatch 接缝 |
| `server/connectors.py` | 工具定义 + 入站对话编排混在同一文件，函数内导入 `agent` | 保留连接器存取/验签/工具构建；入站对话迁到 `server/inbound_chat.py` |
| `server/approval_worker.py` | 函数内导入 `agent` | 改为导入对话执行层的稳定入口，不依赖 `agent` facade |
| `server/main.py`、`server/routes/*` | 路由已按资源域拆分；`main.py:483` 仍延迟导入 `routes.register` | 不重排路由；仅补静态资源白名单路由与测试 |
| `web/index.html`、`web/console.html` | 内联 CSS/JS 单文件 | HTML 变页面壳，CSS/JS 迁到 `web/assets/`，行为与 DOM 标识不变 |
| 测试 | 大量直接引用 `agent.*`、`schedulers.*`、`orchestration.*` 并 monkeypatch 内部接缝 | 旧路径保持有效；新增边界测试固化导入方向与兼容面 |

## 4. 关键决策

| ID | 决策 | 理由与被否方案 |
|---|---|---|
| D1 | 采用“包 + 薄 facade”的渐进拆分：`server/orchestration/`、`server/schedulers/`、`server/agent/` 的 `__init__.py` 只做重导出与稳定入口，不承载业务逻辑 | 保持外部调用方、路由和既有测试不变，便于逐阶段回滚；否决一次性改全部调用路径（变更面过大，无法证明行为不变）。 |
| D2 | facade 之外的子模块不得反向导入 facade；依赖只能自上而下 | 防止包内形成新的循环。边界测试用 AST 检查目标包内所有 `import`/`from`（包括函数内导入），不允许以延迟导入规避层级。 |
| D3 | `orchestration` 按变化原因拆为：`constants.py`（白名单/限制/提示词常量）、`definitions.py`（哈希/校验/加载/保存/解析/参数模板）、`attachments.py`、`human_tasks.py`、`tools.py`（工具发现/角色过滤/执行守卫）、`instances.py`（建表/实例行/进度/流查询）、`execution.py`（步骤/并行/ReAct 执行）、`runners.py`（运行与触发入口）、`drafts.py`（草稿生成/确认/丢弃） | 定义、执行、持久化、草稿生成可独立审查与测试；人工任务与附件是独立低层能力。否决只按文件长度机械三等分（变化原因仍混杂）。 |
| D4 | `schedulers` 拆为：`schema.py`（连接/建表/列补齐）、`store.py`（调度与尝试查询/CRUD）、`claims.py`（领取/租约/心跳/释放/过期恢复）、`executor.py`（`execute_job`/派发/上传事件）、`runtime.py`（后台循环/启动停止/运行态） | SQL 事务与租约算法分离，租约和防重语义可独立测试；循环与任务集合只由 `runtime` 拥有。否决把 `process_due` 留在 CRUD 中（会把调度策略和事务细节重新耦合）。 |
| D5 | `agent` 拆为：`runtime.py`（MCP/工具装配/图构建与热重载）、`checkpointer.py`（`FencedCheckpointer` 与 PG/Memory 生命周期）、`state.py`（进程内会话锁、压缩缓存、摘要辅助）、`compaction.py`（上下文压缩）、`streaming.py`（SSE 事件与 `stream_reply`） | 存储生命周期、模型图、流协议可分别测试；`STATE` 仍归 `server/state.py` 所有。否决把全部可变状态塞进 `AppState`（会把锁与缓存生命周期扩大到全局状态，增加回归风险）。 |
| D6 | 将连接器入站对话编排从 `server/connectors.py` 移到新 `server/inbound_chat.py`；`connectors.py` 只保留连接器存取、签名校验、回调与工具定义，不再导入 `agent` | 依赖方向变为 `routes -> inbound_chat -> agent/connectors`、`agent -> connectors`，单向无环；否决继续用函数内延迟导入掩盖循环。`approval_worker` 改为依赖 `agent.streaming` 与状态模块，不依赖整个 facade。 |
| D7 | 可变状态单一属主：`server/state.py` 的 `STATE` 只承载图/模型/checkpointer/工具清单；会话锁与压缩缓存归 `server/agent/state.py`；调度循环与任务表归 `server/schedulers/runtime.py`；编排缓存/人工任务/草稿锁归各自子模块 | 每类状态只有一个读写入口，减少重复镜像；模块级缓存保留但有明确属主，并提供测试用清理函数。否决引入全局容器注册表（过度设计且增加隐式耦合）。 |
| D8 | 旧导入路径与 monkeypatch 接缝视为兼容契约：`agent.stream_reply`、`agent.maybe_reload_custom_tools`、`agent.prepare_compaction`、`agent.session_lock`、`agent._rebuild_graph`、`agent.STATE`、`schedulers._connect`、`schedulers._TASKS`、`schedulers._LOOP_TASK`、`orchestration.STATE` 等在 v0.68 仍可直接引用并生效 | 现有 50+ 处测试及运行期调用依赖这些名字；迁移期保持兼容比批量改测试更能暴露行为漂移。实现必须由契约测试证明“改 facade 属性会影响实际执行路径”，不能只做同名但失效的别名。 |
| D9 | 前端采用原生 ES Modules，不引入构建链：`web/assets/chat/` 与 `web/assets/console/` 按 `api.js`、`auth.js`、`sse.js`、各业务面板拆分；样式拆到同名目录的 `*.css` | 部署环境无 Node 构建要求；浏览器原生支持模块与 `defer` 语义，文件可直接审查。否决引入 Vite/Webpack（新增供应链与构建复杂度，超出 9.8）。 |
| D10 | 前端资源经显式白名单路由 `GET /assets/{path:path}` 提供，只允许 `web/assets/` 下 `.js`/`.css` 常规文件；拒绝 `..`、未知后缀、目录符号链接逃逸和目录列举，未知路径 404 | 不能把整个 `web/` 变成公开文件服务；避免静态路由引入路径穿越。`/`、`/console`、`/tokens.css` 既有行为不变。 |
| D11 | 先写边界测试与行为契约测试，确认它们对旧实现通过（契约基线），再按 `orchestration` → `schedulers` → `agent/cycles` → 前端顺序迁移；每步运行对应定向回归，最后全量回归 | PLAN 要求“先补模块边界与契约测试，再小步迁移”。契约先行可区分“重构等价”与“顺手改行为”；步骤间可独立回滚。 |
| D12 | 本轮只做等价迁移，不修复迁移中顺带发现的行为缺陷；发现问题记录到 `docs/HANDOFF.md` 或后续 spec | 9.8 的验收前提是行为不变；夹带修复会让回归失败无法归因，违反 PLAN 原文。 |
| D13 | 行为契约覆盖：聊天 SSE 事件类型/关键字段/顺序、审批续跑、连接器入站、编排步骤进度、会话删除/租约释放、健康/就绪探针响应结构、管理 API 状态码与错误码 | 仅比对函数返回值不足以证明流式链路不变；以真实 TestClient/异步事件序列固化关键可观察行为。 |
| D14 | 版本与文档：完成后发布 **v0.68**，在 `docs/HANDOFF.md` 记录新目录结构、兼容层移除条件与验证结果；本轮不删除任何旧 facade | 兼容层至少保留一个版本，避免外部脚本或运维导入路径立即失效；后续版本再评估收口。 |

## 5. 技术方案

### 5.1 目标目录结构

```text
server/orchestration/
  __init__.py        # 兼容导出，无业务逻辑
  constants.py
  definitions.py
  attachments.py
  human_tasks.py
  tools.py
  instances.py
  execution.py
  runners.py
  drafts.py

server/schedulers/
  __init__.py        # 兼容导出
  schema.py
  store.py
  claims.py
  executor.py
  runtime.py

server/agent/
  __init__.py        # 兼容导出
  runtime.py
  checkpointer.py
  state.py
  compaction.py
  streaming.py

server/inbound_chat.py   # 连接器入站对话编排（自 connectors.py 迁出）

web/assets/chat/
  main.js, api.js, auth.js, sse.js, sessions.js, approvals.js, panels.js, chat.css
web/assets/console/
  main.js, api.js, users.js, packs.js, usage.js, logs.js, console.css
```

具体子文件可按实现时的共变关系微调，但必须满足：

- 每个文件只有一个主要变化原因，单文件建议控制在约 500 行以内；`drafts.py`、
  `execution.py` 等允许略高，但不得把多个大职责重新合并。
- `__init__.py` 不定义业务常量、不连接数据库、不注册副作用；只重导出稳定 API。
- 包内依赖方向固定，AST 边界测试检查（含延迟导入）。

### 5.2 导入方向与循环消除

目标依赖链（箭头表示“被导入”）：

```text
routes/tools_admin/main/approval_worker/inbound_chat
    -> agent.streaming / agent.runtime / agent.checkpointer
    -> agent.state / compaction / connectors
    -> server.state / session_lock / db / config / ...
```

- `connectors.py` 不再导入 `agent` 的任何模块；连接器工具注册与入站入口都由上层
  装配。`agent.runtime` 可以导入 `connectors` 构建工具，方向单向。
- `approval_worker.py` 不再依赖 `agent` facade；它导入 `agent.streaming`、
  `agent.state` 与会话锁模块。
- `agent` 包内 `streaming` 不导入 `runtime`；需要热重载/压缩的钩子通过
  `agent.state` 的稳定函数或显式回调注入，避免 `runtime -> connectors` 与
  `connectors -> streaming` 形成新环。
- 所有目标模块（含函数体内 import）做 AST 环检测；禁止为了绕环增加函数内导入。

### 5.3 兼容层与测试接缝

`server/orchestration/__init__.py`、`server/schedulers/__init__.py`、
`server/agent/__init__.py` 重导出旧模块的全部既有公开名（函数、类、常量）以及
测试直接引用的内部名。对于 monkeypatch 高频接缝：

- `agent.stream_reply`、`agent.maybe_reload_custom_tools`、`agent.prepare_compaction`、
  `agent.session_lock`、`agent._rebuild_graph`：facade 必须把属性查找转发到实际
  调用点，使 `monkeypatch.setattr(agent, "...")` 对路由、审批 worker、连接器入站
  真实生效。
- `schedulers._connect`、`schedulers._TASKS`、`schedulers._LOOP_TASK`：运行时代码
  通过同一属主读取，保证 monkeypatch 既可见也生效。
- `orchestration.STATE` 与缓存清理入口：继续指向唯一状态对象，不复制引用。

实现方式可以是 facade 显式委托、运行时对象属性或模块级 `__getattr__`，但契约
测试必须从旧导入路径 monkeypatch 后观察真实执行结果，而不是只断言属性存在。

### 5.4 前端拆分

- `index.html`、`console.html` 只保留 `<head>` 引用、页面结构（DOM id/class/文案
  原样）和 `<script type="module" src="/assets/.../main.js"></script>`；不再含
  `<style>` 块与业务脚本大块。
- JS 模块按职责拆分：请求头与非流式请求封装、鉴权/登录遮罩、SSE 帧解析与事件
  分发、会话列表与消息渲染、审批卡片与决议、管理面板；模块间只经显式导出交互，
  不依赖脚本加载顺序。
- CSS 按页面拆分，继续引用 `/tokens.css`，选择器与视觉结果不变。
- `server/main.py` 增加白名单资源路由：
  - 只允许 `web/assets/` 下的 `.js`/`.css` 文件；
  - `resolve()` 后必须仍位于 `web/assets/`，拒绝 `..`、绝对路径、目录和未知后缀；
  - 命中缓存头可按现有静态资源策略，但不得加入认证或限流。
- 前端验收以静态路由测试、HTML 结构/引用检查与真实浏览器人工冒烟为主；不引入
  Playwright 或新的测试框架。

### 5.5 迁移步骤

1. **边界与契约基线**：新增 `tests/test_module_boundaries_v068.py`，固化目标包
   目录/导入方向/禁止环、facade 兼容面、静态资源白名单；新增/整理 SSE 与 API
   行为契约测试；在旧实现上先跑通，作为行为基线。
2. **编排拆分**：建立 `server/orchestration/`，逐块迁移定义/附件/人工任务/工具/
   实例/执行/运行/草稿，保持 facade 全部导出；跑编排相关 26 个测试文件。
3. **调度拆分**：建立 `server/schedulers/`，拆 schema/store/claims/executor/runtime；
   跑调度、多节点租约、SQLite/PostgreSQL State DB 相关测试。
4. **Agent 与循环消除**：建立 `server/agent/`，迁出入站对话到 `inbound_chat.py`，
   更新 `approval_worker` 导入；跑 agent/审批/连接器/压缩/流式相关测试。
5. **前端拆分**：抽出聊天页与管理台 CSS/JS 到 `web/assets/`，补静态资源路由与
   白名单测试；做桌面浏览器冒烟。
6. **收尾验证**：全量回归、真实启动冒烟、更新 `docs/HANDOFF.md`，本地提交。

每个步骤结束后工作区可独立运行；若某步回归失败且无法在不大改契约的前提下修复，
回滚该步并重新设计，不在同一提交里夹带行为变更。

## 6. 验收台账

| ID | 验收项 | 验证方式 |
|---|---|---|
| S1 | 迁移前基线已记录：目标文件行数、导入图、现有相关测试通过 | 文档记录 + 定向测试输出 |
| S2 | 边界测试先于迁移对旧实现通过；测试覆盖目标包允许的导入方向、禁止环（含函数内导入）和禁止跨层导入 | `pytest tests/test_module_boundaries_v068.py`（基线阶段） |
| S3 | `server.orchestration` 旧导入路径的全部既有符号仍可导入；facade 无业务逻辑 | 导入兼容测试 + 源码检查 |
| S4 | 编排定义、校验、附件、人工节点、工具 RBAC、执行/并行、实例进度、触发、草稿/确认全链路行为不变 | 原编排 26 个测试文件 + 契约测试全通过 |
| S5 | `server.schedulers` 旧导入路径与 monkeypatch 接缝仍生效；schema/store/claims/executor/runtime 职责分离 | 兼容测试 + 调度/多节点/恢复测试 + AST 检查 |
| S6 | 调度防重、租约心跳、过期接管、启动清扫、上传触发幂等行为不变 | `test_workflow_schedules.py`、`test_multi_node_runtime.py`、`test_state_db_postgres.py` 相关用例 |
| S7 | `server.agent` 旧导入路径与 monkeypatch 接缝生效；checkpointer 栅栏、热重载、压缩、流式预算行为不变 | agent/审批/连接器/可靠性/容量相关测试 + 兼容测试 |
| S8 | 目标模块导入图无环：`connectors` 不再导入 `agent`；`approval_worker` 不依赖 `agent` facade；目标包 AST 无环 | `test_module_boundaries_v068.py` 环检测 |
| S9 | 可变状态单一属主：`STATE`、会话锁/压缩缓存、调度运行态、编排缓存各有唯一 owner；旧路径不复制状态；测试清理函数可用 | 源码检查 + 并发/清理回归用例 |
| S10 | 可观察契约不变：聊天 SSE 事件类型/关键字段/顺序、审批续跑、连接器入站、编排 `wf_progress`、会话删除/租约释放、探针响应结构、管理 API 状态码/错误码 | 新增/既有契约测试，覆盖正常、异常、取消/超时路径 |
| S11 | 两个页面拆分完成：HTML 无内联 CSS/业务 JS；DOM id/class/文案不变；原生 ES Modules 无构建步骤即可加载 | HTML 解析测试 + 浏览器冒烟截图/记录 |
| S12 | `/assets/{path}` 只提供 `web/assets/` 下 `.js`/`.css`；拒绝穿越、未知后缀、目录与逃逸符号链接；未知路径 404；`/`、`/console`、`/tokens.css` 仍可用 | `test_module_boundaries_v068.py` 静态路由用例 |
| S13 | 不夹带行为变更：配置默认值、DB schema/迁移数、HTTP API、SSE 事件、前端交互无差异 | `git diff` 审计 + 契约测试 + 全量回归 |
| S14 | 真实启动冒烟：本地启动 Web，打开 `/` 与 `/console`，静态资源全部 200，登录态加载，Mock 对话流、审批卡片、管理台主要面板可用，无控制台错误 | 本机真实启动记录与截图/日志 |
| S15 | 全量回归通过，旧 facade 保留，文档与交接更新 | `python -m pytest -q` 全绿；`docs/HANDOFF.md` 与版本记录更新 |

## 7. 风险与回滚

- **行为漂移风险**：重构最易改变异常映射、SSE 事件顺序、SQL 事务边界。对策是
  契约测试先行、按职责小步迁移、每步定向回归；发现差异先回滚该文件迁移，不做
  “顺手修复”。
- **兼容接缝失效风险**：facade 重导出可能让 monkeypatch 看似生效实则调用旧函数。
  对策是把高频 monkeypatch 面列成显式契约用例，从旧路径注入探针并观察实际效果。
- **前端回归风险**：内联脚本改模块后函数不再位于全局作用域，若 HTML 事件属性或
  其他脚本依赖全局函数会失败。迁移时统一改为事件监听绑定，DOM 标识不变，并以
  真实浏览器冒烟兜底。
- **静态路由安全风险**：任意路径静态服务可能泄露文件。对策是固定根目录、后缀
  白名单、`resolve()` 包含校验、拒绝目录、单独测试穿越与符号链接场景。
- **阶段回滚**：四类迁移分别提交；任一步失败仅回滚该提交，不影响已完成步骤。

## 8. 实施顺序与验证记录

1. 红/基线测试：`tests/test_module_boundaries_v068.py`，确认旧实现下契约基线通过，
   目标新结构断言按预期失败（尚未建立目标包/静态资源）。
2. `orchestration` 包迁移 → 定向回归。
3. `schedulers` 包迁移 → 定向回归。
4. `agent` 包迁移、`inbound_chat.py` 迁出、循环消除 → 定向回归。
5. 前端资源拆分 + 白名单路由 → 浏览器冒烟。
6. 全量回归、真实启动冒烟、文档与本地提交。

验证记录（实施时填写）：

- [x] S1 迁移前基线：`orchestration.py` 3241 行、`schedulers.py` 1111 行、
      `agent.py` 979 行、`index.html` 2402 行、`console.html` 3988 行；定向
      契约测试在原实现通过；v0.67 全量基线 2197 passed / 31 skipped。
- [x] S2 边界/契约测试基线：新增 `tests/test_module_boundaries_v068.py` 首次运行
      `5 failed, 4 passed, 1 skipped`（缺目标包目录、存在导入环、`connectors`
      仍导入 `agent`、缺 `server.agent.streaming`、静态资源 404），失败点与
      预期缺口一致；迁移后 `9 passed, 1 skipped`（当前文件系统不支持符号链接）。
- [x] S3–S4 编排拆分：`server/orchestration/` 9 个子模块 + 薄 facade；编排相关
      26 个测试文件 355 passed / 2 skipped（拆分后跑过；最终全量含全部通过）。
- [x] S5–S6 调度拆分：`server/schedulers/` 5 个子模块 + 薄 facade；相关套件
      `test_workflow_schedules.py`、`test_multi_node_runtime.py`、
      `test_health_readiness_v065.py`、`test_state_db_postgres.py`
      101 passed / 7 skipped。
- [x] S7–S10 Agent/循环/功能契约：`server/agent/` 5 个子模块 + 薄 facade，
      `server/inbound_chat.py` 承接连接器入站；`approval_worker` 只导入
      `agent.state` / `agent.streaming`；agent/审批/连接器/可靠性/容量/压缩/
      会话/引用等相邻套件 166 passed / 1 skipped，修复提取遗漏的
      `@asynccontextmanager` 与静态源码路径后通过；边界测试确认导入图无环。
- [x] S11–S12 前端拆分与静态路由：`web/assets/chat/` 7 个 JS + CSS、
      `web/assets/console/` 7 个 JS + CSS；HTML 仅页面壳与 module 引用；
      `/assets/{path:path}` 白名单只读 `.js/.css`，穿越/扩展名/目录/缺失/符号
      链接逃逸均 404；静态前端 + 边界测试 `95 passed / 2 skipped`，最终
      `test_module_boundaries_v068.py + test_console_ui.py` `28 passed / 1 skipped`，
      `test_pack_draft.py -k test_console_renders` `4 passed`。
- [x] S13 不变性审计：`git diff` 仅涉及目标模块拆包、入站入口迁移、静态资源
      路由、前端资源抽取及测试静态读取适配；未改配置默认值、DB schema/
      迁移、HTTP API、SSE 事件与前端 DOM 标识/文案。
- [x] S14 真实启动冒烟：本机 uvicorn `MOCK_LLM=true`、`AUTH_ENABLED=true`、
      `CHECKPOINTER=memory`，Playwright Edge 打开 `/` 与 `/console`；密钥登录、
      Mock 对话流、审批卡片与审批面板、管理台用户/审计/会话/用量/领域包/
      preflight/审批/市场面板可用；15 个静态资源请求全部 200，登录后
      `console_errors=[]`、`page_errors=[]`、`failed_requests=[]`；截图位于
      `.screenshots/v068/`。冒烟中发现并修复 3 处模块迁移遗漏（思考折叠变量/
      面板参数、模块内 `$` 导入、领域包草稿常量归属），修复后复测通过。
- [x] S15 全量回归与交接：`python -m pytest -q` →
      `2206 passed, 32 skipped, 7 warnings in 650.02s`；旧 facade 全部保留；
      `docs/HANDOFF.md` 已更新为 v0.68 现状。
