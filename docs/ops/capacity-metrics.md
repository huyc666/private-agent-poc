# PAP 容量指标与扩缩容运维手册（PLAN 22.4 / v0.103）

本文说明 `server/capacity_metrics.py` 的指标口径、访问控制、采集频率、内存保留期、告警阈值以及扩容/降载动作。**本平台容量指标只做本地采集与查询，不引入任何外发遥测**（不接 Pushgateway / OTLP 远端上报；Langfuse 仅沿用既有可选内网配置）。

## 1. 端点与访问控制

- `GET /api/admin/capacity/metrics`：JSON 快照（含 `schema_version: 1`），必须携带管理员身份（非管理员 403、未登录 401）。
- `GET /api/admin/capacity/metrics?run_id=<id>`：查询单个业务 run 的阶段账本（最近 256 个 run 内存环形保留）。
- `GET /metrics`：Prometheus 0.0.4 文本格式。默认仅放行回环直连（`127.0.0.1`/`::1` 且请求头无外部 `X-Forwarded-For`）；跨主机 Prometheus 抓取须配置 `METRICS_SCRAPE_TOKEN`，抓取端携带 `Authorization: Bearer <token>`，否则返回 403。

## 2. 指标与标签安全

- 模型与业务准入：`model_calls_total{kind}`、`model_wait_ms` 直方、`model_429_total`（`ModelAdmissionTimeout`）、`model_503_total`（`ModelAdmissionUnavailable`）、`business_429_total`（`ConcurrencyLimit`）。快照 `model_admission` 与 `model_admission.active_counts()` 实时对齐。
- 阶段账本：每轮对话输出 `entry_ms`（入口到图执行开始）、`model_wait_ms` / `model_wait_max_ms`（准入排队累计/最大）、`ttft_ms`（模型首 token）、`gen_ms`（模型首 token 后生成耗时）、`tool_ms`（工具累计）、`turn_ms`（整轮）与 `dominant_stage`（耗时最长阶段），关联 `run_id/session_id/task_id`。超过 `CAPACITY_SLOW_REQUEST_MS`（默认 10000ms）或终态非 `ok` 时输出单行 `capacity_slow_turn {json}` 结构化日志；只含数值与 ID，**不含提示词正文、工具结果或密钥**。账本写入或 Langfuse 关联失败只计入 `metrics_internal_errors_total`，绝不阻断主链路。
- 基础设施：PG 连接池 `pg_pool_wait_ms` 与 `pool.get_stats()`；事件循环 `loop_lag_ms`（默认每 **1s** 采样一次，`CAPACITY_LOOP_SAMPLE_INTERVAL` 可调）；工具按 `kb/sandbox/file/other` 低基数类别统计 `tool_duration_ms`；知识库精排 `rerank_requests_total` 与 `rerank_fallbacks_total`；定时任务通过 `workflow_trigger_attempts` 中 `timer-<schedule_id>-<planned_epoch>` 的计划与实际入队差计算准点率（阈值 `CAPACITY_SCHED_ON_TIME_MS` 默认 **35000ms**，对齐 30s 调度扫描周期 + 5s 余量）。
- vLLM/GPU/显存/KV cache：`CAPACITY_SCRAPE_VLLM` 默认 `false`（关闭时不发起任何网络请求，状态 `disabled`、字段 `null`）。开启后访问 `CAPACITY_VLLM_METRICS_URL`（超时默认 2s），成功结果缓存 **5s**，超时/500/脏文本进入 **30s** 冷却并返回 `unavailable` + `null`，绝不伪造数据。
- 标签白名单：只允许 `kind/code/status/category/route_group`，值须匹配 `^[A-Za-z0-9_.:-]{1,64}$` 且不得以 `sk-` 开头，从机制上杜绝会话正文、用户名或密钥进入 label。

## 3. 采集频率与内存保留期

| 数据 | 采集/更新频率 | 保留期与容量 |
| --- | --- | --- |
| 计数器 / 准入在途 / 业务并发 | 事件实时累加、查询时实时读取 | 进程生命周期内累计，重启归零 |
| 分位数直方（`model_wait_ms`、`turn_ttft_ms`、`turn_total_ms`、`tool_duration_ms`、`pg_pool_wait_ms`、`loop_lag_ms`） | 事件发生时写入 | 每指标每桶 labelset 最近 **2048** 个样本环形缓冲 |
| 单 run 阶段账本 | 每轮对话结束写入 | 最近 **256** 个 run（内存有序字典，超出淘汰最旧） |
| 事件循环 lag 后台采样 | 每 **1s**（`CAPACITY_LOOP_SAMPLE_INTERVAL`） | 同上，随直方窗口滚动 |
| 定时任务准点率 | 每次查询快照时读库统计最近窗口 | 按查询窗口实时聚合 |
| vLLM 抓取缓存 / 失败冷却 | 按需抓取 | 成功缓存 **5s**，失败冷却 **30s** |
| Prometheus 抓取建议间隔 | 外部 Prometheus **15s**（对突发容量毛刺敏感场景可缩至 **5s–15s**，但不应高于 1s） | 由运维侧 Prometheus 保留策略决定，本平台不外推 |

## 4. 扩容与降载判据（只给建议，不自动执行）

`evaluate_scaling_rules` 输出规则码、触发指标值、阈值与 `advice` 文案。样本不足（如模型等待样本 `<10` 条、rerank 请求 `<20` 次）不判扩容，避免小样本误报。

| 规则码 | 触发条件（连续窗口需运维结合 15s 抓取复核） | 建议动作 |
| --- | --- | --- |
| `scale_model` | 模型准入等待 `p95` 超阈值且模型 429/等待持续偏高 | **扩容**模型推理副本或 GPU 资源；短期可先提高 `MODEL_INTERACTIVE_LIMIT`（须低于 vLLM 安全并发）或限流非关键后台任务（后台**降载**） |
| `scale_agent_or_business_slots` | 业务并发 429（`ConcurrencyLimit`）频繁触发 | 评估 **扩容** Agent 副本或调整 `CHAT_GLOBAL_CONCURRENCY`（前提：PG 连接预算与模型槽位有余量），否则对低优业务做排队/降载 |
| `tune_pg_pool` | PG 连接池获取等待 `p95` 升高或池饱和 | 先检查慢 SQL 与池上限/DB `max_connections` 预算，再决定扩池或扩 Agent；严禁无预算扩池打满数据库 |
| `scale_agent_or_async_offload` | 事件循环 lag `p95` 偏高或工具耗时占比过大 | 将阻塞型工具/解析任务迁往线程池、沙箱或异步执行；评估 **扩容** Agent 副本 |
| `latency_slo_breach` | TTFT `p95` 或整轮耗时 `p95` 持续超 SLO | 结合 `dominant_stage` 定位瓶颈（入口/PG/模型排队/模型生成/工具）后定向扩容或降载 |
| `rerank_degradation` | 精排降级率超阈值且样本 ≥20 | 检查精排服务健康与超时，临时关闭精排属于有损降载，须告知运维 |
| `scheduler_late` | 定时任务准点率低于目标 | 检查调度循环、PG 写入延迟与后台并发额度，必要时为调度后台模型调用预留 `MODEL_BACKGROUND_MIN_RESERVE` 并 **扩容** 后台处理能力 |

## 5. 故障隔离

- 指标端点读取 PG 统计失败时返回空/不可用字段而非 500 崩溃；vLLM 不可达不影响任何对话请求。
- 强制令 `record_turn_ledger_safe` 抛错时，`stream_reply` 仍正常产出 `done` 事件（已在 AC6 测试覆盖）。
- 进程内计数与账本为单实例视角；多副本部署时由外部 Prometheus 聚合多个实例的 `/metrics`。
