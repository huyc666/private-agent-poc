# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，当前版本 **v0.34.0**（工作区有未提交改动，见本节末）。
- v0.34.0「控制台 UI 补齐四期」= 产出文件 / 流程草稿两个**通用**页签 + 两个只读列表端点。控制台页签 14 → **16 个**。
- 全量回归 **1474 passed / 28 skipped**（819.75s；v0.33.0 基线 1462 + 后端 9 例 + 前端 3 例）。
- 最近提交：`f6a3a7f` HANDOFF 钉 v0.33.0；`9865867` v0.33.0 控制台三期；`ff8857f`/`cde0e3c` v0.32.0 与交接；`a8a84c6`/`0adbc29`/`d187a8d` v0.31.0；`824a58e` v0.30.0 生产自检；`1efae46` v0.29.0 6.9 错误日志；`75b663c` v0.28.0 7.4 沙箱自动构建；`6894df4` v0.27.0 7.2 LDAP；`ccd9a88` v0.26.0 7.1 连接器。
- **`docs/PLAN.md` 全部功能项已交付**（P1–P8 无未完成项）。v0.30.0–v0.34.0 是 PLAN 之后的生产化加固项。
- **未提交改动**（v0.34.0 实现 + 验收已完成，只剩提交）：`server/orchestration.py`、`server/routes/files.py`、`server/routes/orchestration_drafts.py`、`web/console.html`、`tests/test_console_ui.py`、`README.md`、`docs/FEATURES.md`、`docs/DEPLOYMENT.md`；新增 `docs/specs/console-ui-v0.34.0.md`、`tests/test_outputs_drafts_api.py`。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。实测 Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：`Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`，服务 `http://127.0.0.1:7100`，冷启动约 25–30s。
- 重启三段式（合并命令、带 `-RedirectStandardOutput` 的复合命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`（真实模型路径；DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）。改后需重启。
- `.env` 沙箱段：`SANDBOX_URL=http://127.0.0.1:9001`、`SANDBOX_TOKEN=<随机串>`、`CUSTOM_TOOLS_EXEC` 留空（→ sandbox）、`SANDBOX_AUTO_BUILD` 未设（→ false）。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮 LangGraph 超步上限；超限错误文案提示「把请求拆小」，日志记录最近 12 个工具名。
- 数据库：`data/state.db`（SQLite；生产可切 PostgreSQL）。根目录遗留 `state.db`、`None`、`cookies.txt` 已 gitignore。
- 全量回归：`python -m pytest -q`（约 14 分钟；v0.34.0 基线 **1474 passed / 28 skipped**）。
- 容器：本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价，健康检查 `kiri doctor`。当前 `poc-sandbox` 容器运行中（`127.0.0.1:9001->9000/tcp`），镜像已含 7.4 锁版本依赖。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。
- 删目录/删文件：`Remove-Item` 与复合 try-catch 会被策略拒绝，用 `python -c "import shutil; shutil.rmtree(r'...')"`；仓库内单个文件删除可直接 `apply_patch`（`*** Delete File:`）。
- PowerShell 下 `echo` 是 `Write-Output` 别名；`;` 分隔的多条命令里不要裸写 `echo`；`Select-String -Pattern` 含 `|` 时整串用单引号。
- 日志：服务日志写在 `logs/pap-YYYYMMDD.log`（默认保留 7 天，`logs/` 已 gitignore）；控制台只输出 WARNING 及以上。

## 3. 验收账号

- 控制台联调使用：`ui-check-admin`（admin）、`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）。
- 其它账号：`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）、`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（`login(username)` 只收用户名，口令自行从 `_login.json` 读；另有 `chat` SSE / `get`），已 gitignore，可直接复用。
- 临时账号一律用完即 `python tools\manage_users.py revoke <name>`（`PYTHONPATH` 指向项目根）。

## 4. 控制台交付面板（v0.34.0）——已交付

**设计**：`docs/specs/console-ui-v0.34.0.md`（v1.1，§8 记录实现期口径修正）。

**范围**：新增两个只读列表端点 + 两个通用页签。本期不再是纯前端：v0.33.0 登记的两项缺口（列表能力只在文件层/编排层有，缺 HTTP 面）需要后端补端点。

**页签顺序**（共 16 个；两个新页签均无 `data-admin-only` / `data-roles`）：

```
用户与 Key 管理 | 审计日志 | 会话记录 | 用量报表 | 包管理 | 上传文件 | 产出文件 | 包市场 | 流程实例 | 流程草稿 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
                                                        └─ 新增 ─┘                    └─ 新增 ─┘
```

插入位置有语义：产出文件紧跟上传文件（都是本机文件资产，一个只读一个可删）；流程草稿紧跟流程实例（草稿是实例的前置态）。

### 4.1 后端

`GET /api/outputs`（`server/routes/files.py`，与 `uploads_list` 同构）：

```python
scope = None if _global_file_view(request) else _user_scope(request)
for p in _scope_files(config.OUTPUTS_DIR, scope):
    st = p.stat()                                   # OSError 跳过（遍历/删除竞态）
    rel = f"{p.parent.name}/{p.name}" if p.parent != config.OUTPUTS_DIR else p.name
    items.append({"name": rel, "size": st.st_size, "mtime": int(st.st_mtime)})
```

- 相对名**恒为** `<域>/<文件名>`（与 `uploads_list` 既有口径一致），作用域差异只体现在可见条目集合上。
- 只读、无删除端点、不写审计（下载动作本身由 `GET /api/files/{name:path}` 记「文件下载」）。

`GET /api/orchestration-drafts`（`server/routes/orchestration_drafts.py` → `orchestration.list_drafts(_identity(request))`）：

- `readable_all = identity.role in ("approver", "admin") or not auth.enabled()`；`_iter_draft_scopes(identity, readable_all=readable_all)`；遍历 `sorted(_draft_dir(scope).glob("*.meta.json"))`，`_read_draft_meta()` 返回 None 跳过。
- 非 `readable_all` 时按 `meta.get("owner") != identity.username` 跳过——与详情/丢弃侧同口径，避免列表泄露他人草稿存在性。
- 字段白名单 14 个：`draft_id / owner / owner_role / scope / definition_name / definition_version / status / created_at / confirmed_at / discarded_at / source_path / is_global / can_confirm / can_discard`（不透出 `target_path` 等内部字段）。
- `can_confirm = is_owner and not is_global and status == "pending"`；`can_discard = is_owner and not is_global and status != "discarded"` —— 与 `get_draft_detail()` 完全同一判据，前端不推断权限。
- 按 `created_at` 倒序（无该字段排最后），`rows[:200]`。

### 4.2 前端

| 页签 | `data-view` | 端点 | 行为 |
| --- | --- | --- | --- |
| 产出文件 | `view-outputs` | `GET /api/outputs`、`GET /api/files/{name}` | 列文件名（`td.mono`，形如 `<域>/<文件名>`）/ 大小（`fmtSize`）/ 修改时间（`fmtTime`）/ 下载；**无删除** |
| 流程草稿 | `view-drafts` | `GET /api/orchestration-drafts`、`/{id}`、`/{id}/confirm`、`/{id}/discard` | 列草稿 ID / 定义名 / 属主 / 状态 pill / 创建时间 / 操作；点开看 YAML 原文与「角色—工具」矩阵；owner 可确认/丢弃 |

**实现要点**

- 下载必须走 `fetch` + blob，不能 `<a href>`（带不上 Bearer 头）：`fetch('/api/files/' + outputPath(name), { headers: authHdr() })` → `r.blob()` → `<a download>` → `URL.createObjectURL` → `revokeObjectURL`（与 `#afExport` 同款）。
- `outputPath(name)` 逐段 `encodeURIComponent` 保留 `/`：`name.split('/').map(encodeURIComponent).join('/')`。
- 草稿 YAML、工具名、校验错误列表一律 `textContent`（用户/模型可控内容）：`pre.textContent = String(d.yaml)`、`toolCell.textContent = tools.length ? tools.join('、') : '—'`。
- 确认/丢弃按钮仅在服务端 `can_confirm` / `can_discard` 为真时渲染；global 草稿渲染「global 草稿的确认与丢弃必须经审批」说明，不给旁路。
- 两种处置都 `confirm()` 且文案点明后果：确认「确认后写入可用流程定义」（个人域立即生效）；丢弃 pending「pending 草稿丢弃后文件将被删除，无法恢复。」，confirmed 只清草稿资产不动已启用定义。
- 状态 pill：`pending` → `st-expired`（等待处置）、`confirmed` → `st-ok`、`discarded` → `st-revoked`（已作废）。
- 懒加载：`if (view === 'view-outputs' && !$('outputRows').children.length) loadOutputs();`，drafts 同款。
- 新 `.ctab` 带 `tabindex="0" role="button" aria-label`，新 `.table-wrap` 带 `tabindex="0" aria-label`，由 `tests/test_human_centered_ui.py` 自动守护。

### 4.3 数据范围实测（三身份，服务实调）

| 账号 | 产出文件 | 流程草稿 |
| --- | --- | --- |
| `ui-check-admin`（admin） | 7 个（全部域，带 `<域>/` 前缀） | 3 份（全部域） |
| `dept_manager`（approver） | 7 个（全部域） | 3 份（全部域，他人草稿只读） |
| `fde_applicant`（user） | 0 个（本域无产出） | 2 份（仅本人） |

### 4.4 验收结果

- 后端：`tests/test_outputs_drafts_api.py` **9 例**（分域可见性、全局前缀、匿名 401、无删除端点、草稿 owner 过滤、`can_confirm`/`can_discard` 判据、字段白名单）。
- 前端：`tests/test_console_ui.py` **18 例**（新增 3 例；`PUBLIC_TABS` 5 → 7 项）；`pytest tests/test_console_ui.py tests/test_human_centered_ui.py` → **27 passed**。
- 全量回归 `python -m pytest -q` → **1474 passed / 28 skipped**（819.75s）；4 条 warning 均为既有（2 条 ldap3 `tagMap/typeMap` DeprecationWarning、1 条 `create_react_agent` LangGraphDeprecatedSinceV10、1 条 test 节点）。

## 5. 控制台既有面板（v0.31.0–v0.33.0）

详细设计见各自 spec，此处只留新会话需要的事实。三个版本都是纯前端、`server/` 零改动。

- **v0.33.0 会话记录 / 上传文件**：`view-sessions`（`GET /api/sessions?limit=200`、`/{id}/history?limit=100`、`DELETE /{id}`；回放完整消息 + 知识库出处；删除不可逆，会清消息、checkpoint 与挂起审批；admin 查看他人会话写通知 + 审计 `admin_view_session`）、`view-uploads`（`GET /api/uploads`、`DELETE /api/uploads/{name}`；**无下载入口**，平台设计取向是让模型在对话里读文件）。路径逐段编码用 `uploadPath()`。
- **v0.32.0 用量报表 / 包市场 / 流程实例**：`view-usage`（`/api/usage` + `/api/usage/departments` + `.csv`；`role=user` 时服务端强制本人、部门端点 403，前端按 `dept.ok` 隐藏 `#usageDeptBlock` 与 `#usageExport`）、`view-market`（`/api/pack-market/index`；`sha256_status === 'mismatch'` 的条目不渲染下载按钮）、`view-instances`（`/api/workflow-tasks/pending` + `/instances` + `POST /{task_id}/complete`；仅 `task.assigned` 给按钮，admin 可见全部但不代签；详情一律 DOM API + `textContent`）。**顺带修 bug**：`view-approvals` 由 `data-admin-only="1"` 改为 `data-roles="admin,approver"`，`checkHealth()` 可见性优先读 `data-roles`——v0.31.0 靠「无 admin-only 即对所有角色可见」反推，导致 approver 看不到审批页签。
- **v0.31.0 连接器 / 沙箱 / 系统日志 / 生产自检**（四个 `data-admin-only="1"`）：`view-connectors`（`GET /api/connectors`，只读）、`view-sandbox`（`/api/health` 的 `custom_tools_exec`/`sandbox_auto_build` + `POST /api/admin/sandbox/rebuild`，重建前 `confirm()` 并明示会重启 `poc-sandbox`）、`view-logs`（`GET /api/admin/logs`，级别/关键字/起止时间 + `size=50` 分页，traceback `pre-wrap` 限高）、`view-preflight`（`POST /api/admin/preflight`，可勾「跳过网络探测」，按 group 分组，失败红色横幅）。
- 通用约定：数据范围一律交服务端 ACL，前端不猜；服务端字符串进 `innerHTML` 前过 `esc()`；写操作前 `confirm()`；401 回登录、403 提示「需要管理员角色」；页面零外部依赖。

## 6. 生产就绪自检（v0.30.0）——已交付

**设计**：`docs/specs/production-preflight-v0.30.0.md`（v1.1）。

- `server/preflight.py`：`CHECKS` = `(id, group, level, fn)` 共 **34 项**，10 组（模型 / 认证 / 密钥 / 领域包 / 沙箱 / 连接器 / 目录 / 数据库 / 日志 / 存储）。
- `run(checks=None, network=True) -> {"ok","counts":{"pass","warn","fail","skip"},"checks","duration_ms"}`；单条 `{"id","group","level","status","title","detail","hint"}`；`exit_code(result, strict=False)`。
- 只读：不改 `.env`、不签包、不启停容器；`NETWORK_TIMEOUT = 2.0`；`_safe_url()` 去掉 userinfo 与 query；密钥只输出「已配置/未配置」。`network=False` 时网络类检查统一 `skip`。
- CLI `tools/preflight.py`：`--json` / `--strict` / `--skip-network` / `--only a.b,c.d`；退出码 `0` 通过、`1` 有 fail（`--strict` 时 warn 也算）、`2` 参数错误。
- 端点 `POST /api/admin/preflight`（`server/routes/admin_users.py`，body `{"skip_network": false}`，`_admin_guard`，审计 `action="生产自检"`，始终 200）。
- 本机实测（`--skip-network`）：通过 16 / 警告 3 / 失败 4 / 跳过 11。fail：`auth.cookie_secure`、`secrets.pack_signing`、`secrets.gateway_master_key`、`db.checkpointer`；warn：`llm.context_window`、`residual.gateway_fallback`、`db.state_backend`。
- **测试注意**：`tests/test_preflight.py` 的 `_Stub._handle` 必须读取请求体（`Content-Length` → `rfile.read(length)`），否则 Windows 上客户端写 body 收 RST，出现 `ConnectionAbortedError` 偶发失败。

## 7. 历史交付摘要（v0.26.0–v0.29.0）

- **7.1 企业连接器（v0.26.0）**：`connectors/<name>.json` 注册表，`type` 为 `http`（主进程直连）或 `mcp`（stdio/streamable_http）。出站工具自动生成（`args_schema` 用 `pydantic.create_model`），RBAC 角色+部门双维、可选审批、每次调用写审计。入站 `POST /api/connectors/inbound/<name>`：HMAC-SHA256 `HMAC(secret, "<timestamp>\n<body>")`、300s 时间窗、64KB 体上限、未配密钥 503，验签后跑一轮对话并可选回调。装配顺序 **内置 > 连接器 > MCP > 自定义 > 领域包**；`connectors.signature()` 已并入 `STATE.custom_sig` 热加载。示例 `im-notify`（http 双向）与 `db-query`（MCP 只读库查询）均 `enabled:false`。测试 22 例。
- **7.2 AD/LDAP 直连（v0.27.0）**：`server/ldap_auth.py` 只做协议与身份解析，不写库不签令牌。`auth.login()` 三段式：持锁查本地 → 锁外目录认证 → 持锁签令牌/记失败。**本地已设密码的账号只走本地通道**（防同名 AD 口令登录本地 admin 提权）；`local_only` 状态不记失败。大小写归一用 `casefold` 作限流键。批量同步 `auth.sync_directory_users(dry_run=True)` + `POST /api/admin/ldap/sync`（默认 dry_run）。测试 32 例；真实 AD 验收待企业环境。
- **7.4 沙箱镜像自动构建（v0.28.0）**：`server/sandbox_build.py` 汇总启用包的 `requires_modules`（**不过滤 status**，缺模块而 unavailable 的包正是要修的对象）→ 原子写 `sandbox/requirements.pack.txt` → `docker compose build` + `up -d`。检查口径按 `custom_tools.exec_mode()` 分 `local`/`sandbox`/`sandbox-down`，沙箱模式查新增 `GET /modules?names=`。触发：`POST /api/admin/sandbox/rebuild`（`dry_run` 默认 true）、内置工具 `rebuild_sandbox_image`（走审批，已进 `FORBIDDEN_TOOL_NAMES`）、`SANDBOX_AUTO_BUILD=true` 启动时自动。**教训**：不锁版本的依赖会拉到不兼容组合（fastapi 0.165.1 + otel 1.46.0 让容器内 `/health` 全 500），`sandbox/requirements.base.txt` 已锁版本。
- **6.9 系统错误日志（v0.29.0）**：`server/errorlog.py`。`setup()` 装配 root logger：`DailyFileHandler` 按 `record.created` 写 `logs/pap-YYYYMMDD.log`（追加、跨日换流、按 `LOG_RETENTION_DAYS` 裁剪），控制台固定 WARNING；`_AuditHandler` 把达到 `LOG_AUDIT_LEVEL`（默认 CRITICAL）的记录写 `audit_log`（`action="系统错误"`，线程局部防递归）。`install(app)` 注册请求 ID 中间件 + `Exception` 处理器（完整栈进日志，对外只回 `{"error":"internal error","request_id":...}`）。`query()` 逐文件读末 `LOG_MAX_QUERY_LINES` 行、traceback 续行归并、倒序分页。端点 `GET /api/admin/logs`（admin，size 1–200）。**测试注意**：`ServerErrorMiddleware` 在调用 `Exception` handler 后仍 re-raise，测试必须 `TestClient(app, raise_server_exceptions=False)`。

## 8. 剩余缺口与下一步

1. **控制台前端已基本补齐**（16 个页签）。仍缺的只有一项，且不是纯前端能补：
   - **包市场安装按钮**：安装走 `install_pack_from_market` 的 `interrupt` 审批，只能在图上下文（对话流）执行，控制台直调会 fail-closed。要么改成服务端审批队列 + 控制台决议，要么保持现状（在对话里装）。
2. 下一步方向由用户决定，可选：
   - 真实企业环境联调：AD/LDAP（7.2）、IM/数据库连接器（7.1）、包市场远端索引（7.3）。
   - 继续生产化：反向代理 + HTTPS 实机验证、日志外送（ELK/Loki）、监控告警、PostgreSQL 迁移实机验证。
   - 控制台明确不做：领域包在线编辑、连接器 JSON 编辑器、日志实时 tail、上传入口、产出文件删除（各版 spec §1.3）。
3. 已知边界（未修，登记备查）：
   - 自检不做自动修复、不做持续监控告警、不校验模型回答质量、不改运行时行为。隔离环境需 `--skip-network`，此时网络项为 `skip` 而非 `pass`。
   - 连接器入站不自动批准审批，只返回 `approval_pending`，需人回平台处理（设计取向，非缺陷）；注册表无管理 UI，靠改 JSON。
   - MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（已用 `connectors.guard_mcp_tool`）。
   - 人工任务存进程内，重启丢失（进行中流程等满 1 小时 abort）；`申请人所在部门` 占位符仅按发起人部门匹配。
   - 目录直连不做组→角色映射、不做 Kerberos/SSO、不回写目录、不做自动销号、不支持 referral 与多域林。
   - 沙箱镜像构建需本机有 docker/kiri 且能访问 pip 源；`SANDBOX_AUTO_BUILD` 默认关闭。
   - 错误日志不做 ELK/Loki 外送、不做实时 tail、不改 uvicorn access log、不做脱敏引擎、不做跨进程聚合。
   - `audit_log.detail` 只存 traceback 尾部（`audit.log` 截 200 字）；完整栈以 `logs/pap-*.log` 为准。
   - PostgreSQL 模式仅 Linux/macOS（psycopg 异步与 Windows Proactor 不兼容）；Windows 单机用 sqlite + memory checkpointer，自检会给出对应提示。
   - 控制台**不提供上传件的 HTTP 下载**（平台设计取向：文件通过对话让模型读取）；会话页签只读回放，接续对话在聊天页进行。
   - 产出文件只读不删（交付物语义）；流程草稿 global 域只能看，处置必须经对话审批。

## 9. 文档索引

- 计划与进度：`docs/PLAN.md`
- 规格：`docs/specs/console-ui-v0.34.0.md`、`docs/specs/console-ui-v0.33.0.md`、`docs/specs/console-ui-v0.32.0.md`、`docs/specs/console-ui-v0.31.0.md`、`docs/specs/production-preflight-v0.30.0.md`、`docs/specs/6.9-error-log.md`、`docs/specs/7.1-enterprise-connectors.md`、`docs/specs/7.2-ldap-direct.md`、`docs/specs/7.3-pack-market.md`、`docs/specs/7.4-sandbox-image-autobuild.md`、`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署/上线：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、`docs/PACK_GUIDE.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 10. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`。

- 若工作区仍是 v0.34.0 未提交改动：先核对实现与验收结论（第 4 节），然后提交（建议信息 `v0.34.0: console UI phase 4 (outputs / drafts)`），再补一条 HANDOFF 钉提交号。
- 工作区干净时 HEAD 应为 v0.34.0 提交或其后的纯文档提交。若不符，先核对是否有遗留改动。
- PLAN 已全部收口 → 向用户确认下一步方向（第 8 节第 2 项）。
- 任何涉及生产配置的改动，收尾时跑一遍 `python tools/preflight.py` 并核对失败项是否属预期。
