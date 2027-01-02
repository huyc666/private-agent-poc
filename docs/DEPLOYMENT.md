# POC 部署手册 — 私有化企业智能助手（v0.12.0 首版，持续更新至 v0.17.24）

> 生产上机（GPU+Docker 机器）请先看 [PRODUCTION.md](PRODUCTION.md)（生产部署清单：密钥、强制签名、验收用例）；
> 本手册为各组件的详细部署步骤，v0.13.0–v0.17.24 同样适用（新增配置项见 .env.example：
> 认证 AUTH_*、沙箱令牌 SANDBOX_AUTH_TOKEN、受信代理 AUTH_PROXY_ALLOWED_IPS、
> 模型单价 MODEL_PRICES、embedding 引擎 EMBED_BACKEND 等）。

> 目标读者：运维 / 部署工程师。按顺序照做即可，每步都有验证命令。
> 全程离线内网可完成（Docker 镜像与 pip 包需提前通过内网镜像仓库/代理准备）。

## 一、总体架构与组件清单

| 组件 | 作用 | 必需性 | 端口 |
|---|---|---|---|
| vLLM 推理服务 | 加载 Qwen 27B，提供 OpenAI 兼容接口 | 必需（真实模式；无 GPU 时可临时用 DeepSeek 云端，见步骤 2 附注） | 8000 |
| Agent 服务 | 对话界面 + Agent 运行时 + 工具系统 + Skills + 自定义工具热加载 | 必需 | 7100 |
| 代码沙箱 | 隔离执行 Python 代码与自定义工具 | 真实模式必需（不部署则 `run_python_code` 禁用、自定义工具 fail-closed；Mock 模式 `auto` 可回退本地）；v0.17.4 起需配 `SANDBOX_AUTH_TOKEN`，未配置默认拒绝执行 | 127.0.0.1:9001 |
| PostgreSQL | checkpointer 持久化（会话/审批现场重启不丢） | 可选（默认 memory 模式） | 127.0.0.1:5432 |
| Langfuse 观测栈 | 调用链追踪（6 容器） | 可选 | 3000（可用 `LANGFUSE_WEB_PORT` 改宿主端口）, 9090-9091 |

功能一览（全部已在 DeepSeek deepseek-chat 真实链路实测通过）：

- **Agent 循环**：LangGraph ReAct + SSE 流式输出 + 会话记忆
- **多 Agent 编排**：`orchestrate_subtasks` 工具触发 orchestrator-worker 子图（拆分子任务 → Send 并行执行 → 整合），worker 只持安全工具子集；调研、对比、批量处理等可拆分任务通用
- **工具通道**：内置工具（进程内）/ 企业连接器（HTTP 或 MCP 子进程，注册表热加载）/ MCP 工具（stdio 子进程）/ 对话式自定义工具（热加载）
- **Skills 技能系统**：渐进式披露（索引注入系统提示词，按需 load_skill 拉全文）
- **人工审批流**：危险操作挂起即返回，审批人可隔天处理；后台 worker 认领并续跑，失败不重试（fail-closed）
- **天气多数据源降级链**：Open-Meteo 主源 → itboy 兜底源，均免 key
- **观测**：Langfuse 接入，不可达时自动降级不阻塞主链路

## 二、机器准备

**GPU 机器（跑 vLLM）**：

| 项目 | 要求 |
|---|---|
| GPU | 27B FP16 ≈ 54GB 显存 + KV cache：A100/H100 80G 单卡，或 2×RTX 4090 24G（`--tensor-parallel-size 2`），或用 AWQ/FP8 量化版降到单卡 24G |
| 运行时 | Docker + NVIDIA Container Toolkit |
| 模型权重 | 提前下载到 `./models/` 目录（内网通过模型仓库分发） |

**应用机器（跑 Agent / 沙箱 / Langfuse，可与 GPU 机器同机）**：

| 项目 | 要求 |
|---|---|
| CPU/内存 | 4 核 / 8GB 起步（Langfuse 栈建议 8GB） |
| Python | 3.11+（建虚拟环境） |
| Docker | 部署沙箱 / Langfuse 时需要 |

## 三、部署步骤

### 步骤 0：获取代码与环境

```bash
cd agent-poc
python -m venv .venv
# 生产部署用锁文件（版本与哈希固定，可复现）：
# Windows: .venv\Scripts\pip install --require-hashes -r requirements.lock -i <内网pip源>
# Linux:   .venv/bin/pip install --require-hashes -r requirements.lock -i <内网pip源>
# 开发机如需额外工具链：再加 -r requirements-dev.lock
cp .env.example .env
```

`requirements.lock` 由 `python tools/lock_deps.py` 生成，每个包都带
`--hash=sha256:`，`--require-hashes` 会逐包校验制品完整性；锁头记录
`requirements.txt` 的 sha256 指纹，源清单改动后 `python tools/lock_deps.py --check`
会失败，提示重新锁版并重跑回归。

**离线/内网安装**：把 `requirements.lock` 与 `pip download -r requirements.lock
--require-hashes -d wheelhouse` 下载的 wheelhouse 一起带进内网，安装时用
`pip install --require-hashes --no-index --find-links wheelhouse -r requirements.lock`。
`requirements.lock` 同时收录 win32/linux/darwin 三平台哈希，可直接复用。

**供应链门禁**（有网环境或定期巡检时执行）：

```bash
python tools/lock_deps.py --check          # 锁与源清单一致
python tools/supply_chain_check.py         # pip-audit 漏洞门禁（直接依赖命中即阻断）
python tools/gen_sbom.py                   # 生成 docs/sbom/pap-<version>.cdx.json
```

验证（Mock 模式，无 GPU）：

```bash
# Windows: .venv\Scripts\python.exe server\main.py
# Linux:   .venv/bin/python server/main.py
curl http://localhost:7100/api/health
# 返回 mode:"mock" 且 tools 列表非空（内置 + MCP + 自定义工具；连接器
# 出厂默认关闭，启用后其工具会追加进来）即成功；
# 浏览器打开 http://localhost:7100 可对话（Mock 演示回复）
```

Mock 模式可体验：工具调用链路 / 审批流（「删除文件 test.txt」）/
Skills（「有哪些技能」「创建一个技能」）/ 自定义工具（「创建一个工具」）。

### 步骤 1：部署 vLLM（GPU 机器）

```bash
# 模型权重放入 ./models/Qwen3-27B（或修改 docker/docker-compose.yml 的 MODEL_DIR/MODEL_PATH）
docker compose -f docker/docker-compose.yml up -d vllm

# 验证（首次加载模型需几分钟）
curl http://localhost:8000/v1/models
```

关键参数（compose 已预置）：`--enable-auto-tool-choice --tool-call-parser hermes`
（Qwen 系列在 vLLM 下启用 function calling 的必要开关）。

多卡张量并行：在 command 末尾加 `--tensor-parallel-size 2`。

### 步骤 2：Agent 接入真实模型

编辑 `.env`：

```
MOCK_LLM=false
LLM_BASE_URL=http://<GPU机器IP>:8000/v1
MODEL_NAME=qwen-27b
```

重启 Agent 服务，验证：

```bash
curl http://localhost:7100/api/health   # mode 应为 "live"
```

浏览器里问「北京天气怎么样」，应看到模型自主调用天气工具。

### 步骤 2b（可选，生产推荐）：LiteLLM 网关

所有 LLM 请求统一走网关，获得**限流、审计、主备 fallback**，对 Agent 完全透明
（OpenAI 兼容，MODEL_NAME 用逻辑名即可）：

```bash
docker compose -f docker/docker-compose.gateway.yml up -d
curl http://127.0.0.1:4000/health/liveliness   # "I'm alive!"
```

`.env` 改为指向网关并重启 Agent：

```
LLM_BASE_URL=http://127.0.0.1:4000/v1
LLM_API_KEY=sk-poc-gateway     # 网关 master_key（生产必改，与 gateway/litellm_config.yaml 同步）
MODEL_NAME=qwen-27b            # 逻辑模型名：vLLM 宕机时网关自动切 deepseek-chat
```

路由/限流/fallback 规则见 `gateway/litellm_config.yaml`（纯 ASCII 注释——
litellm 按系统默认编码读 YAML，中文注释会在中文版 Windows 上启动失败，已踩坑）。
正式私有化部署请删除配置中的 deepseek 备模型（或改为第二台 vLLM）。

主模型（vLLM）地址经 **`VLLM_API_BASE`** 环境变量注入（v0.17.32 SEC-5），
不再写死在 YAML 里——容器内的 `127.0.0.1` 指向网关自身而非 vLLM，此前
DeepSeek fallback 会掩盖这一错配。Compose 默认注入
`http://host.docker.internal:8000/v1`（宿主机 vLLM，Linux 依赖 compose 里的
`extra_hosts: host-gateway`）；vLLM 在其他机器时在 `.env` 配
`VLLM_API_BASE=http://<GPU机器>:8000/v1`。无 Docker 直跑 litellm 时须先
`export VLLM_API_BASE=...` 再启动。

无 Docker 的开发机也可以本机起网关：
`pip install "litellm[proxy]" && litellm --config gateway/litellm_config.yaml --port 4000`
（注意：litellm[proxy] 会把 mcp 包升到 2.x 与 fastmcp 3.x 冲突，
requirements.txt 已锁定 `mcp>=1.10,<2`，如被冲掉请重装该约束）。

> **附注（无 GPU 的临时开发方案）**：任何 OpenAI 兼容接口都能接入。
> DeepSeek 为例：`LLM_BASE_URL=https://api.deepseek.com/v1`、
> `LLM_API_KEY=sk-...`、`MODEL_NAME=deepseek-chat`（或 deepseek-reasoner）。
> ⚠️ 数据会发送到云端，仅用于开发联调，正式私有化部署必须切回 vLLM。

### 步骤 3（可选）：部署代码执行沙箱

```bash
# 先生成沙箱令牌（Agent 与沙箱必须一致；v0.17.4 起未配置令牌 = 拒绝执行）
python3 -c "import secrets; print(secrets.token_hex(32))"
SANDBOX_AUTH_TOKEN=<上面生成的令牌> docker compose -f docker/docker-compose.sandbox.yml up -d
curl http://127.0.0.1:9001/health   # {"status":"ok","tools_dir":"/tools",...}
```

`.env` 配置并重启 Agent：

```
SANDBOX_URL=http://127.0.0.1:9001
SANDBOX_AUTH_TOKEN=<同一个令牌>
```

> v0.17.4 起沙箱鉴权 fail-closed：`/run`、`/run_tool` 校验 `X-Sandbox-Token`，
> 未配置令牌时默认拒绝执行（503）。仅兼容存量未鉴权部署可显式
> `SANDBOX_OPEN_MODE=true` 临时放开（不建议生产使用）。

部署后两个变化：

1. `run_python_code` 工具解锁（未部署时一律拒绝执行，fail-closed）；
2. **自定义工具与领域包工具自动切换为沙箱隔离执行**：`custom_tools/` 与 `packs/`
   以只读卷挂入容器，Agent 主进程只用 ast 静态提取签名（零自定义代码执行），
   实际调用走沙箱 `/run_tool` 端点的隔离子进程（领域包工具带 `pack` 字段，
   从 `/packs/<包名>/tools/` 取文件）。`curl http://localhost:7100/api/health`
   中 `custom_tools_exec` 显示 `sandbox` 即生效。

沙箱容器锁定措施：只读文件系统、去掉全部 capabilities、禁提权、非 root、
CPU 0.5 核 / 内存 256MB / PID 64 限额、仅监听 127.0.0.1。

执行模式由 `CUSTOM_TOOLS_EXEC` 控制（默认 `auto`）。真实模型模式
（`MOCK_LLM=false`）只允许沙箱执行，`auto`/`local` 会在运行时归一为
`sandbox` 并告警；`local` 本地执行仅在 Mock 开发模式可用。

| 取值 | 行为 |
|---|---|
| `auto` | Mock 模式：沙箱可达走沙箱，宕机回退本地；真实模式：按 `sandbox` 处理 |
| `sandbox` | 强制沙箱；不可达时 fail-closed，不加载任何自定义工具 |
| `local` | Mock 模式主进程本地执行；真实模式归一为 `sandbox` 并告警 |

**领域包依赖自动构建（v0.28.0 起，PLAN 7.4）**：领域包在 `pack.yaml` 声明
`requires_modules` 后，不再需要手工改 `sandbox/Dockerfile`。Agent 汇总全部
已启用包的依赖 → 写入 `sandbox/requirements.pack.txt`（构建上下文内，随仓库
提供空默认文件）→ `docker compose build` 重建镜像。两种触发方式：

```bash
# ① 管理端点（admin Bearer；dry_run 默认 true，只汇总写清单）
curl -X POST http://127.0.0.1:7100/api/admin/sandbox/rebuild \
     -H "Authorization: Bearer $ADMIN_KEY" \
     -H "Content-Type: application/json" \
     -d '{"dry_run": false, "recreate": true}'
# ② 对话内让 Agent 调内置工具 rebuild_sandbox_image（走审批门）
```

依赖检查口径与执行环境对齐：`local` 模式查 Agent 进程，`sandbox` 模式查
沙箱 `/modules` 端点（容器内真实结果），沙箱不可达时按缺失处理（fail-closed，
不静默降级）。相关配置：

| 变量 | 默认 | 说明 |
|---|---|---|
| `SANDBOX_AUTO_BUILD` | `false` | 启动时自动重建镜像（属部署动作，默认关闭） |
| `SANDBOX_PIP_INDEX_URL` | 清华源 | 构建期 pip 源，内网部署改内部镜像源 |
| `SANDBOX_BUILD_TIMEOUT` | `900` | 单条构建命令超时（秒） |
| `SANDBOX_REQUIREMENTS_FILE` | `sandbox/requirements.pack.txt` | 依赖清单路径（必须在构建上下文内） |
| `SANDBOX_COMPOSE_FILE` | `docker/docker-compose.sandbox.yml` | 构建使用的 compose 文件 |

**基础依赖锁版本**：`sandbox/requirements.base.txt` 固定 fastapi / uvicorn /
opentelemetry-api 的版本，与包依赖清单分开。不锁版本会随索引漂移——实测
fastapi 0.165.1 搭配 opentelemetry-api 1.46.0 时每个请求都返回 500
（`get_logger() takes 1 positional argument but 3 positional arguments were given`）。
升级该文件后必须实测容器内 `/health` 与 `/run_tool` 再提交。

### 步骤 4（可选）：部署 Langfuse 观测栈

```bash
docker compose -f docker/docker-compose.langfuse.yml up -d
# 首次启动 ClickHouse 迁移需 1~2 分钟
curl http://localhost:3000/api/public/health   # {"status":"OK",...}
```

> 3000 端口被占用时改宿主端口：`LANGFUSE_WEB_PORT=3100 docker compose ... up -d`
> （Agent 侧 `.env` 同步设 `LANGFUSE_HOST=http://localhost:3100`；NEXTAUTH_URL 已随该参数联动）。
> 国内网络拉镜像慢时，可把 compose 中镜像名加镜像源前缀（如 `ghcr.m.daocloud.io/...`）。

控制台 http://localhost:3000 ，预置账号 `admin@poc.local` / `admin1234`
（组织/项目/密钥已由 LANGFUSE_INIT_* 自动创建：pk-lf-local / sk-lf-local）。

`.env` 开启观测并重启 Agent：

```
LANGFUSE_ENABLED=true
# Langfuse 在别的机器时改：LANGFUSE_HOST=http://<观测机器IP>:3000
```

验证：页面头部徽章变绿「📊 Langfuse 已连接」；发一条消息后控制台 Traces 出现记录。
**Langfuse 宕机不影响聊天**（自动降级停用，徽章变红）。

### 步骤 5（可选，生产推荐）：PostgreSQL 持久化

会话记忆与审批中断现场默认存在进程内存（MemorySaver，重启即丢）。
换成 PostgreSQL 后服务重启不丢，也是多实例部署的前提。
**v0.35.0 起审批异步化把中断现场当执行队列，这一步从「推荐」变成「生产必需」**——
memory 模式下服务重启会丢失中断现场，待执行的审批会被后台 worker 判为 `failed`
（不会静默降级成别的操作，但需要人工重新发起）：

```bash
docker compose -f docker/docker-compose.postgres.yml up -d
docker exec poc-postgres pg_isready -U postgres   # accepting connections
```

`.env` 配置并重启 Agent：

```
CHECKPOINTER=postgres
DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc
```

首次启动自动建表（幂等）。启动日志出现
`checkpointer: PostgresSaver @ 127.0.0.1:5432/agent_poc` 即生效；
连不上会 fail-fast 并给出明确指引。

> ⚠️ postgres 模式仅支持 Linux/macOS 部署：psycopg 异步模式与 Windows 的
> ProactorEventLoop 不兼容（而 MCP stdio 子进程在 Windows 又依赖 Proactor）。
> Windows 开发机请保持 `CHECKPOINTER=memory`。
> POC 默认口令 postgres/postgres 仅用于演示，**生产必改**（同步改 DATABASE_URL）。

### 步骤 5b：多节点部署与滚动升级（v0.63+）

多节点前提：

- 所有节点共享同一 PostgreSQL，并设置
  `STATE_BACKEND=postgres`、`USAGE_BACKEND=postgres`、
  `CHECKPOINTER=postgres`；
- 每个节点只跑一个应用进程（`WEB_CONCURRENCY=1`）。同一节点内多 worker
  仍被启动检查拒绝；
- 各节点时钟用 NTP 对齐；跨机部署必须用 PostgreSQL，SQLite 只适合同机
  多进程。

启动后每个进程登记为独立 `cluster_instances` 行，并竞争 `scheduler`
领导者租约。只允许领导者跑定时触发与周期恢复；上传事件、普通 chat、
审批执行可在任意节点发生。运行租约与审批 resume 都有 owner 心跳，活节点
的在途任务不会被重启节点清理。

滚动升级步骤（仅限 v0.63+ 且集群协议一致的版本）：

1. 记录当前 `cluster_instances`、`cluster_leases` 与运行中的
   `workflow_schedules.running_owner` 快照；
2. 一次只停一台节点，等待其正常退出（释放领导者租约、标记实例 stopped）；
3. 升级该节点并启动，确认日志出现实例登记成功；
4. 观察至少一个 `RECOVERY_INTERVAL`（30s），确认另一台在途任务未变化；
5. 重复下一台。任意时刻至少保留一台旧协议节点在线。

禁止事项：

- 从 v0.62 及更早版本直接滚动到 v0.63：旧代码启动时会全局清租约，必须
  先停全部旧节点，再升级并以空闲状态启动；
- 同时停两台节点，或让多台节点共用同一个 `INSTANCE_ID`；
- 在滚动过程中修改集群协议（实例/租约表结构、owner/heartbeat 语义、
  恢复规则或审批 resume 心跳语义）。

故障演练：

- 对持有运行租约的进程执行 `kill -9`，等待超过 90s，另一节点应接管并
  将旧实例标记为“运行租约被接管”；旧进程若恢复，不得再写步骤或终态；
- 停掉领导者进程，另一节点应在 60s 内接任并继续定时触发；
- 审批 resume 进程被杀后，超过 120s 无心跳才允许其他节点转 failed，
  期间不得重复执行同一审批。

### 步骤 5c：共享文件资产（v0.64+）

多节点部署时，上传、产出与知识库源文件必须位于所有节点可见的同一份
NFSv4.1+ 或 SMB3 POSIX 挂载目录；只支持 POSIX 目录语义，不接对象存储。

```text
UPLOADS_DIR=/srv/pap/share/uploads
OUTPUTS_DIR=/srv/pap/share/outputs
KB_HOME=/srv/pap/share/kb
```

要求：

- 三个目录必须在应用启动前由部署方创建并挂载好，且运行账号可读写；
  外部目录缺失时应用不会自动创建，`GET /api/readiness` 返回 503，
  上传/下载/产出/KB 接口返回业务错误，避免把未挂载目录当成空目录；
- 每个节点挂载到相同逻辑结构；不要跨节点混用本地目录；
- NFS/SMB 必须保证同目录 `rename` 原子性或等效语义，否则只能接受
  「读取时可能短暂看到旧版本」，不得出现半文件；
- `kb.db` 是 SQLite 派生索引，不适合多节点同时写；重建 KB 时在维护窗口
  单点执行，应用侧只读；
- 未配置上述变量时仍使用 v0.63 本地默认目录，本地目录继续保留启动时
  旧目录迁移行为。

从本地旧目录迁移到共享目录时，先停写，再执行一次性工具：

```powershell
python tools/migrate_file_assets.py `
  --source-uploads <旧 uploads> --target-uploads /srv/pap/share/uploads `
  --source-outputs <旧 outputs> --target-outputs /srv/pap/share/outputs `
  --source-kb <旧 kb> --target-kb /srv/pap/share/kb `
  --dry-run --verify sha256
```

`--dry-run` 只列计划不写盘；默认遇到内容冲突失败，确认后用 `--force`
覆盖；工具不删除源目录。迁移完成后重新执行去掉 `--dry-run` 的命令，
再按 `docs/BACKUP_RESTORE.md` 做文件与数据库的一致性核对。

上线检查：

```powershell
curl http://127.0.0.1:7100/api/readiness
```

返回 `{"status":"ready","file_assets":"ok"}` 表示三个根可用；503 时
`file_assets` 给出首个异常根（`uploads` / `outputs` / `kb`），不返回
物理路径。登录后的 `/api/health` 也包含同一字段。

### 步骤 5d：存活/就绪探针与负载均衡（v0.65+）

负载均衡请使用 `/api/liveness` 与 `/api/readiness`，不要用人工诊断端点
`/api/health` 摘流。readiness 会按部署形态检查状态库、checkpointer、文件根、
模型、沙箱、调度与审批 worker；任一必检项不可用即 503。完整检查项、
超时参数、Nginx 示例与故障演练见
[HEALTH_READINESS.md](HEALTH_READINESS.md)。

多 Web worker 必须设置 `SCHEDULER_ENABLED=false`，调度角色放单独单进程节点；
否则 readiness 会 fail-closed 返回 503。

### 步骤 5e：容量、超时与配额治理（v0.67+）

请求入口增加容量边界，默认值适用于单节点 8 路流式模型：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `CHAT_MAX_MESSAGE_CHARS` | `8000` | 单条消息 Unicode 码点上限；超限 `413 message_too_long`，在写会话/审批/usage 前拒绝 |
| `LLM_REQUEST_TIMEOUT` | `60.0` | 单次模型请求超时（秒） |
| `LLM_MAX_RETRIES` | `2` | SDK 瞬态错误最大重试次数（首次 + 2 次重试） |
| `CHAT_TURN_TIMEOUT` | `300.0` | 单轮墙钟预算（秒，不含同会话排队）；超时 SSE `error.code=turn_timeout`，run 状态 `timeout` |
| `API_RATE_LIMIT_PER_MINUTE` | `120` | 每认证用户（无身份按客户端 IP）固定 60s 窗口 `/api/*` 限流；`0` 显式关闭；`/api/liveness`、`/api/readiness` 豁免 |
| `CHAT_GLOBAL_CONCURRENCY` | `8` | 对话全局并发槽上限（`/api/chat`、连接器入站、审批续跑共用） |
| `CHAT_USER_CONCURRENCY` | `2` | 单用户并发槽上限 |
| `USER_COST_QUOTA_24H` | `0` | 单用户滚动 24h 费用配额（元，`0` 关闭） |
| `GLOBAL_COST_QUOTA_24H` | `0` | 全局滚动 24h 费用配额（元，`0` 关闭） |

错误契约（响应不回显 URL、路径、密钥或异常原文）：

- 消息超长：`413 {"error":"message_too_long","message":"消息过长，请缩短后重试或使用文件上传","max_chars":N}`，
  `Cache-Control: no-store`；连接器入站同一上限，按连接器结构返回 `400`。
- API 限流：`429 {"error":"rate_limited","message":"请求过于频繁，请稍后重试"}` +
  `Retry-After`（距当前窗口结束的秒数）。
- 并发超限：`429 {"error":"concurrency_limit","message":"当前请求过多，请稍后重试"}` +
  `Retry-After: 1`；审批 worker 拿不到槽时保持 pending，下轮重试。
- 费用配额：入口 `429 {"error":"quota_exceeded","message":"费用配额已用尽，请联系管理员"}`；
  在途请求在下次模型调用前以 SSE `error.code=quota_exceeded` 中止。
- 容量依赖库不可用：已启用的限流/并发/配额检查 fail-closed，
  `/api/chat` 返回 `503 {"error":"service_unavailable"}`；连接器入站同样按 `503` 映射。

费用配额启用时，`preflight` 的 `capacity.model_prices` 会在当前 `MODEL_NAME`
缺少 `MODEL_PRICES` 单价时 fail。并发槽与限流计数存放在 `STATE_DB`
（Postgres 部署自动建表），跨节点共享；正常结束、断连、超时都会释放槽位。

压测可复现命令（临时库 + 本地假模型 + 真实 uvicorn）：

```bash
python tools/capacity_probe.py --users 4 --requests-per-user 6 --model-delay 0.25
```

输出包含吞吐、成功请求 p50/p95、429/5xx 计数、槽位峰值与残留、事件循环延迟；
门槛为意外 5xx=0、并发峰值不超上限、结束后槽位归零、事件循环延迟 p95≤100ms。

### 步骤 5f：容量规划与扩容（v0.76+）

本节给出扩容时的三个硬约束：数据库连接、调度执行并发、跨节点并发槽。
改任何上限前先按下面的公式核算，否则表现为 `503 service_unavailable`
（连接池 5s 取不到连接）或长时间排队。

**① PostgreSQL 连接预算**

每个应用实例固定持有三个连接池，单池上限均为 8（默认保持，v0.104 起支持 `PG_POOL_MIN_SIZE` / `PG_POOL_MAX_SIZE` / `PG_CHECKPOINTER_POOL_MAX` 环境变量覆盖，非法组合 `min>max` 启动即拒绝；多节点模式须保证 `实例数 × 单实例峰值 ≤ PG max_connections × PG_CONNECTION_UTILIZATION_CAP(默认0.8)`）：

| 池 | 配置来源 | 上限 |
|---|---|---|
| 业务状态库 | `STATE_DATABASE_URL`（回退 `DATABASE_URL`） | 8 |
| 用量库 | `USAGE_DATABASE_URL`（回退 `DATABASE_URL`） | 8 |
| checkpointer | `DATABASE_URL`（`CHECKPOINTER=postgres` 时） | 8 |

因此单实例连接峰值 ≈ 24；若 `STATE_DATABASE_URL` 与 `USAGE_DATABASE_URL`
指向同一 URL，两个池共享同一个 `ConnectionPool`（按 URL 缓存），峰值降为 16。

部署前按下面的公式核算 `max_connections`：

```
max_connections >= 实例数 × 单实例峰值 + 余量
```

余量至少包含：运维/监控连接（pgAdmin、备份、`psql` 排障）、迁移工具、
连接池重建时的短暂双份。经验值取 `max(10, 实例数 × 2)`。

示例（PostgreSQL 默认 `max_connections=100`）：

- 状态库与用量库同 URL、checkpointer 同库：单实例 16，
  `(100 − 10) / 16 ≈ 5` → 最多 5 个应用实例；
- 三库分离或状态/用量不同 URL：单实例 24，
  `(100 − 10) / 24 ≈ 3` → 最多 3 个应用实例；
- 要跑 6 个实例，先把 `max_connections` 提到 `6 × 24 + 12 = 156`，
  并同步核对实例内存（每个连接在 PG 侧约占 5–10MB）。

不要用调小池上限来硬塞实例数：`timeout=5` 秒的取连接失败会直接映射为
入口 503，且调度与审批也共用这两个池。`preflight` 的 `capacity.*` 与
`/api/readiness` 只验证可用性，不校验实例数，容量核算必须人工完成。

**② 调度执行并发（`SCHEDULER_MAX_CONCURRENT`）**

定时触发与上传事件由调度领导者节点执行，每个作业一个 `asyncio` 任务。
v0.76 起用进程内信号量限制同时在跑的作业数：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `SCHEDULER_MAX_CONCURRENT` | `2` | 单实例同时执行的调度作业数；超出的作业在内存排队，不占额外数据库连接 |

单个作业内部还可并行：并发度 = `min(扇出上限, max_parallel, 4)`
（`GLOBAL_MAX_PARALLEL=4`），因此默认配置下单节点调度侧约 8 路模型调用，
与 `CHAT_GLOBAL_CONCURRENCY=8` 对齐。

扩容口径：

- **纵向**：提高 `SCHEDULER_MAX_CONCURRENT`。每 +1 约多 4 路模型调用，
  需同步确认 vLLM 的 `--max-num-seqs` 与 GPU 显存余量；不建议超过
  `CHAT_GLOBAL_CONCURRENCY / 4`（默认即 2），否则调度会挤占在线对话。
- **横向**：增加 API 节点只提升 chat 与审批吞吐，**不提升定时触发吞吐**——
  同一数据库只有一个调度领导者。要让定时任务横向扩展，需按业务拆分
  独立部署（各自独立 `DATABASE_URL`），或把重作业改为上传事件/外部触发。
- 排队中的作业不占数据库连接，但会延迟到点触发；若观察到
  `workflow_trigger_attempts` 的 `triggered` 到 `finished_at` 间隔持续拉长，
  优先查模型侧排队，其次再调并发。

**③ 跨节点并发槽（`CHAT_GLOBAL_CONCURRENCY`）**

对话并发槽存放在状态库的 `concurrency_slots` 表，按 `scope` 共享，
因此 `CHAT_GLOBAL_CONCURRENCY=8` 是**整个集群**的上限，不是单节点上限。
加节点不会自动提高总并发；需要更高总并发时显式调大该值，并同步核算
模型服务与数据库连接预算。槽位有 60s TTL 与 15s 心跳，节点异常退出后
最迟一拍回收，不需要手工清理。

**④ 模型侧总并发估算**

调度作业**不占用**对话并发槽（槽位只覆盖 `/api/chat`、连接器入站与
审批续跑），因此模型服务的总并发需求是两段相加：

```
模型并发 ≈ CHAT_GLOBAL_CONCURRENCY
         + 调度领导者数(1) × SCHEDULER_MAX_CONCURRENT × 单作业并行度(≤4)
```

默认配置（8 + 1×2×4）峰值约 16 路，需确认 vLLM `--max-num-seqs` 与
显存余量能覆盖；若模型侧排队成为瓶颈，优先降 `SCHEDULER_MAX_CONCURRENT`，
再考虑扩容 GPU 节点。

### 步骤 6（可选）：天气数据源

默认可用，无需配置。降级链：Open-Meteo（主源，全球城市，免 key）→
itboy 免费天气（兜底，国内区县，免 key）。本机无外网时两个源都不可达，
工具返回明确错误并提示配置代理：

```
# 内网通过代理访问 Open-Meteo：
WEATHER_GEOCODING_URL=http://<内部代理>/v1/search
WEATHER_API_URL=http://<内部代理>/v1/forecast
# 或关闭兜底源：WEATHER_ITBOY_ENABLED=false
```

### 步骤 7（可选）：知识库问答（RAG，v0.17.24）

依赖已随 requirements.txt 安装（含 fastembed），放好文档后一条命令建索引：

```
# 源文档放入 kb/<库名>/（支持 md/txt/Word/PDF/Excel/PPT/网页）
# 示例库：
.venv/bin/python tools/build_kb.py kb/common    # 通用知识库（平台包，全员可用）
.venv/bin/python tools/build_kb.py kb/hr        # HR 知识库（kb-demo 包，仅人事部门）
.venv/bin/python tools/build_kb.py kb/finance   # 财务知识库（kb-finance-demo 包，仅财务部门）
```

- 检索为「关键词 + 语义」混合排序；语义引擎默认本地离线推理，未配置或引擎
  不可用时自动退化为关键词检索，不报错
- **内网断网部署（v0.93）**：模型权重随离线包预置在 `models/fastembed-cache/`
  （`MANIFEST.json` 逐文件 sha256 校验），运行期默认 `EMBED_LOCAL_FILES_ONLY=1`、
  `HF_HUB_OFFLINE=1`，无需联网首次下载；把 `EMBED_CACHE_DIR` 指向该目录即可全程断网。
  模型缺失或加载超过 `EMBED_LOAD_TIMEOUT`（默认 10 秒）时快速失败并告警，检索退化为 BM25
- 损坏文档、扫描件 PDF、老格式（.doc/.xls/.ppt）自动跳过并打 WARNING，不阻塞整库
- 知识更新：替换/新增文档后重跑该库的 build_kb 命令即可，不碰包签名、免重启
- **部门专属库**（v0.17.26）：领域包用 `pack.yaml` 的 `allowed_departments` 声明可见
  部门（示例 `kb-demo` 仅 `hr`、`kb-finance-demo` 仅 `finance`）；账号侧用
  `python tools/manage_users.py setdept <用户> <部门>` 设置部门（SSO 部门头透传同一
  字段）。未分配部门的账号检索不到任何部门专属库，通用库不受影响；调岗后改部门
  的下一轮对话即生效，无需重启或重新登录
- **沙箱内检索**（v0.66）：三个 KB 包均声明 `numpy`/`fastembed` 依赖，沙箱镜像
  已内置对应版本；`docker-compose.sandbox.yml` 将 `../kb` 只读挂载到 `/kb` 并注入
  `KB_COMMON_DIR`/`KB_HR_DIR`/`KB_FINANCE_DIR`。生产不再使用
  `SANDBOX_LOCAL_PACKS` 主进程白名单（默认空，真实模型模式下不生效），检索全部在
  沙箱执行；更新知识库后无需重建镜像，替换 `kb/<库名>/kb.db` 即可
- **跨领域共享库**（v0.17.27）：同一知识库可被多个领域包同时声明（如公司制度库
  同时挂人事/财务包），账号在任一声明包的授权范围内即可检索与点击出处定位；
  共享库各包须用不同工具名——冲突时相关包拒绝加载并提示原因（fail-closed），
  修复后重启生效

#### 知识库索引 PG 后端（v0.88，PLAN 18.4）

默认仍是 SQLite 单文件（`kb/<库名>/kb.db`），单实例部署无需任何改动。文档规模大
（经验阈值见下文容量基线）或多副本部署需要共用一份索引时，可把索引切到 PostgreSQL。

前置：索引库须支持 pgvector。`docker/docker-compose.postgres.yml` 已改用
`pgvector/pgvector:pg16`（带固定摘要），并在库内执行过：

```
docker exec poc-postgres psql -U postgres -d agent_poc -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

切换只需四个环境变量（`.env`）：

```
# 留空 = 跟随 STATE_BACKEND；也可单独覆盖，便于灰度
KB_INDEX_BACKEND=postgres
# 留空复用 DATABASE_URL
KB_INDEX_DATABASE_URL=
# 与 EMBED_MODEL 输出维度一致（bge-small-zh-v1.5 为 512）
KB_INDEX_VECTOR_DIM=512
# 可选：pgvector 检索候选宽度（正整数，默认 100；越大召回越高、延迟越高）
# KB_INDEX_HNSW_EF_SEARCH=100
```

改完重启服务，然后二选一完成索引落库：

- **路径 A（默认，推荐）**：以磁盘文档为真源全量重建，`python tools/build_kb.py kb/common`。
  语义最干净，但每个 chunk 都要重新 embedding，大库耗时较长、离线环境受模型限制。
- **路径 B（加速通道）**：搬现有 SQLite 索引，零 embedding 成本：
  `python tools/migrate_kb_pg.py --kb-home kb --dry-run` 先校验（`fingerprint_version`、
  `embed_backend`/`embed_model`、维度、旧库可增量复用），通过后去掉 `--dry-run` 搬移。
  校验不过会明确提示改走路径 A，不会硬搬脏库。搬完立刻再跑一次 `build_kb`：
  返回 `reason=unchanged` / `no_effective_changes` 即说明 PG 与磁盘文档完全对齐。

回滚：把 `KB_INDEX_BACKEND` 改回 `sqlite` 并重启即可，`kb.db` 一直保留；PG 侧数据不影响
继续使用 SQLite，确认无回滚需求后再手工清理（`DELETE FROM kb_chunks WHERE kb = '<库名>'`
等五表，含 `kb_postings`）。

注意事项：PG 不可达时检索直接报错（fail-fast，不静默回退 SQLite），便于尽早暴露部署问题；
`meta.dim` 与 `KB_INDEX_VECTOR_DIM` 不一致会提示重建索引；精排（RERANK）与后端无关，
退化口径不变。v0.91（PLAN 19.3）起 BM25 打分走 `kb_postings` 物化倒排，`meta.index_format=2`；
旧格式 PG 索引在 `build_kb` 时自动全量重建，也可用 `tools/migrate_kb_pg.py` 重新搬移。
`KB_INDEX_HNSW_EF_SEARCH` 只影响 pgvector HNSW 候选宽度（默认 100，非法值启动即报错），
大规模扩容或拆分知识库前请先跑 `tools/kb_capacity_probe.py` 复测容量基线。

#### 扫描件 OCR 与 xlsx 表格解析（v0.92，PLAN 19.4）

PDF 解析改为逐页判定：有文本层的页直接取文本，无文本层的空页才走离线 OCR。OCR 由
`rapidocr-onnxruntime`（内置 PP-OCRv4 检测/识别/方向模型，复用 `onnxruntime`）与
`pypdfium2`（内置 PDFium 渲染）承担，模型随 wheel 交付，全程不访问网络、不依赖外部服务；
离线部署按 `requirements.lock` 打入 wheelhouse 并预置模型缓存
（`python tools/offline_bundle.py`，模型位于 `models/fastembed-cache/`）。
依赖缺失或模型加载失败时自动降级：空页跳过并输出告警，不影响同文档文本页及其他文档；
整份 PDF 无文本层且 OCR 不可用/无文字时该文档跳过（错误信息含「扫描件」）。

可调环境变量（`.env`，均有安全默认值）：

```
# KB_OCR_ENABLED=1                 # 0/false/no/off 关闭 OCR（关闭后空页跳过并告警）
# KB_OCR_MIN_CONFIDENCE=0.60       # 页平均置信度阈值，低于阈值仍入库但告警请人工核对
# KB_OCR_MAX_PAGES=50              # 单份 PDF 最多 OCR 页数，0 不限，超限页汇总告警
# KB_OCR_RENDER_SCALE=2.0          # 页面渲染倍率（1.0=72dpi，2.0=144dpi）
# KB_OCR_MODEL_DIR=                # 可选自定义模型目录，缺文件则降级告警
```

解析告警通过构建结果 `warnings`（`[文档名, 告警]`）与 CLI `WARNING` 汇总输出（控制台重建
调用可直接看到 `warnings` 与 output），不持久化到索引 meta；运维需关注「低置信度」「OCR
不可用」「页数上限」三类告警并安排人工核对。xlsx 解析保留 Sheet 名、表头行、列字母/列名、
实际 Excel 行号与合并单元格上下文（`第{r}行（表头）：A列=...` / `第{r}行：A列（列名）=...`），
锚点仍为 `kind=sheet` + 实际行号，既有引用定位兼容。

#### 离线模型交付与加载降级（v0.93，PLAN 19.5）

宿主与领域包工具统一走 `server/kb_embed.py`：默认本地文件优先（`EMBED_LOCAL_FILES_ONLY=1`），
加载受 `EMBED_LOAD_TIMEOUT`（默认 10 秒）保护，首次失败在进程内缓存，后续调用立即降级
BM25 并告警，不再访问 HuggingFace 重试长阻塞。离线包用
`python tools/offline_bundle.py --out dist/offline` 预置模型到 `models/fastembed-cache/`
并纳入 `MANIFEST.json` 校验（`--verify` 可发现篡改/缺失；`--skip-models` 可跳过）。
部署时设置 `EMBED_CACHE_DIR=<离线包>/models/fastembed-cache`、`HF_HUB_OFFLINE=1`。

### 步骤 8（可选）：AD / LDAP 账号直连登录（v0.27.0）

已有 AD / OpenLDAP 的企业可让员工用目录账号直接登录平台，无需先由管理员建号：

```
LDAP_ENABLED=true
LDAP_SERVER_URL=ldaps://dc01.corp.example.com:636
LDAP_BASE_DN=DC=corp,DC=example,DC=com
LDAP_BIND_DN=CN=svc-pap,OU=Service,DC=corp,DC=example,DC=com
LDAP_BIND_PASSWORD=<服务账号口令>
# OpenLDAP 常见差异：LDAP_USERNAME_ATTR=uid  LDAP_DEPARTMENT_ATTR=ou
```

- **认证链路**：本地密码（PBKDF2）优先 → 失败且该账号本地无密码 → 服务账号
  bind → 按 `LDAP_USERNAME_ATTR` 搜索（结果必须**恰好一条**）→ 用用户 DN 二次
  bind 校验口令。全程失败统一返回「用户名或密码错误」，不泄露账号是否存在。
- **自动建档**：目录认证通过后建本地档（角色 `LDAP_DEFAULT_ROLE`，默认 user；
  `key_hash` 为随机不可用值，该账号拿不到 API Key，只能用目录口令登录）。
  `LDAP_AUTO_PROVISION=false` 则只允许已建档账号登录。
- **部门同步**：每次登录把目录部门属性同步到本地（属性为空则保留本地值），
  供部门专属知识库/领域包/连接器授权使用；不改本地角色。
- **安全边界**：本地已设密码的账号**只走本地通道**，同名 AD 口令无法登录本地
  admin（防提权）；平台已吊销的账号不会被目录登录复活；登录名大小写不敏感，
  `Alice`/`alice` 归一为同一账号、共用失败计数。
- **批量预建档**（可选，仅管理员）：`POST /api/admin/ldap/sync`，body
  `{"dry_run": true}` 先看差异报告，`{"dry_run": false}` 落库。只增不删，
  不复活已吊销账号；不在启动时自动同步。
- `GET /api/health` 的 `ldap_enabled` 反映当前是否生效；口令校验走简单绑定，
  生产**必须** `ldaps://` 或 StartTLS 前置，`LDAP_TLS_VALIDATE=false` 仅限
  自签证书测试环境。

### 步骤 9（生产推荐）：系统错误日志（v0.29.0）

服务启动即装配统一文件日志，无需额外组件：

```
LOG_FILE_ENABLED=true          # 关闭则只保留控制台 WARNING
LOG_DIR=./logs                 # 按日文件落盘位置
LOG_RETENTION_DAYS=7           # 保留天数（含当天），超窗文件自动删除
LOG_LEVEL=INFO                 # 写入文件的 root 级别
LOG_AUDIT_LEVEL=CRITICAL       # 达到该级别同步写 audit_log
```

- **按日切割**：写 `logs/pap-YYYYMMDD.log`（追加、跨日自动换文件）。
  后台运行（`Start-Process -WindowStyle Hidden`、systemd、nohup）时日志
  不再随控制台丢失，重启后历史错误仍在。
- **控制台噪声**：控制台 handler 固定 WARNING，INFO 只进文件；
  `httpx/httpcore/urllib3/asyncio` 等第三方 logger 压到 WARNING，
  避免每次 HTTP 请求淹没日志。
- **全局异常**：未处理异常由 `Exception` 处理器捕获，完整栈写日志
  （CRITICAL），HTTP 只返回 `{"error":"internal error","request_id":"..."}`，
  不泄露栈；请求 ID 取 `X-Request-Id` 或自动生成，同一 ID 同时出现在
  响应体与日志行，便于按 ID 追一次请求。
- **审计联动**：达到 `LOG_AUDIT_LEVEL` 的记录写 `audit_log`
  （`action="系统错误"`，`target` 为「方法 路径」，`detail` 保留消息与
  traceback 尾部 200 字），可在控制台审计页或 `/api/audit` 查到。
- **查询**：`GET /api/admin/logs?level=ERROR&since=<ms>&until=<ms>&q=<关键字>&page=1&size=50`
  （admin 专属，size 收敛 1–200，单条超 `LOG_MAX_ITEM_CHARS` 截断）。
  traceback 续行会并入上一条记录，`items[].message` 是完整多行文本。
- `logs/` 属运行时产物，已加入 `.gitignore`；不要提交日志文件
  （其中可能含业务数据）。

### 步骤 10（生产推荐）：上线前自检（v0.30.0）

上线前跑一遍只读自检，把「配了但没配对」的问题在开服前暴露出来：

```
python tools/preflight.py                # 全量（含 2s 超时的网络探测）
python tools/preflight.py --skip-network # 只查配置与本地状态
python tools/preflight.py --strict       # 警告也算不通过（退出码 1）
python tools/preflight.py --json         # 机器可读，供 CI/运维脚本消费
python tools/preflight.py --only auth.cookie_secure,secrets.pack_signing
```

退出码：`0` 通过；`1` 有失败项（`--strict` 时警告也算）；`2` 参数错误。

- **39 项检查，分 12 组**：模型（Mock 开关、`LLM_BASE_URL`、上下文窗口、`/v1/models` 可达）、
  认证（是否启用、有无 admin、引导管理员、`AUTH_COOKIE_SECURE`、SSO 头与白名单、
  部门头）、密钥（包签名、沙箱令牌、网关 master key、残留 `DEEPSEEK_API_KEY`、
  网关 fallback）、领域包（状态、签名信任、平台包）、沙箱（可达、鉴权、执行模式、
  依赖口径）、连接器（入站密钥、出站 URL）、目录（LDAPS、配置完整性、证书校验）、
  数据库（`STATE_BACKEND`、`CHECKPOINTER`、连通性）、日志（文件开关、目录可写、保留天数）、
  存储（`data/` 可写）、备份（最新备份校验）、容量（启用费用配额时当前模型已配置单价）。
- **只读**：不改 `.env`、不签包、不启停容器；网络探测单次超时 2s。
- **不泄露密钥**：详情里只出现「已配置 / 未配置」与去 userinfo 的 URL，不回显密钥值。
- **HTTP 入口**（便于控制台/巡检系统集成）：`POST /api/admin/preflight`，
  body `{"skip_network": false}`，admin 专属，结果结构与 CLI 相同，并写审计
  `action="生产自检"`。
- **失败项看 `hint`**：每条失败/警告都带修复提示（改哪个变量、跑哪条命令）。
  生产基线应做到 **0 失败**；警告项按部署拓扑逐条确认（如单机 SQLite 部署
  `db.state_backend` 会是警告，属预期）。

### 步骤 11（内网/离线交付）：离线制品、升级与回滚（v0.75+）

内网环境既不能访问 PyPI 也拉不到容器镜像，交付物必须自带依赖与镜像。
`tools/offline_bundle.py` 把「Python 依赖 wheel + 容器镜像 tar + 校验清单」
打成一个目录，在目标机器上一条命令完成安装。

**① 在联网的构建机生成制品**

```bash
python tools/lock_deps.py                       # 依赖有变更时先重生成 requirements.lock
python tools/pin_images.py --write              # 解析并回写 docker/*.yml 的镜像摘要
docker build -t poc-sandbox:latest sandbox/     # 先本地构建沙箱镜像
python tools/offline_bundle.py --out dist/offline-v0.75
python tools/offline_bundle.py --verify dist/offline-v0.75
```

产物结构：

| 路径 | 内容 |
|---|---|
| `wheelhouse/` | `requirements.lock` 的全部依赖（`--require-hashes`，离线可复现） |
| `images/` | `docker save` 出来的镜像 tar（文件名带 tag，含沙箱与各中间件） |
| `requirements.lock` | 锁文件副本，供目标机器核对版本 |
| `install.sh` | 目标机器执行的一键脚本（`--no-index` 安装 + `docker load`） |
| `MANIFEST.json` | 每个文件的 sha256 与字节数，以及镜像清单 |

只想打其中一半时用 `--skip-images` / `--skip-wheels`；`--images` 可重复指定
单个镜像（默认取 `docker/image-pins.json`）。

**② 在目标机器安装**

```bash
python tools/offline_bundle.py --verify /media/usb/offline-v0.75   # 先验完整性
sh /media/usb/offline-v0.75/install.sh
```

`install.sh` 只做两件事：`pip install --no-index --find-links wheelhouse` 与
`docker load -i images/*.tar`。校验不通过（缺文件、sha256 不符）时脚本直接退出，
不会带病安装。安装完按本文前述步骤启动服务，并跑一次
`python tools/preflight.py --skip-network` 确认 `supply.lock` 与 `images.pins` 均为 pass。

**③ 升级演练**

1. 旧版本目录保留不动（如 `/opt/pap-0.74`），新版本解到 `/opt/pap-0.75`。
2. 备份 `data/`（SQLite 模式）或数据库（PostgreSQL 模式），见「备份与恢复」。
3. 停止旧进程 → 用新版本 `install.sh` 装依赖与镜像 → 启动新进程。
4. `curl /api/health` 与 `/api/readiness` 均 200 后再切流量。

**④ 回滚演练**

镜像与依赖都是固定摘要/哈希，回滚就是把上一版的 `offline-v0.74` 目录再装一次：

```bash
sh /media/usb/offline-v0.74/install.sh
docker compose -f docker/docker-compose.langfuse.yml up -d   # 摘要已固定，会退回旧镜像
```

注意两点：数据库迁移若不可逆，回滚前先恢复备份；`data/state.db` 升级后
若新增了表结构，直接换回旧代码可能报列缺失，需同时恢复该文件。

**⑤ 镜像漏洞门禁**

```bash
docker pull aquasec/trivy:latest
python tools/image_scan.py --download-db --image poc-sandbox:latest
```

判定口径（spec `docs/specs/image-pinning-v0.75.md` D3）：

- **阻断**：`CRITICAL` / `HIGH` 且上游已有修复版本 —— 必须升级或修 Dockerfile。
- **告警**：`CRITICAL` / `HIGH` 但上游无修复版本 —— 记入报告，不阻断发布。
- **白名单**：`docs/sbom/image-scan-allowlist.json` 的条目必须写明 `reason` 与
  `expires`（ISO 日期），到期后自动转为阻断。

报告写入 `docs/sbom/image-scan-v0.75.json` 并随发布归档；退出码非 0 即门禁未通过。

**⑥ 演练记录（v0.75 实测，2026-12-16）**

用同一份 `docker/docker-compose.sandbox.yml` 的运行参数（只读根、tmpfs、
cap-drop ALL + NET_ADMIN/SETUID/SETGID、256m/0.5 CPU/64 进程、令牌鉴权），
依次启动三个镜像并各打一次 `/health` 与 `/run`：

| 阶段 | 镜像 | health | run_python_code |
|---|---|---|---|
| 升级前基线 | `poc-sandbox:v074`（HEAD 版 Dockerfile） | 200 | 200 `output=5` |
| 升级到 v0.75 | `poc-sandbox:latest`（摘要 `e505443e5950`） | 200 | 200 `output=5` |
| 回滚到 v0.74 | `poc-sandbox:v074` | 200 | 200 `output=5` |

升级后额外确认运行期无包管理器：`import pip` → `ModuleNotFoundError`，
`command -v pip` 为空（spec D5）。回滚无需重建，`docker load` 旧 tar 后
按同一 compose 启动即可。

## 四、日常使用：Skills、自定义工具、领域包与企业连接器

**控制台运维面板（v0.31.0）**：`/console` 在「包管理」之后新增四个管理员页签——
**连接器**（只读注册表：类型/启用/入站/工具/RBAC/描述，顶部显示 `CONNECTORS_ENABLED`
全局开关）、**沙箱**（执行模式与 `SANDBOX_AUTO_BUILD` 状态；「预演依赖」只生成
`sandbox/requirements.pack.txt`，「重建镜像」二次确认后调用
`POST /api/admin/sandbox/rebuild`，会重启 `poc-sandbox`）、**系统日志**（按级别/
关键字/起止时间过滤 + 50 条分页，traceback 保留换行）、**生产自检**（一键跑 39 项，
可勾选跳过网络探测，按组展示详情与修复提示）。四个页签均只调用既有端点，不改变
后端行为；连接器注册表仍以 `connectors/*.json` 为唯一写入点。

**控制台业务面板（v0.32.0）**：`/console` 再新增三个**通用页签**（不设管理员限制）——
**用量报表**（时间范围 + 调用次数 / token / 金额汇总卡 + 按用户表 + 按部门表 + 部门
CSV 导出；普通用户只返回本人数据，部门端点对普通用户 403，页面据此隐藏部门块与导出
按钮）、**包市场**（浏览内置索引的名称 / 版本 / 描述 / 大小 / SHA-256，按需下载 zip；
摘要不符的条目禁止下载）、**流程实例**（我的待办可直接同意 / 驳回 / 提交完成，仅本人
任务给按钮；实例列表带状态与进度，点开看节点时间线）。三个页签只调用既有端点，
`server/` 零改动。同时修正审批页签的可见性声明为 `admin,approver`——此前审批人
实际看不到该页签。

**控制台数据面板（v0.33.0）**：`/console` 再新增两个通用页签——
**会话记录**（列会话 ID / 属主 / 消息数 / 最后活跃 / 首条消息，点开回放完整消息与
知识库出处，可删除；数据范围由服务端 ACL 决定：普通用户与审批人只看本人，管理员
看全部，**管理员查看他人会话会写通知与审计 `admin_view_session`**；删除不可逆，
会一并清除消息、模型上下文与挂起审批）、**上传文件**（列文件名 / 大小 / 修改时间，
可删除；普通用户只看本域，审批人与管理员看全部域）。上传页签只做清单与删除：
**平台不提供上传件的 HTTP 下载**，需要处理文件时在对话里让模型读取，只有模型产出的
文件可在聊天页下载。两个页签只调用既有端点，`server/` 零改动。

**控制台交付面板（v0.34.0）**：`/console` 再新增两个通用页签，补上「只能靠对话里的
链接或 ID 找回」的缺口——**产出文件**（`GET /api/outputs`，模型 `save_output_file`
落盘的交付物清单，列文件名 / 大小 / 修改时间，可下载；普通用户只见本域，审批人与
管理员见全部域，相对名带 `<域>/` 前缀；**不提供删除**，产出文件是交付物不是临时文件）、
**流程草稿**（`GET /api/orchestration-drafts`，文档生成流程的中间产物，列草稿 ID /
定义名 / 属主 / 状态 / 创建时间；点开看 YAML 原文与「角色—工具」矩阵，属主可确认或
丢弃）。确认/丢弃按钮是否出现由服务端返回的 `can_confirm` / `can_discard` 决定，
前端不推断权限；**全局域草稿只展示「需在对话里走审批」**，控制台不提供旁路。
两个端点都是只读列表，字段走白名单（不透出 `target_path` 等内部字段）。

**控制台包生命周期（v0.36.0）**：包管理与包市场两页补上写操作，使领域包全生命周期
在控制台闭环——**包管理**每行新增「签名」「删除」：签名调用
`POST /api/admin/packs/{name}/sign`（需配置 `PACK_SIGNING_KEY`，未配置时返回开放模式
说明），删除调用 `POST /api/admin/packs/{name}/delete`（物理删除整个包目录，二次确认，
平台包按钮直接禁用）；**包市场**每行新增「安装」，调用
`POST /api/admin/pack-market/install`，走与对话内 `install_pack_from_market` 完全相同的
校验链路（sha256 / 解包防护 / 验签 / 版本比较 / 原子换名），成功后热加载、下一轮对话生效。
三个端点均由 `_admin_guard` 限定管理员——管理员身份本身即等价于「人工审批已通过」，
因此不再叠加一层图内审批。审批页新增「执行」列，展示 `resume_state`
（后台执行中 / 执行完成 / 执行失败），**「执行失败」的审批单可点「重试」**
（`POST /api/approvals/{aid}/retry`，人工触发、不自动重放、写审计）。

**Skills（制作知识/流程）**：聊天里说「创建一个技能：……」，模型生成 SKILL.md
落盘到 `skills/`；之后任务匹配技能描述时，模型自动 `load_skill` 拉取指令执行。
技能是「给模型看的说明书」，不占上下文（渐进式披露）。

**自定义工具（制作可执行能力）**：聊天里说「创建一个工具 xxx：……」，模型现场
编写 Python 代码 → 审批卡片（含代码预览）→ 批准落盘到 `custom_tools/` →
**免重启热加载**，下一轮对话即可调用。删除工具同样需要审批。

工具文件约定：文件名即工具名，文件内定义同名函数，docstring 即工具描述，
参数带类型注解、返回 `str`，不支持 `*args/**kwargs`。

**企业连接器（7.1，v0.26.0 起）**：`connectors/<name>.json` 一个文件一个
连接器，`enabled: true` 后下一轮对话自动热加载（注册表签名并入 Agent 热重载
检测，无需重启）。两类 transport：

- `type: "http"`——主进程直接调 `outbound.url`（stdlib urllib，超时 + 响应
  上限），`tools` 段声明的每个工具自动生成 LangChain 工具；支持
  `allowed_roles` / `allowed_departments`（执行侧双维校验，admin 放行）、
  `approval: true`（走人工审批门）。
- `type: "mcp"`——注册表只声明启动参数（`transport: stdio` 的
  `command/args/env`，或 `streamable_http` 的 `url/headers`），工具由独立
  MCP 进程提供；连接器级 RBAC 在主进程侧包装（子进程拿不到用户身份）。

双向交互：出站即上面的工具调用；入站是
`POST /api/connectors/inbound/<name>`，外部系统用 `inbound.secret_env`
指定的环境变量作为 HMAC-SHA256 共享密钥，签名内容为
`HMAC(secret, "<timestamp>\n<raw body>")`，通过 `X-PAP-Timestamp` /
`X-PAP-Signature` 传递，时间窗 `CONNECTOR_INBOUND_WINDOW`（默认 300s）。
端点免用户登录（外部系统无 PAP 账号），验签失败一律 401；请求体
`{"text": "...", "session_id": "可选", "user": "可选"}` 会作为一轮用户对话
送入 Agent，`inbound.reply: true` 时把回复以
`X-PAP-Connector-Event: reply` 回调到 `outbound.url`。遇到需要审批的工具
调用立即中止并返回 `{"status":"approval_pending","approval_id":...}`
（连接器不自动批准危险操作）。

示例：`connectors/im-notify.json`（HTTP 双向：发消息 + webhook 触发对话）、
`connectors/db-query.json`（MCP stdio：`tools/db_query_server.py` 暴露只读
`query_database`，仅单条 SELECT/WITH、`mode=ro`、行数上限 100），两者出厂
`enabled: false`，改 true 即可试用。`GET /api/connectors` 列出注册表
（脱敏，需登录）；`/api/health` 的 `connectors` 字段列出已启用连接器。

**领域包（可插拔领域能力，v0.8.0 起）**：`packs/<包名>/` 一个目录打包
工具+技能+提示词（pack.yaml 清单 + tools/ + skills/ + prompt.md）。
包市场（7.3）：管理员把已审计签名包发布到索引目录（`tools/pack_market_publish.py`，
强制模式下验签通过才入索引），普通员工可在对话中申请安装
（`install_pack_from_market`），审批通过后自动落盘生效。索引目录
`PACK_MARKET_INDEX_DIR`（默认 `./data/packs_market`，zip + sha256 旁车）
与 `packs/` 物理分离；可选远端索引 `PACK_MARKET_REMOTE_INDEX_URL`
（fail-closed 不回退，默认仅 https，条目 zip 地址强制与索引同源）。
仅当内网分发站只提供 HTTP 时，显式设置
`PACK_MARKET_ALLOW_INSECURE_HTTP=true` 兼容，启动日志会输出明文链路
WARNING；仍保留 sha256、包签名与人工审批校验。
包分两类：**平台包**（pack.yaml 标 `platform: true`，v0.12.0 起）承载跨领域
通用基础能力（如 `core-utils` 的时间/计算），始终启用、对话中不可禁用，
先于领域包加载；**领域包**承载业务专业能力，可对话式管理。
聊天里说「禁用/启用 xxx 包」→ 审批 → 免重启即时生效（运行时内存态，
重启后按 `ENABLED_PACKS` 白名单恢复，留空 = 全部加载；平台包不受此影响）。
示例包 `weather-ops` 就是原内置天气能力的整体搬迁——禁用它后天气工具与
weather-report 技能即从 Agent 消失（模型可能改用内核保留的 MCP 演示工具
`get_city_weather`，属预期）。部署新领域有两种方式：①把包目录拷进 `packs/`，
下一轮对话自动挂载；②（v0.9.0 起）直接对 Agent 说「**创建一个领域包 xxx，
带一个 xx 工具**」——模型现场编写 pack.yaml 与工具代码，审批后落盘即挂载；
说「删除 xxx 包」→ 审批后整包删除（不可恢复，模型会先二次确认）。
包声明的 `requires_env`（必须由部署方提供的变量，如密钥）缺失、
`requires_modules`（Python 模块依赖，v0.10.0 起）未安装、
或 `core_version` 与当前内核不匹配时，整包不加载并在
`/api/health` 的 `packs` 字段标注原因。私有化环境**不在运行时 pip install**：
`local` 模式请把依赖装进 Agent venv；`sandbox` 模式（v0.28.0 起）由管理员触发
`POST /api/admin/sandbox/rebuild` 或对话内 `rebuild_sandbox_image` 工具自动重建
含依赖的沙箱镜像（见「步骤 3」）。检查口径与执行环境一致：沙箱模式下按容器内
`/modules` 的真实结果判定，沙箱不可达时 fail-closed。
包可用 `env` 段声明环境变量默认值（v0.10.0 起）：`.env`/系统环境显式设置的值
优先，否则注入包声明的默认值；local 模式注入进程环境，sandbox 模式随
`/run_tool` 请求透传给隔离子进程（变量名白名单校验、单值限长 2000 字符、
每请求限 50 个）。包内配置项变更（pack.yaml 的 env/requires_* 段）建议重启
Agent 服务确保完全生效。
注意：包工具文件必须**完全自包含**（不得 import server 模块），
否则沙箱隔离执行时会失败。

**Token 计量（v0.11.0 起）**：每次模型调用自动按 用户/任务/会话 三维度
落账到 SQLite（`USAGE_DB`，默认 `data/usage.db`，零额外组件）。
查询：`curl "http://localhost:7100/api/usage?days=7"` 返回总量 +
按用户/会话/任务分组；前端每条回答下方展示本次消耗与会话累计，
头部 👤 徽标切换用户标识（URL `?user=xxx` 亦可）。
注意：vLLM 与 DeepSeek 均会返回 usage；若某提供方不返回，该次调用跳过不计。
usage.db 是运行数据（v0.17.19 起默认在 `data/` 目录），备份/迁移时随该目录一并处理即可。

**成本金额化（v0.17.20 起）**：配置 `MODEL_PRICES`（JSON，元/百万 tokens，
输入/输出分开，见 `.env.example` 样例）后，落账时按当时单价折算金额并固化
（价格调整只影响新记录，历史账可审计）；`/api/usage` 各视图新增金额字段
（prompt_cost / completion_cost / total_cost）。未配置单价的模型仅记 token
不报错；非法配置启动时 WARNING 提示并停用折算，不影响计量主链路。

**部门成本报表（v0.17.21 起）**：`GET /api/usage/departments` 按部门聚合用量
（调用次数/token/金额），`GET /api/usage/departments.csv?days=N` 导出 CSV
（UTF-8 带 BOM，Excel 直开不乱码）。部门取账号当前部门（调岗即时反映），
未设置部门计入「未分配」；管理视角——普通用户角色 403，approver/admin 可用。

**run 健康度（v0.17.22 起）**：计量明细含单次模型调用耗时（duration_ms）与
成败（status）；`/api/usage` 的 by_run 与单 run 视图输出 duration_ms（各次
模型调用耗时之和，不含工具执行与编排间隙）与 failed_calls（失败次数）。
失败的调用也落明细（token/金额为 0）供统计；老计量库启动时自动补列，
历史行按 0/'ok' 计入。run 端到端等待时长（含工具执行）见 PLAN 6.8。

**文档转领域包草稿（v0.48.0 起）**：对话上传制度文档后可生成可执行的包草稿，
控制台「包草稿」页支持查看、字段/结构编辑、整份规则定义编辑与第三人代批。
草稿存放在 `PACK_DRAFTS_DIR`（默认 `data/pack_drafts`），`pending` 草稿默认保留
`PACK_DRAFT_TTL_DAYS=30` 天；单次生成限制为 `PACK_DRAFT_MAX_MODELS=3`、
`PACK_DRAFT_MAX_DOC_CHARS=20000`、`PACK_DRAFT_MAX_TOTAL_BYTES=2097152`，
待确认草稿上限 `PACK_DRAFT_MAX_PENDING=10`。生成工具默认启用严格导入检查
（`SANDBOX_TOOL_IMPORT_STRICT=true`），公式统一由 `server/formula_eval.py`
受限求值；沙箱镜像通过 `SANDBOX_HELPER_DIR` 暴露共享辅助模块目录。

## 五、安全机制说明（评审要点）

| 机制 | 行为 |
|---|---|
| 人工审批流 | 危险工具（`delete_workspace_file` / `create_custom_tool` / `delete_custom_tool` / `create_pack` / `delete_pack` / `enable_pack` / `disable_pack`）执行前推送审批卡片；**挂起即返回**（v0.35.0），审批有效期 `APPROVAL_TTL`（默认 7 天），批准后由后台 worker 认领并 `Command(resume=...)` 续跑，与原 SSE 连接无关；**拒绝 / 超期 / 后台执行失败一律不执行（fail-closed），失败不自动重试** |
| 审批 API | `POST /api/approve` `{approval_id, approve}`；审批记录一次性，重放无效；批准仅落库并唤醒 worker，执行在后台协程完成 |
| 审批执行重试 | `POST /api/approvals/{aid}/retry`（admin/approver）；仅 `status='approved' AND resume_state='failed'` 可重试，清空 `resume_state` 后由 worker 重新认领；**人工触发、绝不自动重放**，写审计「审批执行重试」（重试可能重复副作用，界面二次确认） |
| 二次挂起留痕 | 后台续跑途中再遇审批门时不静默中断：落一条会话说明 + 生成新审批单 + 审计「审批续跑再次挂起」+ 属主通知 `approval_resumed_pending:<tool>:<new_aid>`；原审批单标 `resume_state='done'` |
| 审批与会话互斥 | 会话存在未完成审批（`pending` 或 `approved` 且 `resume_state` 未终态）时，`POST /api/chat` 与连接器入站均拒绝新消息——否则 LangGraph 会静默覆盖挂起的中断现场 |
| 审批现场持久化 | 跨重启可靠执行要求 `CHECKPOINTER=postgres`；`memory` 模式下进程重启会丢失中断现场，待执行记录会被 worker 判 `failed`（属已知限制，非静默降级） |
| 多节点恢复边界 | v0.63+ 使用实例心跳、调度领导者租约、运行租约与审批 resume 心跳。只接管已死亡/已停机且租约过期的 owner 记录；活节点的在途任务不被其他节点清理 |
| 工作区边界 | 文件类工具禁止访问 `TOOL_WORKSPACE` 以外的路径；v0.64 起 `uploads/`、`outputs/`、`kb/` 逻辑路径可映射到外部共享根，仍按身份域与原有 ACL 校验 |
| 自定义工具静态校验 | 落盘前 ast 校验：语法、同名函数、docstring、20KB 上限、禁止 *args/**kwargs |
| 自定义工具执行隔离 | 沙箱模式主进程零自定义代码执行（ast 提取签名 + `/run_tool` 隔离子进程）；强制 sandbox 模式不可达时 fail-closed |
| 沙箱 fail-closed | 无沙箱服务时 `run_python_code` 一律拒绝执行 |
| 持久化 | `CHECKPOINTER=postgres` 后会话/审批现场落库，重启不丢；连接失败 fail-fast 并给出指引（仅 Linux/macOS） |
| 观测降级 | Langfuse 不可达时自动停用，不阻塞主链路 |
| 连接器入站验签 | HMAC-SHA256 共享密钥 + 300s 时间窗 + 常量时间比较；未配密钥 503、验签失败 401、请求体上限 64KB；入站会话固定归属 `connector:<name>` 命名空间（`user` 字段只作后缀，无法冒认平台账号读写他人会话），只按注册表声明的 role/department 运行，审批中断立即终止（不自动批准） |
| 连接器出站边界 | 仅 http/https、超时与响应体上限、执行前角色/部门双维校验、可选审批门、调用写审计 |
| 目录认证边界 | 简单绑定校验口令（生产须 ldaps/StartTLS）；搜索必须恰好一条命中（防重名/注入）；本地已设密码账号只走本地通道（防同名 AD 口令提权）；已吊销不复活；空口令在联网前拒绝；失败与本地共用 5 次限流并按大小写归一 |

新增危险工具的方法：在工具函数内调用 `langgraph.types.interrupt()`
（参照 `delete_workspace_file` / `create_custom_tool` 实现），审批 UI/协议自动复用。
真实模式下该机制依赖 LangGraph checkpointer（已配置 MemorySaver，
生产换 PostgresSaver），interrupt 中断/恢复链路已通过 DeepSeek 云端真实模型联调验收（v0.3.1）。

## 六、端口速查

| 端口 | 服务 | 说明 |
|---|---|---|
| 7100 | Agent Web/API | 对外 |
| 4000 | LiteLLM 网关 | 仅 127.0.0.1 |
| 8000 | vLLM | 建议仅内网 |
| 3000 | Langfuse UI | 仅内网 |
| 9001 | 代码沙箱（/run + /run_tool） | 仅 127.0.0.1 |
| 5432 | PostgreSQL（checkpointer） | 仅 127.0.0.1 |
| 9090/9091 | MinIO（Langfuse 依赖） | 仅内网 |

## 七、故障排查

| 现象 | 排查 |
|---|---|
| 页面红灯「服务离线」 | Agent 服务未启动：重新打开预览卡片或手动 `python server/main.py` |
| 聊天报「模型调用失败」 | vLLM 未就绪：`curl http://<GPU机器>:8000/v1/models`；检查 `.env` 的 LLM_BASE_URL |
| 模型不调用工具 | vLLM 缺少 `--enable-auto-tool-choice --tool-call-parser hermes` |
| 工具列表少于 15 个 | 有旧进程残留占端口：`netstat -ano \| findstr 7100`，结束后重启（Windows 上 uvicorn 允许端口双绑，旧代码进程会抢答） |
| 审批通过后迟迟没有结果 | 看「记录 → 审批」的 `resume_state`：`resuming` = 后台正在执行；`failed` = 执行失败（不会自动重试，确认未生效可点「重试」，否则重新发起操作）；`done` = 已执行完，结果已写回原会话。仍未变化则查 `logs/` 里 `[approval-worker]` 前缀 |
| 批准后会话里出现「下一步又遇到需要审批」 | 属预期：一次批准的动作在后续步骤再撞审批门，系统挂起并生成新审批单（二次挂起留痕）。处理新单即继续 |
| 审批按钮提示「已失效」 | 超过 `APPROVAL_TTL`（默认 7 天）已过期，重新发起操作；`CHECKPOINTER=memory` 下服务重启也会清空待审批现场 |
| 发消息被拒「本会话有未完成的审批操作」 | 该会话还有挂起的审批，先在「记录 → 审批」里批准或驳回；这是防止新消息静默覆盖中断现场的互斥保护 |
| 启动报「PostgreSQL checkpointer 连接失败」 | postgres 未启动：`docker compose -f docker/docker-compose.postgres.yml up -d`；Windows 开发机不支持 postgres 模式，改回 `CHECKPOINTER=memory` |
| 天气查询失败 | 本机无外网：配 WEATHER_API_URL 指向内部代理；兜底源可用 WEATHER_ITBOY_ENABLED 开关 |
| 自定义工具没生效 | `/api/health` 看 `custom_tools_exec`；`sandbox-down` 表示强制沙箱但不可达（fail-closed）；工具文件损坏会跳过并打日志 |
| 领域包没挂载 | `/api/health` 看 `packs` 字段的状态与 error（缺 pack.yaml / requires_env 未满足 / 包名与目录不一致）；ENABLED_PACKS 白名单不含该包也会显示已禁用 |
| 连接器没生效 | `/api/health` 的 `connectors` 字段为空 → 检查 `connectors/*.json` 的 `enabled`、name 与文件名是否一致、type/transport 是否合法；损坏条目启动日志有 WARNING |
| 连接器入站 401/503 | 401 = 签名或时间戳不对（校验 `HMAC(secret, "<ts>\n<body>")` 与 `CONNECTOR_INBOUND_WINDOW`）；503 = `inbound.secret_env` 指向的环境变量未设置 |
| 目录账号登不上 | `/api/health` 看 `ldap_enabled` 是否为 true（URL/base_dn/自定义 filter 缺 `{username}` 都会判未启用）；日志 `[ldap]` 前缀给出失败阶段（bind / search / user-bind）；搜索命中 0 条或 >1 条都拒绝（重名需改 `LDAP_USER_FILTER` 精确到部门或工号） |
| 目录账号登上了但不是管理员/部门不对 | 自动建档只给 `LDAP_DEFAULT_ROLE`；本地已存在同名账号时**不改 role**，用控制台「用户与 Key 管理」页或 `POST /api/admin/users/{用户名}/role` 改角色、`manage_users.py setdept` 改部门（CLI 没有 `setrole` 子命令）；同名本地账号若设了密码则拒绝目录登录（属预期防提权行为） |
| 日志文件没有生成 | `LOG_FILE_ENABLED` 是否为 true；`LOG_DIR` 是否可写（不可写只告警不阻断，控制台仍有 WARNING）；确认 `logs/pap-YYYYMMDD.log` 日期是今天 |
| `/api/admin/logs` 查不到刚发生的错误 | 需 admin 身份（401/403 分别代表未登录/非管理员）；文件按天切，跨零点查昨天要带 `since/until`；单文件只解析末 `LOG_MAX_QUERY_LINES` 行（默认 20000） |
| Langfuse 徽章红色 | 观测栈未启动或 LANGFUSE_HOST 不对；不影响聊天 |

## 八、目录结构

```
agent-poc/
├── server/            # Agent 服务
│   ├── main.py            # FastAPI 入口：/api/chat (SSE)、/api/approve、/api/health
│   ├── agent.py           # LangGraph Agent 构建、内置工具、MCP 加载、热重载、流式输出
│   ├── connectors.py      # 企业连接器注册表（出站工具/入站验签/触发对话，7.1）
│   ├── ldap_auth.py       # AD/LDAP 直连认证（协议与身份解析，7.2）
│   ├── multi_agent.py     # 多 Agent 编排（orchestrator-worker 子图，orchestrate_subtasks 触发）
│   ├── packs.py           # 领域包注册中心（扫描/pack.yaml 校验/挂载/启停，v0.8.0）
│   ├── usage.py           # Token 计量（回调采集 + SQLite 聚合，v0.11.0）
│   ├── custom_tools.py    # 自定义工具注册中心（签名提取/本地加载/专属工具执行；24.5 起 import 校验、范围守卫、沙箱代理拆至 tool_import_guard.py / tool_scope_guard.py / tool_sandbox.py）
│   ├── skills.py          # Skills 注册中心（渐进式披露，多源合并）
│   ├── weather.py         # 天气多数据源降级链（MCP 示例服务器共用）
│   ├── approval.py        # 审批记录：状态机 + resume 认领/收尾（v0.35.0）
│   ├── approval_worker.py # 审批后台执行器：认领 approved 记录并 resume 中断现场（v0.35.0）
│   ├── memories.py        # 用户记忆存储与智能管理（相似检测/合并/过期清理，v0.20.0）
│   ├── notifications.py   # 管理操作会话通知（v0.22.0）
│   ├── telemetry.py       # Langfuse 观测（降级安全）
│   ├── errorlog.py        # 系统错误日志：按日文件 + 全局异常 + 审计联动（6.9）
│   └── config.py          # 全部配置走环境变量
├── logs/                # 运行时日志（pap-YYYYMMDD.log，不入库）
├── custom_tools/      # 对话式创建的自定义工具（.py 即工具，免重启；含示例 dice_roll）
├── packs/             # 包目录（v0.8.0）：可插拔能力
│   ├── core-utils/        # 平台包（v0.12.0，platform: true 不可禁用）：时间/计算
│   └── weather-ops/       # 领域包示例（pack.yaml + tools/ + skills/ + prompt.md）
├── skills/            # Skills 技能目录（<名称>/SKILL.md，含示例 daily-brief）
├── tools/             # MCP Server 示例（stdio）：天气 local_tools_server.py、只读库查询 db_query_server.py
├── connectors/        # 企业连接器注册表（7.1）：im-notify.json / db-query.json 示例
├── sandbox/           # 代码沙箱（Dockerfile + FastAPI 执行器：/run + /run_tool）
├── web/index.html     # 聊天前端（零 CDN，断网可用）
├── docker/           # docker compose 编排（vLLM / 沙箱 / 观测栈 / 网关 / PostgreSQL）
├── gateway/          # LiteLLM 网关配置（路由/限流/fallback，纯 ASCII）
├── .env.example       # 全部配置项（复制为 .env）
└── requirements.txt
```
