# 生产部署清单 — 私有化企业智能助手（v0.30.0）

面向 GPU + 容器的正式上机清单。基础部署细节见 [DEPLOYMENT.md](DEPLOYMENT.md)，
本清单聚焦**生产化差异项**与**逐项验收**。逐项打勾，全部通过即上线。

> 上线前的机械检查交给 `python tools/preflight.py`（第五节，34 项只读检查）；
> 本清单负责它查不出来的东西：拓扑选择、密钥替换、以及需要人工实测的业务用例。

## 〇、前提确认

- [ ] GPU 机器：显存满足 27B 模型（FP16 需 54GB+，如 A100/H100 80G 单卡或 2×24G 双卡；
      不足则用 AWQ/FP8 量化版），已装 NVIDIA 驱动 + nvidia-container-toolkit
- [ ] 容器运行时可用（本机为 Kiri，命令与 docker 一致：`kiri doctor` 自检；
      标准 Docker 环境同样适用）
- [ ] 模型权重已下载到机器本地（如 `./models/Qwen3-27B`，私有化不走在线拉取）
- [ ] Python 3.11+（建 venv 用）；内网 pip 源可用
- [ ] 已拿到当前版本发布包并解压（当前基线 **v0.30.0**）

## 一、密钥生成（生产必做，逐项替换 POC 默认值）

```bash
python -c "import secrets; print(secrets.token_hex(32))"   # 生成 4 个不同的密钥
```

- [ ] `PACK_SIGNING_KEY`（包签名密钥，强制信任模式的根；未配置则签名校验不生效）
- [ ] 网关 master key（替换 `sk-poc-gateway`）：改 `gateway/litellm_config.yaml` 的
      `master_key` + `.env` 的 `LLM_API_KEY`（两处一致）
- [ ] PostgreSQL 密码（替换 `postgres`）：改 `docker/docker-compose.postgres.yml` 的
      `POSTGRES_PASSWORD` + `.env` 的 `DATABASE_URL`（两处一致）
- [ ] `SANDBOX_TOKEN`（沙箱调用令牌，v0.17.4 起 fail-closed）：`.env` 与
      `docker/docker-compose.sandbox.yml` 读取同一个值（compose 用 `${{SANDBOX_TOKEN}}`
      自动从 `.env` 注入）；未配置时沙箱 `/run`、`/run_tool` 一律拒绝（503）
- [ ] 连接器入站密钥（启用连接器入站时）：每个连接器 `inbound.secret_env` 指向的
      环境变量写入随机长串（如 `PAP_CONNECTOR_IM_SECRET`），与对端系统一致；
      未配置时该连接器入站返回 503

## 一·五、身份与接入（v0.14.0 认证 / v0.27.0 目录直连）

- [ ] `.env` 设置 `AUTH_ENABLED=true`、`AUTH_BOOTSTRAP_ADMIN=<管理员用户名>`
- [ ] 启动 Agent 后从日志抄下引导 admin 的一次性 Key（`pak-` 前缀，只打印一次）
- [ ] 为每个用户签发 Key：`python tools/manage_users.py add <用户名> --role user`
      （有权批准危险操作的人用 `--role approver`；离职/轮换用 `revoke`；
      定期轮换用 `rotate <用户名> --days N`，限期 Key 用 `add --days N`）
- [ ] 浏览器端使用者建议改走账号密码登录：`python tools/manage_users.py passwd <用户名>`
      设置密码后，前端登录框输入账号密码即可（签发 12 小时 `pat-` 令牌，
      `AUTH_TOKEN_TTL_HOURS` 可调）；Key 留给脚本/服务调用。
      会话策略：固定 TTL 到期强制重新登录（不滑动续签）；同一账号允许多端并发登录；
      登出只注销当前端；改密/重置密码/吊销用户会立即吊销该账号全部令牌（全端登出）
- [ ] **HTTPS 前置（浏览器密码登录的生产前置条件）**：生产必须把 Agent 置于
      HTTPS 之后（反向代理如 nginx/Caddy 终止 TLS，Agent 本身可继续监听 HTTP——
      Cookie 的 Secure 是浏览器侧语义，与 Agent 监听协议无关），并在 `.env`
      设置 `AUTH_COOKIE_SECURE=true`。未配置时认证模式启动会打 WARNING 提醒
      （不阻断，仅本地 HTTP 开发可忽略）。反向代理需正确透传外部主机名/端口，
      且仍须剥离客户端自报的 SSO 同名身份头
- [ ] （可选，接企业 SSO）Agent 置于受信反向代理之后，`.env` 配置
      `AUTH_IDENTITY_HEADER=X-Forwarded-User`（或网关实际注入的身份头），并配置
      `AUTH_PROXY_ALLOWED_IPS=<代理IP/CIDR，逗号分隔>`（v0.17.4 起身份头只信任白名单
      来源，未配白名单身份头不生效——fail-closed）；本地仍需用 `manage_users.py add`
      建同名用户以分配角色（认证在外、授权在内）
- [ ] （可选，接 AD/LDAP 直连，v0.27.0）`.env` 配 `LDAP_ENABLED=true`、`LDAP_SERVER_URL`
      （生产**必须** `ldaps://`，或 StartTLS 前置）、`LDAP_BASE_DN`、`LDAP_BIND_DN`、
      `LDAP_BIND_PASSWORD`、`LDAP_USERNAME_ATTR`（AD 默认 `sAMAccountName`）、
      `LDAP_DEPARTMENT_ATTR`；`LDAP_TLS_VALIDATE=false` 仅限自签证书测试环境。
      验收：目录账号首次登录自动建档（`LDAP_AUTO_PROVISION=true` 时），
      `POST /api/admin/ldap/sync {"dry_run": true}` 能看到差异报告
      **注意**：本地已设密码的账号只走本地通道（防同名 AD 口令登录本地 admin）；
      吊销的账号不会因目录登录而复活

## 二、移除开发期残留

- [ ] `gateway/litellm_config.yaml` 中**删除 deepseek-chat fallback 整段**及
      `router_settings.fallbacks`（生产只用内网 vLLM；或换成第二个自建模型做 fallback）
- [ ] `.env` 中不配置 `DEEPSEEK_API_KEY`
- [ ] 确认 `.env` 的 `MOCK_LLM=false`
- [ ] 确认 `connectors/*.json` 里只启用了真正要用的连接器（出厂两个示例均
      `enabled: false`）；不用的示例保持关闭，或直接删文件
- [ ] 确认 `SANDBOX_AUTO_BUILD=false`（构建属部署动作；需要时手动触发）

## 三、启动（按序）

- [ ] **vLLM**：`docker compose -f docker/docker-compose.yml up -d vllm`
  验收：`curl http://127.0.0.1:8000/v1/models` 返回 `qwen-27b`
- [ ] **PostgreSQL**：`docker compose -f docker/docker-compose.postgres.yml up -d`
  验收：`docker compose -f docker/docker-compose.postgres.yml ps` 显示 healthy
- [ ] **沙箱**：`.env` 已配 `SANDBOX_TOKEN` 后
  `docker compose -f docker/docker-compose.sandbox.yml up -d`
  验收：`curl http://127.0.0.1:9001/health` 返回 200；不带令牌调 `/run` 返回 401
- [ ] **沙箱依赖（v0.28.0 起自动构建）**：确认领域包的 `requires_modules` 都已进镜像——
  `curl http://127.0.0.1:9001/modules?names=<逗号分隔模块名>` 全为 `true`。
  有缺失时：admin 调 `POST /api/admin/sandbox/rebuild {"dry_run": true}` 看清单 →
  `{"dry_run": false, "recreate": true}` 重建镜像（`SANDBOX_PIP_INDEX_URL` 指内网源）；
  构建期 pip 走网络，**运行时**沙箱仍封锁出网（iptables 在 entrypoint 里）
- [ ] **网关**：`docker compose -f docker/docker-compose.gateway.yml up -d`
  验收：`curl http://127.0.0.1:4000/health/liveliness` 返回 200
- [ ] **网关主模型地址**（v0.17.32 SEC-5）：`.env` 按拓扑配
  `VLLM_API_BASE=http://<GPU机器>:8000/v1`（同机容器用 compose 默认的
  `host.docker.internal:8000/v1`）——删除 deepseek fallback 后主链路不再有
  云端兜底，`127.0.0.1` 硬编码会让网关打不到 vLLM 直接不可用
  验收：`docker exec poc-llm-gateway env | grep VLLM_API_BASE` 显示正确地址
- [ ] **包签名**：`.env` 写入 `PACK_SIGNING_KEY` 后执行
  `python tools/sign_pack.py --all`（5 个包全部重签；换密钥后必须重签）
- [ ] **Agent**：建 venv 装依赖后 `python server/main.py --host 0.0.0.0 --port 7100`
  验收：启动日志含 `checkpointer: PostgresSaver`、`已连接模型 qwen-27b`、
      `已挂载` 的包数与预期一致、无 fail-closed 告警；
      `logs/pap-YYYYMMDD.log` 已生成
- [ ] **上线前自检**：`python tools/preflight.py` 0 失败（见第五节）

## 四、.env 生产基线（对照检查）

```ini
MOCK_LLM=false
LLM_BASE_URL=http://127.0.0.1:4000/v1
LLM_API_KEY=<网关 master key>
MODEL_NAME=qwen-27b

CHECKPOINTER=postgres
DATABASE_URL=postgresql://postgres:<密码>@127.0.0.1:5432/agent_poc
STATE_BACKEND=postgres           # 业务状态共享 PostgreSQL（默认 sqlite 仅同机）
USAGE_BACKEND=postgres           # 可与 STATE_DATABASE_URL/USAGE_DATABASE_URL 分别指定

SANDBOX_URL=http://127.0.0.1:9001
SANDBOX_TOKEN=<沙箱令牌>         # v0.17.4 起必填，未配置沙箱拒绝执行
CUSTOM_TOOLS_EXEC=sandbox        # 强制沙箱执行自定义代码（不可达则 fail-closed）
SANDBOX_AUTO_BUILD=false
SANDBOX_PIP_INDEX_URL=<内网 pip 源>

PACK_SIGNING_KEY=<包签名密钥>    # 强制信任模式
ENABLED_PACKS=                   # 留空=全部；生产可显式白名单

AUTH_ENABLED=true
AUTH_COOKIE_SECURE=true          # HTTPS 前置后置 true

CONNECTORS_ENABLED=true
# PAP_CONNECTOR_IM_SECRET=<连接器入站密钥>

LOG_FILE_ENABLED=true
LOG_DIR=./logs
LOG_RETENTION_DAYS=7
LOG_AUDIT_LEVEL=CRITICAL
```

> `postgres` 模式仅支持 Linux/macOS 部署（psycopg 异步与 Windows Proactor 不兼容）；
> Windows 单机部署用 `CHECKPOINTER=memory` + `STATE_BACKEND=sqlite`，
> 此时自检的 `db.checkpointer`、`db.state_backend` 会给出对应提示。

## 五、上线前自检（v0.30.0，必须全绿）

```bash
python tools/preflight.py                 # 全量，含 2s 超时的网络探测
python tools/preflight.py --skip-network  # 隔离环境/离线巡检
python tools/preflight.py --strict        # 警告也退出 1（更严的上线门禁）
python tools/preflight.py --json          # 机器可读，供 CI 消费
```

退出码 `0` 通过、`1` 有失败（`--strict` 时警告也算）、`2` 参数错误。
自检只读：不改 `.env`、不签包、不启停容器，不回显任何密钥值。

| 组 | 检查项 | 说明 |
|---|---|---|
| 模型 | `llm.mock` `llm.base_url` `llm.context_window` `llm.reachable` | Mock 必须关闭；地址须为真实网关/vLLM；`/v1/models` 可达；上下文窗口与模型匹配 |
| 认证 | `auth.enabled` `auth.admin_exists` `auth.bootstrap_admin` `auth.cookie_secure` `auth.sso_whitelist` `auth.dept_header` | 认证开启、至少一个 admin、引导管理员已下线、Cookie Secure、SSO 头必须有 IP 白名单、部门头依赖身份头 |
| 密钥 | `secrets.pack_signing` `secrets.sandbox_token` `secrets.gateway_master_key` `residual.deepseek_key` `residual.gateway_fallback` | 三个密钥已配且非 POC 默认；无残留 `DEEPSEEK_API_KEY`；网关无云端 fallback |
| 领域包 | `packs.status` `packs.trust` `packs.platform` | 无 `unavailable`/`error` 包；启用包均 `signed`；平台包齐全 |
| 沙箱 | `sandbox.reachable` `sandbox.auth` `sandbox.exec_mode` `sandbox.local_exec` `sandbox.local_packs` `sandbox.kb_deps` `sandbox.deps` | `/health` 可达；未带令牌调 `/run` 被拒；真实模式禁止 local/auto 与本地包例外；沙箱内含 `numpy/fastembed`；包依赖在沙箱内齐全 |
| 连接器 | `connectors.inbound_secret` `connectors.outbound_url` | 启用入站的连接器都配了密钥；出站 URL 为 http/https |
| 目录 | `ldap.tls` `ldap.config` `ldap.tls_validate` | LDAP 必须是 ldaps；配置完整；生产不建议关证书校验 |
| 数据库 | `db.state_backend` `db.checkpointer` `db.reachable` | 多节点必须 postgres；checkpointer 与部署形态匹配；能连上 |
| 日志 | `logs.file_enabled` `logs.dir_writable` `logs.retention` | 文件日志开启、目录可写、保留天数合理 |
| 存储 | `paths.data` | `data/` 可写（会话/审批/审计/用量） |

控制台/巡检系统也可走 HTTP：`POST /api/admin/preflight`，body `{"skip_network": false}`，
admin 专属，结果结构同 CLI，并写审计 `action="生产自检"`。

**门禁口径**：0 失败才上线；警告项逐条确认（如单机 SQLite 部署
`db.state_backend` 为警告属预期，须在变更单里写明）。

## 六、验收用例（逐项实测）

| # | 用例 | 操作 | 预期 |
|---|---|---|---|
| 1 | 真实模型对话 | 页面问「现在几点」 | 模型调用 `get_current_time`（平台包工具）并作答 |
| 2 | 工具调用链 | 问「成都天气怎么样」 | 调用 `get_current_weather`，返回真实数据 |
| 3 | 审批流 | 说「删除文件 test.txt」 | 弹审批卡片；拒绝/超时不执行，批准才执行 |
| 4 | 审批审计 | 打开「☰ 记录 → 审批记录」 | 上一条审批状态可见（approved/rejected/expired） |
| 5 | 会话持久化 | 对话后重启 Agent 服务，刷新页面 | 历史消息恢复（分割线标注），模型上下文接续 |
| 6 | 沙箱强制 | 让 Agent「运行 python 代码」 | 经沙箱执行；停掉沙箱容器后再试 → 明确拒绝（fail-closed） |
| 7 | 沙箱依赖自动构建（v0.28.0） | 造一个 `requires_modules: [requests]` 的临时包 | 先 `unavailable`（文案指向重建）→ `POST /api/admin/sandbox/rebuild` 重建 → `GET /modules?names=requests` 为 `true` → 包变 `ok` 且工具在沙箱内成功 import |
| 8 | 包签名强制 | 改动 `packs/weather-ops/tools/get_current_weather.py` 任意一字节 | `/api/health` 中 weather-ops 变 `unavailable`（签名校验失败），恢复需审计后 `tools/sign_pack.py weather-ops` 重签 |
| 9 | 未签名拦截 | 手工放一个未签名包进 `packs/` | 整包 `unavailable`，不加载 |
| 10 | 计量与金额 | 多轮对话后 `GET /api/usage`（已配置 `MODEL_PRICES`） | 按用户/会话/任务/部门四维度有记录且合计一致，各视图含金额字段；approver 可拉部门 CSV |
| 11 | 网关 fallback（如保留） | 停 vLLM 容器后对话 | 自动切备用模型；Agent 无感 |
| 12 | 观测（可选） | 启动 `docker/docker-compose.langfuse.yml` 并配置密钥后对话 | Langfuse 控制台可见完整 trace |
| 13 | 知识库问答 | 用口语化问法问一个 `kb/` 示例制度文档里的问题 | 答案标注「文档名·章节」出处；换无相关内容的提问时明确说明检索不到、不编造 |
| 14 | 记忆（v0.20.0） | 说「记住：我的报销上限是 5000 元」，然后新开会话问「我的报销上限是多少」 | 新会话自动召回；控制台「记忆管理」可查/改/删；重复记忆被判重合并 |
| 15 | 连接器出站（v0.26.0） | 启用 `connectors/im-notify.json`，说「用 im_send_message 发通知」 | 对端收到 JSON；`audit` 有「连接器调用 im_send_message」；RBAC 越权被拒 |
| 16 | 连接器入站（v0.26.0） | 用 `inbound.secret_env` 的密钥算 `HMAC(secret, "<ts>\n<body>")`，POST `/api/connectors/inbound/im-notify` | 200 + `{"status":"ok",...}`；`inbound.reply=true` 时对端收到 `X-PAP-Connector-Event: reply`；签名错误 401、未配密钥 503 |
| 17 | AD/LDAP 登录（v0.27.0） | 用目录账号在登录框输入账号密码 | 首次自动建档并签发 `pat-`；二次登录同步部门；本地已设密码的同名账号不走目录 |
| 18 | 包市场（v0.23.0/v0.25.0） | `python tools/pack_market_publish.py` 发一个包 → 对话中安装 | 安装走审批；签名不匹配/版本非法被拒；安装后可启用 |
| 19 | 系统错误日志（v0.29.0） | 触发一次未处理异常，然后 `GET /api/admin/logs?level=ERROR&size=5` | 返回该 `CRITICAL` 记录（含 traceback）；`audit.query(action="系统错误")` 命中；重启后日志文件追加不清空 |
| 20 | 上线前自检（v0.30.0） | `python tools/preflight.py` | 0 失败；每项失败/警告都带可执行的修复提示 |
| 21 | 沙箱知识库（v0.66） | `docker compose -f docker/docker-compose.sandbox.yml up -d --build` 后问一个 KB 问题 | 三个 KB 工具均在沙箱执行并返回结果；`GET :9001/modules?names=numpy,fastembed` 均为 true |
| 22 | 沙箱出网封锁（v0.66） | 在沙箱 `/run` 中请求 `http://example.com` 与 `https://www.baidu.com` | 两者均被阻断；HTTP/HTTPS 直连无例外 |

## 七、上线后运维要点

- **备份**：使用 `python tools/pg_backup.py --verify` 生成 PostgreSQL 逻辑备份集
  （manifest + SHA-256；默认保留 14 天、至少 3 份已校验）。备份目录默认在
  `%LOCALAPPDATA%\PAP\backups`（Linux 为 `~/.local/state/pap/backups`），
  不放在 `TOOL_WORKSPACE` 内；备份集必须复制到异机/NAS。SQLite 部署仍需备份
  `data/`、知识库索引（`kb/`）与 `logs/`。恢复与演练见 `docs/BACKUP_RESTORE.md`。
- **密钥轮换**：更换 `PACK_SIGNING_KEY` 后必须 `tools/sign_pack.py --all` 重签全部包；
  轮换网关 master key 需同步 `.env` 的 `LLM_API_KEY` 并重启 Agent。
  九类密钥的完整步骤、影响面、验证与回滚见 `docs/KEY_ROTATION.md`
- **现场排障**：先跑 `python tools/preflight.py`，再按
  `docs/FDE_TROUBLESHOOTING.md` 的分诊表定位；沙箱问题见
  `docs/SANDBOX_OPS.md`，控制台操作见 `docs/CONSOLE_GUIDE.md`
- **新增包流程**：代码审计 → 放入 `packs/` → `tools/sign_pack.py <包名>` →
  若声明了 `requires_modules` 则 `POST /api/admin/sandbox/rebuild` →
  对话中启用（挂审批）
- **连接器变更**：改 `connectors/*.json` 的 `enabled` 后下一轮对话自动热加载，
  无需重启；入站密钥变更需重启 Agent
- **多节点扩展**（用户量增长时）：设置 `STATE_BACKEND=postgres`、
  `USAGE_BACKEND=postgres` 并配置对应 URL；SQLite 的 WAL+busy_timeout 只支持
  同机多进程，PostgreSQL 才能跨机共享状态。切换前用
  `tools/migrate_db.py --state-source data/state.db --usage-source data/usage.db
  --target-url <PG_URL> --yes` 做一次性迁移；部署环境应在启动前运行
  `RUN_PG_TESTS=1` 门控测试（已在 PostgreSQL 16 完成双进程会话/审批互通验收），
  通过后前置负载均衡水平扩展
- **每次变更后重跑自检**：`python tools/preflight.py --strict`；使用 PostgreSQL
  时，升级前必须有 `BACKUP_MAX_AGE_HOURS` 内且 `verification.status=passed` 的备份，
  否则 `backup.latest_verified` 检查失败。
- **故障排查**：见 DEPLOYMENT.md 第七节；错误日志 `GET /api/admin/logs`

## 八、回滚

保留上一版本发布包（当前基线 **v0.30.0**，上一版本 v0.29.0）。
回滚 = 停服务 → 解压旧包 → 恢复旧 `.env` → `docker compose` 各组件无需变更
（postgres/langfuse/sandbox 均兼容）。

- 回滚前先执行 `python tools/pg_backup.py --verify` 并复制备份集到异机；新版本若新增表/列，
  只允许加法变更时可直接回退旧代码；破坏性变更按 `docs/BACKUP_RESTORE.md`
  恢复到新库并切换连接串，不覆盖原库。
- 回滚后重跑 `python tools/preflight.py` 确认基线一致。
