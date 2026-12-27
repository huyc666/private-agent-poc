# 分步部署执行手册 — GPU + Docker 生产机（v0.17.24）

目标：在一台 Linux GPU 机器上把框架从 zip 包部署到「上线验收通过」。
每步给出**可复制命令**与**验收点**，任一步验收不过即停下排查，不要带错继续。
配套文档：验收清单 [PRODUCTION.md](PRODUCTION.md) · 安全核查 [SECURITY.md](SECURITY.md) · 故障排查 [DEPLOYMENT.md](DEPLOYMENT.md) 第七节。

> 全程假设工作目录为解压后的 `agent-poc/`，以 `~` 表示。

---

## Step 0 · 前提检查（5 分钟）

```bash
nvidia-smi                      # 能看到 GPU，显存 ≥54GB（FP16）或用量化模型
docker --version && docker compose version
ls ./models/Qwen3-27B           # 模型权重已在本机（私有化不走在线拉取）
python3 --version               # ≥ 3.11
```

**验收点**：四项全部有输出；显存不足时准备 AWQ/FP8 量化版模型并改 `MODEL_PATH`。

---

## Step 1 · 解压与依赖

```bash
unzip private-agent-poc-v0.17.24.zip -d agent-poc && cd agent-poc
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt    # 内网环境指向内部 pip 源
```

**验收点**：`.venv/bin/python -c "import langgraph, fastapi, httpx"` 无报错。

**知识库准备**（如启用知识库问答）：示例库各跑一次建索引
`.venv/bin/python tools/build_kb.py kb/common` 与 `.venv/bin/python tools/build_kb.py kb/hr`；
语义检索默认本地离线推理（fastembed 随 requirements 安装），离线包预置模型权重在
`models/fastembed-cache/`：部署时用 `EMBED_CACHE_DIR` 指向该目录并保持 `HF_HUB_OFFLINE=1`
即可全程断网；加载受 `EMBED_LOAD_TIMEOUT`（默认 10 秒）保护，模型缺失或超时会快速降级
BM25 并告警。

---

## Step 2 · 生成四套密钥

```bash
python3 -c "import secrets; print(secrets.token_hex(32))"   # 执行 4 次，得 K1/K2/K3/K4
```

- K1 → `PACK_SIGNING_KEY`（包签名根密钥）
- K2 → 网关 master key（替换 `sk-poc-gateway`）
- K3 → PostgreSQL 密码（替换 `postgres`）
- K4 → `SANDBOX_AUTH_TOKEN`（沙箱调用令牌，Agent 与沙箱容器必须一致；v0.17.4 起未配置则沙箱拒绝执行）

**验收点**：四个值各不相同，已记入企业密码保管库（不要写进聊天/邮件）。

---

## Step 3 · 编写 .env（生产基线）

```bash
cp .env.example .env
cat > .env <<EOF
MOCK_LLM=false
LLM_BASE_URL=http://127.0.0.1:4000/v1
LLM_API_KEY=<K2>
MODEL_NAME=qwen-27b
CHECKPOINTER=postgres
DATABASE_URL=postgresql://postgres:<K3>@127.0.0.1:5432/agent_poc
SANDBOX_URL=http://127.0.0.1:9001
SANDBOX_AUTH_TOKEN=<K4>
CUSTOM_TOOLS_EXEC=sandbox
PACK_SIGNING_KEY=<K1>
AUTH_ENABLED=true
AUTH_BOOTSTRAP_ADMIN=admin
AUTH_TOKEN_TTL_HOURS=12
STATE_DB=./data/state.db
# 容量治理（v0.67 默认值，按单节点 8 路模型估算；可按需调整）
API_RATE_LIMIT_PER_MINUTE=120
CHAT_GLOBAL_CONCURRENCY=8
CHAT_USER_CONCURRENCY=2
CHAT_MAX_MESSAGE_CHARS=8000
LLM_REQUEST_TIMEOUT=60
LLM_MAX_RETRIES=2
CHAT_TURN_TIMEOUT=300
# 费用配额默认关闭；启用前确认 MODEL_PRICES 已配置 MODEL_NAME 单价
# USER_COST_QUOTA_24H=0
# GLOBAL_COST_QUOTA_24H=0
EOF
chmod 600 .env
```

**验收点**：`.env` 无 `DEEPSEEK_API_KEY`；权限 600；`MOCK_LLM=false`。

---

## Step 4 · 清理开发期残留（网关配置）

编辑 `gateway/litellm_config.yaml`：

1. 删除 `deepseek-chat` 整个 `model_list` 条目；
2. 删除 `router_settings.fallbacks` 一行（或改为第二台 vLLM）；
3. `general_settings.master_key` 改为 `<K2>`。

主模型地址（v0.17.32 SEC-5）：`litellm_config.yaml` 经 `VLLM_API_BASE`
环境变量读 vLLM 端点。`.env` 按部署拓扑写入
`VLLM_API_BASE=http://<GPU机器>:8000/v1`（同机 Docker 默认
`host.docker.internal:8000/v1` 已由 compose 注入，可不配；**删除 fallback
后此项必须正确**，主链路不再有 deepseek 兜底）。

编辑 `docker/docker-compose.postgres.yml`：`POSTGRES_PASSWORD` 改为 `<K3>`。

**验收点**：`grep -n deepseek gateway/litellm_config.yaml` 无输出；
`grep master_key gateway/litellm_config.yaml` 显示新密钥。

---

## Step 5 · 启动 vLLM（最耗时，先起）

```bash
export MODEL_DIR=./models MODEL_PATH=/models/Qwen3-27B
docker compose -f docker/docker-compose.yml up -d vllm
docker logs -f poc-vllm        # 等待 "Application startup complete"（首载 5-15 分钟）
curl http://127.0.0.1:8000/v1/models
```

**验收点**：`/v1/models` 返回里含 `qwen-27b`；`nvidia-smi` 显存占用符合预期。

---

## Step 6 · 启动 PostgreSQL / 沙箱 / 网关

```bash
docker compose -f docker/docker-compose.postgres.yml up -d
docker compose -f docker/docker-compose.sandbox.yml  up -d --build   # 自动读 .env 的 SANDBOX_AUTH_TOKEN 注入容器
docker compose -f docker/docker-compose.gateway.yml  up -d
```

**验收点**（逐条 200/healthy）：

```bash
docker compose -f docker/docker-compose.postgres.yml ps    # healthy
curl http://127.0.0.1:9001/health                   # 沙箱 200
curl -X POST http://127.0.0.1:9001/run -H 'Content-Type: application/json' \
  -d '{"code":"print(1)"}'                           # 无令牌 → 401/503 拒绝（fail-closed 生效）
curl -H "X-Sandbox-Token: <K4>" 'http://127.0.0.1:9001/modules?names=numpy,fastembed'
                                                     # 两项均为 true
curl http://127.0.0.1:4000/health/liveliness        # 网关 200
```

**知识库挂载验收**：确认容器内 `/kb/common/kb.db`、`/kb/hr/kb.db`、
`/kb/finance/kb.db` 可读；构建日志中向量模型预热失败只告警，不影响 BM25 检索。

---

## Step 7 · 包签名（强制信任模式）

```bash
.venv/bin/python tools/sign_pack.py --all
```

**验收点**：core-utils、weather-ops 均提示已签名；`packs/*/SIGNATURE` 文件存在。

---

## Step 8 · 启动 Agent 服务

```bash
nohup .venv/bin/python server/main.py --host 0.0.0.0 --port 7100 > agent.log 2>&1 &
sleep 20 && tail -30 agent.log
```

**验收点**：日志同时满足——`checkpointer: PostgresSaver`；模型已连接（无 LLM 告警）；
两个包 `已挂载`；无 fail-closed 告警；**首行打印引导 admin 的一次性 Key（立即抄走保存）**。

---

## Step 9 · 认证初始化

```bash
# 为每个使用者建账号（审批人加 --role approver；限期外包人员加 --days 30）
.venv/bin/python tools/manage_users.py add zhangsan --role user
.venv/bin/python tools/manage_users.py add lisi --role approver
# 浏览器端使用者设置登录密码（交互输入，不回显）
.venv/bin/python tools/manage_users.py passwd zhangsan
# 需要部门成本报表时为账号设置部门（v0.17.11）
.venv/bin/python tools/manage_users.py setdept zhangsan 财务部
.venv/bin/python tools/manage_users.py list
```

**验收点**：`list` 状态/角色/密码列正确；
`curl -X POST http://127.0.0.1:7100/api/chat` 无凭据返回 **401**。

---

## Step 10 · 上线验收（逐项实测）

按 [PRODUCTION.md](PRODUCTION.md) 第五节 12 条用例逐项执行
（真实对话 / 工具链 / 审批流 / 审计 / 会话持久化 / 沙箱强制 / 签名强制 /
未签名拦截 / 计量与金额 / 网关 fallback / 观测 / 知识库问答），再按
[SECURITY.md](SECURITY.md) 第七章「部署红线」过一遍。

**验收点**：12 条用例全过 + 红线 6 项全勾 → 上线。
容量边界另验：超长消息返回 `413 message_too_long` 且无会话写入；并发/限流
超限返回 `429`（并发带 `Retry-After: 1`）；断连或超时后
`concurrency_slots` 无残留；启用费用配额时 `preflight` 无
`capacity.model_prices` 失败项。

---

## 回滚

```bash
# 停 Agent（容器组件无需动），解压上一版本 zip，恢复旧 .env，重启即可
kill $(pgrep -f "server/main.py")
```

保留旧 zip 与旧 `.env` 是回滚前提；数据库结构变更均带自动迁移且向后兼容。

## 上线后运维速查

- **手工放包**：直接向 `packs/` 拷贝目录**不会热生效**（扫描结果有内存缓存）——重启服务生效，或走对话式创建流程（对话中让 Agent 调 `create_pack`，审批落盘后免重启挂载）；强制签名模式下手工包还需 `tools/sign_pack.py <包名>` 签名
- **备份**：PostgreSQL 使用 `python tools/pg_backup.py --verify`（校验和、manifest、
  临时库恢复校验）；升级前必须有新鲜 `passed` 备份，否则 preflight 的
  `backup.latest_verified` 失败。SQLite 部署备份 `data/`。详见
  `docs/BACKUP_RESTORE.md`。
- **密钥轮换**：换 `PACK_SIGNING_KEY` 后必须 `tools/sign_pack.py --all` 重签；
  九类密钥（含网关 master key、PG 密码、沙箱令牌、连接器 HMAC）的完整步骤见
  `docs/KEY_ROTATION.md`
- **现场排障**：`python tools/preflight.py` → `docs/FDE_TROUBLESHOOTING.md`；
  沙箱见 `docs/SANDBOX_OPS.md`，控制台见 `docs/CONSOLE_GUIDE.md`
- **用户轮换**：`manage_users.py rotate <用户名> --days N`，旧 Key 立即失效
- **水平扩展**：前置负载均衡 + 多节点 Agent（状态已外置，见 CONCURRENCY.md 第六节）
- **容量压测**：`python tools/capacity_probe.py --users 4 --requests-per-user 6 --model-delay 0.25`
  （临时库 + 假模型，输出吞吐、p50/p95、429/5xx、槽位峰值/残留和事件循环延迟）
