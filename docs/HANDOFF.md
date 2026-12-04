# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，分支 `master`，已发布版本 **v0.23.0**。
- 工作区**有未提交改动**：4.3 人工节点整套实现与待办上下文展示（详见第 4 节）；页面复核已通过，PLAN/README/HANDOFF 已同步标记 v0.24.0，待用户确认后提交。
- 最近提交：`dd8c1de` 顶栏徽章/按钮美化；`441127b` PLAN 8.5 记忆 LLM 判重（v0.23.0）。

## 2. 环境与启动

- Python：`.venv\Scripts\python.exe`（或系统 `python`，两者均已装依赖）。
- 启动：`Start-Process -WindowStyle Hidden python -ArgumentList "-m","server.main" -RedirectStandardOutput "logs\server.log" -RedirectStandardError "logs\server-error.log"`，服务 `http://127.0.0.1:7100`。
- 重启三段式（合并命令会被策略拒绝）：查 PID → `Stop-Process -Id <pid> -Force` → 重新 `Start-Process`。
- `.env`：`MODEL_NAME=deepseek-flash`。注意 DeepSeek API 实际模型名为 `deepseek-flash` / `deepseek-v4-pro`，写 `deepseek-v4-flash` 会 400。改后需重启。
- `AGENT_RECURSION_LIMIT`（默认 60）：单轮对话 LangGraph 超步上限；超限时错误文案提示「把请求拆小」，服务端日志记录最近 12 个工具名（定位工具循环）。
- 模型延迟（2026-11-29 实测）：普通问答 HTTP 返回 21–48ms、首 token 0.9–2.2s，主要是 DeepSeek 首 token 延迟，服务端无明显瓶颈。`deepseek-flash` 默认 `reasoning_effort=high`，生成流程 YAML 时 high/low 会把 2048 token 全部耗在 reasoning、正文为空；草稿调用按 `DRAFT_REASONING_EFFORT` 关闭推理（DeepSeek 默认 `none`，其他模型默认留空不传），同类请求由 46.3s 降到 15.2s（草稿工具 9.4s，6 次模型调用）。
- 内部模型流隔离：草稿调用打 `orchestration` tag，多 Agent worker 打 `ma_worker`；`server/agent.py` 的 `_INTERNAL_MODEL_TAGS` 在 `on_chat_model_stream` 统一过滤，草稿 YAML 不再进入用户对话（工具事件与最终结果仍透出）。
- 数据库：`data/state.db`；根目录遗留空 `state.db`、误重定向文件 `None` 已加入 `.gitignore`（0 字节，可随时删）。
- 登录态显示：`web/index.html` 首屏先用 `localStorage.poc_user` 缓存最近身份，`/api/health` 异步确认后覆盖；从控制台整页返回时不再先闪 `anonymous`，登出或凭据失效时清缓存。认证接口实测约 20ms，慢感主要来自整页重载而非后端认证。
- 全量回归：`python -m pytest -q`（约 10 分钟；2026-11-29 草稿优化后基线 1296 passed / 28 skipped）。
- 容器：本机运行时是 **Kiri** v0.3.0（`C:\Users\Lenovo\AppData\Local\Kiri\bin\kiri.exe`，已在用户 PATH），已注册为全局能力：`~/.codex/AGENTS.md` 写明「不用 Docker Desktop，优先 kiri」，全局 skill `kiri-docker` 记录用法。`kiri` 与 `docker` 命令等价，`docker context` 已指向 `kiri`；健康检查 `kiri doctor`，引擎未启动用 `kiri engine start`。新开 shell 若找不到 kiri，刷新 PATH（Machine+User 合并）。
- 下载工具：本机已装 Mister Download Manager 0.5.2，已注册为**全局能力**（所有会话可用）：MCP server `mister_download`（`list_downloads/add_download/pause_downloads/resume_downloads/remove_downloads/start_queue/stop_queue`）+ CLI `misterdownloadmanager-cli`（已加入用户 PATH，也在 `D:\Program Files\Mister Download Manager\`）。自动化 API 已 `api on`；yt-dlp/ffmpeg/gallery-dl 已装。用法见全局 skill `mister-download` 与 `~/.codex/AGENTS.md`。**注意：MCP 配置需重启 Codex 应用后新会话才可见。**

## 3. 验收账号

- 4.3 专用：`fde_applicant`（user/采购部）、`dept_manager`（approver/采购部）、`purchaser`（user/行政部）、`finance_auditor`（approver/财务部）。
- 当前验收流程属于 `mem-user` 个人域，`fde_applicant` 看不到；`mem-user` 为 user/测试部，主管步骤没有同部门 approver，会按设计回退 `mem-admin`。
- 历史账号：`mem-admin`（admin）、`mem-user`（user/测试部）、`demo`（approver）。
- 口令不入库：见本地 `tools/_login.json`（gitignored）；重建用 `tools\manage_users.py add|passwd`。
- 临时工具：`tools/_papcli.py`（login/chat SSE/get），已 gitignore，可直接复用于验收。

## 4. 4.3 文档生成流程（含人工节点）——实现完成，流程图页面已复核

**链路**：上传制度文档 → 模型生成流程草稿（`drf-*`，与可用定义物理分离）→ 人工确认（校验来源文档哈希）→ 落盘 `orchestrations_personal\<域>\*.yaml` → 编排执行。

**人工节点设计（本次新增）**：

- 定义中 `roles[].type: human` + `user_mapping`（每项 `username` 或 `role`+`department` 二选一）。`department` 留空 = 不限部门（用户明确裁定）；`role` 指平台账号角色 `user/approver/admin`，不是业务角色。
- 执行到人工步骤：`resolve_user_mapping` 匹配用户 → 建任务（`tsk-<12hex>`，进程内 `_HUMAN_TASKS`）→ 给候选人发 `workflow_task` 通知 → 进度 `waiting` → `wait_human_task` 阻塞轮询（上限 3600s）。
- 对话内处理：`server/human_task_chat.py` 用结构化关键词解析（reject 优先 → approve → submit），命中即 `complete_human_task(..., completed_by=用户)`，回复「已记录你的处理结果（同意/驳回/已完成）…」；未命中交给模型。
- 驳回 → 流程终止（`ok=False`、`aborted=True`），通知状态 `rejected`；全部完成 → `completed` 通知。结束通知只发**发起人 + 实际处理人**（`completed_by`），不再广播给全部候选人。
- 含 human 角色的流程走 `asyncio.create_task` 后台执行，发起人对话立即返回「流程已启动」，不被长时间阻塞。
- aggregate 遇 human 角色不再调模型，summary 由各步骤人工产出拼接。
- 前端：新增「待办」tab（`/api/workflow-tasks/pending`），15s 轮询 + 对话结束刷新；登录/切换身份时清空已读任务集合并立即拉取。新任务以可展开卡片插入对话：标题为「流程 · 当前动作（任务号）」，卡片内展示申请内容（按 `task_template` 的「标签：{{参数}}」渲染，并过滤当前步骤描述未提及的后续结论字段）、参数兜底、前序步骤产出与**申请材料**（上传文档展示正文预览，模型产出展示 `/api/files/...` 下载链接），底部只提示「直接回复「同意」「驳回」或「已完成」即可」；进度状态新增 `waiting: 等待人工处理`。待办列表点击不再切换流程发起人的会话（审批人无权读取），而是在**当前对话**展开/定位任务卡，直接回复即可处理。
- 人工任务附件链路：`run_orchestration(..., attachments=[...])` 接受 `uploads/<域>/<文件名>` 或 `/api/files/...`；上传文档只允许发起人本域，读取 `.docx.md` 文本（最多 3000 字）带入待办，跨域引用丢弃；未显式传附件时从 task/params 中提取文件引用兜底。`WORKFLOW_PROMPT` 要求用户上传申请单等材料并发起流程时必须传 `attachments`，不能只在任务文本里写文件名。
- 管理员可见全部待办（`/pending` 与 `/complete` 均放行 `role=admin`），并可在对话中代处理；`user_mapping` 的 `department` 支持 `申请人所在部门` 等占位符，映射为空时兜底给管理员并记 warning。
- 静态提示词新增 `WORKFLOW_PROMPT`：用户提出具体业务事项时先 `list_orchestrations`，匹配则必须 `run_orchestration` 发起，不得用自由问答/生成文档替代；缺参数先问，人工节点不得代确认；发起后只汇报当前步骤与处理人，不预告后续步骤、不要求补未来材料。草稿提示词要求步骤 `description` 只引用当前阶段已产生的材料。
- 流程图与处理留痕：`workflow_instances` 新增 `steps_json`，创建实例时写入全部节点（含 aggregate），执行中用 `update_instance_step` 同步 `running/waiting/approved/completed/rejected/failed`、处理人、候选人和意见；未执行节点保持 `pending`，驳回时后续节点不推进。新增 `GET /api/workflow-tasks/instances` 与 `/instances/{id}`，admin、发起人、节点候选人/实际处理人可查看，流程结束后仍可查。前端新增「流程」tab，按纵向节点卡展示状态色、角色、处理人、决定与意见；待办卡增加「查看流程图」按钮。

**涉及文件**：`server/orchestration.py`（human 校验/解析/任务/执行/附件上下文/节点状态/草稿提示词）、`server/human_task_chat.py`（新）、`server/routes/workflow_tasks.py`（新，`/api/workflow-tasks`）、`server/routes/chat.py`（钩子）、`server/notifications.py`（3 个通知函数）、`server/db.py`（PG 表结构）、`server/routes/__init__.py`、`server/tools_admin.py`（`run_custom_tool` schema 修复、`run_orchestration` 附件参数）、`server/agent.py`+`server/config.py`（`WORKFLOW_PROMPT`）、`web/index.html`、`tests/test_workflow_human_nodes.py`（41 例）。

**验收结果**：2026-11-28 文档→草稿→确认→执行链路已跑通：`test-docs/办公用品采购与报销制度.md` → 草稿 `drf-88a6d4124642` → 实例 `wfi-f8e4a7b20709` `completed`，5 个人工步骤由 4 个账号在对话中完成。2026-11-29 流程图端到端：实例 `wfi-44f75846c3a5` 由 `mem-user` 上传申请单并发起；step1 由 `finance_auditor` 提交完成，step2 由 `mem-admin` 驳回，实例落 `rejected`，step3-6 与 aggregate 保持 `pending`；`finance_auditor`/`mem-user`/`mem-admin` 查询均 200，`fde_applicant` 403。浏览器「流程」tab 已显示正确的当前节点 step2，并展开节点状态、处理人、决定与意见。期间修复终态流程「当前节点」误指向后续 `pending` 的问题（`_flow_from_row` 优先取 `rejected/failed` 节点）。旧实例 `wfi-2fea1cd1c0c2` 因服务重启丢失内存任务，已标为 `failed`（error「服务重启，进程内人工任务丢失」）。自动测试：`tests/test_workflow_human_nodes.py` 41 passed、UI + 进度 15 passed；全量 1294 passed / 28 skipped。

## 5. 剩余缺口与下一步

1. ~~**4.3 页面复核**~~：✅ 2026-12-02 已全部完成。浏览器复核：dept_manager 登录 → 「待办」tab 显示订书机申请待办卡（申请内容/申请材料预览/前序步骤产出）→ 点「查看流程图」按钮弹出 6 节点纵向流程图（step1 已完成/step2 waiting/step3-6 未开始）→ 「流程」tab 展示已完成实例 `wfi-c2e4865cf099` 全部节点状态与留痕。PLAN 4.3 已标 ✅、README 补 v0.24.0 条目。
2. **v0.24.0 已提交**（`72a077b`）：4.3 从文档生成流程 + 人工节点整套实现入库；工作区干净，比 `origin/master` 领先 1 个提交，待推送。
3. **下一步：批次五（生态与部署）**，PLAN 顺序 **7.3 包市场（序号 20）** → 7.1 企业连接器（21）→ 7.2 AD/LDAP（22，依赖 6.1）→ 7.4 沙箱镜像（23）。
   - **7.3 包市场已交付**（2026-12-02，spec `docs/specs/7.3-pack-market.md` v2）：内置 `/api/pack-market/index` 只读索引 + zip 下载端点（索引目录 `PACK_MARKET_INDEX_DIR`，默认 `data/packs_market/`，条目集签名缓存失效）+ 可选远端索引 `PACK_MARKET_REMOTE_INDEX_URL`（stdlib urllib、fail-closed 不回退、urljoin 同源约束防 SSRF、scheme 白名单对结果再校验）+ 对话工具 `install_pack_from_market`（下载→sha256 校验→流式解包防护+符号链接拒绝+扩展名白名单并集→装前 packsign.verify→版本比较（条目强制纯数字三段版本号）→审批（四参含 _do 回调）→审批后重验签闭 TOCTOU→原子换名备份即删→重建图）；发布侧 `tools/pack_market_publish.py` 验签通过才入索引。用户裁决：Q3 允许普通员工申请安装（走审批、不得自批）；术语统一「审批」。双子代理评审 14 候选已裁决（修复 10、证伪 2、合并 2，记录见 spec §8）。全量回归 **1311 passed / 28 skipped**（基线 1296 + 新增 15 个 `tests/test_pack_market.py` 用例）。下一项：7.1 企业连接器（PLAN 序号 21）。

4. 已知边界（未修，登记备查）：人工任务存进程内，重启丢失（进行中的流程会等满 1 小时后 abort）；`申请人所在部门` 占位符仅按发起人部门匹配，跨部门/多级审批链仍未支持；当前测试部发起的主管步骤会回退管理员。

## 6. 文档索引

- 计划与进度：`docs/PLAN.md`；4.3 规格：`docs/specs/4.3-doc-to-workflow.md`
- 功能/安全/部署：`docs/FEATURES.md`、`docs/SECURITY.md`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`
- 宣传材料：`docs/PROMO.md`（含「制度文档一键变办公流程」亮点，v0.24.0）
- 人工验收：`docs/E2E-ACCEPTANCE.md`；项目约定：`AGENTS.md`

## 7. 新会话启动

先读 `AGENTS.md` 与本文件，核对 `git status`、7100 端口与 `git log -5`，从第 5 节第 3 项（7.3 包市场 spec）继续。
