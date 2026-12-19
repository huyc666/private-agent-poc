# P11 C 类业务裁决（2026-12-17）

- 来源：`docs/reviews/production-readiness-summary.md` C 类第 9–11 条
- 基线：v0.77（HEAD `a7b0e71`）
- 性质：业务/合规裁决 + 一次真实模型验收；除本文件与配套文档外不改业务代码

## 裁决摘要

| # | 事项 | 裁决 | 是否阻塞上线 |
|---|---|---|---|
| C1 | 生产模型 pro 版本最终效果验收 | **通过**（2026-12-17 实测 5/5、阈值 100%） | 否（已关闭） |
| C2 | 知识库数据分级权限模型 | **现状口径满足分级要求**，不立项改造；补齐「分级判定表」与配置规约 | 否（已关闭，附运维规约） |
| C3 | 观测数据合规（Langfuse 是否启用/出域） | **默认关闭，生产仅在内网私有化栈显式开启**；配套保留期与清理规约 | 否（已关闭，附合规前置条件） |

三项均不改变代码架构。C1 的验收结论依赖本次实测；C2、C3 的结论依赖
现有实现（`server/kb_access.py`、`server/telemetry.py`），裁决只固定
「口径」与「部署规约」，不新增能力。

---

## C1 生产模型 pro 版本最终效果验收

### 背景

仓库根 `AGENTS.md` 的模型选型约定：研发/测试（含人工验收、功能联调）首选
flash 版本（如 `deepseek-v4-flash`）；**生产/正式发布验收按需切回 pro 版本
验证最终效果**；配置位置 `.env` 的 `MODEL_NAME`，改后重启生效。

研发期全部回归与演示都在 flash 上完成，pro 的效果没有同期证据，
P11 汇总因此把它列为 C 类第 9 条。

### 验收方法

用仓库自带评测脚本对固定语料跑「生成 → 五道门 → 阈值比对」：

```powershell
.venv\Scripts\python.exe tools\eval_pack_drafts.py --model deepseek-v4-pro --out data\eval
```

- 语料：`evals/pack_drafts/corpus` 固定 5 例（contract / expense-deadline /
  procurement / reception / travel），每次运行使用临时 `PACKS_DIR`、
  `PACK_DRAFTS_DIR`、计量库，不污染运行时数据。
- 五道门：G1 结构、G2 可追溯、G3 代码语法与静态检查、G4 沙箱直跑
  （`/run_tool` 真实执行生成的工具代码）、G5 公式/阈值提取。
- 通过判定：五道门全 `pass` **且** 阈值命中率 100%。
- 模型端点：`.env` 的 `LLM_BASE_URL`（本次为 `https://api.deepseek.com/v1`），
  密钥为该环境已配置的 `LLM_API_KEY`。

### 实测结果（2026-12-17）

pro（`deepseek-v4-pro`，沙箱在线）：

| 用例 | 门禁 | 阈值 | gaps | 工具/技能 | 耗时(s) | 调用 | tokens | 结果 |
|---|---|---|---|---|---|---|---|---|
| contract | 5/5 | 7/7 | 0 | 3/2 | 261.5 | 2 | 25967 | 通过 |
| expense-deadline | 5/5 | 3/3 | 0 | 3/2 | 247.2 | 2 | 24527 | 通过 |
| procurement | 5/5 | 4/4 | 0 | 3/2 | 235.2 | 2 | 24160 | 通过 |
| reception | 5/5 | 5/5 | 0 | 2/1 | 229.3 | 2 | 22922 | 通过 |
| travel | 5/5 | 2/2 | 1 | 2/1 | 202.2 | 2 | 19241 | 通过 |

合计：**通过 5/5**，平均阈值命中 **100%**，总耗时 1175.5s，模型调用 10 次，
116817 tokens。

flash 同日对照（同一语料、同一沙箱、同一时段）：

| 用例 | 门禁 | 阈值 | gaps | 工具/技能 | 耗时(s) | tokens | 结果 |
|---|---|---|---|---|---|---|---|
| contract | 5/5 | 7/7 | 0 | 2/2 | 35.1 | 13660 | 通过 |
| expense-deadline | 5/5 | 3/3 | 0 | 3/2 | 40.6 | 15729 | 通过 |
| procurement | 5/5 | 4/4 | 0 | 3/1 | 39.6 | 15195 | 通过 |
| reception | 5/5 | 5/5 | 0 | 2/2 | 45.5 | 16174 | 通过 |
| travel | 5/5 | 2/2 | 1 | 3/2 | 46.8 | 12581 | 通过 |

合计：**通过 5/5**，阈值 **100%**，总耗时 207.6s，73339 tokens。

### 结论

- 两档模型在固定语料上**同为 5/5、阈值 100%**，pro 未出现「质量更高」的
  可见收益；质量差异在本语料上不可分辨。
- pro 的代价是确定的：总耗时 **5.7 倍**（1175.5s vs 207.6s），tokens
  **1.59 倍**（116817 vs 73339），单例最慢 261.5s（contract）。
- 历史基线对照（README 版本记录）：v0.54.0 flash 7/10、阈值 90%，pro 3/5、
  阈值 97%；v0.57.0 flash 8/10、阈值 100%，pro 8/10（去重 4/5）、100%。
  本轮两档均 5/5、100%，说明 v0.57 之后的门禁与提示词收敛已经抹平了
  两档差距，pro 不再是「通过率更高」的保险。
- **裁决：pro 终验通过，生产可选 pro 或 flash**。选型建议按场景而非按
  「更贵更稳」的直觉：
  - 对时延敏感、生成量大（批量草稿、定时任务）→ flash；
  - 对单份制度文档质量要求高、可接受分钟级等待（一次性上线建包）→ pro；
  - 两者都必须在 `MODEL_PRICES` 配单价，否则费用配额与金额报表失真
    （`server/preflight.py` 的 `capacity.model_prices` 会 fail）。

### 复验条件

下列任一变化发生时重跑本评测，并把新结果追加到本节：

- 更换模型供应商/型号（含 pro 的版本号变更）；
- 门禁规则、提示词模板、草稿生成流程有行为改动；
- 语料更新（新增/替换用例）。

留证：`data/eval/deepseek-v4-pro-20261217-220540.{md,json}`、
`data/eval/deepseek-flash-20261217-220918.{md,json}`（`data/` 不入 git，
需要长期留存的请复制到仓库外的证据目录）。

---

## C2 知识库数据分级权限模型

### 背景

P11 的 11.4 报告提出：「知识库权限模型明确（当前全员可见口径是否满足企业
数据分级）」，并把它列为「企业落地的关键决策点」。报告的措辞容易被读成
「平台只有全员可见一种口径」，实际实现早已是**库级分级**，缺的是把口径
写成可裁决的规则。

### 现状（代码事实）

判定链只有一处实现，提示层、工具执行层、原文定位端点共用：

| 位置 | 作用 |
|---|---|
| `server/kb_access.py:23` `kb_allowed(kb, role, department, packs_list)` | 定位端点权限；库名必须被启用包 `knowledge_bases` 声明，任一声明包按「角色+部门」放行即通过（一库多包 OR 合并） |
| `server/custom_tools.py:568` `pack_scope_denied(...)` | 包级 RBAC 唯一判定；`allowed_roles` 与 `allowed_departments` 为 **AND**，admin 跨部门放行，未分配部门不命中白名单 |
| `server/routes/kb.py` `GET /api/kb/source` | 认证模式下取请求身份；无权与不存在一律 404，不回显库清单 |

现役三个库的实际口径（`packs/*/pack.yaml`）：

| 库 | 归属包 | 声明 | 实际可见范围 |
|---|---|---|---|
| `common` | `core-knowledge`（`platform: true`） | `knowledge_bases: [common]`，无角色/部门限制 | 全员（公司通用制度） |
| `hr` | `kb-demo` | `knowledge_bases: [hr]` + `allowed_departments: [hr]` | 仅 `hr` 部门；未分配部门不可用 |
| `finance` | `kb-finance-demo` | `knowledge_bases: [finance]` + `allowed_departments: [finance]` | 仅 `finance` 部门；未分配部门不可用 |

即：**「全员可见」只适用于通用库，领域库已是部门级隔离**，且
`docs/specs/2.3-kb-permissions.md` 的 AC1–AC12 已把「提示层过滤 / 执行层拦截 /
定位端点 404 / 未分配部门 fail-closed / 调岗即时生效」全部固化为用例
（`tests/test_kb_permissions.py`、`tests/test_kb_citation.py`）。

### 裁决

**现有口径满足企业数据分级要求，不立项改造检索链路。** 定级规则如下，
新增知识库按此表配置，不需要改代码：

| 数据级别 | 典型内容 | 配置方式 | 校验点 |
|---|---|---|---|
| L1 公开/通用 | 员工手册、考勤制度、报销通则 | `knowledge_bases: [<库>]`，不写 `allowed_departments` | 全员可用；`common` 即此级 |
| L2 部门内部 | 部门 SOP、岗位细则、部门台账 | `allowed_departments: [<部门>]` | 未分配部门不可用；跨部门 404 |
| L3 敏感/受限 | 薪酬、财务明细、审计底稿 | `allowed_departments: [<部门>]` **且** `allowed_roles: [approver, admin]` | 部门与角色 AND；普通 user 不可见 |
| L4 单库多部门共享 | 跨部门项目库 | `allowed_departments: [a, b]`（白名单多值） | 任一命中即放行；非白名单部门 404 |

配套规约（写进 `docs/PACK_GUIDE.md` 与部署检查）：

1. **一库一包**是默认形态；需要跨领域共享时用「一库多包」，各包自治授权，
   任一包放行即可见（`docs/specs/2.4-kb-multi-pack.md`）。
2. **不要用「全员可见 + 提示词叮嘱」代替权限**：提示层只是防误触，
   执行层 guard 才是边界。
3. **部门名必须与账号 `department` 归一化后一致**（`strip` + `casefold`）；
   拼错等于永久不可用，属于 fail-closed 的预期行为，不是 bug。
4. 认证关闭（开放模式）时 `role=None` 直接放行，**分级只在
   `AUTH_ENABLED=true` 下生效**——生产必须开认证，否则分级是纸面的。

### 残余缺口（已知、接受，不阻塞上线）

| 缺口 | 影响 | 处置 |
|---|---|---|
| 无文档级细粒度（同一库内不能按文档再分级） | 一个库里不能混放 L1 与 L3 文档 | 用「拆库」解决：敏感文档单独建库并配 L3 规则 |
| 无专门的「谁检索了什么」审计事件 | 检索行为只在工具调用审计里间接可见 | 需要时按会话/用户回溯；若合规要求强审计，单独立项 |
| 无管理界面配置权限（v0.79 / PLAN P14 已关闭：控制台「知识库」页签 + `PUT /api/admin/packs/{name}/scope`） | 原先是改 `pack.yaml` 并重载 | FDE 按 `docs/KB_GUIDE.md` 操作，改后下一轮对话生效 |

### 再评估条件

- 出现「同一库内文档分级不同」的真实需求；
- 合规要求提供知识库检索的独立审计流水；
- 部门维度不够用（需要按项目组/岗位而非部门授权）。

---

## C3 观测数据合规（Langfuse）

### 背景

P11 的 11.6 报告提出：「明确观测策略：生产是否默认启用 Langfuse（涉及数据
出域评估——观测数据含对话内容）」。这条是合规裁决，不是功能缺陷。

### 现状（代码与部署事实）

- `server/telemetry.py`：默认关闭（`LANGFUSE_ENABLED` 未设或 false 时不初始化
  客户端）；开启后若 Langfuse 不可达/认证失败，进入 60s 冷却后重试，
  **绝不影响聊天主链路**；`timeout=3`。
- 埋点内容：`server/agent/streaming.py:173` 把 LangChain `CallbackHandler`
  挂到模型调用上，**prompt 全文、模型回答全文、每次工具调用的输入输出**
  都会进 trace；`server/mock.py` 另有手动 span。**没有任何脱敏/裁剪层。**
- 部署栈：`docker/docker-compose.langfuse.yml` 起 6 个容器（web / worker /
  postgres / clickhouse / redis / minio），数据全部落在本机卷；
  `TELEMETRY_ENABLED: "false"` 表示 Langfuse 自身不回传上游。
- 默认凭据是占位值：`NEXTAUTH_SECRET` / `SALT` / `ENCRYPTION_KEY` 均为
  `CHANGEME-*`，`LANGFUSE_INIT_*` 只在空库首次启动时生效。
- **没有保留期配置**：ClickHouse 与 MinIO 均无 TTL/生命周期规则，trace 会
  一直增长，只能人工清理。

### 出域判定

「出域」取决于 Langfuse 部署位置与模型位置，两者要分开看：

| 部署形态 | 对话内容去哪 | 判定 |
|---|---|---|
| 内网 Langfuse + 内网模型（vLLM） | 全程不出内网 | 可用，按内部系统管理 |
| 内网 Langfuse + 云端模型 API | 对话内容出网到模型厂商（与是否开 Langfuse 无关）；Langfuse 侧不出网 | 可用；出域风险来自模型选型，需单独评估厂商协议 |
| 云端/第三方 Langfuse + 任意模型 | 对话内容 + 工具入参出参出网到观测厂商 | **禁止**用于生产 |

关键结论：**开不开 Langfuse 不改变「对话内容是否发给模型厂商」**，
它改变的是「对话内容是否被额外持久化一份、存在哪里、留多久」。

### 裁决

1. **默认关闭**：`LANGFUSE_ENABLED=false` 保持为仓库默认，生产部署不默认开启。
2. **仅允许内网私有化栈**：只允许 `docker/docker-compose.langfuse.yml` 部署在
   内网，`LANGFUSE_HOST` 必须是内网地址；禁止把 `LANGFUSE_HOST` 指向公网
   或第三方 SaaS。
3. **开启前必须完成的四件事**（缺一不可）：
   - 替换三个 `CHANGEME-*`（`NEXTAUTH_SECRET`、`SALT`、`ENCRYPTION_KEY`，
     后者为 `openssl rand -hex 32` 的 64 位十六进制）；
   - 修改预置管理员口令（`LANGFUSE_INIT_USER_*`），且 `INIT_*` 只在空库
     首次启动生效，改配置不会改已有账号；
   - Langfuse Web 仅内网可达，不发布到公网；访问走内网 SSO/ACL；
   - 明确保留期并配置清理（见下条），写入运维记录。
4. **保留期与清理**：栈本身不提供 TTL，按「**30 天**」为默认保留期，
   由运维定期清理 ClickHouse trace 表与 MinIO 事件桶；需要长期留存的
   调用链先导出再清理。合规要求更短/更长时按企业口径覆盖，但必须成文。
5. **敏感场景关闭观测**：处理 L3 级数据（薪酬、财务明细、审计底稿）的
   会话，建议在该部署实例上关闭 Langfuse，或先用脱敏输入再提问。

### 配套：用量与审计数据的保留口径

同一份 11.6 报告还要求「用量数据保留与归档策略成文」，一并在此定稿：

| 数据 | 存储 | 现有机制 | 裁决口径 |
|---|---|---|---|
| 审计 `audit_log` | STATE_DB | 上限 10 万条，超限裁最旧 10%（`server/audit.py:20-21`） | 保留 10 万条热数据；每月导出 CSV 归档，归档件按企业审计要求保存（建议 ≥1 年） |
| 用量 `usage_records` / `run_records` | USAGE_DB | **无自动清理** | 热数据保留 **24 个月**；按年导出 CSV 归档后由 DBA 手工清理（`DELETE ... WHERE date < ...`），清理前必须完成备份 |
| 应用日志 `logs/pap-*.log` | 本地文件 | `LOG_RETENTION_DAYS` 默认 7 天 | 保持 7 天；排障期可临时调大，事后恢复 |
| PG 备份 | 备份目录 | `BACKUP_RETENTION_DAYS` 默认 14 天、至少 3 份已校验 | 保持默认；异机/NAS 副本另计 |
| Langfuse trace | ClickHouse/MinIO | 无 | 30 天，人工清理 |

注意：`usage_records` 的金额列是**落账时固化**的，历史行不会因调价而变；
归档导出必须带 `prompt_cost` / `completion_cost`，否则无法复核历史账单。

### 再评估条件

- 引入第三方 SaaS 观测（当前禁止）；
- 合规要求「对话内容可追溯 N 年」；
- 需要按用户/会话做观测数据的删除请求（当前无按会话删除 trace 的能力）。

---

## 关闭状态

| 条目 | 状态 | 证据 |
|---|---|---|
| C1 pro 终验 | ✅ 关闭 | 本节实测表 + `data/eval/*-20261217-*.{md,json}` |
| C2 知识库分级 | ✅ 关闭（口径确认，不改造） | `server/kb_access.py`、`packs/*/pack.yaml`、`docs/specs/2.3-kb-permissions.md` |
| C3 观测合规 | ✅ 关闭（默认关闭 + 内网规约 + 保留期） | `server/telemetry.py`、`docker/docker-compose.langfuse.yml` |

关闭后，P11 汇总中只剩 **B 类真实环境验收证据**（PG 两节点故障演练、
滚动升级/回滚、备份恢复演练、全量离线回归 + 沙箱出网封锁重放）。
