# HANDOFF 会话交接（当前状态）

## 1. 当前工作快照（v0.100.1，2026-12-30）
- 当前分支 `local/domain-packs`；工作原则：**只提交 local/domain-packs、不推送、不触碰 master/.sync-master**（仓库约束精确口径；本轮 v0.100.1 工作区改动待用户授权后再做本地提交，不自行 commit / push）。
- **PLAN 21.5（离线回归门禁接入发布流程，v0.99.1）** 已交付并在 `local/domain-packs` 本地提交 `97675dd`。
- **PLAN 21.6（审批触发纪律优化与真实模型对照，v0.100）** 已完成实现与实验验证并在 `local/domain-packs` 本地提交 `05718d5`（不再处于未提交状态）。
- master 同步：21.5/21.6 已 cherry-pick 到 `master`（`0ddafb7`、`5c1f9d3`，另含钩子脚本补齐 `ebec4c3` 与 PLAN 范围收敛 `d5beaef`），并经用户授权直连推送成功，`master == origin/master`（`d5beaef`）；`local/domain-packs` 从未推送。`.sync-master` worktree 保留 master 检出，不改动它。
- **PLAN 22.1（生产容量契约与负载基线收口，v0.100.1）** 已实现并跑通 AC1–AC5：用户批准 Q1–Q3 全 A，不改生产运行代码，只交付容量契约、SLO 目标、真实 trace 与负载假设分离、元数据绑定与校验工具。

## 2. 22.1 交付要点（当前工作区）
- 新增 `tools/capacity_baseline.py`、`tools/capacity/baseline_v22_1.json`、冻结报告 `docs/reviews/2026-12-30-plan-22.1-capacity-baseline.{json,md}` 与测试 `tests/test_capacity_baseline_v22_1.py`（5 例）。
- 规格 `docs/specs/22.1-production-capacity-1000-users-100-concurrency.md` v1.1 新增 §8 收口契约，AC1–AC5 已回填 Passed（含红/绿运行记录）。
- 业务确认目标 SLO（目标契约非达标宣称）：普通问答 TTFT p95 ≤5000ms、排队首事件 p95 ≤1000ms、排队等待 p95 ≤15000ms、整轮 p95 ≤30000ms；P1 ≥0.999、P2 ≥0.995 且权限/审批零退化；P3 突发只要求不崩、不丢审批、不越权、按契约排队或 429。
- 四种计数独立：注册用户 `1000`、活跃连接（日常 100–300）、业务执行槽 `100`、模型推理在途（交互 `32` / 后台 `8`）。实测 trace（21.4/21.6 两份 `deepseek-flash` 报告共 64 条）与 `load_assumptions`（`is_assumption=true`）分离，明确标注非生产 vLLM 实测。
- CLI：`python tools/capacity_baseline.py --build` 生成基线；`python tools/capacity_baseline.py --check <report.json>` 校验契约与防 SLO 放宽（0=通过、1=校验失败、2=读取失败）。

## 3. 测试与运行口径（务必遵守）
- Python 测试统一用 `.venv\Scripts\python.exe -m pytest`。
- 跑全量或检索类测试前，用 **Python `shutil.move`** 把仓库根 `.sync-master` 移到系统临时目录（仓库根之外），`finally` 中移回；不能移进仓库子目录（否则 `test_kb_rerank.py` / `test_kb_offline_models_v19_5.py` 扫到副本而假失败）。避免 PowerShell 组合删除/移动触发策略拦截。
- `docs/HANDOFF.md` 被多处文档测试断言，重写时必须保留：
  - 精确短语 `只提交 local/domain-packs、不推送、不触碰 master/.sync-master`；
  - 历史版本锚点：`v0.84`（调度告警验收）、`v0.90`（19.2 成员权限统一）、`v0.92`（19.3 PG 检索性能及 **19.4** OCR/xlsx 解析线）、`v0.93`（19.5 离线模型与沙箱）、`v0.94`（19.6 文档 ACL 与候选）、`v0.95`（20.1 卡片）、`v0.99.1`（21.5 发布门禁）。
- 本轮定向测试：22.1 五例与 21.x 版本/文档断言共 37 例通过；全量 pytest **2753 passed, 43 skipped, 0 failed**（480.71s；运行前将 `.sync-master` 移到系统临时目录，结束后已移回）。

## 4. 下一步（PLAN P22 路线与生产 P0）
- 22.2 PG 分布式 `ModelAdmission`（序号 86，P1，L）：交互/后台租约、原子配额、30s 等待上限、后台保底、owner/心跳回收；依赖本轮 22.1 的模型在途契约，按 spec-first 先写规格待用户批准。
- 22.3 全模型调用链接入与背压（87）→ 22.4 容量指标与扩容判据（88）→ 22.5 生产同构拓扑与资源标定（89）→ 22.6 真实栈容量验收（90）。
- 生产发布评审（`docs/reviews/2026-12-28-v0.99-production-release-review.md`）其他 P0 仍需跟进：Linux 生产同构证据、默认配置外联 fallback 与弱凭据清理、备份覆盖 uploads/outputs/KB，以及基于 21.5 的统一 `release_gate`。

## 5. 安全与合规红线（不变）
- 不写入任何口令、Cookie、API Key；措辞脱敏，不出现政策文件名称、组织机构名称与领导人表述。
- 内部监管领域包、连接器、取数脚本与其规格文档（`packs/debt-oversight` 等）只在 `local/domain-packs` 本地保留，永不推送；pre-push 敏感文件拦截保持开启。
- 容器运行时用 Kiri（不用 Docker Desktop）；GitHub 推送仅允许直连，直连不通则暂停告知。
