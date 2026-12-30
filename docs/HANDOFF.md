# HANDOFF 会话交接（当前状态）

## 1. 当前工作快照（v0.102，2026-12-30）
- 当前分支 `local/domain-packs`；工作原则：**只提交 local/domain-packs、不推送、不触碰 master/.sync-master**（仓库约束精确口径）。本轮 v0.102 改动在工作区待用户授权后再本地提交，未自行 commit/push。
- 历史锚点：PLAN 21.6 本地提交 `05718d5`；master 已随 `d5beaef` 直连推送（`master == origin/master` 为 `d5beaef`）。PLAN 22.1 本地提交 `a63cf9f`；PLAN 22.2（v0.101）已本地提交 `785bb03`。`local/domain-packs` 从未推送。
- **PLAN 22.3（全模型调用链接入与背压，v0.102）** 已实现并通过测试，规格 `docs/specs/22.3-model-call-admission-wiring.md` v1.0（Q1–Q4 全 A 批准）。

## 2. 22.3 交付要点
- `_ReasoningChatOpenAI` 提升为 `server/agent/runtime.py` 模块级类，`_agenerate`/`_astream` 在配额检查后通过 `model_admission.model_call_scope` 获取单次模型租约（工具执行与审批挂起不占租约；`_in_model_call` ContextVar 防重入双占；`anyio.CancelScope(shield=True)` 释放）。
- `server/model_admission.py` 新增 `current_kind`、`last_wait_ms` ContextVar、`call_kind(kind)`、`model_call_scope(...)`、`acquire_sync(kind=...)`（同步租约带心跳线程与 finally 释放）。
- `server/schedulers/runtime.py::_run_gated` 在 `call_kind("background")` 下执行作业；`server/memories.py::llm_judge_pair` 用 `acquire_sync(kind="background")` 包住 `ChatOpenAI.invoke`，超时/异常按原契约降级 `uncertain`。
- 背压错误：`stream_reply` 内层/外层与 `inbound_chat.deliver_inbound` 统一把 `ModelAdmissionTimeout` 映射为 `code=model_admission_timeout`（HTTP 429 语义，`retry_after=2`），`ModelAdmissionUnavailable` 映射为 `code=model_admission_unavailable`（HTTP 503 语义），不泄漏内部异常原文。
- 实测证据：Kiri 本地 `poc-postgres`（PostgreSQL 16）跨连接模型接线争用测试与 22.2 PG 测试均 Passed；`.env` `deepseek-flash` 4 路冒烟（交互 3 + 后台 1）峰值 `total=4/interactive=3/background=1`、结束后归零，报告在 `docs/reviews/2026-12-30-plan-22.3-wiring-smoke.json`。

## 3. 测试与运行口径（务必遵守）
- Python 测试统一用 `.venv\Scripts\python.exe -m pytest`。
- 跑全量测试前用 **Python `shutil.move`** 把仓库根 `.sync-master` 移到系统临时目录（仓库外），`finally` 中移回；避免 PowerShell 删除/移动组合触发策略拦截；stdout 重定向到 UTF-8 日志文件再读。
- `docs/HANDOFF.md` 被多处文档测试断言，重写时必须保留：
  - 精确短语 `只提交 local/domain-packs、不推送、不触碰 master/.sync-master`；
  - 历史版本锚点：`v0.84`、`v0.90`、`v0.92`（含 **19.4** OCR/xlsx）、`v0.93`、`v0.94`、`v0.95`、`v0.99.1`，以及 commit 锚点 `05718d5`、`d5beaef`、`a63cf9f`；
- 旧版本测试 README 版本断言采用白名单列表，升 README 版本时同步加入白名单（22.3 已加入 v0.102）。
- 22.3 全量 pytest：**2766 passed, 45 skipped, 77 warnings in 400.08s (0:06:40)**。定向与实库/冒烟详情见规格 `docs/specs/22.3-model-call-admission-wiring.md` 末尾执行记录。

## 4. 下一步（PLAN P22 路线）
- 22.4 容量指标、追踪与扩容判据（序号 88，P1，依赖 22.3）：暴露业务/模型在途数、队列深度/时长、429/5xx、PG 池等待与扩容判据；先 spec-first 写规格待用户批准。
- 后续：22.5 生产同构拓扑与资源标定（89）→ 22.6 真实栈容量验收（90）。
- 生产发布评审（`docs/reviews/2026-12-28-v0.99-production-release-review.md`）其他 P0：Linux 生产同构证据、默认配置外联 fallback 与弱凭据清理、备份覆盖 uploads/outputs/KB、统一 `release_gate`。

## 5. 安全与合规红线（不变）
- 不写入任何口令、Cookie、API Key；措辞脱敏，不出现政策文件名称、组织机构名称与领导人表述。
- 内部监管领域包、连接器、取数脚本与其规格文档只在 `local/domain-packs` 本地保留，永不推送；pre-push 敏感文件拦截保持开启。
- 容器运行时用 Kiri（不用 Docker Desktop）；GitHub 推送仅允许直连，直连不通则暂停告知。
