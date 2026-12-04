# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，已发布版本 **v0.25.0**。
- 工作区**有未提交改动**：PLAN 7.1 企业连接器整套实现（代码 + 示例 + 测试 + 文档），目标版本 **v0.26.0**。全量回归已通过，人工双向验收已通过，待用户确认后提交。
- 最近提交：`8cb9b78` README 去掉 FieldMind 命名候选；`7dbddac` 宣传材料；`1248068` v0.25.0 7.3 包市场。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。实测 Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：`Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`，服务 `http://127.0.0.1:7100`。
- 重启三段式（合并命令、带 `-RedirectStandardOutput` 的复合命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`（真实模型路径；DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）。改后需重启。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮 LangGraph 超步上限；超限错误文案提示「把请求拆小」，日志记录最近 12 个工具名。
- 模型延迟（2026-11-29 实测）：普通问答 HTTP 21–48ms、首 token 0.9–2.2s，主要来自 DeepSeek 首 token；`deepseek-flash` 默认 `reasoning_effort=high`，草稿类调用按 `DRAFT_REASONING_EFFORT` 关推理（46.3s → 15.2s）。
- 内部模型流隔离：草稿调用打 `orchestration` tag、多 Agent worker 打 `ma_worker`；`server/agent.py` 的 `_INTERNAL_MODEL_TAGS` 在 `on_chat_model_stream` 统一过滤。
- 数据库：`data/state.db`（SQLite；生产可切 PostgreSQL）。根目录遗留 `state.db`、`None`、`cookies.txt` 已 gitignore。
- 全量回归：`python -m pytest -q`（约 14 分钟；当前基线 **1333 passed / 28 skipped**）。
- 容器：本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价，健康检查 `kiri doctor`。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。

## 3. 验收账号

- 7.1 联调使用：`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）、`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）。
- 历史账号：`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（login/chat SSE/get），已 gitignore，可直接复用。

## 4. 7.1 企业连接器（v0.26.0）——实现与验收完成

**设计**：spec 见 `docs/specs/7.1-enterprise-connectors.md`（状态已改「已实现」，§8 有实现期决定与验收证据）。

**注册表**：`connectors/<name>.json`，`type` 为 `http` 或 `mcp`；name 正则 `^[a-z0-9][a-z0-9-]{0,49}$` 且须与文件名一致。

- `http`：主进程直连 `outbound.url`，`tools[]` 每项（`name`/`description`/`params`/`approval`）自动变成 Agent 工具，`args_schema` 用 `pydantic.create_model` 生成。
- `mcp`：`transport` 为 `stdio`（`command`/`args`/`env`，python 会自动换成 `sys.executable`，相对 `*.py` 按项目根解析）或 `streamable_http`（`url`/`headers`）。
- 管控：`allowed_roles` / `allowed_departments` 双维（admin 放行、空部门 fail-closed、部门 strip+casefold 归一）；`approval: true` 走 `approval.require_approval`；每次调用 `audit.log`。
- 装配顺序：**内置 > 连接器 > MCP > 自定义 > 领域包**（同名去重保先挂载）。
- 热加载：`connectors.signature()`（文件名+mtime+size）已并入 `STATE.custom_sig`，改 `enabled` 后下一轮对话自动重建图，无需重启。

**双向交互**：

- 出站：Agent 在对话中调用连接器工具。
- 入站：`POST /api/connectors/inbound/<name>`，HMAC-SHA256（`HMAC(secret, "<timestamp>\n<body>")`，`X-PAP-Timestamp` / `X-PAP-Signature`，允许 `sha256=` 前缀），时间窗 `CONNECTOR_INBOUND_WINDOW`（300s），`hmac.compare_digest`，体上限 `CONNECTOR_MAX_BYTES`（64KB），未配密钥 503。验签通过后经 `connectors.deliver_inbound` 复用 `sessions.register_session` / `session_lock.SessionLease` / `fence_value` / `append_fenced` / `agent.stream_reply` 跑一轮对话，`inbound.reply` 为真时回调 `outbound.url` 并带 `X-PAP-Connector-Event: reply`；遇 `approval_required` 立即中止返回 `{"status":"approval_pending"}`。
- 该路径已在 `server/main.py` 的 `auth_middleware` 401 判定中豁免（HMAC 由端点自身完成）。

**示例**（均出厂 `enabled: false`）：

- `connectors/im-notify.json`：http 双向；出站工具 `im_send_message{text, level}`；入站密钥 `PAP_CONNECTOR_IM_SECRET`。
- `connectors/db-query.json`：mcp stdio → `tools/db_query_server.py`，工具 `query_database(sql, limit=20)`；只读单条 SELECT/WITH、拒绝写关键字/多语句/注释、`mode=ro`、行数上限 100、输出截 4000 字。

**涉及文件**：`server/connectors.py`（新）、`server/routes/connectors.py`（新）、`server/agent.py`、`server/state.py`（`connector_tools`）、`server/config.py`、`server/main.py`、`server/mock.py`（对话「连接器」演示分支）、`server/routes/__init__.py`、`tools/db_query_server.py`（新）、`connectors/*.json`（新）、`tests/test_connectors.py`（新，22 例）、`tests/conftest.py`、`.env.example`、`docs/DEPLOYMENT.md`、`docs/SECURITY.md`（3.19/3.20 + fail-closed 表）、`docs/FEATURES.md`、`README.md`、`docs/PLAN.md`。

**验收结果（2026-12-05，真实模型 `deepseek-flash`）**：

- 出站：对话「用 im_send_message 发通知」→ 模型自行调用，本地桩收到 `{"connector":"im-notify","tool":"im_send_message","text":...}`。
- 出站 MCP：对话「用 query_database 查 api_users」→ 独立子进程只读查询返回 5 行表格。
- 入站：HMAC 签名 POST → 200 `{"status":"ok","session_id":"conn-im-...","reply":...}`，桩收到 `X-PAP-Connector-Event: reply`。
- 自动测试：`tests/test_connectors.py` 22 passed；全量 **1333 passed / 28 skipped**（唯一 warning 是既有 `create_react_agent` 弃用提示）。
- 验收后已把两个示例改回 `enabled: false` 并移除 `.env` 里的临时密钥。

## 5. 剩余缺口与下一步

1. **提交 v0.26.0**：当前改动未提交（13 个修改 + 6 个新增），待用户确认后 `git add -A && git commit`。
2. **下一步：批次五剩余项**，PLAN 顺序 **7.2 AD/LDAP（序号 22，依赖 6.1）** → 7.4 沙箱镜像自动构建（23）→ 6.9 系统错误日志（25）。
3. 已知边界（未修，登记备查）：
   - 连接器入站不自动批准审批，只返回 `approval_pending`，需人回平台处理（设计取向，非缺陷）。
   - 连接器注册表无管理 UI，靠改 JSON（spec §1.3 明确不做）。
   - MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（已用 `connectors.guard_mcp_tool`）。
   - 人工任务存进程内，重启丢失（进行中流程等满 1 小时 abort）；`申请人所在部门` 占位符仅按发起人部门匹配。

## 6. 文档索引

- 计划与进度：`docs/PLAN.md`；7.1 规格：`docs/specs/7.1-enterprise-connectors.md`；7.3 规格：`docs/specs/7.3-pack-market.md`；4.3 规格：`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 7. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`；若工作区仍有 7.1 未提交改动，先确认是否提交，再从第 5 节第 2 项（7.2 AD/LDAP）继续。
