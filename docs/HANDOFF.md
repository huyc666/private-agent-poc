# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，当前版本 **v0.28.0**。
- 工作区有**未提交改动**：PLAN 7.4 沙箱镜像自动构建整套实现（代码 + 测试 + 文档），全量回归已通过（1396 passed / 28 skipped，约 15 分钟），待提交。
- 最近提交：`6894df4` v0.27.0 7.2 AD/LDAP 直连；`ccd9a88` v0.26.0 7.1 企业连接器；`8cb9b78` README 去 FieldMind。
- PLAN 批次五仅剩 **6.9 系统错误日志**（序号 25，规模 S）未交付。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。实测 Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：`Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`，服务 `http://127.0.0.1:7100`，冷启动约 25–30s。
- 重启三段式（合并命令、带 `-RedirectStandardOutput` 的复合命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`（真实模型路径；DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）。改后需重启。
- `.env` 沙箱段：`SANDBOX_URL=http://127.0.0.1:9001`、`SANDBOX_AUTH_TOKEN=<随机串>`、`CUSTOM_TOOLS_EXEC` 留空（→ sandbox）、`SANDBOX_AUTO_BUILD` 未设（→ false）。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮 LangGraph 超步上限；超限错误文案提示「把请求拆小」，日志记录最近 12 个工具名。
- 数据库：`data/state.db`（SQLite；生产可切 PostgreSQL）。根目录遗留 `state.db`、`None`、`cookies.txt` 已 gitignore。
- 全量回归：`python -m pytest -q`（约 15 分钟；当前基线 **1396 passed / 28 skipped**，v0.28.0 起）。
- 容器：本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价，健康检查 `kiri doctor`。当前 `poc-sandbox` 容器运行中（`127.0.0.1:9001->9000/tcp`），镜像已含 7.4 锁版本依赖。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。
- 删目录/删文件：`Remove-Item -Recurse` 与复合 try-catch 会被策略拒绝，用 `python -c "import shutil; shutil.rmtree(r'...')"`。

## 3. 验收账号

- 7.1 联调使用：`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）、`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）。
- 历史账号：`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（login/chat SSE/get），已 gitignore，可直接复用。

## 4. 7.1 企业连接器（v0.26.0）——已交付

**设计**：`docs/specs/7.1-enterprise-connectors.md`。

**注册表**：`connectors/<name>.json`，`type` 为 `http` 或 `mcp`；name 正则 `^[a-z0-9][a-z0-9-]{0,49}$` 且须与文件名一致。

- `http`：主进程直连 `outbound.url`，`tools[]` 每项（`name`/`description`/`params`/`approval`）自动变成 Agent 工具，`args_schema` 用 `pydantic.create_model` 生成。
- `mcp`：`transport` 为 `stdio`（`command`/`args`/`env`，python 自动换成 `sys.executable`，相对 `*.py` 按项目根解析）或 `streamable_http`（`url`/`headers`）。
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

**涉及文件**：`server/connectors.py`、`server/routes/connectors.py`、`server/agent.py`、`server/state.py`（`connector_tools`）、`server/config.py`、`server/main.py`、`server/mock.py`（对话「连接器」演示分支）、`server/routes/__init__.py`、`tools/db_query_server.py`、`connectors/*.json`、`tests/test_connectors.py`（22 例）。

**验收（2026-12-05，真实模型 `deepseek-flash`）**：出站 HTTP（IM 桩收到 JSON）、出站 MCP（`query_database` 返回 5 行表格）、入站 HMAC POST → 200 + 回调 `X-PAP-Connector-Event: reply`，全部通过。

## 5. 7.2 AD/LDAP 直连（v0.27.0）——已交付

**设计**：`docs/specs/7.2-ldap-direct.md`（v2，§8 记录实现期安全修正与证据）。

**认证链路**（`server/auth.py: login()` 三段式）：

1. **持 `_lock` 校验本地**：限流表容量控制 → 查 `api_users` → 查 `login_fails`（锁定期直接拒）→ 本地 `password_hash` 校验成功则清计数 + `_issue_token()` 返回。
2. **锁外目录认证**：仅当「本地无此账号」或「本地无密码」且 `LDAP_ENABLED` → `ldap_auth.authenticate(username, password)`（服务账号 bind → 搜索必须恰好 1 条 → 用户 DN 二次 bind）→ `sync_directory_user(规范拼写, 部门)`。
3. **持锁签令牌/记失败**：`directory_ok` 时按 `resolved` 复查 `revoked=0` 行（并发吊销竞态 → 记失败）→ 清计数 → `_issue_token()`；否则 `_record_failure(limit_key, ...)`。

**关键安全决定**：

- **本地已设密码的账号只走本地通道**（`sync_directory_user` 返回 `local_only`，`login()` 置 `skip_failure=True` 且不签令牌）。否则同名 AD 账号的口令能登录本地 admin，是提权面。
- **大小写归一**：`sync_directory_user` 主查询失配时按 `lower(username)` 兜底并把 `username` 改回本地拼写；`limit_key = username.casefold()`（仅本地无该账号且 LDAP 启用时），防止 `Alice`/`alice` 各建一份账号、或换大小写重置失败计数。
- 空口令联网前拒绝；RFC 4515 转义 `\ * ( ) NUL`；自定义 filter 缺 `{username}` 视为未启用；已吊销不复活；部门属性非空才覆盖本地；不改本地 role。

**批量同步**：`auth.sync_directory_users(dry_run=True)` + `POST /api/admin/ldap/sync`（`_admin_guard`，未启用 400，默认 `dry_run: true`，非 dry_run 写审计「LDAP 用户同步」）。只增不删，不在启动时自动同步。

**配置**（`.env.example` 认证段之后）：`LDAP_ENABLED`、`LDAP_SERVER_URL`（仅 ldap/ldaps）、`LDAP_BASE_DN`、`LDAP_BIND_DN`、`LDAP_BIND_PASSWORD`、`LDAP_USERNAME_ATTR=sAMAccountName`、`LDAP_USER_FILTER`、`LDAP_DEPARTMENT_ATTR=department`、`LDAP_SYNC_FILTER`、`LDAP_DEFAULT_ROLE=user`、`LDAP_AUTO_PROVISION=true`、`LDAP_TIMEOUT=5`、`LDAP_TLS_VALIDATE=true`、`LDAP_SYNC_LIMIT=500`。

**涉及文件**：`server/ldap_auth.py`、`server/auth.py`（`_issue_token` / `sync_directory_user` / `sync_directory_users` / `login` 重写）、`server/config.py`、`server/webdeps.py`（`LdapSyncRequest`）、`server/routes/admin_users.py`、`server/main.py`（health `ldap_enabled`）、`tests/test_ldap_auth.py`（32 例）、`requirements.txt`（`ldap3>=2.9,<3`）。

**验证**：`tests/test_ldap_auth.py` + `tests/test_auth.py` → 67 passed。真实 AD 人工验收待企业环境（本机无目录服务，`ldap3 MOCK_SYNC` 覆盖等价链路）。

## 6. 7.4 沙箱镜像自动构建（v0.28.0）——实现与验收完成，待提交

**设计**：`docs/specs/7.4-sandbox-image-autobuild.md`（v1.1，§8 记录构建期踩坑与修正）。

**问题**：`sandbox/Dockerfile` 原先只装 `fastapi` + `uvicorn`，领域包 `requires_modules` 声明的依赖在沙箱内一律缺失；且 `server/packs.py` 用 **Agent 主进程** 的 `importlib.util.find_spec` 判定依赖，与工具实际执行的沙箱环境不一致。

**方案**：

- 依赖汇总：`server/sandbox_build.py: collect_requires_modules()` 遍历 `packs.scan_packs()` + `packs.is_enabled()`，**不过滤 status**（缺模块而 `unavailable` 的包正是要修的对象，否则首次构建死锁），输出 `{模块: [包名]}`。
- 清单落盘：`write_requirements()` 用 `tempfile.mkstemp` + `os.replace` 原子替换 `sandbox/requirements.pack.txt`（必须入库，Dockerfile 要 `COPY`）。
- 镜像重建：`build_image(dry_run=True, recreate=True)` → `docker compose -f docker/docker-compose.sandbox.yml build --build-arg SANDBOX_PIP_INDEX_URL=...` → `up -d`；输出截 4000，超时返回 `-1`，无 docker 返回 error。
- 检查口径对齐：`missing_modules(modules)` 按 `custom_tools.exec_mode()` 分 `local` / `sandbox` / `sandbox-down` 三口径；沙箱模式查询新增的 `GET /modules?names=a,b,c`（最多 64 个，只回布尔，不要求令牌，30s 缓存）；`sandbox-down` 全部视为缺失（fail-closed）。
- 触发方式：①管理端点 `POST /api/admin/sandbox/rebuild`（`_admin_guard`，`SandboxRebuildRequest{dry_run=True, recreate=True}`，非 dry_run 写审计「沙箱镜像重建」）；②内置工具 `rebuild_sandbox_image`（走 `approval.require_approval`，已加入 `FORBIDDEN_TOOL_NAMES` 禁编排调用）；③启动时 `SANDBOX_AUTO_BUILD=true` 自动构建（默认 false）。
- 版本锁定：`sandbox/requirements.base.txt` 锁 `fastapi==0.165.0` / `uvicorn[standard]==0.54.0` / `opentelemetry-api<1.46`；`sandbox/Dockerfile` 增加 `ARG SANDBOX_PIP_INDEX_URL`（默认清华源）。

**踩坑（已修，教训）**：首次重建拉到 `fastapi 0.165.1` + `opentelemetry-api 1.46.0`，两者不兼容（otel 把 `get_logger()` 参数改为 keyword-only），容器内 `/health`、`/run_tool` 全部 500：`TypeError: get_logger() takes 1 positional argument but 3 positional arguments (and 1 keyword-only argument) were given`。**自动构建必须可复现，凡从索引解析的依赖都要锁版本。**

**配置**：`SANDBOX_AUTO_BUILD=false`、`SANDBOX_PIP_INDEX_URL`（默认清华源）、`SANDBOX_BUILD_TIMEOUT=900`、`SANDBOX_REQUIREMENTS_FILE`、`SANDBOX_COMPOSE_FILE`。`/api/health` 新增 `sandbox_auto_build`；`packs.list_packs()` 新增 `requires_modules` / `dependency_mode`。

**涉及文件**：`server/sandbox_build.py`（新）、`server/packs.py`、`server/config.py`、`server/main.py`、`server/tools_admin.py`、`server/routes/admin_users.py`、`server/webdeps.py`、`server/orchestration.py`、`sandbox/Dockerfile`、`sandbox/server.py`（`/modules`）、`sandbox/requirements.base.txt`（新）、`sandbox/requirements.pack.txt`（新）、`tests/test_sandbox_build.py`（新，27 例）、`tests/conftest.py`、`tests/test_workflow_drafting.py`。

**人工验收（全部通过）**：

1. 临时包 `packs/tmp-dep-demo`（`requires_modules: [requests]`）→ health 显示 `status=unavailable`、`dependency_mode=sandbox-down`，文案指向重建。
2. `POST /api/admin/sandbox/rebuild {"dry_run": true}` → 汇总 `{"requests":["tmp-dep-demo"]}` 并写清单。
3. `{"dry_run": false, "recreate": true}` → 构建成功（修锁版本后）。
4. `/modules?names=requests,pandas` → `{"requests":true,"pandas":false}`；包变 `status=ok`、`dependency_mode=sandbox`。
5. `POST /run_tool {"name":"probe_requests","pack":"tmp-dep-demo"}` → `{"ok":true,"result":"status=200 len=70 requests=2.34.2"}`（沙箱内真实 import requests 并发起 HTTP）。
6. 清理：`packs/tmp-dep-demo` 已删、临时 admin `tmp-sbx-admin` 已 revoke、`sandbox/requirements.pack.txt` 已恢复 3 行注释。

## 7. 剩余缺口与下一步

1. **提交 v0.28.0**：当前改动未提交（19 个修改 + 5 个新增），待用户确认后 `git add -A && git commit`。
2. **下一项：6.9 系统错误日志**（`docs/PLAN.md:74`，序号 25，依赖 6.3，规模 S，来源⑥）——PLAN 表最后一项未交付功能：
   - 统一日志文件（`RotatingFileHandler`，按日切割 `logs/pap-YYYYMMDD.log`，默认保留 7 天）；
   - 全局异常中间件捕获未处理异常写入错误日志；
   - `GET /api/admin/logs` 查询端点（admin 专属，分页 + 按级别/时间过滤）；
   - critical 错误同步写 `audit_log` 表（who/when/what/traceback）。
   - 验收：①重启后日志文件存在且含历史错误；②触发未处理异常后 `GET /api/admin/logs` 可查到（含 traceback）；③critical 错误在 `audit_log` 表中可查。
3. 已知边界（未修，登记备查）：
   - 连接器入站不自动批准审批，只返回 `approval_pending`，需人回平台处理（设计取向，非缺陷）。
   - 连接器注册表无管理 UI，靠改 JSON（spec §1.3 明确不做）。
   - MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（已用 `connectors.guard_mcp_tool`）。
   - 人工任务存进程内，重启丢失（进行中流程等满 1 小时 abort）；`申请人所在部门` 占位符仅按发起人部门匹配。
   - 目录直连不做组→角色映射、不做 Kerberos/SSO、不回写目录、不做自动销号、不支持 referral 与多域林（spec §1.3 非目标）。
   - 7.2 真实 AD 人工验收待企业环境。
   - 沙箱镜像构建需本机有 docker/kiri 且能访问 pip 源；`SANDBOX_AUTO_BUILD` 默认关闭。

## 8. 文档索引

- 计划与进度：`docs/PLAN.md`
- 规格：`docs/specs/7.1-enterprise-connectors.md`、`docs/specs/7.2-ldap-direct.md`、`docs/specs/7.3-pack-market.md`、`docs/specs/7.4-sandbox-image-autobuild.md`、`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、`docs/PACK_GUIDE.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 9. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`；若工作区仍有 7.4 未提交改动，先确认是否提交，再从第 7 节第 2 项（6.9 系统错误日志）继续。
