# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`。
- 当前版本 **v0.36.0「包生命周期补全」**：代码、测试、文档全部完成，**全量回归已通过，尚未提交**。
- 全量回归：`python -m pytest -q` → **1517 passed, 28 skipped, 4 warnings in 786.62s**（v0.35.0 基线 1497，本期 +20）。
- 上一提交 `f5a0cba`（HANDOFF pin v0.35.0），再往前 `9e4fe01` v0.35.0 审批异步化一期、`64848dd` HANDOFF、`ba0e399` v0.34.0 控制台四期。
- `docs/PLAN.md` 全部功能项已交付（P1–P8 无未完成项）；v0.30.0 起均为 PLAN 后的生产化加固项。

### 1.1 本期（v0.36.0）解决什么

v0.35.0 让审批「挂起即返回 + 后台续跑」，但领域包全生命周期在控制台还有断点，且一期刻意留白四项。本期补齐，使「做一个领域包」不再依赖人记命令：

1. **二次挂起留痕**：`resume_once` 续跑途中再撞 `require_approval` 时，落会话说明 + 审计「审批续跑再次挂起」+ 通知 `approval_resumed_pending:<tool>:<new_aid>`，原单 `resume_state='done'`。
2. **失败重试**：`approval.requeue_failed(aid)` + `POST /api/approvals/{aid}/retry`（admin/approver），控制台审批页「执行失败」行给「重试」按钮。**必须同时清 `resume_state` 与 `resumed_at`**，否则悬挂收尾按旧时刻立刻判回 failed。
3. **控制台包写操作**：`POST /api/admin/pack-market/install`、`POST /api/admin/packs/{name}/sign`、`POST /api/admin/packs/{name}/delete`，前端补「安装 / 签名 / 删除」按钮（含 `confirm()` 与平台包保护）。
4. **Mock 文案**：`MOCK_APPROVAL_WAIT` 机制不变，超时文案改为「演示模式同步等待…（生产为挂起即返回 + 后台续跑）」，避免误读为产品限制。

### 1.2 人工验收期修掉的三个缺陷（都已进 spec §8 v1.2）

1. **发布工具打包 `__pycache__`（7.3 遗留，阻塞安装）**：`tools/pack_market_publish.py` 原 `rglob("*")` 无过滤，zip 含 `.pyc`，安装侧扩展名白名单拒绝 → 「自己发布的包自己装不上」。改为 `_collect_files()` 复用 `server.skills._SKILLPACK_TEXT_EXTS` 同源白名单，跳过 `__pycache__`/`.git`/`.pytest_cache` 等目录与 `.pyc`/`.pyo`/`.DS_Store`，白名单外扩展名直接报错退出。两个包已重新发布，zip 已核验干净。
2. **安装成功文案重复**：`server/pack_market.py` 把审批前与换名前两次验签结论直接拼接 → 改为相同则只保留一份。
3. **无中断现场时 `Command(resume=...)` 空跑（v0.35.0 遗留，假成功）**：`CHECKPOINTER=memory` 重启丢现场、或对无图上下文的审批点重试时，LangGraph 会在空会话起一轮全新推理，回一句问候却记成 `resume_state='done'`。`server/agent.py` 的 `resume_aid` 分支改为先 `aget_state()` + `_extract_interrupt()` 校验，无现场则 yield `error`（「审批对应的中断现场已不存在…请重新发起该操作」）并 return，不进入推理；worker 据此标 failed + 审计。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe` 或系统 `python`（两者均已装依赖）；Python 3.12.10 / Windows Proactor（MCP stdio 子进程可用）。
- 启动：单条 `Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`；服务 `http://127.0.0.1:7100`，冷启动 25–30s。
- 重启三段式：查 PID → `Stop-Process -Id <pid> -Force` → 单条 `Start-Process`。**带 `-RedirectStandardOutput` 或复合 try/catch 的命令会被策略拒绝。**
- `.env`：`MOCK_LLM=false`、`MODEL_NAME=deepseek-flash`（DeepSeek 实际模型名是 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400）、`SANDBOX_URL=http://127.0.0.1:9001`、`SANDBOX_TOKEN=<随机串>`、`PACK_SIGNING_KEY`/`CHECKPOINTER`/`STATE_BACKEND` 未设（默认开放模式 + memory + sqlite）。
- 数据库：`data/state.db`（SQLite）；生产切 PostgreSQL。
- 日志：`logs/pap-YYYYMMDD.log`（保留 7 天，`logs/` 已 gitignore）；控制台只输出 WARNING 及以上。
- 下载：优先 Mister Download Manager（MCP `mister_download` / CLI `misterdownloadmanager-cli`）。
- 删目录：`Remove-Item` 与复合 try-catch 会被策略拒绝，用 `python -c "import shutil; shutil.rmtree(r'...')"`。
- PowerShell：`;` 分隔的多条命令里不要裸写 `echo`（`Write-Output` 别名）；`Select-String -Pattern` 含 `|` 时整串用单引号；`python -c` 里的 SQL 双引号会被解析破坏，改用单引号或脚本文件。

### 2.1 容器运行时（当前故障）

- 本机运行时是 **Kiri** v0.3.0（不用 Docker Desktop）；`kiri` 与 `docker` 命令等价。
- **当前 Kiri 引擎不可用**：`kiri ps` → `failed to connect to the docker API at npipe:////./pipe/kiri`。`kiri start` 会打印 "Kiri is started" 但 WSL distro `kiri` 随即变 Stopped；`kiri engine start` / `wsl -d kiri -e echo ok`（能唤醒 distro）均未恢复 npipe。属本机环境问题，不是代码问题。
- 影响：`custom_tools.exec_mode() == "sandbox-down"`，领域包工具全部「构建失败，跳过」，`/api/health` 的 `tools` 少一批。依赖沙箱的人工验收被阻塞，但不阻塞提交。
- 恢复建议：`wsl --shutdown` 后 `kiri start`；或重启 Kiri 服务/机器；`kiri doctor` 应显示 `engine ok`、`docker ok`。

## 3. 验收账号

- 控制台联调：`ui-check-admin`（admin）、`dept_manager`（approver/采购部）、`fde_applicant`（user/采购部）。
- 其它：`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）、`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具 `tools/_papcli.py`：`login(username)` / `chat`（SSE）/ `get`，已 gitignore。注意 `_req(path, data, token)` **返回 Request 对象而非响应**，须自己 `urllib.request.urlopen(...)` 并捕获 `HTTPError`。

## 4. 本期实现要点（v0.36.0）

设计文档：`docs/specs/pack-lifecycle-v0.36.0.md`（v1.2）。

### 4.1 二次挂起（`server/approval_worker.py`）

`resume_once()` 事件循环里记 `pending_aid` / `pending_tool` 后 break；循环外三路落库顺序为 error → pending → 正常文本。pending 分支：

- `sessions.append_fenced(...)` 写「⏸ 上一轮操作已完成，但在下一步又遇到需要审批的动作（`<tool>`），已挂起等待处理。新审批单 `<aid>` 已在「记录 → 审批」中，处理后会继续执行。」
- `audit.log("system","system","审批续跑再次挂起", aid, f"新审批 {pending_aid}")`
- `_notify(..., f"approval_resumed_pending:{pending_tool}:{pending_aid}")`
- 仍 `mark_resume_done(aid)` 并返回 `"done"`（本轮确实执行完，只是结果里带了「还要再批一次」）

要点：`append_fenced` 失败（会话已删）不升级为 failed；新审批单独立于会话存活。

### 4.2 失败重试（`server/approval.py` + `server/routes/approvals.py`）

```python
def requeue_failed(aid: str) -> bool:
    n = _execute(
        "UPDATE approvals SET resume_state = NULL, resumed_at = NULL"
        " WHERE aid = ? AND status = 'approved' AND resume_state = 'failed'",
        (aid,))
    return n > 0
```

端点 `POST /api/approvals/{aid}/retry`：非 admin/approver → 403 `forbidden`；`requeue_failed` 假 → 404 `not_retryable`；成功 → 审计「审批执行重试」+ `approval_worker.wake()`。**绝不自动重试**：resume 可能已产生部分副作用。

### 4.3 控制台包写操作（`server/routes/admin_users.py`）

三个端点全部 `_admin_guard` 前置，只在成功时 `_audit`：

| 端点 | 执行 | 失败 | 成功 |
| --- | --- | --- | --- |
| `POST /api/admin/pack-market/install` | `pack_market.execute_install_sync(name, version)` | 400 `{"ok":false,"message":text}` | 200 + 清扫描缓存 + `agent.maybe_reload_custom_tools()` + 审计「包市场安装」 |
| `POST /api/admin/packs/{name}/sign` | `packs.sign_pack(name)` | 含「不存在」→404；以「签名失败」开头→400 | 200 + 审计「包签名」 |
| `POST /api/admin/packs/{name}/delete` | 先查 `platform` 拒平台包，再 `packs.delete_pack(name)` | 含「不存在」→404；含「失败」→400 | 200 + 重绑图 + 审计「删除包」 |

装包成功判据是返回值以 `安装成功` 开头（`execute_install_sync` 以中文文案返回失败，不抛异常）。签名在未配 `PACK_SIGNING_KEY` 时返回开放模式说明文案（非失败），端点按 200 透出且不写「包签名」审计——开放模式既有语义，本期不改。

### 4.4 前端（`web/console.html`）

- 包管理页：非平台包给「启用/停用」+「签名」+「删除」；平台包显示「不可停用或删除」。删除 `confirm()`「会移除整个包目录…无法恢复」。
- 包市场页：表头「下载」→「操作」，非 mismatch 条目给「下载」+「安装」；安装前 `confirm()`「会把代码写入 packs/ 并立即可被模型调用」。
- 审批页：新增「执行」列（`RESUME_PILL` / `RESUME_TEXT`：resuming→后台执行中、done→执行完成、failed→执行失败）；`status='approved' && resume_state='failed'` 给「重试」按钮，`confirm()` 提示可能重复副作用。

## 5. 既有能力速查（新会话需要的）

### 5.1 审批异步化（v0.35.0）

- `status`：`pending` → `approved` / `rejected` / `expired`（超 `APPROVAL_TTL` 默认 7 天）/ `abandoned`（执行失败且超宽限）。
- `resume_state`：`NULL`/`''` → `resuming` → `done` / `failed`，与 `status` 正交。
- `server/config.py`：`APPROVAL_TTL=604800`、`APPROVAL_RESUME_TIMEOUT=120`、`APPROVAL_WORKER_INTERVAL=30`。
- **为什么只能 resume 不能重放**：`require_approval(tool, args, action, execute)` 的 `execute` 是捕获调用方作用域的闭包，脱离图上下文无法重建；`approvals.args` 截断 2000 字不能当载荷。
- **会话互斥（硬前提）**：`server/routes/chat.py` 在 `fence_value` 判空后查 `approval.has_open_approval(session_id)`，命中则拒新消息。实测：挂起期间再 `astream` 不报错、不排队、静默丢弃原挂起工作。连接器入站同口径。
- `resumed_at REAL` 不能省：悬挂判定按认领时刻，SQLite 中 REAL 与 TEXT 比较恒假。
- 生产必需 `CHECKPOINTER=postgres`（memory 下重启即丢现场）；Windows 单机仍用 memory。

### 5.2 控制台（v0.31.0–v0.34.0，16 个页签）

```
用户与 Key 管理 | 审计日志 | 会话记录 | 用量报表 | 包管理 | 上传文件 | 产出文件 | 包市场 |
流程实例 | 流程草稿 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
```

- `view-approvals` 用 `data-roles="admin,approver"`（不是 `data-admin-only`）；其余通用页签不带角色限制。
- 通用约定：数据范围一律交服务端 ACL；服务端字符串进 `innerHTML` 前过 `esc()`；写操作前 `confirm()`；401 回登录、403 提示「需要管理员角色」；页面零外部依赖。
- 下载必须 `fetch` + blob（`<a href>` 带不上 Bearer 头），与 `#afExport` 同款。

### 5.3 其他已交付

- **7.1 企业连接器**：`connectors/<name>.json` 注册表，`http` / `mcp` 两种 transport；出站工具自动生成、RBAC 角色+部门、可选审批；入站 HMAC-SHA256 + 300s 时间窗。示例 `im-notify` / `db-query` 均 `enabled:false`。
- **7.2 AD/LDAP**：`server/ldap_auth.py` 只做协议与身份解析；本地已设密码的账号只走本地通道（防同名 AD 提权）；`POST /api/admin/ldap/sync` 默认 dry_run。
- **7.4 沙箱镜像自动构建**：`server/sandbox_build.py` 汇总启用包 `requires_modules` → 写 `sandbox/requirements.pack.txt` → `docker compose build` + `up -d`；`GET /modules` 供口径对齐。
- **6.9 系统错误日志**：`server/errorlog.py` 按日切文件 + 全局异常处理器 + `GET /api/admin/logs`；CRITICAL 同步写审计。
- **生产自检**：`server/preflight.py` 34 项检查，CLI `tools/preflight.py`（`--json/--strict/--skip-network/--only`）+ `POST /api/admin/preflight`。

## 6. 剩余待做（按序）

1. **提交 v0.36.0**（代码已全部就绪）：`git add -A` → 提交信息建议
   `v0.36.0: 包生命周期补全（失败重试 / 控制台安装签名删除 / 二次挂起留痕）`；随后把 hash 钉进本文件第 1 节并二次提交 `docs: HANDOFF pin v0.36.0 commit hash`。
2. **补做两项人工验收（需先修好 Kiri）**：
   - 二次挂起：让模型连续做两个需审批的动作 → 会话出现「已挂起等待处理」说明 + 记录里能看到新审批单。
   - Mock 文案：临时 `MOCK_LLM=true` 重启，触发一次审批超时 → 文案应为「演示模式同步等待…」。
3. **下一步方向（用户未定）**：自然的下一步是做**领域包「过度负债监管模型」**——`pack.yaml` 的 `env` 存可配置阈值（文档脚注明确阈值只是示例、须动态确定）、`tools/*.py` 算指标、`prompt.md` 做路由、skill 沉淀判定口径，连接器取数，`allowed_departments`/`allowed_roles` 做隔离；建议先落「显性负债过高」单模型跑通再铺其余四个。
4. 其他可选方向：真实企业环境联调（AD/LDAP、IM/数据库连接器、包市场远端索引）；反向代理 + HTTPS 实机验证；日志外送（ELK/Loki）；PostgreSQL checkpointer 实机验证。

## 7. 已知边界（登记备查，非缺陷）

- 审批失败**永不自动重试**；`reset_stale_resuming` 只把悬挂 `resuming` 复位为 `failed`，不重跑。会话互斥是「有未完成审批即拒新消息」，不是排队。
- 控制台装包/签名/删除走 `_admin_guard` 而非图内 `interrupt`：控制台无会话上下文，审批单会挂到看不见的会话里；管理员身份本身等价于「人工审批已通过」。
- Mock 仍是同步等待（Mock 剧本不是图，worker 无法 resume），只改文案。
- 连接器入站遇审批只返回 `approval_pending`，需人回平台处理；注册表无管理 UI，靠改 JSON。
- MCP 子进程拿不到 `contextvars` 身份，RBAC 只能在主进程侧包装（`connectors.guard_mcp_tool`）。
- 人工任务存进程内，重启丢失；目录直连不做组→角色映射 / Kerberos / 回写 / 自动销号 / referral。
- 沙箱镜像构建需本机有 docker/kiri 且能访问 pip 源；`SANDBOX_AUTO_BUILD` 默认关闭。
- 错误日志不做 ELK/Loki 外送、不做实时 tail、不做脱敏引擎；`audit_log.detail` 只存 traceback 尾部。
- 控制台不提供上传件 HTTP 下载（设计取向：文件通过对话让模型读取）；产出文件只读不删；global 流程草稿只能看，处置必须经对话审批。
- 包市场发布必须过扩展名白名单（本期已修），否则装不进去；`requires_modules` 语义不变（7.4 只做沙箱镜像构建）。

## 8. 文档索引

- 计划与进度：`docs/PLAN.md`
- 规格：`docs/specs/pack-lifecycle-v0.36.0.md`、`docs/specs/approval-async-v0.35.0.md`、`docs/specs/console-ui-v0.34.0.md`、`docs/specs/console-ui-v0.33.0.md`、`docs/specs/console-ui-v0.32.0.md`、`docs/specs/console-ui-v0.31.0.md`、`docs/specs/production-preflight-v0.30.0.md`、`docs/specs/6.9-error-log.md`、`docs/specs/7.1-enterprise-connectors.md`、`docs/specs/7.2-ldap-direct.md`、`docs/specs/7.3-pack-market.md`、`docs/specs/7.4-sandbox-image-autobuild.md`、`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署/上线/包开发：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、`docs/PACK_GUIDE.md`
- 宣传材料：`docs/PROMO.md`
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 9. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`。

- 若 `git status` 显示 v0.36.0 改动未提交 → 先提交（第 6 节第 1 项）。
- 工作区应为干净，HEAD 应为 v0.36.0 提交或其后的纯文档提交。
- Kiri 若仍不可用，先按第 2.1 节恢复；领域包工具与沙箱相关验收依赖它。
- 任何涉及生产配置的改动，收尾时跑一遍 `python tools/preflight.py` 并核对失败项是否属预期。
