# PAP 生产同构拓扑与容量标定手册（PLAN 22.5，v0.104）

本文面向 FDE / 运维交付人员，描述 **2 个 Agent 实例 + PostgreSQL 主备流复制 + 共享文件卷 + 独立沙箱 + 本地模型网关（仅 vLLM，无云端 fallback）** 的安装、扩容、故障切换与回滚流程。

## 1. 拓扑与边界

- `agent-1` / `agent-2`：无状态应用实例，多节点模式（`MULTI_NODE_MODE=true`）强制共用 PG（state / usage / checkpointer / KB 索引）与共享文件存储根 `SHARED_STORAGE_ROOT`。
- `postgres-primary` / `postgres-standby`：流复制主备（默认异步流复制，`synchronous_commit=on` 指提交本地 WAL 落盘；如改同步复制须评估延迟），**默认不暴露宿主端口**。
- `gateway`：LiteLLM（`gateway/litellm.production.yaml`），只路由本地 vLLM（`local-default` / `local-fast`），`router_settings.fallbacks: []`，**禁止静默切到云端模型**。
- `sandbox`：独立沙箱执行代码，配置 `SANDBOX_URL` 时必须同时配置 `SANDBOX_TOKEN`；沙箱不可用时工具 fail-closed，不退化为宿主机直接执行。
- 共享卷标记：`SHARED_STORAGE_ROOT/.pap-shared-marker.json`，内容 `{"volume_id": "<卷唯一标识>"}`，必须与 `EXPECTED_SHARED_VOLUME_ID` 一致；实例启动门禁会做真实写读删探针。

## 2. 安装

1. 容器运行时优先使用 **Kiri**（命令与 docker 兼容），执行 `kiri doctor` 确认引擎健康；生产 Linux 主机可用 Docker Engine / Compose v2。
2. 复制 `.env.production.example` 为 `.env.production`，替换全部 `CHANGE_ME_*`（口令、Key 不写入仓库或工单正文，存放于企业凭据库）。外部挂卷创建后生成 `.pap-shared-marker.json`。
3. 预检（单机默认不启用拓扑门禁；多节点模式强制拦截 SQLite、本地 KB 索引、非共享路径、缺失/不匹配 marker、连接预算超限）：
   - 启动前先执行 `python -m server.preflight`（或在容器内 `python -c "import asyncio; from server.preflight import run_checks; ..."`），多节点模式下 `/api/ready` 额外包含 `topology_guard` 项。
4. 拉起服务：`docker compose -f docker/docker-compose.production.yml --env-file .env.production up -d`（启用 GPU vLLM 时追加 `--profile gpu`，权重目录挂载到 `VLLM_WEIGHTS_DIR`）。
5. 首次安装验证：登录、跨实例续聊、跨实例审批恢复、跨实例下载 `outputs/` 文件、KB 检索命中、两个实例定时任务同一时刻只执行一次。

## 3. 容量预算与扩容

### 3.1 PostgreSQL 连接预算（fail-closed 公式）

- 单实例业务连接池：当 `STATE_DATABASE_URL == USAGE_DATABASE_URL` 时为 1 个池（`PG_POOL_MAX_SIZE`，默认 8），否则 2 个池。
- Checkpointer 池：`CHECKPOINTER=postgres` 时计入 `PG_CHECKPOINTER_POOL_MAX`（默认 8）；另加管理/迁移预留 `PG_ADMIN_CONN_RESERVE`（默认 4）。
- `per_node_max = business_pools * PG_POOL_MAX_SIZE + (checkpointer_pg ? PG_CHECKPOINTER_POOL_MAX : 0) + PG_ADMIN_CONN_RESERVE`。
- 判定：`replicas * per_node_max <= floor(pg_max_connections * PG_CONNECTION_UTILIZATION_CAP)`（利用率上限默认 0.8）。默认 2 副本、`100` 连接时：`20 * 2 = 40 <= 80`，通过；超预算时拓扑门禁直接拒绝就绪。

### 3.2 模型准入与 vLLM 容量测算

- 模型准入额度须满足 `min(MODEL_INTERACTIVE_LIMIT, MODEL_TOTAL_INFLIGHT_LIMIT - max(0, MODEL_BACKGROUND_MIN_RESERVE)) > 0`（22.2/22.4 公式）。建议交互 `32`、后台上限 `8`、总上限 `32`、后台保底 `2` → 交互可用额度 `min(32, 30)=30`。
- 用 `python tools/capacity_sizing.py` 计算 `weights` 权重占用（`参数量(B) × 每参数字节数 ÷ 1024³`：FP16 27B ≈ 50.3 GiB，INT4 ≈ 12.6 GiB）与 KV Cache 估算。所有 KV 与单卡吞吐默认值均为**测算假设（assumption）**，脚本输出固定 `is_production_purchase_commitment=false`，不作为采购承诺。
- **GPU / 权重加载实测**：本机开发环境无 GPU 时，报告如实标记 `gpu_measured=false`、`weight_load_status="not_run_no_gpu"`；现场部署后用 `python tools/capacity_sizing.py --probe-url http://<vllm>:8000/v1 --probe-model <model>` 探测 `/models` 与真实流式补全 tokens/s。

### 3.3 扩容步骤

1. 先扩 PG：确认 `max_connections` 提升后 `pg_connection_budget` 仍通过，必要时加只读查询分离（注意 LangGraph checkpointer 写读一致性，必须走主库）。
2. 横向加 Agent 实例（`agent-3`...）：复用同一共享卷、PG URL、沙箱与网关；逐个加入后观察 `/api/admin/capacity/metrics` 的 `model_admission` 等待时长、PG 池等待、事件循环 lag 与 `rerank_fallback` 降级率。
3. 扩容触发参考（详见 `docs/ops/capacity-metrics.md`）：持续窗口内排队首事件或模型租约等待 p95 超阈值、PG 池等待升高或 rerank 降级率超阈值（样本≥20）时扩容；不得手工放大 `PG_POOL_MAX_SIZE` 绕过连接预算门禁。

## 4. 故障切换（RTO / RPO）

- **Agent 单点故障**：前置反向代理 / 健康检查摘除故障实例，流量切到存活实例（参考目标 RTO ≤ 30s，RPO = 0 个已提交会话/审批，因为状态在共享 PG）。审批中断态存于 PG checkpointer，任意存活实例可由 `approval_worker` 恢复执行。
- **PostgreSQL 主库故障**：提升备库 `pg_ctl promote`（或 Patroni / repmgr 自动切换），将 `STATE_DATABASE_URL` 指向新主。默认**异步流复制**下未传送的 WAL 可能丢失，RPO 以演练实测的 `rpo_lost_committed`（丢失的已提交标记行数）如实记录；参考目标 RTO ≤ 120s，实测未达标标 `meets_reference_target=false`，不得宣称达标。建议生产配 `synchronous_commit=remote_apply` + 同步备库（权衡吞吐）或 WAL 归档缩短 RPO。
- **模型 / 网关故障**：LiteLLM `fallbacks: []`，本地 vLLM 不可达时返回明确错误（或 429/503 准入背压），**绝不自动回退到 DeepSeek 等外部云模型**。
- **沙箱故障**：代码执行返回沙箱不可用 fail-closed 提示，不回退宿主机 shell。

## 5. 备份、恢复与回滚

1. **备份**：`pg_basebackup` 或 `pg_dump` 一致性快照（含会话、审批、记忆、调度器、KB 元数据）+ 共享卷（`uploads/`、`outputs/`、KB 原始文件）归档与 **SHA-256 manifest**；密钥单独走企业备份渠道，不进 manifest 明文。注意现有 `tools/backup_*` 若未覆盖 uploads/outputs/KB 文件时须使用 22.5 演练中的 `pg_dump + 目录 manifest` 完整备份流程。
2. **恢复演练**：恢复到**全新空库 + 全新空目录**后，逐文件核对 SHA-256（`files_verified`）并核对核心表行数与演练写入标记（`database_rows_verified`），二者均通过才算恢复成功。
3. **应用回滚**：保留上一版本镜像 tag 与数据库迁移前快照；回滚应用镜像后先跑 `preflight` 与 `/api/ready`，确认 schema 兼容再切流量；若含破坏性迁移，须先恢复数据库备份再启动旧版本。

> 镜像固定说明：生产 compose 中 PostgreSQL（pgvector/pgvector:pg16）、LiteLLM、vLLM 均按 `@sha256:` 摘要固定并与 `docker/image-pins.json` 对齐；沙箱 `poc-sandbox:latest` 与 Agent `pap-agent:local` 属 `local_builds` 本地构建引用，`pap-agent:local` 正式投产前应由发布流水线替换为内网 registry 的摘要固定镜像。
