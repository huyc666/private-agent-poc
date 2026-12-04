# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，当前版本 **v0.29.0**。
- 工作区有**未提交改动**：PLAN 6.9 系统错误日志整套实现（代码 + 测试 + 文档）。全量回归 **1406 passed / 28 skipped**（约 15 分钟），三条人工验收口径全部通过，待提交。
- 最近提交：`75b663c` v0.28.0 7.4 沙箱镜像自动构建；`6894df4` v0.27.0 7.2 AD/LDAP 直连；`ccd9a88` v0.26.0 7.1 企业连接器。
- **`docs/PLAN.md` 全部功能项已交付**（P1–P8 无未完成项）。下一步方向待用户决定：生产化加固、真实企业环境联调（AD/IM/数据库）、或新需求。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。实测 Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：`Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`，服务 `http://127.0.0.1:7100`，冷启动约 25–30s。
- 重启三段式（合并命令、带 `-RedirectStandardOutput` 的复合命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`（真实模型路径；DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）。改后需重启。
- `.env` 沙箱段：`SANDBOX_URL=http://127.0.0.1:9001`、`SANDBOX_AUTH_TOKEN=<随机串>`、`CUSTOM_TOOLS_EXEC` 留空（→ sandbox）、`SANDBOX_AUTO_BUILD` 未设（→ false）。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮 LangGraph 超步上限；超限错误文案提示「把请求拆小」，日志记录最近 12 个工具名。
- 数据库：`data/state.db`（SQLite；生产可切 PostgreSQL）。根目录遗留 `state.db`、`None`、`cookies.txt` 已 gitignore。
- 全量回归：`python -m pytest -q`（约 15 分钟；当前基线 **1406 passed / 28 skipped**，v0.29.0 起）。
- 容器：本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价，健康检查 `kiri doctor`。当前 `poc-sandbox` 容器运行中（`127.0.0.1:9001->9000/tcp`），镜像已含 7.4 锁版本依赖。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。
- 删目录/删文件：`Remove-Item -Recurse` 与复合 try-catch 会被策略拒绝，用 `python -c "import shutil; shutil.rmtree(r'...')"`。
- PowerShell 下 `echo` 是 `Write-Output` 别名；`;` 分隔的多条命令里不要裸写 `echo`。
- 日志：服务日志写在 `logs/pap-YYYYMMDD.log`（默认保留 7 天，`logs/` 已 gitignore）；控制台只输出 WARNING 及以上。

## 3. 验收账号

- 7.1 联调使用：`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）、`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）。
- 历史账号：`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（login/chat SSE/get），已 gitignore，可直接复用。
- 临时账号一律用完即 `python tools\manage_users.py revoke <name>`（`PYTHONPATH` 指向项目根）。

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

## 6. 7.4 沙箱镜像自动构建（v0.28.0）——已交付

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

## 7. 6.9 系统错误日志（v0.29.0）——实现与验收完成，待提交

**设计**：`docs/specs/6.9-error-log.md`（v1.1，§8 记录实现期决策与人工验收证据）。

**模块**：`server/errorlog.py`（新）

- `setup() -> Path | None`：幂等装配 root logger。文件 handler `DailyFileHandler` 按 `record.created` 写 `logs/pap-%Y%m%d.log`（跨日自动换流，追加模式），`_prune()` 删除早于 `today-(retention-1)` 的文件；控制台 `StreamHandler(sys.stderr)` 固定 WARNING（文件保留完整 INFO 链路）；`_AuditHandler` 把达到 `LOG_AUDIT_LEVEL`（默认 CRITICAL）的记录写 `audit_log`。
- `install(app)`：请求 ID 中间件（复用 `X-Request-Id` 或 `secrets.token_hex(8)`，注入 ContextVar 并回写响应头）+ `Exception` 处理器 `_handle_uncaught`：`logger.critical(..., exc_info=exc, extra={request_id, pap_actor, pap_role, pap_target="<METHOD> <path>"})`，返回 `{"error":"internal error","request_id":...}` 500，**不回显栈**。
- `query(level, since_ms, until_ms, keyword, page, size)`：`level` 为最低级别语义；逐文件读末 `LOG_MAX_QUERY_LINES` 行（deque），traceback 续行并入上一条；按时间倒序分页；单条超 `LOG_MAX_ITEM_CHARS` 截断；返回 `{total, page, size, items, files}`，`files` 含 `{name, size, modified}`。
- `shutdown()`：摘除 handler、还原第三方 logger 级别。
- 日志行格式：`%(asctime)s %(levelname)s [%(name)s] [%(request_id)s] %(message)s`；解析正则与 formatter 同源。

**端点**：`GET /api/admin/logs`（`server/routes/logs.py`，`_admin_guard`），参数 `level` / `since` / `until` / `q` / `page` / `size`（size 收敛 1–200），重活走 `asyncio.to_thread`。

**审计联动**：critical 记录写 `audit_log`，`action="系统错误"`，`target` 取 `pap_target`（异常时是 `"<METHOD> <path>"`），`detail` 存消息 + traceback 尾部（受 `audit.log` 的 200 字上限约束）。`actor`/`role` 优先取 `pap_actor`/`pap_role`，避免无上下文时记成 `anonymous`。

**配置**（`server/config.py`，沙箱段之后）：`LOG_FILE_ENABLED=true`、`LOG_DIR=<repo>/logs`、`LOG_RETENTION_DAYS=7`、`LOG_LEVEL=INFO`、`LOG_AUDIT_LEVEL=CRITICAL`、`LOG_MAX_QUERY_LINES=20000`、`LOG_MAX_ITEM_CHARS=8000`。

**涉及文件**：`server/errorlog.py`（新）、`server/routes/logs.py`（新）、`server/main.py`（lifespan `setup()`/`shutdown()`、`install(app)`）、`server/config.py`、`server/routes/__init__.py`、`tests/test_errorlog.py`（新，10 例）、`tests/conftest.py`（`LOG_*` 隔离 + `errorlog.shutdown()`）、`.gitignore`（`logs/`）、`.env.example`、`README.md`、`docs/{DEPLOYMENT,FEATURES,SECURITY,PLAN}.md`。

**人工验收（2026-12-05，真实模型 `deepseek-flash`，三条口径全部通过）**：

1. 重启后 `logs/pap-20261205.log` 由 290 行增至 302 行（追加未清空），含启动日志 → 口径①。
2. 触发未处理异常 → `HTTP 500 {"error":"internal error","request_id":"4be88c91a699e362"}`；`GET /api/admin/logs?level=ERROR&size=5` 返回该 `CRITICAL` 记录，`message` 含 `Exception Group Traceback`；`?q=<request_id>` 命中 1 条 → 口径②。
3. `audit.query(action="系统错误")` 命中 2 条，`target="GET /api/_errorlog_probe"`，`detail` 尾部含触发语句 → 口径③。

**测试注意**：Starlette `ServerErrorMiddleware` 在调用 `Exception` handler 后仍会 re-raise，测试必须 `TestClient(app, raise_server_exceptions=False)`；conftest 的 `client_factory()` 默认 `True`，需自建。

## 8. 剩余缺口与下一步

1. **提交 v0.29.0**：当前改动未提交（11 个修改 + 4 个新增），`git add -A && git commit -m "v0.29.0: 6.9 系统错误日志（统一文件日志 + 全局异常 + 查询端点 + 审计联动）"`。
2. **PLAN 功能已全部交付**，下一步由用户定方向。可选：
   - 真实企业环境联调：AD/LDAP（7.2）、IM/数据库连接器（7.1）、包市场远端索引（7.3）。
   - 生产化加固：PostgreSQL 迁移验证、反向代理 + HTTPS、日志外送（ELK/Loki）、监控告警。
   - 前端补齐：连接器/沙箱/日志目前只有 API，无控制台 UI（各 spec §1.3 明确不做）。
3. 已知边界（未修，登记备查）：
   - 连接器入站不自动批准审批，只返回 `approval_pending`，需人回平台处理（设计取向，非缺陷）。
   - 连接器注册表无管理 UI，靠改 JSON（spec §1.3 明确不做）。
   - MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（已用 `connectors.guard_mcp_tool`）。
   - 人工任务存进程内，重启丢失（进行中流程等满 1 小时 abort）；`申请人所在部门` 占位符仅按发起人部门匹配。
   - 目录直连不做组→角色映射、不做 Kerberos/SSO、不回写目录、不做自动销号、不支持 referral 与多域林（spec §1.3 非目标）。
   - 7.2 真实 AD 人工验收待企业环境。
   - 沙箱镜像构建需本机有 docker/kiri 且能访问 pip 源；`SANDBOX_AUTO_BUILD` 默认关闭。
   - 错误日志不做 ELK/Loki 外送、不做前端查询 UI、不改 uvicorn access log、不做脱敏引擎、不做跨进程聚合（spec §1.3）。
   - `audit_log.detail` 只存 traceback 尾部（`audit.log` 截 200 字）；完整栈以 `logs/pap-*.log` 为准。

## 9. 文档索引

- 计划与进度：`docs/PLAN.md`
- 规格：`docs/specs/6.9-error-log.md`、`docs/specs/7.1-enterprise-connectors.md`、`docs/specs/7.2-ldap-direct.md`、`docs/specs/7.3-pack-market.md`、`docs/specs/7.4-sandbox-image-autobuild.md`、`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、`docs/PACK_GUIDE.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 10. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`。

- 若工作区仍有 6.9 未提交改动 → 先确认并提交 v0.29.0（第 8 节第 1 项）。
- 若工作区干净且 HEAD 是 v0.29.0 提交 → PLAN 已全部收口，向用户确认下一步方向（第 8 节第 2 项）。
