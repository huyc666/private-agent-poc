# HANDOFF 会话交接（当前状态）

## 1. 当前工作快照（v0.101，2026-12-30）
- 当前分支 `local/domain-packs`；工作原则：**只提交 local/domain-packs、不推送、不触碰 master/.sync-master**（仓库约束精确口径；本轮 v0.101 改动在工作区待用户授权后本地提交，未自行 commit/push）。
- **PLAN 21.5（v0.99.1）** 本地提交 `97675dd`；**PLAN 21.6（v0.100）** 本地提交 `05718d5`；master 侧对应 `0ddafb7`/`5c1f9d3`，已随 `d5beaef` 直连推送（`master == origin/master` 为 `d5beaef`），`local/domain-packs` 从未推送。
- **PLAN 22.1（v0.100.1，生产容量契约与负载基线）** 已在 `local/domain-packs` 本地提交 `a63cf9f`（未推送）。
- **PLAN 22.2（PG 分布式模型准入控制 ModelAdmission，v0.101）** 已完成实现与测试，当前处于工作区未提交状态，等用户决定是否本地提交与是否同步 master。

## 2. 22.2 交付要点（本轮工作区）
- 规格 `docs/specs/22.2-pg-model-admission.md` v1.0（Q1–Q4 用户批准全 A），AC1–AC7 全部 Passed。
- 新增 `server/model_admission.py`：PG 用 `model_admission_slots` + 事务级咨询锁 `pg_advisory_xact_lock(670069)`（避开限流 670067、业务槽 670068）原子做「清过期→计数→判定→插入」；PG 故障抛 `ModelAdmissionUnavailable`（码 `model_admission_unavailable`，fail-closed，绝不回退 SQLite/进程内锁）；超时抛 `ModelAdmissionTimeout`（码 `model_admission_timeout`，`retry_after_seconds=2`，零残留行）；非法 `kind` 抛 `ValueError` 子类（码 `model_admission_invalid_kind`）。
- 配额规则（Q2 A 静态预留 2）：交互硬上限 `MODEL_INTERACTIVE_LIMIT=32`、后台 `MODEL_BACKGROUND_LIMIT=8`、总池 `MODEL_TOTAL_INFLIGHT_LIMIT=32`、`MODEL_BACKGROUND_MIN_RESERVE=2`。纯交互最多 30 路（静态留 2 给后台保底）；后台保底 2 路在交互满 30 时立即零等待可入；后台满 8 时交互仍有 24 路容量。
- 租约：TTL 60s、心跳 15s，`renew_lease` 过期不复活，`release_lease` 按 owner 幂等，异步上下文 `anyio.CancelScope(shield=True)` 释放；`MODEL_ADMISSION_ENABLED=False` 为 no-op（`acquired=False`）。SQLite 仅承诺本地单实例（`BEGIN IMMEDIATE`），不跨节点共享。
- **重要边界**：22.2 只交付准入模块与 `server/config.py` 8 个配置、`server/db.py` PG 表/索引，**未改动任何模型调用点**；生产推理真正受限须等 22.3 全链路接入。现有 PG 库重启后由 `db.connect` 的幂等 `PG_DDL` 自动建表。
- 真实 PG 证据：启动 Kiri 引擎并用本地 `postgres:16` 镜像拉起独立临时容器（127.0.0.1:55432），运行 `test_pg_live_multi_connection_concurrency`（30 线程、2 组节点 owner 前缀并发抢后台 8 槽）实测通过，测后已销毁临时容器，未触碰既有 `poc-postgres` 容器数据。

## 3. 测试与运行口径（务必遵守）
- Python 测试统一用 `.venv\Scripts\python.exe -m pytest`。
- 跑全量或检索类测试前，用 **Python `shutil.move`** 把仓库根 `.sync-master` 移到系统临时目录（仓库根之外），`finally` 中移回；不能移进仓库子目录（否则 `test_kb_rerank.py` / `test_kb_offline_models_v19_5.py` 扫到副本而假失败）。避免 PowerShell 组合删除/移动触发策略拦截。
- `docs/HANDOFF.md` 被多处文档测试断言，重写时必须保留：
  - 精确短语 `只提交 local/domain-packs、不推送、不触碰 master/.sync-master`；
  - 历史版本锚点：`v0.84`（调度告警验收）、`v0.90`（19.2 成员权限统一）、`v0.92`（19.3 PG 检索性能及 **19.4** OCR/xlsx 解析线）、`v0.93`（19.5 离线模型与沙箱）、`v0.94`（19.6 文档 ACL 与候选）、`v0.95`（20.1 卡片）、`v0.99.1`（21.5 发布门禁），以及 commit 锚点 `05718d5`、`d5beaef`、`a63cf9f`。
- 旧版本测试 README 断言采用白名单列表，每次升 README 版本须把新版本号加进 21.2/21.3/21.4/22.1 四处断言白名单。
- 本轮全量 pytest：**2760 passed, 44 skipped, 0 failed**（497.72s）；真实 Kiri PG 多连接并发用例 1 passed（详见规格 `docs/specs/22.2-pg-model-admission.md` §7）。

## 4. 下一步（PLAN P22 路线与生产 P0）
- 22.3 全模型调用链接入与背压（序号 87，P1，规模 L，依赖 22.2）：主对话、审批续跑、摘要、编排 worker、草稿、调度逐一接入 `model_admission.acquire`，建立调用清单与测试映射（含「一次 acquire 只授权一次模型尝试、重试不跨尝试复用许可」）；先 spec-first 写规格待用户批准。
- 后续：22.4 容量指标与扩容判据（88）→ 22.5 生产同构拓扑与资源标定（89）→ 22.6 真实栈容量验收（90）。
- 生产发布评审（`docs/reviews/2026-12-28-v0.99-production-release-review.md`）其他 P0：Linux 生产同构证据、默认配置外联 fallback 与弱凭据清理、备份覆盖 uploads/outputs/KB、统一 `release_gate`。

## 5. 安全与合规红线（不变）
- 不写入任何口令、Cookie、API Key；措辞脱敏，不出现政策文件名称、组织机构名称与领导人表述。
- 内部监管领域包、连接器、取数脚本与其规格文档（`packs/debt-oversight` 等）只在 `local/domain-packs` 本地保留，永不推送；pre-push 敏感文件拦截保持开启。
- 容器运行时用 Kiri（不用 Docker Desktop）；GitHub 推送仅允许直连，直连不通则暂停告知。
