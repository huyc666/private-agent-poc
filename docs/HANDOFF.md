# HANDOFF 会话交接（当前状态）

## 1. 当前工作快照（v0.103，2026-12-30）

- 分支：`local/domain-packs`。工作纪律：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（历史远端公开基线 master 曾推送至 `d5beaef`，后直连推至 `fa728ca`；本地相关提交含 `05718d5`、`a63cf9f`）。未经用户当轮明确授权，不执行 `git commit`、不推送远端。
- 本轮完成 PLAN 22.4「容量指标、追踪与扩容判据」v0.103：规格 `docs/specs/22.4-capacity-metrics-scaling.md`（用户已确认 Q1–Q4 全 A）。本轮改动保留在工作区，未做本地提交。

## 2. v0.103 交付要点

- 新模块 `server/capacity_metrics.py`：线程安全计数器、标签白名单（仅 kind/code/status/category/route_group，禁 `sk-` 开头）、2048 样本 ring 直方、最近 256 run 阶段账本、`record_turn_ledger_safe` 故障隔离、可选 Langfuse 元数据钩子、PG 池统计与 loop lag（默认 1s 采样）、工具四分类（kb/sandbox/file/other）、精排降级、调度准点（默认 35000ms）、默认关闭的 vLLM 抓取（5s 缓存 / 30s 失败冷却）、7 类扩容/降载规则 `evaluate_scaling_rules`。
- 新路由 `server/routes/capacity_metrics.py`：`GET /api/admin/capacity/metrics`（`_admin_guard`，支持 `?run_id=`）与 `GET /metrics`（回环直连且无外部 XFF，或 Bearer `METRICS_SCRAPE_TOKEN`）。
- 钩子：`model_admission`（租约等待/429/503/在途）、`limits.ConcurrencyLimit`（业务 429）、`db.py` PG getconn 等待、`kb_admin` 精排降级、`streaming.py` 阶段计时与账本（在 `finally`/`_record_run` 内完成，故障不阻断 `done`）、`routes/chat.py` 与 `inbound_chat.py` 的 `mark_request_start`、`main.py` lifespan 启停采样与中间件 HTTP 状态统计。
- 文档与样本：`docs/ops/capacity-metrics.md`；真实 `deepseek-flash` 4 路小冒烟样本 `docs/reviews/2026-12-30-plan-22.4-capacity-metrics-sample.json`（注意 `MODEL_BACKGROUND_MIN_RESERVE` 会抵扣 `TOTAL` 形成交互可用上限，冒烟用 INTER=3/TOTAL=4/RESERVE=1；样本 4/4 完成、第 4 路模型等待 531ms，`is_production_capacity_acceptance=false`）。

## 3. 测试与运行口径（务必遵守）

- 运行测试：`.venv\Scripts\python.exe -m pytest`；UTF-8 输出重定向到日志文件再读，避免 GBK 解码崩溃。
- 全量 pytest 前用 Python `shutil.move` 把 `.sync-master` 移到系统 temp（不能移进仓库根内），`finally` 中移回。
- `docs/HANDOFF.md` 必须保留精确短语「只提交 local/domain-packs、不推送、不触碰 master/.sync-master」以及历史锚点：`v0.84`（含调度告警与 `PG_TABLES` 计数）、`v0.90`（知识库权限，19.4 精排文档处理相关基线）、`v0.92`、`v0.93`、`v0.94`（19.6 文档 ACL 运维）、`v0.95`、`v0.99.1`，以及提交引用 `05718d5`、`d5beaef`、`a63cf9f`；正文绝不写入会触发版本状态断言失败的字样。
- 22.2 准入额度公式：交互可用须同时满足 `inter < INTERACTIVE_LIMIT` 且 `total+1 <= TOTAL_LIMIT - max(0, MIN_RESERVE - bg)`。

## 4. 下一步（PLAN P22/P23 路线）

- P22 剩余：22.5（序号 89，L，生产同构拓扑与资源标定）、22.6（序号 90，XL，真实栈验收；需同时满足生产评审其他 P0）。
- P23：23.1（序号 93，S，迁 `multi_agent.py` / `_run_react` / 评测脚本 `create_agent` 的 `system_prompt=`）→ 23.2（序号 94，M，主对话 `runtime.py` 动态提示与压缩 middleware 迁移）。

## 5. 安全与合规红线（不变）

- 敏感内部监管领域包与取数脚本永不推送；公开 master 同步用 cherry-pick 并核查敏感文件 diff。
- 推送只用直连；不把口令/Key；措辞脱敏；容器使用 Kiri。
