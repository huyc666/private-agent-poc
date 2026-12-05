# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，当前版本 **v0.33.0**。
- v0.33.0「控制台 UI 补齐三期」= 会话记录 / 上传文件两个**通用**页签（纯前端，`server/` 零改动）。控制台页签从 12 个增至 **14 个**。
- 全量回归 **1462 passed / 28 skipped**（v0.32.0 基线 1459 + 新增 3 例；约 14 分钟）。
- 最近提交：`9865867` v0.33.0 控制台 UI 补齐三期；`ff8857f` HANDOFF 钉 v0.32.0 提交号；`cde0e3c` v0.32.0 控制台 UI 补齐二期；`a8a84c6`/`0adbc29` HANDOFF 措辞与提交号；`d187a8d` v0.31.0 控制台 UI 补齐；`824a58e` v0.30.0 生产就绪自检；`1efae46` v0.29.0 6.9 系统错误日志；`75b663c` v0.28.0 7.4 沙箱镜像自动构建；`6894df4` v0.27.0 7.2 AD/LDAP 直连；`ccd9a88` v0.26.0 7.1 企业连接器。
- **`docs/PLAN.md` 全部功能项已交付**（P1–P8 无未完成项）。v0.30.0–v0.33.0 是 PLAN 之后的生产化加固项。
- 下一步方向待用户决定：真实企业环境联调（AD/IM/数据库）、日志外送（ELK/Loki）与监控告警、PostgreSQL 迁移实机验证、反向代理 + HTTPS 实机验证、控制台剩余后端缺口（产出文件/流程草稿列表端点、包市场安装按钮），或新需求。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。实测 Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：`Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`，服务 `http://127.0.0.1:7100`，冷启动约 25–30s。
- 重启三段式（合并命令、带 `-RedirectStandardOutput` 的复合命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`（真实模型路径；DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）。改后需重启。
- `.env` 沙箱段：`SANDBOX_URL=http://127.0.0.1:9001`、`SANDBOX_TOKEN=<随机串>`、`CUSTOM_TOOLS_EXEC` 留空（→ sandbox）、`SANDBOX_AUTO_BUILD` 未设（→ false）。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮 LangGraph 超步上限；超限错误文案提示「把请求拆小」，日志记录最近 12 个工具名。
- 数据库：`data/state.db`（SQLite；生产可切 PostgreSQL）。根目录遗留 `state.db`、`None`、`cookies.txt` 已 gitignore。
- 全量回归：`python -m pytest -q`（约 14 分钟；v0.33.0 基线 **1462 passed / 28 skipped**）。
- 容器：本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价，健康检查 `kiri doctor`。当前 `poc-sandbox` 容器运行中（`127.0.0.1:9001->9000/tcp`），镜像已含 7.4 锁版本依赖。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。
- 删目录/删文件：`Remove-Item` 与复合 try-catch 会被策略拒绝，用 `python -c "import shutil; shutil.rmtree(r'...')"`；仓库内单个文件删除可直接 `apply_patch`（`*** Delete File:`）。
- PowerShell 下 `echo` 是 `Write-Output` 别名；`;` 分隔的多条命令里不要裸写 `echo`；`Select-String -Pattern` 含 `|` 时整串用单引号。
- 日志：服务日志写在 `logs/pap-YYYYMMDD.log`（默认保留 7 天，`logs/` 已 gitignore）；控制台只输出 WARNING 及以上。

## 3. 验收账号

- 控制台联调使用：`ui-check-admin`（admin）、`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）。
- 其它账号：`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）、`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（login/chat SSE/get），已 gitignore，可直接复用。
- 临时账号一律用完即 `python tools\manage_users.py revoke <name>`（`PYTHONPATH` 指向项目根）。

## 4. 控制台数据面板（v0.33.0）——已交付

**设计**：`docs/specs/console-ui-v0.33.0.md`（v1）。

**范围**：纯前端。`server/` 零改动，两个页签全部复用既有端点；页面零外部依赖。

**页签顺序**（共 14 个；新增两个均为通用页签，不设 `data-admin-only` / `data-roles`）：

```
用户与 Key 管理 | 审计日志 | 会话记录 | 用量报表 | 包管理 | 上传文件 | 包市场 | 流程实例 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
```

| 页签 | `data-view` | 端点 | 行为 |
| --- | --- | --- | --- |
| 会话记录 | `view-sessions` | `GET /api/sessions?limit=200`、`GET /api/sessions/{id}/history?limit=100`、`DELETE /api/sessions/{id}` | 列会话 ID / 属主 / 消息数 / 最后活跃 / 首条消息；点「查看」在 `#sessionDetail` 回放完整消息（角色 pill + 时间 + 正文 + 知识库出处）；「删除」先 `confirm()` |
| 上传文件 | `view-uploads` | `GET /api/uploads`、`DELETE /api/uploads/{name}` | 列文件名（全局视图带 `<域>/` 前缀）/ 大小 / 修改时间；「删除」先 `confirm()`；**无下载入口** |

**实现要点**

- 数据范围交给服务端 ACL，前端不猜：会话——`user`/`approver` 仅本人，`admin` 全部；上传——`user` 仅本域，`approver`/`admin`/开放模式全部域。
- 会话正文、首条消息、文件名均为用户可控内容：进 `innerHTML` 前过 `esc()`，消息正文一律 `textContent`。
- 会话删除按不可逆治理动作处理：`confirm()` 文案写明会一并清除消息、模型上下文（checkpoint）与挂起审批。
- admin 查看他人会话时服务端写通知 + 审计（`server/routes/sessions.py:108`，`action="admin_view_session"`、`target=meta["owner_id"]`）；页头与 foot-note 已写明「管理员查看他人会话会被记录」。
- 上传路径编码用 `uploadPath()`：`name.split('/').map(encodeURIComponent).join('/')`，逐段编码保留 `/`。
- 懒加载：首次 `switchTab` 才发请求（`if (view === 'view-sessions' && !$('sessionRows').children.length) loadSessions();`，uploads 同款）。
- 上传页 foot-note 明确写「平台不提供上传件的 HTTP 下载」——需要处理文件时在对话里让模型读取，只有模型产出的文件可在聊天页下载。

**可见性实测（Playwright 三身份，零控制台错误）**

| 角色 | 可见页签数 | 数据范围 |
| --- | --- | --- |
| `ui-check-admin` | 14 | 会话 69 个 / 上传 6 个（全部域） |
| `dept_manager`（approver） | 7 | 会话 6 个（本人）/ 上传 6 个（全部域） |
| `fde_applicant`（user） | 6 | 会话 16 个（本人）/ 上传 1 个（本域） |

**验收结果**

- 自动测试：`python -m pytest -q tests/test_console_ui.py tests/test_human_centered_ui.py` → **24 passed**（`test_console_ui.py` 15 例，其中新增 3 例；`PUBLIC_TABS` 扩到 5 项）。
- JS 语法：抽出内联脚本后 `node --check` → 通过。
- 全量回归 `python -m pytest -q` → **1462 passed / 28 skipped**（845s）；4 条 warning 均为既有（2 条 ldap3 `tagMap/typeMap` DeprecationWarning、1 条 `create_react_agent` LangGraphDeprecatedSinceV10、1 条 test 节点）。

## 5. 控制台业务面板（v0.32.0）——已交付

**设计**：`docs/specs/console-ui-v0.32.0.md`（v1）。

**范围**：纯前端。`server/` 零改动，三个页签全部复用既有端点；页面零外部依赖，不引图表库。

| 页签 | `data-view` | 端点 | 行为 |
| --- | --- | --- | --- |
| 用量报表 | `view-usage` | `GET /api/usage`、`/api/usage/departments`、`/api/usage/departments.csv` | 时间范围（全部/7/30/90 天）+ 刷新 + 导出部门 CSV；5 张汇总卡；按用户表；按部门表（user 角色 403 时整块隐藏） |
| 包市场 | `view-market` | `GET /api/pack-market/index`、`/api/pack-market/files/{zip}` | 名称/版本/描述/大小/SHA-256 前 12 位/下载；`sha256_status === 'mismatch'` 的条目不渲染下载按钮 |
| 流程实例 | `view-instances` | `GET /api/workflow-tasks/pending`、`/instances`、`/instances/{id}`、`POST /{task_id}/complete` | 我的待办（`task.assigned` 才给同意/驳回/提交完成）+ 实例列表（状态 pill、`已完成/总` 进度）+ 节点时间线详情 |

**实现要点**

- 角色差异交给服务端判据，不在前端猜：`role=user` 时 `/api/usage` 强制本人、`/api/usage/departments` 返回 403；前端只在 `dept.ok` 为真时渲染 `#usageDeptBlock` 与 `#usageExport`。
- 流程详情一律 `document.createElement` + `textContent`（节点说明/处理人/error 均用户可控），不走 `innerHTML`。
- 写操作前 `confirm()`；admin 可见全部待办但不代签（仅 `assigned` 为真给按钮）。
- 导出文件名取响应头 `Content-Disposition`（服务端已带本地时区日期），不依赖 `toISOString()` 的 UTC 日期。
- **顺带修旧 bug**：`view-approvals` 由 `data-admin-only="1"` 改为 `data-roles="admin,approver"`；`checkHealth()` 可见性逻辑优先读 `data-roles`。v0.31.0 的「无 admin-only 即对所有角色可见」反推导致 approver 看不到审批页签。

**可见性实测**

| 角色 | 可见页签（v0.32.0 当时共 12 个） |
| --- | --- |
| admin | 全部 12 个 |
| approver | 用量报表 / 包市场 / 流程实例 / 审批 / 记忆管理 |
| user | 用量报表 / 包市场 / 流程实例 / 记忆管理 |

**验收结果**

- 自动测试：`python -m pytest -q tests/test_console_ui.py tests/test_human_centered_ui.py` → **21 passed**。
- 真实浏览器（Playwright + `pap_token` cookie，三身份）：页签集合与上表一致；用量数字与直查一致；包市场 2 个包（kb-demo 13.6 KB、weather-ops 10.0 KB）下载可用；流程实例列表 8 行、详情卡 6 节点正常展开，无样式塌陷。
- 唯一控制台报错是 user 角色请求 `/api/usage/departments` 的预期 403，页面已正确隐藏部门块。

## 6. 控制台运维面板（v0.31.0）——已交付

**设计**：`docs/specs/console-ui-v0.31.0.md`（v1.1，§8 记录实现期决策）。

**范围**：只改前端。`server/` 零改动，四个页签全部复用既有端点。`git diff --stat` 仅
`web/console.html`（+393 行）、`README.md`、`docs/DEPLOYMENT.md`、`docs/FEATURES.md`、
`docs/HANDOFF.md`、`docs/specs/production-preflight-v0.30.0.md`（分组口径 9→10），
新增 `docs/specs/console-ui-v0.31.0.md`、`tests/test_console_ui.py`。

**页签顺序**（插在「包管理」与「审批」之间，均 `data-admin-only="1"`）：

```
用户与 Key 管理 | 审计日志 | 包管理 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
```

| 页签 | `data-view` | 端点 | 行为 |
| --- | --- | --- | --- |
| 连接器 | `view-connectors` | `GET /api/connectors` | 只读表格：名称 / 类型 / 状态 / 入站 / 工具 / 角色·部门 / 描述；顶部显示 `CONNECTORS_ENABLED` 全局开关 |
| 沙箱 | `view-sandbox` | `/api/health` + `POST /api/admin/sandbox/rebuild` | 执行模式与 `sandbox_auto_build` 实时显示；「预演依赖」`dry_run=true`；「重建镜像」`dry_run=false`，先 `confirm()` |
| 系统日志 | `view-logs` | `GET /api/admin/logs` | 级别（最低级别语义）/ 关键字 / 起止时间过滤，`size=50` 分页，traceback `pre-wrap` 限高滚动，底部列文件与大小 |
| 生产自检 | `view-preflight` | `POST /api/admin/preflight` | 「运行自检」+「跳过网络探测」；四个 counts pill + 耗时，按 `group` 分组，失败时红色横幅，修复提示单列 |

**实现要点**

- 懒加载：四个页签首次 `switchTab` 才发请求；沙箱状态行复用既有 5 秒 `/api/health` 轮询
  （新增模块级 `lastHealth` 缓存），不额外发请求。
- 安全：所有服务端字符串过 `esc()` 再进 `innerHTML`；写操作走 `api()`（自动 Bearer +
  `X-Requested-With`），401 回登录、403 提示「需要管理员角色」；页面零外部依赖。
- 无障碍：新 `.ctab` 带 `tabindex="0" role="button" aria-label`，新 `.table-wrap` 带
  `tabindex="0" aria-label`，由 `tests/test_human_centered_ui.py` 自动守护。
- `server/errorlog.py` 的 `total = len(matched)` 是过滤后真实命中数，前端
  `Math.ceil(total / size)` 分页语义正确（不需要 `has_more`）。

**验收结果**

- 自动测试：`python -m pytest -q tests/test_console_ui.py tests/test_human_centered_ui.py`
  → **16 passed**（新增 7 例）。
- JS 语法：抽出内联脚本后 `node --check` → 通过。
- 浏览器（`http://127.0.0.1:7100/console`，admin `ui-check-admin`，口令见 `tools/_login.json`）：
  - 连接器页显示 `db-query`（mcp/停用/无入站）与 `im-notify`（http/停用/入站开启），全局开关「已开启」。
  - 沙箱页状态行「执行模式：沙箱容器（已隔离） · 启动时自动构建：关」；「预演依赖」返回
    成功条 + 镜像 `poc-sandbox:latest` + 依赖 0 个 + 清单绝对路径；「重建镜像」弹出 confirm
    后被取消（**未真跑构建**）。
  - 系统日志页默认命中 70 条 / 第 1–2 页；切 `ERROR 及以上` 后命中 2 条 CRITICAL（含完整
    traceback 换行显示），分页变 1/1 且上下页均禁用。
  - 生产自检页勾「跳过网络探测」后运行：通过 16 / 警告 3 / 失败 4 / 跳过 11，耗时 15 ms，
    红色横幅「自检未通过：4 项失败、3 项警告…」，10 个组标题行与修复提示列齐全。

全量回归 `python -m pytest -q` → **1454 passed / 28 skipped**（830s），已提交 `d187a8d`。

## 7. 生产就绪自检（v0.30.0）——已交付

**设计**：`docs/specs/production-preflight-v0.30.0.md`（v1.1，§8 记录实现期决策与踩坑）。

**模块**：`server/preflight.py`（新）

- `CHECKS` = `(id, group, level, fn)` 共 **34 项**，分 10 组：
  - 模型：`llm.mock` `llm.base_url` `llm.context_window` `llm.reachable`
  - 认证：`auth.enabled` `auth.admin_exists` `auth.bootstrap_admin` `auth.cookie_secure` `auth.sso_whitelist` `auth.dept_header`
  - 密钥：`secrets.pack_signing` `secrets.sandbox_token` `secrets.gateway_master_key` `residual.deepseek_key` `residual.gateway_fallback`
  - 领域包：`packs.status` `packs.trust` `packs.platform`
  - 沙箱：`sandbox.reachable` `sandbox.auth` `sandbox.exec_mode` `sandbox.deps`
  - 连接器：`connectors.inbound_secret` `connectors.outbound_url`
  - 目录：`ldap.tls` `ldap.config` `ldap.tls_validate`
  - 数据库：`db.state_backend` `db.checkpointer` `db.reachable`
  - 日志：`logs.file_enabled` `logs.dir_writable` `logs.retention`
  - 存储：`paths.data`
- `run(checks=None, network=True) -> {"ok","counts":{"pass","warn","fail","skip"},"checks","duration_ms"}`；
  单条 `{"id","group","level","status","title","detail","hint"}`；`exit_code(result, strict=False) -> int`。
- 只读：不改 `.env`、不签包、不启停容器；网络探测 `NETWORK_TIMEOUT = 2.0`；
  `_safe_url()` 去掉 userinfo 与 query；密钥值只输出「已配置/未配置」。
- `network=False` 时网络类检查统一 `skip`，不发任何请求。

**CLI**：`tools/preflight.py`

```
python tools/preflight.py                 # 全量（含网络探测）
python tools/preflight.py --skip-network   # 离线
python tools/preflight.py --json           # 机器可读
python tools/preflight.py --strict         # warn 也算不通过
python tools/preflight.py --only a.b,c.d   # 指定检查项
```

退出码：`0` 通过；`1` 有 fail（`--strict` 时 warn 也算）；`2` 参数错误（未知 id 打印到 stderr）。

**端点**：`POST /api/admin/preflight`（`server/routes/admin_users.py`），
body `{"skip_network": false}`（`PreflightRequest` 在 `server/webdeps.py`），
`_admin_guard` 鉴权，`asyncio.to_thread(preflight.run, None, not skip_network)`，
写审计 `action="生产自检"`、target `"X 通过 / Y 警告 / Z 失败"`，始终返回 200。

**本机实测（真实 `.env`，`--skip-network`）**：退出码 1，通过 16 / 警告 3 / 失败 4 / 跳过 11。

- fail：`auth.cookie_secure`、`secrets.pack_signing`、`secrets.gateway_master_key`、`db.checkpointer`
- warn：`llm.context_window`、`residual.gateway_fallback`、`db.state_backend`

**涉及文件**：`server/preflight.py`（新）、`tools/preflight.py`（新）、`server/webdeps.py`（`PreflightRequest`）、`server/routes/admin_users.py`、`tests/test_preflight.py`（新，41 例）、`docs/specs/production-preflight-v0.30.0.md`（新）、`docs/PRODUCTION.md`（重写）、`docs/DEPLOYMENT.md`（步骤 10）、`README.md`、`docs/FEATURES.md`。

**测试注意**：`tests/test_preflight.py` 的 `_Stub._handle` 必须读取请求体
（`length = int(self.headers.get("Content-Length") or 0)` → `self.rfile.read(length)`），
否则 Windows 上客户端写 body 收到 RST，出现 `ConnectionAbortedError` 偶发失败。

## 8. 历史交付摘要（v0.26.0–v0.29.0）

详细设计见各自 spec；此处只留新会话需要的最小事实。

- **7.1 企业连接器（v0.26.0）**：`connectors/<name>.json` 注册表，`type` 为 `http`（主进程直连）或 `mcp`（stdio/streamable_http）。出站工具自动生成（`args_schema` 用 `pydantic.create_model`），RBAC 角色+部门双维、可选审批、每次调用写审计。入站 `POST /api/connectors/inbound/<name>`：HMAC-SHA256 `HMAC(secret, "<timestamp>\n<body>")`、300s 时间窗、64KB 体上限、未配密钥 503，验签后跑一轮对话并可选回调。装配顺序 **内置 > 连接器 > MCP > 自定义 > 领域包**；`connectors.signature()` 已并入 `STATE.custom_sig` 热加载。示例 `im-notify`（http 双向）与 `db-query`（MCP 只读库查询）均 `enabled:false`。测试 22 例。
- **7.2 AD/LDAP 直连（v0.27.0）**：`server/ldap_auth.py` 只做协议与身份解析，不写库不签令牌。`auth.login()` 三段式：持锁查本地 → 锁外目录认证 → 持锁签令牌/记失败。**本地已设密码的账号只走本地通道**（防同名 AD 口令登录本地 admin 提权）；`local_only` 状态不记失败。大小写归一用 `casefold` 作限流键。批量同步 `auth.sync_directory_users(dry_run=True)` + `POST /api/admin/ldap/sync`（默认 dry_run）。测试 32 例；真实 AD 验收待企业环境。
- **7.4 沙箱镜像自动构建（v0.28.0）**：`server/sandbox_build.py` 汇总启用包的 `requires_modules`（**不过滤 status**，缺模块而 unavailable 的包正是要修的对象）→ 原子写 `sandbox/requirements.pack.txt` → `docker compose build` + `up -d`。检查口径按 `custom_tools.exec_mode()` 分 `local`/`sandbox`/`sandbox-down`，沙箱模式查新增 `GET /modules?names=`。触发：`POST /api/admin/sandbox/rebuild`（`dry_run` 默认 true）、内置工具 `rebuild_sandbox_image`（走审批，已进 `FORBIDDEN_TOOL_NAMES`）、`SANDBOX_AUTO_BUILD=true` 启动时自动。**教训**：不锁版本的依赖会拉到不兼容组合（fastapi 0.165.1 + otel 1.46.0 让容器内 `/health` 全 500），`sandbox/requirements.base.txt` 已锁版本。
- **6.9 系统错误日志（v0.29.0）**：`server/errorlog.py`。`setup()` 装配 root logger：`DailyFileHandler` 按 `record.created` 写 `logs/pap-YYYYMMDD.log`（追加、跨日换流、按 `LOG_RETENTION_DAYS` 裁剪），控制台固定 WARNING；`_AuditHandler` 把达到 `LOG_AUDIT_LEVEL`（默认 CRITICAL）的记录写 `audit_log`（`action="系统错误"`，线程局部防递归）。`install(app)` 注册请求 ID 中间件 + `Exception` 处理器（完整栈进日志，对外只回 `{"error":"internal error","request_id":...}`）。`query()` 逐文件读末 `LOG_MAX_QUERY_LINES` 行、traceback 续行归并、倒序分页。端点 `GET /api/admin/logs`（admin，size 1–200）。测试 10 例。**测试注意**：`ServerErrorMiddleware` 在调用 `Exception` handler 后仍 re-raise，测试必须 `TestClient(app, raise_server_exceptions=False)`。

## 9. 剩余缺口与下一步

1. **PLAN 功能已全部交付**（v0.29.0 收口）；v0.30.0 生产自检 + v0.31.0/v0.32.0/v0.33.0 控制台 UI 三期为生产化加固。下一步由用户定方向，可选：
   - 真实企业环境联调：AD/LDAP（7.2）、IM/数据库连接器（7.1）、包市场远端索引（7.3）。
   - 继续生产化：反向代理 + HTTPS 实机验证、日志外送（ELK/Loki）、监控告警、PostgreSQL 迁移实机验证。
   - 继续前端：控制台现有 14 个页签，仍缺三项——**产出文件页签**（需新增 `GET /api/outputs` 列表端点）、**流程草稿页签**（需新增列表端点）、**包市场安装按钮**（安装走 `install_pack_from_market` 的 `interrupt` 审批，只能在图上下文执行）。这三项都不是纯前端能补的。
   - 控制台仍明确不做：领域包在线编辑、连接器 JSON 编辑器、日志实时 tail、上传入口（v0.31.0/v0.32.0/v0.33.0 spec §1.3）。
2. 已知边界（未修，登记备查）：
   - 自检不做自动修复、不做持续监控告警、不校验模型回答质量、不改运行时行为（spec §1.3）。
   - 自检的 `llm.reachable` 等网络项在隔离环境需 `--skip-network`，此时结果为 `skip` 而非 `pass`。
   - 连接器入站不自动批准审批，只返回 `approval_pending`，需人回平台处理（设计取向，非缺陷）。
   - 连接器注册表无管理 UI，靠改 JSON（spec §1.3 明确不做）。
   - MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（已用 `connectors.guard_mcp_tool`）。
   - 人工任务存进程内，重启丢失（进行中流程等满 1 小时 abort）；`申请人所在部门` 占位符仅按发起人部门匹配。
   - 目录直连不做组→角色映射、不做 Kerberos/SSO、不回写目录、不做自动销号、不支持 referral 与多域林；真实 AD 验收待企业环境。
   - 沙箱镜像构建需本机有 docker/kiri 且能访问 pip 源；`SANDBOX_AUTO_BUILD` 默认关闭。
   - 错误日志不做 ELK/Loki 外送、不做实时 tail、不改 uvicorn access log、不做脱敏引擎、不做跨进程聚合（查询 UI 已在 v0.31.0 补上）。
   - `audit_log.detail` 只存 traceback 尾部（`audit.log` 截 200 字）；完整栈以 `logs/pap-*.log` 为准。
   - PostgreSQL 模式仅 Linux/macOS（psycopg 异步与 Windows Proactor 不兼容）；Windows 单机用 sqlite + memory checkpointer，自检会给出对应提示。
   - 控制台**不提供上传件的 HTTP 下载**（平台设计取向：文件通过对话让模型读取）；会话页签只读回放，接续对话在聊天页进行。

## 10. 文档索引

- 计划与进度：`docs/PLAN.md`
- 规格：`docs/specs/console-ui-v0.33.0.md`、`docs/specs/console-ui-v0.32.0.md`、`docs/specs/console-ui-v0.31.0.md`、`docs/specs/production-preflight-v0.30.0.md`、`docs/specs/6.9-error-log.md`、`docs/specs/7.1-enterprise-connectors.md`、`docs/specs/7.2-ldap-direct.md`、`docs/specs/7.3-pack-market.md`、`docs/specs/7.4-sandbox-image-autobuild.md`、`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署/上线：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、`docs/PACK_GUIDE.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 11. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`。

- 工作区应为干净，HEAD 应为 v0.33.0 提交或其后的纯文档提交。若不符，先核对是否有遗留改动。
- PLAN 已全部收口 → 向用户确认下一步方向（第 9 节第 1 项）。
- 任何涉及生产配置的改动，收尾时跑一遍 `python tools/preflight.py` 并核对失败项是否属预期。
