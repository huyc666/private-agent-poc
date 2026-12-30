# FDE 现场排障手册

适用版本：v0.77+。写给驻场 FDE：拿到一个「不好用」的现场，怎么在十分钟内
定位到是哪一层，并把结论交回研发或客户 IT。

部署期问题先看 `docs/DEPLOYMENT.md` 第七章（现象表）；本手册补充
**上线后**的判定树、错误码语义与证据收集口径。密钥问题见
`docs/KEY_ROTATION.md`，沙箱问题见 `docs/SANDBOX_OPS.md`。

## 0. 三分钟分诊

任何现场问题先跑这四条，把范围从「全部」缩到「一层」：

```powershell
# 1) 进程活着吗（免认证，只回 alive）
curl -s http://127.0.0.1:7100/api/liveness

# 2) 依赖齐吗（免认证，8 项）
curl -s http://127.0.0.1:7100/api/readiness

# 3) 配置对不对（只读，43 项）
.venv\Scripts\python.exe tools\preflight.py

# 4) 日志里有什么
Get-Content logs\pap-$(Get-Date -Format yyyyMMdd).log -Tail 50
```

判读规则：

| 结果 | 说明 | 下一步 |
|---|---|---|
| liveness 不通 | 进程没起或端口不对 | 查 `kiri ps`、`netstat -ano \| findstr 7100` |
| liveness 通、readiness 503 | 进程活着但依赖不齐 | 看 readiness 返回体里哪项不是 `ok`，转第 2 节 |
| readiness 全 ok、业务报错 | 依赖没问题，是业务/配置/容量层 | 按第 3 节错误码定位 |
| preflight 有 fail | 配置不合规 | 按第 4 节按检查名逐项处理 |

readiness 的返回体只给 `ok` / `unavailable` / `disabled`，不给连接串、
路径、模型名——这是刻意的，别指望从里面读出细节。细节去日志和 preflight。

## 1. 先确认你面对的是哪一类问题

| 用户描述 | 大概率层 | 直接跳 |
|---|---|---|
| 「页面打不开 / 一直转圈」 | 进程 / 反代 | 第 2.1 节 |
| 「能登录但发消息报错」 | 模型 / 容量 / 会话锁 | 第 3 节 |
| 「工具不执行 / 说没有这个工具」 | 沙箱 / 包 | 第 2.2、2.3 节 |
| 「审批点了没反应」 | 审批 worker | 第 2.4 节 |
| 「数据不对 / 查不到知识库」 | 知识库 / 部门权限 | 第 2.5 节 |
| 「登录失败 / 权限不对」 | 认证 / LDAP | 第 2.6 节 |
| 「报表金额不对」 | 单价配置 | 第 2.7 节 |

## 2. 按 readiness 检查项定位

`/api/readiness` 的 8 项固定顺序：
`state_db`、`usage_db`、`checkpointer`、`file_assets`、`model`、`sandbox`、
`scheduler`、`approval_worker`。

### 2.1 页面打不开 / 服务离线

```powershell
curl -s -o NUL -w "%{http_code}`n" http://127.0.0.1:7100/api/liveness
netstat -ano | findstr 7100
```

- 无监听：进程没起。看 `logs/` 最近文件尾部有没有启动异常；常见是
  `.env` 语法错误或端口被旧进程占用
- 有监听但 5xx：看 `state_db` / `usage_db` 是否 `unavailable`
- 通过反代访问才失败：反代没转发 `/api/liveness` 与 `/api/readiness`
  （这两个必须免认证直达），或 `AUTH_COOKIE_SECURE=true` 但反代是 HTTP

页面右上角红灯 = `/api/health` 的 `status` 是 `degraded`，不等于服务挂了。

### 2.2 工具不执行

```powershell
curl -s http://127.0.0.1:7100/api/health | ConvertFrom-Json |
  Select-Object custom_tools_exec, tools, packs
```

| `custom_tools_exec` | 含义 | 处置 |
|---|---|---|
| `sandbox` | 正常 | 工具问题往包/依赖查 |
| `sandbox-down` | 沙箱不可达，自定义工具已全部清空 | 转 `docs/SANDBOX_OPS.md` 第 8 节 |
| `local` | 主进程执行（仅开发） | 生产必须改回 `sandbox` |

工具**列表为空**但 `custom_tools_exec=sandbox`：包没加载。看 `/api/health`
的 `packs` 字段是否包含该包，再转 2.3。

工具**能列出但调用报错**：看是不是「模块缺失」（沙箱镜像没装依赖）——
`docs/SANDBOX_OPS.md` 第 6 节。

### 2.3 领域包没生效

```powershell
curl -s http://127.0.0.1:7100/api/health | ConvertFrom-Json | Select-Object packs
curl -s http://127.0.0.1:7100/api/admin/packs -H "Authorization: Bearer <admin-key>"
```

三种常见原因，按顺序排除：

1. **被停用**：停用名单持久化，重启不丢。控制台「包管理」页看「启用」列
2. **加载失败**：`/api/admin/packs` 的 `error` 字段有原因（YAML 语法、
   缺 `pack.yaml`、工具名非法、提示词缺失）
3. **签名不通过**：配置了 `PACK_SIGNING_KEY` 后，未签名或签名过期的包
   会被拒绝。`packs.trust` 检查会 fail。处置见 `docs/KEY_ROTATION.md` 第 3 节

包改动后不需要重启 Agent（热加载），但**新增依赖需要重建沙箱镜像**。

### 2.4 审批没反应

readiness 的 `approval_worker` 不是 `ok` 就说明后台 worker 没跑起来。

```powershell
curl -s http://127.0.0.1:7100/api/approvals -H "Authorization: Bearer <approver-key>"
```

看审批单的 `resume_state`：

| 值 | 含义 | 处置 |
|---|---|---|
| `pending` | 还没被 worker 捡起 | 等 30 秒；仍不动看 worker 日志 |
| `resuming` | 正在恢复执行 | 正常，别重复点 |
| `failed` | 恢复失败 | 控制台「审批」页可重试；**重试可能重复副作用** |
| `done` | 已完成 | 结果已写回原会话 |

日志关键字：`[approval-worker]`。常见原因：模型超时、沙箱不可达、
数据库连接失败。

「本会话有未完成的审批操作」不是 bug——同一会话同时只允许一个挂起审批。

### 2.5 知识库查不到

```powershell
.venv\Scripts\python.exe tools\preflight.py --only sandbox.kb_deps,packs.platform
```

- `sandbox.kb_deps` fail「没有启用的知识库包」：至少启用一个带知识库的包
- `packs.platform` warn：平台包缺失，通用问答能力受限
- 能查到但**内容不对**：多半是部门分库。用户部门决定可见的 `kb/<dept>/`
  目录，`common/` 全员可见。用控制台用户页确认部门是否设置
- 用户说「我看不到知识库页签」：v0.81 起知识库页签对全角色可见；非管理员
  只看到「我可检索的知识库」。若列表为空，用管理员「检索预览 → 模拟身份」
  复现该用户的角色 + 部门，看授权表哪一维拒绝
- 知识库更新后没生效：`kb/` 是只读挂载进沙箱的，**改完要重启沙箱容器**
- 上传/覆盖/删除/导入后立即生效（v0.85 起自动增量重建；未变文档不重算）；
  若自动重建返回忙，原文件已落盘，稍后重试「重建」即可收敛
- 重建报「知识库正在重建索引，请稍后再试」（HTTP 409）：同一库正被另一请求
  或 CLI 重建（`_REBUILD_LOCKS` 或 `kb.lock` 被占用），等待后重试；
  `kb.lock` 为跨进程非阻塞锁，只读检索不持锁
- 重建报「知识库锁不可用（文件系统可能不支持文件锁）」：`kb/<库名>/kb.lock`
  所在共享存储不支持文件锁或目录不可写，系统按 fail-closed 拒绝无锁重建；
  将 `KB_HOME` 放到支持文件锁的本地/共享存储并确认挂载锁管理器；不要手工
  删除 `kb.lock` 绕过（该文件常驻，1 字节）

### 2.6 登录 / 权限

| 现象 | 原因 |
|---|---|
| 登录页输入正确但提示「用户名或密码错误」 | 密码错误，或连续失败 5 次被锁 30 秒（提示里有倒计时） |
| 登录成功但所有页签空白 | 角色是 `user` 且默认落在「记忆管理」页，属正常 |
| 控制台「🚫 无权访问」 | 该页签是 admin-only，当前账号不是管理员 |
| 改了角色不生效 | 令牌里带的是签发时的角色？不——角色每次请求现查库；多半是没刷新页面 |
| LDAP 账号登不上 | `[ldap]` 日志；确认 `LDAP_SERVER_URL` 是 `ldap://` 或 `ldaps://`，`LDAP_USER_FILTER` 含 `{username}` |
| LDAP 登上了但不是管理员 | 改角色走控制台用户页或 `POST /api/admin/users/{name}/role`；**CLI 没有 setrole 子命令** |

登录令牌固定 TTL（`AUTH_TOKEN_TTL_HOURS`，默认 12 小时），到期强制重登，
不滑动续签。改密、重置密码、吊销会立即让该用户全部令牌失效——这是特性。

### 2.7 定时任务没跑 / 跑失败（v0.84）

调度失败以前只留痕，现在控制台可见。按下面顺序定位：

1. 管理员进控制台「调度」页签（第 11 个页签）：看「最近尝试」与「连续失败」。
   `连续失败 > 0` 表示最近一条有效终态是 `failed` / `abandoned` 且之后没有
   `completed` / `cancelled`；`skipped`（上一轮仍在运行）与 `denied`（创建者失效）
   不计入也不截断计数。
2. 点该行「尝试明细」：看终态、耗时、`run_id`、原因。
   - `终态=failed` 且原因以 `执行失败（实例状态：` 开头 → 到「流程实例」页签用
     `run_id` 找到本轮实例，看卡在哪个节点。
   - `终态=failed` 且原因以 `执行异常（` 开头 → 原因里带异常类型与截断后的异常
     消息，再到「系统日志」筛 `自动触发执行失败 schedule=` 看完整行（含
     `definition=` 定义名）。
   - `终态=abandoned` → 运行租约被其他节点接管（原节点 90 秒无心跳）或进程重启
     时被启动清扫；查原节点是否卡死/网络分区。
   - `终态=cancelled` → 服务停机取消在途任务，非故障。
   - `结果=denied` 且无终态 → 调度创建者已被吊销或删除，重建调度或恢复账号。
   - `结果=skipped` → 同名流程上一轮仍在运行（运行中互斥），确认上轮是否卡住。
   - 长期「触发中、无终态」 → 进程被杀遗留，启动时 `recover_orphaned_runs()` 会
     清扫为 `abandoned` 并写审计。
3. 「审计日志」页签按动作「调度执行失败」筛选：`target` 是 `schedule_id`，
   `detail` 含终态、`run_id` 与原因；`completed` / `cancelled` 不写审计。
4. 什么都没查到？先确认调度在跑：`SCHEDULER_ENABLED=true`、readiness 的
   `scheduler` 项为 `ok`（只说明循环活着）、以及只有持有 `scheduler` 租约的节点
   在执行。等价 HTTP：`GET /api/admin/schedules`、
   `GET /api/admin/schedules/{id}/attempts?limit=100`；对话侧等价工具
   `list_trigger_attempts(schedule_id=...)`。
5. 想要主动告警而不是人工巡检：配置 `SCHEDULER_ALERT_WEBHOOK`（v0.84）并在
   「系统日志」筛 `调度告警` 看是否已发送/为何跳过（`SCHEDULER_ALERT_THRESHOLD`
   默认 3 次、`SCHEDULER_ALERT_WINDOW_SECONDS` 默认 3600 秒去重；请求体不含异常
   原文，只有 `reason_code` 四值枚举）。完整配置、请求体与排障表见
   `docs/SCHEDULER_OPS.md` §6.1。

完整口径（尝试表字段、日志关键字、连续失败定义、巡检节奏）见 `docs/SCHEDULER_OPS.md`。

### 2.8 报表金额不对

- 金额 = 调用次数 × 模型单价。**未配置单价的调用不计入金额**
- 单价表在 `server/usage.py` 的 `_PRICES`，按 `MODEL_NAME` 匹配
- 启用了费用配额（`USER_COST_QUOTA_24H` / `GLOBAL_COST_QUOTA_24H` > 0）
  但当前模型无单价时，`capacity.model_prices` 会 fail——配额无法执行
- 部门维度按 `api_users` 的**当前**部门聚合，调岗会即时反映到历史数据上

## 3. 错误码速查

### 3.1 HTTP 层

| 状态 / 错误 | 出处 | 含义与处置 |
|---|---|---|
| 413 `message_too_long` | `/api/chat` | 超过 `CHAT_MAX_MESSAGE_CHARS`（默认 8000）。让用户缩短或改用文件上传 |
| 429 `rate_limited` | 中间件 | 超过 `API_RATE_LIMIT_PER_MINUTE`（默认 120）。看 `Retry-After` |
| 429 `concurrency_limit` | `/api/chat` | 全局或单用户并发满（默认 8 / 2）。`Retry-After: 1`，稍等即可 |
| 429 `quota_exceeded` | `/api/chat` | 费用配额用尽。管理员调 `USER_COST_QUOTA_24H` 或等窗口滚动 |
| 503 `service_unavailable` | `/api/chat` | 限流/并发/配额依赖的库不可用，**fail-closed**。查 `state_db` / `usage_db` |
| 503 `database_unavailable` | `/api/chat` | 同上，带 `Retry-After: 5` |
| 401 `unauthorized` | 中间件 | 没登录、Key 无效、令牌过期 |
| 403 `csrf` | 中间件 | Cookie 会话的写请求缺 `X-Requested-With: XMLHttpRequest` 头（CSRF 纵深）；用控制台页面或前端自带的请求封装不会有这个问题，自写脚本请补该头 |
| 403 `forbidden` | `/api/chat` | 会话不属于当前用户且无管理员权限 |

### 3.2 SSE 流内错误（HTTP 已是 200）

前端收到 `{"type":"error","code":...}` 时，对话已经开始了，错误在流里：

| code | 文案 | 处置 |
|---|---|---|
| `database_unavailable` | 数据库暂不可用，本轮回复已中止 | 查数据库；本轮作废，重发 |
| `quota_exceeded` | 费用配额已用尽 | 在途请求在下一次模型调用前中止 |
| `model_timeout` | 模型请求超时，请稍后重试或缩短问题范围 | 查 vLLM 负载；`LLM_REQUEST_TIMEOUT` 默认 60 秒 |
| `turn_timeout` | 本轮处理超过时间上限，已中止 | `CHAT_TURN_TIMEOUT` 默认 300 秒；缩小问题范围 |

会话租约相关的错误没有 code，只有中文文案：

| 文案 | 含义 |
|---|---|
| 「本会话有未完成的审批操作，请先在「记录 → 审批」中处理后再发送消息」 | 同会话审批互斥 |
| 「会话租约已被其他进程接管，本轮回复已中止，请重新发送消息」 | 多节点下另一实例接管了会话（心跳超时） |
| 「会话归属校验失败或会话已删除，已拒绝本次写入」 | 会话被删或属主变了 |

租约参数：`LEASE_TTL=60` 秒、心跳 15 秒、抢锁等待上限
`LEASE_ACQUIRE_TIMEOUT=120` 秒。超过 120 秒拿不到锁，会抛
`LeaseTimeout`，SSE 里是纯文本错误。

### 3.3 连接器入站

| 状态 | 含义 |
|---|---|
| 404 `not found` | 连接器不存在 / 未启用 / 未开入站（统一 404，防探测） |
| 413 `payload too large` | 超过 `CONNECTOR_MAX_BYTES`（默认 64KB） |
| 400 `invalid json` / `text required` | 报文结构不对 |
| 401 `unauthorized` | HMAC 签名不对，或 `X-PAP-Timestamp` 超窗（默认 300 秒） |
| 503 `inbound disabled` | `secret_env` 指向的环境变量为空——**没配密钥** |

401 与 503 的区别很重要：401 是「配了但算错了」，503 是「压根没配」。

## 4. preflight 43 项按组处理

> 第 43 项 `topology.multi_node_guard`（部署拓扑组）：仅 `MULTI_NODE_MODE=true` 时严格校验 PostgreSQL 状态/用量/检查点/KB 索引后端、共享存储根与 `.pap-shared-marker.json`、沙箱令牌与 PG 连接预算；失败时多节点 `/api/ready` 同样不就绪。单机模式自动通过。

`python tools/preflight.py --json` 输出
`{"checks":[{"id","group","level","status","title","detail","hint"}]}`。
`level` 是该项的严重度上限，`status` 是实际结果。

### 4.1 模型

| id | fail 含义 | 处置 |
|---|---|---|
| `llm.mock` | `MOCK_LLM=true`，生产在跑假模型 | 改 `false` 并指向真实端点 |
| `llm.base_url` | 地址为空或明显是占位 | vLLM 填 `http://<host>:8000/v1`，网关填 `:4000/v1` |
| `llm.context_window`（warn） | 长上下文模型仍按 32K 阈值压缩 | 上调 `CONTEXT_MAX_TOKENS` |
| `llm.reachable`（warn） | 探测不通 | 查网络与模型服务；`--skip-network` 下是 skip |

### 4.2 认证

| id | 含义 | 处置 |
|---|---|---|
| `auth.enabled` | `AUTH_ENABLED=false` | 生产必须 `true`，否则无用户体系 |
| `auth.admin_exists` | 没有未吊销的管理员 | `tools/manage_users.py add <名> --role admin` |
| `auth.bootstrap_admin`（warn） | 引导变量还在 | 引导完成后清空 `AUTH_BOOTSTRAP_ADMIN` |
| `auth.cookie_secure` | Cookie 未加 Secure | 上 HTTPS 反代后设 `AUTH_COOKIE_SECURE=true` |
| `auth.sso_whitelist` | 身份头没配白名单 | 两个变量必须成对；缺白名单则头被忽略（fail-closed） |
| `auth.dept_header` | 配了部门头没配身份头 | 部门头依附身份头生效 |

### 4.3 密钥

| id | 含义 | 处置 |
|---|---|---|
| `secrets.pack_signing` | 没配 `PACK_SIGNING_KEY` | 生成随机值，然后 `tools/sign_pack.py --all` |
| `secrets.sandbox_token` | 沙箱没配共享令牌 | 见 `docs/KEY_ROTATION.md` 第 6 节 |
| `secrets.gateway_master_key` | 网关仍是 POC 默认 key | 换 key 并同步 `.env` 的 `LLM_API_KEY` |
| `residual.deepseek_key` | 环境里还有开发期云端密钥 | 删除该变量 |
| `residual.gateway_fallback`（warn） | 网关含云端模型或回退链 | 生产只保留已批准的自建模型 |

### 4.4 领域包

| id | 含义 | 处置 |
|---|---|---|
| `packs.status` | 启用的包加载失败 | 看 `/api/admin/packs` 的 `error` |
| `packs.trust` | 有包签名不通过 | 重新签名；见 `docs/KEY_ROTATION.md` 第 3 节 |
| `packs.platform`（warn） | 平台包缺失 | 补回平台包，否则通用问答受限 |

### 4.5 沙箱

见 `docs/SANDBOX_OPS.md` 第 10 节。这里只记判定要点：

- `sandbox.reachable` fail → 容器没起或端口不对
- `sandbox.auth` fail → 沙箱接受无令牌调用，`SANDBOX_OPEN_MODE` 没关
- `sandbox.exec_mode` / `sandbox.local_exec` fail → 真实模式在跑主进程执行
- `sandbox.local_packs` fail → `SANDBOX_LOCAL_PACKS` 非空
- `sandbox.kb_deps` fail → 没有启用的知识库包
- `sandbox.deps`（warn）→ 包声明的模块缺失，重建镜像

### 4.6 连接器

| id | 含义 | 处置 |
|---|---|---|
| `connectors.inbound_secret` | 入站连接器的 `secret_env` 未设置或变量为空 | 在 `.env` 补密钥，否则入站一律 503 |
| `connectors.outbound_url`（warn） | 启用连接器没有出站地址 | 仅入站场景可忽略 |

### 4.7 目录（LDAP）

| id | 含义 | 处置 |
|---|---|---|
| `ldap.tls` | 用的是明文 `ldap://` | 改 `ldaps://`，或书面接受内网风险 |
| `ldap.config` | 配置不完整 | 缺项时目录通道按未启用处理（fail-closed） |
| `ldap.tls_validate`（warn） | 关闭了证书校验 | 仅自签测试环境可接受 |

### 4.8 数据库

| id | 含义 | 处置 |
|---|---|---|
| `db.state_backend`（warn） | 业务状态库是单机 SQLite | 多节点必须切 Postgres |
| `db.checkpointer` | Checkpointer 是内存模式 | 重启会丢会话与审批现场；改 `postgres` |
| `db.reachable` | Postgres 连不上 | 查 `DATABASE_URL`、容器、网络策略 |

### 4.9 备份 / 日志 / 存储 / 容量 / 供应链

| id | 含义 | 处置 |
|---|---|---|
| `backup.latest_verified` | 没有新鲜且已校验的 PG 备份 | `python tools/pg_backup.py --verify`；默认要求 24 小时内 |
| `logs.file_enabled` | 文件日志被关 | 排障与审计会缺依据 |
| `logs.dir_writable` | 日志目录不可写 | 修权限或改 `LOG_DIR` |
| `logs.retention`（warn） | 保留期 < 7 天 | 生产建议 ≥ 7 |
| `paths.data` | 数据目录建不出来 | 查磁盘挂载与权限 |
| `capacity.model_prices` | 开了配额但模型没单价 | 补 `MODEL_PRICES` 或关配额 |
| `supply.lock` | 依赖锁缺失/为空/缺哈希/与清单不一致 | 重新 `tools/lock_deps.py` |
| `images.pins` | 镜像未按摘要固定 | `tools/pin_images.py` |

### 4.10 知识库

| id | 含义 | 处置 |
|---|---|---|
| `kb.index`（skip） | 没有启用的领域包声明知识库 | 若业务需要，在控制台「知识库 → 领域包授权」给包加库并启用 |
| `kb.index`（fail） | 启用包声明的库目录缺失或没有 `kb.db` | 控制台「知识库」页建库/上传并重建索引，或 `python tools/build_kb.py kb/<库名>` |
| `kb.index`（warn） | 索引落后于文档（文档 `mtime` 晚于 `kb.db`） | 控制台「知识库」页点击「重建」 |

知识库的完整排障（原文定位 404/503、授权回滚、签名失效、规模与维护）
见 `docs/KB_GUIDE.md` 第 6 节。

### 4.11 检索质量：先用「检索预览」定性（v0.80）

业务反馈「答得不对」时不要直接加文档，先分诊：

1. 控制台「知识库」页选中该库，用业务原话跑一次「检索预览」，看 `mode` 与前三名。
2. 判定：
   - `empty` 或首条不是目标章节 → **召回问题**：文档缺失、索引过期（`kb.index`
     `warn`）、或问法与文档用词差异过大。先重建，再用文档原词复测。
   - 首条就是目标章节但模型仍答错 → **生成问题**：查提示词、上下文预算、
     以及是否有更高优先级的旧文档抢占。
   - `mode=bm25` 而期望双通道 → 看返回的 `vector_error`（`EMBED_BACKEND` 未配、
     模型未缓存、索引 `has_vec=false`），修好后重建。
3. 需要看切分是否把一条制度切成两半时，点文档行「分块」看 `kbChunkMask`：
   序号跳号/章节为空/字数远小于 100 都提示解析或分块异常。

等价 API：`GET /api/admin/kb/{name}/search?q=&top_k=`、
`GET /api/admin/kb/{name}/chunks?doc=&limit=`。

「用户搜不到 / 用户说没权限」先用 v0.81 的授权模拟定性，而不是猜 `pack.yaml`：

1. 管理员进「知识库 → 检索预览」，选「模拟身份角色」为该用户的角色，
   部门填该用户的 `department`（`/api/admin/users` 可查）。
2. 看结果下方的授权判定表：`角色判定` 拒绝 → `allowed_roles` 不含该角色；
   `角色判定` 通过但 `部门判定` 拒绝 → `allowed_departments` 不含该部门，
   或该用户没设部门（空部门 fail-closed）。
3. 全部声明包都拒绝 → 该用户确实无权，`/api/kb/mine` 也不会列出该库
   （两处同一条 `kb_allowed` 链路，结论必须一致；不一致就是 bug）。
4. 需要核对原件时，用文档行「预览」（全文）或「下载」（原文件）——
   比只看分块文本更能确认「库里是哪一版」。

等价 API：`.../search?q=年假&as_role=user&as_department=hr`、
`GET /api/kb/mine`、`/api/kb/source?...&kind=full|raw`。

ZIP 批量导入失败时按返回原文对照：`目录层级过深`（最多一层子目录）、
`含符号链接条目`（macOS 打包常见，用 `zip -X` 重打）、
`压缩包内文档全部同名`（勾选覆盖或先删旧文件）、
`超过上限`（500 条目 / 200MB）。

## 5. 现场证据包

交回研发时按这个清单收集，能省一轮往返：

```powershell
$ts = Get-Date -Format yyyyMMdd-HHmm
$out = "diag-$ts"; New-Item -ItemType Directory $out | Out-Null

curl -s http://127.0.0.1:7100/api/health      | Out-File "$out\health.json" -Encoding utf8
curl -s http://127.0.0.1:7100/api/readiness   | Out-File "$out\readiness.json" -Encoding utf8
.venv\Scripts\python.exe tools\preflight.py --json | Out-File "$out\preflight.json" -Encoding utf8
Copy-Item logs\pap-$(Get-Date -Format yyyyMMdd).log "$out\"
kiri ps 2>&1                                   | Out-File "$out\containers.txt" -Encoding utf8

# 脱敏：把真实密钥替换掉再交出去
```

**必须脱敏**：`.env` 里的 `PACK_SIGNING_KEY`、`SANDBOX_AUTH_TOKEN`、
`*_DATABASE_URL` 里的密码、`PAP_CONNECTOR_IM_SECRET`、`LDAP_BIND_PASSWORD`、
`LANGFUSE_SECRET_KEY`。会话内容含业务数据，只交与问题相关的片段。

## 6. 不要做的事

- 不要为了让 preflight 变绿去关检查项。它是 fail-closed 的最后一道闸
- 不要在真实模式用 `CUSTOM_TOOLS_EXEC=local` 应急——那是把工具代码放进主进程
- 不要手工编辑 `sandbox/requirements.pack.txt`，下次构建会被覆盖
- 不要直接改 `packs/` 里的已签名包内容，签名会失效且无法追溯
- 不要在 `.env` 里留 `AUTH_BOOTSTRAP_ADMIN`——用户表为空时会误建账号
- 不要用 `tools/manage_users.py setrole`——没有这个子命令
