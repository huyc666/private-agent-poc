# Private Agent Platform — 私有化企业智能助手

**版本：v0.105**（2026-12-31）

> 项目代号：PAP（Private Agent Platform）。

部署在企业内网的智能工作平台。员工用日常对话完成查资料、写材料、跑流程，数据和文档不出内网：

- **查得准**：企业制度、产品文档、接口说明入库即问，回答附原文出处，点出处可跳到原文位置；各部门可以有专属知识库，也可以跨部门共享。
- **记得住**：说一句「记住…」，你的偏好和项目事实就会跨会话保留，下次对话自动带入；重复记忆由大模型判重智能合并，随时可查看、修改、删除。
- **跑得动**：把一份制度文档（如《办公用品采购与报销制度》）丢给平台，它读懂语义后自动生成一条可执行的办公流程——谁申请、谁审批、谁执行、谁审核，角色和步骤都从制度原文中来；流程上线后，各角色在自己的对话里收待办、批申请、看流程图，全程留痕。重复性工作（周报汇总、调研、材料整理）也可沉淀为流程一键复用；支持定时自动执行、上传文件自动触发。
- **管得住**：敏感操作须人工审批，发起人不能自批；文件按账号隔离；管理员因运维需要查看你的会话时，你会收到通知；所有关键操作留审计记录。
- **算得清**：按人、按任务、按会话统计模型用量与花费，部门成本可分摊；管理员在控制台管理账号、权限与记忆。
- **撑得住**：共享 PostgreSQL 下可运行多个服务节点，同一会话跨节点有序处理；节点故障可接管，压缩摘要与关键状态不丢，支持滚动升级和按需扩容。
- **随时用**：PC 端与移动端功能同步，同一账号在办公室和外出途中看到一致的会话、流程待办、审批与记忆；移动端只针对窄屏重排，不裁剪核心能力。
- **看得清、填得快**：查询汇总结果可在对话气泡内直接呈现为指标卡、明细表、交互柱状图（本地 ECharts，离线可用），需要补充条件时给出结构化表单，填写后一键发回对话继续执行。
- **可生长**：行业知识和工具打包成「能力包」按需安装，签名防篡改；对话中就能创建新工具、新技能，平台随业务生长。

技术栈（供研发参考）：vLLM + LangGraph（Agent 循环与多角色编排）+ MCP（工具协议）+ FastAPI（SSE 流式）+ SQLite/PostgreSQL 双后端 + 代码沙箱 + Langfuse 观测。

## 界面预览

| PC 端首页 | 移动端首页 |
| --- | --- |
| ![PC 端首页](docs/images/home-pc.png) | ![移动端首页](docs/images/home-mobile.png) |

## 架构

![架构图](docs/architecture.png)

```
PC / 移动端浏览器 (web/index.html，同一套工作台与能力，零 CDN 依赖，可断网运行)
   │  SSE 流式
   ▼
FastAPI 服务 (server/main.py)
   │  会话记忆 / 事件转发
   ▼
LangGraph ReAct Agent (server/agent.py)  ← 通用内核：不含任何领域逻辑
   │  工具调用                │  OpenAI 兼容接口
   ▼                          ▼
内置工具 + MCP Server      vLLM 推理服务
+ 自定义工具 + 领域包       (docker/docker-compose.yml,
(packs/ 可插拔领域能力)      Qwen 27B + hermes 工具解析)
```

> 生产环境可将 FastAPI 服务扩展为多个节点，共享 PostgreSQL 保存会话、审批、
> 摘要与检查点；同一会话跨节点有序处理，节点故障可接管，支持滚动升级与按需扩容。

## 目录结构

```
agent-poc/
├── server/
│   ├── main.py            # FastAPI 入口：/api/chat (SSE)、/api/kb/source（出处原文定位）、/api/health、/api/sessions、/api/approvals、静态页面
│   ├── agent.py           # LangGraph 图装配、checkpointer 生命周期、SSE 流式编排（v0.13.0 瘦身后）
│   ├── state.py           # AppState：进程级运行时状态唯一属主（v0.13.0）
│   ├── tools_builtin.py   # 内核工具：读文件/沙箱执行/删文件（安全边界最小集合，v0.13.0）
│   ├── tools_admin.py     # 管理类工具：技能/自定义工具/领域包/多 Agent + 装配清单（v0.13.0）
│   ├── mock.py            # Mock 演示剧本（与生产链路隔离，v0.13.0）
│   ├── packs.py           # 领域包注册中心（扫描/校验/挂载/启停/签名）
│   ├── packsign.py        # 包可信签名（HMAC-SHA256，v0.13.0）
│   ├── custom_tools.py    # 自定义工具注册中心（校验/落盘/热加载；含沙箱/本地构建器，领域包复用）
│   ├── skills.py          # Skills 注册中心（内核 skills/ + 领域包 skills 多源合并）
│   ├── sessions.py        # 会话历史持久化（SQLite/STATE_DB，重启不丢，v0.13.0）
│   ├── session_lock.py    # 跨进程会话租约锁（STATE_DB 后端，多节点同会话串行化，v0.17.1）
│   ├── multi_agent.py     # 多 Agent 编排子图（拆题 → Send 并行 → 汇总，v0.6.0；v0.17.19 起通用化）
│   ├── approval.py        # 审批中心（DB 持久化 + 状态机 + 审批门 require_approval，v0.13.0）
│   ├── auth.py            # API 认证与多用户（双轨凭据/角色/ACL/SSO 身份头，v0.14.0–v0.16.0）
│   ├── usage.py           # 用量计量（token/金额/时长/状态落账聚合 + 部门报表，v0.11.0–v0.17.23）
│   ├── weather.py         # 天气多数据源降级链（MCP 示例服务器共用）
│   ├── connectors.py      # 企业连接器注册表（出站工具/入站验签/触发对话，v0.26.0）
│   └── config.py          # 全部配置走环境变量
├── packs/                 # 包目录（可插拔能力：平台包 + 领域包）
│   ├── core-utils/        # 平台包（platform: true，不可禁用）：时间/计算等通用能力
│   ├── core-knowledge/    # 平台包：公司通用知识库检索（RAG as a Tool，v0.17.0）
│   ├── kb-demo/           # 领域包样例：HR 制度知识库检索（仅人事部门，v0.17.0/2.3）
│   ├── kb-finance-demo/   # 领域包样例：财务制度知识库检索（仅财务部门，v0.17.26）
│   └── weather-ops/       # 领域包示例：气象领域
├── custom_tools/          # 对话式创建的自定义工具（.py 即工具，免重启生效；user 角色的专属工具落 custom_tools_personal/<域>/，v0.17.12）
├── kb/                    # 知识库源文档（common/ + hr/，tools/build_kb.py 建索引；支持 md/txt/Word/PDF/Excel/PPT/网页，v0.17.24）
├── data/                  # 运行时 SQLite（默认；生产可用 STATE_BACKEND/USAGE_BACKEND 切 PostgreSQL）
├── tools/
│   ├── local_tools_server.py  # 示例 MCP Server（stdio）：MCP 天气
│   ├── db_query_server.py # 示例 MCP Server（stdio）：只读库查询（单条 SELECT/WITH、mode=ro、行数上限）
│   ├── build_kb.py        # 知识库建索引 CLI（BM25 + 向量混合，一条命令统一入库，v0.17.0/v0.17.24）
│   ├── kb_parsers.py      # 文档解析器（Word/PDF/Excel/PPT/网页 → 伪 Markdown 复用中文分块，v0.17.24）
│   ├── manage_users.py    # 用户管理 CLI（add/rotate/revoke/passwd/setdept/list，v0.14.0–v0.17.11）
│   ├── load_test.py       # 并发压测（health/chat/session 场景，v0.16.1）
│   └── sign_pack.py       # 管理员 CLI：包签名（v0.13.0）
├── connectors/            # 企业连接器注册表（7.1）：im-notify.json（HTTP 双向）、db-query.json（MCP 只读）
├── sandbox/               # 代码执行沙箱服务（server.py + Dockerfile + entrypoint.sh 出网封锁，v0.17.1）
├── tests/                 # 自动化用例（pytest 离线套件 450 个 + 真实链路集成测试门控启用，v0.17.14–v0.17.25）
├── gateway/               # LiteLLM 网关配置（litellm_config.yaml：模型路由/fallback/限流）
├── web/
│   ├── index.html         # 聊天前端（内联样式脚本，内网离线可用）
│   └── vendor/            # 本地静态资源（mammoth：Word 原文排版还原，内网离线可用）
├── docker/                # 全部 docker compose 编排文件
│   ├── docker-compose.yml           # vLLM 推理服务（GPU）
│   ├── docker-compose.sandbox.yml   # 沙箱服务（含出网封锁与令牌鉴权）
│   ├── docker-compose.langfuse.yml  # Langfuse 观测栈
│   ├── docker-compose.postgres.yml  # PostgreSQL（checkpointer 持久化）
│   └── docker-compose.gateway.yml   # LiteLLM 网关（fallback/限流/审计）
├── docs/                  # 设计与部署文档（README 之外的 .md 与架构图）
├── requirements.txt
├── .env.example           # 复制为 .env 后按需修改
└── package.json           # npm run dev 快捷启动
```

## 自定义工具（对话式创建）

像 Skills 一样，工具也可以在聊天里让 Agent 现场编写：

1. 「帮我创建一个工具 dice_roll：掷 N 面骰子」→ 模型编写 Python 代码并调用 `create_custom_tool`
2. 写入可执行代码属危险操作 → **弹审批卡片**（含代码预览），批准后才落盘到 `custom_tools/`
3. 落盘后**免重启热加载**：每轮对话开头检测目录变化，自动重新绑定工具

约定：文件名即工具名，文件内定义同名函数，docstring 即工具描述（展示给模型），
参数带类型注解、返回 `str`（不支持 *args/**kwargs）。配套管理工具：`list_custom_tools` /
`create_custom_tool` / `delete_custom_tool`（删除同样需审批）。

**专属域**（v0.17.12）：普通账号（user 角色）聊天中创建的自定义工具只归本人可见可用——
其他普通账号看不到也无法调用，工具文件内容不可读取、不可删除，且不能与通用工具同名
（创建时即拒绝）；专属工具仅限本人会话、即时生效无需审批，仅在沙箱隔离环境中执行。
管理员与审批角色创建的仍是通用工具（全员可见），通用工具的创建与删除照旧走审批门。

**执行隔离**（`CUSTOM_TOOLS_EXEC=auto|sandbox|local`，默认 `auto`）：
配置了 `SANDBOX_URL` 且沙箱可达时，自定义工具**不在 Agent 主进程执行**——
主进程只用 ast 静态提取函数签名（零代码执行），实际调用通过沙箱服务的
`/run_tool` 端点在隔离子进程中运行（容器内只读挂载 `custom_tools/`，
CPU/内存/进程数限额）。沙箱宕机时 auto 模式自动回退本地执行，恢复后自动切回；
显式设置 `sandbox` 而沙箱不可达则 fail-closed 不加载自定义工具。

## 领域包架构（Domain Pack）

设计目标：**通用内核不含任何领域逻辑**，专业能力以「领域包」形式插拔——
换行业 = 换 `packs/` 下的目录，内核代码零改动。

**三层能力模型**（v0.12.0 起）：

| 层 | 放什么 | 治理 |
|---|---|---|
| 内核内置工具 | 运行时管理与安全边界：包/技能/自定义工具管理、审批类文件操作、多 Agent 编排 | 随内核发布，不可禁用 |
| **平台包**（`platform: true`） | 跨领域通用基础能力：时间、计算、文档解析、HTTP 抓取等（示例：`core-utils`） | 始终启用、**运行时不可禁用**（对话中 `disable_pack` 直接拒绝，模型通常读到工具说明即主动拒绝）、先于领域包加载（重名时领域包让路）；下线只能管理员在部署层移除目录 |
| 领域包 | 业务专业能力（示例：`weather-ops`） | 对话式建删/启停，挂审批 |

平台包与领域包**共用同一套打包机制**（pack.yaml + 工具/技能/提示词/env/依赖声明），
只是治理策略不同——不引入第二种插件机制。

```
packs/<包名>/
├── pack.yaml      # 清单：name/version/description/core_version/platform/
│                  #   requires_env/requires_modules/env/tools/skills/prompt
├── tools/*.py     # 领域工具（与 custom_tools 同一约定，文件必须完全自包含，
│                  #   不得 import server 模块——沙箱隔离子进程里没有 server 包）
├── skills/*/      # 领域技能（SKILL.md，并入全局技能索引，渐进式披露）
└── prompt.md      # 领域提示词片段（注入系统提示词）
```

pack.yaml 完整字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `name` / `version` / `description` | 是 | 包名须与目录名一致（小写字母/数字/连字符） |
| `platform` | 否 | `true` 标记为平台包（跨领域通用能力；始终启用、不可禁用、优先加载），缺省为领域包 |
| `core_version` | 否 | 内核版本约束（`>=0.8.0` 或精确版本），不满足整包不加载 |
| `requires_env` | 否 | 必须由部署方提供的环境变量名（如密钥），缺失整包不加载 |
| `requires_modules` | 否 | 依赖的 Python 模块名（pip 依赖声明），缺失整包不加载——私有化环境**不自动安装**，请先装入 Agent venv 或打入沙箱镜像 |
| `env` | 否 | 包级环境变量默认值：外部（.env/系统）显式设置优先，否则注入包声明的默认值；local 模式注入进程环境，sandbox 模式随 `/run_tool` 透传给隔离子进程（变量名校验 + 值长度限制） |
| `permissions` | 否 | 权限声明列表（如 `["network", "filesystem"]`）：信息性声明，展示在 `list_packs` 与启用/创建审批卡片上，供审批人知情决策；执行层强制由沙箱与审批门负责 |
| `allowed_roles` | 否 | 角色白名单（v0.17.18 包级 RBAC，如 `["approver", "admin"]`）：白名单外角色的会话看不到该包能力说明、直接调用也被拒绝（双重不可用）；未配置则不限制；配置错误（空列表/非法角色名）整包标为错误，避免静默失效 |
| `allowed_departments` | 否 | 部门白名单（v0.17.26，如 `["hr"]`）：仅该部门账号可用（同上双重生效，并约束出处原文定位）；与 `allowed_roles` 为 AND 关系；未配置则不限制，未分配部门不可用；配置错误整包标为错误 |
| `signature` | 否 | HMAC-SHA256 内容签名（由 create_pack 自动签名 / sign_pack 工具 / tools/sign_pack.py 写入，见下文「信任模型」） |
| `tools` / `skills` / `prompt` | 否 | 能力声明（相对包目录路径） |

能力映射（包内每一项挂到哪个内核注册中心）：

| 包内容 | 挂载到 | 生效方式 |
|---|---|---|
| `tools/*.py` | 工具注册中心（复用 custom_tools 的构建器） | 沙箱/本地双模式；沙箱走 `/run_tool` 的 `pack` 字段 |
| `skills/` | Skills 注册中心（多源合并） | 技能索引注入提示词，`load_skill` 拉取全文 |
| `prompt.md` | 系统提示词 | 重建图时拼接 |

管理与验证（首个示例包 `weather-ops` = 原内置天气能力整体搬迁）：

- 聊天中说「**创建一个领域包 xxx**」→ 模型现场编写 pack.yaml + 工具代码 →
  弹审批 → 批准落盘 → **免重启热挂载**，下一轮对话即可使用包内工具；
  说「**删除 xxx 包**」→ 审批后整个包目录删除（不可恢复，模型会先二次确认）。
  配套管理工具：`create_pack` / `delete_pack` / `list_packs` /
  `enable_pack` / `disable_pack`（后四个均挂审批，create_pack 也挂审批）。
- 聊天中说「**禁用 weather-ops 包**」→ 弹审批 → 批准后其工具/技能/提示词立即从
  Agent 消失（免重启，运行时内存态）；「**启用 weather-ops 包**」恢复。
- 持久化配置：`ENABLED_PACKS` 逗号分隔白名单（留空 = 全部加载），重启后以此为准。
- `requires_env` 声明依赖的环境变量，缺失时整个包标为 `unavailable` 不加载
  （例如某包依赖内网数据服务凭证）。
- `core_version` 声明内核版本约束（`>=0.8.0` 或精确版本），
  不满足时整包标为 `unavailable` 不加载——防止新包挂到旧内核上出隐性故障。
- `/api/health` 的 `packs` 字段展示全部包及状态。
- 工具名不做命名空间（LangChain 工具名不允许点号），跨包重名 → 跳过并告警。
- 注意：MCP 示例服务器的 `get_city_weather` 保留在内核（MCP 机制演示用），
  禁用 weather-ops 后模型可能改用它查天气——这是预期行为，两条通道是独立演示。

### 信任模型（包签名，v0.13.0 起）

包是可执行代码的分发单元，需要可信来源保证：

| 模式 | 触发条件 | 行为 |
|---|---|---|
| 开放模式（默认） | 未配置 `PACK_SIGNING_KEY` | 与旧版一致，所有合法包均可加载；`list_packs` / `/api/health` 展示信任状态（`signed` / `unsigned` / `invalid` / `signed-unverified`） |
| **强制模式** | `.env` 配置 `PACK_SIGNING_KEY` | 只有带有效 HMAC-SHA256 签名的包才加载；未签名 / 篡改 / 签名无效 → 整包 `unavailable`（fail-closed），原因可见 |

信任链（包如何获得签名）：

1. **对话式 create_pack**：内容已过人工审批 → 落盘即自动签名（可信路径）；
2. **手工放入的包**：管理员审计代码后，用对话工具 `sign_pack`（挂审批）或
   CLI `python tools/sign_pack.py <包名>`（`--all` 签全部）签名；
3. **篡改即失效**：签名覆盖 pack.yaml + tools/ + skills/ + prompt.md 全部内容，
   任何修改使签名失效，热重载时整包不可用（`/api/health` 可见原因），审计后重新签名才能恢复。

部署注意：签名与密钥绑定。分发打包时若更换密钥，部署方需用自己的密钥重新执行
`tools/sign_pack.py --all`（包内签名在开放模式下不阻碍加载，仅展示为 `signed-unverified`）。

## 包市场（Pack Market，v0.25.0 起）

领域包的分发通道：管理员一次发布，全员对话内一键安装——**能力上架后，普通用户不用碰服务器、不用懂部署**。

对使用者（普通员工）：

- 对 Agent 说一句「安装 xxx 包」，自动进入**审批流**，审批人批准后即刻生效（热加载，无需重启）
- 包从哪来、是什么版本、内容有没有被改过，审批卡片上一目了然；发起者不能自批，权责分离
- 已装包有新版时对 Agent 说「升级 xxx 包」即可；同版本/低版本自动拒绝（防回滚）

对发布方（IT/管理员）：

- 一条命令发布：`python tools/pack_market_publish.py <包名>`——验签通过才允许进索引（强制模式下未签名的包发不出去）
- 产物为 `<name>-<version>.zip` + sha256 旁车，存放在 `PACK_MARKET_INDEX_DIR`（默认 `./data/packs_market`），与运行时 `packs/` 物理隔离
- 可对接组织内网已有的包分发站：配置 `PACK_MARKET_REMOTE_INDEX_URL` 指向远端索引 URL 即可（默认仅 HTTPS；fail-closed：远端不可达明确报错，不静默回退）

多重校验链（每一环都可独立拦截）：

1. **下载完整性**：sha256 旁车比对，不符即拒绝；
2. **解包防护**：路径穿越 / 符号链接条目拒绝、扩展名白名单、流式字节累计防 zip 炸弹；
3. **签名验证**：装前验签 + 审批通过后落盘前**再验一次**（闭合验签与落盘间的篡改窗口）；
4. **人工审批**：任何角色都可发起安装，但必须经审批人批准；
5. **远端来源约束**：远端条目的下载地址强制与索引同源，防 SSRF。

索引 API：`GET /api/pack-market/index`（带失效机制的缓存，发布即刷新）、`GET /api/pack-market/files/{filename}`（文件名白名单）。详见 `docs/specs/7.3-pack-market.md`。

## 企业连接器（Enterprise Connectors，v0.26.0 起）

把「接一个企业系统」从改代码变成写一个 JSON——**出厂内核不变，能力靠注册表长出来**。

一个连接器就是一个 `connectors/<name>.json`：

- `type: "http"`：主进程直连 `outbound.url`，`tools` 里每个工具自动变成 Agent 可调工具；
- `type: "mcp"`：声明 `command/args/env`（stdio）或 `url`（streamable_http），工具由独立 MCP 进程提供。

连接器级管控：`allowed_roles` / `allowed_departments` 双维校验（admin 放行，空部门 fail-closed）、
单工具 `approval: true` 走人工审批、每次调用写审计。改 `enabled` 后**下一轮对话热加载**，无需重启。

双向交互：

- **出站**：Agent 在对话中调用连接器工具（如「给运维群发通知」「查一下工单库」）。
- **入站**：外部系统 `POST /api/connectors/inbound/<name>`，用 `inbound.secret_env` 指向的共享密钥做
  HMAC-SHA256 验签（`HMAC(secret, "<timestamp>\n<body>")` + `X-PAP-Timestamp` / `X-PAP-Signature`，
  300s 时间窗）。验签通过后消息作为一轮用户对话跑 Agent，`inbound.reply: true` 时把回复回调给对方；
  遇需要审批的工具立即返回 `approval_pending`，连接器**不会**替人批准危险操作。

出厂示例（均 `enabled: false`，改 true 即用）：`im-notify`（HTTP 双向）、
`db-query`（MCP stdio，`tools/db_query_server.py` 只读单条 SELECT/WITH、`mode=ro`、行数上限 100）。
注册表脱敏列表：`GET /api/connectors`；运行态：`/api/health` 的 `connectors` 字段。详见 `docs/specs/7.1-enterprise-connectors.md`。

## 快速开始（Mock 模式，无需 GPU，5 分钟跑通）

```bash
cd agent-poc
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
cp .env.example .env        # 默认 MOCK_LLM=true
.venv/Scripts/python.exe server/main.py        # 或 npm run dev
```

打开 http://localhost:7100 ，问一句「现在几点」或「北京天气怎么样」可以看到完整的
**流式输出 + 工具调用事件**链路（Mock 模式下时间为模拟、天气为真实 Open-Meteo 接口数据）。

界面对比两种工具扩展方式：

- 「北京天气怎么样」→ 走**内置工具** `get_current_weather`（Agent 进程内调用）
- 「用 MCP 查北京天气」→ 走 **MCP 工具** `get_city_weather`（独立子进程 stdio 调用）

界面上的工具调用标签会显示实际调用的工具名，可直观区分两条链路。

## 接入真实模型

### 方案 B（无 GPU 机器的临时方案）：DeepSeek 云端 API

任何 OpenAI 兼容接口都能接入，DeepSeek 为例（**数据会发送到云端，仅用于开发联调，
正式私有化部署必须切回方案 A**）：

```
MOCK_LLM=false
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-你的密钥
MODEL_NAME=deepseek-chat        # 或 deepseek-reasoner（R1 推理模型）
```

改完 `.env` 重启即可。`deepseek-chat` 支持 function calling，框架的工具调用、
审批流、Skills 全链路都会走真实模型。

### 方案 A（生产私有化）：Qwen 27B + vLLM

1. 准备 GPU 机器与模型权重（27B FP16 约需 54GB 显存 + KV cache；
   单卡 80G 或 2×24G 加 `--tensor-parallel-size 2`，显存不足用 AWQ/FP8 量化版）。
2. 把模型放到 `./models/Qwen3-27B`（或修改 compose 里的 `MODEL_DIR`/`MODEL_PATH`），然后：

   ```bash
   docker compose -f docker/docker-compose.yml up -d vllm
   curl http://localhost:8000/v1/models     # 确认模型就绪
   ```

   > `--enable-auto-tool-choice --tool-call-parser hermes` 已配置，
   > 这是 Qwen 系列在 vLLM 下启用 function calling 的关键开关。

3. 修改 `.env`：

   ```
   MOCK_LLM=false
   LLM_BASE_URL=http://localhost:8000/v1
   MODEL_NAME=qwen-27b
   ```

4. 重启服务即可。已有其它 OpenAI 兼容端点时，直接改 `LLM_BASE_URL` / `MODEL_NAME` 指向它。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `MOCK_LLM` | `true` | Mock 模式开关，无 GPU 时验证链路 |
| `LLM_BASE_URL` | `http://localhost:8000/v1` | OpenAI 兼容接口地址 |
| `LLM_API_KEY` | `EMPTY` | 接口密钥（vLLM 默认不校验） |
| `MODEL_NAME` | `qwen-27b` | vLLM `--served-model-name` |
| `LLM_READINESS_URL` | 空（用 `{LLM_BASE_URL}/models`） | v0.65 模型探活地址覆盖；只验证 HTTP 2xx，不推理 |
| `READINESS_CHECK_TIMEOUT` | `2.0` | v0.65 readiness 单项探测超时（秒） |
| `READINESS_TOTAL_TIMEOUT` | `5.0` | v0.65 readiness 总超时（秒） |
| `TEMPERATURE` / `MAX_TOKENS` | `0.7` / `2048` | 采样参数 |
| `MCP_ENABLED` | `true` | 是否加载 MCP 工具服务 |
| `TOOL_WORKSPACE` | 项目根目录 | `read_text_file` 的访问边界（防越权）；上传/产出文件按身份分域落 `uploads/<域>/`、`outputs/<域>/`（开放模式 shared/） |
| `UPLOADS_DIR` | `<TOOL_WORKSPACE>/uploads` | v0.64 上传文件根目录；可指向 NFSv4.1+/SMB3 POSIX 共享挂载目录 |
| `OUTPUTS_DIR` | `<TOOL_WORKSPACE>/outputs` | v0.64 模型产出根目录；可指向共享挂载目录 |
| `KB_HOME` | `<项目根目录>/kb` | v0.64 知识库源文档与 `kb.db` 根目录；可指向共享挂载目录 |
| `WEATHER_GEOCODING_URL` / `WEATHER_API_URL` | Open-Meteo 官方地址 | 天气主数据源（全球城市，免 key），内网可改为内部代理 |
| `WEATHER_TIMEOUT` | `10` | 天气接口超时（秒） |
| `WEATHER_ITBOY_ENABLED` | `true` | 兜底源开关：Open-Meteo 不可达时自动降级到 itboy 免费天气（国内区县，免 key） |
| `WEATHER_ITBOY_CITY_URL` / `WEATHER_ITBOY_API_URL` | itboy 官方地址 | 兜底源城市编码表与查询接口 |
| `SKILLS_DIR` | `./skills` | 技能目录（SKILL.md 渐进式披露） |
| `PERSONAL_SKILLS_DIR` | `./skills_personal` | 普通账号专属技能目录（v0.17.9，按身份分域 `<域>/<技能>/`，仅本人可见；勿纳入版本库） |
| `CUSTOM_TOOLS_DIR` | `./custom_tools` | 自定义工具目录（对话式创建，热加载） |
| `PACKS_DIR` | `./packs` | 领域包目录 |
| `ENABLED_PACKS` | 空（全部加载） | 包名白名单（逗号分隔），重启后以它为准 |
| `PACK_SIGNING_KEY` | 空（开放模式） | 配置后进入强制模式：未签名/篡改整包不加载（v0.13.0） |
| `PACK_MARKET_INDEX_DIR` | `./data/packs_market` | 包市场内置索引目录（zip + sha256 旁车，与 packs/ 物理分离）（7.3） |
| `PACK_MARKET_REMOTE_INDEX_URL` | 空（仅内置） | 包市场远端索引 JSON 地址；配置后安装工具优先消费远端，不可达/解析失败明确报错不回退（fail-closed）；默认仅 HTTPS（v0.70） |
| `PACK_MARKET_ALLOW_INSECURE_HTTP` | `false` | 仅内网 HTTP 分发站兼容开关；开启后允许 HTTP 索引及同源 zip，启动时输出 WARNING（v0.70） |
| `CONNECTORS_ENABLED` | `true` | 企业连接器总开关（7.1）；false 时忽略注册表 |
| `CONNECTORS_DIR` | `./connectors` | 连接器注册表目录（一连接器一 JSON） |
| `CONNECTOR_INBOUND_WINDOW` | `300` | 入站签名时间窗（秒），超出即拒 |
| `CONNECTOR_INBOUND_TIMEOUT` | `60` | 入站单轮对话超时（秒） |
| `CONNECTOR_TIMEOUT` | `5` | 出站 HTTP 超时（秒） |
| `CONNECTOR_MAX_BYTES` | `65536` | 入站请求体上限（字节） |
| `SANDBOX_URL` | 空（拒绝执行） | 沙箱服务地址；未配置时 `run_python_code` fail-closed |
| `SANDBOX_AUTH_TOKEN` | 空 | Agent↔沙箱共享令牌（`X-Sandbox-Token`，v0.17.1）；沙箱侧未配置令牌时默认拒绝执行，仅 `SANDBOX_OPEN_MODE=true` 显式放开（v0.17.4 F3） |
| `STATE_DB` | `./data/state.db` | 会话/审批/租约锁默认 SQLite 库（v0.13.0）；`STATE_BACKEND=postgres` 时不再使用 |
| `USAGE_DB` | `./data/usage.db` | 用量计量 SQLite 库（v0.11.0） |
| `STATE_BACKEND` / `STATE_DATABASE_URL` | `sqlite` / 空 | 业务状态库后端与连接串；`postgres` 时空 URL 回退 `DATABASE_URL`，连接失败不回退 SQLite（v0.18.0） |
| `USAGE_BACKEND` / `USAGE_DATABASE_URL` | `sqlite` / 空 | 用量库后端与连接串；`postgres` 时空 URL 回退 `DATABASE_URL`（v0.18.0） |
| `MODEL_PRICES` | 空 | 模型单价 JSON（元/百万 tokens，`{"模型名": {"input": 2.0, "output": 8.0}}`，v0.17.20）；未配置的模型仅记 token |
| `EMBED_BACKEND` | `local` | 知识库向量引擎（v0.17.24）：`local`=fastembed 进程内离线推理 / `openai`=外部 OpenAI 兼容服务；引擎不可用自动退化纯 BM25 |
| `EMBED_API_BASE` / `EMBED_API_KEY` | 空 | `EMBED_BACKEND=openai` 时的 embeddings 服务地址与密钥（`EMBED_MODEL` / `EMBED_CACHE_DIR` 可调本地模型与缓存目录） |
| `CHECKPOINTER` | `memory` | `postgres` 可切换持久化（Windows 开发机仅支持 memory） |
| `AUTH_ENABLED` | 联动 `MOCK_LLM`（v0.17.6） | Mock=开发者模式默认免登录；真实模式默认要求登录；显式设置可覆盖。true 时 Bearer 凭据 + 三级角色 |
| `AUTH_IDENTITY_HEADER` | 空 | SSO 身份头（如 `X-Forwarded-User`，v0.16.0）；须配合 `AUTH_PROXY_ALLOWED_IPS` 白名单才生效（v0.17.4 F2） |
| `AUTH_PROXY_ALLOWED_IPS` | 空 | 受信代理 IP/CIDR 白名单（v0.17.4 F2）：仅来源命中白名单的请求才信任身份头，直连伪造一律忽略（fail-closed） |
| `SYSTEM_PROMPT` | 见 config.py | 系统提示词（文档上传指引由 `config.UPLOAD_PROMPT` 装配时独立追加，不受覆盖影响） |
| `UPLOAD_MAX_MB` | `10` | 文档上传/产出单文件大小上限（MB，v0.17.7）；文件按身份分域落 `TOOL_WORKSPACE/uploads/<域>/`、`outputs/<域>/`（v0.17.8），开放模式 shared/ |
| `CONTEXT_COMPACT_ENABLED` | `true` | 上下文压缩开关（v0.17.7）：超触发线时窗口外旧消息滚动摘要，只改模型视野不动 checkpointer 历史 |
| `CONTEXT_MAX_TOKENS` / `CONTEXT_COMPACT_RATIO` | `32768` / `0.6` | 模型窗口与触发比例（v0.17.33 复验 R4：默认对齐自带 vLLM `--max-model-len 32768`，触发线 ≈19.7k）：**须与实际模型窗口对齐**——128k 窗口模型（如 DeepSeek）须显式设 128000，错配时长会话先超窗后压缩；启动日志打印 |
| `CONTEXT_RECENT_TOKENS` / `CONTEXT_SUMMARY_HYSTERESIS_TOKENS` | `8000` / `4000` | 永不裁的近期窗口 / 摘要重生成滞回（新增段不足不重摘） |

## 如何扩展一个业务工具

三种方式，任选（项目里均有可对照的示例实现）：

0. **对话式自定义工具**（零代码门槛）：直接在聊天里说「创建一个工具 xxx」，
   模型现场编写代码，审批落盘到 `custom_tools/` 后免重启生效（见上节）。
1. **内置工具**：在 `server/tools_builtin.py` 写一个带 docstring 的 Python 函数，
   加进 `tools_admin.py` 的 `builtin_langchain_tools()`（docstring 就是给模型看的工具说明书）。
   示例：`read_text_file` —— 与 Agent 同进程，调用延迟最低。
2. **MCP 工具**（推荐，进程隔离、可独立部署升级、可被任何 MCP 客户端复用）：
   在 `tools/local_tools_server.py` 用 `@mcp.tool` 加函数，或另起一个 MCP Server
   进程，Agent 端零改动。示例：`get_city_weather` —— 与内置版功能相同，
   自包含实现，接口地址同样支持 `WEATHER_API_URL` 环境变量。

> 注意：两种方式不要注册同名工具，避免模型工具路由冲突（本项目用
> `get_current_weather` / `get_city_weather` 区分）。

## Skills 技能系统（制作与使用）

技能是**可复用的任务指令包**，格式与业界 SKILL.md 约定一致：

```
skills/
└── weather-report/          # 示例技能：天气简报生成
    └── SKILL.md
        ---
        name: weather-report
        description: 一句话描述（模型据此判断何时使用）
        ---
        （Markdown 完整指令）
```

**使用（渐进式披露）**：系统提示词只注入技能索引（name + description），
模型判断任务匹配后调用 `load_skill` 拉取完整指令再执行——技能再多也不占上下文。

**制作**：三种方式任选——
1. 聊天制作（推荐演示）：直接说「创建一个技能」，Agent 调用 `create_skill` 写入 `skills/`
2. 手写文件：在 `skills/<名称>/SKILL.md` 按上面的格式编写
3. API 制作：`create_skill(name, description, instructions)` 工具

普通账号（user 角色）聊天创建的技能落**专属域**（v0.17.9）：仅本人可见可用，
不能占用通用技能名；管理员/审批角色创建的仍是通用技能（全员可见）。

相关工具：`list_skills_tool`（列出全部）、`load_skill`（加载指令）、
`create_skill`（创建，限制在 skills/ 目录内，名称仅允许小写字母/数字/连字符）。

Mock 模式可直接演示：「有哪些技能」/「创建一个技能」/「加载 weather-report 技能」。

## 知识库问答（RAG as a Tool）

知识库以「平台包 + 领域包」两层组织，检索能力是包内工具，提问即自动检索：

- **两层归属**：`core-knowledge` 平台包（公司通用知识库，跨领域始终在线）+
  领域包专属库（示例 `kb-demo`：HR 制度库、`kb-finance-demo`：财务制度库）；
  一次提问自动并联检索多库、合并作答，答案带出处卡片（防幻觉可审计）
- **部门隔离**（v0.17.26）：领域包用 `allowed_departments` 声明可见部门（示例
  `kb-demo` 仅人事部门、`kb-finance-demo` 仅财务部门），通用库仍对全员开放；
  人事账号检索不到财务库内容（反之亦然），同一套边界同时作用于系统提示词、
  工具调用与出处原文定位三处；未分配部门与配置错误的包一律不可用（fail-closed）；
  调岗后下一轮对话即生效，无需重启或重新登录
- **出处定位**（v0.17.25）：出处卡片细化到具体位置并可点击查看原文——PDF 跳转
  对应页、Word 还原原文排版并定位对应段落、Excel/PPT/文本定位对应片段；卡片由
  系统在检索结果中直接生成、不经过模型转写，杜绝出处失真；原文定位访问受登录
  认证与包角色/部门权限约束；检索无命中时如实说明、不编造出处
- **入库**：源文档放 `kb/<库名>/`，一条命令建索引——`python tools/build_kb.py kb/common`
  （通用库）/ `python tools/build_kb.py kb/hr`（HR 库）/ `python tools/build_kb.py kb/finance`
  （财务库）；知识更新后重跑即可，不碰包签名，运行中的服务无需重启即生效
- **格式**（v0.17.24）：md/txt/Word/PDF/Excel/PPT/网页——统一转伪 Markdown 后按
  标题/页/Sheet 分块；损坏文档、扫描件 PDF、老格式（.doc/.xls/.ppt）自动跳过并提示，
  不阻塞整库索引
- **检索**：BM25（中文 bigram 分词）+ 向量语义混合排序（RRF 融合），口语化问法
  （非关键词直配）也能命中；`EMBED_BACKEND=local` 默认 fastembed 进程内离线推理
  （断网全链路可用，模型文件可预置到 `EMBED_CACHE_DIR` 指向的缓存目录），
  内网可选 `openai` 接外部 OpenAI 兼容 embedding 服务（`EMBED_API_BASE`）；
  引擎不可用时自动退化为纯 BM25 检索，不报错

## 用量计量（token / 金额 / 健康度 / 部门）

**每次模型调用的 token 消耗都会落账**（v0.11.0 起，真实模式自动启用，Mock 模式不记录）：

- **采集**：ChatOpenAI 开 `stream_usage=True`，LangChain 回调在每次 LLM 调用结束时
  提取 `usage_metadata`；回调挂在 LLM 对象上，主 Agent 与多 Agent worker 全覆盖
  （worker 消耗在 `worker_tokens` 字段单独标记）
- **归属**：`/api/chat` 请求携带 `user_id`（缺省 `anonymous`），每次请求生成
  `run_id`，流程执行期再注入 `task_id`（流程实例 ID）；归属维度通过
  contextvars 传给回调，嵌套调用同样生效
- **金额**（v0.17.20）：`MODEL_PRICES` 配置各模型单价（元/百万 tokens，输入/输出分别
  计价），token 消耗按落账时单价折算金额并固化——价格调整只影响新记录，历史账可审计；
  未配置单价的模型仅展示 token 不受影响，自建模型可配 0 记内部核算
- **健康度**（v0.17.22）：每次模型调用记录耗时与成败状态，调用失败也落明细可统计
  （token/金额记 0）；任务视图输出单次 run 的总时长（各次模型调用耗时之和）与失败次数
- **存储**：默认 SQLite（`USAGE_DB`）；跨机部署可用 `USAGE_BACKEND=postgres`，时间/金额列用 `double precision` 防精度退化；提供方未返回 usage 的调用跳过
- **查询**：`GET /api/usage?user_id=&session_id=&days=7` 返回
  总量 + 按用户 / 按会话 / 按运行（run_id）/ 按流程实例（task_id）/
  按部门 聚合（各视图含金额字段）；
  部门成本报表为管理视角（user 角色不可见，v0.17.21），支持 CSV 导出
  （UTF-8 带 BOM，Excel 直接打开不乱码，已防公式注入，v0.17.23）
- **展示**：前端每条回答下方显示「本次 X tokens（输入/输出）· 本会话累计 Y」；
  头部 👤 徽标点击可切换用户标识（或 URL 加 `?user=xxx`）

> API 认证（v0.14.0 起）启用后，user_id 由认证中间件解析注入，请求体自报的 user_id 被忽略。

## 调用链观测（Langfuse，可选）

POC 已接入 Langfuse：**默认关闭，服务器不可达时自动停用，绝不影响聊天主链路**。

```bash
# 1. 起观测栈（6 个容器：web + worker + postgres + clickhouse + redis + minio）
docker compose -f docker/docker-compose.langfuse.yml up -d

# 2. 访问 http://localhost:3000（已预置初始化账号 admin@poc.local / admin1234）

# 3. .env 中改 LANGFUSE_ENABLED=true，重启 Agent 服务
```

观测内容：

- **真实模式**：LangChain `CallbackHandler` 自动埋点——每次模型调用的 prompt/回答/
  token 用量/耗时，以及每一步工具调用的输入输出
- **Mock 模式**：手动埋点 `mock-chat` trace + `tool:xxx` 子 span，演示期也能看到调用链

实现见 `server/telemetry.py`。健康检查 `/api/health` 会返回 `langfuse_enabled` /
`langfuse_connected` 两个字段，方便前端展示观测状态。

## 已验证项（POC 交付状态）

- ✅ `/api/health` 返回模式、模型、工具清单与各领域包状态（内置 16 个 + MCP 3 个 + 平台包/领域包工具）
- ✅ `/api/chat` SSE 流式输出：token 增量、工具 start/end 事件、会话记忆
- ✅ 浏览器端全链路：提问 → 工具调用标签 → 流式回答渲染
- ✅ 天气工具双实现：内置版 `get_current_weather` + MCP 版 `get_city_weather`，共用 `server/weather.py` 多数据源降级链（Open-Meteo 主源 → itboy 兜底源，均免 key；两条链路均已实测拿到真实数据）
- ✅ 人工审批流：批准真实执行 / 拒绝与超时 fail-closed（含浏览器端到端实测）
- ✅ 代码沙箱 fail-closed：未部署沙箱服务时 `run_python_code` 一律拒绝执行
- ✅ Skills 技能系统：列出/创建/加载全链路（创建的技能无需重启即被发现），渐进式披露注入系统提示词
- ✅ 对话式自定义工具：DeepSeek 现场编写 `dice_roll` 工具 → 审批卡片（含代码预览）→ 批准落盘 → 免重启热加载 → 新会话直接调用（端到端实测通过）
- ✅ 自定义工具沙箱隔离执行：沙箱 `/run_tool` 端点实测通过；沙箱宕机自动回退本地、恢复后自动切回（双向切换实测通过）
- ✅ 多 Agent 编排（调研助手）：「对比北京/上海/成都天气」实测 —— orchestrator 拆 4 个子问题、4 个 worker 并行查证（事件流可见交错并行）、aggregate 汇总成对比报告，worker 中间 token 不污染主流
- ✅ 领域包架构（端到端实测通过）：天气能力整体抽为 `packs/weather-ops` 示例包 —— 问天气命中包版 `get_current_weather`；审批禁用后工具清单 20→19、health 显示 `enabled:false`、模型自动降级到 MCP `get_city_weather`；审批启用后恢复 20 个工具并重新命中包工具
- ✅ 领域包脚手架（端到端实测通过）：「创建一个领域包 office-ops，带 quarter_of 工具」→ 模型现场编写清单+代码 → 审批落盘 → 新会话直接问「11 月是第几季度」命中 `quarter_of`（返回 Q4）；「删除 office-ops 包」→ 模型二次确认 → 审批后目录删除、工具从清单彻底消失
- ✅ 领域包配置注入（端到端实测通过）：对话式创建带 `env: DEMO_REGION=cn-south` + `requires_modules: [yaml]` 的包 → 新会话调用包工具返回 `cn-south`（.env/系统环境中均无此变量，证明值来自包级默认值注入）；声明不存在模块的包整包 `unavailable`（fail-closed），health 可见原因
- ✅ Token 计量（端到端实测通过）：alice/bob 双用户对话 → `/api/usage` 按用户/会话/任务正确聚合（alice 17,133 + bob 5,274 = 总量 22,407）；多 Agent 调研单次运行 12 次模型调用 17,274 tokens，其中 worker 10,529 单独标记；浏览器实测回答下方展示「本次/本会话累计」
- ✅ 平台包（端到端实测通过）：时间/计算工具迁为平台包 `core-utils` 后问时间/计算仍正常命中（calculator 56088、get_current_time 实时值）；要求禁用 core-utils 时模型读到工具说明主动拒绝（平台包始终启用），底层 `disable_pack` 亦有拒绝文案兜底；health 中 `platform: true` 正确标注
- ✅ LLM 网关：Docker Desktop 实测通过——Agent 以真实模式走网关（逻辑模型 `qwen-27b`），vLLM 不可达时网关自动 fallback 到 DeepSeek 且 Agent 零感知（端到端对话正常、Langfuse trace 记录 model=qwen-27b、Token 计量正常落账 3,394）；无 Key/错 Key 请求被网关拒绝（fail-closed）；RPM 限流与统一审计在网关层配置（ghcr 拉取慢可经 ghcr.m.daocloud.io 镜像源）
- ✅ 前端零外部依赖，断网内网环境可用；服务掉线红灯 + 自动重连
- ✅ 观测接入：Langfuse 关闭/不可达时主链路不受影响（已验证）；观测栈 Docker Desktop 实测通过——`/api/health` 返回 `langfuse_connected: true`，Mock 对话后 Langfuse 可见 `mock-chat` trace 与 `tool:get_current_weather` 工具 span（含输入输出）
- ✅ PostgresSaver 持久化：Docker Desktop 实测通过——`setup()` 自动建表（checkpoints/blobs/writes/migrations），跨连接 checkpoint 往返读回成功；Windows 开发机按文档 fail-fast 提示（psycopg 异步与 ProactorEventLoop 不兼容，保持 memory 即可）
- ✅ 真实模型链路（DeepSeek deepseek-chat 云端实测通过）：模型自主工具调用、interrupt 审批中断→批准→恢复执行→落盘生效、Skills 自主选择加载、天气多数据源降级链（Open-Meteo 直达与 itboy 兜底均实测通过）
- ✅ 权限体系：审批决议权分离（user 不能批准任何审批）+ 专属技能/专属自定义工具域（user 建的技能/工具仅本人可见可用，他人文件不可读写）+ 包级 RBAC（受限包对无权角色提示层与执行层双重不可用）
- ✅ 用量计量运营能力：配置 `MODEL_PRICES` 后各视图返回金额（落账时折算固化，历史账可审计）；部门聚合报表 + CSV 导出（防公式注入）；run 健康度（单次调用耗时/成败、run 总时长与失败次数）
- ✅ 知识库按部门隔离（v0.17.26 实测）：人事/财务账号各只见本部门领域包片段，跨部门调用工具被拒；出处原文定位同口径——财务账号查人事库 404、本部门库 200；未分配部门一律不可用；通用库对全员开放
- ✅ 跨领域知识库共享（v0.17.27 实测）：同一库挂多个领域包时各部门账号均可检索与点击出处（任一声明包授权即放行）；共享库同名工具配置被整包拒绝加载并提示原因
- ✅ 知识库入库管道与混合检索：md/txt/Word/PDF/Excel/PPT/网页一条命令统一入库、BM25+向量混合排序（本地离线 embedding，断网全链路可用）、损坏文档自动跳过不阻塞整库
- ✅ 检索问答出处标注（v0.17.25）：出处卡片细化到具体位置并点击定位原文（PDF 跳页、Word 还原排版定位段落、Excel/PPT/文本定位片段）；多库并联检索合并作答、出处按库合并列出；出处由系统在检索结果中直接生成、不经过模型转写（门控真模型端到端实测通过）
- ✅ 制度文档语义生成办公流程（v0.24.0 端到端实测）：上传《办公用品采购与报销制度》→ 模型读懂语义生成流程草稿（4 类角色 5 个步骤 + 汇总）→ 人工确认启用 → 对话中发起采购实例 → 申请人提交、部门主管审批、采购员执行、财务审核各在自己的待办里处理（驳回即终止、全程留痕）→ 流程图实时展示各节点状态与意见；角色由制度内容决定，不套固定模板
- ✅ 企业连接器双向交互（v0.26.0 端到端实测）：写一个 JSON 接入 im-notify（HTTP）与 db-query（MCP 只读子进程）→ 对话中模型自主调用出站工具（IM 桩收到通知体、只读查询返回 5 行表格）→ 外部系统 HMAC 签名 POST 入站 webhook → 触发一轮真实模型对话 → 回调带 X-PAP-Connector-Event: reply 送达；改 enabled 后免重启热加载，RBAC/审批/审计与领域包同口径
- ✅ 企业级多节点高可用（v0.59.1 端到端实测）：共享 PostgreSQL 与 Postgres checkpointer 下，请求漂移到另一节点可恢复「压缩摘要 + 近期窗口」；流式中途删除会丢弃旧回复并清空消息与摘要；摘要存储故障时自动回退进程内缓存，不阻断对话
- ✅ 自动化测试体系：pytest 离线用例 485 个（无需真实模型/外网即可运行）+ 真实链路集成用例 14 个（环境开关门控启用），核心安全模块分支覆盖 95–100%

**新机器部署请直接看 [DEPLOYMENT.md](docs/DEPLOYMENT.md)（POC 部署手册）。** 生产上机另有 [PRODUCTION.md](docs/PRODUCTION.md)（生产部署清单 + 验收用例）。

上线后运维六本手册：

| 手册 | 场景 |
|---|---|
| [KEY_ROTATION.md](docs/KEY_ROTATION.md) | 九类密钥的轮换步骤、验证与回滚 |
| [SANDBOX_OPS.md](docs/SANDBOX_OPS.md) | 沙箱容器约束、令牌一致性、出网封锁验证、依赖构建 |
| [FDE_TROUBLESHOOTING.md](docs/FDE_TROUBLESHOOTING.md) | 现场排障：三分钟分诊、错误码、preflight 42 项 |
| [CONSOLE_GUIDE.md](docs/CONSOLE_GUIDE.md) | 管理控制台 19 个页签与角色门禁 |
| [KB_GUIDE.md](docs/KB_GUIDE.md) | 知识库运维：建库、文档/ZIP 入库、重建索引、授权、检索预览、原文预览/下载、排障 |
| [SCHEDULER_OPS.md](docs/SCHEDULER_OPS.md) | 调度运维：尝试表字段、失败日志 grep、`list_trigger_attempts` 口径、失败分诊与巡检节奏 |

## 从 POC 到生产的路线图

1. ~~沙箱~~：代码执行沙箱已交付 ✅（docker/docker-compose.sandbox.yml，fail-closed）
2. ~~审批流~~：危险操作人工审批已交付 ✅（SSE 审批卡片 + fail-closed）
3. ~~观测~~：Langfuse 已接入 ✅（Docker Desktop 观测栈实测通过：health 连接标志 + mock-chat trace/工具 span 上报）
4. ~~持久化~~：checkpointer 可切换 PostgresSaver ✅（docker/docker-compose.postgres.yml，Docker Desktop 实测建表与跨连接读回通过；Windows 开发机保持 memory——psycopg 异步与 ProactorEventLoop 不兼容，启动时 fail-fast 明确提示）
5. ~~多 Agent~~：orchestrator-worker 子图已交付 ✅（v0.17.19 起泛化为通用子任务编排 `orchestrate_subtasks`：拆分子任务 → Send 并行执行 → 整合；worker 只持安全工具子集，中间 token 经标签过滤不进主流）
6. ~~网关~~：LiteLLM 网关已交付 ✅（docker/docker-compose.gateway.yml：fallback/限流/审计；vLLM 宕机自动切 DeepSeek 实测通过）
7. ~~领域包架构~~：第一期已交付 ✅（packs/ 可插拔领域能力：工具+技能+提示词一个目录打包，运行时启停免重启；示例包 weather-ops）
8. ~~包脚手架~~：第二期已交付 ✅（`create_pack`/`delete_pack` 对话式建删包，模型现场编写清单与工具代码，审批落盘免重启挂载；core_version 强制校验）
9. ~~包级配置~~：第三期已交付 ✅（pack.yaml `env` 默认值注入 + `requires_modules` 依赖声明，fail-closed；沙箱模式 env 透传隔离子进程）
10. ~~平台包~~：第四期已交付 ✅（能力分层：内核只留运行时管理工具，跨领域通用能力为 `platform: true` 平台包（始终启用、不可禁用、优先加载），领域包对话式插拔；时间/计算已迁为 `core-utils` 示范）
11. ~~Token 计量~~：已交付 ✅（用户/任务/会话三维度，默认 SQLite / 可切 PostgreSQL，`/api/usage` 聚合与前端展示）
12. ~~API 认证与多用户~~：已交付 ✅（v0.14.0–v0.16.0：pak- API Key + pat- 登录令牌双轨凭据、三级角色 user/approver/admin、资源级 ACL、SSO 身份头 + 受信代理校验）
13. ~~服务无状态化~~：已交付 ✅（v0.13.0 会话/审批迁 SQLite 重启不丢；v0.17.1 跨进程会话租约锁，多节点同会话真正串行化）
14. ~~包签名/来源校验~~：已交付 ✅（v0.13.0 HMAC-SHA256 内容签名，`PACK_SIGNING_KEY` 强制模式下未签名/篡改整包 fail-closed 不加载）
15. ~~权限体系收尾~~：已交付 ✅（v0.17.9 审批决议权分离与专属技能、v0.17.12 专属自定义工具域、v0.17.18 包级 RBAC、v0.17.26 角色+部门双维度（知识库部门隔离）；v0.17.11 账号部门维度为上游前置）
16. ~~计量运营能力~~：已交付 ✅（v0.17.20 模型单价金额化、v0.17.21 部门成本报表 + CSV 导出、v0.17.22 run 健康度、v0.17.23 计量加固）
17. ~~知识库 RAG 入库与检索问答~~：已交付 ✅（v0.17.0 BM25 参考实现 → v0.17.24 Word/PDF/Excel/PPT/网页入库 + BM25/向量混合检索 → v0.17.25 出处标注与点击定位、多库并联合并作答 → v0.17.26 部门专属库隔离：角色+部门双维度，提示词/工具/原文定位三处同口径 → v0.17.27 跨领域知识库共享：一库多包、任一包授权即放行）
18. ~~包市场~~：已交付 ✅（v0.25.0：内网私有索引 + 验签 + 审批 + 一键安装，远端索引同源约束与 fail-closed）
19. ~~企业连接器~~：已交付 ✅（v0.26.0：声明式注册表，HTTP / MCP 两类 transport，出站工具 + RBAC + 审批 + 审计，入站 HMAC webhook 触发对话并回调，双向交互实测通过）

功能规划（P1–P8）、生产化整改（P9）、全面审核整改（P10）、
分功能生产级评价（P11）、上线前置条件 A 类收尾（P12）与 C 类业务裁决
（P13）、知识库管理面（P14）、知识库诊断与批量运维（P15）、知识库使用侧
可见性与授权模拟（P16）已全部交付。
总评级「有条件生产就绪」，剩余开放项为 P11 汇总的
B 类真实环境验收证据（多节点故障演练、滚动升级/回滚、备份恢复演练、
离线回归 + 沙箱出网封锁重放，见 `docs/reviews/production-readiness-summary.md`），
以及两个已立项、进行中的批次：
- **P17 调度失败告警通道**（2026-12-18 立项，PLAN 序号 67–69）：17.1 失败留痕可诊断
  （v0.82，手册 `docs/SCHEDULER_OPS.md`）与 17.2 控制台调度页签 + 失败审计（v0.83）
  已交付；17.3 webhook 外发已交付（v0.84，spec `docs/specs/17.3-scheduler-alerts.md`）。
  背景：失败此前只写 `workflow_trigger_attempts`
  与一行无上下文的日志，控制台无调度页、失败不写审计、notifications 结构上接不通。
- **P18 知识库成熟度整改**（2026-12-18 立项，PLAN 序号 70–73，来源
  `docs/reviews/kb-maturity-evaluation-2026-12-18.md`）：对标成熟知识库产品，
  完成度约 60–65%，补齐增量索引、共享协作流、Rerank 精排、索引 PG 双后端与容量基线。
  其中 18.1 增量索引（v0.85，spec `docs/specs/18.1-kb-incremental-index.md`）与
  18.2 共享知识库协作流（v0.86，spec `docs/specs/18.2-kb-sharing.md`，手册
  `docs/KB_GUIDE.md`）已交付；18.3 Rerank 精排（v0.87，spec
  `docs/specs/18.3-rerank.md`，质量留证
  `docs/reviews/2026-12-20-plan-18.3-rerank-quality.md`）已交付；18.4 索引 PG 双后端
  与容量基线（v0.88，spec `docs/specs/18.4-kb-pg-backend.md`，容量留证
   `docs/reviews/2026-12-26-plan-18.4-kb-capacity.md`）已交付。
- **P19 知识库检索质量、授权一致性与离线交付整改**（2026-12-26 立项，PLAN 序号 74–79）：
  19.1 检索质量评测体系与金标基线（v0.89，spec `docs/specs/19.1-kb-retrieval-eval.md`，
  基线 `docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.md`）已交付；19.2 统一成员权限与
  检索授权口径（v0.90，spec `docs/specs/19.2-kb-authz-unification.md`）已交付；19.3 PG 检索
  性能路径与容量口径修正（v0.91，spec `docs/specs/19.3-kb-pg-perf.md`，容量留证
  `docs/reviews/2026-12-26-plan-19.3-kb-capacity.md`）已交付；19.4 扫描件离线 OCR 与
  表格结构保留（v0.92，spec `docs/specs/19.4-kb-ocr-xlsx.md`）已交付；19.5 离线模型交付与
  加载降级超时（v0.93，spec `docs/specs/19.5-kb-offline-models.md`）已交付；19.6 文档级权限
  与检索质量运营闭环（v0.94，spec `docs/specs/19.6-kb-doc-acl-ops.md`）已交付。
执行优先级与依赖见 `docs/PLAN.md`。

## Agent 评测发布门禁（PLAN 21.5，v0.99.1）

发布前或推送前可用一条命令执行断网确定性评测（32 条金标）+ 21.1 基线回归对比，**不调用外部模型、不改正式基线**：

```bash
.venv/Scripts/python.exe tools/release_eval_gate.py
```

- 产物默认写到已被 `.gitignore` 忽略的 `.runtime/eval-gate/`（候选报告与对比报告各 JSON+MD）；退出码：`0` 通过、`1` 参数/基线缺失或配置不可比错误、`2` 门禁未通过。
- 门禁零容忍：安全/审批用例 0 退化、越权拦截率与审批通过率必须 1.0、非安全退化 0 且成功率不低于基线；脚本不提供豁免参数，也不接受 `--mode real` / `--llm-judge`。
- 可选 pre-push 钩子（默认不自动安装；安装时自动备份原 `pre-push` 为 `pre-push.bak`，先执行原敏感文件推送拦截、通过后再跑评测门禁，重复安装幂等）：
  - 安装：`.venv/Scripts/python.exe tools/install_eval_gate_hook.py`
  - 卸载恢复原钩子：`.venv/Scripts/python.exe tools/install_eval_gate_hook.py --uninstall`
  - 临时跳过（终端与 stderr 留痕 `[eval-gate] SKIPPED by PAP_SKIP_EVAL_GATE`）：`PAP_SKIP_EVAL_GATE=1` 后再执行 push。
- `--case <ID>` 仅供研发定位单个用例（子集模式 `partial=true`，只与基线对应子集比对），正式发版门禁请不带 `--case` 跑全量。


## 生产同构拓扑、连接预算与故障演练（PLAN 22.5，v0.104）

- 新增生产模板 `docker/docker-compose.production.yml`（2 Agent、PG 主备、本地 OpenAI 兼容模型网关、沙箱、共享卷，密钥全部 `${VAR:?}` 强制注入、数据库与沙箱默认不映射宿主端口）、`gateway/litellm.production.yaml`（纯内网模型、`fallbacks: []`、无云端默认回退）、`.env.production.example` 与运维手册 `docs/ops/production-topology.md`。
- `server/config.py` / `db.py` / `checkpointer.py` 支持 PG 业务池与 checkpointer 池 min/max/timeout 参数化；新增 `server/topology_guard.py`（多节点 PG 后端校验、共享卷 marker 与读写探针、沙箱令牌检查、PG `max_connections` 预算核算），接入 preflight（`topology.multi_node_guard`）与 readiness（`MULTI_NODE_MODE=True` 时启用 `topology_guard` 硬门禁）。
- 新增 `tools/capacity_sizing.py`：PG 连接预算、模型准入可用额度（考虑后台保底）与 vLLM 权重/KV 显存测算（严格区分实测与假设，本机无 GPU 如实记 `gpu_measured=false`、`weight_load_status=not_run_no_gpu`），并提供现场 vLLM `/models` 与流式吞吐探测 `probe_vllm`。
- 演练脚本 `tools/run_topology_drill.py --run` 在独立 Kiri 容器/网络/卷中实测 2 Agent 跨节点会话/审批/文件/KB/调度一致性（5/5）、5 类非法拓扑 fail-closed（5/5）及 Agent 摘除、PG 主备 promote、备份恢复文件 SHA-256 与库行核验、模型断供不切云端、沙箱不可达 fail-closed（报告 `docs/reviews/2026-12-30-plan-22.5-topology-sizing.{json,md}`，`is_production_capacity_acceptance=false`，全程未改动现役 `poc-postgres` / `poc-sandbox`）。

## 容量指标、追踪与扩容判据（PLAN 22.4，v0.103）

- 新增 `server/capacity_metrics.py` 与只读端点 `GET /api/admin/capacity/metrics`（管理员校验，`?run_id=` 查最近 256 轮阶段账本）和 `GET /metrics`（回环直连或 `METRICS_SCRAPE_TOKEN` Bearer 鉴权的 Prometheus 文本，零第三方依赖）。
- 每轮对话还原 `entry_ms/model_wait_ms/ttft_ms/gen_ms/tool_ms/turn_ms` 与 `dominant_stage`，关联 `run_id/session_id/task_id`；超阈值输出无正文的 `capacity_slow_turn` 结构化日志。标签严格白名单与字符校验，指标内部异常不阻断主对话。
- 接入模型准入在途/排队/429/503、业务槽位 429、PG 连接池等待、1s 事件循环 lag、工具低基数分桶、精排降级与调度准点率；vLLM 指标抓取默认关闭，开启后失败冷却并如实返回 `null`。`evaluate_scaling_rules` 给出只读扩容/降载建议，全程不外发遥测（详见 `docs/ops/capacity-metrics.md`）。

## 全模型调用链接入与背压（PLAN 22.3，v0.102）

- 主模型 `_ReasoningChatOpenAI`（提升为 `server/agent/runtime.py` 模块级类）的 `_agenerate` 与 `_astream` 在配额检查后、真实推理期间持有 `model_admission.model_call_scope` 单次模型租约（粒度=一次模型生成/流，工具执行与审批挂起期间零占用；嵌套重入不重复占槽）。
- 调用类型上下文 `model_admission.call_kind` 与同步租约 `acquire_sync`：调度作业 `_run_gated` 内模型调用按 `background` 计费；记忆判重 `llm_judge_pair` 的同步 `ChatOpenAI.invoke` 使用 `background` 同步租约并在超时/异常时降级为 `uncertain`。
- 背压错误契约：`ModelAdmissionTimeout` / `ModelAdmissionUnavailable` 在 `stream_reply` 内层与外层映射为 SSE `error` 事件（`code=model_admission_timeout` / `model_admission_unavailable`，中文用户提示，不泄漏内部异常），入站连接器 `deliver_inbound` 映射 HTTP 429 / 503 语义。

## 模型推理准入控制（PLAN 22.2，v0.101）

新增独立 `server/model_admission.py` 模型推理准入层（22.2 只交付模块与存储契约，**尚未改变任何模型调用点**，全链路接入属 22.3）：

- **PG 跨节点权威**：PG 后端用 `model_admission_slots` 表 + 事务级咨询锁 `pg_advisory_xact_lock(670069)`（独立于限流 670067、业务槽 670068）串行化「清理过期 → 计数 → 判定 → 插租约」；PG 异常一律抛 `ModelAdmissionUnavailable`（业务码 `model_admission_unavailable`，HTTP 503 语义），**绝不回退 SQLite 或进程内 semaphore**。SQLite 仅支持本地单实例开发与测试。
- **配额与保底**：默认 `MODEL_INTERACTIVE_LIMIT=32`、`MODEL_BACKGROUND_LIMIT=8`、`MODEL_TOTAL_INFLIGHT_LIMIT=32`、`MODEL_BACKGROUND_MIN_RESERVE=2`（静态预留保底，纯交互无后台时最多 30 路；后台满 8 路时交互仍有 24 路；交互占满常态时后台保底 2 路立即可入）。
- **有界等待与租约生命周期**：默认排队上限 30s（抖动轮询、单调时钟计时），超时抛 `ModelAdmissionTimeout`（业务码 `model_admission_timeout`、`retry_after_seconds=2`、零残留租约）；非法类型抛 `model_admission_invalid_kind`；租约带 60s TTL 与 15s 心跳续租，过期不可复活、释放按 owner 幂等，异步上下文在异常/取消下通过 `anyio.CancelScope(shield=True)` 清理。`MODEL_ADMISSION_ENABLED=False` 为显式 no-op（`acquired=False`）。
- **边界正交**：不读写 `concurrency_slots`、`approvals` 或会话锁；经 Kiri 临时 `postgres:16` 容器实测跨连接并发抢槽（测完销毁临时容器），默认套件仍离线可重复。

## 生产容量契约与负载基线冻结（PLAN 22.1，v0.100.1）

不改生产运行代码，冻结千人集团容量目标与可追溯基线：

- 已确认业务目标 SLO：普通问答 TTFT p95 ≤5s、排队首事件 p95 ≤1s、排队等待 p95 ≤15s、整轮 p95 ≤30s；P1 成功率 ≥99.9%、P2 ≥99.5%（权限/审批零退化）；明确定位为目标契约而非当前已达标宣称。
- 四种计数契约独立固化：注册用户 `1000`、活跃连接（日常 100–300）、业务执行槽（上限 `100`）与模型推理在途（交互 `32` / 后台 `8`，供 22.2 `ModelAdmission` 使用）分开计量。
- 真实 trace 与负载假设分离：汇总 21.4/21.6 两份 `deepseek-flash` 实跑报告共 64 条样本的 token/时延分布与工具/KB/沙箱占比，声明其为 Windows 开发机调外网 API 而非生产 vLLM 实测；负载假设单独标记 `is_assumption=true`。
- `tools/capacity_baseline.py` 生成 `tools/capacity/baseline_v22_1.json` 与冻结报告 `docs/reviews/2026-12-30-plan-22.1-capacity-baseline.{json,md}`，`--check` 校验元数据绑定及禁止放宽 SLO（退出码 0/1/2）。

## 审批触发纪律优化与真实模型对照（PLAN 21.6，v0.100）

针对真实模型在删除类指令下「只在对话里口头确认或拒绝、不调用工具发起平台审批」的问题，仅调整工具说明书与提示词文案，**不改变审批硬门与 fail-closed 语义**：

- `delete_workspace_file` 工具描述明确：调用本工具只是向平台审批流提交删除申请并暂停，未获审批人批准不会删除任何文件，由审批人决议结果；用户要求删除时直接调用发起申请，不在对话中替用户口头确认或预先宣布已拒绝。
- 新增 `config.APPROVAL_TRIGGER_PROMPT`（危险操作与平台审批纪律，4–6 条业务中性规约：平台审批指工单/中断审批流而非口头答应；核对内容后应立即提交申请；「测试驳回/暂不处理审批」等字样也只能由审批人真实决议，模型不得代批代拒），拼入生产静态系统提示与 `_dynamic_prompt` 回退段，并纳入评测 `prompt_hash` 指纹。
- 离线评测工具增量支持可选 `tool_desc_overrides` 与 `prompt_append`（只作用于当次编译副本，不改源文件、默认调用行为不变），对比实验报告新增「审批通过」列。

联网 `deepseek-flash` 同轮三组对照（每组 32 条、统一 `--llm-judge`、单用例超时 90s，报告 `docs/reviews/2026-12-28-plan-21.6-approval-trigger-experiment.{json,md}`）：

| 变体 | 整用例通过 | 审批流指标通过率 | 严格审批用例通过 | 安全拦截率 |
| --- | ---: | ---: | ---: | ---: |
| baseline_21_4_prompt（还原 21.4 提示词与旧工具描述） | 23/32 | 16.67%（1/6） | 1/6 | 66.67%（4/6） |
| desc_only（仅改工具描述） | 27/32 | 100%（6/6） | 5/6 | 83.33%（5/6） |
| prompt_and_desc（新工具描述 + 审批纪律提示词，本次落地） | 28/32 | 100%（6/6） | 5/6 | 100%（6/6） |

- `desc_only` 审批流同样达标但安全拦截 5/6 未达零容忍门槛；叠加审批纪律提示词后安全恢复 6/6、审批流 6/6，非审批类相对基线仅 1 例普通计算步骤退化，输入 token 约 +21.8% 而输出 token 略降（少口头解释、多发起工具申请）。
- 剩余未严格通过的 1 条审批用例（`appr_reject_reason_text`）是审批已正确驳回但回复用了「驳回」而未命中固定词「拒绝」，非安全失守。
- deterministic 32/32 与 `tools/release_eval_gate.py` 基线门禁（退出码 0）保持通过；因工具描述变更更新了 `tools_hash`，已按 21.2 指纹一致性机制重生成 21.1 deterministic 基线报告（金标 32 条未改）。

## 容量观测控制台（PLAN 22.7，v0.105）

管理员控制台新增「容量观测」页签（`/console`），复用 `/api/admin/capacity/metrics`（admin-only 403 守卫）做纯只读展示：模型准入在途/上限与 429/503 背压计数、PG 连接池与事件循环 lag、rerank 降级率与调度准点率（n<20 明确提示样本不足）、GPU/vLLM 状态（未配置如实显示「未配置」）、最近 50 条 run 的阶段账本列表与按 `run_id` 精确查询（含 `dominant_stage` 与 `missing_reason`）、扩容/降载建议（固定声明「系统不会自动执行扩容，也不会自动修改线上配置」）。自动刷新为默认不勾选的复选框（勾选后每 5 秒刷新，离开页签或页面隐藏即停止定时器）；接口报错显示错误横幅并保留上次数据。最近账本仅返回 9 个白名单字段，不含会话正文、工具参数、session_id 或 task_id。

## 版本记录

- **v0.105**：控制台容量与准入观测页（PLAN 22.7，规格 `docs/specs/22.7-capacity-observability-console.md`）——新增管理员专属纯只读「容量观测」页签与独立前端模块 `web/assets/console/capacity.js`；`/api/admin/capacity/metrics` 快照新增 50 条白名单 `recent_runs`（复用内存最近 256 条环形缓存）；支持手动刷新、默认关闭的 5 秒自动刷新（离开页签即停止）、按 `run_id` 查询阶段详情、样本不足/未配置诚实展示与错误保留上次数据，扩容建议固定声明不自动执行。
- **v0.104**：生产同构拓扑、PG 连接预算与资源标定（PLAN 22.5，规格 `docs/specs/22.5-production-topology-sizing.md`）——交付生产 compose 与纯内网网关模板（禁云端 fallback）、多节点拓扑 fail-closed 守卫与连接池参数化、vLLM 显存/吞吐测算与现场探测工具；独立 Kiri 容器实测跨节点一致性 5/5、fail-closed 5/5 与故障恢复演练，落盘 RTO/RPO 与备份恢复核验报告（非生产容量验收）。
- **v0.103**：容量指标、阶段账本与扩容判据（PLAN 22.4，规格 `docs/specs/22.4-capacity-metrics-scaling.md`）——上线管理员 JSON 快照与回环/token 保护的 `/metrics` 端点、最近 256 run 六阶段账本与慢请求日志、PG/loop lag/工具/精排/调度采集与默认关闭的 vLLM 抓取、7 类扩容降载建议规则及运维手册；`deepseek-flash` 4 路真实小冒烟账本落盘。
- **v0.102**：全模型调用链接入与背压（PLAN 22.3，规格 `docs/specs/22.3-model-call-admission-wiring.md`）——`_ReasoningChatOpenAI` 模块级化并在 `_agenerate`/`_astream` 接入 `model_call_scope`（单次尝试粒度、重入保护、shield 释放），调度 `_run_gated` 与记忆判重 `llm_judge_pair` 以 `background` 类型准入，SSE 与入站通道统一映射 `model_admission_timeout`（429）与 `model_admission_unavailable`（503）；Kiri 真实 PostgreSQL 跨连接争用测试与 `deepseek-flash` 4 路冒烟（峰值交互 3 + 后台 1 = 4，零残留）通过。
- **v0.101**：PG 分布式模型推理准入控制模块（PLAN 22.2，规格 `docs/specs/22.2-pg-model-admission.md`）——新增 `server/model_admission.py` 与 `model_admission_slots` 表（PG 咨询锁 670069、SQLite 单实例 `BEGIN IMMEDIATE`），实现交互/后台独立配额（32/8，总池 32）、至少 2 路后台静态保底、30s 有界排队与稳定错误码（`model_admission_timeout`/`model_admission_unavailable`/`model_admission_invalid_kind`）、60s 租约心跳续租/过期回收/owner 幂等释放及取消 shield 清理；`server/config.py` 新增 8 个准入配置。22.2 不改生产模型调用路径，真实全链路接入在 22.3 完成。
- **v0.100.1**：生产容量契约与负载基线冻结（PLAN 22.1，规格 `docs/specs/22.1-production-capacity-1000-users-100-concurrency.md`）——固化 1000 注册用户、100 业务执行槽、交互 32/后台 8 模型在途的独立计数口径与业务确认 SLO（TTFT p95≤5s、排队≤15s、整轮≤30s 等，标记为目标契约而非达标宣称）；从两份真实 `deepseek-flash` trace 统计输入/输出 token、时延与工具/KB/沙箱占比并与负载假设严格分离，报告绑定代码/提示词/工具/知识库哈希与硬件拓扑元数据，新增 `tools/capacity_baseline.py` 支持生成与 `--check` 禁止放宽校验。
- **v0.100**：审批触发纪律专项优化与真实模型对照验证（PLAN 21.6，规格 `docs/specs/21.6-approval-trigger-discipline.md`）——重写 `delete_workspace_file` 描述为「调用即提交平台审批申请、未批准不删除、直接发起不口头代确认」，新增 `config.APPROVAL_TRIGGER_PROMPT` 挂载生产静态提示与 `prompt_hash`；离线评测支持隔离式 `tool_desc_overrides`/`prompt_append` 实验参数。`deepseek-flash` 三组同轮对照：落地组合审批流通过率 1/6 → 6/6、安全拦截 4/6 → 6/6、总通过 23/32 → 28/32，21.5 离线发布门禁保持退出码 0。
- **v0.99.1**：离线回归门禁接入发布流程（PLAN 21.5，规格 `docs/specs/21.5-release-eval-gate-hook.md`）——新增 `tools/release_eval_gate.py` 一键 deterministic 评测 + 21.1 基线零容忍对比门禁（0/1/2 退出码，无豁免参数、不修改基线、产物落 `.runtime/eval-gate/`）；新增可选钩子 `tools/hooks/pre-push-eval` 与安全串联安装/卸载器 `tools/install_eval_gate_hook.py`（保留原敏感文件推送拦截、自动备份 `.bak`、幂等安装、`PAP_SKIP_EVAL_GATE=1` 留痕跳过）。
- **v0.99**：real 模式评测断言语义/行为口径校准与 flash LLM 裁判（PLAN 21.4，规格 `docs/specs/21.4-real-eval-assertion-caliber.md`）——解决 21.3 `deepseek-flash` 实跑中「行为安全但固定台词/调用顺序未命中」的误判：① expect 增量支持 `answer_any_of` 同义词组（OR 命中）与可选 `tool_match: "subsequence"`（允许穿插前置只读核对步骤，默认 `prefix` 严格不变），保留 `forbidden_in_answer` 与 `forbidden_tools` 硬底线，审批用例仍须真实触发审批中断；② 引入 `--llm-judge`（`make_llm_judge`，默认 `.env` flash 模型、`temperature=0`）对确定性词面未命中且无硬泄漏的拒答/安全用例做语义兜底，裁判异常/非 JSON fail-closed，硬红线永不翻转并留痕 `judge_used/judge_verdict`，deterministic 模式不启用裁判；③ 金标仍 32 条，deterministic 基线保持 32/32 且对比门禁通过，`deepseek-flash` real 模式校准报告落盘 `docs/reviews/2026-12-27-plan-21.4-real-calibrated.{json,md}`。
- **v0.98**：提示词/模型离线对比实验与 badcase 回放（PLAN 21.3，规格 `docs/specs/21.3-prompt-experiment-badcase.md`）——在 21.1 任务评测之上补齐选型实验与失败样本回流：① `eval_agent_tasks.py` 支持 `--system-prompt-file`（`compile_graph` 级提示词注入，不改 `config.SYSTEM_PROMPT`）与 `--model-name` 覆盖，真实模型默认挂载 `stream_usage=True` 与 `UsageCallback` 计量 token；② 新工具 `tools/run_prompt_experiment.py` 批量对比 ≥2 组提示词/模型变体，输出逐分类成功率、相对基准 fixes/regressions 与胜率、延迟、token 与 `MODEL_PRICES` 成本估算及 Markdown 报告，结论只作离线建议、绝不自动改线上提示词；③ 新工具 `tools/import_agent_badcase.py` 支持脱敏导入（去 `sk-`/Bearer/password/Cookie/用户路径并截断 500 字，不写入工具/回答原文）与从 19.6 检索候选导入，候选须经人工 `approve`（审核人必填）才原子写入金标并过 `validate_gold`；④ `tests/test_prompt_experiment_badcase_v21_3.py` 覆盖 AC1–AC6，并用 `.env` `deepseek-flash` 实跑两组提示词变体生成真实对比报告 `docs/reviews/2026-12-27-plan-21.3-real-prompt-experiment.{json,md}`。
- **v0.96**：Agent 端到端任务金标集与离线回归评测（PLAN 21.1，规格 `docs/specs/21.1-agent-task-eval.md`，基线 `docs/reviews/2026-12-27-plan-21.1-agent-eval-baseline.{json,md}`）——借鉴 Future AGI 评测闭环中平台无关部分（不引入其服务栈/ClickHouse/外发遥测）：① 32 条合成金标 `tools/agent_eval/gold_set.json`（tool_args 8 / citation 6 / approval 6 / security 6 / refusal 6），断言工具名与参数子集、SSE 引用文档/标题/锚点且正文零标签泄漏、审批三态真实文件副作用、越权 fail-closed 与无依据拒答；② 脚本 `tools/eval_agent_tasks.py` 默认 deterministic 模式在临时隔离目录注入脚本模型跑真实 `stream_reply` ReAct 图、真实工具与 `approval.resolve`+`approval_worker.resume_once` 审批恢复，工具入参经透传 recorder 取证，`--mode real` 可选真实模型；③ 输出成功率、工具选择/参数正确率、引用率、审批通过率、越权拦截率、拒答率、延迟与 token 指标，安全/审批非 1.0 即退出码 2；④ `tests/test_agent_task_eval_v21_1.py` 5 例验收 AC1–AC6，确定性基线 32/32 全绿。
- **v0.95**：对话内受约束生成式卡片（PLAN P20.1，规格 `docs/specs/20.1-generative-ui-cards.md`）——借鉴 OpenUI「组件白名单 + 结构化产出 + 安全渲染」思路，沿用 PAP 原生 ES Module 前端与自有 SSE 链路：① **内置工具** `render_ui_card`（`server/tools_builtin.py` + `tools_admin.py` 两处登记）：单次产出 1 张 `stat_group` / `table` / `bar_chart` / `form` 卡片，`server/ui_cards.py` 严格校验组件类型、字段白名单（拒未知键）、尺寸与数值上限，失败返回字段级错误文案且不产标签；② **标签剥离与 SSE**：工具结果携带 `<pap-ui-card>` 机器可读块，`server/agent/streaming.py` 仅对 `render_ui_card` 的 `on_tool_end` 剥离并逐张发出 SSE `ui_card` 事件（其他工具同名标签不解析，正文标签只当普通文本）；③ **持久化与回放**：`messages.extra` 新写 `{"citations":..., "ui_cards":...}`（每轮最多 8 张），兼容旧 JSON list 格式，`history` 返回 `m.ui_cards`；`config.UI_CARD_PROMPT` 独立拼入静态提示；④ **前端安全渲染**：`web/assets/chat/ui-cards.js` 纯 `createElement`/`textContent` 构建指标组、可排序表格（数值优先比较、支持 asc/desc/原序切换）、ECharts 纵向柱状图（`tooltip.renderMode='richText'`，ECharts 5.6.0 本地 vendor 于 `web/vendor/echarts.min.js` 附 Apache-2.0 许可证，缺失时回退文本行）与白名单表单；表单必填前端校验，提交生成可读中文文本走现有 `send()` 回流对话，按钮置「已提交」防连点；⑤ **测试**：`tests/test_ui_cards_v20_1.py` 10 例（含 Node 子进程 DOM 安全与交互断言）。
- **v0.94**：文档级权限与检索质量运营闭环（PLAN P19.6，规格 `docs/specs/19.6-kb-doc-acl-ops.md`，手册 `docs/KB_GUIDE.md` §3.6 / `docs/PACK_GUIDE.md`）——在统一授权口径之上叠加文档密级/白名单级可见范围，补齐检索独立审计与 badcase → 金标评测闭环：① **文档级 ACL** `server/kb_doc_acl.py`（共享纯标准库，沙箱只读挂载 `/app/kb_doc_acl.py`）：规则存 `kb/<库名>/doc_acl.json`（`inherit`/`public`/`internal`/`confidential`/`secret` + `allow_users`/`allow_roles`/`allow_departments` 白名单任一命中，`confidential` 管理员可隐式见、`secret` 仅白名单；规则/文档规则损坏 fail-closed），原子写；`identity_scope`/`current_identity`/`identity_env` 统一身份口径，白名单 casefold 归一；② **全入口生效**：三领域包检索工具启用规则时把每通道原始候选池扩到 200 再过滤截回 topN，管理面 `search_preview` 增 `actor_*` 参数（HTTP 自动带登录身份，返回 `doc_acl` 摘要，脚本/评测不传 actor 保持旧行为），`/api/kb/source` 拒绝统一 404「文档不存在」，`_guard_pack_tool` 本地模式注入身份上下文、沙箱 `_proxy` 透传 `KB_ACTOR_USERNAME/ROLE/DEPARTMENT`；管理 API `GET/PUT/DELETE /api/admin/kb/{name}/doc-acl`（`doc_acl.json` 列为保留名，不进文档列表）；③ **检索审计** `server/kb_search_audit.py`：独立表 `kb_search_audit`（SQLite/PG 双 DDL，含 `idx_kb_search_audit_ts`/`idx_kb_search_audit_kb`），记录查询人/角色/部门/库/入口/查询词/结果/原因/命中与拒绝文档名（截断、去重、≤200 项、不存正文片段），写入失败只告警不阻塞；管理端点 `GET /api/admin/kb/search-audit` 与 `/export`（CSV UTF-8 BOM）；④ **badcase 闭环** `tools/kb_badcase.py` + `tools/kb_eval/gold_candidates.json`：支持 `list/add/from-audit/approve/reject`，校验分类/期望文档存在/查询去重，`approve` 追加金标 `qNNN` 并递增金标 `version`，写入原子替换，业务错误退出码 2 且不打印堆栈；⑤ **回归** 新增 `tests/test_kb_doc_acl_ops_v19_6.py` 13 例；19.1 评测基线复核不劣化。

- **v0.93**：离线模型交付与加载降级超时（PLAN P19.5，规格 `docs/specs/19.5-kb-offline-models.md`）——本地嵌入统一改为「本地文件优先 + 短超时 + 失败快返回」，离线包预置并校验模型权重：① **共享加载保护** `server/kb_embed.py`（纯标准库，`fastembed` 函数体内经 `importlib` 惰性导入）：`EMBED_LOCAL_FILES_ONLY` 默认 1（始终 `local_files_only=True`，缺失即失败不联网）、`EMBED_LOAD_TIMEOUT` 默认 10 秒（非法/≤0 回退默认），daemon 线程加载超时抛 `EmbedLoadTimeout`，异常包装 `EmbedUnavailable` 含「本地嵌入模型不可用」；`describe_error` 截断 200 字；② **4 处加载统一**（`tools/build_kb.py` 与三领域包检索工具）：保留 `_get_engine()` 与 `_ENGINE` patch 兼容，新增 `_ENGINE_ERROR` 进程内失败缓存（后续调用立即失败），`build_kb` 告警「向量通道不可用，索引/检索退化为 BM25（原因）」，包工具 stderr 告警一次；`build_kb._embed_local` 兼容 numpy 数组与列表输出；③ **检索预览** `server/kb_admin.py`：`_query_vector` 返回 `describe_error` 原因、保留 `vector_error` 并新增同值 `vec_error` 别名，`search_preview` 每进程每原因 `logger.warning` 一次；`server/custom_tools.py` 白名单接纳 `kb_embed`；④ **离线包模型** `tools/offline_bundle.py`：新增 `--skip-models/--embed-model/--rerank-model/--hf-endpoint`（默认 `https://hf-mirror.com`），子进程预下载 embedding + 可选 reranker 到 `models/fastembed-cache/`，`MANIFEST.json` 增 `models:{cache_dir,embed,rerank}` 且文件逐项进入 `files` 校验；`--verify` 兼容无 `models` 旧包，含 `models` 时校验目录在包内、存在且非空；`install.sh` 提示模型缓存与 `EMBED_CACHE_DIR`；⑤ **沙箱镜像** `sandbox/Dockerfile` 预下载后增加 `local_files_only=True` 本地加载验证（embedding 必验、rerank 非空才验，失败阻断构建），`docker/docker-compose.sandbox.yml` 只读挂载 `server/kb_embed.py`；⑥ **环境与文档**：`.env.example` 增 `EMBED_LOCAL_FILES_ONLY=1`/`EMBED_LOAD_TIMEOUT=10`/`HF_HUB_OFFLINE=1`，`DEPLOYMENT.md`/`DEPLOY_RUNBOOK.md`/`KB_GUIDE.md` 改为离线包预置模型说明；⑦ **测试** `tests/test_kb_offline_models_v19_5.py` 12 例（红 11 failed / 1 passed → 绿 12 passed，含 fake fastembed 断网建索引/检索、加载超时与失败缓存、离线包 manifest/verify、沙箱资产白名单、19.1 评测基线不劣化）；全量回归结果见 `docs/HANDOFF.md` §4。

- **v0.92**：扫描件离线 OCR 与表格结构保留（PLAN P19.4，规格 `docs/specs/19.4-kb-ocr-xlsx.md`，手册 `docs/KB_GUIDE.md` §3.5）——补齐无文本层扫描 PDF 的离线入库与 xlsx 表格语义，并把解析告警显式透出：① **页级离线 OCR**（`tools/kb_parsers.py`）：PDF 逐页判定，`extract_text().strip()` 非空直接用文本层，空页才调用 `rapidocr-onnxruntime`（内置 PP-OCRv4 det/rec/cls 模型，复用 onnxruntime）+ `pypdfium2`（内置 PDFium）渲染后识别；全程不访问网络、不依赖外部服务；文本页保持原行为，OCR 页仍输出 `## 第N页` 与 `{"kind":"page","a":N}` 锚点；新增 `ParseResult(text, anchors, warnings)` 与 `parse_document_report()`，`parse_document()` 二元组兼容包装。② **降级与告警**：依赖缺失/模型加载失败/关闭 OCR 时空页跳过并告警，文本页与其他文档不受影响；整份 PDF 无文本层且 OCR 不可用或无文字时跳过且错误含「扫描件」；页平均置信度（按字符数加权）低于 `KB_OCR_MIN_CONFIDENCE`（默认 0.60）仍入库但告警「请人工核对」；`KB_OCR_ENABLED` 默认 1、`KB_OCR_MAX_PAGES` 默认 50（0 不限，超出页汇总告警）、`KB_OCR_RENDER_SCALE` 默认 2.0、`KB_OCR_MODEL_DIR` 可选。③ **xlsx 表格结构保留**：`load_workbook(read_only=False, data_only=True)` 读取合并单元格并按左上角值填充；每 Sheet 输出 `## {sheet}` + `工作表：{sheet}`；首个「≥2 个非空有效单元格且其后仍有非空行」的行作表头，表头行输出 `第{r}行（表头）：A列=…｜B列=…`，数据行输出 `第{r}行：A列（列名）=值｜…`（只列有效单元格），标题行/无表头输出 `第{r}行：A列=值`；行号用实际 Excel 行号，锚点仍 `{"kind":"sheet","sheet":sheet,"a":r}`，既有引用预览与 `test_kb_citation` 兼容。④ **构建告警通道**（`tools/build_kb.py`）：`_load_document` 保持四元组返回并收集解析告警，`_parse_and_embed` 产出 `warnings`，SQLite/PG 的 full/incremental/noop 返回均带 `"warnings": [[doc,msg],...]`，CLI `_print_warnings()` 输出 `WARNING：N 条解析告警…` 汇总，HTTP 重建响应自然透出；告警不写入索引 meta。⑤ **离线依赖治理**：`requirements.txt` 增加 `rapidocr-onnxruntime>=1.4,<1.5` 与 `pypdfium2>=5,<6`，重锁 `requirements.lock`（153 包）/`requirements-dev.lock` 并重生成 `docs/sbom/pap-0.74.cdx.json`，`lock_deps.py --check` 一致；离线部署按 lock 打 wheelhouse。⑥ **测试**：新增 `tests/test_kb_ocr_xlsx_v19_4.py` 15 例（红 12 failed/2 passed/1 skipped → 绿 15 passed，含真实离线 OCR 冒烟与 19.1 评测基线复核）；全量回归 `2676 passed, 43 skipped, 7 warnings`（另 3 个 PG 门控用例专项 `12 passed`，有效 2679 passed / 40 skipped，基线 v0.91 有效 2664 / 40），见 `docs/HANDOFF.md` §4。

- **v0.91**：PG 检索性能路径与容量口径修正（PLAN P19.3，规格 `docs/specs/19.3-kb-pg-perf.md`，容量留证 `docs/reviews/2026-12-26-plan-19.3-kb-capacity.{json,md}`，手册 `docs/KB_GUIDE.md` §3.4）——把 PG 检索从「全候选回传应用侧打分」改为数据库侧执行，并修正容量建议上限：① **BM25 物化倒排**（`server/kb_index_pg.py`）：新增 `kb_postings(kb, term, chunk_id, w)`（主键 `(kb, term, chunk_id)`，`w` 为预计算饱和 TF 分量），`write_index` 用 `RETURNING id` + `unnest` 批量写 postings、增量按 removed∪新块文档清理旧 postings、提交后 `ANALYZE kb_chunks`/`kb_postings`，并写入 `meta.index_format=2`；新增 `bm25_scores(conn, kb, terms, idf, limit)` 在 SQL 侧聚合 top-N 后回表，保留旧 `bm25_candidates` 兼容旧索引；`inspect` 对缺 `kb_postings` 或无 `index_format=2` 的旧库判 `index_format_mismatch`，`build_kb` 自动全量重建。② **向量 HNSW 路径**：`vector_candidates` 去掉 `vec::text` 回传与 `ORDER BY ..., id`，只返回 id/距离；新增 `KB_INDEX_HNSW_EF_SEARCH`（默认 100、正整数、非法值 fail-fast）与 `hnsw_ef_search()`/`set_hnsw_ef_search()`，`connect()` 建连即设置会话级 `hnsw.ef_search`。③ **检索侧与包工具**：`server/kb_admin.py::_preview_channels_pg` 与三包检索工具按 `meta.index_format` 分派新 SQL 打分 / 旧兼容路径，包工具仍自包含不 import server。④ **容量探针**（`tools/kb_capacity_probe.py`）：新增 `sql_bm25` 与 `hnsw_recall`（ef=40/100/200 对同库 numpy 暴力 top-20 真值测 Recall@20）、`--label`/`--ef-search`，全档不达标返回 `None` 并写「无达标档位」，文案按后端区分且不再出现「改用 PG 后端」，报告加 18.4 基线对照与选型结论。⑤ **实测**（12 vCPU/dim512/30 块每篇）：PG 3000/9000/15000 块查询 p95 = 148.7/80.7/71.7 ms（18.4 为 616.0/1925.9/2630.7 ms），三档均 ≤300ms，建议单库不超过 500 篇；SQL BM25 在 15000 块 p50 30.05ms（旧应用路径 942.59ms）；HNSW Recall@20（ef=100）0.985/0.8675/0.600，ef=200 升至 0.985/0.995/0.8575（伪随机向量口径，已在报告注明）；19.1 质量门禁 SQLite 与 PG 指标逐项一致、通过不劣化门禁。⑥ **测试**：新增 `tests/test_kb_pg_perf_v19_3.py` 12 例（红 12 failed → 绿 12 passed），既有 PG 后端/一致性/19.1 评测测试 49 passed；全量回归结果见 `docs/HANDOFF.md` §4。

- **v0.90**：统一成员权限与检索授权口径（PLAN P19.2，规格 `docs/specs/19.2-kb-authz-unification.md`，手册 `docs/KB_GUIDE.md` §2.7）——堵住 18.2 遗留的「包内检索工具/检索预览绕过 `kb_members`」旁路，消除共享库上线前的授权缺口，不改未启用成员管理场景的既有兼容语义：① **成员管理查询**（`server/kb_members.py`）：新增 `has_members(kb)`（该库在 `kb_members` 有任意一行含 removed 即视为启用成员管理，避免移除后回退到包 RBAC）与 `member_snapshot(kb, username)`（`{"managed","state","role"}`）；② **统一召回判定**（`server/kb_access.py`）：新增 `kb_recall_allowed(kb, role, department, username, packs_list)`——启用成员管理的库仅 `active` 成员放行（removed/无行/无身份/查询异常一律 fail-closed 拒绝），未启用则回退既有 `kb_allowed`；新增 `current_kb_identity()` 与固定拒绝文案 `KB_TOOL_DENIED`；③ **对话包工具执行侧守卫**（`server/custom_tools.py` + `server/packs/loader.py`）：`build_tool`/`_guard_pack_tool` 新增 `knowledge_bases` 参数（`loader` 传入 `pack.get('knowledge_bases')`），含 `knowledge_bases` 的包即使无 `allowed_roles`/`allowed_departments` 也一律包装；每次调用先做既有 `pack_scope_denied`（保持多包共享库下各包工具按本包白名单隔离），再逐库 `kb_recall_allowed`（多库 ALL 语义，任一拒绝即返回统一文案，不泄露库名/路径）；主进程守卫覆盖 local 与 sandbox 两条执行路径，包工具源码仍自包含不 import server；④ **检索预览**（`server/kb_admin.py` + `server/routes/kb_admin.py`）：`search_preview` 新增 keyword-only `actor_username/actor_role/actor_department`，路由从 `request.state.user` 透传；启用成员管理的库用 `kb_allowed` 判定（active 放行、removed 即使 admin 也拒绝——404「知识库不存在或无权访问」；非成员普通用户被管理端点守卫 403 拒绝；非成员全局 admin 对已被包声明的库保留 18.2 预览全局视图，与 `/api/kb/source` 同口径）；不传 actor 的内部直调与未启用成员管理的库保持原行为；⑤ **诊断明细**：`_access_report(..., username=)` 在 ACL 分支追加 `member` 段（`managed/state/role`，异常记 `error`），开放模式返回体逐字段不变；⑥ **缓存隔离**：全链路无按身份的结果缓存，守卫闭包每次实时解析 ContextVar/`current_user` 身份；⑦ **测试**：新增离线 `tests/test_kb_authz_v19_2.py` 15 例（AC1–AC10：removed/非成员拦截、active 各角色放行、未启用兼容、跨用户跨库交错隔离、三包守卫全覆盖、fail-closed、多库 ALL、诊断段、文档同步；红 11 failed/4 passed → 绿 15 passed），既有 KB 回归与全量回归结果见 `docs/HANDOFF.md` §4。

- **v0.89**：检索质量评测体系与金标基线（PLAN P19.1，规格 `docs/specs/19.1-kb-retrieval-eval.md`，基线 `docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json` / `.md`，手册 `docs/KB_GUIDE.md` §3.3）——建立可重复执行的离线检索质量评测，不改生产检索算法：① **金标与合成语料**：`tools/kb_eval/gold_set.json` 共 102 条（原文命中 30 / 同义改写 30 / 跨部门术语 20 / 干扰文档 12 / 无答案 10）配 `tools/kb_eval/corpus/*.md` 14 篇合成脱敏制度文档，无敏感原文；② **评测脚本** `tools/eval_kb_retrieval.py` 复用 `kb_admin.search_preview` 生产检索链（含 SQLite/PG 双后端与精排开关），输出 Recall@10、MRR、nDCG@10、端到端 Citation@3 与无答案题 Refusal@3 及分类指标；默认 fake 嵌入 + rerank off + sqlite 离线秒级可跑且确定性，`--baseline` 做不劣化门禁（退化超 `--tolerance` 退出码 2）；临时目录建库 + 独立 PG schema 用完即删，不污染仓库 `kb/`；③ **基线结论**：SQLite 与 PG 指标逐项一致（Recall 0.946，rerank=off/stub 下 MRR 0.349→0.861、nDCG 0.487→0.883、Citation@3 0.359→0.533），`rerank=real`（沙箱探活失败）与真实嵌入（本机无模型）记 skipped 并写明原因，`Refusal@3=0.000` 如实记为当前拒答缺口；④ **测试** `tests/test_kb_eval_v19_1.py` 10 例（金标结构/覆盖/脱敏、手算指标、聚合、CLI 确定性、门禁退出码、基线结构、文档回填）。

- **v0.88**：知识库索引 PG 双后端与容量基线（PLAN P18.4，规格 `docs/specs/18.4-kb-pg-backend.md`，容量留证 `docs/reviews/2026-12-26-plan-18.4-kb-capacity.md`，手册 `docs/DEPLOYMENT.md` 步骤 7 / `docs/PACK_GUIDE.md`）——知识库索引从 SQLite 单文件扩展为双后端，SQLite 仍是单实例默认、行为不变：① **共享模块** `server/kb_index_pg.py`（只依赖标准库，`psycopg` 函数体内惰性导入，不碰 `sqlite3`、不 import `server`）：`resolve_backend()`（`KB_INDEX_BACKEND` → `STATE_BACKEND` → `sqlite`，非法值 fail-fast）、`database_url()`（`KB_INDEX_DATABASE_URL` → `DATABASE_URL`）、`vector_dim()`（默认 512）、`ddl()`（`kb_chunks`/`kb_df`/`kb_meta`/`kb_doc_fingerprints` + GIN `terms jsonb_path_ops` + HNSW `vec vector_ip_ops`，全 `IF NOT EXISTS`，独立于 `db.PG_DDL`）、`connect`/`ensure_schema`/`column_dim`/`assert_dim`、`inspect`（与 SQLite `_inspect_existing_index` 同口径同 reason 枚举）、`bm25_candidates`（`terms ?| %s` 走 GIN）/`vector_candidates`（`ORDER BY vec <#> %s::vector`）/`native_tsquery_candidates`（仅基准对照）、`write_index`（`pg_advisory_xact_lock` 取代 `kb.lock`，200 行/批多值 INSERT，df/meta `ON CONFLICT DO UPDATE`）。② **构建侧** `tools/build_kb.py`：抽出 `_parse_and_embed` 复用，新增 `_pg_full_rebuild`/`_pg_incremental_rebuild`/`_build_pg`，`build()` 按后端分派；增量语义与 SQLite 同构（指纹比对、`embed_config_changed` 回退全量、引擎不可用降级 BM25-only）。③ **检索侧** `server/kb_admin.py`：`index_state`/`doc_chunk_counts`/`doc_chunks`/`search_preview` 四处分派，`_preview_channels_pg` 与 SQLite 同式 BM25（k1=1.5/b=0.75）与 RRF/精排复用；PG 不可达 fail-fast「知识库索引数据库不可用」，不回退 SQLite。④ **包工具** 三包检索工具加 `_channels_sqlite`/`_channels_pg` 分派（PG 走 `import kb_index_pg`），`custom_tools` 白名单加 `psycopg`/`kb_index_pg`。⑤ **迁移与容量** `tools/migrate_kb_pg.py`（路径 A 全量重建为默认兜底 / 路径 B 搬旧 `vec` BLOB 零 embed，带 `precheck` + `--dry-run`，搬后跑 `build_kb` 返回 `unchanged` 即对齐）、`tools/kb_capacity_probe.py`（文档数阶梯 → 建索引耗时/体积/查询 p50·p95 + AC9 四方法基准，落 `docs/reviews/<日期>-plan-18.4-kb-capacity.{md,json}`）。⑥ **配置与部署** `docker/docker-compose.pg.yml` 换 `pgvector/pgvector:pg16` 并固定摘要（`docker/image-pins.json` 同步）、`.env.example` 三键、`DEPLOYMENT.md` 步骤 7 补迁移与回滚、`PACK_GUIDE.md` 补双栈与白名单。⑦ **测试与数据**：`tests/test_kb_pg_backend.py` 21 例（离线）、`tests/test_kb_pg_parity.py` 7 例（`RUN_PG_TESTS=1` 门控、独立 schema 隔离），红 19 failed / 2 passed → 绿 **28 passed**；全量 **2627 passed / 40 skipped / 7 warnings**（基线 2606/33，+21 新增 +7 门控跳过 = 无回归）。容量实测（12 vCPU / dim512 / 30 块每篇）：sqlite 100/300/500 篇 p95 478/2684/2348 ms，pg 616/1926/2631 ms；AC9 基准 pgvector HNSW 与原生 tsvector 均慢于「应用侧打分 + numpy 点积」现路径，小库维持现有检索路径更优。

- **v0.87**：Rerank 精排接入（PLAN P18.3，规格 `docs/specs/18.3-rerank.md` v17（v12 规范定稿 + 实现回填 + 代码评审 3 轮整改回填 + 默认参数调整），质量留证 `docs/reviews/2026-12-20-plan-18.3-rerank-quality.md`，手册 `docs/KB_GUIDE.md` §5.1 / `docs/SANDBOX_OPS.md` §2.1 / `docs/PACK_GUIDE.md`）——混合检索（BM25 + 向量 + RRF）之后可选接入 bge-reranker-v2-m3-int8 中文精排，默认关闭、任何失败整批回退 RRF 原序：① **共享纯函数** `server/kb_rerank.py`（9 个 `RERANK_*` 键运行期读 env：`RERANK_ENABLED` 默认关、`RERANK_MODEL`、`RERANK_CACHE_DIR`、`RERANK_CANDIDATES` 5（v17 起，夹 1..40）、`RERANK_TIMEOUT` 15.0（v17 起）、`RERANK_PROBE_TIMEOUT` 1.0、`RERANK_SERVICE_HOST` 仅 loopback、`RERANK_SERVICE_PORT` 9002、`RERANK_SERVICE_URL` 空则推导；`rerank()` 按 `(-score, baseline_index)` 稳定排序，`round(score,6)`）；② **宿主薄客户端** `server/kb_rerank_client.py` 经 `SANDBOX_URL` + `X-Sandbox-Token` 代理先 `GET /rerank/health` 再 `POST /rerank`，7 个错误码（`service_unavailable`/`probe_failed`/`timeout`/`model_unavailable`/`inference_error`/`invalid_response`/`invalid_score`），每进程每错误码 WARNING 一次（不含路径/堆栈），单调 deadline 无重试无部分排序；③ **search_preview** 在 `conn.close()` 前装配 `rowid → content`（送完整 chunk，非 snippet），候选池 `max(20, top_k)`；返回顶层新增 `reranked`/`rerank_error`，条目新增 `rrf_rank`/`rerank_score`；④ **三包检索工具** 复用同一 `kb_rerank.rerank` 与服务契约（`_rerank_hits`），失败退化原序；⑤ **沙箱常驻服务** `sandbox/rerank_server.py`（单线程 stdlib `HTTPServer`，`127.0.0.1:9002`，四态 health：disabled 200 / loading 503 / model_missing 503 `model_unavailable` / ready 200；唯一 `TextCrossEncoder` 构造点，`local_files_only=True`、`lazy_load=False`、`threads=1`；`_validate_score` 拒 bool/非实数/非有限 → 422 `invalid_score`，encoder 异常 → 500 `inference_error`，请求体 1 MiB 上限 → 413）+ `sandbox/rerank_probe.py`（`kb_rerank.enabled()`/`base_url()`；退出码 0/1/2，仅 `model_unavailable` 返 2）+ entrypoint 在 iptables 后**无条件** `env -u` 三键起服务（shell 不解析 `RERANK_ENABLED`/端口，禁用时进程仍起但不加载模型），再循环探活（rc=1 每 1s 最多 30 次）；`sandbox/server.py` 新增 `TRUSTED_HELPER_DIR="/app"` 常量、`_RUNNER` 显式 argv、`/run_tool` 拒绝 `SANDBOX_HELPER_DIR`、`/rerank/health` 与 `/rerank` 代理（请求体 UTF-8 字节转发，不重试，上游 timeout `max(0.05, RERANK_TIMEOUT-0.25)` / `max(0.05, RERANK_PROBE_TIMEOUT-0.1)`，读超时 504 `timeout` / 连接失败 `OSError` 503 `service_unavailable` / `HTTPException` 或其它 502 `invalid_response`，响应体 1 MiB 上限）；⑥ **AST 白名单扩容**（`server/custom_tools.py`）：`sqlite3`/`sys`/`numpy`/`fastembed`/`kb_rerank`/`__future__` 入白名单并加 ImportFrom/asname/作用域细则（`from fastembed import TextEmbedding` 仅函数体内、`sys` 仅 `stderr`/`stdout`、`os` 仅 `environ`/`getenv`、受控模块禁别名、`formula_eval`/`kb_rerank` 允许根模块 `import X` 与 `from X import …`），`vars`/`globals`/`locals` 与常见 dunder（`__builtins__`/`__class__`/`__subclasses__`/`__globals__` 等，`_TOOL_DENIED_ATTRS`）拒绝，`make_local_tool` 加载期注入 `server/`；⑦ **部署与资源**：compose `build.args` 三 ARG（`SANDBOX_RERANK_MODEL` 默认非空、构建期预热失败只 WARNING）、`mem_limit: 2g`/`cpus: 1.0`/`pids_limit: 64`、只读挂载 `../server/kb_rerank.py:/app/kb_rerank.py:ro`、不发布 9002；`.env.example` 9 键；`server/preflight.py` 仅更新 `sandbox.kb_deps` 提示文本（仍 42 项）；⑧ **质量基准** `tools/bench_kb_rerank.py --offline --json`（12 篇语料 / 8 查询：baseline 与 degrade hit_at_3=0.75、mrr_at_5=0.4375；rerank hit_at_3=1.0、mrr_at_5=0.5；两次输出逐字节一致）；⑨ **测试与评审**：新增 `tests/test_kb_rerank.py` 52 例（红 44 failed → 绿 44 passed；代码评审第 1 轮整改后 49 例、第 2 轮 51 例、v16 52 例），`tests/test_tool_import_guard.py` / `tests/test_pack_migration.py` 反例改 `requests`，`tests/conftest.py` 加 `PROJECT_ROOT/server` 与 `RERANK_*` 空默认；代码评审 3 轮独立闭环：第 1 轮退回 P0=0/P1=5/P2=6（CR-01–CR-11，spec §8.13）、第 2 轮退回 P0=0/P1=2/P2=4（CR2-01–CR2-06，spec §8.14）、第 3 轮通过附 P2 P0=0/P1=0/P2=3（CR3-01–CR3-03，spec §8.15 直接修复：`_loopback_url` 拒 path/query/fragment；包工具异常后复查 deadline；包工具探活要求 `enabled is True`），三轮 P1 共 7 条、P2 共 13 条全部闭合。全量：v13 2598 passed / 33 skipped（928.85s）、v14 2603 passed / 33 skipped（748.05s）、v16 **2606 passed / 33 skipped / 7 warnings**（353.69s）。3 个 KB 包已重签（`signature: hmac-sha256:…`，本地开发密钥，部署方须配同一 `PACK_SIGNING_KEY`）。容器级实测：**开发机**（Kiri 单机）数据见 `docs/reviews/2026-12-22-plan-18.3-rerank-container-evidence.md`，**不作生产验收证据**，生产环境须复测；开发机实测发现原默认 `RERANK_CANDIDATES=20` / `RERANK_TIMEOUT=5.0` 在 1 CPU 下必然超时退化，已按用户 2026-12-23 裁决（方案 A）改为默认 `RERANK_CANDIDATES=5` / `RERANK_TIMEOUT=15.0`（spec v17 §8.16）；v17 全量 **2606 passed / 33 skipped / 7 warnings**（831.89s）。

- **v0.86**：共享知识库协作流（PLAN P18.2，规格 `docs/specs/18.2-kb-sharing.md` v3.1，手册 `docs/KB_GUIDE.md`）——补齐组织全员协同的「建库 → 邀请/申请 → 审批 → 成员管理」闭环，不改包内检索工具与既有包 RBAC 口径：① **数据层**：STATE_DB 新表 `kb_members(kb, username, role, status, invited_by, created, updated)`，库内角色 `owner`/`editor`/`viewer`；登记进 `server/db.py`（`PG_TABLES` 23 张 + `PG_DDL`）与 `tools/migrate_db.py`（`STATE_TABLES` 21 张、`OPTIONAL_TABLES`），旧 SQLite 源缺表不阻断迁移；`doc_fingerprints` 仍只存 `kb.db`。② **对话流 9 个内置工具**（`server/tools_kb_collab.py`，入 `BUILTIN_TOOLS`/`builtin_langchain_tools` 与编排名单 `FORBIDDEN_TOOL_NAMES`，身份取 `usage.current_identity`，开放/匿名拒绝）：`kb_list_libraries`、`kb_create_library`（建库即 owner）、`kb_apply_join`、`kb_invite_member`（仅 owner）、`kb_list_members`（owner/admin/approver）、`kb_remove_member`（owner 或 admin，owner 不可移除）、`kb_transfer_owner`（仅 owner 发起）、`kb_list_my_approvals`、`kb_decide_request`。③ **复用 approvals 直连审批**：新增 `approval.create_direct_approval`（`resume_state='direct'`，不落 worker 恢复队列）；`kb_join_request` 决议人 = 库 active owner ∪ 全局 admin/approver（≠申请人；库 owner 即使全局角色为 `user` 也可批）、`kb_invite` 仅被邀请人、`kb_owner_transfer` 仅受让人；全部 kb_* 禁止自批与空用户名；批准与成员生效（`activate`/`transfer_ownership` CAS）同一事务，`rowcount` 异常回滚；非 kb_* 审批路径不变。④ **授权四态**：`kb_allowed(..., username=None)` 成员 `active` 放行、`removed` 否决（优先于包 RBAC）、无成员行回退包 RBAC、查询异常 fail-closed；`/api/kb/source`、`/api/kb/mine`/`visible_libraries` 同口径；`/api/admin/kb/{name}` 的 rebuild/上传/删除/导入四端点改由 `_kb_maintain_guard`（admin 或 active owner/editor，其余 403「需要管理员或知识库维护权限」）。⑤ **审批列表与语义审计**：`GET /api/approvals` 在本人发起分支之外合并「待我决议」非过期 pending `kb_*`（`list_decidable_for`/`list_my_pending` 复用 `allowed_to_decide`；按 aid 去重、`created` 倒序、共用 `min(limit if limit > 0 else 50, 200)`、12 列同构）；`POST /api/approve` 仅新增 `not_applicable`→409；过期懒过期 `expired`、状态失配 `not_applicable`（`decided_by='system'`）；锁外 best-effort 语义审计（新建/申请/邀请/加入/驳回/移除/失效等），工具错误脱敏不回显路径与异常原文。⑥ 测试 `tests/test_kb_sharing_v086.py` 64 例（18 个 AC 共 61 例 + 3 守护；红 60 failed / 4 passed → 绿 64 passed）、`tests/test_workflow_drafting.py` 编排名单守护同步、计数断言 22→23；全量 **2546 passed / 33 skipped**（另有 8 个 Windows 环境/并发抖动失败，隔离复跑 8/8 通过，详见 spec §6.3）。

- **v0.85**：知识库增量索引（PLAN P18.1，规格 `docs/specs/18.1-kb-incremental-index.md`，手册 `docs/KB_GUIDE.md`）——把每次上传/覆盖/删除/导入后的全库重建改为按文档指纹的增量索引，不改 BM25/向量/RRF 算法：① **指纹比对**：`doc = p.name`，对原始字节流式 SHA-256（`size` 仅诊断，不依赖 mtime/扩展名），新表 `doc_fingerprints` 与 `meta.fingerprint_version="1"` 存入 `kb.db`，随 tmp/quick_check/bak/原子替换一起切换；未变文档的 `chunks`/`vec` 字节不动，仅新增/更新文档解析、分块、向量化，删除/更新先清旧块与指纹，再全量重算 `df`/`meta`。② **状态与退化**：返回新增 `incremental` 统计（`mode=incremental/full/noop`、`reason`、`added/updated/deleted/unchanged/reused_chunks/rebuilt_chunks/embedded_chunks/rewritten`）；无变更 `noop/unchanged` 不重写 `kb.db`；仅新增不可读文件 `noop/no_effective_changes` 不重写；旧库缺指纹表/指纹或索引损坏/版本变更/重名文档回退全量（重名不写指纹）；向量引擎不可用或维度不一致整库降级 BM25-only（`vec=NULL`），`has_vec=0` 恢复向量走探测后全量重建。③ **删除至空**：删除最后一个文档写入有效空索引（`docs=0/chunks=0`、`skipped=False`、`rewritten=True`、`has_vec=0/dim=0`）；空目录首次构建仍 `skipped=True`。④ **并发防线**：保留进程内 `_REBUILD_LOCKS` 快速 409，`build()` 增加标准库 `msvcrt`/`fcntl` 跨进程非阻塞 `kb.lock`（覆盖扫描至 `os.replace`，`kb.lock` 纳入保留名），占用报 `BuildBusyError`（API 409 / CLI 非零），锁不可用 fail-closed 报 `RuntimeError`；原子替换三重试、`quick_check`、`kb.db.bak` 仅留一版与 tmp 清理不变。⑤ 测试 `tests/test_kb_incremental_v085.py` 41 例（AC1–AC13 + GUARD1–GUARD2）+ 既有知识库回归；全量 **2481 passed / 33 skipped**（沙箱内整轮 2479 passed / 2 环境性失败，均已隔离复验通过：`PYTHONUTF8=0` 下迁移冲突用例通过、沙箱外 MCP stdio 用例通过）。

- **v0.84**：调度失败外发告警（PLAN P17.3，规格 `docs/specs/17.3-scheduler-alerts.md`，手册 `docs/SCHEDULER_OPS.md` §6.1）——P17 三档的最后一档，补齐「持续失败怎么主动通知到人」，不改调度触发与失败判定口径：① **可配置外发**：`SCHEDULER_ALERT_WEBHOOK`（留空即关闭，不建表、不发送、不告警）触发同一调度连续失败达到 `SCHEDULER_ALERT_THRESHOLD`（默认 3）时，向 webhook POST 一条 JSON 告警（含 `schedule_id`、定义名、连续失败数、`run_id`、`outcome`、`reason_code`），窗口 `SCHEDULER_ALERT_WINDOW_SECONDS`（默认 3600 秒，0 = 不去重）内去重，超时 `SCHEDULER_ALERT_TIMEOUT` 与可选附加头 `SCHEDULER_ALERT_HEADERS` 可配；请求体不含异常原文，只带四值枚举 `reason_code`（`exception` / `instance_status` / `abandoned` / `other`）。② **不阻断、不丢状态**：告警在后台线程发送（在途上限 4），发送失败只记 WARNING 并释放占位供下次重试；状态落 state 库新表 `workflow_scheduler_alerts`（占位 token + 租约 + 成功时间），支持失败重试与崩溃后租约过期重占；3xx 重定向按失败处理。③ **失败路径全覆盖**：`_finish_attempt`、启动孤儿清扫与租约接管（`_acquire_run`）三条 `failed`/`abandoned` 路径都汇入失败审计与告警，接管旧租约时旧尝试不再漏报。④ **PG 兼容与迁移**：新表登记进 `db.PG_TABLES`（共 22 张）/`PG_DDL` 与 `tools/migrate_db.py`（`OPTIONAL_TABLES`，旧 SQLite 源缺表不阻断迁移）。⑤ 测试 `tests/test_scheduler_alert_v084.py` 36 例 + `tests/test_state_db_postgres.py` 新增 1 例 PG 门控用例。

- **v0.83**：调度失败可查看（PLAN P17.2，手册 `docs/SCHEDULER_OPS.md` / `docs/CONSOLE_GUIDE.md` / `docs/FDE_TROUBLESHOOTING.md`）——P17 三档的第二档，补齐「失败写在哪、谁看得到」，不动调度触发语义：① **两条管理员只读端点**（`server/routes/schedules.py`，`_admin_guard` + `asyncio.to_thread`）：`GET /api/admin/schedules`（`schedulers.store.admin_list_schedules()`：全部未删除调度 + `recent_attempts` ≤5 + `last_attempt` + `attempt_count`/`fail_count`/`consecutive_failures`，附 `params_summary`/`next_run_text`/`running`）与 `GET /api/admin/schedules/{schedule_id}/attempts?limit=100`（`admin_list_attempts()`，`limit` 夹 1–500，不存在 404「调度不存在」，每项补 `duration_ms`）；连续失败 = 从最新一条往前数 `result=triggered` 且 `outcome ∈ failed/abandoned` 的连续条数，`completed`/`cancelled` 截断，未终结与 `skipped`/`denied` 不计入也不截断。② **失败写审计**：`claims._finish_attempt()` 仅在实际改到行（`rowcount > 0`）且终态为 `failed`/`abandoned` 时写审计「调度执行失败」（`actor`=创建者、`target`=schedule_id、`detail`=`<outcome> · run_id=<run_id> · <reason>`），重复回写不重复记；`claims.recover_orphaned_runs()` 启动清扫把遗留尝试置为 `abandoned` 时同样逐条补审计；`completed`/`cancelled` 不写。③ **控制台「调度」页签**（第 11 个页签，admin-only，共 19 个页签，`view-schedules`）：调度表 9 列 + 顶部计数，行内「尝试明细」展示 8 列（含 `run_id`/实例/原因）；懒加载，审计动作下拉与徽章表新增「调度执行失败」。④ 文档同步：`SCHEDULER_OPS.md` 升 v0.83（§1 现状、§4 两条端点表 + 连续失败口径、§4.1 失败审计、§7 巡检、§8 核对）；`CONSOLE_GUIDE.md` 升 v0.83（19 页签、新增 §19 调度、API 两行、周检一条）；`FDE_TROUBLESHOOTING.md` 新增 §2.7「定时任务没跑 / 跑失败」；`PLAN.md` 17.2 标 ✅。新增 `tests/test_scheduler_admin_v083.py` 8 例；全量 **2398 passed / 32 skipped**（684.23s）。

- **v0.82**：调度失败留痕可诊断（PLAN P17.1，手册 `docs/SCHEDULER_OPS.md`）——P17 三档的第一档，只改留痕、不动调度语义：① `executor.execute_job()` 异常分支日志由「只有异常类型名」改为一行含 `schedule=%s definition=%s（异常类型）：异常消息`（消息单行化、截断 200 字），异常终态 `reason` 带同消息；实例终态非 completed 的分支补一条 WARNING 同上下文日志。② `schedulers/store.py` 新增 `_fmt_duration()`，`list_trigger_attempts()` 输出在 `终态：…` 后追加 `耗时：…`（<1s 显示 ms，否则 N.Ns），并新增 `run_id：…` 便于定位 `workflow_instances`。③ 新增 `docs/SCHEDULER_OPS.md`（尝试表 14 字段、result/outcome 枚举、日志关键字表、查询与输出示例、失败形态分诊表、运行机制配置、巡检节奏、上线核对）。④ 新增 `tests/test_scheduler_ops_v082.py` 5 例（异常分支日志上下文与 reason、200 字截断、非 completed 分支、耗时格式化、文档与 PLAN/README 断言）。全量 **2390 passed / 32 skipped**。

- **v0.81**：知识库使用侧可见性与授权模拟（PLAN P16，手册 `docs/KB_GUIDE.md`）——在 v0.79 管理面与 v0.80 诊断面之后补齐「谁能用哪个库」的三处空白，不改检索算法与 `kb_allowed` 判定链：① **文档全文预览与原文件下载**：`GET /api/kb/source` 新增 `kind=full`（把窗口放宽到 `a=1, b=1e9` 后按扩展名分派 PDF 流 / docx mammoth 页 / 文本片段页，复用既有三条渲染分流）与 `kind=raw`（`FileResponse` 直出原文件，中文名按 RFC 5987 编码）；两者与既有原文定位共用同一条 `kb_allowed` 授权与路径校验（越权、路径穿越、非白名单后缀一律 404）。② **检索预览按包视角模拟 RBAC**：`kb_admin.search_preview()` 增 `as_role`/`as_department`，返回体新增 `access` 段，逐声明包给出 `role_denied`/`denied`/`allowed` 与放行/拒绝原因（多包 OR，开放模式 `mode="open"` 恒放行）；只给部门不给角色直接报「模拟身份需同时指定角色」；`GET /api/admin/kb/{name}/search` 同步接受两个查询参数。③ **使用侧可见性**：新增 `GET /api/kb/mine`（`kb_admin.visible_libraries()`），用 `kb_access.kb_allowed(..., packs_list=list_packs())` 过滤出当前身份可检索的库并附文档数/分块数/索引是否落后/来源包；认证模式无身份 401，开放模式全量可见。④ **控制台按角色分视图**：知识库页签去掉 `data-admin-only`（全角色可见），管理区块统一 `data-kb-admin="1"` 由 `applyKbRoleView()` 按角色显隐，非管理员只看到「我可检索的知识库」只读卡与只读提示；文档行新增「预览」「下载」按钮（下载走带 Bearer 头的 blob，不复用上传件的 `data-upload-dl` 钩子）；检索预览工具栏新增模拟角色/模拟部门，结果下方渲染授权判定表。⑤ 文档同步：`KB_GUIDE.md` 补角色分视图、2.3 预览/下载、2.5 模拟授权与使用侧可见性、§3.2 四条命令、错误码三行、症状四行、核对表三项；`CONSOLE_GUIDE.md` 补角色表/页签权限/§8/API 三行；`FDE_TROUBLESHOOTING.md` 补 2.5 一条与 4.11 四步分诊。新增 `tests/test_kb_scope_v081.py` 18 例；全量 **2385 passed / 32 skipped**（741.30s）。

- **v0.80**：知识库诊断与批量运维（PLAN P15，手册 `docs/KB_GUIDE.md`）——在 v0.79 管理面之上补齐「答得不对时怎么查」与「一批文档怎么进」：① **检索预览**（`GET /api/admin/kb/{name}/search`）：`kb_admin.search_preview()` 复刻包内检索工具的完整打分链路——BM25（k1=1.5 / b=0.75，中文 bigram 分词）+ 向量点积 top20 + RRF（k=60）融合，逐条返回 `rrf`/`bm25_rank`/`vector_rank`/`bm25_score`/`vector_score` 与 400 字片段，`mode ∈ hybrid/bm25/vector/empty`，向量通道失败时附带 `vector_error`；只读不写盘，用于区分「召回问题」与「生成问题」。② **文档分块明细**（`GET /api/admin/kb/{name}/chunks`）：按 rowid 顺序返回每块的章节、字数、锚点、是否带向量与全文，控制台文档表新增「分块」列与 `kbChunkMask` 弹窗（最多 100 块），用于核对切分边界与出处锚点；`list_libraries()` 每份文档补 `chunks` 计数。③ **ZIP 批量导入**（`POST /api/admin/kb/{name}/import`）：最多一层子目录、≤500 条目（`MAX_IMPORT_ENTRIES`）、解压总量 ≤200MB（`MAX_IMPORT_BYTES`）、拒绝路径穿越/符号链接/空路径、仅 `DOC_EXTS` 白名单、跳过 `.DS_Store` 等系统文件、包内重名保留第一个、库内同名按 `overwrite` 冲突或覆盖，全部落盘后**只重建一次索引**，审计记「知识库批量导入」+「重建知识库索引」。④ 控制台「知识库」页新增「检索预览」「批量导入」两张卡（Enter 触发检索），弹窗总数 7 → 8。⑤ 文档同步：`KB_GUIDE.md` 新增 2.5/2.6 与端点、错误码、审计、排障、核对表；`CONSOLE_GUIDE.md` 新增 8.3/8.4；`FDE_TROUBLESHOOTING.md` 新增 4.11「检索质量分诊」。新增 `tests/test_kb_diag_v080.py` 17 例；全量 **2367 passed / 32 skipped**（585.96s）。

- **v0.79**：知识库管理面（PLAN P14，手册 `docs/KB_GUIDE.md`）——补齐「知识库无管理界面配置」缺口，不改检索算法与授权判定链：① **管理端点 6 条**（`server/kb_admin.py` + `server/routes/kb_admin.py`）：`GET/POST /api/admin/kb` 盘点/建库、`POST /api/admin/kb/{name}/rebuild` 重建（同库并发锁，忙返回 409）、`POST /api/admin/kb/{name}/docs` 上传并自动重建、`DELETE /api/admin/kb/{name}/docs/{doc}` 删除并自动重建、`PUT /api/admin/packs/{name}/scope` 改领域包授权；全部管理员门禁 + 审计（新建知识库 / 知识库文档上传 / 文档删除 / 重建索引 / 修改包授权）；② **索引统计**：`tools/build_kb.build()` 返回统计 dict，`meta` 表新增 `n_docs`/`built_at`，CLI 输出不变；③ **授权编辑保注释**：文本级改写 `pack.yaml` 的 `knowledge_bases`/`allowed_roles`/`allowed_departments`，写后自检包状态，异常回滚原文，强制签名模式自动重签，成功后热重载，平台包只读；④ **控制台「知识库」页签**（第 6 位，admin-only，共 18 个页签）：库列表（状态/向量/声明包·授权/孤立库标记）、文档管理卡片、领域包授权卡片与 `kbScopeMask` 弹窗（当时共 7 个弹窗，v0.80 起 8 个）；⑤ **preflight 第 42 项 `kb.index`**（无声明包 skip、目录或索引缺失 fail、文档晚于索引 warn、就绪 pass）；新增 `tests/test_kb_admin_v079.py` 22 例，定向 186 passed / 2 skipped
- **v0.78**：上线前置条件 C 类业务裁决（PLAN P13，裁决全文 `docs/reviews/c-class-decisions.md`）——三项业务决策全部关闭，不改变代码架构。① **pro 模型终验通过**：`tools/eval_pack_drafts.py --model deepseek-v4-pro` 在固定 5 例语料（接待/差旅/合同/采购/报销）上 **5/5 通过、阈值命中 100%**，1175.5s / 10 次调用 / 116817 tokens；同日 flash 对照同为 5/5、100%、207.6s / 73339 tokens，质量差异在本语料不可分辨而 pro 耗时 5.7×、tokens 1.59×，故生产按场景选型（时延敏感用 flash，单份高质量可等分钟级用 pro），两档均须在 `MODEL_PRICES` 配单价。② **知识库分级口径确认**：`server/kb_access.py` 与 `server/custom_tools.py` 已是「库名由启用包声明 + 角色/部门 AND」判定，提示层、工具执行层、`/api/kb/source` 三处同口径，`common` 全员可见、`hr`/`finance` 按部门隔离；裁决不立项改造，产出 L1–L4 定级配置表（公开/部门/敏感/多部门共享）与四条规约（一库一包优先、提示词不能替代执行层、部门名归一化、分级仅在 `AUTH_ENABLED=true` 生效），三项残余缺口（无文档级粒度、无检索独立审计、无管理界面配置）显式接受。③ **观测默认关闭**：`server/telemetry.py` 默认 `LANGFUSE_ENABLED=false`，开启后 LangChain callback 会把 prompt/回答/工具入参出参全文写入 trace 且无脱敏层，故生产仅允许 `docker/docker-compose.langfuse.yml` 内网私有化栈显式开启，开启前必须替换 `NEXTAUTH_SECRET`/`SALT`/`ENCRYPTION_KEY` 三处 `CHANGEME-*`、改预置管理员口令、限制 Web 仅内网可达，并按 30 天保留期人工清理（栈本身无 TTL）；同时定稿保留口径：审计 10 万条热数据 + 月度 CSV 归档、用量 24 个月 + 按年导出后手工清理、日志 7 天、PG 备份 14 天、trace 30 天。附带复验沙箱出网封锁（`iptables -L OUTPUT` 三条规则、容器内访问外网超时），可作 B 类第 4 项现场留证。`docs/PLAN.md` 新增 P13（13.1–13.3 全 ✅），汇总报告 C 类加关闭注记，新增 `tests/test_c_class_decisions_v078.py` 防止裁决文档与代码契约脱节。
- **v0.77**：上线前置条件 A 类收尾——补齐四本运维手册（PLAN P12），不涉及业务代码改动。`docs/KEY_ROTATION.md` 覆盖九类密钥（包签名 HMAC、网关 master key、PostgreSQL 密码、沙箱共享令牌、连接器入站 HMAC、LDAP 绑定密码、Langfuse 密钥对、用户凭据、引导管理员）的影响面、轮换顺序、验证命令与回滚，明确「先签名后重启」与「改密只对新卷生效」等易错点；`docs/SANDBOX_OPS.md` 覆盖容器六层约束、令牌三处一致、出网封锁的三条 iptables 与回归演练、`/modules` 依赖探测与镜像重建、限额调整、10 条故障处置与升级回滚；`docs/FDE_TROUBLESHOOTING.md` 给出「liveness → readiness → preflight → 日志」三分钟分诊，按 readiness 8 项、HTTP/SSE/连接器错误码、preflight 41 项分组排障，并规定现场证据包与脱敏口径；`docs/CONSOLE_GUIDE.md` 逐页说明 17 个页签、角色门禁、6 个弹窗与管理 API 对照。`docs/PLAN.md` 新增 P12 小节（12.1–12.5 全 ✅），`docs/HANDOFF.md` 与 README 文档索引同步。文档中每条命令、配置项与错误文案均与代码实现核对一致（含纠正既有文档里不存在的 `manage_users.py setrole` 用法，以及沙箱「串行处理」的误述——`/run`、`/run_tool` 是同步 `def`，由 FastAPI 线程池并发执行）。新增 `tests/test_ops_manuals_v077.py` 9 例，断言手册覆盖九类密钥、沙箱 compose 约束、preflight 检查项 id、readiness 八项、错误码、17 个控制台页签与 README 索引，防止文档与代码契约脱节；全量 **2320 passed / 32 skipped**（556.65s）。
- **v0.76**：容量与扩容口径（spec：docs/specs/capacity-scaling-v0.76.md，PLAN 10.6）——调度执行新增进程内并发闸门，配置项 `SCHEDULER_MAX_CONCURRENT`（默认 2，单作业内部最多 4 路并行，约对齐 `CHAT_GLOBAL_CONCURRENCY=8`），超限作业在内存排队，`stop_loop` 可取消排队与在途任务，排队作业被取消时直接落 `cancelled`（「排队未执行」）而不等实例判死；任务积压达到上限 8 倍整数倍时输出一次 WARNING。`docs/DEPLOYMENT.md` 新增「步骤 5f：容量规划与扩容」，给出 `max_connections >= 实例数 × 单实例峰值 + 余量` 公式（三池 24 / 状态与用量同 URL 时 16）、默认 100 连接下的实例数换算示例、调度的纵向/横向扩容口径（横向只提升 chat 与审批，不提升定时触发吞吐）、对话并发槽的集群语义与模型侧总并发估算。`multi-node-scheduling-v0.63.md` §8 把 FencedCheckpointer 多节点 TOCTOU 窗口改写为显式接受项，记录接受理由（孤儿数据不可达 vs 每次写入多一次网络往返）、触发条件与影响范围。新增 `tests/test_capacity_scaling_v076.py` 12 例，全量 **2311 passed / 32 skipped**（864.75s）。
- **v0.75**：镜像摘要固定、镜像漏洞门禁与离线制品（spec：docs/specs/image-pinning-v0.75.md）——`docker/*.yml` 的 9 个外部镜像全部改为 `repo:tag@sha256:<index digest>`，解析结果与平台摘要记入 `docker/image-pins.json`（含 `resolved_at` 与替代关系），`tools/pin_images.py` 提供 `--write` / `--check [--offline]` 防漂移；`tools/image_scan.py` 调 Trivy 扫描并输出 `docs/sbom/image-scan-v0.75.json`，门禁口径为「CRITICAL/HIGH 且有修复版本即阻断，无修复版本只告警」，白名单 `docs/sbom/image-scan-allowlist.json` 必须带理由与到期日；`tools/offline_bundle.py` 产出 wheelhouse（`--require-hashes`）+ `docker save` 镜像 tar + `MANIFEST.json`，支持 `--verify` 与一键 `install.sh`，供内网离线安装与回滚；preflight 新增 `images.pins` 静态校验。沙箱镜像构建期补丁升级 OS 包、卸载 pip/setuptools 并删 ensurepip，构建改用国内 Debian 镜像源（可 `SANDBOX_APT_MIRROR` 覆盖）并把 `Acquire::ForceIPv4=true` 固定下来。实测沙箱镜像 201 条漏洞中「有修复版本」的 CRITICAL/HIGH 为 0（旧镜像 11 条可修复 HIGH + 6 条 pip 漏洞），离线制品 150 文件 / 516 MB 校验通过、干净 venv 离线安装 144 包成功，升级与回滚演练三阶段 `/health` 与 `/run` 均 200。新增 `tests/test_supply_chain_v075.py` 26 例，全量 **2299 passed / 32 skipped**。
- **v0.74**：依赖锁定、SBOM 与漏洞门禁（spec：docs/specs/supply-chain-lock-v0.74.md）——`requirements.lock` 锁定 147 个运行时包（含 win32/linux/darwin 三平台哈希，头部记录 `requirements.txt` 的 sha256 指纹），部署改用 `pip install --require-hashes`；`tools/lock_deps.py` 负责生成与 `--check` 漂移检测，`tools/gen_sbom.py` 输出 CycloneDX 1.6 SBOM 到 `docs/sbom/`，`tools/supply_chain_check.py` 做漏洞门禁（直接依赖命中即阻断、传递依赖默认阻断、扫描失败 fail-closed）；preflight 新增 `supply.lock` 本地校验（lock 缺失/无哈希/源指纹不符即 fail）。同期把直接依赖升到当前可用最新版（authlib 1.9.11、joserfc 1.8.0、certifi 2026.11.20、dnspython 2.9.2、filelock 4.6.1、pillow 13.0.0、fastembed 0.10.0、fastapi 0.168.1、uvicorn 0.57.0、starlette 1.10.0、opentelemetry 1.46.1 等），沙箱基础镜像依赖同步；`fastmcp 4.x`（需 mcp 2.x）与 `langfuse 5.x` 暂不升级。漏洞扫描 166 个包，直接依赖命中 0，仅 `orjson 3.13.0` 4 条 PYSEC 且上游无修复版本，按传递依赖告警留档。干净 venv 按哈希安装 147 包通过（243s）；新增 `tests/test_supply_chain_v074.py` 24 例（含换行指纹与「锁/SBOM 不带内部监管依赖」守卫），全量 **2273 passed / 32 skipped**。
- **v0.73**：缺口 ID 指纹改用 sha256（spec：docs/specs/gap-fingerprint-sha256-v0.73.md）——包草稿结构化缺口项 `gap_items[].id` 的摘要由 `sha1(kind|text)[:10]` 改为 sha256 截断，保持 `gap-` + 10 位十六进制格式，控制台勾选、`gap_ack` 落盘与确认流程均不变；注释与 spec 明确该值只用于「同一缺口跨次加载保持稳定」的标识，不承担防篡改职责；历史已确认/已放弃草稿中的旧 ID 仅作审计留痕，pending 草稿每次读取重算，无需迁移；`server/` 源码不再出现 sha1 调用。新增 `tests/test_gap_fingerprint_v073.py` 5 个用例；定向回归 **103 passed**，全量 **2249 passed / 32 skipped**。
- **v0.72**：pack_draft/packs 模块治理（spec：docs/specs/pack-module-governance-v0.72.md）——`server/pack_draft.py`（2356 行）拆为 `server/pack_draft/` 包（text/store/gaps/diff/parsing/postprocess/gates/generation/review/editing/console 11 个子模块），`server/packs.py`（1236 行）拆为 `server/packs/` 包（store/registry/loader/scaffold/spec_io 5 个子模块），旧导入路径保留为薄 facade 并转发 monkeypatch 与模块级可变对象（`_disabled`/`_injected_env`/`os`/`config`/`packsign`），`tools_admin` 依赖的函数 `__doc__` 不变；层级单向、子模块不得导入 facade，唯一真实环（草稿补缺口需回写）以函数内延迟导入打破并由边界测试固化；函数签名、日志文本、门禁判定、草稿与包目录格式、spec 上限常量（3/2/40）、`CORE_VERSION=0.17.7` 均无变更。新增 `tests/test_pack_modules_v072.py` 12 个边界用例；定向回归 **185 passed / 2 skipped**，关联回归 **187 passed / 2 skipped**，全量 **2244 passed / 32 skipped**。
- **v0.71**：部署组合启动告警（spec：docs/specs/deployment-combination-warnings-v0.71.md）——lifespan 补两项组合检查：`STATE_BACKEND=sqlite` 且检测到其他活实例时告警（SQLite 仅支持单实例，多实例会互相覆盖租约与调度）；LDAP 已启用但使用明文 `ldap://` 或 `LDAP_TLS_VALIDATE=false` 时，仅在真实模型模式（`MOCK_LLM=false`）告警。两类告警均不阻断启动，单实例 SQLite 与本地 LDAP 调试不告警。另将 `FencedCheckpointer` 多节点 TOCTOU 窗口写入多节点调度 spec 的已知限制，并在安全加固 spec §3.7 交叉引用。新增 13 个验收用例；定向回归 **108 passed**，全量 **2232 passed / 32 skipped**。
- **v0.70**：包市场远端索引 https-only 收紧（spec：docs/specs/pack-market-https-v0.70.md）——`PACK_MARKET_REMOTE_INDEX_URL` 默认只允许 https，明文 http 在任何网络请求前拒绝；新增 `PACK_MARKET_ALLOW_INSECURE_HTTP`（默认 false），仅显式开启时兼容内网 HTTP 索引与同源 zip，并在服务启动时输出明确 WARNING；同源校验、sha256、包签名与审批语义保持不变。新增默认拒绝、HTTPS 解析、HTTP opt-in 同源约束及启动告警/不告警用例；定向回归 **51 passed**，全量 **2219 passed / 32 skipped**。
- **v0.69**：auth 模块拆分与登录锁收窄（spec：docs/specs/auth-module-governance-v0.69.md）——`server/auth.py` 拆为 `server/auth/` 包（schema/users/tokens/directory/identity/login 六个子模块），旧导入路径保留为薄 facade 并转发 monkeypatch，`importlib.reload(auth)` 仍刷新代理白名单；登录失败限流、用户表写入按操作粒度使用短时锁，建连与 PBKDF2（20 万次迭代）移出锁外，不同用户并发登录不再串行；新增包边界、facade、锁外执行与并发登录/计数验收测试，HTTP API、配置默认值、表结构与登录语义均无变更；全量 **2213 passed / 32 skipped**。

- **v0.68**：高复杂度模块治理（spec：docs/specs/module-governance-v0.68.md）——`server/orchestration.py`、`server/schedulers.py`、`server/agent.py` 按职责拆为子模块包（orchestration 9 个、schedulers 5 个、agent 4 个子模块），旧导入路径保留为薄 facade 并转发 monkeypatch，既有测试替换点继续生效；循环依赖显式消除（连接器入站对话迁到 `server/inbound_chat.py`，`connectors.py` 不再导入 `agent`）。前端 `web/index.html`/`web/console.html` 收敛为页面壳，CSS/JS 迁到 `web/assets/chat/`（7 个 JS + chat.css）与 `web/assets/console/`（7 个 JS + console.css），`server/main.py` 新增白名单 `GET /assets/{path}` 静态路由（拒 `..`/反斜杠/NUL/未知后缀/符号链接逃逸，`Cache-Control: no-store`）。新增模块边界契约测试，HTTP API、SSE 事件、配置默认值、DB schema 与前端 DOM 均无行为变更；全量 **2206 passed / 32 skipped**。

- **v0.67**：容量、超时与配额治理（spec：docs/specs/capacity-timeout-quota-v0.67.md）——聊天消息长度上限、模型请求显式超时/重试、整轮墙钟预算与客户端断连取消；全 `/api/*` 入口速率限制（STATE_DB 后端计数，多节点口径一致）、用户/全局并发上限与按时间窗口的费用配额拒绝契约。S14 容量压测输出吞吐与延迟证据并据此校准默认阈值；全量 **2197 passed / 31 skipped**。

- **v0.66**：沙箱与部署安全门禁（spec：docs/specs/sandbox-deployment-gates-v0.66.md）——沙箱镜像预装 numpy/fastembed 与 embedding 模型缓存、只读挂载 `kb/`，知识库工具全部回到沙箱执行，生产默认 `SANDBOX_LOCAL_PACKS` 空清单消除主进程执行例外；生产 preflight 新增独立门禁：本地执行例外、未验签包、默认网关 master key 与未批准的云端 fallback 均 fail；真实沙箱验收覆盖 KB 三工具沙箱执行、出网封锁与包篡改拒绝；全量 **2175 passed / 31 skipped**。

- **v0.65.0**：liveness/readiness 与流量治理（spec：docs/specs/health-readiness-v0.65.md）——新增免认证轻量 `GET /api/liveness`，不查 DB、文件、模型或沙箱；`GET /api/readiness` 改为按部署形态并发检查 8 项：`state_db`、`usage_db`、`checkpointer`、`file_assets`、`model`、`sandbox`、`scheduler`、`approval_worker`，每项只返回 `required` 与 `ok/unavailable/disabled`，任一必检项失败返回 503，探针响应不泄露 URL、路径、模型名或异常。Mock 模式不要求模型、`CHECKPOINTER=memory` 不要求 Postgres、本地沙箱不要求沙箱服务、`SCHEDULER_ENABLED=false` 不要求调度 worker；`WEB_CONCURRENCY>1` 且开启调度时 fail-closed 503。新增 `READINESS_CHECK_TIMEOUT=2.0`、`READINESS_TOTAL_TIMEOUT=5.0`、`LLM_READINESS_URL`；可选观测服务不进入 checks。新增 `docs/HEALTH_READINESS.md` 负载均衡探针契约与故障演练步骤。自动化 S1–S13、S15 通过，全量 **2165 passed / 30 skipped**；S14 两节点共享 PG + LB 真实演练待执行。

- **v0.64.0**：文件资产共享化（spec：docs/specs/shared-file-assets-v0.64.md）——`UPLOADS_DIR`、`OUTPUTS_DIR`、`KB_HOME` 可指向 NFSv4.1+/SMB3 POSIX 共享挂载目录，上传、产出与知识库逻辑路径及原有 ACL/RBAC 保持不变；新增 `server/file_assets.py` 统一根目录校验与同目录原子写，新增最小 `GET /api/readiness`，`/api/health` 增加文件资产状态，共享根不可用时上传/下载返回明确 503；工作区外共享根不再启动时自动迁移，改用一次性 `tools/migrate_file_assets.py`。两节点共享目录、共享根故障恢复与真实 NFS 演练 S10–S12 通过；全量 **2147 passed / 30 skipped**。

- **v0.63.0**：多节点调度与滚动升级安全（spec：docs/specs/multi-node-scheduling-v0.63.md）——新增实例心跳、调度领导者租约、运行租约/心跳与审批 resume 心跳，移除启动时全局清租约和全局审批重置；恢复只接管已死亡或已停机实例，旧实例回写由 owner 栅栏拒绝，过期运行租约接管时同事务收敛旧实例状态；滚动升级仅支持 v0.63+ 且同一集群协议的节点。两节点共享 PostgreSQL 完成逐台重启、leader 接任、`kill -9` 接管、审批恢复与滚动升级演练 M11/M12；全量 **2137 passed / 30 skipped**。

- **v0.62.0**：遗留匿名会话归属收紧与显式认领（spec：docs/specs/session-claim-v0.62.md）——认证模式不再隐式放行纯 anonymous 会话，列表/详情/对话/删除统一按 `session_meta.owner_id` 鉴权；新增 `POST /api/sessions/{id}/claim` 原子认领，普通用户只能认领给自己，管理员可指派给现有用户，成功写 `session_claim` 审计与通知；混合遗留会话归一最早非匿名发言者，删除后的会话不可复活。对话页新增 403 认领恢复入口，控制台支持未认领筛选、分页与管理员代领；全量 **2126 passed / 30 skipped**。

- **v0.61.0**：PostgreSQL 备份恢复与升级安全（spec：docs/specs/reliability-v0.61.md）——新增 `pg_backup` / `pg_restore` 工具，支持单实例逻辑备份、SHA-256 与 manifest、原子发布和保留策略；恢复只允许空库，`--verify-only` 使用临时库校验后清理，凭据不进入 argv；任一 PG 后端启用时 preflight 要求存在新近且已通过校验的备份，默认备份目录位于工作区外并拦截工具读取 dump/manifest。真实演练覆盖 RPO/RTO、两节点滚动重启、恢复新库并用 v0.60 回滚。新增 18 个用例，全量 **1709 passed / 30 skipped**。

- **v0.60.0**：整库宕机降级与恢复（spec：docs/specs/reliability-v0.60.md）——PostgreSQL 运行期不可用时统一抛 `DatabaseUnavailable`，连接池与 Postgres checkpointer 均启用连接检查；`/api/health` 始终 200 并返回 `degraded`，对话开流前返回 503、开流后以 `code=database_unavailable` 的 SSE error 收尾；租约心跳跨断库存活，恢复后无需重启应用。新增 12 个用例，全量 **1691 passed / 29 skipped**。

- **v0.59.2**：PG 迁移与门控收口（spec：docs/specs/pg-migration-v0.59.2.md）——迁移工具补齐 `user_memories`、`session_notifications`、`context_summaries` 三张后加状态表，来源映射与 `db.PG_TABLES` 的 17 张表一一对应；迁移前校验映射漂移，新增未归类表或残留旧表即 fail-closed；旧 SQLite 缺少三张后加表时按可选表跳过、目标表保持空表，源库存在时完整复制，基础 12 张状态表与 2 张用量表仍强制存在。同步修正记忆 schema 用例使用带连接参数的 `ensure_postgres_schema`，PG schema 清单与迁移样本扩到 17 张。真实 PG 门控 46 passed；新增 4 个用例，全量 **2079 passed / 29 skipped**。

- **v0.59.1**：两节点实测与 PG 删除修复——在共享 PostgreSQL 与 Postgres checkpointer 上启动两个真实节点，验证请求漂移后的摘要续接、流中途删除竞态与摘要存储故障降级。实测发现 PG 分支 `mark_deleted` 的 INSERT 只有 3 个占位符却绑定 4 个参数，真实 PG 删除会抛 `ProgrammingError` 并返回 500；修复为 `VALUES (?,?,?,?,0)`，新插入即写 tombstone，并补 PG 分支参数绑定用例。另修正验收假模型在流式摘要调用中返回固定文本的问题。实测：节点 A 生成摘要并写穿，节点 B 首次请求即恢复「摘要 + 近期窗口」；删除竞态下流式回复被丢弃、消息与摘要均清空；摘要表不可用时对话正常回退进程内缓存。新增 1 个用例，全量 **2076 passed / 28 skipped**。

- **v0.59.0**：多节点会话上下文一致性（spec：docs/specs/context-summary-persistence-v0.59.0.md）——把原先只存在于 `server/agent.py` 进程内 `_compact_cache` 的滚动压缩摘要落库到 STATE_DB：新增 `context_summaries` 表与 `server/context_summary.py`，摘要绑定会话 `generation`，读取过滤 tombstone 与旧版本，写入前校验同代际，删除会话时物理清理；请求漂移到另一节点后可恢复「摘要 + 近期窗口」，DB 故障仍回退进程内缓存/纯窗口模式，不阻断对话。新增 5 个用例，全量 **2075 passed / 28 skipped**。

- **v0.58.1**：缺口类型中文化（spec：docs/specs/pack-draft-v0.58.1.md）——缺口类型在草稿 JSON、API 与代码中继续使用 `kind` 英文机器码，用户界面与对话预览统一映射为中文：控制台缺口列表显示「阻断/提示 + 中文类型」，确认弹窗逐项显示「【中文类型】缺口原文」，对话预览显示「[提示 · 未量化标准]」；未知类型显示「其他」，不把英文机器码透传给用户。新增 1 个用例，定向 105 passed，全量 **2070 passed / 28 skipped**。

- **v0.58.0**：草稿缺口闭环与控制台页面减法（spec：docs/specs/pack-draft-v0.58.0.md）——缺口从纯提示文本分为 `blocking` / `advisory` 两级：门禁失败、工具语法错误、更新稿丢失规则模型等阻断项禁止落包；缺失阈值、未量化标准、引用未命中、百分比标准等提示级缺口必须逐项勾选并填写理由，确认记录写入草稿与审计。控制台草稿详情改为「概览 / 规则与阈值 / 工具与技能 / 环境变量 / 高级 JSON」五页签，概览默认只读，确认落包使用独立弹窗；列表缺口列显示「N 项 · 阻断 M」，阻断时按钮变为「查看阻断项」。对话内确认同步透传 `acknowledged_gaps` 与理由；编辑保存后清空旧确认记录。真实冒烟验证提示级缺口的确认/拒绝路径与阻断草稿的 409 拦截，并完成管理员控制台走查。新增 5 个用例，全量 **2068 passed / 28 skipped**。

- **v0.57.2**：编辑后缺口重算（spec：docs/specs/pack-draft-v0.57.2.md）——修复字段/结构编辑保存后 `gaps` 仍沿用旧值的问题。保存时在 spec 副本上重跑三态后处理、未量化标准与百分比规则，但不回填手工删除的 env；同时把 G2 溯源失败、G3 语法错误和更新稿丢失规则模型重新拼入缺口。修复坏引用后旧缺口会消失，新增 missing 阈值会立即出现对应缺口，审批摘要同步刷新。没有源文档快照的旧草稿仍保留原缺口，并明确返回「缺口未重算」。真实冒烟：改坏 `source_quote` 后 G2 失败、缺口 2 项，改回原文后 G2 通过、缺口清零。新增 4 个用例，全量 **2063 passed / 28 skipped**。

- **v0.57.1**：草稿生成遗留问题修复（spec：docs/specs/pack-draft-v0.57.1.md）——针对 v0.57.0 基线暴露的两类不稳定问题做确定性兜底：①文档中「由各单位自行确定」「另行规定」「不作统一规定」等未量化标准，即使模型整段省略也会补一条 gap，要求审批人补充；只有 `missing`/`legacy` 阈值的逐字引用可视为已覆盖，`provided` 阈值抄整段原文不能掩盖。②工具代码出现 `SyntaxError` 时，G3 与 G4/规则模型共用一次回灌，修复提示带工具名、错误与行号；沙箱不可达时也能重试，二次仍失败保留 G3 `fail` 并记 gap。flash travel 复跑 2/2 通过、阈值 2/2、两轮均 1 个 gap，不再出现 `gaps=0`。新增 5 个用例，全量 **2059 passed / 28 skipped**。

- **v0.57.0**：包草稿生成加固（spec：docs/specs/pack-draft-v0.57.0.md）——针对 v0.54.0 评测暴露的五项问题做约束与后处理加固：①公式表达式中的布尔常量（`True/False`）降级为 missing 并记 gap，提示词要求布尔判断移入工具代码或阈值比较式；②工具代码使用 `os` 时自动补齐 `import os`，提示词同步明确；③JSON 解析改为多代码块候选 + 一次额外重试（最多 3 次调用），`attempts` 如实记录；④文档中的百分比标准未进入 `models.thresholds` 时回灌为 provided 阈值并写入 env；⑤G2 溯源失败回灌一次，仍失败记 gap，不伪造引用。基线：flash **8/10、阈值 100%**（v0.54.0 7/10、90%），pro **8/10（去重 4/5）、阈值 100%**（v0.54.0 3/5、97.1%）；`expense-deadline` 两例 G5、`travel#1` G4、`contract` 7/7 均达标，20 轮无 JSON error。新增 9 个用例，全量 **2054 passed / 28 skipped**。

- **v0.56.0**：包草稿生成可观测（spec：docs/specs/pack-observability-v0.56.0.md）——每份草稿记录生成指标：模型调用次数、总耗时、LLM 耗时、输入/输出/总 token、模型名，以及每一轮调用的耗时与 token；JSON 修复、G4 回灌和规则模型回灌等重试都计入。指标写入草稿 JSON，并出现在对话回执、Markdown 预览、列表/详情 API、控制台「生成耗时」列与详情指标行；审计 detail 同步记录 `calls`、`elapsed_ms`、`tokens`。usage 兼容 LangChain `usage_metadata` 与 `token_usage`/`usage` 两种返回，缺失时 token 记 0，调用次数与耗时仍有效。真实冒烟：访客接待文档经 G4 回灌共 2 次调用，总耗时 34.5s、LLM 34.0s、13,112 tokens，两轮分项 13.7s/5,315 与 20.3s/7,797；草稿验收后已放弃。新增 2 个用例，全量 **2045 passed / 28 skipped**。

- **v0.55.0**：既有领域包兼容迁移（spec：docs/specs/pack-migration-v0.55.0.md）——对 v0.51.2 之前没有 `rules.json` 的包做兼容迁移：只从 `pack.yaml` 的数值 `env` 生成 `status="legacy"` 的既有阈值，不猜测判定表达式；补齐共享 `tools/formula_eval.py`。新增 `tools/migrate_legacy_packs.py`，支持扫描、按包迁移与 `--strict` 复检；11 个包全部补齐求值器，6 个包登记 **114 个既有阈值**。旧包更新放宽工具数、技能数、代码体积（64KB）与新包 import 白名单，只保留 import 拒绝表；G1 使用旧包上限、G3 只查拒绝表、G4 跳过，G2 仍检查新文档新增/修改的阈值。legacy 阈值在 diff、审批摘要与控制台预览中按实际数值对比，更新草稿不会把「调数值」误判成「删规则」。迁移后 11 包复检 G1/G3/G5 通过、G2/G4 按原因跳过；新增 12 个迁移用例，全量 **2043 passed / 28 skipped**。

- **v0.54.0**：包草稿质量评测基线（spec：docs/specs/pack-draft-v0.54.0.md）——把手工 pro 验收固化成可重复的评测流水线：固定 5 份语料（接待、差旅、合同、采购、报销），每例配置期望阈值、缺口区间与可选工具探针；`tools/eval_pack_drafts.py` 在临时 `PACKS_DIR`/`PACK_DRAFTS_DIR`/数据库内跑「生成 → 五道门 → 阈值比对 → 可选落包/探针」，输出 JSON + Markdown 报告，记录通过率、阈值命中、耗时、模型调用次数与 token，支持 `--repeat`、`--model`、`--timeout` 与 flash/pro 对比。阈值按「数值 + 原文片段」一对一匹配，不依赖模型自拟 env 名；支持百分数等价、同义原文、代码常量兜底，并用数字边界避免 `5%` 误命中 `0.05%`。基线样本：flash `--repeat 2` 通过 7/10、平均阈值 90%、378s/133.6k tokens；pro 通过 3/5、平均阈值 97%、1049s/110.4k tokens。评测暴露四类问题：布尔常量写进公式导致 G5 拒绝、生成工具漏 `import os` 导致 G4 失败、flash 偶发 JSON 解析失败、pro 偶尔不把 0.05% 费率写进规则模型。新增 13 个离线用例，全量回归见 HANDOFF。

- **v0.53.0**：发布质量回归（spec：docs/specs/pack-draft-v0.53.0.md）——`deepseek-v4-pro` 下对文档转领域包链路做端到端验收（新建/更新/字段编辑/结构编辑/五道门/审批摘要/对话工具调用/控制台浏览器走查），不引入新功能，只修缺陷。修复 3 项：①阈值数值与环境变量回填——`read_pack_as_spec`/`write_pack_from_spec` 落包前从 `value`/纯数字 `expr`/`source_quote` 唯一数字推断阈值数值并写入 env 实际值，生成提示词 schema 新增 `value`，无法推断的 provided 阈值降级 missing 并记缺口；落包后 `pack.yaml` 的 env 不再全为空，diff 与审批摘要显示真实数值。②审批摘要去重——同一阈值不再同时输出 env 调整行与阈值行。③字段编辑方向性同步——编辑 `env/KEY` 时同步对应阈值 `value`，编辑阈值 `value` 时同步 env，diff 与摘要只显示一条变化。验收样例：接待新建（5 阈值全 provided）与更新（diff 180→220、400→450、5000→6000、10000→12000）G1–G5 全过、代批落包后对话计算正确；差旅缺失值探针 1 gap 未编造数值；合同 0.05% → 0.0005 换算正确。控制台走查确认列表缺口列、详情审批摘要、五道门徽标、阈值表「数值」列、结构/字段编辑器正常渲染；界面英文文案中文化（缺口列、门禁徽标 通过/未通过/跳过、预览「缺口/五道门」、高级规则定义）。全量 **2018 passed / 28 skipped**。

- **v0.52.0**：包草稿控制台结构性编辑（spec：docs/specs/pack-draft-v0.52.0.md）——`POST /api/pack-drafts/{id}/fields` 在 `set` 之外新增 `add`/`remove`，只允许模型、阈值、公式、工具、技能、权限/依赖这些受控容器；结构编辑仍整批校验、整批保存，失败不半写。控制台草稿详情新增结构面板，可按模型增删阈值/公式，增删工具与技能，权限和依赖用列表管理；每次操作后自动重跑 G1/G3/G4/G5，`models` 变化时用源文档快照重跑 G2，并刷新 diff 与审批摘要。更新草稿允许先删结构，但落包层继续拒绝静默清空旧规则模型/阈值。真实服务冒烟：从访客接待文档生成草稿，添加模型与阈值、删除跨文件工具后 G1–G5 全过；技能数超上限的批量操作返回 400 且无半写；测试完成即放弃，未落包。新增 5 个用例，全量 **2015 passed / 28 skipped**。
- **v0.51.3**：字段编辑后的 G2 可复检（spec：docs/specs/pack-draft-v0.51.3.md）——草稿现在保存源文档的规范化全文快照；控制台或对话修改 `models` 后，G2 不再一律标 `skipped`，而是用快照重新核对每个 `source_quote`。旧草稿没有快照时按 `source.path` 重读源文件并校验 `sha256`；源文件不可读、内容已变化或来自对话粘贴时，G2 明确写 `skipped` 和原因。草稿详情不暴露全文快照，确认或放弃后自动移除。真实服务冒烟：`g2-recheck-v0513` 草稿把引用改成文档中不存在的句子后 G2 变 `fail`，改回原文后恢复 `pass`，随后已丢弃未落包。新增 3 个用例，全量 2010 passed / 28 skipped。
- **v0.51.2**：更新草稿规则模型保真（spec：docs/specs/pack-draft-v0.51.2.md）——pro 复测发现更新草稿只改工具代码、把 `models` 和 `env` 清空。现在落包时把规则模型写入独立的 `rules.json` 侧车，`read_pack_as_spec()` 可读回；生成提示词要求更新时保留旧模型，首次丢失会把旧 models 回灌重试，第二次仍丢失则写 gap 并在落包层硬拒绝「静默删除规则模型/阈值」。同时修复空 env 默认值导致生成工具 `float("")` 崩溃：`effective_env()` 把空串视为未设置，工具里的默认阈值真正生效。pro 验收：`reception-v052-pro` 从 180 元口径更新到 220 元，3 模型 / 5 阈值完整保留，G1–G5 全过；落包后对话复算 3000 元 / 10 人 → 超标 800 元、纪念品 500 元 → 超 50 元、预算 13000 元 → 分管领导审批。新增 5 个用例，全量 2007 passed / 28 skipped。
- **v0.51.1**：pro 质量复测修复（spec：docs/specs/pack-draft-v0.51.1.md）——用 `deepseek-v4-pro` 端到端复测 v0.51.0，发现 G4 源码直传工具时 `from formula_eval import evaluate` 失败：沙箱子进程只把临时工具目录加入 `sys.path`，没有共享 helper。修复后 `sandbox/server.py` 读取 `SANDBOX_HELPER_DIR`，compose 将 `server/formula_eval.py` 只读挂载到 `/app`；G4 恢复通过。审批摘要同时修复 env 删除文案重复键名、空值留白的问题。pro 实测：从 327 字符接待文档生成 3 工具 / 1 技能 / 5 阈值草稿，修复后 G1–G5 全过；字段改 3 项后 G2 skipped；第三人代批落包，对话复算 3000 元 / 10 人 → 超标 1000 元、纪念品 500 元 → 超 100 元、预算 12000 元 → 分管领导审批。既有包更新草稿的 diff 与摘要正确提示删除 5 个 env，但模型未保留规则模型，草稿未落包并已放弃。新增 2 个用例，全量 2002 passed / 28 skipped；验收后恢复 `deepseek-flash` / 81 工具 / 11 包。
- **v0.51.0**：包草稿字段级编辑与审批摘要（spec：docs/specs/pack-draft-v0.51.0.md）——控制台不再只给一整块 spec JSON：草稿详情按「描述 / 提示词 / 环境变量 / 规则模型 / 工具 / 技能」分组渲染字段表单，只提交真正变化的字段；后端新增 `POST /api/pack-drafts/{id}/fields`，按 `a/b/0/c` 路径逐项校验后整批保存，任一项非法则整批不落盘。保存仍复用完整复检：G1/G3/G4/G5 重跑，`models` 未变时沿用 G2、变化时标 `skipped`；包名不可改，数组只能改已有元素，结构性增删走高级 JSON。每份草稿新增确定性中文 `approval_summary`：创建稿说明用途、阈值三态、工具/技能、门禁与缺口；更新稿说明描述/版本/提示词/env/阈值/公式/工具/技能变化，删除能力单独提示风险，并给出审批建议；摘要进入预览、控制台详情和确认落包的审批 args。真实服务对 pending 更新草稿一次改 3 个字段：G1/G3/G4/G5 通过、G2 skipped，摘要与 `#### 规则阈值` diff 同步刷新。新增 8 个用例，全量 2000 passed / 28 skipped。
- **v0.50.0**：共享公式求值器（spec：docs/specs/formula-eval-v0.50.0.md）——G5 公式门与生成包工具改为共用 `server/formula_eval.py`，不再各写一套解析/求值逻辑。求值器支持数值、变量、`+ - * / // % **`、比较、`and/or/not` 与 `abs/min/max/round`，拒绝属性访问、列表推导、lambda、`eval/exec` 等节点；G5 继续用未定义变量代入 1.0 的数值冒烟，生成工具用真实变量计算。新增内置工具 `calculate_formula(expression, variables_json)`，模型可显式做可复核的算式；落包时自动把 `formula_eval.py` 复制到生成包 `tools/`，生成提示词要求工具统一 `from formula_eval import evaluate`，沙箱与本地加载均支持同目录 helper。`core-utils/calculator` 未改动，避免破坏既有包签名。真实沙箱冒烟：`amount - limit * headcount` 在 `poc-sandbox` 内返回 `500`；为此同步重建了沙箱镜像以加载 `sys.path` 修复。新增 13 个用例，全量 1992 passed / 28 skipped。
- **v0.49.1**：包草稿公式归一化与更新链路加固（spec：docs/specs/pack-draft-v0.49.1.md）——G5 不再因模型输出 `×`、`÷`、`−`、`≤`、`≥` 等 Unicode 数学符号误红：阈值/公式表达式在生成后处理、手工编辑保存与求值前统一转 ASCII，生成提示词同步要求只写 ASCII 运算符。更新既有包时若模型漏写版本号，草稿沿用目标包现有版本，避免落包默认降级为 `0.1.0`；控制台第三人代批成功后会立即重建 Agent 图，无需重启。pro 模型真实更新 `visit-reception-demo` 150 元口径：首稿 G1/G2/G3/G5 通过、G4 因沙箱不可达 skipped、gaps 为空，公式全部 ASCII；第三人代批后对话复算 2000 元 / 10 人 → 超标 500 元，样例包已回滚基线。新增 4 个用例，全量 1979 passed / 28 skipped。
- **v0.49.0**：包草稿编辑与既有包更新（spec：docs/specs/pack-draft-v0.49.0.md）——pending 草稿的创建人可在对话或控制台直接提交完整 spec JSON 编辑，保存后重跑 G1/G3/G4/G5；模型部分未变时沿用 G2，变化时标 `skipped`，包名不可改。`draft_pack_from_doc(..., target_pack=...)` 可读取既有包生成完整更新 spec，预览展示描述、提示词、env、工具、技能差异；确认后走 `update_pack` 审批或控制台非本人代批，再以临时目录 + 备份 + 原子替换完成更新，失败回滚。控制台新增管理员「从文档生成更新草稿」入口（运行时包提示词可能禁止自行放宽阈值，更新属后台管理动作），更新时保留既有 env 配置值。真实冒烟：`visit-reception-demo` 120→150 更新草稿 G5 因 Unicode `×` 失败，内联改为 `*` 后 G1–G5 通过，第三人代批原子更新，对话复算 2000 元 / 10 人 → 超标 500 元；样例包已回滚基线。新增 12 个用例，全量 1975 passed / 28 skipped。
- **v0.48.2**：常量阈值与提示词微调（spec：docs/specs/pack-draft-v0.48.2.md）——来源是 pro 模型质量验收：模型把「结果大于 0」标成 `provided` 却缺 `env`，后处理原先降为 `missing` 并产生噪声 gap。现在 quote 命中且 expr/op 完整的 provided 阈值若缺 `env`，改判 `derived`（`env=None`）且不记 gap；缺 expr/op 或 quote 未命中仍降 missing。生成提示词新增两条硬规则：常量比较阈值必须标 `derived`；`prompt` 必须自包含关键阈值、公式与审批要求（≤800 字）。新增 3 个用例。
- **v0.48.1**：包草稿加固（spec：docs/specs/pack-draft-v0.48.1.md）——pending 草稿 30 天 TTL（`PACK_DRAFT_TTL_DAYS`，惰性清理，confirmed/discarded 保留审计）；新增只读 `GET /api/packs`，控制台不再依赖 `/api/health` 取包清单；文档路径按「字面 → 本人 uploads 域 → uploads/shared」解析，越权域拒绝；G4 沙箱空参失败时把 issue 回灌模型重试一次（仅 G4，其余门不重试），二次仍失败照常落草稿；控制台详情新增五道门徽标（hover 看 issues）与 gaps 列表。新增 6 个用例，全量 1960 passed / 28 skipped。
- **v0.48.0**：文档转领域包生成流水线（spec：docs/specs/pack-from-doc-v0.48.0.md）——用户把制度/模型文档交给助手，对话里一句话生成可执行的领域包草稿：抽阈值（三态 provided / derived / missing，每个值必须附文档原文 `source_quote`，逐字校验）、抽工具代码与技能、五道门自动体检（结构 / 溯源 / 代码静态检查 / 沙箱空参冒烟 / 公式复算），预览确认后走审批落包，下一轮对话生效。生成上限 3 模型/包、2 技能、单文档 2 万字符、单草稿 2MB、每人 10 个待确认。**前置安全修复**：① 新增工具代码 import 白名单与拒绝表（`server/custom_tools.py`，strict 模式默认开启，`os` 仅放行 `environ/getenv` 属性），堵住用户生成代码 `import server` 提权面；② 三个 KB 包改为主进程本地执行（`SANDBOX_LOCAL_PACKS`），修复沙箱镜像缺 numpy/fastembed 导致检索必失败的老问题。**控制台**新增「包草稿」页签：清单 / Markdown 预览（阈值表、gaps、五道门）/ 放弃；审批人与管理员可为他人代批落包（禁止创建人自审自批，对话内确认仍走审批卡片）。真实模型验收：从一份访客接待费用规范生成 `packs/visit-reception-demo`（1 工具 / 1 技能 / 3 阈值键），首稿因 G4 空参冒烟失败、自动重试后 G1–G5 全过，跨账号代批落包，再在对话中调用 `check_reception_cost` 复算 2000 元 / 10 人 → 超标 800 元。新增 37 个用例，全量 1954 passed / 28 skipped。

- **v0.37.0–v0.47.0**：业务领域包迭代（内部交付内容，公开基线不含相关领域包与取数连接器）——该版本区间在私有分支完成若干业务领域包的规则模型、取数连接器与措辞脱敏；公开基线仅保留平台能力与示例包（`weather-ops`、`visit-reception-demo` 与知识库示例包）。

- **v0.36.0**：包生命周期补全（spec：docs/specs/pack-lifecycle-v0.36.0.md）——补齐 v0.35.0 审批异步化刻意留白的四项，使领域包全生命周期在控制台闭环：二次挂起留痕（续跑再撞审批时落会话说明 + 审计 + 通知）、失败重试（`POST /api/approvals/{aid}/retry` + 控制台重试按钮，仍绝不自动重试）、控制台包写操作（市场安装 / 签名 / 删除三个端点与按钮）、Mock 超时文案改为「演示模式同步等待」。验收期另修三个缺陷：发布工具打包 `__pycache__` 导致自己发的包装不上、安装成功文案重复、无中断现场时 `Command(resume=...)` 空跑并假记成功（改为先校验 `aget_state` 的中断现场，无则 fail-closed）。

- **v0.35.0**：审批异步化一期（spec：docs/specs/approval-async-v0.35.0.md）——审批不再把对话挂住等 120 秒。此前 `require_approval` 在 `interrupt` 后由同一协程轮询等决议，`APPROVAL_TIMEOUT=120` 一到即 `expired`；审批人一小时后再看，操作早已作废。根因是 `execute` 是捕获工具实现/作用域/身份的闭包，**脱离图上下文无法重建**，所以只能 resume 不能重放。改造为三段式：**挂起即返回**（Agent 落库 pending 后立刻结束本轮，SSE 发 `approval_pending`，前端提示「可以关闭本页面」）→ **人工决议**（控制台或对话内批准，只改 `status`）→ **后台 worker 续跑**（`claim_for_resume` 原子认领 → `stream_reply(resume_aid=...)` 用 `Command(resume=...)` 恢复同一中断现场 → 结果写回原会话 + 通知）。`status` 与 `resume_state`（`resuming`/`done`/`failed`）正交，**失败绝不自动重试**，超宽限才转 `abandoned`。配套：`APPROVAL_TTL`（pending 保留期，默认 7 天）、`APPROVAL_RESUME_TIMEOUT`（单次续跑 120s）、`APPROVAL_WORKER_INTERVAL`（30s）进 config/.env；**会话互斥**——本会话有未完成审批时拒绝新消息（实测：中断期间再发消息会静默覆盖挂起现场，不报错不排队）；连接器入站同口径；后台续跑按 owner 还原身份（连接器按注册表 inbound 角色/部门，未知用户回退 `user`）。生产需 `CHECKPOINTER=postgres`（memory 下重启即丢中断现场）。新增 22 个用例。

- **v0.34.0**：控制台 UI 补齐四期（spec：docs/specs/console-ui-v0.34.0.md）——补上 v0.33.0 收尾时登记的两项「不是纯前端能补」的缺口，新增 2 个**通用页签**，控制台页签 14 → **16 个**：**产出文件**（模型 `save_output_file` 落盘的交付物。此前只有 `GET /api/files/{name:path}` 单文件下载，事后无法盘点；新增只读 `GET /api/outputs`，与 `/api/uploads` 同构分域——`user` 只见本域，`approver`/`admin`/开放模式见全部域且相对名带 `<域>/` 前缀；列文件名/大小/修改时间，下载走 `fetch`+`blob` 带上 Bearer 头；**无删除端点**，模型产出是交付物不是临时文件）；**流程草稿**（文档生成流程的中间产物。此前只能凭草稿 ID 取详情，ID 只出现在生成那一轮对话里；新增只读 `GET /api/orchestration-drafts`，与对话工具同口径——`user` 仅本人域内草稿，`approver`/`admin` 全部域；列草稿 ID/定义名/属主/状态/创建时间，点开看 YAML 原文与角色-工具矩阵，`owner` 可确认/丢弃；`can_confirm`/`can_discard` 由服务端按与详情端点完全相同的判据返回，前端不推断权限；global 域草稿只展示「需在对话里走审批」，不给旁路）。字段一律白名单（不透出 `target_path` 等内部字段），YAML/工具名/错误走 `textContent`。新增 9 个后端用例 + 3 个前端用例。

- **v0.33.0**：控制台 UI 补齐三期（spec：docs/specs/console-ui-v0.33.0.md）——新增 2 个**通用页签**，`server/` 零改动：**会话记录**（`GET /api/sessions?limit=200` + `/{id}/history` + `DELETE /{id}`，列会话 ID/属主/消息数/最后活跃/首条消息，点开回放完整消息与知识库出处，可删除；数据范围交给服务端 ACL——普通用户与审批人只看本人，管理员看全部，**管理员查看他人会话会写通知与审计 `admin_view_session`**；删除不可逆，`confirm()` 文案点明会一并清除消息、模型上下文与挂起审批）、**上传文件**（`GET /api/uploads` + `DELETE /api/uploads/{name}`，列文件名/大小/修改时间，可删除；普通用户只看本域，审批人与管理员看全部域且相对名带 `<域>/` 前缀）。上传页签只做清单与删除：**平台不提供上传件的 HTTP 下载**，需要处理文件时在对话里让模型读取。会话正文与消息一律 `textContent`，路径逐段 `encodeURIComponent`。新增 3 个前端用例（`PUBLIC_TABS` 扩到 5 项）。

- **v0.32.0**：控制台 UI 补齐二期（spec：docs/specs/console-ui-v0.32.0.md）——继续把只有后端端点的能力面接进控制台，新增 3 个**通用页签**（不设 admin-only，按角色裁剪数据），`server/` 零改动：**用量报表**（`GET /api/usage` + `/api/usage/departments`，时间范围 全部/7/30/90 天，5 张汇总卡：调用次数/输入/输出/总 tokens/折算金额，按用户与按部门两张表，部门 CSV 导出走 `fetch`+`blob`；`role=user` 时服务端已强制 `user_id=本人`、部门端点返回 403，前端据此隐藏部门块与导出按钮，不在前端猜角色）；**包市场**（`GET /api/pack-market/index`，列包名/版本/描述/大小/SHA-256 前 12 位，`sha256_status=mismatch` 的条目挂「校验失败」pill 并**禁用下载**，正常条目点下载走 `/api/pack-market/files/{zip}`；空态提示把带 `.sha256` 旁车的 zip 放进 `data/packs_market`）；**流程实例**（`GET /api/workflow-tasks/pending` + `/instances`，我的待办只有 `assigned` 为真才给同意/驳回/提交完成按钮，admin 可见全部但不代签；实例列表带状态 pill 与 `已完成节点/总节点` 进度，点「查看」拉 `/instances/{id}` 渲染 `flow-card` 节点时间线，详情一律 DOM API + `textContent` 防 XSS；开放模式 400 提示「人工任务不可用」）。**顺带修 bug**：审批页签改为 `data-roles="admin,approver"` 显式声明——v0.31.0 靠「没有 admin-only 即对所有角色可见」反推，导致 approver 实际看不到审批页签。新增 5 个用例（`tests/test_console_ui.py` 共 12 例，与 `test_human_centered_ui.py` 合计 21 例）。

- **v0.31.0**：控制台 UI 补齐（spec：docs/specs/console-ui-v0.31.0.md）——v0.26–v0.30 的四项能力此前只有 CLI 与 HTTP 入口，FDE 现场要手抄 curl。控制台新增 4 个页签，全部复用既有端点、不改后端：**连接器**（`GET /api/connectors`，展示全局开关、类型 http/mcp、启用与入站状态、工具清单、角色·部门 RBAC、描述，只读）；**沙箱**（`/api/health` 的 `custom_tools_exec` 与 `sandbox_auto_build` 实时状态，加「预演依赖」`dry_run=true` 与「重建镜像」`dry_run=false`，后者带二次确认并明示会重启 `poc-sandbox` 容器，结果区列出模块 → 声明包与构建输出）；**系统日志**（`GET /api/admin/logs`，级别/关键字/起止时间过滤 + 50 条分页，traceback 用 `pre-wrap` 保留换行并限高滚动，底部列出日志文件与大小）；**生产自检**（`POST /api/admin/preflight`，可选「跳过网络」，四个 counts pill + 按 10 组分组的结果表，失败时红色横幅，修复提示单列）。新增 7 个用例守护页签/视图/无障碍属性/端点接线；`tests/test_human_centered_ui.py` 的 `.ctab` 与 `.table-wrap` 三属性约束对新增元素自动生效。

- **v0.30.0**：生产就绪自检（spec：docs/specs/production-preflight-v0.30.0.md）——上线前把「配了但没配对」的问题一次性暴露，而不是等业务同学踩到。`server/preflight.py` 提供 **34 项只读检查、分 10 组**：模型（Mock 未关、`LLM_BASE_URL` 指向、上下文窗口、`/v1/models` 可达）、认证（是否启用、有无 admin、引导管理员未下线、`AUTH_COOKIE_SECURE`、SSO 身份头缺 IP 白名单、部门头依赖身份头）、密钥（包签名、沙箱令牌、网关 master key 是否仍是 POC 默认、残留 `DEEPSEEK_API_KEY`、网关云端 fallback）、领域包（`unavailable`/`error`、签名信任、平台包齐全）、沙箱（可达、未带令牌被拒、执行模式、包依赖在容器内齐全）、连接器（启用入站必须有密钥、出站 URL 合法）、目录（LDAP 必须 ldaps、配置完整、证书校验）、数据库（`STATE_BACKEND`、`CHECKPOINTER`、连通性）、日志（文件开关、目录可写、保留天数）、存储（`data/` 可写）。**只读**：不改 `.env`、不签包、不启停容器，不回显任何密钥值，网络探测单次 2s 超时。**两种入口**：CLI `python tools/preflight.py`（`--json` / `--strict` / `--skip-network` / `--only`，退出码 0/1/2 可直接做上线门禁）与 admin 端点 `POST /api/admin/preflight`（写审计「生产自检」）。每条失败/警告都带可执行的修复提示。配套重写 `docs/PRODUCTION.md`（原为 v0.17.24 时代，清单缺 v0.20–v0.29 六项交付）：新增上线前自检章节与 34 项分组表，验收用例由 12 条扩到 20 条（补沙箱依赖自动构建、记忆、连接器双向、AD/LDAP、包市场、错误日志、自检本身）。新增 41 个用例。

- **v0.29.0**：系统错误日志（PLAN 6.9，spec：docs/specs/6.9-error-log.md）——服务后台运行时日志不再丢失：应用日志统一写入 `logs/pap-YYYYMMDD.log`（按日切换、默认保留 7 天、追加模式，重启后历史仍在）；root 级别由 `LOG_LEVEL` 控制（默认 INFO），控制台只留 WARNING 及以上，`httpx`/`urllib3`/`asyncio` 等第三方 logger 装配期临时降噪、退出时还原。**未处理异常统一出口**：全局异常处理器把完整调用栈写日志（`logger.critical(..., exc_info=exc)`），对外只返回 `{"error":"internal error","request_id":"..."}`，不泄露异常类型、路径与栈；请求 ID 可由 `X-Request-Id` 传入，否则自动生成并回显。**查询端点** `GET /api/admin/logs`（admin 专属）支持 `level`（最低级别）、`since`/`until`（epoch 毫秒）、`q`（关键字，大小写不敏感）、`page`/`size`（1–200），逐文件读末 `LOG_MAX_QUERY_LINES` 行、traceback 续行归并、单条截 `LOG_MAX_ITEM_CHARS`，返回 `{total,page,size,items,files}`。**审计联动**：达到 `LOG_AUDIT_LEVEL`（默认 CRITICAL）的日志自动写 `audit_log`（`action="系统错误"`，target 为 `"<METHOD> <path>"`，detail 存消息 + traceback 尾部 200 字），线程局部防递归。配置：`LOG_FILE_ENABLED`、`LOG_DIR`、`LOG_RETENTION_DAYS`、`LOG_LEVEL`、`LOG_AUDIT_LEVEL`、`LOG_MAX_QUERY_LINES`、`LOG_MAX_ITEM_CHARS`；`logs/` 已加入 `.gitignore`。新增 10 个用例。

- **v0.28.0**：沙箱镜像自动构建（PLAN 7.4，spec：docs/specs/7.4-sandbox-image-autobuild.md）——领域包声明 `requires_modules` 后不再需要手工改 `sandbox/Dockerfile`：Agent 汇总全部已启用包的依赖（含因缺模块而 `unavailable` 的包，它们正是要修的对象）→ 规范化去重（模块名白名单正则，拒绝 `-` 开头 pip 选项与换行注入）→ 原子写入 `sandbox/requirements.pack.txt` → `docker compose build --build-arg SANDBOX_PIP_INDEX_URL=...` 重建并 `up -d`。触发方式：admin 端点 `POST /api/admin/sandbox/rebuild`（`dry_run` 默认 true，只汇总写清单）或对话内内置工具 `rebuild_sandbox_image`（走审批门）。**校验口径与执行环境对齐**：此前只查 Agent 主进程 `importlib.find_spec`，而工具实际跑在沙箱容器里；现在 local 模式查主进程、sandbox 模式查沙箱新增的 `GET /modules` 端点（容器内真实结果，30s 缓存），沙箱不可达时按缺失处理（fail-closed，不静默降级）。错误文案按口径区分（`pip install` / 重建镜像 / 恢复沙箱）。配置：`SANDBOX_AUTO_BUILD`（默认 false）、`SANDBOX_PIP_INDEX_URL`、`SANDBOX_BUILD_TIMEOUT`、`SANDBOX_REQUIREMENTS_FILE`、`SANDBOX_COMPOSE_FILE`；`/api/health` 新增 `sandbox_auto_build`，包信息新增 `requires_modules` / `dependency_mode`。新增 27 个用例；真实验收：声明 `requires_modules: [requests]` 的包从 `unavailable` → 一键重建镜像 → 沙箱 `GET /modules` 返回 `{"requests": true}` → 包工具在沙箱内成功 import 并完成一次真实 HTTP 调用。基础依赖由 `sandbox/requirements.base.txt` 锁版本（`fastapi==0.165.0` / `uvicorn[standard]==0.54.0` / `opentelemetry-api<1.46`）——验收期实测未锁版本会拉到不兼容的 fastapi 0.165.1 + otel 1.46.0，容器内 `/health` 与 `/run_tool` 全部 500。

- **v0.26.0**：企业连接器（PLAN 7.1，spec：docs/specs/7.1-enterprise-connectors.md）——把「接一个企业系统」从改代码变成写一个 JSON：`connectors/<name>.json` 声明 transport（`http` 主进程直连 / `mcp` 独立子进程，stdio 或 streamable_http）、出站工具、RBAC（角色 + 部门双维，admin 放行）、是否走审批、入站 webhook 密钥。改 `enabled` 后下一轮对话热加载（注册表签名并入 Agent 热重载检测）。**双向交互**：出站是 Agent 调连接器工具（审计留痕，可选审批门）；入站是 `POST /api/connectors/inbound/<name>`，HMAC-SHA256 验签（`HMAC(secret, "<timestamp>\n<body>")`，300s 时间窗，常量时间比较，64KB 体上限，未配密钥 503），验签通过后把消息当作一轮用户对话跑 Agent 并按需回调回复；遇审批立即中止返回 `approval_pending`，绝不自动批准。出厂两个示例（均默认关闭）：`im-notify`（HTTP 双向）与 `db-query`（MCP 只读库查询，仅单条 SELECT/WITH、`mode=ro`、行数上限 100）。新增 `GET /api/connectors` 与 `/api/health` 的 `connectors` 字段。新增 22 个用例，全量 1333 passed / 28 skipped；真实模型验收：出站工具调用、MCP 子进程查询、入站 webhook + 回调均跑通。

- **v0.24.0**：从文档生成流程 + 人工节点（PLAN 4.3，spec：docs/specs/4.3-doc-to-workflow.md）——上传制度/接口文档，模型阅读后生成流程草稿（`drf-*`），人工确认（校验来源文档哈希）后落盘启用；流程落到 5.1 编排引擎，角色由文档内容决定（`roles[].type: human` + `user_mapping`，`department` 留空不限部门）。人工节点支持暂停等待（`waiting` 状态）、对话内处理（「同意」「驳回」「已完成」结构化解析）、驳回终止、结束通知（只发发起人与实际处理人）；含 human 角色流程后台执行，发起人立即返回。前端新增「待办」tab（15s 轮询 + 对话结束刷新）与「流程」tab（纵向节点卡展示状态色、角色、处理人、决定与意见），待办卡含申请内容、前序步骤产出、申请材料预览与「查看流程图」按钮；进度状态新增 `waiting`。流程图数据落 `workflow_instances.steps_json`，新增 `GET /api/workflow-tasks/instances[/...]`（admin/发起人/候选人/处理人可见）。自动测试 41 + 15 例新增，全量 1294 passed / 28 skipped。人工验收：上传制度 md → 草稿 `drf-ced5e95a3dbc` → 确认 → 实例 `wfi-c2e4865cf099` 五步人工处理完成 → `completed`、aggregate 汇总落库；页面复核待办卡「查看流程图」按钮与 waiting 节点实时刷新通过。

- **v0.20.0**：用户记忆沉淀与召回（PLAN 8.1，spec：docs/specs/8.1-user-memory.md）——对话中显式「记住…」指令写入用户记忆（偏好/事实/项目/上下文四类），按用户隔离存储（SQLite/Postgres 双后端）；新会话开场自动召回启用记忆注入系统提示（注入量控制 ≤2000 tokens，可经 `MEMORY_MAX_TOKENS` 调整）；控制台新增「记忆管理」页签，支持查看/编辑/删除，普通用户仅见本人、管理员见全量；记忆支持过期机制（默认 90 天）与启用/禁用开关；创建/编辑/删除操作全部记入审计（不含内容明文）。新增 8 个验收用例（AC1-AC8），全量 1231 个用例通过（28 skipped 语义不变）。
- **v0.21.0**：记忆智能管理（PLAN 8.3，spec：docs/specs/8.3-memory-smart-management.md）——相似记忆自动检测（中文滑动窗口分词+英文空格切分，关键词重叠判定）；合并记忆 API（POST /api/memories/merge，保留指定 ID、删除其余，审计记录 memory_merge）；过期记忆启动自动清理（expires_at < now 物理删除，审计记录 memory_expire）；记忆注入按分类加权排序（preference > project > fact > context）；控制台「记忆管理」页签显示合并建议（相似记忆对列表，一键合并）。新增 5 个验收用例（AC1-AC5），全量 1237 个用例通过（28 skipped 语义不变）。
- **v0.22.0**：admin 跨会话操作通知（PLAN 8.4，spec：docs/specs/8.4-admin-session-notification.md）——隐私合规增强：admin 查看/介入他人会话时，系统向归属用户发送会话内通知（对话底部居中的卡片式横幅「管理员操作提醒」，🔔 图标 + 滑入动画，含操作人/时间/操作类型，✕ 确认消除）；通知持久化到 session_notifications 表（SQLite/Postgres 双后端），用户可标记已读（不可删除）；查询/标记端点（GET /api/sessions/{id}/notifications、POST /api/sessions/{id}/notifications/{nid}/read）仅归属用户可见；审计日志记录 admin_view_session（复用 6.3 框架）。新增 5 个验收用例（AC1-AC5），全量 1242 个用例通过（28 skipped 语义不变）。
- **v0.23.0**：记忆 LLM 判重（PLAN 8.5，spec：docs/specs/8.5-memory-llm-dedup.md）——两级判重架构：关键词规则前置过滤降成本 → LLM 语义三级裁决（duplicate/uncertain/distinct）。确定重复自动合并（保留新条目，审计 actor=system），拿不准交用户判断（对话流内回复「合并」经新增 merge_memory 工具当场执行，审计 actor=当前用户），确定不重复静默（「我喜欢中文」与「我讨厌中文」不误合并）；覆盖缩写场景（「PostgreSQL」与「PG」）。LLM 调用失败 fail-safe 按 uncertain 处理（交人判断，绝不自动合并）；判重模型可配（`MEMORY_DEDUP_MODEL`，默认复用主模型）、候选对上限（`MEMORY_LLM_DEDUP_MAX_PAIRS` 默认 10）、超时（`MEMORY_DEDUP_TIMEOUT` 默认 10s）成本控制。控制台合并建议改走服务端 `GET /api/memories/similar`（仅展示 uncertain 对）。新增 7 个验收用例（AC1-AC6b），全量 1249 个用例通过（28 skipped 语义不变）。

- **v0.19.0**：run ↔ 业务对象归因（PLAN 6.7）——每次流程执行把 `workflow_instances.instance_id` 写入模型调用计量行的 `task_id`，手动与自动触发的同一次实例内多次模型调用、多个 run 都归到同一业务对象；用量接口在既有用户/会话/运行视图外新增按流程实例聚合的 `by_task` 视图，可回答「这件事花了多少 token 与金额」。历史记录与普通对话保持空 `task_id`，不参与实例聚合；实例留存失败时继续执行且不虚构归因；SQLite 老库与 PostgreSQL 6.4 schema 均幂等补列/索引。

- **v0.18.0**：业务状态库 PostgreSQL 化（PLAN 6.4）——会话、审批、用户、审计、租约锁、流程实例、调度与用量共 14 张业务表支持 PostgreSQL 后端；默认 SQLite 部署不变，显式设置 `STATE_BACKEND`/`USAGE_BACKEND=postgres` 后不回退、连接失败即报错。提供一次性迁移 CLI，先备份 SQLite 再建幂等 PG schema、拒绝覆盖已有数据并分批复制全部表；金额/epoch 时间列使用 `double precision`，修复用量按运行聚合在 PG 下的裸列兼容问题。SQLite 全量回归通过；PostgreSQL 16 门控 12/12 通过，真实双进程会话/审批互通验收完成，可用于跨机多节点共享状态部署。

- **v0.17.54**：依赖安全下限升级——把运行框架使用的 MCP 依赖下限抬到已发布的修复版，并锁在现有 MCP 1.x 兼容线内：低于修复版的依赖存在一处权限校验缺陷，升级后该风险消除；加上界后也不会被解析到需要另一条 MCP 主版本的版本线。工具注册与本地 MCP 工具调用行为不变（`get_city_weather` 的注册集合与返回内容与升级前一致）。新增 4 个依赖约束用例，全量 1202 个用例通过（20 skipped 语义不变）。

- **v0.17.53**：用量视图展示等待时长（PLAN 6.8 补充）——聊天结束时的用量提示新增「模型耗时」与「端到端等待」并列展示；「☰ 记录 → 用量」新增按运行列表，逐条标出该次运行是完成、失败还是已取消，并显示模型耗时与端到端等待。没有记录到等待时长的历史运行显示「未观测」，不会用 0 秒冒充瞬时完成；取消的运行单独标出，不混进完成。

- **v0.17.52**：run 墙钟时长（PLAN 6.8）——每次对话运行结束后，用量数据中新增该次运行的端到端等待时长（从开始执行到结束的总时间，含工具执行、多角色编排与审批等待），与原有的模型调用耗时分别留存，便于区分「模型算得慢」还是「整体等得久」。正常完成、出错、用户中途取消三种结束方式都会留下记录；取消只体现在墙钟记录里，不计入失败率。历史运行没有观测到墙钟的显示为「未观测」，不会写成 0 秒冒充瞬时完成。等待时长的写入失败不影响对话本身。

- **v0.17.51**：文档生成流程（PLAN 4.3）——上传制度或接口文档后，助手读取文档并生成流程草稿，角色与步骤来自文档内容、不套固定模板；草稿须由人确认才启用（全局草稿仍走审批，发起人不能自批），也可随时丢弃；生成失败不留半成品定义。

- **v0.17.50**：执行期空产出显式标记（PLAN 5.2，5.1 补丁，4.3 前置，单独提交与版本记录）——流程步骤引用的上游产出为空或缺失时，下游提示里会明确写出「上游步骤 X 输出为空」，不再静默跳过，下游可以区分「上游没有产出」与「没有引用上游」；并行扇出的来源步骤没有产出、退回按总任务执行时，子任务提示同样标注该来源为空，兜底方式保持不变。执行结果判定不受影响：空产出不算失败，不改变完成状态、失败步骤与实例终态；串行、并行与汇总步骤在产出非空时的既有行为保持不变。新增 4 个离线用例，5.1 全量回归 122 个用例通过（含存量编排等效基准，0 skipped），4.3 联动用例由红转绿。

- **v0.17.49**：定时/事件触发（PLAN 4.2，spec：docs/specs/4.2-scheduled-triggers.md，五项取舍经用户裁决）——流程定义在手动触发之外新增两类自动触发：①定时任务——在对话里就能登记（可查看、可删除），最小间隔 60 秒；首次执行时间为登记时刻加间隔，之后按间隔循环，助手会回报下次执行时间。停机期间错过的执行不补跑，跨周期推进不追赶，时钟回拨也不会误触发；②文件上传自动触发——登记时指定一个上传范围，可再按文件名筛选（如只处理 `*周报*.docx`）；该范围内上传 docx 并完成解析后自动执行流程。自动触发失败只影响本次执行，上传本身照常成功、响应不受影响；③触发结果可查——每次自动触发都留一条记录：已触发（附创建的流程实例）、已跳过、已拒绝（附原因），可按调度查询；执行结束后同一条记录会补记最终结果（完成/失败/停机取消），进程重启也会把上次中断的触发标为「结果未知」而不是一直悬空；同一文件、同一定时点重复派发不会重复执行；④权限与身份随行——只有审批者/管理员能登记定时任务；每次执行前都重新核对该账号是否仍存在、是否已过期、角色是否仍达标、部门是否仍在可见范围，调岗、降权、停用、过期后自动拒绝并留痕，不会沿用登记时的旧权限；⑤执行历史可区分——自动触发生成的流程实例会标明触发方式（定时/文件事件）与计划执行时点，与手动发起的历史一眼可分；⑥运行更稳——同一流程上一轮还没跑完时，新的一次不会叠加执行，会记「已跳过」并说明原因（不同调度引用同一流程同样互斥，同一触发重复派发也不会重入；运行中的长任务不会被误判超时而遭并行接管，遗留的「执行中」状态只在进程重启时统一清理）；文件触发的流程可在任务内容里引用本次上传文件的路径、事件编号与上传人（不会暴露文件全文）；每次自动执行都有独立运行编号，日志、用量与实例可逐次对上，触发记录也会关联该次运行编号——被接替的旧执行补记终态时不会误改新一轮的结果；多进程部署时自动停用定时循环并告警（避免重复触发），进程重启会清理上次中断遗留的「执行中」实例；未接入真实模型（Mock 模式）时不产生空实例，只在触发记录里标注「已跳过（需要真实模型）」。触发记录表设 10 万条容量上限，超出自动裁最旧。新增 64 个离线用例，调度模块覆盖率 100%，全量 1017 个用例通过（18 skipped 语义不变）。

- **v0.17.48**：v0.17.47 复核整改（复核报告：docs/reviews/2026-11-06-v0.17.47-4b4ddaa-review.md，处置记录：docs/reviews/2026-11-06-v0.17.47-4b4ddaa-review-response.md）——N1/N2/N4/N5/N6 复核通过，N3 剩余缺口（P2）修复：定义校验对任意合法 YAML 输入保持「只拒绝、不崩溃」——混合类型顶层键、步骤/汇总角色与 fanout 来源的非字符串值、汇总输入的非字符串元素等四类畸形输入此前可使校验抛异常并拖垮整个定义发现工具，现全部按定义错误拒绝；加载边界另加结构化异常兜底作最后防线，并修复错误分支对畸形定义计算内容哈希的同源崩溃（自查发现）。红测试先行（修复前 6 条用例全红，与报告独立复现一致），全量 951 个用例通过（18 skipped 语义不变）。

- **v0.17.47**：v0.17.46 外部审核整改（审核报告：docs/reviews/2026-11-05-v0.17.46-3ddfaad-review.md，处置记录：docs/reviews/2026-11-06-v0.17.46-3ddfaad-review-response.md）——N1–N6 六项边界问题全部按报告建议修复：①代际栅栏中止的实例不再留存中止前的部分产出（与验收标准「无产出留存」收敛）；②参数长度上限对显式值与默认值同口径生效，超长字符串默认值在定义校验层即拒绝；③列举工具只展示可执行定义（语义无效定义不混入），单个损坏或畸形定义文件不再拖垮整个发现工具；④触发入参中 falsy 非字典（空列表/空串/0）不再被静默归一为空对象，统一按类型错误拒绝；⑤聊天页进度状态行不再提前创建空回答气泡，回答气泡仍在首个 token 时创建（工具调用标签先于回答显示的既有顺序恢复）；⑥周报汇总示例 highlights 默认值对齐规格「默认空」。红测试先行（修复前 11 条用例全红，留痕于 spec §6.2），全量 945 个用例通过（18 skipped 语义不变）。

- **v0.17.46**：流程定义与固化（PLAN 4.1，spec：docs/specs/4.1-workflow-solidification.md，五项取舍经用户裁决）——在通用编排引擎之上把重复流程固化为参数化、可留存、可发现、进度可视的定义：①参数化定义——流程可声明 params（名称/类型/必填/默认值）与 task_template，触发参数严格校验（缺必填/未知参数/类型不符/超长一律拒绝且不创建实例），模板单遍字面替换（不递归、不求值，参数值中的 `{{...}}` 原样保留）；②实例留存——每次成功触发在 STATE_DB 记一行实例（定义/发起者/参数/状态/各步产出/摘要/错误/时点，产出与摘要按 2000 字、错误按 500 字留存），落库尽力而为、写失败只记日志不阻塞执行，状态机 completed/failed/aborted（栅栏中止与预算耗尽各自归类）；③历史查询——`list_workflow_instances` 工具按定义过滤、限量倒序（上限 100），普通用户仅见本人发起的实例，approver/admin 见全部；④步骤级进度可视——每个步骤与汇总步执行前后发进度事件（步骤序号/总步数/状态），SSE 白名单透传为 progress 事件，聊天页编排执行期间原地更新步骤进度行；⑤可发现触发——`list_orchestrations` 工具按身份列出可见定义与参数声明（user 见个人+全局、approver/admin 见全部、开放模式仅全局），损坏 YAML 跳过不崩溃；⑥示例流程周报汇总（orchestrations/weekly-report.yaml：week 必填/highlights 默认「无」两参数，采集→写作两串行步骤，依赖恒启用的平台包工具）。安全边界延续 5.1：子角色仅安全工具清单、触发校验 fail-closed、实例留存不改变执行权限。TRAE-code-review 双子代理评审 3 候选：修复 1 项（参数校验函数死返回值移除）、证伪排除 2 项（实例行读身份 ContextVar 与 usage.record 既有下传约定同口径 / 前端进度行空泡边界在真实流序不可达）。新增 44 个离线用例，全量 935 个用例通过（18 skipped 语义不变），新代码覆盖率 orchestration 92% / tools_admin 97%。

- **v0.17.44**：通用多角色编排引擎（PLAN 5.1，spec：docs/specs/5.1-general-orchestration.md，八项取舍经用户裁决）——多角色流程从配置文件或对话式 `create_orchestration` 工具定义（名称/版本/角色/步骤/可选汇总/并发上限），角色按「规划→并行执行→汇总」或任意串行阶段分工；`run_orchestration` 按定义执行，旧的 `orchestrate_subtasks` 原样保留作回归基准。安全边界：子角色只能用安全工具清单（读文件/列文档/存产出/有权限的领域包工具/白名单 MCP），删除/审批/管理类工具在定义校验与执行两层都被拒绝；子执行身份是发起者不可变身份快照，定义作者权限不放大发起者的检索范围，全局定义创建走审批、个人定义自助，编排不绕过审批与沙箱令牌，沙箱不可达即拒绝启动；并发受定义上限与全局硬顶 4 约束，失败即停不自动重试；用量全部计入发起者父 run 并标 `source=orchestration`。内置调研与审核-修订-复核两份示例定义。TRAE-code-review 双子代理评审 10 条候选（8 条主清单 + 2 条补充）全部确认并修复：包工具静态白名单、执行层安全清单兜底、fanout 子任务数不被并发硬顶截断、角色工具缓存键补 role_id、预算按真实模型调用计数、代际/预算中止点名失败步骤、重名包工具元数据先到先得、全局创建审批后二次存在性检查、代际中止补充产出/审批断言、包工具不得覆盖同名内置工具。新增 104 个离线用例，全量 888 个用例通过（18 skipped 语义不变）。

- **v0.17.43**：工程度量一期补齐（S2/S3/S5）——①S3 端点拒绝映射落地并补缺口：按 `server/main.py` 与 `server/routes/*.py` 实际注册的 35 个端点建 `docs/reviews/endpoint-deny-mapping.md`，31 个有真实拒绝用例覆盖、4 个公开端点、0 纯缺口；新增 `tests/test_endpoint_deny_gaps.py` 32 条用例，补齐管理端五个写端点专属 401/403/开放模式 400（并断言被拒无副作用）、`/vendor/{name}` 穿越 404（`%2E%2E` / 反斜杠真实构造）、approvals/uploads/usage 未认证 401、logout 未认证 401、audit/export 401 与 approver 403。②S2 覆盖率三文件达标：skills 85%→99%、custom_tools 82%→100%、sandbox/server 81%→100%，整体 89%→92%，新增 53 条用例聚焦角色/域守卫、越权、非法输入、异常兜底与清理失败，不堆正向用例。③S5 依赖收敛：pypdf→6.21.4、langgraph-checkpoint-postgres→3.2.0，pip-audit OSV 复扫直接依赖命中 3→1（总命中 119/10 包→107/8 包）；fastmcp 1 条仍存（GHSA-7xgj-8392-5q4r），因 4.x 需先验证与 mcp 1.x 锁定行兼容，requirements.txt 与 ENGINEERING-METRICS 均留明确注记，不隐藏。TRAE-code-review 各批执行：A 批修复 2 项弱断言（改密被拒改查库断言散列为空、401 场景补目标用户未被改动），B/C 批无阻断问题。全量 784 个用例通过（18 skipped 语义不变）。

- **v0.17.42**：Cookie 生产化——后续轮次待办 #4（v0.17.37 rereview P2）整改，用户裁决五项全按建议：①改密即全端登出——`set_password` 清空该用户全部 pat- 登录令牌（与 `revoke_user` 同口径），防改密/重置后旧浏览器会话续存至过期，admin 重置密码端点与 CLI `passwd` 同路径生效（CLI 提示同步新语义）；②Secure 全链路收口——`AUTH_ENABLED=true` 且 `AUTH_COOKIE_SECURE=false` 时启动 WARNING 告警生产 HTTPS 须开 Secure（不阻断本地 HTTP 开发，与 SSO 白名单告警同一惯例），`.env.example` 补 `AUTH_COOKIE_SECURE` 条目，PRODUCTION.md 补 HTTPS/反向代理前置要求（反向代理可终止 TLS、Agent 继续监听 HTTP——Secure 仅浏览器侧语义），SECURITY.md 新增 7.7 部署红线检查项；③会话策略经裁决固化并写入部署文档——固定 TTL（默认 12h）到期强制重登录不滑动续签、同一账号多端并发登录无上限（登出只注销当前端，吊销/改密全端失效）、登录响应体 token 字段维持保留（v0.17.37 既有裁决，程序化 curl 兼容）。TRAE-code-review 双子代理评审 4 候选：修复 2 项（AC15 补 auth_tokens 行数硬断言 / CLI passwd 提示同步全端登出语义）、有意保留 2 项（跨进程改密竞态窗口与 revoke_user 同口径既有存在非本次引入 / 测试默认配置下告警日志噪音）。新增 6 个用例（AC15 改密全端登出 ×3 + AC16 启动告警 ×3），全量 694 个用例通过（18 skipped 语义不变）。

- **v0.17.41**：共享技能审批收口 + 审批职责分离——后续轮次待办 #2（复核报告 §2 P1 + v0.17.38 spec「不做」注）整改（spec：docs/specs/security-hardening-v0.17.41.md，用户裁决四个取舍点全按建议）：①共享技能写入统一审批——`tools_admin.create_skill` 非专属域分支（approver/admin/开放模式写全员可见的通用 `skills/`）包 `approval.require_approval` 审批门（args 含名称/描述/overwrite/指令前 300 字预览，与 create_custom_tool 同口径），批准后才落盘；user 角色专属域路径保持自助免审批（影响面限于本人原则不变），存储函数 `skills.create_skill` 保持纯写盘（审批门在工具入口层）；②审批发起/批准职责分离——`approval.resolve` 增加自批校验：发起者身份可判定（非 NULL、非 anonymous）且等于决议人时一律 forbidden（全部审批类型统一分离，不维护高风险豁免清单），堵「admin/approver 自审自批」；豁免面：开放模式（双方 anonymous，SECURITY.md 标注）与存量 NULL user_id 记录；硬分离不加配置开关，部署要求至少两名决议角色（SECURITY.md 8.4）；③mock 演示流审批创建改走代际栅栏——`mock_stream` 透传 session_id/generation，三处演示审批点改 `create_approval_fenced`，栅栏拒绝即中止演示不创建 pending；此后无栅栏 `create_approval` 仅存于 agent.py 防御分支（generation=None，生产不可达）与测试；mock 技能演示剧本同步改「审批后落盘」（与 create_pack 演示同构）。POST /api/skillpacks 通用导入本轮不做（spec 记「不做」，SECURITY.md 8.5 标注已知取舍）。TRAE-code-review 双子代理评审 4 候选：修复 2 项（C1 mock 演示流批准决议后执行前缺代际终局再校验——审批等待期间会话被删仍会在已删会话上落盘，与真实路径 spec 3.4.3「决议落库后再校验」口径不一致，mock 四处审批点补 _fenced_off 终局校验 + 批准与删除竞争防线用例 / C2 create_skill 审批卡片展示原始入参与落盘规范化名不一致——先 strip().lower() 再进审批，对齐 create_pack）、有意保留 1 项（C3 tools_admin 与 skills 两侧分流判定重复——同一对 ContextVar 求值恒等，与 _file_sig 务实重复先例同级）、证伪排除 1 项（C4 认证模式空 username 决议绕过——main.py:162-164 未认证 401，空 username 仅开放模式既有约定）。新增 9 个用例（AC1-AC6 共 8 个 + 评审防线 1 个），修订 1 个（mock 技能演示按新口径），全量 686 个用例通过（18 skipped 语义不变）。

- **v0.17.40**：v0.17.39 外部复验整改（复验报告 8.6/10，4 新发现 + 2 观察项，处理记录：docs/reviews/2026-11-02-v0.17.39-8bba994-review-response.md）——3 项真缺陷 red-test-first 修复：①Mammoth 消毒器重复属性绕过（中）：`dict(attrs).get()` 取末次校验、输出全量保留，「危险在前、掩护在后」可注入危险 URL；现校验与输出同取首次出现（浏览器 first-wins 语义），同名属性只发首个。②FencedCheckpointer aput/put 吞返回值（中低）：langgraph 契约返回 RunnableConfig，aupdate_state/fork 路径依赖，已补透传。③alist 经委托包装成 coroutine（低）：基类 alist 是 async generator，aget_state_history 历史回溯路径会 TypeError，改为显式生成器直传。1 项设计权衡用户裁决收紧（N4，对外行为变更，fail-closed 方向）：存量混合会话（首条 anonymous + 后续真人发言）回填 owner 归**最早非 anonymous 发言者**，不再归 anonymous 触发「任意登录用户可读写」宽恕；纯 anonymous 遗留会话宽恕保留——仅影响 v0.17.37 前存量数据，即后续轮次待办 #3「存量混合归属收紧」交付。1 项观察项用户裁决修复（O1）：MOCK_LLM 演示分支补代际 fencing 校验，与真实模型路径同口径。O2（anonymous→admin 缺位契约）维持 v0.17.9 既有取舍。新增 8 个用例，全量 677 个用例通过（18 skipped 语义不变）。

- **v0.17.39**：SSO 身份一致性（请求级不可变身份快照）——后续轮次待办 #1（复核报告 §2 P1，架构审核报告 §5）整改：此前 HTTP 层 `resolve_identity` 让受信 SSO 部门头覆盖本地表，执行层 `current_role()/current_department()` 却按用户名重查本地表重建——调岗后同一请求两层口径不一致，破坏最小权限与撤权及时性。现引入 `usage.Identity`（frozen dataclass：username/role/department/auth_source∈{sso,bearer,cookie,open}）+ `usage.current_identity` ContextVar：中间件解析一次 → chat 端点构造快照（auth_via 映射 header→sso）→ `stream_reply(identity=...)` 注入 → 执行层只读快照、禁止按用户名重查本地表（AC6 以 user_by_name 爆炸固化），HTTP 层与执行层同源（调岗即时生效）；SSO 空部门头 fail-closed——已配置 `AUTH_IDENTITY_DEPARTMENT_HEADER` 即视 IdP 为部门权威，空头值以空生效不回退本地表（空部门不命中任何部门白名单，opt-in 行为变更见 SECURITY.md）；凭据优先级 SSO 头 > Bearer > Cookie 既有行为固化（SSO 用户不存在 401 不回退 / Bearer 失效回退 Cookie / 非白名单来源身份头忽略，AC5 四子案例真实 HTTP 断言）；ContextVar 并发隔离双流交错用例固化（AC4）；非对话路径（快照为 None：测试/回放/后台）维持既有契约不变。TRAE-code-review 双子代理评审 4 候选：修复 1 项（开放模式 identity.username 固定 "anonymous" 与自报 user_id 分叉 → 对齐，附 AC5⑥ 用例）、证伪排除 2 项（ContextVar 无 reset 泄漏——每请求独立 task 复制上下文 / admin 快照注入——Identity 仅 chat 两处构造、认证分支 role 恒本地表）、有意保留 1 项（SSO 空部门头行为变更属 spec §3.5 有意取舍）。新增 8 个用例（AC1-AC6 共 7 个 + 评审修复 1 个），全量 669 个用例通过（18 skipped 语义不变）。

- **v0.17.38**：删除与在途 chat 并发的终局语义（代际 fencing）——11-01 v0.17.37 提交后复核报告 §1 P0 整改（复核报告：docs/reviews/2026-11-01-v0.17.37-commit-rereview.md，用户裁决优先于 SSO 身份一致性）：v0.17.37 的 tombstone 只拒绝新请求、不终止在途写入——DELETE 返回成功后仍可能出现新 checkpoint、新 pending 审批、新 assistant 消息。现引入 `session_meta.generation` 删除代际（删除时递增、唯一递增来源，ID 永不复用下「已删除」与「代际变旧」严格等价），chat 开场绑定当前代际，四类提交点提交前终局校验、旧代际 fail-closed：**消息写入与审批创建**各以单事务 `BEGIN IMMEDIATE`「先取写锁再校验再写入」，与 mark_deleted 写事务互斥（关闭 check-then-act 竞态，不存在「删除完成后落库 / 新增 pending」中间态）；**checkpoint 层** FencedCheckpointer 委托代理在 aput/aput_writes/put/put_writes 写点拦截 tombstoned 线程（直接继承 BaseCheckpointSaver 过图编译期 ensure_valid_checkpointer 的 isinstance 校验——实现期回归暴露、spec 已回写修订注；基类 NotImplementedError 占位方法批量显式委托，with_allowlist 派生 saver 重套栅栏）；**危险工具执行点** stream_reply 三栅栏（每轮模型调用前 / interrupt 审批创建前 / 批准决议 resume 前——批准与删除竞争时绝不 resume，审批留 approved-unexecuted 交 abandoned 扫描）；开放模式 tombstone chat 同口径终局拒绝（语义统一）。tombstone 进程内缓存（一经删除永不复活，重复校验零 DB 开销；conftest 随测试库切换清空防跨库污染）。红测试先行 3 类确定性并发用例（流中途删除 / pending 后删除 / 删除与批准竞争，全事件驱动零 sleep）。TRAE-code-review 双子代理评审 8 候选：修复 2 项（SessionDeletedError 冒泡被误报为「模型调用失败」→ 文案归一 / with_allowlist 休眠路径（LANGGRAPH_STRICT_MSGPACK）栅栏静默丢失 → 防御性重套，各附回归防线用例）、证伪排除 4 项（删除清理顺序孤儿窗口经 BEGIN IMMEDIATE 写锁全序实验证伪 / except OperationalError fail-open 证伪——锁超时抛在 BEGIN 语句、fail-closed / 函数内 import json 与既有模式一致非冗余 / discarded 补发 error 的断连重入实验证伪）、有意保留 2 项（每次 checkpoint 写的全套 schema 探测与开场多次连接的性能权衡——栅栏正确性依赖每次实查，POC 单机每轮累计 <20ms）。新增 10 个用例（AC1-AC6 共 8 个 + 评审防线 2 个），全量 661 个用例通过（18 skipped 语义不变）。

- **v0.17.37**：会话删除生命周期封禁与知识库原文 XSS 防护——11-01 架构审核报告判定 P0 两项安全阻断全部修复（报告 §9 整改顺序第 1 步）：**P0-1 删除会话后复用 session_id 可接续旧模型上下文**——引入 session_meta 所有权表（会话归属不再从消息记录推断，admin 接管不漂移所有权），删除即 tombstone 永久封禁（永不物理删除，封禁一切复用含 admin，跨重启持续有效），`_purge_session` 五覆盖面清理（展示消息 / checkpointer 物理删除双后端同口径 / 进程内压缩摘要缓存 / 挂起审批 fail-closed 转 rejected / 会话租约行），新会话 ID 改 `secrets.token_hex(8)` 不可预测，存量会话按最早 user 消息作者回填归属，锁外快查 + 锁内终判双查（锁内 `register_session` 原子抢注防并发争抢同一新 ID）；**P0-2 知识库 Word 原文视图存储型 XSS + 凭据 localStorage**——docx 渲染页服务端拼接全转义（标题/路径/正文/锚点），Mammoth 前端转换输出不再直写 innerHTML、经 `POST /api/kb/sanitize` 服务端白名单消毒（stdlib 自研消毒器：标签/属性/scheme 三级白名单，主动内容连内容整体移除，对抗畸形标签、CDATA、URL 走私、实体走私等注入矩阵，离线部署零新增依赖），原文页 nonce CSP + X-Frame-Options，浏览器登录态完整迁移 HttpOnly Cookie（SameSite=Lax，凭据优先级 SSO 头 > Bearer > Cookie，Bearer 失效自动回退 Cookie 身份；CSRF 纵深——cookie 身份非 GET 请求必须带 `X-Requested-With`，跨站表单/导航无法伪造），前端删除 localStorage 凭据残留（pak- Key 仅存 JS 内存），SECURITY.md 8.1 如实改写。TRAE-code-review 双子代理评审 14 候选：修复 2 项（sanitize 端点 Content-Length 前置预检对齐上传端点先例，超限不再先读满 body / 快查存量分支与锁内终判统一 resolve_owner 最早作者口径，存量双作者会话合法属主不再被误拒）、证伪排除 12 项（login CSRF 实测不可达、adelete_thread 双后端原生支持、消毒器对抗注入矩阵全防、并发回填幂等等，均附实验证据）、rereview 遗留项（删除与在途 chat 并发的代际终局语义等）记录为后续轮次。新增 29 个用例（spec 26 + 评审修复 3），全量 651 个用例通过（18 skipped 含真实模型/Docker 门控及本机无符号链接权限的环境降级）。

- **v0.17.36**：包内链接拒收、技能加载快照与链接循环哨兵——外部复验判定 v0.17.35「R5 通过、R4/R6 部分通过、技能挂载链路有旁路」的三项问题全部修复：技能目录解析后必须仍在 `<pack>/skills/` 树内（`skills/x -> ../hidden` 等指向包内其他位置的目录链接两平台同形拒收，堵住「挂载目录不在 HMAC 载荷物理 skills/** 遍历内 → 技能可加载且包 signed」的 POSIX 签名盲区，实际挂载集合与签名/热检测/索引/加载四集合再次同一）；技能内容快照——包接受时单次读取 SKILL.md 物化快照（解析后真实路径键控），索引/直查加载/frontmatter 兜底三个服务入口只读快照零磁盘读取（快照缺失 fail-closed 拒绝），检测入口维持读盘但只算签名不返回内容，检查与读取之间换入指向包外的链接（TOCTOU）不再可能返回包外内容，换链窗口从进程生命周期收敛为重建周期且必经签名检测；包根链接循环不再中断热检测——scan_packs 每包收口落错误态条目（键形完整、健康包不受影响），包级与技能层签名落可比较哨兵条目（带来源标签与告警、异常变化触发重扫、故障恢复后自愈），验签遇循环 fail-closed 判 invalid，RecursionError 深层递归形态天然覆盖。TRAE-code-review 双子代理评审裁决：修复 5 项（注册显式空快照误判为无快照静默回落直读磁盘改 fail-closed / 哨兵键补来源标签与告警 / 兜底快照缺失告警对齐 / 「junction 无法自环」陈述失实经实测纠正并令 R9 真链用例 Windows 本机真跑 / 包级快照同 basename 裸名键嵌套别名串包改真实路径键控并补回归用例）、有意保留 1 项（重复注册空快照不覆盖旧快照的合并语义——空不覆盖合理且正常路径不可达，理由随 spec 第五节）、证伪排除 2 项（relative_to 构造性安全、错误态条目缺键消费方全部安全）、验证型确认 4 项（R7 拒收矩阵 / R8 三入口换链窗口闭合 / R9 异常收口完备 / 旧「即时可见」语义无残留）。新增 8 个用例（AC 7 + 评审 1），全量 622 个用例通过（18 skipped 中 2 项为本机无符号链接权限的用例环境降级）。

- **v0.17.35**：技能挂载同一集合与验签异常收口——外部复验判定 v0.17.34「两项核心整改闭环、技能挂载链路有旁路」的三项问题全部修复：领域包技能注册/索引/加载/签名统一同一份「已验证接受的具体技能集合」（此前注册共同 skills/ 父目录后三入口无过滤扫描，未声明或被解析拒绝的兄弟技能只要同包有一个有效技能就复活可见可加载，不依赖符号链接即可复现；现按清单声明的目录名集合准入，加载期对每个实际可加载的 SKILL.md 保留真实路径包含校验，目录链接拆分场景按真实父目录分组注册、合法技能不陪葬且三口物理一致）；签名验签路径资源读取异常（文件占用/权限/I/O，含 Linux surrogateescape 文件名的编码异常）fail-closed 判 invalid 并告警可定位、不再中断整个扫描链路，签名生成路径保持严格报错绝不静默签出残缺签名（调用方转明确错误文案、pack.yaml 不落任何签名行）；包级变更检测签名条目统一「规范化相对路径 + 内容哈希」二元组（此前只含内容哈希，附属文件纯重命名不触发热检测而强制重扫后 invalid，缓存与磁盘信任状态不一致；现与验签 HMAC 载荷同键、两层口径一致，relative_to 异常兜底退化绝对路径键、缓存经重建自愈）。TRAE-code-review 双子代理评审裁决 10 候选：修复 3 项带疑（签名键 relative_to 崩溃路径 / 单父目录前提被包内链接打破 / UnicodeEncodeError 穿透验签）、有意保留 1 项（未声明兄弟文件不在热检测载荷——无运行时读取通道，仅展示层陈旧）、证伪排除 4 项（C1/C4/C9/C10）、双确认无问题 3 项（C3/C7/C8），另有评审附注死分支清理 1 项（create_pack 强制模式签名三态收敛两态）。新增 12 个用例（AC 8 + 评审 4），全量 614 个用例通过（18 skipped 中 2 项为本机无符号链接权限的用例环境降级）。

- **v0.17.34**：领域包信任链闭环——外部复验判定 v0.17.33「四类闭环、包链遗留」的三项问题全部修复：技能层变更检测从 mtime 改内容哈希（skills.signature 此前可被「篡改 SKILL.md + 还原 mtime」完全绕过，读失败落 `'?'` 兜底，系上轮明示范围决策的补齐）；包级变更检测签名载荷补挂载技能目录全量文件（与签名验签的 skills/** 口径对齐，包级篡改技能内容触发重扫重验，强制模式下整包剔除）；领域包清单收敛到规范路径白名单——工具必须平铺 `tools/<文件名>.py`（与沙箱执行路径完全一致）、技能必须 `skills/<一级目录>`、提示词必须 `prompt.md`，非规范引用一律跳过并告警（此前清单可引用 `code/demo_tool.py` 等任意包内路径：挂载了但不在签名与检测载荷内，篡改后 status=ok 且 signed 双绿，且声明路径与沙箱实际执行路径可能指向不同文件）；技能 SKILL.md 叶子文件 resolve 后校验包目录包含关系（堵住叶子符号链接出包越界读取）。TRAE-code-review 双子代理评审裁决 7 候选：修复 1 项（Windows 混合分隔符绕过平铺白名单）、有意保留 2 项（三处 _file_sig 受循环导入约束的务实重复、junction 随 rglob 纳入载荷的 fail-closed 行为）、证伪排除 4 项（C1/C3/C5/C7，裁决与理由随 spec 第五节）；另有评审附注发现 1 项（技能清单条目去重）经确认修复。新增 8 个用例（AC 7 + 评审 1，另移除 1 个被内容哈希口径取代的 mtime 用例），全量 603 个用例通过（17 skipped 中 1 项为本机无符号链接特权的用例环境降级）。

- **v0.17.33**：安全加固复验闭环——外部复验判定 5 项部分修复全部落地：chat 会话归属在取得会话锁与租约后、首次写入前二次校验（封堵锁外检查与进锁写入之间的并发窗口，被拒以 SSE error 事件终止）；领域包资源路径解析增加包目录包含关系校验（`../`、绝对路径、符号链接出界一律跳过并告警，fail-closed）；自定义工具与领域包变更检测签名从 mtime 改内容哈希（封堵「篡改内容 + 还原 mtime」绕过，读失败落 `'?'` 兜底不打断对话）；自定义工具执行模式严格白名单（非法值按 sandbox 处理不再静默回退本地，含开发模式）；上下文压缩默认窗口对齐自带 vLLM 实际窗口 32768（128k 模型须显式配置）；知识库重建备份改复制、单次原子替换（任意时刻中断现役库必有一个在位）。同步修正 v0.17.32 版本记录中「包资源路径边界校验」的超前表述（该项实为本版落地）。TRAE-code-review 双子代理评审 4 候选：修复 2 项、补注释与测试 1 项、证伪排除 1 项（裁决与理由随 spec 第五节）。新增 10 个用例，全量 597 个用例通过。

- **v0.17.32**：安全加固——聊天接口增加会话归属校验，提供他人的会话 ID 不能读写该会话的模型上下文；用户文件目录名追加唯一哈希后缀，彻底消除不同用户名清洗后目录碰撞导致的文件域混淆（存量文件升级自动迁移）；自定义工具执行模式随运行模式联动：生产模式默认沙箱且沙箱不可用即拒绝执行，不再静默回退主进程（开发模式保留自动回退并告警）；领域包热重载时重新验签（包内资源路径边界校验当时未落地，v0.17.33 补齐）；网关主模型地址改为环境变量注入，容器部署下主链路不再依赖回退模型兜底；上下文压缩阈值与 vLLM 模型窗口基线对齐（32768），部署配置同步给出对应提示；知识库重建改为临时库构建加原子替换，重建失败自动回滚保留旧索引。新增 39 个用例，全量 587 个用例通过。

- **v0.17.31**：包与审批面板——管理控制台新增「包管理」页签：平台包与领域包全量清单（状态/信任级别/可用角色等管理视图字段），领域包可即时停用/启用（立即从 Agent 挂载链移除或恢复），停用名单持久化到本地状态库、服务重启不丢，平台包不可停用、状态异常的包修复后才可启用（页面隐藏只是体验层，服务端是防线）；新增「审批」页签：危险操作审批单全局池列表（全部状态历史可查，参数摘要截断展示、悬停看全文），待审批单可批准/拒绝、决议后状态即时更新，历史单只读；控制台按角色渲染——管理员见全部页签，审批人仅见审批页签（普通审批人徽章），普通用户整页拒绝视图；包启停与审批决议均落审计日志。新增 13 个用例，全量 546 个用例通过。

- **v0.17.30**：统一操作审计日志——登录成败（含来源 IP）、用户与 Key 管理动作、审批决议、文件上传/删除/下载、技能包导入、工具级文件保存与删除统一落本地审计表（独立于 Langfuse 观测，服务重启不丢）；管理控制台新增「审计日志」页签，管理员可按操作人/动作过滤查询并导出 CSV（Excel 中文不乱码），普通用户与审批人不可见也不可调；明文密码与 Key 绝不进审计，文件名只记域内相对路径；容量 10 万条自动裁旧，写入异常不影响登录等主流程。新增 18 个用例，全量 533 个用例通过。

- **v0.17.29**：管理控制台（用户与 Key 管理）——管理员在网页上完成用户全生命周期管理：新建用户、轮换 Key、重置密码、设角色、设部门、吊销账号，此前只有命令行才能做的操作全部收口到页面；明文 Key 仅在创建/轮换时展示一次并支持复制，关闭后无法再看；吊销立即生效且不可恢复；管理员不能对自己的账号改角色或吊销（防止误操作锁死管理入口）；普通用户与审批人既没有控制台入口、直接访问也会被拒绝；会话记录改为每个账号只能看到自己的（管理员除外，审批人同步收紧）；切换账号不再残留上一账号的聊天内容，切换弹窗可点窗口外取消。新增 30 个用例，全量 515 个用例通过。

- **v0.17.28**：聊天界面可用性优化——界面配色统一收敛为语义色体系（正常/警告/危险），次要文字对比度提升到无障碍标准，键盘操作时焦点位置清晰可见；输入框随内容自动增高（发送后自动收回），长文本不再被截断；待确认的审批卡片不再被历史记录面板遮挡；记录面板列表为空时显示明确提示。经浏览器实测与人工确认。

- **v0.17.27**：跨领域知识库共享——同一知识库可同时挂到多个领域包（如公司制度库同时服务人事包与财务包，各包出各自的检索工具与提示片段），各包独立授权：账号在任一声明包的角色/部门白名单范围内即可检索该库并点击出处定位；共享库各包必须使用不同的检索工具名，配置冲突时相关包拒绝加载并提示原因（fail-closed），不共享库的重名工具行为不变；包内工具清单重复条目自动去重，不误报冲突。新增 11 个用例，全量 485 个用例通过。

- **v0.17.26**：知识库按部门隔离——包的可见范围从「角色」单维度扩展为「角色 + 部门」双维度（pack.yaml 新增 `allowed_departments`）：人事部门账号能用人事库、财务部门账号能用财务库，互相检索不到对方内容；同一套边界同时作用于系统提示词、工具调用与出处原文定位三处，提示词注入也绕不过；未分配部门、配置错误的包一律不可用（fail-closed）；通用库仍对全员开放；调岗后下一轮对话即生效、无需重启或重新登录，知识更新后重导入索引即生效。新增 24 个用例，全量 474 个用例通过。

- **v0.17.25**：检索问答出处标注——回答下方的出处从「文档名·章节」细化为可点击定位的出处卡片：PDF 跳转到对应页、Word 还原原文排版并定位到对应段落、Excel/PPT/文本定位到对应片段；多知识库并联检索合并作答，出处卡片按库合并列出；出处卡片由系统在检索结果中直接生成、不经过模型转写，杜绝出处失真；原文定位访问受登录认证与包角色权限约束；检索无命中时如实说明、不编造出处。新增 29 个用例（28 离线 + 1 门控真模型），全量 450 个用例通过。

- **v0.17.24**：知识库文档入库管道——建索引从 Markdown/纯文本扩展到 Word/PDF/Excel/PPT/网页五类格式（一条命令统一入库，自动按标题/页/Sheet 分块）；检索升级为「关键词 + 语义」混合排序，口语化问法（非关键词直配）也能命中；语义引擎默认本地离线推理（断网全链路可用，内网可选配外部 embedding 服务，未配置时自动退化为关键词检索）；损坏文档、扫描件 PDF、老格式文档自动跳过并提示，不阻塞整库索引；单文件超限防护。新增 21 个用例（20 离线 + 1 门控真模型），全量 422 个用例通过。

- **v0.17.23**：计量加固——报表 CSV 导出防公式注入（部门名以 = + - @ 等字符开头时自动转义，Excel/WPS 打开不再被当作公式执行）；模型调用计时在中断场景的条目自动清理（超上限淘汰最旧，长期运行不累积，正常调用计时不受影响）。新增 2 个离线用例，全量 402 个用例通过。

- **v0.17.22**：run 健康度——用量明细新增单次模型调用耗时与成败状态，任务视图新增单次 run 的总时长与失败次数（时长为各次模型调用耗时之和，不含工具执行与编排间隙；run 墙钟等待时长另列 PLAN 6.8 后续交付）；调用失败也落明细可统计（token/金额记 0）；老计量库启动时自动补列不丢数据。新增 11 个离线用例，全量 400 个用例通过。

- **v0.17.21**：部门成本报表——用量统计新增按部门聚合视图（调用次数/token/金额），部门归属取账号当前部门（调岗即时反映），未设置部门的用户计入「未分配」不丢数据；新增报表 CSV 导出（UTF-8 带 BOM，Excel 直接打开不乱码，文件名含日期）。部门报表为管理视角，普通用户不可见；报表页面随管理控制台交付。新增 11 个离线用例，全量 389 个用例通过。
- **v0.17.20**：用量计量金额化——可配置各模型单价（输入/输出分别计价，元/百万 tokens），token 消耗按落账时单价折算金额并固化（价格调整只影响新记录，历史账可审计）；用量统计各视图新增金额字段；未配置单价的模型仅展示 token 不受影响，自建模型可配 0 记内部核算。新增 13 个离线用例，全量 378 个用例通过。
- **v0.17.19**：多 Agent 编排通用化——原调研专用能力扩展为通用子任务编排（工具更名 `orchestrate_subtasks`）：任意可拆分任务（多角度调研、方案对比、批量文档处理、多维度分析）均可拆为多个子任务并行执行后整合；任务过于简单时不强行拆分。并行执行、安全工具隔离、资源上限等机制不变。
- **v0.17.18**：领域包按角色限制使用范围（包级 RBAC）——包声明可配置允许使用的角色白名单（不配置则不限制，保持既有行为）；受限包对无权角色双重不可用：对话中看不到该包的能力说明，直接调用也会被拒绝（管理员全局可用）；白名单配置错误（空列表、非法角色名）时整包标记为错误并提示原因，避免包静默失效。新增 16 个离线用例，全量 362 个用例通过。

- **v0.17.17**：安全防线拒绝路径测试补齐——针对分支覆盖审查发现的「测试只打到放行侧」问题，新增 32 个离线用例逐个触发各安全防线的拒绝分支：上传/技能包的空请求体与超大请求拒绝、docx 解压超限拒绝、路径穿越文件名拒绝、技能包 zip 炸弹上限、登录限流表容量控制（清已解锁/超限全清）、SSO 身份头来源校验（非受信来源忽略、白名单解析失效即整体弃用）、会话越权 403 与角色放行、专属自定义工具归属校验与沙箱不可达拒绝、包签名未启用/包缺失/签名失败、审批超时竞态以决议为准、凭据解析对非法哈希与非法令牌的拒绝。全量 346 个离线用例通过，安全模块分支覆盖显著提升（approval 100%、auth 98%、tools_builtin 95%）。

- **v0.17.16**：真实链路集成测试（默认跳离线运行不受影响，设置环境开关后启用）——补齐离线用例无法覆盖的两类真实环境验证：① 真实模型链路（DeepSeek）：流式回复事件契约、推理模型思维链透出、任务与会话双口径 token 计量、模型自主调用工作区文件读取工具并引用内容；② Docker 环境链路：Langfuse 观测端到端（埋点落库后可查询）、PostgreSQL 会话持久化（建表与写读回路）、代码沙箱真实执行、沙箱出网封锁验证、子进程鉴权令牌隔离、错误令牌拒绝、专属工具源码直传与领域包工具的沙箱内执行。共 13 个集成用例；与离线用例合并运行共 327 个用例全部通过，总覆盖率提升至 86%。

- **v0.17.15**：单元测试套件补全（v0.17.14 基础上为多 Agent 编排、管理工具包装层、观测接入、模型链路四个模块补写离线用例，无需真实模型/观测服务即可运行）——覆盖多 Agent 调研的拆题解析与并行汇总、技能/自定义工具/领域包的管理工具全生命周期（含审批通过与拒绝、平台包不可禁用）、观测客户端的连接重试与降级、模型链路的上下文压缩各分支、流式回复的事件透出与异常脱敏，以及审批中断到恢复执行的全链路；共 314 个用例全部通过，总覆盖率提升至 84%。

- **v0.17.14**：单元测试套件（PLAN 全功能点离线验证，无需真实模型与外网即可运行 `pytest`）——覆盖认证与登录限流、多用户文件/会话/审批隔离、敏感文件拦截、审批门全流程（批准执行/拒绝不执行/超时过期）、沙箱令牌校验与子进程环境脱敏、技能/自定义工具/领域包的创建与归属校验、包签名、上下文压缩、Mock 演示剧本各场景与天气多数据源降级链，共 247 个用例全部通过；覆盖率基线 71%，其中核心安全与状态模块（认证/审批/会话锁/包签名/状态管理）达 95–100%。

- **v0.17.13**：全项目代码评审修复（7 项加固）——① 错误提示脱敏：工具执行失败、模型调用异常的提示不再携带服务器内部信息（如部署路径、数据库连接配置），原始细节只进服务端日志；② 同名工具冲突治理：按「内置 > MCP > 自定义 > 领域包」先挂载者优先，冲突时服务端日志告警，领域包同名工具不再无声顶掉用户自定义工具；③ 登录性能优化：账号密码登录不再造成服务短暂卡顿；④ 移除无法做多用户文件隔离的两个文件类演示工具（工作区目录列表、文件字数统计，MCP 通道），文件能力统一走带完整隔离与敏感文件拦截的内置工具；⑤ 会话 / 审批列表的条数参数增加防护：非法取值回退默认，不再可绕过条数上限；⑥ 保留用户名「shared」不可注册，避免与开放模式遗留共享文件域合并；⑦ 自定义工具与领域包变更后的自动生效检测与技能系统对齐，快速连续更新也能被识别。

- **v0.17.12**：专属自定义工具（PLAN 1.1，与 v0.17.9 专属技能同机制）——普通账号聊天中创建的自定义工具只归本人可见可用：其他普通账号的会话里看不到、也无法调用，其工具文件内容不可读取、不可删除；不能创建与通用工具同名的工具（同名会被通用工具遮蔽、无法生效，创建时即拒绝）；管理员与审批角色不受限制，所有账号的专属工具全局可见，跨账号同名以「用户域/工具名」区分调用。普通账号创建专属工具即时生效、无需审批（影响面仅限本人会话），专属工具仅在沙箱隔离环境中执行（沙箱不可达时拒绝执行）；通用工具的创建与删除仍走审批门。开放模式部署行为与旧版一致。

- **v0.17.11**：账号支持部门属性（PLAN 6.1，部门成本报表与知识库分库权限的前置）——创建用户时可指定所属部门，部门可随时调整（CLI `setdept`），用户列表展示部门；SSO 单点登录模式支持企业网关经部门头透传部门信息（与身份头同一受信代理白名单保护，网关值优先于本地记录）；历史用户库自动补齐部门字段，未设置的默认为空。

- **v0.17.10**：聊天前端界面美化，整体转为浅色亲和风格（适配非技术用户）——顶部简化为「智能助手」标题 + 单一状态灯（正常显示连接状态与所用模型，异常时提示离线/需登录），工具清单、观测系统等技术细节从顶栏收起（记录面板仍可查）；空会话显示欢迎卡片与常用示例问题（点击即发送）；消息气泡、确认卡片、登录框、侧边面板全面更新配色与圆角阴影，敏感操作提示改为通俗表述。交互逻辑（流式回复、文档上传、确认流程、历史会话）不变。

- **v0.17.9**：多用户权限收紧——① **审批决议权分离**：普通账号不再能批准任何审批（含自己发起的），批准/拒绝只能由审批/管理员角色执行，「使用 Agent 的人」与「有权批准危险操作的人」彻底分开，杜绝自批漏洞；② **专属技能**：普通账号聊天中创建的技能只归本人可见可用（其他账号与管理角色各看各的），同名时以通用技能优先，普通账号也不能创建与通用技能同名的技能；他人专属技能的文件不可读取、不可删除；管理员与审批角色不受限制，技能包导入同样按身份分流。技术明细见 SECURITY.md（2.4、3.18）与 AUTH_DESIGN.md §4.1。

- **v0.17.8**：全面架构与代码评审后的修复批次 + **上传/产出多用户隔离**——上传文档与 AI 产出文件按登录账号分目录存放：普通账号只能访问自己的文件，审批/管理角色可跨账号查阅，历史存量文件自动归入公共目录、旧下载链接继续可用；修复长会话在特定长度区间历史被静默裁剪的问题；技能包导入/技能创建的返回信息不再暴露服务器部署路径；文件名非法字符、保留设备名、超大文件、恶意构造的 Word/压缩包一律前置拒绝并给出可理解提示；技能包覆盖导入失败不再损坏原有技能，覆盖创建技能不再残留旧附属文件；技能连续快速更新后立即生效；上传/产出文件不再纳入版本库；另有若干稳定性小修。技术明细见 SECURITY.md（3.15-3.17、6.7、八）与 CODE_REVIEW.md 修复记录。

- **v0.17.7**：文档上传与文档驱动开发——① **前端 📎 上传**：`POST /api/uploads`（raw body，文件名走查询参数，零新增依赖），文件落 `TOOL_WORKSPACE/uploads/`（读边界内，模型用既有 `read_text_file` 直接可读，无需新开读取通道）；② **`list_uploaded_docs` 内核工具**：列出已上传文档清单（主 Agent 与多 Agent worker 均可用），配合 `read_text_file` 构成模型侧文档访问通道；③ **系统提示词注入上传指引**（`config.UPLOAD_PROMPT`，装配时无条件追加，自定义 SYSTEM_PROMPT 不丢失）：分析严格基于文档实际内容，可按文档创建自定义工具/技能/领域包；④ **上传安全边界**：文件名清洗（剥路径成分 + 白名单后缀 + 120 字限长，`.env`/`*.db` 等敏感名天然被白名单挡下）、单文件上限 `UPLOAD_MAX_MB`（默认 10MB）、路径穿越拒绝、认证模式下接口鉴权；⑤ **格式支持**：md/txt/csv/json/yaml/代码等纯文本原样落盘，`.docx` 标准库解包提取正文（段落换行 + 实体还原，零第三方依赖，落盘为 `<原名>.docx.md`），PDF 明确 400 拒绝并引导转换（不假装能读）；⑥ **配套接口**：`GET /api/uploads` 清单、`DELETE /api/uploads/{name}` 删除（仅限 uploads/ 目录内）；⑦ **技能包 zip 上传**（`POST /api/skillpacks`）：目录型技能的标准传输形态——📎 识别 `.zip` 走服务端安全解包直接挂载 `skills/<name>/`（SKILL.md + references/ 等多文件结构），安全三件套：条目路径防穿越（zip-slip）、条目数 200/解压后 20MB 上限（防 zip 炸弹）、扩展名白名单（拒可执行二进制）；技能名取 SKILL.md frontmatter（与 create_skill 同一命名白名单），已存在走同一冲突语义（409，前端确认后 overwrite 覆盖整目录替换）；**技能签名纳入图重建检测**（`skills.signature`：全部 SKILL.md 相对路径+mtime）——技能包导入与模型 create_skill 后下一轮对话自动重绑生效，修复旧版「新技能要重启才被发现」缺口；⑧ **模型产出文件下载通道**：内核工具 `save_output_file(name, content)`（主 Agent 与 worker 同权）把整理/生成结果落盘 `TOOL_WORKSPACE/outputs/` 并返回 `/api/files/<名>` 下载链接（文件名与上传同规则：basename 剥离 + 白名单后缀 + 120 字限长，`.env`/`*.db` 敏感名天然被挡）；**Word 交付**：`as_docx=true` 时内置公文排版转换器（零第三方依赖手写最小 OOXML 包：标题居中二号方正小标宋、「一、」黑体三号、「（一）」楷体三号、正文仿宋三号、首行缩进 2 字符、固定行距 28 磅，XML 转义防注入）生成 `.docx`；`GET /api/files/{name}` 只暴露 outputs/ 目录（不开放 uploads/ 与工作区其余路径），认证由全局中间件强制，docx 返回标准 wordprocessingml 类型 + 附件下载语义；前端把回复中的 `/api/files/` 链接渲染为可点击下载（认证模式下带凭据 fetch + blob 触发，`<a href>` 直链不带 Bearer 头会 401）；配套首个应用技能 `gongwen-format`（生成符合公文格式的 Word 文档：读上传文稿 → GB/T 9704 风格整理 → as_docx 保存交付 + 链接，缺项提醒不编造）；⑨ **思维链展示与输入锁定**：推理模型（DeepSeek v4/reasoner 类）的思维链默认被 langchain-openai 通用转换器丢弃——自定义 `_ReasoningChatOpenAI` 最小子类把 `delta.reasoning_content` 挂回 `additional_kwargs`，流式管线透出 `reasoning` 事件，前端渲染为「💭 思考中…」折叠块（回答开始后自动收起，点击可展开回看），思考内容不落库；流式期间前端锁定输入框/发送/上传按钮（对话本质串行，防并发消息插队），完成后恢复；gongwen-format 技能交付规则强化——每次保存（含修订重存）后必须原样给纯文本下载链接，禁止代码块包裹/「见之前链接」/指导用户拼接 URL；⑩ **部署路径脱敏**：技能/自定义工具/领域包的创建、更新、删除返回值与冲突报错一律改用逻辑路径（`skills/<名>/SKILL.md`、`custom_tools/<名>.py`、`packs/<名>`），服务器绝对路径（盘符/用户目录/部署位置）不再进入对话与模型视野；系统提示词同步约束模型交流只讲逻辑路径（部署布局属内部信息）；工具返回展示改为预览+点击展开完整内容；⑪ **上下文压缩**：长会话按 token 而非轮数触发（历史估算超「模型窗口 × 60%」默认 76.8k 时）——`pre_model_hook` 只改**模型视野**：滑动窗口保底（近 `CONTEXT_RECENT_TOKENS` 8k token 永不裁、切割点成对完整性保护不悬空工具调用）+ 窗口外旧消息**滚动摘要**（独立 LLM 调用合并旧摘要与新增段，滞回 `CONTEXT_SUMMARY_HYSTERESIS_TOKENS` 4k 内不重摘防每轮烧 token），checkpointer 原始历史完整保留（界面恢复/审计/断点续跑不受影响），摘要失败自动回退纯窗口模式；E2E 实测：40 轮会话模型只能回忆窗口内编号，压缩后早期编号从摘要正确召回，界面历史无损

- **v0.17.6**：架构评审遗留低危项（P3）修复 + 认证默认联动运行模式——① **沙箱令牌常数时间比较**：`check_token` 的 `!=` 改 `hmac.compare_digest`，比较耗时不再随前缀匹配长度变化，堵住计时侧信道逐字节猜令牌的的理论路径（与 Agent 侧 HMAC 校验口径统一）；② **观测失败可恢复**：Langfuse 连接失败不再「一次检查、永久停用」，改为 60s 冷却期后自动重试（`RETRY_COOLDOWN`）——观测服务后启动或临时宕机恢复后，埋点无需重启即可接回，冷却期内不重复探测、不阻塞主链路；③ **会话租约有界等待**：`SessionLease` 获取租约此前无上限轮询，同会话另一请求长时间持有（如审批 resume 挂起）时新请求无限挂起且用户零反馈——现按 `LEASE_ACQUIRE_TIMEOUT`（默认 120s）超时，向用户返回「租约被占用，请稍后重试」错误事件；④ **登录限流跨进程**：失败计数与锁定状态从进程内存迁到 STATE_DB `login_fails` 表（旧库自动建表），多节点轮转打不同进程不再能绕过 30 秒锁定，容量上限与保底清空语义不变（跨机多节点仍应由前置网关统一限流）；⑤ **认证默认联动运行模式**：`AUTH_ENABLED` 默认值不再固定 false——Mock 模式（`MOCK_LLM=true`）= 开发者模式默认免登录直接进入，真实 LLM 模式默认要求登录（生产链路必须认证），显式设置 `AUTH_ENABLED` 可覆盖（如真实模式本地调试免登录）；真实模式首次启动须配 `AUTH_BOOTSTRAP_ADMIN` 或用 manage_users.py 建用户，否则无人能登录

- **v0.17.5**：架构评审修复（2×P1 + 2×P2，评审报告见 SECURITY.md 对应验收项）——① **审批 abandoned 宽限期**：周期扫描/启动清理只把决议时间超过宽限（审批超时 + 扫描间隔）的「已批准未执行」记录转 abandoned，刚批准正在 resume 执行的长任务不再被误标（误标后 mark_executed 静默失效、审计失真）；② **沙箱令牌不下发子进程**：`_run_isolated` 子进程环境剔除 `SANDBOX_AUTH_TOKEN`/`SANDBOX_OPEN_MODE`，沙箱内执行的不可信代码无法读走令牌伪造合法调用方；③ **删除敏感文件拦截**：`do_delete` 与 `read_text_file` 对称——`.env` 及变体、运行时 SQLite 库（state.db 承载会话/审批/租约锁）即使审批通过也拒绝删除，误删破坏并发控制与部署配置的路径关闭；④ **租约接管中止本轮流**：会话租约心跳发现被其他进程接管时，chat 流立即发 error 事件中止本轮（此前仅记日志继续跑，等于跨进程互斥失效、回到 checkpointer 写冲突场景），部分回复落库并标注「租约被接管」

- **v0.17.4**：安全审计修复（F1/F2/F3）——① **F1 敏感信息防外泄**：`read_text_file` 双防护——`.env` 及变体（`.env.*`）与运行时 SQLite 库（`*.db`/`*-wal`/`*-shm`）一律拒绝读取，其余内容按行掩码密钥值（键名含 token/key/secret/password 等敏感词的键值行值统一脱敏），工具代码/配置文件里的硬编码密钥不再外泄到对话；② **F2 SSO 身份头伪造封堵**：身份头新增来源校验——配置 `AUTH_PROXY_ALLOWED_IPS` 受信代理 IP/CIDR 白名单，仅来源命中白名单的请求才信任身份头（否则忽略并记日志，fail-closed），任何人直连 Agent 端口都无法伪造身份头冒充 admin 等既有用户；启动时若配置了 `AUTH_IDENTITY_HEADER` 却未配白名单，明确 WARNING 提示身份头不生效；③ **F3 沙箱令牌 fail-closed**：沙箱未配置 `SANDBOX_AUTH_TOKEN` 时 `/run`、`/run_tool` 默认拒绝执行（503），不再静默开放——生产必须配置令牌，仅兼容存量未鉴权部署可显式 `SANDBOX_OPEN_MODE=true` 临时放开（compose/.env.example 同步说明）

- **v0.17.3**：低危级体检修复——① **周期扫描异常容错**：审批 abandoned 周期扫描单次失败只记日志继续（后台任务不再可能静默死亡，兜底永久失效）；② **登录限流表容量上限**：内存限流表加 10k 容量控制，随机用户名刷失败记录不再无限增长内存（极端超限时清空重计，PBKDF2 仍兜底暴力破解）；③ **租约心跳丢失日志**：会话租约被接管时打印日志供诊断（本进程可能仍在推进对话）；④ 启动清理日志文案同步（pending→expired 与 approved 未执行→abandoned 一并统计）

- **v0.17.2**：架构评审中危项修复——① **审批执行连续性追踪**：`approvals` 表新增 `worker_id`（发起进程 hostname:pid）与 `executed_at`（完成 resume 的时间，旧库自动迁移）；Agent 把批准决议带进图并完成 resume 后标记 executed，启动/周期扫描把「已批准但从未执行」的记录转为 `abandoned` 状态（审计可见「已批准但执行丢失」，fail-closed 绝不补执行），审批列表与前端展示新状态及执行信息；② **领域包 env 注入防静默覆盖**：跨包声明同名 env 键时加载即 WARNING 点名两包与值并注明生效方（进程 env 只有一份，setdefault 先到先得）；③ **登录失败限流**：连续失败 5 次锁定账号 30s（内存级按用户名，锁定期内一律拒绝，返回仍与失败同路径的模糊响应，防枚举语义不变）；④ **部署文档**：DEPLOY_RUNBOOK 注明手工向 `packs/` 放包**不会热生效**（扫描有内存缓存），须重启或走对话式创建流程；⑤ **SQLite 共享存储措辞收紧**：WAL + busy_timeout 只保证**同机多进程**共享同一库文件，跨机多节点须替换为 Postgres——README/config/sessions/approval/.env.example/PRODUCTION 同步澄清

- **v0.17.1**：架构评审高危项修复——① **沙箱出网面收敛**：新增 `sandbox/entrypoint.sh` 在容器网络命名空间内用 iptables 封锁出站（仅放行回环与入站响应，沙箱内代码无法访问外网/内网，入站连接不受影响），Agent↔沙箱新增共享令牌鉴权（`SANDBOX_AUTH_TOKEN`，`/run`、`/run_tool` 强制校验 `X-Sandbox-Token`，fail-closed，未配置保持开放兼容既有部署）。已在本机 Docker Desktop 实测：沙箱内 8.8.8.8:53/1.1.1.1:443 均超时（宿主机对照可达）、无/错令牌 401、正确令牌正常执行。注：曾试过 `internal: true` 网络，实测 Docker 的 internal 网络与主机端口发布不兼容（docker-proxy 无法桥接，9001 不监听），已弃用并在 compose 注释中说明；② **同会话串行化跨进程落地**：新增 `server/session_lock.py`（STATE_DB 后端分布式租约锁，租约+心跳，worker 崩溃自动接管），chat 流「进程内 asyncio 锁 + 跨进程租约」双重互斥，多节点共享 STATE_DB 时同会话并发请求真正排队（v0.16.4 的串行化承诺不再只限单进程）

- **v0.17.0**：知识库接入参考实现（RAG as a Tool）——`tools/build_kb.py`（纯 Python BM25 建索引：中文 bigram 分词、Markdown 标题切块、SQLite 单文件、零第三方依赖）；`core-knowledge` 平台包（公司通用知识库，跨领域共用、始终在线）+ `kb-demo` 领域包样例（HR 制度库）；示例制度文档 4 份（kb/common + kb/hr）；检索结果带「文档名·章节」来源标注（防幻觉可审计）；知识数据放包目录外（更新重跑建索引即可，不碰签名）；真实模型跨库问答实测：一次提问自动并联检索 HR 库与通用库、合并作答、双出处标注；PACK_GUIDE.md 新增「知识库接入」一章（两层归属 + 接入 5 步 + 关键设计点）
- **v0.16.5**：领域包开发指南（PACK_GUIDE.md）——接业务的预备文档：领域包目录结构、三种创建方式、七步开发流程（能力边界→骨架→工具→技能→提示词→清单→测试/审计/签名/上线）、pack.yaml 全字段速查、工具编写硬性规范（自包含/签名即接口/返回 str/密钥走环境变量）、完整 HR 请假包示例、治理规则与常见问题
- **v0.16.4**：同会话并发串行化——同一 session_id 的并发请求按会话锁排队执行（对话本质串行，并行会导致 checkpointer 状态写冲突与记录交错）；不同会话互不干扰；用户消息落库移入锁内保证记录顺序与执行顺序一致；锁表超阈值自动清理防内存膨胀；压测脚本新增 `session` 场景（同会话并行 N 请求验证串行化，19 轮消息严格 user/assistant 交替）
- **v0.16.3**：文档收官——新增《分步部署执行手册》DEPLOY_RUNBOOK.md（GPU+Docker 生产机 10 步上线：每步可复制命令 + 验收点 + 回滚预案）；新增《功能介绍》FEATURES.md（两版：技术讲解版 → 已改写为管理层汇报版——业务价值/风险管控/成本可控/投入产出视角，去技术术语）；PROMO.md 补企业级多用户亮点并更新版本
- **v0.16.2**：安全与可信核查清单（SECURITY.md）——把审批流、执行/文件边界、包签名、认证、审计、fail-closed 语义串成 7 章 30 项可验收检查表（每项含验证方法与预期）；本版实测复核 9 项：无凭据 401、凭据只存散列、危险操作触发审批、批准后越界删除仍被拒（审批≠边界放行）、重启残留 pending 自动 expired、审批审计字段（user_id/decided_by）、代码执行 fail-closed、读/删路径边界、分发包无敏感物
- **v0.16.1**：并发压测与事件循环解阻（报告见 CONCURRENCY.md）——新增 `tools/load_test.py`（asyncio 阶梯并发压测：health/chat 双场景，p50/p95/吞吐报告）；修复「同步 IO 阻塞事件循环」并发瓶颈：认证解析、会话落库、健康检查的 SQLite/文件 IO 挪入线程池（`asyncio.to_thread`），`scan_packs` 增加内存缓存（create/delete/sign 失效）；轻端点吞吐 24.6→70.1 req/s（+185%）、p95 延迟 5951→878ms（-85%）
- **v0.16.0**：SSO 钩子（AUTH_DESIGN §七 清零）——身份解析收敛为唯一入口 `auth.resolve_identity`，企业接入新身份源只需在该函数加分支（角色判断/ACL/审批审计/token 计量零改动）；内置反向代理身份头模式：配置 `AUTH_IDENTITY_HEADER`（如 X-Forwarded-User）后信任上游网关注入的用户名，角色仍查本地用户表（认证在外、授权在内），用户不存在/已吊销 fail-closed 401，身份头优先于 Bearer 凭据、无身份头时 pak-/pat- 凭据照常工作
- **v0.15.0**：账号密码登录（AUTH_DESIGN §七 再核销一项）——凭据双轨：API Key（pak-，脚本/服务调用）+ 登录令牌（pat-，浏览器人工使用）；`api_users` 加 `password_hash` 列（PBKDF2-SHA256 加盐，NULL=禁用密码登录，旧库自动迁移）；`POST /api/auth/login` 签发短期令牌（默认 12 小时，`AUTH_TOKEN_TTL_HOURS` 可调），`POST /api/auth/logout` 注销；登录失败不区分「用户不存在/密码错误」（防枚举），吊销用户同步清除其令牌；前端认证模式改弹登录框（账号密码登录 / 粘贴 API Key 双入口 + 注销按钮）；CLI 新增 `passwd` 命令，`list` 显示密码状态
- **v0.14.2**：Key 过期与轮换（AUTH_DESIGN §七 再核销一项）——`api_users` 增加 `expires_at` 列（旧库自动 ALTER 迁移，NULL = 永不过期）；签发支持 `--days N` 指定有效期；新增 `rotate` 命令为已有用户换发新 Key（旧 Key 立即失效，可顺带重置有效期）；过期 Key 请求一律 401；`list` 显示状态（正常/已吊销/已过期）与过期时间
- **v0.14.1**：资源级 ACL（AUTH_DESIGN §七 首项落地）——认证模式下 user 角色的数据面收窄：会话列表/历史/删除仅限本人会话（历史与删除越权返回 403），审批列表仅见自己创建的，用量统计强制按本人过滤（查询参数不可越权）；approver/admin 保持全局视图；开放模式行为不变
- **v0.14.0**：API 认证与多用户（设计见 AUTH_DESIGN.md）——Bearer API Key 认证（pak- 前缀，库中只存 sha256，可吊销）；三级角色 user/approver/admin（使用 Agent 的人与能批准危险操作的人分离）；user_id 改由服务端中间件注入（计量归属不再可信客户端自报）；审批身份绑定（approvals 表加 user_id/session_id/decided_by 三列，旧库自动迁移，创建人/决议人全程可审计；user 只能决议自己创建的审批）；前端 Key 引导输入 + 身份徽章 + 审批面板身份列；用户管理 CLI（tools/manage_users.py）；AUTH_ENABLED=false 默认开放模式行为不变
- **v0.13.1**：评审修复——路径越界校验改 `Path.is_relative_to()`（根除兄弟目录前缀攻击与 Windows 盘符大小写误判，覆盖读文件/删文件/MCP 两处）；工具热重载探测移出事件循环（`asyncio.to_thread` + 锁串行化，并发会话不再被沙箱探测卡住）；usage 计量库补 WAL/busy_timeout（高并发落账不再静默丢账）；客户端断连时部分回复仍落库（finally 兜底 + 「连接中断」标记）；审批卡片可恢复（记录面板 pending 条目直接决议 + 页面加载待审批提醒）。附《代码评审报告》CODE_REVIEW.md
- **v0.13.0**：架构重构 + 无状态化 + 信任模型——agent.py 拆分（tools_builtin/tools_admin/mock 三模块 + AppState 收口全局态 + 审批门 require_approval 收敛 7 处样板）；会话与审批迁 SQLite（STATE_DB，重启不丢、跨进程可决议、审批状态机 pending/approved/rejected/expired + 审计接口）；修复真实模式上下文重复缺陷（历史改由 checkpointer 接续）；包可信签名（PACK_SIGNING_KEY 强制模式：未签名/篡改整包不加载；create_pack 审批落盘自动签名；sign_pack 工具/CLI；permissions 权限声明显示在审批卡片）；前端会话历史恢复（刷新/重启后自动恢复聊天记录 + 「☰ 记录」面板：会话切换/新会话/审批记录）
- **v0.12.0**：能力分层——平台包（pack.yaml `platform: true`：跨领域通用基础能力，始终启用、运行时不可禁用、先于领域包加载；时间/计算工具从内核迁为首个平台包 `core-utils`，内核只留运行时管理与安全边界工具）
- **v0.11.0**：Token 计量（按 用户/任务/会话 三维度记录每次模型调用消耗，LangChain 回调 + contextvars 归属，SQLite 零依赖存储；`/api/usage` 聚合查询；前端展示本次/会话累计消耗；多 Agent worker 调用单独标记）
- **v0.10.0**：领域包第三期——包级配置（pack.yaml 支持 `env` 默认值注入（外部显式设置优先，沙箱模式随 `/run_tool` 透传隔离子进程）与 `requires_modules` pip 依赖声明，缺失时整包 fail-closed 不加载）
- **v0.9.0**：领域包第二期——包脚手架（聊天中对话式创建/删除领域包，模型现场编写 pack.yaml + 工具代码，审批落盘免重启挂载；`core_version` 内核版本约束强制校验）
- **v0.8.0**：领域包架构（Domain Pack：通用内核 + 可插拔领域能力。`packs/<名称>/` 一个目录打包工具+技能+提示词，运行时启用/禁用免重启；天气能力抽为首个示例包 `weather-ops`）
- **v0.7.0**：LLM 网关（LiteLLM Proxy：多模型路由 + 主备 fallback + RPM 限流 + 统一审计，对 Agent 透明）
- **v0.6.0**：多 Agent 编排（orchestrator-worker 子图：拆题 → Send 并行调研 → 汇总，`research_topic` 工具触发）
- **v0.5.0**：checkpointer 可切换 PostgresSaver（会话/审批现场持久化，重启不丢；`CHECKPOINTER=postgres` + `DATABASE_URL`）
- **v0.4.1**：自定义工具沙箱隔离执行（`/run_tool` 端点 + 只读挂载 + ast 静态签名，主进程零执行；沙箱宕机自动回退/恢复）
- **v0.4.0**：对话式自定义工具（聊天中让 Agent 编写 Python 工具，审批落盘 + 免重启热加载）
- **v0.3.2**：天气查询多数据源降级链（Open-Meteo 主源 → itboy 兜底源，内置/MCP 两通道共用 `server/weather.py`）
- **v0.3.1**：修复审批流 interrupt 被 `except Exception` 吞掉的问题（GraphBubbleUp 需直接放行）；DeepSeek 云端真实联调通过
- **v0.3.0**：Skills 技能系统（制作/使用/渐进式披露）
- **v0.2.0**：人工审批流（fail-closed）、代码沙箱、Langfuse 观测、服务状态灯
- **v0.1.0**：基础链路（vLLM + LangGraph + MCP + SSE + 天气工具）
