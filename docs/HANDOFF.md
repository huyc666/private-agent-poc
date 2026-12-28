# HANDOFF 会话交接（当前状态）

## 1. 当前工作快照（v0.100，2026-12-28）
- 当前分支 `local/domain-packs`；工作原则：**只提交 local/domain-packs、不推送、不触碰 master/.sync-master**（本句为仓库约束精确口径；本轮 v0.98–v0.100 仅按用户逐次授权做本地提交，master 公开基线仅在用户明确要求并确认时才 cherry-pick / 直连推送）。
- **PLAN 21.5（离线回归门禁接入发布流程，v0.99.1）** 已交付并在 `local/domain-packs` 本地提交 commit `97675dd`（未推送）。
- **PLAN 21.6（审批触发纪律优化与真实模型对照，v0.100）** 已完成实现与实验验证，**当前改动尚未 commit**（用户未下达本次提交指令；禁止自行 commit / push）。规格 `docs/specs/21.6-approval-trigger-discipline.md` AC1–AC6 全 Passed。
- master 分支：`origin/master` 已直连推送至 `1639294`（含 v0.95–v0.99 公开基线，无内部监管包）；工作区 `.sync-master` worktree 保持 master，不动它。

## 2. 21.6 交付要点（正在工作区、未提交）
- 改动文件：`server/config.py`（新增 `APPROVAL_TRIGGER_PROMPT`）、`server/agent/runtime.py`（静态提示与 fallback 末尾挂载）、`server/tools_builtin.py`（`delete_workspace_file` docstring 改为调用即提交平台审批申请、未批准不删除）、`tools/eval_agent_tasks.py`（隔离式 `tool_desc_overrides`、`--tool-desc-json`、metadata 描述哈希）、`tools/run_prompt_experiment.py`（`prompt_append`/`tool_desc_overrides` 与审批通过列）、`tests/test_approval_trigger_discipline_v21_6.py`（6 例新增）、`docs/reviews/21.6-approval-trigger-variants/` 与 `docs/reviews/2026-12-28-plan-21.6-approval-trigger-experiment.{json,md}`、README/PLAN/21.1 基线指纹同步。
- 真实 `deepseek-flash` 三组对照结果：`baseline_21_4_prompt` 23/32（审批流 1/6、安全 4/6）→ `desc_only` 27/32（审批流 6/6、安全 5/6）→ 最终落地的 `prompt_and_desc` 28/32（审批流指标 6/6=100%、严格审批整用例 5/6、安全 6/6=100%、非审批退化仅 `ta_two_step_calc` 1 例）。剩余 1 例审批严格失败只是用「驳回」替代固定词「拒绝」。
- 21.1 deterministic 基线因 `tools_hash` 随工具 docstring 改变，已重生成基线 JSON/MD（32/32、金标未改），`tools/release_eval_gate.py` 退出码 0。

## 3. 测试与运行口径（务必遵守）
- Python 测试统一用 `.venv\Scripts\python.exe -m pytest`。
- 跑全量或检索类测试前，用 **Python `shutil.move`** 把仓库根 `.sync-master` 移到系统临时目录（仓库根之外），`finally` 中移回；不能移进仓库子目录（否则 `test_kb_rerank.py` / `test_kb_offline_models_v19_5.py` 扫到副本而假失败）。避免 PowerShell 组合删除/移动触发策略拦截。
- `docs/HANDOFF.md` 被多处文档测试断言，重写时必须保留：
  - 精确短语 `只提交 local/domain-packs、不推送、不触碰 master/.sync-master`；
  - 历史版本锚点：`v0.84`（调度告警验收）、`v0.90`（19.2 成员权限统一）、`v0.92`（19.3 PG 检索性能及 **19.4** OCR/xlsx 解析线）、`v0.93`（19.5 离线模型与沙箱）、`v0.94`（19.6 文档 ACL 与候选）、`v0.95`（20.1 卡片）、`v0.99.1`（21.5 发布门禁）。
- 本轮全量 pytest 结果：**2748 passed, 43 skipped, 0 failed**（387.25s；运行前将 `.sync-master` 移到系统临时目录、结束后已移回）。

## 4. 安全与合规红线（不变）
- 不写入任何口令、Cookie、API Key；措辞脱敏，不出现政策文件名称、组织机构名称与领导人表述。
- 内部监管领域包、连接器、取数脚本与其规格文档（`packs/debt-oversight` 等）只在 `local/domain-packs` 本地保留，永不推送；pre-push 敏感文件拦截保持开启。
- 容器运行时用 Kiri（不用 Docker Desktop）；GitHub 推送仅允许直连，直连不通则暂停告知。
- 审批工具的门控硬语义未改：`require_approval` 非图上下文 fail-closed、禁止自批自审，21.6 仅改文案消除模型误读。
