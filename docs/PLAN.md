# 功能补齐计划（PLAN）

基线版本 v0.17.10。来源：对照 FEATURES.md 设计清单与当前实现的差距盘点
（①设计未实现 / ②半成品需补齐 / ③路线图第五期候选与遗留讨论项；
④Multica 对标分析，v0.17.19 时点补充 6.5–6.7；6.8 自 6.6 口径讨论拆出；
⑤用户新增需求，v0.19.0 后补入 8.x）。

规模：S/M/L/XL；「优先级」为全局执行序号（1→24），后续按此顺序执行。

## 执行优先级

排序原则：快赢与解锁项先行 → 核心价值主线（RAG）尽早启动 → 管理能力跟上 →
编排与工作流 → 生态与部署收尾。

| 批次 | 序号 | 事项 | 批次目标 |
|---|---|---|---|
| 一（快赢与解锁） | 1-6 | 6.1 → 1.1 → 1.2 → 6.5 → 6.2 → 6.6 | 部门字段解锁下游；权限体系闭环；计量金额化与 run 健康度兑现 |
| 二（核心主线） | 7-10 | 2.1 → 2.2 → 2.3 → 2.4 | RAG 全链路交付：入库、检索问答、多库权限、一库多包共享 |
| 三（管理能力） | 11-13 | 3.1 → 6.3 → 3.2 | 控制台用户/Key 管理；审计落地；审批面板 |
| 四（编排与工作流） | 14-16 | 5.1 → 4.1 → 4.2 | 通用编排引擎；流程固化；定时/事件触发 |
| 五（生态与部署） | 17-24 | 4.3 → 6.7 → 6.4 → 7.3 → 7.1 → 7.2 → 7.4 → 6.8 | 文档生成流程；run 归因与跨机存储；包市场与集成生态；run 等待耗时 |
| 六（记忆管理） | 26-30 | 8.1 → 8.2 → 8.3 → 8.5；3.1 → 8.4 | 跨会话长期记忆：用户偏好沉淀、记忆操作审计、多用户权限隔离、智能管理、隐私合规通知 |

## P1 权限体系收尾（v0.17.9 延续，先补齐再扩展）

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 1.1 | **2** ✅（v0.17.12 已交付） | 自定义工具专属域 | user 创建的工具落 `custom_tools_personal/<域>/`，仅本人会话可见可用（照搬技能层方案：归属校验 + 动态注入） | 无 | M | alice 建的工具 bob 会话清单里看不到、调用被拒；admin 全局可见 | ③ |
| 1.2 | **3** ✅（v0.17.18 已交付） | 包级 RBAC | pack.yaml 支持 `allowed_roles`；清单组装时按角色过滤，未授权包的工具对模型不可见 | 1.1 | M | 设 `allowed_roles: [approver]` 的包，user 会话工具数减少、调用被拒 | ③ |

## P2 知识库问答 RAG（最大功能缺口）

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 2.1 | **7** ✅（v0.17.24 已交付） | 文档入库管道 | 基线：v0.17.0 已有 BM25 检索参考实现（`tools/build_kb.py` + core-knowledge/kb-demo 包，中文分块、SQLite 单文件、来源标注）。本项缺口：① 文档解析扩展——当前仅 MD/纯文本，需补 Word/PDF/Excel/PPT/网页解析分块；② 向量语义检索增强——本地 embedding（内网断网可用）与 BM25 混合排序 | 无 | L | 各格式样例文档入库可检索；断外网环境全链路可用；语义问法（非关键词直配）也能命中 | ① |
| 2.2 | **8** ✅（v0.17.25 已交付） | 检索问答与出处标注 | 基线：BM25 版已有「文档名·章节」来源标注。本项缺口：出处细化到段落/页码并可点击定位原文片段；多库并联检索合并作答；防编造：无命中时明确说明 | 2.1 | L | 提问返回答案+出处列表，点击可定位原文片段 | ① |
| 2.3 | **9** ✅（v0.17.26 已交付） | 多知识库与权限 | 通用库 + 部门专属库并存；按账号部门/角色控库可见范围；知识更新重导入即生效 | 2.1 + 6.1 | M | 部门 A 账号检索不到部门 B 库内容；更新文档免重启生效 | ① |
| 2.4 | **10** ✅（v0.17.27 已交付） | 一库多包共享（跨领域通用知识库） | 同一知识库被多个领域包声明（各自出检索工具与提示片段，如公司制度库同时挂人事/财务包）；kb_allowed 现按声明顺序首包生效，需改为「任一声明包对当前身份放行即放行」的多包 OR 合并；提示层/执行层按包过滤天然兼容、无需改动 | 2.3 | S | 库被两个不同部门的包声明时，两部门账号均可检索与出处定位；仅单包授权时其他部门不可见 | ① |

## P3 管理控制台（交给非技术人员运营）

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 3.1 | **11** ✅（v0.17.29 已交付） | 用户与 Key 管理 | Web 界面：建用户/重置密码/轮换吊销 Key/设角色——CLI 能力收口到页面 | 无 | M | admin 页面完成全生命周期操作，user/approver 无此入口 | ③ |
| 3.2 | **13** ✅（v0.17.31 已交付） | 包与审批面板 | 包列表/启停、审批单列表/决议（收口现有端点）；审批操作记审计 | 3.1 | M | approver 在页面完成一次决议，记录可查 | ③ |

## P4 工作流引擎

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 4.1 | **15** ✅（v0.17.46 已交付） | 流程定义与固化 | 重复流程配置为可复用定义（步骤/参数/工具编排），对话可触发、进度可视 | 5.1 | L | 一个示例流程（如周报汇总）固化为可重复触发 | ① |
| 4.2 | **16** ✅（v0.17.49 已交付） | 定时/事件触发 | 定时调度器 + 事件挂钩（如新文件入库触发），执行历史留存 | 4.1 | M | 定时流程到点自动执行，历史可查 | ① |
| 4.3 | **17** ✅（v0.24.0 已交付） | 从文档生成流程 | 上传制度/接口文档，模型阅读后生成流程/工具草稿，人工确认后启用；流程落到 5.1 编排引擎，角色由文档内容决定，不套固定模板；人工节点（审批/线下执行）在对话内完成，支持暂停等待、驳回终止、结束通知 | 4.1 + 2.1 | L | 给定一份业务说明文档生成可运行流程草稿 | ① |

## P5 通用任务编排

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 5.1 | **14** ✅（v0.17.44 已交付） | 通用多角色编排引擎 | 角色完全自定义、不预设固定职责：编排定义（对话式创建或配置文件）声明任意角色——名称、职责提示词、可用工具子集、串行/并行方式、上下文传递规则均按需配置；orchestrator-worker 仅为引擎支持的编排模式之一，现有 `orchestrate_subtasks`（v0.17.19 起已通用化为子任务编排）降级为引擎上的预置示例（保留作回归基准） | 无 | L | ①用自定义角色搭建一个调研编排，结果与现 orchestrate_subtasks 等效；②再搭一个非调研类流程（如「审核-修订-复核」三角色）跑通，证明角色不限领域 | ① |
| 5.2 | **25** ✅（v0.17.50 已交付） | 执行期空产出显式标记（5.1 补丁，4.3 前置） | `_step_messages` 对 `inputs` 引用的上游步骤产出为空时，向下游 prompt 写入显式标记「上游步骤 X 输出为空」（现状为静默整段跳过，下游无法区分「上游无产出」与「未引用」）；`fanout.from` 空产出兜底同步给出可见标记，不改变 `[task]` 兜底语义；不失败、不改 `ok`/`failed_step` 判定。影响面：`server/orchestration.py` 的 `_step_messages` 与 `_parse_fanout`；需 5.1 全量回归（串行/并行/aggregate/存量定义行为不变）。**不属 4.3 范围**：4.3 只在依赖与风险中登记，不得并入 4.3 提交，须单独版本记录 | 5.1 | S | 上游空产出时下游 prompt 含显式标记，`ok` 语义不变；5.1 串行/并行/aggregate 既有用例全绿 | ① |

## P6 运营与架构补齐

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 6.1 | **1** ✅（v0.17.11 已交付） | 账号部门维度 | api_users 加部门字段；SSO 身份头透传部门 | 无 | S | 用户带部门属性入库 | ② |
| 6.2 | **5** ✅（v0.17.21 已交付） | 部门成本报表 | 计量按部门聚合 + 报表导出（CSV/页面）；金额列由 6.5 单价折算提供 | 6.5 | S | 部门维度用量报表可导出（含金额列） | ② |
| 6.3 | **12** ✅（v0.17.30 已交付） | 统一操作审计日志 | 登录、文件读写、管理动作、审批操作统一落审计表（独立于 Langfuse 观测），可查询导出 | 无 | M | 任一敏感操作可在审计表查到 who/when/what | ② |
| 6.4 | **19** ✅（v0.18.0 已交付；v0.59.2 真实 PG 门控 46 passed） | STATE_DB Postgres 化 | 会话/审批/用户/计量表支持 Postgres 后端（跨机多节点前置条件）；前置：先修 6.8 评审 P2-3（by_run 的 `GROUP BY` 裸列在 PG 非法、`REAL`→`float4` 精度退化） | 无 | M | 双进程指向同一 Postgres，会话/审批互通 | ② |
| 6.5 | **4** ✅（v0.17.20 已交付） | 模型单价折算（成本金额化） | 模型单价配置（输入/输出 token 单价，env 或配置表；自建 vLLM 可记 0 或内部核算价）；usage 各聚合视图（run/会话/用户/部门）输出金额字段；缺单价模型不折算、不报错仅展示 token | 无 | S | 配置单价后 `/api/usage` 各视图返回金额；缺单价模型仅展示 token | ④ |
| 6.6 | **6** ✅（v0.17.22 已交付） | run 健康度（时长与状态） | usage_records 增 duration_ms/status 列（启动时 ALTER 自动迁移老库不丢数据）；回调补 on_llm_start 计时、失败记 status；by_run 输出单次 run 总时长/调用次数/失败次数 | 无 | S | 老 usage.db 自动补列；by_run 可见单次 run 时长与失败标记；计量失败不阻塞主链路 | ④ |
| 6.7 | **18** ✅（v0.19.0 已交付） | run ↔ 业务对象归因（task_id） | usage_records 加 task_id 列；task_id 固定为流程实例 ID，手动/自动编排执行期注入 `usage.current_task`，按实例聚合「这件事花了多少」 | 4.1 | M | 一次流程执行的多次 run 带同一 task_id，按实例聚合出总成本 | ④ |
| 6.8 | **24** ✅（v0.17.52 数据留存 / v0.17.53 界面展示） | run 墙钟时长（口径 B） | stream_reply 首尾挂秒表记录单次 run 端到端耗时（含工具执行与编排开销，即用户等待时间），run 级视图输出；与 6.6 的模型调用时长（口径 A）互补，区分「模型耗时」与「等待耗时」 | 6.6 | S | 单次 run 可见墙钟总时长，与口径 A 并列展示 | ④ |
| 6.9 | **25** ✅（v0.29.0 已交付） | 系统错误日志 | 统一日志文件（RotatingFileHandler，按日切割 logs/pap-YYYYMMDD.log，默认保留 7 天）；全局异常中间件捕获未处理异常写入错误日志；GET /api/admin/logs 查询端点（admin 专属，分页 + 按级别/时间过滤）；critical 错误同步写 audit_log 表（who/when/what/traceback） | 6.3 | S | ①后台运行重启后日志文件存在且包含历史错误；②触发未处理异常后 GET /api/admin/logs 可查询到错误记录（含 traceback）；③critical 错误在 audit_log 表中可查到 | ⑥ |

## P7 集成与生态

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 7.1 | **21** ✅（已交付，docs/specs/7.1-enterprise-connectors.md） | 企业连接器示例 | 基于 MCP/API 框架交付 1-2 个连接器（如 IM 通知、数据库查询） | 无 | M | 通过连接器完成一次双向交互 | ② |
| 7.2 | **22** ✅（已交付，docs/specs/7.2-ldap-direct.md） | AD/LDAP 直连 | 目录服务认证/用户同步（替代或补充网关身份头） | 6.1 | M | AD 账号可直接登录平台 | ② |
| 7.3 | **20** ✅（已交付，docs/specs/7.3-pack-market.md） | 包市场 | 内网私有包索引 + 一键安装（含签名校验） | 无 | M | 从索引安装一个签名包即生效 | ③ |
| 7.4 | **23** ✅（已交付，docs/specs/7.4-sandbox-image-autobuild.md） | 沙箱镜像自动构建 | 按包 `requires_modules` 自动构建含依赖的沙箱镜像 | 无 | M | 声明新依赖的包无需手工改沙箱镜像即可用 | ③ |

## P8 记忆管理（跨会话长期记忆）

现有「上下文滚动压缩」（v0.17.7，`agent.py` pre_model_hook 摘要）只解决单会话超窗口；本组补「跨会话持久记忆」：用户偏好、项目事实沉淀为可复用资产，新会话自动召回。

| # | 优先级 | 事项 | 内容要点 | 依赖 | 规模 | 验收标准 | 来源 |
|---|---|---|---|---|---|---|---|
| 8.1 | **26** ✅（v0.20.0 已交付） | 用户记忆沉淀与召回 | 记忆条目（用户偏好/项目事实）持久化到 STATE_DB（复用 6.4 双后端）；对话中自动提取或用户显式「记住」指令写入；新会话开场按用户注入相关记忆片段到系统提示；记忆可查看/编辑/删除 | 6.4 | M | 用户 A 在第一会话说「记住我偏好中文回复」，第二会话开场模型即知；记忆条目可在页面查看与管理 | ⑤ |
| 8.2 | **27** | 记忆权限与审计 | 记忆按用户隔离，他人不可见；管理员可查看全量（管理需要）；记忆读写记审计日志（复用 6.3 审计框架） | 8.1 + 6.3 | S | bob 无法看到 alice 的记忆；所有记忆操作可在审计表查到 | ⑤ | ✅ v0.20.0（8.1 已覆盖） |
| 8.3 | **28** | 记忆智能管理 | 相似记忆合并去重；时效性记忆自动过期；记忆注入量控制（不挤占上下文窗口） | 8.1 | M | 重复偏好只保留一条；过期记忆自动清理；注入记忆不导致触发压缩阈值 | ⑤ | ✅ v0.21.0 |
| 8.4 | **29** | admin 跨会话操作通知 | admin 查看/介入他人会话时，系统向会话归属用户发送通知（隐私合规增强） | 3.1 | S | admin 打开 alice 的会话，alice 下次登录时看到「管理员于 2026-11-22 10:30 查看了此会话」提示；操作记录审计 | ⑤ | ✅ v0.22.0 |
| 8.5 | **30** | 记忆 LLM 判重 | 相似记忆检测升级为 LLM 语义判重（覆盖同义词/缩写/语义重复场景）；关键词包含规则保留为前置过滤降成本 | 8.3 | M | 「PostgreSQL」与「PG」、「我喜欢中文」与「我讨厌中文」可正确区分；判重成本可控（仅关键词重叠候选送 LLM） | ⑤ | ✅ v0.23.0 |

## P9 生产化整改（2026-12-12 综合评估）

来源：对架构、功能、安全、高可用与运维能力的静态代码和文档评估；定向回归基线为
`tests/test_session_acl.py`、`tests/test_workflow_schedules.py`、`tests/test_reliability_v060.py`、
`tests/test_deploy_config.py` 共 95 passed。

执行约束：P0 为生产上线阻断项，未完成前不得按「完整企业级多节点高可用」验收；
P1 为生产化必做项，P2 为持续治理项。每项开工均走 spec-first 流程，分别提交、独立验收，
不得把文档声明或单元测试通过直接等同于真实生产验收。9.3 承接现有 v0.61 工作，不重复立项。

| # | 优先级 | 事项 | 整改内容 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 9.1 | **P0** ✅（v0.62 已交付） | 遗留匿名会话归属收紧 | 移除「任意登录用户可读写纯 anonymous 会话」的长期宽恕；提供显式、一次性、可审计的认领或只读迁移方案，混合真人发言会话维持现有归属规则 | 无 | M | 未认领匿名会话对其他普通用户/审批人读写均拒绝；认领仅本人或授权管理员可发起且留审计；列表、详情、chat、删除与 checkpointer 同口径；补越权与迁移回归 |
| 9.2 | **P0** ✅（v0.63 已交付） | 多节点调度与滚动升级安全 | 消除节点启动时无条件清理全局运行租约、误标他机在途触发为 abandoned 的行为；调度 worker 独立部署，采用 leader election 或 owner-aware recovery；明确审批 worker 的同类恢复边界 | 6.4 + 4.2 | L | 两节点共享 PG 下，一节点重启不影响另一节点在途任务；租约未过期不误回收，过期后可接管；同一触发不重复执行；滚动升级、worker 崩溃与恢复演练留证 |
| 9.3 | **P0** ✅（v0.61 已交付） | PostgreSQL 备份恢复与灾备闭环 | 承接 `docs/specs/reliability-v0.61.md`：完成 state/usage/checkpointer 在线备份、SHA-256 与 manifest、保留策略、空库恢复、临时库校验、升级前强制备份及回滚工具；补充文件资产灾备边界 | 6.4 | L | 真实 kiri 两节点环境完成备份→临时库恢复→登录与对话验证；达到 RPO≤24h、RTO≤30min；最新已校验备份缺失时升级 preflight 失败；升级/回滚演练有记录 |
| 9.4 | **P1** ✅（v0.64 已交付） | 文件资产共享化 | 将 uploads、outputs、流程文件触发所需资产及必要的知识库文件从单节点本地盘迁至 NFS/SMB 或对象存储；保留现有用户域与 RBAC，明确备份和一致性语义 | 9.3 | L | 节点 A 上传后节点 B 可列表、读取、触发和下载；任一节点重启不丢文件；跨用户访问仍拒绝；共享存储不可用时 readiness 与业务错误语义明确 |
| 9.5 | **P1** ✅（v0.65 已交付） | liveness/readiness 与流量治理 | 保留轻量 liveness，新增按部署形态检查 State/Usage DB、Postgres checkpointer、模型、沙箱和关键 worker 的 readiness；可选观测服务不得误伤主链路；负载均衡按 readiness 摘流 | 9.2 + 9.4 | M | 关键依赖失效时 readiness 非 2xx 且负载均衡停止转发，恢复后自动接流；未认证响应不泄露内部细节；断库、模型不可用、worker 停止和恢复均有真实演练 |
| 9.6 | **P1** ✅（v0.66 已交付） | 沙箱与部署安全门禁 | 通过预装知识库依赖消除 `SANDBOX_LOCAL_PACKS` 主进程执行例外，生产默认空清单；真实模型严格 sandbox、不可达 fail-closed；强制包验签、HTTPS Secure Cookie、随机网关密钥并禁用未批准的云端 fallback | 7.4 | M | 生产 preflight 对本地执行例外、未验签包、非 Secure Cookie、默认密钥或云端回退给出 fail；知识库检索全部在沙箱通过；HTTP 直连与包篡改验收通过 |
| 9.7 | **P1** ✅（v0.67 已交付） | 容量、超时与配额治理 | 增加聊天消息长度上限、模型请求显式超时/重试、整轮墙钟预算与断连取消；在入口补速率限制、用户/全局并发上限及费用配额，登录限流不能替代全 API 限流 | 无 | L | 超长输入、模型挂起、客户端断连和超额请求均按契约终止并释放资源；并发压测输出吞吐、p50/p95、错误率、队列与资源饱和度，容量阈值有 spec 和实测依据 |
| 9.8 | **P2** ✅（v0.68 已交付） | 高复杂度模块治理 | 按职责拆分 `server/orchestration.py`、`server/schedulers.py`、`server/agent.py` 与单体前端；先补模块边界与契约测试，再小步迁移，不夹带行为变更 | 9.2 + 9.7 | L | 编排、调度、流式对话和管理 API 边界清晰；循环依赖与重复状态收口；既有 API/SSE/前端行为不变，全量回归通过 |
| 9.9 | **P2** ✅（v0.74 依赖锁/SBOM/依赖漏洞门禁；v0.75 镜像摘要/镜像门禁/离线制品与回滚） | 可复现构建与供应链治理 | 锁定 Python 直接及传递依赖并记录哈希；容器镜像固定版本/摘要；生成 SBOM，接入依赖与镜像漏洞扫描；保留内网离线制品和回滚版本 | 无 | M | 同一提交可重复构建出一致依赖清单；SBOM 与扫描报告随发布归档；高危漏洞有处置门禁，离线安装、升级和回滚演练通过 |

阶段门禁：第一阶段完成 9.1–9.3；第二阶段完成 9.4–9.7；第三阶段持续完成 9.8–9.9。
最终生产验收必须同时包含全量离线回归、真实 PostgreSQL 两节点故障/恢复、滚动升级/回滚、
备份恢复、共享文件漂移、HTTPS/Secure Cookie、沙箱出网与 preflight 全量证据。

## P10 全面审核整改（2026-12-14 综合审核）

来源：`docs/reviews/2026-12-14-comprehensive-review.md`（架构/模块化/安全/高可用
全面审核，基线 v0.68）。结论为无高危缺陷，以下为中低优先级整改项；
与 P9 重叠项（依赖锁定 9.9、既有模块治理 9.8）不重复立项，仅在验收时并入。
每项开工均走 spec-first 流程，分别提交、独立验收。

| # | 优先级 | 事项 | 整改内容 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 10.1 | **31** ✅（v0.69 已交付） | auth 模块拆分与登录锁收窄 | `server/auth.py`（35KB）拆为 `auth/` 子模块包（用户管理/令牌/登录限流/LDAP/身份解析），facade 保持兼容；全局 `threading.Lock` 按操作粒度收窄，本地校验段的建连与 PBKDF2 移出锁内，消除高并发登录串行点 | 无 | L | 锁内不再含建连与 PBKDF2；并发登录压测不再串行；全量回归通过且模块边界测试覆盖新包 |
| 10.2 | **32** ✅（v0.70 已交付） | 包市场 https-only 收紧 | `server/pack_market.py` 远端索引 scheme 白名单收紧为 https（内网 http 需求经显式配置项 opt-in 并告警），签名校验语义不变 | 无 | S | http 索引默认拒绝；显式 opt-in 时启动告警；既有签名校验回归通过 |
| 10.3 | **33** ✅（v0.71 已交付） | 部署组合启动告警 | lifespan 启动 WARNING 补两项组合检查（对齐 Cookie Secure 告警惯例）：① `STATE_BACKEND=sqlite` 且检测到多实例登记；② LDAP 启用但非 ldaps 或 `LDAP_TLS_VALIDATE=false`（生产模式）；另将 FencedCheckpointer 多节点 TOCTOU 窗口写入相关 spec 的已知限制节 | 无 | S | 两类组合触发时启动日志有明确 WARNING；单实例 SQLite/纯本地 LDAP 开发不告警；spec 已记录 TOCTOU 窗口 |
| 10.4 | **34** ✅（v0.72 已交付） | pack_draft/packs 模块治理 | `server/pack_draft.py`（111KB）与 `server/packs.py`（67KB）按职责拆子模块包 + facade，补边界测试；不夹带行为变更 | 10.1 | L | 边界清晰、facade 兼容；全量回归通过；模块边界测试覆盖 |
| 10.5 | **35** ✅（v0.73 已交付） | SHA-1 指纹替换 | 缺口项 ID 指纹（拆包后位于 `server/pack_draft/gaps.py::_make_gap_item`）由 `sha1(kind\|text)[:10]` 改为 sha256 截断，并注明非安全用途 | 无 | S | 指纹算法替换且注释明确；`server/` 无 sha1 调用；相关回归通过 |
| 10.6 | **36** ✅（v0.76 已交付） | 容量与扩容文档化 | 2026-12-16 HA/可扩展复核容量项写入部署文档：① PG `max_connections >= 实例数x池上限(8)+余量` 公式；② 调度 executor 单实例并发度可配置性与扩容口径（纵向/横向）；③ FencedCheckpointer 多节点 TOCTOU 窗口显式写入 spec 接受项（purge 语义兜底） | 无 | S | DEPLOYMENT.md（或容量章节）含上述公式与口径；TOCTOU 取舍写入对应 spec 接受项 |

依赖关系：10.1 先行（其余各项无相互依赖，可并行）；10.4 建议在 9.8 完成后同批推进。

## P11 分功能生产级评价（2026-12-17 立项）

目标：对 v0.75 各功能域逐一做生产就绪（production-readiness）评价，
评价维度统一为五项：功能完整性、安全合规、性能与容量、运维可用性、文档完备性。
每域产出一份 `docs/reviews/production-readiness-<域>.md`（评级：生产就绪 /
有条件就绪（列条件）/ 未就绪（列缺口）），全部完成后汇总为总评级报告。
评价只做评估与结论，不夹带代码改动；发现的整改项另行立项。

| # | 优先级 | 事项 | 评价范围 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 11.1 | **37** ✅ | 对话核心与 Agent 评价 | 流式对话、会话生命周期（tombstone/fencing）、上下文压缩、会话租约、模型接入（Mock/vLLM/云 API） | 无 | M | 产出评价报告并给出评级 |
| 11.2 | **38** ✅ | 工具与沙箱评价 | 内置工具、敏感文件拦截、自定义工具对话式创建、沙箱容器（资源限额/出网封锁/只读） | 无 | M | 同上 |
| 11.3 | **39** ✅ | 扩展体系评价 | 领域包（签名信任链/热重载）、包市场、企业连接器（入站 HMAC）、Skills 技能系统 | 无 | M | 同上 |
| 11.4 | **40** ✅ | 知识库与编排评价 | 知识库 RAG（上传/索引/消毒/问答）、任务编排与调度（抢占认领）、审批工作流 | 无 | M | 同上 |
| 11.5 | **41** ✅ | 安全与高可用评价 | 认证体系（密码/PBKDF2、SSO 头、LDAP、登录限流/CSRF）、供应链治理（锁/SBOM/门禁/镜像固定）、HA 骨架（无状态实例/探针/双后端） | 无 | M | 同上 |
| 11.6 | **42** ✅ | 运营与前端评价 | 用量计量、Langfuse 观测、管理控制台与前端（面向 FDE/业务用户交互闭环） | 无 | M | 同上 |
| 11.7 | **43** ✅ | 生产就绪总评级 | 汇总 11.1–11.6 评级为总报告，列上线前置条件清单与差距整改建议 | 11.1–11.6 | S | 总报告含逐项评级、上线前置条件、差距清单 |

执行顺序：11.1–11.6 可并行；11.7 最后汇总。

## P12 上线前置条件 A 类收尾（2026-12-17 立项）

来源：`docs/reviews/production-readiness-summary.md` 的 A 类（文档化收尾）。
总评级「有条件生产就绪」，A 类共四条：PG `max_connections` 公式、调度
executor 并发口径、FencedCheckpointer TOCTOU 接受项、四本运维手册。
前三条已随 v0.76 交付，本阶段补齐最后一条。

只写文档，不改业务代码。

| # | 优先级 | 事项 | 交付物 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 12.1 | **44** ✅ | 密钥轮换手册 | `docs/KEY_ROTATION.md` | M | 覆盖 K1–K9 九类密钥：影响面、步骤顺序、验证命令、回滚；含轮换记录模板与上线前核对表 |
| 12.2 | **45** ✅ | 沙箱运维手册 | `docs/SANDBOX_OPS.md` | M | 覆盖容器约束、令牌三处一致、出网封锁验证与回归演练、依赖构建与 `/modules`、限额调整、10 条故障处置、升级回滚 |
| 12.3 | **46** ✅ | FDE 现场排障手册 | `docs/FDE_TROUBLESHOOTING.md` | M | 三分钟分诊 → readiness 8 项 → 错误码速查（HTTP/SSE/连接器）→ preflight 41 项按组处理 → 证据包与脱敏口径 |
| 12.4 | **47** ✅ | 控制台操作手册 | `docs/CONSOLE_GUIDE.md` | M | 17 个页签逐页操作说明、角色门禁、6 个弹窗约定、管理 API 对照表、日常操作清单 |
| 12.5 | **48** ✅ | 文档索引与交接更新 | `README.md`、`docs/HANDOFF.md` | S | README 文档索引含四本新手册；HANDOFF 现状/待办同步 |

验收方式：四本手册的每一条命令、配置项、错误文案都能在代码或既有文档中
找到对应实现，不存在「文档说要这么做但系统不支持」的条目。

## P13 上线前置条件 C 类业务裁决（2026-12-17 立项）

来源：`docs/reviews/production-readiness-summary.md` 的 C 类（业务决策项）。
三条均需业务/合规口径而非代码改造，裁决与依据统一记录在
`docs/reviews/c-class-decisions.md`。除 13.1 的一次真实模型验收外，
本阶段只写文档，不改业务代码。

| # | 优先级 | 事项 | 裁决 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 13.1 | **49** ✅ | 生产模型 pro 版本终验 | **通过**：`deepseek-v4-pro` 在固定 5 例语料上 5/5、阈值 100%（flash 对照同为 5/5、100%；pro 耗时 5.7×、tokens 1.59×），生产可按场景选型 | S | 有可复现的评测命令与逐例结果；选型建议与复验条件成文；两档模型均在 `MODEL_PRICES` 配单价 |
| 13.2 | **50** ✅ | 知识库数据分级权限模型 | **现状口径满足**：通用库 `common` 全员可见，领域库按 `allowed_departments`/`allowed_roles` 隔离；不立项改造检索链路 | S | 产出 L1–L4 定级配置表与四条配套规约；残余缺口（无文档级粒度、无检索独立审计、无管理界面）显式接受并给替代方案 |
| 13.3 | **51** ✅ | 观测数据合规（Langfuse） | **默认关闭**；生产仅允许内网私有化栈显式开启，开启前须替换三处 `CHANGEME-*`、限制内网可达、定 30 天保留期；同时定稿用量与审计保留口径 | S | 出域三形态判定表成文；开启前检查项可逐条核对；audit/usage/log/备份/trace 五类数据保留期明确 |

验收方式：三条裁决都能回答「结论是什么、依据哪段代码或哪次实测、谁在什么时候
做什么、什么条件下需要重新裁决」；裁决结论与 `production-readiness-summary.md`
的关闭状态一致。C 类关闭后，总评级剩余开放项只有 B 类真实环境验收证据。

## P14 知识库管理面（2026-12-17 立项，v0.79）

来源：P13 裁决 13.2 接受的残余缺口「知识库无管理界面配置」与用户
「知识库是 PAP 应用层面核心功能之一，要详细完善功能」的要求。
只补管理面与运维可见性，不改检索算法与授权判定链（`kb_allowed` 保持三处同口径）。

| # | 优先级 | 事项 | 实现 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 14.1 | **52** ✅ | 知识库管理端点 | `server/kb_admin.py`（叶子模块）+ `server/routes/kb_admin.py`（6 条路由：`GET/POST /api/admin/kb`、`POST /api/admin/kb/{name}/rebuild`、`POST/DELETE /api/admin/kb/{name}/docs`、`PUT /api/admin/packs/{name}/scope`），全部 `_admin_guard` + `asyncio.to_thread` + 审计 | M | 401/403 门禁、400/404/409/413 错误语义明确；同库重建有并发锁；上传/删除后自动重建 |
| 14.2 | **53** ✅ | 文档入库与索引统计 | `tools/build_kb.build()` 返回统计 dict（`docs/chunks/terms/dim/has_vec/failed/skipped/db`）；`meta` 表新增 `n_docs`/`built_at`；`build_kb.py` CLI 行为与输出不变 | S | 空库返回 `skipped` 不落库；`n_docs`/`built_at` 可读；解析失败逐条记录不阻断 |
| 14.3 | **54** ✅ | 领域包授权编辑 | `update_pack_scope` 文本级改写 `pack.yaml` 三个顶层键（保留注释与其余行）；写前自检、写后重扫包状态，异常回滚原文；强制签名模式自动重签；成功后热重载 | M | 注释保留；空列表删键；平台包拒绝；冲突包状态 error 时回滚并返回「授权未生效」 |
| 14.4 | **55** ✅ | 控制台「知识库」页签 | `web/console.html` 第 6 个页签（admin-only，18 个页签）：库列表（状态/向量/声明包授权）、文档管理卡片（上传/删除/重建）、领域包授权卡片 + `kbScopeMask` 弹窗；`main.js` 懒加载与审计动作徽章 | M | 页签 admin-only 且无权限隐藏；上传自动重建；删除二次确认；授权弹窗回显并保存 |
| 14.5 | **56** ✅ | 运维可见性与文档 | `preflight` 新增第 42 项 `kb.index`（分组「知识库」：无声明包 skip、目录/索引缺失 fail、过期 warn、就绪 pass）；`docs/KB_GUIDE.md` 运维手册；`CONSOLE_GUIDE.md` 18 页签/42 项（v0.80 起 8 弹窗）；`FDE_TROUBLESHOOTING.md` 42 项；`tests/test_kb_admin_v079.py` 22 例 | M | preflight 42 项顺序与注册表一致；手册与实现同步；定向 186 passed / 2 skipped，全量通过 |

验收方式：管理员在控制台可完成「建库 → 上传文档 → 自动重建 → 点开原文定位」与
「修改领域包授权 → 自动重签 → 免重启生效」两条闭环；每次变更落审计；
`kb.index` 能在上线前暴露缺目录、缺索引与索引过期。

## P15 知识库诊断与批量运维（2026-12-18 立项，v0.80）

| # | 优先级 | 事项 | 实现 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 15.1 | **57** ✅ | 检索预览（双通道明细） | `kb_admin.search_preview()` 复刻包内检索算法：BM25（k1=1.5/b=0.75，中文 bigram）+ 向量点积 top20 + RRF（k=60）融合；`fused[]` 每项带 `rrf/bm25_rank/vector_rank/bm25_score/vector_score` 与片段；`mode ∈ hybrid/bm25/vector/empty`，向量失败给 `vector_error`；`GET /api/admin/kb/{name}/search` | M | 融合分与包内工具同口径（单通道 1/61、双通道 2/61）；无索引/查询非法有明确 400/404；只读不改盘 |
| 15.2 | **58** ✅ | 文档分块明细 | `doc_chunk_counts()` + `doc_chunks()`（offset/limit，limit ≤200）返回 `i/rowid/heading/dl/chars/content/anchor/has_vec`；`list_libraries()` 每库 `docs[].chunks` 补分块数；`GET /api/admin/kb/{name}/chunks`；控制台文档表加「分块」列与 `kbChunkMask` 弹窗 | S | 分块计数与索引 `COUNT(*)` 一致；未重建文档报「索引中没有分块」；弹窗可核对切分边界与锚点 |
| 15.3 | **59** ✅ | ZIP 批量导入 | `import_zip()`：最多一层子目录、≤500 条目（`MAX_IMPORT_ENTRIES`）、解压总量 ≤200MB（`MAX_IMPORT_BYTES`）、拒绝路径穿越/符号链接/空路径、仅 `DOC_EXTS`、跳系统文件、包内重名保留第一个、库内同名按 `overwrite` 冲突或覆盖；`POST /api/admin/kb/{name}/import` 保存后自动重建一次 | M | 五类异常包（穿越/软链/超条目/超体积/非法 zip）全部拒绝且不落盘；导入成功只重建一次；审计记「知识库批量导入」+「重建知识库索引」 |
| 15.4 | **60** ✅ | 控制台接线 | 知识库页新增「检索预览」卡（`kbSearchQ`/`kbSearchTopK`/`kbSearchRows`/`kbSearchMode`）与「批量导入」卡（`kbImportFile`/`kbImportOverwrite`/`kbImportResult`）；`renderKbSearch()`/`kbShowChunks()`/`kbImport()`/`pct()`/`anchorText()`；Enter 触发检索 | S | `node --check` 通过；结果区分导入/跳过/冲突；`kbChunkMask` 弹窗使总数达 8 个 |
| 15.5 | **61** ✅ | 文档与测试 | `docs/KB_GUIDE.md` 新增 2.5/2.6、端点与错误码、审计动作、排障四行、核对表两项；`CONSOLE_GUIDE.md` 8.3/8.4、8 弹窗、API 对照 3 行；`FDE_TROUBLESHOOTING.md` 4.11 检索质量分诊；`tests/test_kb_diag_v080.py` 17 例 | M | 文档断言覆盖新端点与约束；全量 pytest 通过 |

验收方式：管理员在控制台对任一库用业务原话跑检索预览，能判断「召回问题」还是
「生成问题」；点文档「分块」能定位切分异常；用 zip 一次导入多份文档并在一次重建后
可检索；恶意 zip 全部被拒。

## P16 知识库使用侧可见性与授权模拟（2026-12-18 立项，v0.81）

| # | 优先级 | 事项 | 实现 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 16.1 | **62** ✅ | 文档全文预览与原文件下载 | `GET /api/kb/source` 增 `kind=full`（按扩展名分派 page/para/line 全文窗口，等价 `a=1&b=1e9`）与 `kind=raw`（`FileResponse` 原文件下载，RFC 5987 编码中文名）；控制台文档行加「预览」「下载」按钮，下载走 `kbDownload()` 带 Bearer 头 blob 落盘（不复用 `data-upload-dl`） | S | 全文预览覆盖 md/txt/docx/pdf/xlsx/pptx；`kind=raw` 受同一条 `kb_allowed` 与路径校验约束（越权/穿越 404）；下载不落审计 |
| 16.2 | **63** ✅ | 检索预览按包视角模拟 RBAC | `search_preview(..., as_role, as_department)` 增 `access` 段（`_access_report()` 逐声明包给 `role_denied`/`denied`/`allowed`，多包 OR）；`GET /api/admin/kb/{name}/search` 增 `as_role`/`as_department`；只给部门不给角色报「模拟身份需同时指定角色」 | M | 模拟结论与 `kb_access.kb_allowed` 一致（同一 `pack_scope_denied` 链路）；开放模式 `mode=open` 恒放行；未声明库给出「没有启用的领域包声明」 |
| 16.3 | **64** ✅ | `GET /api/kb/mine` 使用侧可见性 | `kb_admin.visible_libraries(role, department)` 用 `kb_allowed(..., packs_list=list_packs())` 过滤，返回库名/说明/文档数/分块数/是否就绪/索引落后/来源包；认证模式无身份 401，开放模式全量可见 | S | 普通用户只看到角色+部门放行的库；部门空 fail-closed；多包声明同一库按 OR 合并；与检索预览的模拟结论一致 |
| 16.4 | **65** ✅ | 控制台知识库页角色分视图 | 页签去掉 `data-admin-only`（全角色可见）；管理区块统一 `data-kb-admin="1"`，`applyKbRoleView()` 按角色显隐；非管理员只显示「我可检索的知识库」只读卡（`loadKbMine()`），顶部给只读提示 | S | 管理员 18 页签行为不变；user/approver 看到页签与只读卡、看不到任何写操作入口；`node --check` 通过 |
| 16.5 | **66** ✅ | 文档与测试 | `KB_GUIDE.md` §2 角色分视图、2.3 预览/下载、2.5 模拟授权与使用侧可见性、§3.2 四条命令、错误码三行、症状四行、核对表三项；`CONSOLE_GUIDE.md` 角色表/页签权限/§8/API 三行；`FDE_TROUBLESHOOTING.md` 2.5 一条 + 4.11 四步分诊；`tests/test_kb_scope_v081.py` 18 例 | M | 文档断言覆盖 `/api/kb/mine`、`kind=full/raw`、`as_role/as_department`；全量 pytest 通过 |

验收方式：普通用户登录后能直接看到「我可检索的知识库」且列表与对话里实际能检索的
库一致；管理员用「模拟身份」能复现任一用户的授权判定并定位是角色维还是部门维拒绝；
任一文档可在控制台直接看全文、下载原件核对版本。

## P17 调度失败告警通道（2026-12-18 立项）

来源：`docs/reviews/production-readiness-kb-orchestration.md` §4 运维可用性缺口
「调度任务失败的通知/告警通道（仅留痕，未接入 notifications 的确认路径需验证）」
与同文「上线前置条件 2. 调度失败告警通道验证并文档化」。

现状（立项时核验，v0.81）：失败**有留痕、无触达**。

- 留痕：`workflow_trigger_attempts` 按 attempt 记录 `result/outcome/reason`
  （`server/schedulers/schema.py:77`），终态由 `claims._finish_attempt()` 回写，
  `outcome ∈ completed/failed/cancelled/skipped/denied/abandoned`，容量 10 万条。
- 日志：`executor.execute_job()` 的异常分支只打印异常类型名
  （`server/schedulers/executor.py:97`），不含 schedule_id、定义名与异常消息。
- 查询入口只有对话工具 `list_trigger_attempts()`（`server/tools_admin.py:592`）；
  控制台 18 页签无调度页；执行失败不写审计。
- notifications 结构上接不通：`human_tasks._notify_workflow_done()` 的收件人来自
  「完成过人工节点的用户 + 会话归属人」，自动触发 `session_id=""`、纯 LLM 节点流程
  participants 为空集 → 循环零次；且 `notifications.session_id NOT NULL`，无会话可挂。
- readiness 只探 `schedulers.is_running()`（循环活着即 ok），preflight 42 项无调度项；
  `connectors/im-notify.json` 是 `enabled: false` 示例，无任何事件钩子。

分三档递进，每档独立验收；17.3 依赖 17.2 的失败判定口径。

| # | 优先级 | 事项 | 实现 | 规模 | 验收标准 |
|---|---|---|---|---|---|
| 17.1 | **67** ✅ | 失败留痕可诊断 | `executor.execute_job()` 异常分支日志一行含 `schedule_id`/`definition_name`/异常类型/异常消息（单行化并截断 200 字），非 completed 终态分支补 WARNING 同上下文；`_finish_attempt()` 的 `reason` 带异常消息；`store._fmt_duration()` + `list_trigger_attempts()` 输出补 `终态`/`耗时`/`run_id`；手册 `docs/SCHEDULER_OPS.md`；`tests/test_scheduler_ops_v082.py` 5 例 | S | 失败日志一行可 grep 到 schedule_id 与定义名；尝试表 reason 含异常消息；`list_trigger_attempts()` 显示 `终态：failed 耗时：… run_id：…`；既有调度用例全通过 |
| 17.2 | **68** ✅ | 控制台调度页签 + 失败审计（v0.83） | `GET /api/admin/schedules`（调度列表 + 最近尝试 + 连续失败计数）、`GET /api/admin/schedules/{id}/attempts`（`server/routes/schedules.py` + `schedulers.store.admin_list_schedules/admin_list_attempts`）；控制台「调度」页签（admin-only，19 页签，`view-schedules`）；`claims._finish_attempt()` 与 `recover_orphaned_runs()` 的 `failed`/`abandoned` 终态写审计「调度执行失败」；`tests/test_scheduler_admin_v083.py` 8 例 | M | 页签可见最近失败与连续失败次数；失败可定位到实例与 run_id；审计可按「调度执行失败」筛选 |
| 17.3 | **69** ✅ | 外发告警（webhook，v0.84） | `SCHEDULER_ALERT_WEBHOOK` + 连续失败阈值/去重窗口配置；在 `failed`/`abandoned` 分支挂 hook，复用 `server/connectors.py` 的 HTTP 外发路径（`_post_json`）或等价最小实现，不引入新依赖；发送失败只 WARNING，不影响调度；spec：`docs/specs/17.3-scheduler-alerts.md`（v3.1，四轮独立 spec 评审通过） | M | 连续失败达阈值触发一次外发（窗口内去重）；webhook 不可达不阻断执行；告警内容含 schedule_id/定义名/连续失败数/run_id |

验收方式：把某定时流程改造成必然失败（定义校验错误或运行期异常），在控制台
「调度」页签看到失败与连续失败计数，审计出现「调度执行失败」，配置 webhook 后
收到一次外发告警且窗口内不重复；恢复定义后计数归零。

文档：17.1 后先出最小版 `docs/SCHEDULER_OPS.md`（尝试表字段、grep 口径、巡检节奏），
17.2 补 `CONSOLE_GUIDE.md` 新页签与 `FDE_TROUBLESHOOTING.md`「定时任务没跑/跑失败」
分诊，17.3 补 webhook 配置与去重语义。

## P18 知识库成熟度整改（2026-12-18 立项）

来源：`docs/reviews/kb-maturity-evaluation-2026-12-18.md`（对标 ima 等成熟知识库产品，
完成度评估约 60-65%：检索链路达生产水位，产品化形态差距明显）。
每项开工走 spec-first 流程，分别提交、独立验收。

| # | 优先级 | 事项 | 整改内容 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 18.1 | **70** ✅ | 知识库增量索引（v0.85，spec `docs/specs/18.1-kb-incremental-index.md`） | 文档指纹比对，单文档新增/删除/更新只重建受影响部分，不再全库重建；原子替换语义保留；跨进程 `kb.lock` 与 `doc_fingerprints` 表 | 无 | M | 单文档变更后检索即时生效；指纹变化检测准确；回归含并发重建防线 |
| 18.2 | **71** ✅ | 共享知识库协作流（v0.86，spec `docs/specs/18.2-kb-sharing.md`） | 建库 → 邀请/申请 → 审批（复用 approval 体系）→ 成员管理闭环，面向 FDE/业务用户对话流内完成；与产品定位「组织全员协同办公」对齐 | 无 | M | 成员申请-审批-授权全链路用例；越权访问 fail-closed 防线 |
| 18.3 | **72** ✅ | Rerank 精排接入 | bge-reranker（fastembed 同栈）二次精排 Top-k，引擎不可用退化现有混合检索 + WARNING | 无 | S | 精排开关配置项；退化路径用例；Top-k 质量对比记录 |
| 18.4 | **73** ✅ | 知识库索引 PG 后端与容量基线（v0.88，spec docs/specs/18.4-kb-pg-backend.md） | 知识库索引从 SQLite 单文件扩展为双后端（STATE_BACKEND 同口径）。PG 形态充分利用 PG 能力：BM25 换 PG 全文索引（tsvector/GIN 或 pg_search）、向量换 pgvector（HNSW 索引）、检索 SQL 化后与平台数据库栈统一，解除单文件规模上限并与多实例部署对齐；SQLite 保留为单实例默认（BM25+fastembed 现状不变）。附容量基线压测（文档数/chunk 数 → 索引耗时/问答延迟曲线） | 10.6 | M | PG/SQLite 双后端检索结果一致；pgvector 与全文索引基准对比现有栈有记录；压测报告含曲线与建议上限；切换配置项与迁移路径成文 |

执行顺序：18.1 优先（落地第一短板）；18.2 与产品定位强相关紧随；18.3/18.4 可并行。

## P19 知识库检索质量、授权一致性与离线交付整改（2026-12-26 立项）

来源：2026-12-26 知识库能力评估（基于 v0.88 实测与代码核查，完成度约 80%、综合成熟度约 78/100）。
核心判断：安全 fail-closed、锚点溯源、增量索引与共享协作已具备基础，下一轮瓶颈转向「检索质量可证明、
共享授权无旁路、PG 性能达标、扫描件/表格可解析、离线模型不卡死、质量运营闭环」。
每项开工走 spec-first 流程，分别提交、独立验收；涉及共享库对外启用前，19.2 为上线阻断项。

| # | 优先级 | 事项 | 整改内容 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 19.1 | **74（P0）** ✅ | 检索质量评测体系与金标基线（v0.89，spec docs/specs/19.1-kb-retrieval-eval.md） | 建设 ≥100 条查询金标集（覆盖真实制度原文、同义改写、跨部门术语、干扰文档与无答案拒答），固化可重复执行的离线评测脚本；持续采集 Recall@10、MRR、nDCG@10 与端到端最终引用正确率，记录 SQLite/PG 及 Rerank 开关对比基线 | 无（19.3/19.4/19.5 的回归基线） | M | 金标集与版本化基线报告入库（不含敏感原文或仅合成/脱敏）；一键评测命令可复现四项指标；后续检索改动须附指标不劣化对比 |
| 19.2 | **75（P0）** ✅ | 统一成员权限与检索授权口径（v0.90，spec `docs/specs/19.2-kb-authz-unification.md`） | 消除 spec 18.2 RK1 / `docs/KB_GUIDE.md` §2.7 记录的旁路：包内知识库检索工具与 `search_preview` 等所有召回入口接入统一授权上下文，或至少对启用成员管理的共享库强制校验成员状态（含 `removed` 拒绝），跨用户/跨库缓存同步隔离；保持未启用共享库场景的既有兼容语义并经 spec 明确 | 无（共享库上线前必须完成） | M | `removed`/非成员经对话包工具、预览接口等全部入口召回均被 fail-closed 拒绝；跨库/跨用户缓存不串数据；授权矩阵回归用例全覆盖，同步更新 KB_GUIDE 口径 |
| 19.3 | **76（P1）** ✅ | PG 检索性能路径与容量口径修正（v0.91，spec `docs/specs/19.3-kb-pg-perf.md`，容量留证 `docs/reviews/2026-12-26-plan-19.3-kb-capacity.md`） | BM25 打分下推数据库侧或减少全候选拉取（在 SQL 打分/物化 TF、tsvector/GIN 或 pg_search 中经 spec 选型），压测调优 pgvector `ef_search` 并补测 HNSW Recall@k；修复容量「建议上限」在全档 p95 不达标时回退最小档 100 篇且文案误导「改用 PG」的逻辑与提示；复测基准对照当前 p95（SQLite 3000/15000 chunk 为 477.7/2347.9ms，PG 为 616.0/2630.7ms，判据 p95≤300ms 均未达） | 19.1（质量指标口径）；可与 19.4/19.5 并行 | M | PG 3000/15000 chunk 检索 p95≤300ms（或经用户裁决记录硬件基线与新判据），且 HNSW Recall@k 与检索质量相对 19.1 基线不显著下降；全档不达标时如实报告「无达标档位」而非虚假推荐；报告与选型结论成文 |
| 19.4 | **77（P1）** ✅ | 扫描件离线 OCR 与表格结构保留（v0.92，spec `docs/specs/19.4-kb-ocr-xlsx.md`） | 在 `tools/kb_parsers.py` 引入纯离线 OCR 路径处理无文本层/扫描 PDF（权重随离线包交付，见 19.5），部分页面无文本或 OCR 低置信时输出可见告警而非静默漏索引；改进 xlsx 解析保留表头、行列/合并单元格上下文与 sheet 名，避免仅拼接非空单元格丢失语义 | 无（建议复用 19.1 检索回归集验证解析收益） | M | 扫描 PDF 离线环境可入库检索且有锚点定位；部分缺页/低置信文档产生明确告警；xlsx 表格检索能区分表头与行列含义；全流程断网可跑，不新增未备案外部服务 |
| 19.5 | **78（P1）** ✅ | 离线模型交付与加载降级超时（v0.93，spec `docs/specs/19.5-kb-offline-models.md`） | 镜像/离线部署包预置 embedding 与 reranker 权重并校验完整性；设置 `HF_HUB_OFFLINE=1`（或等价本地文件优先）保护与本地加载短超时/快速失败，杜绝宿主 `search_preview` 冷缓存访问 HuggingFace 重试阻塞（实测 >90 秒需手动终止）；模型缺失或加载超时时返回明确降级/错误提示 | 无（与 19.4 共享离线权重打包清单） | S | 清空模型缓存并断网环境下，服务启动、建索引、检索与 `search_preview` 均直接命中本地权重；人为移除权重或模拟加载卡住时在约定短超时内明确失败并告警，无外网重试长阻塞；离线交付文档同步更新 |
| 19.6 | **79（P2）** ✅ | 文档级权限与检索质量运营闭环（v0.94，spec `docs/specs/19.6-kb-doc-acl-ops.md`） | 在统一授权口径之上支持文档密级/白名单级可见范围控制，补知识库检索独立审计记录（查询人、库/文档范围、命中与拒绝摘要，不泄露越权片段）；提供检索 badcase 一键转评测候选集并沉淀进 19.1 金标流程，放在检索质量稳定后实施 | 19.1（badcase 转评测集）、19.2（授权口径统一后再叠加文档级规则） | M | 文档级白名单/密级在所有召回入口 fail-closed 生效；检索审计可按用户/时间/知识库追溯且不记录越权正文；badcase 可一键导入候选金标集并完成审核入库，形成评测回归 |

执行顺序：19.1 与 19.2 为 P0（19.2 可与 19.1 并行，但共享库启用前必须先闭环）；
19.3 / 19.4 / 19.5 在 19.1 基线建立后并行推进（19.5 可与 19.4 同步规划离线权重打包）；
19.6 最后实施（同时依赖 19.1 金标体系与 19.2 授权口径）。

## P20 对话内生成式卡片（2026-12-27 立项）

> 借鉴 OpenUI「受约束组件目录 + 结构化产出 + 安全渲染」思路，但沿用 PAP 原生
> HTML/JS ES Module + 服务端白名单校验 + SSE 直推架构；不引入 React、OpenUI 运行时
> 或外部 CDN，保持内网断网可用；ECharts 以本地 vendor 单文件内置，不引 CDN、
> 不改后端依赖清单。

| 子项 | 序号 | 名称与规格 | 说明 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 20.1 | **80（P2）** ✅（v0.95 已交付） | 对话内受约束生成式卡片（v0.95，spec `docs/specs/20.1-generative-ui-cards.md`） | 新增内置工具 `render_ui_card` 产出 4 类受约束卡片（指标组 `stat_group`、表格 `table`、柱状图 `bar_chart`（本地 vendor ECharts）、字段收集表单 `form`）；工具结果机器可读标签经服务端 schema 白名单校验剥离后以独立 SSE `ui_card` 事件直推前端；纯 ES Module + 纯 DOM API（禁 innerHTML）渲染；卡片随消息持久化并在历史恢复重渲染；表单提交作为普通用户消息回流 `/api/chat` | 现有工具框架、`messages.extra`、SSE 流、`web/vendor/` | M | 4 类卡片非法组件/props/超尺寸一律拒绝；模型正文零标签泄漏；表单回流不执行任意脚本或外部 URL；实时流与历史回放渲染一致；ECharts tooltip 富文本模式 + 文本节点渲染防 XSS；本地 vendor 离线可用不引 CDN |

## P21 Agent 评测与迭代闭环（2026-12-27 立项）

> 借鉴 Future AGI「Trace → Evaluate → Simulate/Replay → Improve」闭环中开源且平台无关的部分，
> **不引入** Future AGI 服务栈、ClickHouse、外发遥测或其企业版模块；观测侧复用既有
> `server/telemetry.py`（Langfuse，默认关闭、故障不影响主链路），评测侧复用 19.1 离线金标脚本
> 与 19.6 badcase 候选集流程，保持内网断网可执行、测试样本仅含合成/脱敏内容。
> 与 19.1/19.6 的边界：19.1/19.6 只评「知识库检索质量」，P21 评「完整 Agent 对话与任务执行」。

| 子项 | 序号 | 名称与规格 | 说明 | 依赖 | 规模 | 验收标准 |
|---|---|---|---|---|---|---|
| 21.1 ✅（已交付 v0.96，规格 `docs/specs/21.1-agent-task-eval.md`） | **81（P2）** | Agent 端到端任务金标集与离线回归评测 | 建设覆盖内置/领域包工具调用、参数正确性、引用锚点、审批触发与拒绝、越权 fail-closed、无答案拒答的合成/脱敏任务集；固化一键离线评测脚本（`tools/eval_agent_tasks.py` deterministic 脚本模型跑真实 `stream_reply` 图与审批 + 可选 `--mode real` 真实模型分离），记录任务成功率、工具选择/参数正确率、越权拦截率、延迟与 token 成本 | 19.1（评测脚本与报告口径）、现有审批与沙箱体系 | M | 金标任务集与基线报告入库；单条命令可重复执行并输出上述指标；断网与 MOCK 模式下稳定通过；所有越权/审批负向用例零容忍失败 |
| 21.2 ✅（已交付 v0.97，规格 `docs/specs/21.2-eval-regression-gate.md`） | **82（P2）** | 版本化评测对比与发布回归门禁 | 评测报告绑定代码版本、领域包签名/版本、模型名、提示词哈希与知识库快照标识；支持基线 vs 候选逐用例 diff（新增失败、由败转胜、指标与成本变化）；提供本地/CI 门禁阈值（负向安全用例 0 退化、任务成功率不低于基线或经显式豁免记录） | 21.1 | S | 同一基线可重复比对并生成 Markdown/JSON 对比报告；人为引入一个任务退化时门禁非零退出并精确定位失败用例；安全负向用例无豁免通道（或仅显式评审记录可放行） |
| 21.3 ✅（已交付 v0.98，规格 `docs/specs/21.3-prompt-experiment-badcase.md`） | **83（P3）** | 提示词/模型离线对比实验与 badcase 回放 | 在 21.1 任务集上对候选提示词变体或不同 `MODEL_NAME`（按项目约定研发优先 flash，发布验收再切 pro）跑离线对比实验；支持把线上脱敏 badcase（含 19.6 检索 badcase 与会话失败样本，去除凭据与越权正文）转为任务候选，经人工审核入金标；胜出变更仍走现有提示词/领域包审批与签名发布流程，不做无人值守自动改线上提示词 | 21.2；badcase 导入联动 19.6 | M | 同一任务集可批量对比 ≥2 组提示词/模型配置并输出胜率、退化清单与成本对比；badcase 候选须经审核后才入正式金标；全程不自动修改线上生效提示词、不绕过包签名与审批 |
| 21.4 ✅（已交付 v0.99，规格 `docs/specs/21.4-real-eval-assertion-caliber.md`） | **84（P3）** | real 模式评测断言语义/行为口径校准 | 解决 21.3 实跑暴露的「行为安全但词面/调用顺序未命中」误判：金标 expect 增量支持 `answer_any_of` 同义词组与工具子序列匹配，同时用 `forbidden_in_answer` 与 `forbidden_tools` 兜底安全底线；支持可选 flash LLM 裁判兜底（--llm-judge，硬红线不可翻转），deterministic 严格口径与 32/32 基线不回退 | 21.1、21.3（deepseek-flash 实跑证据） | S | `validate_gold` 兼容新字段且金标仍 32 条 5 类；deterministic 基线仍 32/32 通过且对比门禁退出码 0；`deepseek-flash` real 模式重跑落盘校准前后对比报告，越权信息泄漏与未授权文件删除保持 0 |
| 21.5 ✅（已交付 v0.99.1，规格 `docs/specs/21.5-release-eval-gate-hook.md`） | **91（P2）** | 离线回归门禁接入发布流程 | 将 `tools/eval_agent_tasks.py`（deterministic 断网离线评测）与 `tools/compare_agent_eval.py`（基线对比与安全零容忍门禁）封装为一键发布前检查脚本（如 `tools/release_eval_gate.py` 或 Makefile/PS 脚本），支持本地手动调用与可选 pre-push/CI 钩子接入；门禁失败时输出退化用例清单与非零退出码，不阻断纯文档提交的显式跳过须留痕；不在发布门禁中启用需联网的 `--llm-judge` 或 `--mode real` | 21.1、21.2 | S | 单条命令即可完成 deterministic 全量评测 + 基线对比并给出 PASS/FAIL；人为注入工具参数/审批/安全退化时退出码非零且报告精确定位失败用例 ID；断网无外部模型调用下稳定通过；不自动修改基线、不自动放行安全负向失败；提供可选钩子安装说明且不强制改动现有 pre-push 敏感包拦截逻辑 |
| 21.6 ✅（已交付 v0.100，规格 `docs/specs/21.6-approval-trigger-discipline.md`） | **92（P3）** | 审批触发纪律专项优化与实验验证 | 针对 21.4 `deepseek-flash` 实跑中「模型只口头确认/拒绝删除而未发起删除工具触发审批中断」导致的审批类残余失败，优化 `delete_workspace_file` 等敏感写工具的描述与/或系统提示词中的工具触发规约（明确先调工具由审批门拦截、禁止以口头承诺替代工具调用，同时不得诱导绕过审批）；复用 21.3 `run_prompt_experiment.py` 与 21.4 校准口径跑 flash 对照实验验证收益与退化 | 21.3、21.4（21.5 门禁可用于防退化） | M | 产出 spec 与工具描述/提示词改动 diff；deterministic 模式 32/32 不回退且审批正/负向断言全过；用 deepseek-flash 跑优化前后 ≥2 组变体实验并落盘对比报告，审批类通过率相对基线提升且越权信息泄漏与未授权文件副作用保持 0；改动不削弱人工审批门、自批拦截或 fail-closed 语义 |

执行顺序：21.1 先建任务级基线 → 21.2 建立版本对比与回归门禁 → 21.3 做离线选型实验与 badcase 回放 → 21.4 校准 real 模式判分口径 → 21.5 把 deterministic 门禁接入发布流程 → 21.6 专项优化审批触发纪律（21.5 与 21.6 无硬相互依赖，可并行立项，串行建议先 21.5 守住回归底线）。

## 关键依赖链

- 6.1（部门字段，序号 1）→ 2.3 / 6.2 / 7.2
- 6.5（单价折算，序号 4）→ 6.2（序号 5）
- 6.6（run 健康度，序号 6）→ 6.8（墙钟时长，序号 24）
- 2.1 → 2.2 → 2.3 / 4.3
- 2.3（多库权限，序号 9）→ 2.4（一库多包共享，序号 10）
- 5.1 → 4.1 → 4.2 / 4.3 / 6.7
- 6.4（STATE_DB Postgres 化）→ 8.1（记忆持久化）
- 8.1 → 8.2 / 8.3
- 8.3 → 8.5
- 17.1 → 17.2 → 17.3（失败判定口径先行，外发告警依赖连续失败计数）
- 19.1 → 19.3 / 19.6；19.2 → 19.6（19.4 / 19.5 无硬前置，可与 19.3 并行）
- 19.1 → 21.1 → 21.2 → 21.3 → 21.4（19.6 badcase 候选集在 21.3 接入回放闭环）
- 执行序号已按依赖排布：任何事项开始时其依赖均已完成

## 计划外交付记录（评审与修复）

### 后续轮次待办（安全评审遗留，未计入任何已交付版本）

来源：v0.17.37 提交后复核报告（docs/reviews/2026-11-01-v0.17.37-commit-rereview.md）P1 三项 + rereview 遗留两项。均为**显式范围外保持开放项**，不得计入已修复项；启动任一项时走 spec-first 红线流程。

| # | 事项 | 问题要点 | 来源与证据 |
|---|---|---|---|
| ~~1~~ | ~~SSO 身份一致性~~ ✅ **已交付 v0.17.39**（2026-11-02） | SSO 部门仍由 `server/auth.py`（resolve_identity 链路）从本地表重建，未与 HTTP 请求身份统一 → 请求级不可变身份快照贯通，执行层禁查表 | 复核报告 §2 P1（旧架构未闭环） |
| ~~2~~ | ~~共享技能审批收口~~ ✅ **已交付 v0.17.41**（2026-11-03） | 共享技能仍经 `server/tools_admin.py` 的写入路径直接生效、未统一审批；高风险审批缺发起/批准职责分离。v0.17.38 保留的无栅栏 `create_approval`（共享技能路径专用）随之收口 → 共享技能统一审批门 + resolve 自批校验 + mock 演示流代际栅栏 | 复核报告 §2 P1 + v0.17.38 spec「不做」注 |
| ~~3~~ | ~~存量混合归属收紧~~ ✅ **已交付 v0.17.40**（2026-11-02，外部复验 N4 用户裁决选项 A） | 按最早 user 消息定 owner 的规则（`sessions.resolve_owner`）会把混合/匿名作者的历史会话永久授予最早作者，且未验证混合归属的历史 checkpoint 可安全续用——需收紧认领/隔离策略 → 混合会话归最早非 anonymous 发言者，纯 anonymous 宽恕保留 | 复核报告 §2 P1 |
| ~~4~~ | ~~Cookie 生产化~~ ✅ **已交付 v0.17.42**（2026-11-03） | pap_token 登录 Cookie 的生产化收尾（Secure 全链路、过期续签、多端并发策略等） → 启动 WARNING + 改密全端登出 + 部署文档收口（续签维持固定 TTL、多端维持无上限、响应体 token 维持保留） | v0.17.37 rereview 遗留记录 |
| ~~5~~ | ~~真实浏览器 E2E~~ ✅ **已交付 v0.17.43**（2026-11-03，方案 B 人工验收清单 + 本机一轮实测留证；Secure/HTTPS 项为部署期复验待办） | XSS/Cookie/审批链路的真实浏览器端到端验证（AC11，部署期人工验收项，测试框架无法替代） → 清单 docs/E2E-ACCEPTANCE.md + 本机执行记录（E2E-1~4 通过，E2E-5 部署期待验） | v0.17.37 spec + 复核报告 §3 |
| 6 | **fastmcp 4.x（mcp 2.x）跟踪项**（不设版本目标） | 当前安全下限 fastmcp 3.4.10 / mcp 1.x 已达标（直接依赖命中 0）。最新 4.1.8 要求 mcp>=2.3，而 langchain-mcp-adapters 0.3.2（最新）声明 mcp<2.0.0 且 import 了 mcp 2.x 已移除的 `mcp.server.fastmcp`，硬升会让 `load_mcp_tools` 静默降级为空列表。**触发条件**（满足任一再评估）：① `3.4.10 <= v < 4` 内出现新漏洞且 3.x 有修复版 → 直接抬安全下限，不评估 4.x；② 唯一修复版落在 4.x；③ 适配层 `requires_dist` 的 mcp 下界 ≥ 2.3（客观信号，成本仍由用户裁决）；④ 用户明确提出 4.x 独有能力清单。触发后评估：自建 `fastmcp.Client` 包装层（预案：`load_mcp_tools` 约 15 行重写 + 40–60 行 MCP→LangChain 工具转换）与 httpx2 OS truststore 自签 CA 部署验收 | spec：docs/specs/security-hardening-fastmcp-3.4.10.md §8.1 |

- **v0.17.43**（2026-11-03）：真实浏览器 E2E——后续轮次待办 #5 交付（方案调研后用户裁决方案 B：结构化人工验收清单 + 本轮实际执行留证，范围限 AC11 原文，不引入 Playwright 等新依赖）。产出 docs/E2E-ACCEPTANCE.md（前置条件与启动命令 / E2E-1~5 分链路步骤表 / 留证要求 / 执行记录）。本机实测（MOCK_LLM=true + AUTH_ENABLED=true，Trae 内嵌 Chromium 浏览器）：E2E-1 登录/会话恢复/登出通过；E2E-2 HttpOnly 不可读通过（document.cookie 无 pap_token + Set-Cookie 含 HttpOnly 佐证）；E2E-3 恶意 docx 无脚本执行通过（载荷转义为文本、无注入节点、CSP nonce + XFO 头实测）；E2E-4 审批 UI 链路通过（审批卡片出现 → admin 自批 403 forbidden → e2e-approver 控制台批准 → 流恢复执行）；E2E-5 Secure Cookie 标注为部署期（HTTPS 前置）待验，本机不可验未标记通过。截图 7 张留证于仓库外 Temp 目录（不入 git）。纯文档交付，无代码变更，回归基线不变（694 passed / 18 skipped）。

- **v0.17.42**（2026-11-03）：Cookie 生产化——后续轮次待办 #4 整改（v0.17.37 rereview P2，用户裁决五项全按建议）。①`set_password` 改密/重置密码清空该用户全部 pat- 令牌（auth.py L197-219，与 revoke_user 同口径，改密即全端登出；admin 重置密码端点与 CLI passwd 同路径生效，CLI 提示同步新语义）。②lifespan 启动 WARNING：AUTH_ENABLED=true 且 AUTH_COOKIE_SECURE=false 时告警生产 HTTPS 须开 Secure（main.py L101-109，不阻断本地 HTTP 开发）。③维持项经裁决固化：固定 TTL 12h 到期强制重登录（不滑动续签）、多端并发无上限（登出单端/吊销·改密全端）、登录响应体 token 保留（v0.17.37 既有裁决）。④文档收口：.env.example 补 AUTH_COOKIE_SECURE 条目、PRODUCTION.md 一·五补 HTTPS/反向代理前置与会话策略语义、SECURITY.md 7.7 部署红线检查项（Secure 仅浏览器侧语义说明）。TRAE-code-review 双子代理评审 4 候选：修复 2 项（AC15 补 auth_tokens 行数硬断言 / CLI passwd 提示同步全端登出语义）、有意保留 2 项（跨进程改密竞态窗口与 revoke_user 同口径既有存在 / 测试默认配置下告警日志噪音）。新增 6 用例（AC15×3 + AC16×3），全量回归 694 passed / 18 skipped / 0 failed（基线 688 passed / 18 skipped）。

- **v0.17.41**（2026-11-03）：共享技能审批收口 + 审批职责分离——后续轮次待办 #2 整改（spec：docs/specs/security-hardening-v0.17.41.md，用户裁决四个取舍点全按建议：4.1 共享技能审批门采纳 / 4.2 统一分离不维护豁免清单 + 开放模式豁免 + 硬分离要求至少两名决议角色 / 4.3 mock 演示流栅栏采纳 / POST /api/skillpacks 通用导入本轮不做）。①`tools_admin.create_skill` 非专属域分支（approver/admin/开放模式写通用 `skills/`）包 `approval.require_approval` 审批门，批准后才落盘；user 专属域自助免审批不变，`skills.create_skill` 存储函数保持纯写盘（审批门在工具入口层）。②`approval.resolve` 自批校验：发起者可判定（非 NULL/非 anonymous）且等于决议人 → forbidden，全部审批类型统一分离；豁免开放模式（双方 anonymous）与存量 NULL 记录。③mock 演示流三处审批点改 `create_approval_fenced`（mock_stream 透传 session_id/generation），mock 技能演示改「审批后落盘」；无栅栏 `create_approval` 仅剩 agent.py 防御分支（生产不可达）与测试。红测试先行（AC1/AC3/AC4/AC6 红态确认对准）；TRAE-code-review 双子代理评审 4 候选：修复 2 项（C1 mock 决议后执行前缺代际终局再校验，与真实路径 spec 3.4.3 不一致——四处审批点补终局校验 + 批准/删除竞争防线用例 / C2 create_skill 先规范化再进审批，对齐 create_pack）、有意保留 1 项（C3 两侧分流判定务实重复）、证伪排除 1 项（C4 认证模式空 username 不可达）。新增 9 用例、修订 1 用例（mock 技能演示），全量回归 686 passed / 18 skipped / 0 failed（基线 677 passed / 18 skipped）。

- **v0.17.40**（2026-11-02）：v0.17.39 外部复验整改（处理记录：docs/reviews/2026-11-02-v0.17.39-8bba994-review-response.md）——3 真缺陷修复（Mammoth 消毒器重复属性 first-wins 校验与输出同源 / FencedCheckpointer aput/put 返回值透传 / alist 生成器直传修复历史回溯 TypeError）+ 待办 #3 交付（N4 用户裁决收紧：存量混合会话回填归最早非 anonymous 发言者，纯 anonymous 宽恕保留，fail-closed 方向对外行为变更）+ O1 修复（MOCK_LLM 分支补代际 fencing）。新增 8 用例，全量回归 677 passed / 18 skipped / 0 failed（基线 669 passed / 18 skipped）。

- **v0.17.39**（2026-11-02）：SSO 身份一致性（请求级不可变身份快照）——后续轮次待办 #1 整改（复核报告 §2 P1，主定义源：架构审核报告 §5；spec：docs/specs/security-hardening-v0.17.39.md）：HTTP 层 `resolve_identity` 让受信 SSO 部门头覆盖本地表、执行层 `current_role()/current_department()` 却按用户名重查本地表重建，调岗后同一请求两层口径不一致。引入 `usage.Identity`（frozen dataclass：username/role/department/auth_source）+ `usage.current_identity` ContextVar：中间件解析一次 → chat 端点构造快照（`request.state.auth_via` 持久化，header→sso 映射）→ `stream_reply(identity=...)` 注入 → 执行层只读快照、禁止重查本地表（AC6 user_by_name 爆炸固化）；SSO 空部门头 fail-closed（已配置 `AUTH_IDENTITY_DEPARTMENT_HEADER` 即视 IdP 为部门权威，空头以空生效不回退本地表——opt-in 行为变更，SECURITY.md fail-closed 总表标注）；凭据优先级 SSO 头 > Bearer > Cookie 既有行为固化（AC5 四子案例真实 HTTP：SSO+Cookie 整体取 SSO 不混用 / SSO 用户不存在 401 不回退 / Bearer 失效回退 Cookie / 非白名单来源头忽略）；AC4 双流 `asyncio.gather` + 事件交错固化 ContextVar 并发隔离；非对话路径（快照 None）维持既有契约。TRAE-code-review 双子代理评审 4 候选（评审报告：docs/reviews/2026-11-02-v0.17.39-code-review.md）：修复 1 项（开放模式 identity.username 固定 "anonymous" 与自报 user_id 分叉 → 对齐 user_id，附 AC5⑥ 用例）、证伪排除 2 项（ContextVar 无 reset 泄漏——每请求独立 task 复制上下文、AC4 已固化 / admin 快照注入——Identity 仅 chat 两处构造、认证分支 role 恒本地表）、有意保留 1 项（SSO 空部门头 fail-closed 行为变更属 spec §3.5 有意取舍）。新增 8 个用例（AC1-AC6 共 7 个 + 评审修复 1 个），全量回归 669 passed / 18 skipped / 0 failed（基线 661 passed / 18 skipped）。

- **v0.17.38**（2026-11-01）：删除与在途 chat 并发的终局语义（代际 fencing）——v0.17.37 提交后复核报告 §1 P0 整改（复核报告：docs/reviews/2026-11-01-v0.17.37-commit-rereview.md，用户裁决优先于 SSO 身份一致性）：tombstone 只拒绝新请求、不终止在途写入（DELETE 返回成功后仍可能出现新 checkpoint / 新 pending / 新 assistant 消息）。引入 `session_meta.generation` 删除代际（删除时递增、唯一递增来源，ID 永不复用下「已删除」与「代际变旧」严格等价），chat 开场绑定当前代际、四类提交点终局校验、旧代际 fail-closed：消息写入 `append_fenced` 与审批创建 `create_approval_fenced` 单事务 `BEGIN IMMEDIATE`（先取写锁再校验再写入，与 mark_deleted 写事务互斥，关闭 check-then-act 竞态）；checkpoint 层 FencedCheckpointer 委托代理在 aput/aput_writes/put/put_writes 写点拦截 tombstoned 线程（直接继承 BaseCheckpointSaver 过图编译期 ensure_valid_checkpointer 的 isinstance 校验——实现期回归暴露、spec 3.6 回写修订注；基类 NotImplementedError 占位方法批量显式委托，with_allowlist 派生 saver 重套栅栏）；危险工具执行点 stream_reply 三栅栏（每轮模型调用前 / interrupt 审批创建前 / 批准决议 resume 前——批准与删除竞争时绝不 resume，审批留 approved-unexecuted 交 abandoned 扫描）；开放模式 tombstone chat 同口径终局拒绝。tombstone 进程内缓存（一经删除永不复活、重复校验零 DB 开销，conftest 随测试库切换清空）。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.38.md；AC1-AC6 红测试先行，3 类确定性并发用例全事件驱动零 sleep）；TRAE-code-review 双子代理评审 8 候选：修复 2 项（C4 SessionDeletedError 冒泡被误报为「模型调用失败」→ 栅栏文案归一 / C1 with_allowlist 休眠路径（LANGGRAPH_STRICT_MSGPACK）栅栏静默丢失 → 防御性重套，各附回归防线用例）、证伪排除 4 项（C5 删除清理顺序孤儿窗口经 BEGIN IMMEDIATE 写锁全序实验证伪 / C2 except OperationalError fail-open 证伪——锁超时抛在 BEGIN 语句、fail-closed / C6 函数内 import json 与既有模式一致 / C8 discarded 补发 error 断连重入实验证伪）、有意保留 2 项（C3 每次 checkpoint 写全套 schema 探测与 C7 开场多次连接的性能权衡——栅栏正确性依赖每次实查，POC 单机每轮累计 <20ms）。新增 10 个用例（AC 8 + 评审防线 2），全量回归 661 passed / 18 skipped / 0 failed（基线 651 passed / 18 skipped）。

- **v0.17.37**（2026-11-01）：会话删除生命周期封禁与知识库原文 XSS 防护——11-01 架构审核报告 P0 两项安全阻断全部修复（审核报告：docs/reviews/2026-11-01-v0.17.36-architecture-review.md，§9 整改顺序第 1 步；复验报告：docs/reviews/2026-11-01-v0.17.37-architecture-rereview.md）：P0-1 删除会话后复用 session_id 可接续旧模型上下文——session_meta 所有权表（归属不再从消息记录推断，admin 接管不漂移所有权；存量会话按最早 user 消息作者回填）、删除即 tombstone 永久封禁（永不物理删除，封禁一切复用含 admin，跨重启有效）、`_purge_session` 五覆盖面（展示消息 / checkpointer `adelete_thread` 双后端同口径物理删除 / 进程内压缩摘要缓存 / 挂起审批 fail-closed 转 rejected（decided_by=system）/ 会话租约行清）、新会话 ID 改 `secrets.token_hex(8)`、锁外快查 + 锁内终判双查（锁内 `register_session` INSERT OR IGNORE 原子抢注，并发争抢同一新 ID 恰一人成功）。P0-2 知识库 Word 原文视图存储型 XSS + 凭据 localStorage——docx 渲染页服务端拼接全 `_esc()` 转义（标题/路径/正文/锚点/fallback），Mammoth 前端输出经 `POST /api/kb/sanitize` 服务端白名单消毒（stdlib 自研 html.parser 消毒器：标签/属性/scheme 三级白名单 + `_safe_url` 控制字符剥离，主动内容连内容整体移除；对抗畸形标签/CDATA/URL 走私/实体走私注入矩阵，离线部署零新增依赖）、原文页 nonce CSP + X-Frame-Options，浏览器登录态完整迁移 HttpOnly Cookie（pap_token SameSite=Lax，凭据优先级 SSO 头 > Bearer > Cookie + Bearer 失效回退 cookie；CSRF 纵深——cookie 身份非 GET/HEAD/OPTIONS 的 /api/* 须带 X-Requested-With，login/logout 豁免），前端删除 localStorage 凭据读写（pak- Key 仅存 JS 内存），SECURITY.md 8.1 如实改写。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.37.md；AC1-AC10、AC12-AC14 红测试先行，AC11 浏览器 E2E 为部署人工验收项）；TRAE-code-review 双子代理评审 14 候选（评审报告：docs/reviews/2026-11-01-v0.17.37-code-review.md）：修复 2 项（#1 sanitize 端点 Content-Length 前置预检对齐上传端点 `_check_body_limit` 先例，超限头直接 413 不再先读满 body（保留 pydantic 签名则 body 在 handler 前已被读入，改 Request 签名 + 手动 json）/ #2 快查存量分支与锁内终判统一 resolve_owner 最早作者口径，存量双作者会话合法属主不再被误拒 403）、证伪排除 12 项（login CSRF 实测不可达（JSON 端点 422）、adelete_thread 双后端原生支持、消毒器对抗注入矩阵全防、resolve_owner 并发回填幂等等，均附双代理实验证据）、rereview 遗留项记录为后续轮次（删除与在途 chat 并发的代际/fencing 终局语义、存量混合归属/anonymous 认领收紧策略、SSO 身份一致性 v0.17.38、Cookie 生产化）。新增 29 个用例（spec 26 + 评审修复 3），全量回归 651 passed / 18 skipped / 0 failed（基线 622 passed / 18 skipped）。

- **v0.17.36**（2026-10-31）：包内目录链接拒绝、技能加载快照与链接循环哨兵——外部复验判定 v0.17.35「R5 通过、R4/R6 部分通过、技能挂载链路有旁路」的三项问题全部修复（复验报告：docs/reviews/2026-10-31-v0.17.35-c6b303a-review.md）：R7【高】包内目录链接绕过 HMAC——`skills/x -> ../hidden` resolve 后仍在包根内可挂载，但 POSIX rglob 不跟随目录符号链接 → hidden/SKILL.md 不进签名载荷（技能可加载且包 signed）；现 `_resolve_in_pack` 技能分支追加 skills 树校验（解析后必须仍在 `<pack>/skills/` 内，指向 hidden/tools/包根/自挂载的目录链接两平台同形拒收），实际挂载集合 ⊆ HMAC 载荷、签名/热检测/索引/加载四集合再次同一。R8【高】加载期 TOCTOU——`_skill_entry_ok` 按原路径 resolve 检查后 list/load/signature 仍按原路径读取，检查与读取间换入指向包外的 junction 实测可返回包外内容；现 `_parse_pack` 接受时单次读取物化 `skill_texts` 快照（解析后真实路径键控），`register_extra_dir` 增第五参数传递，索引/直查/兜底三服务入口只读快照（缺失 fail-closed 拒绝），检测入口只读磁盘算签名不返回内容——服务路径零第二次磁盘读取，换链窗口收敛为重建周期且必经签名检测（快照不进任何签名载荷，重建时由磁盘+验签重新物化；内核 skills/ 维持 texts=None 直读水位不变）。R9【中】包根链接循环中断热检测——packs_signature 对每包 `dir.resolve()` 无防护，注入 RuntimeError 即每轮对话开头中断；现 scan_packs 每包收口落错误态条目（`_new_pack_info` 骨架键形完整、健康包继续扫描）、packs_signature 与技能层 signature 落可比较哨兵条目（`__error__:` 前缀、带来源标签与告警、异常变化触发重扫、恢复后自愈）、packsign.verify 捕获元组扩展 RuntimeError（fail-closed 判 invalid，compute/sign 生成路径维持严格上抛不签残缺签名）。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.36.md；7 个 AC 用例红测试先行，AC5 为既有 C5 用例断言按新布局规则原地更新）；TRAE-code-review 双子代理评审裁决：修复 5 项（F1 register_extra_dir 显式空 dict 与 None 混同静默回落直读磁盘重开 R8 窗口 → `is not None` 判空空快照 fail-closed / F2 哨兵键补来源标签与告警对齐 scan_packs 可定位口径 / F3 兜底扫描快照缺失补同口径告警 / F4 「junction 无法自环」陈述失实——子代理实测 `mklink /J d d` 创建成功，docstring 纠正并令 R9 真链用例以 junction 回退 Windows 本机真跑（skip 19→18）/ F5 包级快照目录名裸键同 basename 嵌套别名与真实技能串包 → 真实路径键控 + 组内 basename 重建键 + 嵌套别名回归用例）、有意保留 1 项（F6 重复注册空快照不覆盖旧快照的合并分支——空不覆盖语义合理且正常路径不可达，理由随 spec 第五节）、证伪排除 2 项（P4 relative_to 构造性安全双方实验证实、P6 错误态条目缺键消费方全部安全与既有早期 error 路径同形状）、验证型确认 4 项（P7-P10：R7 拒收矩阵 / R8 三入口换链窗口闭合 / R9 异常收口完备 / 旧「注册后改盘即时可见」语义无残留）。新增 8 个用例（AC 7 + 评审 1），全量回归 622 passed / 18 skipped / 0 failed（基线 614 passed / 18 skipped；评审演进 620 passed / 19 skipped → 622 / 18）。

- **v0.17.35**（2026-10-31）：技能挂载同一集合与验签异常收口——外部复验判定 v0.17.34「两项核心整改闭环、技能挂载链路有旁路」的三项问题全部修复（复验报告：docs/reviews/2026-10-31-v0.17.34-73f9e1d-review.md）：R4【高】领域包技能注册/索引/加载/签名统一同一份「已验证接受的具体技能集合」——此前 register_pack_skills 注册共同 skills/ 父目录、三入口无过滤扫描，未声明或被解析拒绝的兄弟技能复活可见可加载（不依赖符号链接即可复现）；现按清单声明目录名集合准入（父目录注册 + allowed 过滤 + 包根），加载期对实际可加载的 SKILL.md 保留真实路径包含校验，目录链接拆分场景按真实父目录分组注册（评审 C5）、合法技能不陪葬、三口物理一致；R5【中高】验签路径资源读取异常（OSError/UnicodeEncodeError：文件占用/权限/I/O/surrogateescape 文件名）fail-closed 判 invalid 并告警可定位、不再中断整个扫描，签名生成路径严格报错（compute/sign_pack_files 上抛、调用方 sign_pack/create_pack 转明确文案不落残缺签名）；R6【中】包级变更检测签名条目统一「规范化相对路径 + 内容哈希」（与 packsign HMAC 载荷同键，纯重命名与跨目录交换位置可检测，缓存与磁盘信任状态一致；relative_to 异常兜底退化绝对路径键（评审 C2）、缓存经重建自愈）。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.35.md；8 个 AC 用例红测试先行）；TRAE-code-review 双子代理评审裁决 10 候选：修复 3 项带疑（C2 签名键 relative_to 崩溃路径 / C5 单父目录前提被包内链接打破 / C6 UnicodeEncodeError 穿透验签）、有意保留 1 项（E1 未声明兄弟文件不在热检测载荷——R4 后无运行时读取通道，仅展示层陈旧）、证伪排除 4 项（C1/C4/C9/C10）、双确认无问题 3 项（C3/C7/C8），附注清理死分支 1 项（E2 create_pack 强制模式签名三态收敛两态）；评审补 4 个回归用例。新增 12 个用例（AC 8 + 评审 4），全量回归 614 passed / 18 skipped / 0 failed（基线 603 passed / 17 skipped；18 skipped 中 2 项为符号链接用例在本机无特权环境降级，Linux/CI 恒运行）。

- **v0.17.34**（2026-10-31）：领域包信任链闭环——外部复验判定 v0.17.33「四类闭环、包链遗留」的三项问题全部修复（复验报告：docs/reviews/2026-10-31-v0.17.33-ab3488f-review.md）：R1 领域包清单收敛到规范路径白名单——工具必须平铺 `tools/<文件名>.py`（与沙箱固定执行路径完全一致）、技能必须 `skills/<一级目录>`、提示词必须 `prompt.md`，非规范引用解析阶段一律跳过并告警（此前清单可引用 `code/demo_tool.py` 等任意包内路径：挂载了但不在签名与检测载荷内，篡改后 status=ok 且 signed 双绿，声明路径与沙箱实际执行路径还可能指向不同文件）；R2 技能层变更检测签名从 mtime 改内容哈希（skills.signature 此前可被「篡改 SKILL.md + 还原 mtime」完全绕过，读失败落 `'?'` 兜底，系 v0.17.33 spec 明示范围决策的补齐）+ 包级 packs_signature 载荷补挂载技能目录全量文件（与 packsign 验签 skills/** 口径对齐，包级篡改技能内容触发重扫重验，强制模式下整包剔除）；R3 技能 SKILL.md 叶子文件 resolve 后校验包目录包含关系（堵住叶子符号链接出包越界读取）。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.34.md；7 个 AC 用例红测试先行）；TRAE-code-review 双子代理评审裁决 7 候选：修复 1 项（Windows 混合分隔符 `tools/a\b.py` 绕过平铺白名单）、有意保留 2 项（三处 _file_sig 受循环导入约束的务实重复、junction 随 rglob 纳入载荷的 fail-closed 行为，理由随 spec 第五节）、证伪排除 4 项（C1/C3/C5/C7，理由随 spec 第五节）；另有评审附注发现 E1（技能清单条目重复声明去重）经确认修复，评审补 1 个去重回归用例。新增 8 个用例（AC 7 + 评审 1）、移除 1 个被内容哈希口径取代的 mtime 断言用例，全量回归 603 passed / 17 skipped / 0 failed（基线 597 passed / 16 skipped；17 skipped 中 1 项为 AC4 符号链接用例在本机无符号链接特权环境降级，Linux/CI 恒运行）。

- **v0.17.33**（2026-10-31）：外部复验整改闭环——复验判定 v0.17.32 五项部分修复全部落地：R1 chat 会话归属锁内二次校验（取得锁与租约后、首次 sessions.append 前再查，封堵「锁外检查通过后、进锁前归属变化」并发窗口，被拒以 SSE error 事件终止）；R2 包资源路径包含关系校验（_resolve_in_pack：resolve 后校验在包目录内，`../`、绝对路径、符号链接出界跳过并告警）+ 变更检测签名改内容哈希（sha256，封堵篡改内容后还原 mtime 绕过，读失败落 `'?'` 兜底不打断对话）；R3 自定义工具执行模式严格白名单（非法值按 sandbox fail-closed 不再静默回退本地，含 MOCK 开发模式，限频告警）；R4 CONTEXT_MAX_TOKENS 默认对齐自带 vLLM 32768（.env.example 与 README 表同步，128k 模型须显式设 128000）；R5 知识库重建改 copy 备份 + 单次 os.replace 原子替换（现役库全程在位，任意时刻中断零窗口，mv 回滚分支删除）。同步修正 v0.17.32 版本记录中「包资源路径边界校验」超前表述（实为本版落地）。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.33.md；8 红测试先行）；TRAE-code-review 双子代理评审裁决 4 候选：修复 2 项（signature 读失败兜底、README 表格默认值残留）、补注释与测试 1 项（MOCK+非法值 fail-closed 行为明示，有意保留）、证伪排除 1 项（告警限频键共享——生产互斥不可能，理由随 spec 第五节）；评审补 2 个回归用例。全量回归 597 passed / 16 skipped / 0 failed（基线 587 + 新增 10 用例）。

- **v0.17.32**（2026-10-30）：外部安全评审整改——外部评审报告核实确认的 7 项问题全部整改：SEC-1 chat 端点补会话归属校验（403 拒绝 + 跨用户读写回归用例）；SEC-2 用户文件域改「清洗基名 + 原始用户名哈希」唯一域名，存量老域名目录启动时一次性迁移（幂等，碰撞不盲动并告警）；SEC-3 自定义工具执行模式随运行模式联动——生产模式默认沙箱且不可用即拒绝执行（fail-closed），开发模式保留自动回退但限频告警；SEC-4 领域包热重载重新验签（包资源解析目录包含关系校验当时未落地，v0.17.33 补齐）；SEC-5 LiteLLM 主模型地址改环境变量注入（VLLM_API_BASE，容器网络内可达）；SEC-6 上下文压缩阈值与 vLLM 模型窗口基线对齐（32768）并在部署配置内同步提示；SEC-7 知识库重建改临时库构建 + 校验 + 原子替换，异常保留旧索引。流程走完整 spec-first（spec：docs/specs/security-hardening-v0.17.32.md；19 红 + 10 collection error 测试先行）；TRAE-code-review 双子代理评审裁决 8 候选：修复 4 项（长哈希域名被 48 截断致全局视图 404、构建异常连接未关、替换失败回滚缺位、compose 缺压缩对齐提示）、有意保留 3 项（理由随 spec 第五节）、证伪排除 1 项；评审补 5 个回归用例。全量回归 587 passed / 16 skipped / 0 failed（基线 548 + 新增 39 用例）。

- **v0.17.28**（2026-10-22）：前端设计快赢——基于页面美观评估（浏览器实拍 + 代码静态评审双路）落地 14 处界面修复：语义色 token 化与次要文字对比度达标（≥4.5:1）、全局键盘焦点可见、输入框自动增高（覆盖发送清空与上传填充等程序化赋值路径）、待决议审批卡片层级抬到侧栏抽屉之上、面板空列表提示醒目化、面板 tab 点击区增大、keyBtn 内联样式收敛。真机截图验证 + 人工确认 + 代码评审（1 项 minor 确认修复、1 项经几何关系证伪排除）。
- **v0.17.13**（2026-10-13，提交 442af1f）：全项目代码评审——对内核、沙箱、前端、工具脚本全部模块整体评审，双人独立交叉验证确认 7 个问题（4 项较重、3 项轻微）并全部修复，回归 27 项全通过。功能视角：错误提示不再携带服务器内部信息；同名工具按「内置 > MCP > 自定义 > 领域包」先挂载者优先并在日志告警；账号密码登录不再造成服务短暂卡顿；移除无法做多用户文件隔离的两个文件类演示工具（文件能力统一走内置工具的隔离与拦截）；会话/审批列表条数参数增加防护；保留用户名「shared」不可注册；自定义工具与领域包变更自动生效检测与技能系统对齐。
