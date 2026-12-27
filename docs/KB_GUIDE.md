# 知识库运维手册

适用版本：v0.94（PLAN P14 / P15 / P16 / P18.1 / P18.2 / P18.3 / P18.4 / P19.1 / P19.2 / P19.3 / P19.4 / P19.5 / P19.6）。面向平台管理员与 FDE：如何建库、入库文档、
重建索引、配置领域包授权、诊断检索质量、批量导入、核对使用侧可见性、排障与日常维护。

## 1. 它是什么

PAP 的知识库是「文档 → 索引 → 领域包内检索工具 → 带出处作答」的链路：

| 环节 | 实现 | 落盘位置 |
|---|---|---|
| 文档入库 | `tools/build_kb.py`（解析 md/txt/docx/pdf/xlsx/pptx/html；PDF 空页离线 OCR，xlsx 保留表头/行号/合并单元格） | `kb/<库名>/` 下的原始文档 |
| 索引 | BM25（SQLite `chunks`/`df`/`meta` 表；PG 为 `kb_chunks`/`kb_postings`/`kb_df`/`kb_meta`）+ 可选向量（`EMBED_BACKEND`） | 默认 `kb/<库名>/kb.db`；`KB_INDEX_BACKEND` 可切 PG |
| 检索 | 每个领域包自带一个检索工具（`packs/*/tools/search_*_knowledge.py`），BM25 + 向量 RRF 融合 | 工具输出 `<kb-citations>` JSON，前端渲染出处卡片 |
| 授权 | 领域包 `pack.yaml` 的 `knowledge_bases` + `allowed_roles` + `allowed_departments` | 提示层、工具执行层、`/api/kb/source` 三处同口径 |
| 原文定位 | `GET /api/kb/source` | 点击出处卡片跳转原文片段/渲染页 |

三条硬约束（改动前必须知道）：

- **知识库本身不存授权**。谁能检索哪个库，只由「启用的领域包」声明决定；
  未声明或全拒时返回 404「知识库不存在」（不区分不存在与无权）。
- **一库一包优先**。多包共享同一库时，各包检索工具名必须不同，否则整包
  `status=error`（fail-closed）。
- **授权字段在 `pack.yaml` 内**。改授权会让包签名失效；强制签名模式下
  必须重签（控制台改授权会自动重签，手改文件则要 `tools/sign_pack.py`）。

## 2. 控制台「知识库」页签（全角色可见，按角色分视图）

位于页签第 6 位。v0.81 起对**所有角色**可见，但视图分两种：

- 管理员：五张卡片——库列表、文档管理、领域包授权、检索预览（v0.80）、
  批量导入（v0.80），全部可写。
- 普通用户 / 审批人：只有一张只读卡「我可检索的知识库」，列当前身份按
  角色 + 部门判定后可用的库（库名 / 说明 / 文档数 / 索引状态 / 来源包）。
  判定走 `/api/kb/mine`，与 `/api/kb/source`、包内检索工具同一条
  `kb_access.kb_allowed` 链路，所以「页面上看得到」与「对话里检索得到」
  永远一致。

页头会提示非管理员「本页对你是只读视图」。管理卡在 HTML 上标
`data-kb-admin="1"`，由前端按角色隐藏（后端仍有 403 兜底）。

### 2.1 工具栏

| 控件 | 作用 |
|---|---|
| 刷新 | 重新盘点 `KB_HOME` 下全部库目录与领域包声明 |
| 新库名输入框 | 小写字母/数字/`-`/`_`，≤64 字符，必须以字母或数字开头 |
| ＋ 新建知识库 | 在 `KB_HOME` 下建空目录（不立即建索引） |

### 2.2 知识库列表

列：库名 / 文档 / 索引 / 向量 / 索引时间 / 声明包 · 授权 / 状态 / 操作。

状态含义：

| 状态 | 含义 | 处理 |
|---|---|---|
| `ok` 正常 | 有 `kb.db` 且不落后于文档 | 无需处理 |
| `unindexed` 未建索引 | 目录有文档但没有 `kb.db` | 点「重建」 |
| `stale` 索引过期 | 有文档的修改时间晚于 `kb.db` | 点「重建」 |
| `empty` 空库 | 目录里没有可入库文档 | 上传文档 |

「声明包 · 授权」列汇总声明该库的启用包及其角色/部门限制；
若一个库没有任何启用包声明，状态列会标注「孤立库」——它仍可建索引，
但任何人都检索不到，需要给某个领域包加上 `knowledge_bases`。

行内操作：

- **文档**：选中该库，下方「文档管理」卡片列出该库原始文档（名称/大小/分块数/修改时间/操作）。
- **重建**：同步调用 `tools/build_kb.build()` 重建索引，完成后刷新列表。
- **授权**（仅领域包行，在下方「领域包授权」表）：打开授权弹窗。

### 2.3 文档管理

- 选择本机文件 →「上传到所选库」：原始字节写入 `kb/<库名>/<文件名>`，
  然后**自动重建该库索引**。单文件上限 50MB（`kb_parsers.MAX_FILE_MB`），
  允许扩展名 `.md / .txt / .docx / .pdf / .xlsx / .pptx / .html / .htm`。
- 文档名会剥掉路径、拒绝 `..`、点开头、Windows 非法字符与保留名，
  以及 `kb.db`/`kb.db.bak`/`kb.db.tmp`/`kb.lock`。
- 「重建所选库索引」：不换文档，只重建。
- 行内「预览」：新标签页打开 `GET /api/kb/source?kind=full`，按扩展名渲染
  全文（md/txt 逐行、pdf 原生查看器、docx 走 Mammoth 消毒页），用来核对
  「库里存的到底是哪一版」（v0.81）。默认 `a=b=0` 只显示第 1–5 行，
  `kind=full` 会把范围放宽到全文。
- 行内「下载」：`GET /api/kb/source?kind=raw` 拉原始字节（`Content-Disposition`
  带原文件名，非 ASCII 名按 RFC 5987 编码）。用于把库里的原件交给外部系统
  或做离线比对；下载不记审计（只读端点，与出处卡片同权限）。
- 行内「分块」：打开 `kbChunkMask` 弹窗，按 rowid 顺序列出该文档在索引里的
  每个分块（序号 / 章节 / 字数 / 锚点 / 是否带向量 / 全文），最多 100 块，
  用来核对切分边界是否把一条制度切成两半（v0.80）。
- 行内「删除」：二次确认后删除原文件并自动重建；**不可恢复**。
  删除最后一个文档后，增量重建会写入有效的空索引（`docs=0/chunks=0`、
  `skipped=False`、`rewritten=True`、`has_vec=0/dim=0`），检索立即返回空；
  空目录首次构建仍返回 `skipped=True`。
- 重建（上传/覆盖/删除/导入自动触发及显式「重建」）使用 `kb.lock`
  跨进程非阻塞互斥，覆盖扫描、指纹比对、写 tmp、校验与原子替换全过程；
  只读查询不持锁。共享存储（NFS/SMB）不支持字节锁时 fail-closed 报错
  「知识库锁不可用（文件系统可能不支持文件锁）」，见
  `docs/FDE_TROUBLESHOOTING.md` §2.5。

### 2.5 检索预览（v0.80，诊断用）

在选中的库上输入问题 →「检索」，复现**包内检索工具**的打分过程，只读不写盘：

| 列 | 含义 |
|---|---|
| `#` | RRF 融合后的最终排名 |
| RRF | 融合分 = Σ 1/(60 + 该通道名次)，两通道都命中时约为 2/61 |
| BM25 | BM25 通道名次与原始分（k1=1.5 / b=0.75，中文 bigram 分词） |
| 向量 | 向量通道名次与点积相似度；未启用或失败时显示「—」 |
| 文档 · 章节 | 命中的文档名、章节标题与出处锚点（行/段/页/表） |
| 片段 | 前 400 字正文 |

工具栏右侧显示 `mode · 分词 N 项 · 耗时`：

- `hybrid` 双通道融合（向量可用且有点积结果）；
- `bm25` 只有 BM25 命中——向量通道未启用，或向量化失败（下方会给出原因）；
- `vector` 只有向量命中（少见，通常是查询词与文档用词完全不同义）；
- `empty` 两通道都无命中。

用途：业务说「答得不对」时，先用它确认是**检索没召回**（换个说法仍无命中 →
文档缺失或索引过期）还是**召回了但模型没用好**（命中片段就在前三条 →
调提示词而不是加文档）。

#### 按包视角模拟授权（v0.81）

检索预览工具栏多了「模拟身份角色」下拉（不模拟 / user / approver / admin）
与「模拟部门」输入框。选了角色后再检索，结果下方会出现**授权判定表**：

| 列 | 含义 |
|---|---|
| 声明包 | 声明了该库的启用领域包 |
| 允许角色 / 允许部门 | 该包 `pack.yaml` 的两个授权维度（空 = 该维度不限） |
| 角色判定 | 通过 / 拒绝（拒绝时给出包级提示原文） |
| 部门判定 | 通过 / 拒绝（无部门配置时不判定） |
| 结果 | 该包是否放行；多包之间是 OR，任一放行即可见 |

它回答的是「**这个身份能不能检索这个库**」，与上面的检索结果正交：检索结果
始终按索引算，模拟身份只影响 `access` 段。典型用法是复现工单——用户说
「搜不到年假制度」，选 `user` + 他的部门，如果授权表显示拒绝，问题在授权
而不是索引。

等价 API：`GET /api/admin/kb/{name}/search?q=...&as_role=user&as_department=hr`。
只给 `as_department` 不给 `as_role` 会返回 400「模拟身份需同时指定角色」。

#### 使用侧可见性（v0.81）

`GET /api/kb/mine` 是**非管理员**的只读清单端点（认证模式下需登录，开放模式
返回全部库）。返回字段：`name / description / doc_count / chunks / has_vec /
indexed / stale / packs`，不含文档清单与授权细节。管理员在检索预览里用
模拟身份核对，普通用户在自己的控制台页签看同一份结论。

### 2.6 ZIP 批量导入（v0.80）

选 zip → 勾选是否覆盖同名 →「导入到所选库」。导入完成后**自动重建一次索引**
（不是每份文档重建一次），结果区列出导入/跳过/同名未覆盖三类的逐条原因。

v0.80 新增的三个只读/批量端点（控制台按钮的等价入口）：

| 端点 | 方法 | 作用 |
|---|---|---|
| `/api/admin/kb/{name}/search?q=&top_k=` | GET | 检索预览，返回双通道明细 |
| `/api/admin/kb/{name}/chunks?doc=&offset=&limit=` | GET | 单文档分块明细（limit ≤200） |
| `/api/admin/kb/{name}/import?overwrite=0` | POST | ZIP 批量导入（raw body） |

包内约定与安全边界：

| 约束 | 值 | 说明 |
|---|---|---|
| 目录层级 | 最多一层 | `制度/考勤.md` 可以；`a/b/c.md` 整包拒绝 |
| 条目数 | ≤ 500（`MAX_IMPORT_ENTRIES`） | 超出整包拒绝，不部分导入 |
| 解压总量 | ≤ 200MB（`MAX_IMPORT_BYTES`） | 按 zip 声明的 `file_size` 累计 + 单条实读双重校验 |
| 路径穿越 | 拒绝 | 含 `..` 的条目直接报错，不做静默跳过 |
| 符号链接 | 拒绝 | 按 `external_attr` 高位判断，防止指向库外文件 |
| 文件类型 | 仅 `DOC_EXTS` | 其余记入「跳过：不支持的文件类型」 |
| 系统文件 | 跳过 | `.DS_Store` / `Thumbs.db` / `desktop.ini` / `__MACOSX/*` |
| 包内重名 | 保留第一个 | 其余记入「跳过：包内重名」 |
| 与库内重名 | 冲突 | 未勾选覆盖时全部记入冲突；全部冲突则整包报错 |

同名判断按**压平后的文件名**（`制度/考勤.md` 与 `考勤.md` 视为同一个目标），
所以一个 zip 里不要放两个同名不同目录的文档。

### 2.4 领域包授权

列：包名 / 状态 / 知识库 / 可用角色 / 可用部门 / 操作。

点「授权」打开 `kbScopeMask` 弹窗，三个字段：

| 字段 | 语义 | 留空 |
|---|---|---|
| 知识库 | `knowledge_bases`，逗号分隔，必须是已存在的库名 | 删字段（该包不声明任何库） |
| 可用角色 | `allowed_roles`，勾选 user / approver / admin | 删字段（不限制角色） |
| 可用部门 | `allowed_departments`，逗号分隔，≤64 字/项 | 删字段（不限制部门） |

规则：

- 角色与部门**同时配置时为 AND**；部门比较做 strip + casefold，
  `admin` 在部门维度直接放行（仍受角色维度约束）。
- 平台包（`platform: true`）授权只读，接口返回 400。
- 保存走文本级改写：只替换这三个顶层键，**保留 `pack.yaml` 里的注释与其余行**。
- 保存后自检：重新扫描包列表，若目标包 `status != ok`（例如多包共享库
  且工具重名）则**回滚原文**并返回「授权未生效：…」。
- 强制签名模式（配置了 `PACK_SIGNING_KEY`）下自动重签，成功文案带
  「（已自动重签）」；随后触发 `maybe_reload_custom_tools()` 热重载，免重启。
- 每次修改记审计动作「修改包授权」。

### 2.7 共享知识库协作流（v0.86）

面向组织全员协同的「建库 → 邀请/申请 → 审批 → 成员管理」闭环，入口在对话流
（9 个内置工具），审批复用平台既有审批中心（`GET /api/approvals`、
`POST /api/approve`）。开放模式或匿名身份下这 9 个工具一律拒绝。

| 工具 | 谁能用 | 作用 |
|---|---|---|
| `kb_list_libraries` | 任意登录用户 | 列出当前身份可见的知识库（名称、文档数、说明） |
| `kb_create_library(name)` | 任意登录用户 | 新建空库并把当前用户登记为 `owner` |
| `kb_apply_join(name, role=viewer)` | 非成员登录用户 | 申请加入（`role` 仅 `viewer`/`editor`），生成待 owner 审批的 `kb_join_request` |
| `kb_invite_member(name, username, role=viewer)` | 该库 active `owner` | 邀请已存在且未停用用户，生成待被邀请人确认的 `kb_invite` |
| `kb_list_members(name)` | active `owner`、全局 `admin`/`approver` | 列出 active 成员（`username — role`） |
| `kb_remove_member(name, username)` | 该库 active `owner`、全局 `admin`（不能移除 `owner`） | 置成员 `removed` 并关闭其未决审批 |
| `kb_transfer_owner(name, username)` | 该库 active `owner` | 向现有成员发起转让，生成待受让人确认的 `kb_owner_transfer` |
| `kb_list_my_approvals()` | 任意登录用户 | 列出本人发起的待办 + 待本人决议的共享库审批（admin/approver 另含全局非本人 `kb_join_request`） |
| `kb_decide_request(approval_id, approve)` | 对应决议人 | 通过/驳回（也可在审批中心 `/api/approvals` 操作） |

**库内角色（只在 `kb_members.role` 内，不改全局角色）**

| 角色 | 权限 |
|---|---|
| `owner` | 全权：维护文档（上传/删除/导入/重建）、邀请、移除成员、发起转让；负责人不可被移除，需先转让 |
| `editor` | 可维护文档（上传/删除/导入/重建），不能管理成员 |
| `viewer` | 只读（经包检索/原文预览/下载） |

**决议人规则（Q2）**

- `kb_join_request`：该库 active `owner` ∪ 全局 `admin`/`approver`（且不能是申请人本人）。
  库 owner 即使全局角色是 `user` 也能审批自己库的加入申请（用户特别确认）。
- `kb_invite`：只能由被邀请人本人决定。
- `kb_owner_transfer`：只能由受让人本人决定。
- 所有 `kb_*` 审批禁止自批与空用户名；`kb_*` 决议**不经过审批 worker 恢复队列**
  （`resume_state='direct'`），批准与成员写入在同一事务内完成。

**授权四态（`kb_allowed(kb, role, department, packs_list, username)`）**

| 成员表状态 | 结果 |
|---|---|
| `active` | 放行（即使该库未被任何启用包声明，也能读原文/在 `/api/kb/mine` 看到） |
| `removed` | 否决（优先于包 RBAC，被移除后即使包 RBAC 放行也不能读） |
| 无成员行 | 回退既有包 RBAC（与原行为一致） |
| 查询异常 | fail-closed（拒绝） |

`/api/kb/source`、`/api/kb/mine`（`visible_libraries`）与维护端点守卫同口径。
未声明库对非成员仍不可见、不可读（404 同文案「知识库不存在」）。

**统一召回口径（v0.90 / PLAN 19.2：`kb_recall_allowed`）**

对话包工具与检索预览在 `kb_allowed` 之外补上成员状态强制校验，堵住
「包内检索工具绕过 `kb_members`」的旁路：

| 入口 | 判定 | 规则 |
|---|---|---|
| 对话包工具（`custom_tools._guard_pack_tool`） | 先包级 `pack_scope_denied`，再逐库 `kb_access.kb_recall_allowed`（ALL 语义） | 库在 `kb_members` 有任意行（含 removed）即视为启用成员管理：`active` 放行；`removed`、无成员行的非成员（含 admin）、无身份、查询异常一律拒绝，返回固定文案「无权访问该知识库，请联系管理员或知识库所有者。」；无任何成员行则回退 `kb_allowed`（声明包 RBAC / 开放模式，兼容既有行为）。守卫每次调用实时解析身份，无按身份缓存 |
| 检索预览（`GET /api/admin/kb/{name}/search`） | 管理端点守卫（仅 admin）→ `search_preview` 对 managed 库用 `kb_allowed` | `active` 放行；`removed` 即使 admin 也拒绝（404「知识库不存在或无权访问」）；普通非成员用户被管理端点守卫 403 拒绝；非成员 admin 对已被包声明的库保留 18.2 全局预览视图（与 `/api/kb/source` 同口径），对未声明库拒绝；库无成员行时保持既有行为 |
| `/api/kb/source`、`/api/kb/mine`、维护端点 | `kb_allowed` + `_kb_maintain_guard` | 同 18.2，不变 |

拒绝文案不包含库名、文档名或路径；包工具源码仍保持自包含（不 import server），
成员状态在主进程守卫层判定（沙箱 / local 同口径）。领域包若声明了
`knowledge_bases` 但自身未配置 `allowed_roles`/`allowed_departments`，也一律被守卫包装。

**维护端点权限变化（Q5）**

`POST /api/admin/kb/{name}/rebuild`、`POST /api/admin/kb/{name}/docs`、
`DELETE /api/admin/kb/{name}/docs/{doc}`、`POST /api/admin/kb/{name}/import`
四个端点由仅管理员改为 `_kb_maintain_guard`：全局 `admin` 或该库 active
`owner`/`editor` 放行；其余（普通用户、非成员、`viewer`、库不存在）一律 403
「需要管理员或知识库维护权限」。其余 `/api/admin/kb` 端点仍仅管理员。

**审批生命周期**

- 过期：`created` 早于 `now - APPROVAL_TTL`（默认 7 天）的 pending `kb_*` 在决议
  入口懒过期（`status='rejected'`、`decided_by='system'`、`reason='expired'`），
  `/api/approve` 返回 409；`kb_*` 同样受既有 `cleanup_stale` 清扫。
- 状态失配：被邀请人/受让人/申请人已是 active 成员、邀请目标已 active、转让发起
  人已非 active owner、目标用户不存在等，决议时置 `rejected`/`system`/
  `not_applicable`，`/api/approve` 返回 409；转让中任一步 CAS 未命中整事务回滚。
- 列表：`GET /api/approvals` 合并「本人发起」（原样）与「待我决议」（仅未过期
  pending `kb_*`），按 `aid` 去重、`created` 倒序，`limit` 夹取
  `min(limit if limit > 0 else 50, 200)`，返回 12 列与既有同构。
- 无主动消息通知：待办靠 `/api/approvals`、`kb_list_my_approvals` 或对话查询获知；
  过期可重新发起。

**数据表与运维**

- `kb_members` 位于 STATE_DB（SQLite；PG 部署经 `PG_TABLES`/`PG_DDL` 同步，共 23
  张表），迁移工具 `tools/migrate_db.py` 已登记（`STATE_TABLES` 21 张、`OPTIONAL_TABLES`，
  旧 SQLite 源缺表不阻断迁移）。
- 存量库（升级前已存在或被包声明）没有 `kb_members` 行与 owner：仍可按包 RBAC
  访问、可被申请/审批与由 admin 维护，但不能邀请/转让/移除。运维可在 STATE_DB
  认领 owner：
  `INSERT INTO kb_members (kb, username, role, status, invited_by, created, updated) VALUES ('<kb>', '<admin>', 'owner', 'active', '<admin>', <now>, <now>);`
- 已知边界：新共享库未在启用包声明时，成员可读原文（`/api/kb/source`、`/api/kb/mine`）但
  不能被任何包内检索工具检索（包工具只对其 `knowledge_bases` 声明库判定，v0.90 起这些
  声明库的召回统一受 `kb_recall_allowed` 约束，已不再是旁路）；无「修改成员角色」工具
  （移除后重新邀请）；无文档级权限；无主动通知。

## 3. 命令行与脚本化

### 3.1 建索引

```powershell
# 单库
.venv\Scripts\python.exe tools\build_kb.py kb\hr
# 全部库（按目录逐个跑）
Get-ChildItem kb -Directory | ForEach-Object { .venv\Scripts\python.exe tools\build_kb.py $_.FullName }
```

`build()` 同时把统计以 dict 返回（`docs/chunks/terms/dim/has_vec/failed/skipped/db`），
并把 `n_docs`、`built_at` 写入 `kb.db` 的 `meta` 表——控制台的「文档」「索引时间」
列读的就是这两个键。

输出样例：

```
已建索引：...\kb\hr\kb.db（2 份文档入库 → 12 块，431 个词项（未启用向量，仅 BM25））
```

解析失败的文档逐条 WARNING，不阻断其余文档入库；向量引擎不可用时降级为
纯 BM25（`has_vec=false`），控制台「向量」列显示「否」。

### 3.2 重建索引的 API

```powershell
$h = @{ Authorization = "Bearer $key" }
# 盘点
Invoke-RestMethod http://127.0.0.1:7100/api/admin/kb -Headers $h
# 建库
Invoke-RestMethod -Method Post http://127.0.0.1:7100/api/admin/kb -Headers $h -ContentType 'application/json' -Body '{"name":"hr"}'
# 上传文档（raw body，文件名走查询参数）
Invoke-RestMethod -Method Post "http://127.0.0.1:7100/api/admin/kb/hr/docs?doc=%E8%80%83%E5%8B%A4.md" -Headers $h -InFile .\考勤管理制度.md -ContentType 'application/octet-stream'
# 重建
Invoke-RestMethod -Method Post http://127.0.0.1:7100/api/admin/kb/hr/rebuild -Headers $h
# 删除文档
Invoke-RestMethod -Method Delete "http://127.0.0.1:7100/api/admin/kb/hr/docs/%E8%80%83%E5%8B%A4.md" -Headers $h
# 检索预览（诊断用，只读）
Invoke-RestMethod "http://127.0.0.1:7100/api/admin/kb/hr/search?q=%E5%B9%B4%E5%81%87%E5%A4%9A%E5%B0%91%E5%A4%A9&top_k=5" -Headers $h
# 检索预览 + 按包视角模拟授权（v0.81）
Invoke-RestMethod "http://127.0.0.1:7100/api/admin/kb/hr/search?q=%E5%B9%B4%E5%81%87&as_role=user&as_department=hr" -Headers $h
# 分块明细（默认前 50 块，limit 上限 200）
Invoke-RestMethod "http://127.0.0.1:7100/api/admin/kb/hr/chunks?doc=%E8%80%83%E5%8B%A4.md&offset=0&limit=50" -Headers $h
# 批量导入 zip（overwrite=1 覆盖同名）
Invoke-RestMethod -Method Post "http://127.0.0.1:7100/api/admin/kb/hr/import?overwrite=0" -Headers $h -InFile .\制度包.zip -ContentType 'application/zip'
# 改授权
Invoke-RestMethod -Method Put http://127.0.0.1:7100/api/admin/packs/kb-demo/scope -Headers $h -ContentType 'application/json' -Body '{"knowledge_bases":["hr"],"allowed_roles":["user","approver"],"allowed_departments":["hr"]}'
# 使用侧可见性（任何登录角色都能调，v0.81）
Invoke-RestMethod http://127.0.0.1:7100/api/kb/mine -Headers $h
# 全文预览 / 原文件下载（v0.81；kind=full 全文渲染，kind=raw 原始字节）
Invoke-RestMethod "http://127.0.0.1:7100/api/kb/source?kb=hr&doc=%E8%80%83%E5%8B%A4%E5%88%B6%E5%BA%A6.md&kind=full" -Headers $h
Invoke-WebRequest "http://127.0.0.1:7100/api/kb/source?kb=hr&doc=%E8%80%83%E5%8B%A4%E5%88%B6%E5%BA%A6.md&kind=raw" -Headers $h -OutFile .\考勤管理制度.md
```

错误语义：

| 端点 | 状态码 | 含义 |
|---|---|---|
| 全部 | 400 | 开放模式无用户体系 / 名称非法 / 授权值非法 / 平台包拒绝 |
| 全部 | 401 / 403 | 未登录 / 非管理员 |
| `POST /kb/{name}/rebuild` | 404 | 库不存在 |
| `POST /kb/{name}/rebuild` | 409 | 该库正在重建（同库并发锁） |
| `POST /kb/{name}/docs` | 413 | 超过 50MB |
| `DELETE /kb/{name}/docs/{doc}` | 404 | 库或文档不存在 |
| `GET /api/admin/kb/{name}/search` | 404 | 库不存在 |
| `GET /api/admin/kb/{name}/search` | 400 | 查询为空/超 500 字/无法分词 |
| `GET /api/admin/kb/{name}/chunks` | 404 | 库不存在 |
| `GET /api/admin/kb/{name}/chunks` | 400 | 缺少文档名 / 该文档在索引中没有分块（尚未重建） |
| `POST /api/admin/kb/{name}/import` | 413 | zip 超过 200MB |
| `POST /api/admin/kb/{name}/import` | 400 | 非法 zip / 路径穿越 / 符号链接 / 层级过深 / 条目或体积超限 / 全部同名 |
| `PUT /packs/{name}/scope` | 404 | 包不存在 |
| `PUT /packs/{name}/scope` | 500 | 改写后包状态异常且回滚失败（极少见） |
| `GET /api/kb/mine` | 401 | 认证模式未登录（开放模式恒 200） |
| `GET /api/kb/source`（`kind=full` / `kind=raw`） | 401 / 404 | 未登录 / 库未声明或无权限（与普通定位同口径） |
| `GET /api/kb/source`（`kind=raw`） | 404 | 文档名含路径或 `..`（防穿越，不因 kind 放宽） |
| 维护端点 `docs` / `import` / `rebuild`（v0.86） | 403 | 非管理员且非该库 active owner/editor（文案「需要管理员或知识库维护权限」） |
| `GET /api/kb/source` / `GET /api/kb/mine`（v0.86） | 404 / 200 | 已移除成员被成员表否决（包 RBAC 不再放行）；active 成员可读未声明库 |
| `POST /api/approve`（v0.86，`kb_*`） | 409 | 审批已过期或状态失配（`not_applicable`），审批已置 `rejected` |
| `GET /api/approvals`（v0.86） | 200 | 合并本人发起与待我决议的非过期 pending `kb_*`（去重、倒序、limit ≤200） |

### 3.3 检索质量评测（v0.89，PLAN 19.1）

离线可复现的检索质量评测：`tools/eval_kb_retrieval.py`。评测语料 `tools/kb_eval/corpus/*.md`
（14 篇合成制度文档）与金标集 `tools/kb_eval/gold_set.json`（102 条，覆盖原文命中 verbatim /
同义改写 paraphrase / 跨部门术语 cross_term / 干扰文档 distractor / 无答案 unanswerable）。

```powershell
# 默认离线（fake 嵌入、rerank off、sqlite），秒级出结果
.venv\Scripts\python.exe tools\eval_kb_retrieval.py
# 全矩阵：SQLite + PG × rerank off/stub/real；PG 需可达的 pgvector 实例（PG_URL 或 KB_INDEX_*）
$env:PG_URL = "postgresql://<user>:<password>@127.0.0.1:5432/agent_poc"
.venv\Scripts\python.exe tools\eval_kb_retrieval.py --embed fake --rerank off,stub,real `
  --backends sqlite,postgres `
  --out docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json `
  --markdown docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.md
# 不劣化门禁：与历史基线对比，任一指标下降超容差时退出码 2
.venv\Scripts\python.exe tools\eval_kb_retrieval.py --baseline <baseline.json> --tolerance 0.01
```

- 指标：Recall@10、MRR、nDCG@10、端到端 Citation@3（Top-3 命中期望的文档/小节），
  无答案题额外记 Refusal@3（Top-3 融合结果为空记 1）；按类别分组输出。
- 评测全程在临时目录建库并临时改写 `config.KB_HOME`，不改动仓库 `kb/`；PG 使用独立 schema
  并在结束后 `DROP SCHEMA ... CASCADE`。
- 嵌入模式：`--embed fake`（默认，sha256 播种的确定性伪向量，离线确定性回归）或 `--embed real`
  （真实 embedding 模型，需模型可用）；精排模式：`off` / `stub`（词面交叉打分桩）/ `real`（真实服务）。
  不可用组合记为 `skipped` 并在报告写明原因，不影响其余组合产出。
- 当前基线（v0.89，fake 嵌入）：SQLite 与 PG 指标逐项一致；`rerank=stub` 相对 `off` 显著提升
  MRR/nDCG/Citation@3；`rerank=real` 与 `Refusal@3` 缺口见
  `docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.md`。
- 约定：后续检索类改动须附 `--baseline` 对比结果，指标不得劣化超容差。

### 3.4 PG 检索性能路径与容量口径（v0.91，PLAN 19.3）

- **BM25 走库内打分**：`write_index` 写入 `kb_postings(kb, term, chunk_id, w)` 物化倒排
  （`w` 为预计算的饱和 TF 分量，主键 `(kb, term, chunk_id)`），查询在 SQL 聚合 top-N 后仅回表
  取命中的 `kb_chunks`；旧格式 PG 索引（无 `index_format=2`）由 `build_kb` 自动全量重建，
  迁移工具也可重新搬移，检索侧对旧索引保留兼容回退路径。
- **向量走 HNSW**：`vector_candidates` 只回传 id/距离，不再回传 `vec::text`；
  `KB_INDEX_HNSW_EF_SEARCH`（默认 100，正整数，非法值启动 fail-fast）控制候选宽度。
- **容量复测**：`python tools/kb_capacity_probe.py --label 19.3 --backends sqlite,pg` 输出
  `docs/reviews/<日期>-plan-19.3-kb-capacity.{json,md}`，含 SQL BM25 / 应用 BM25 / HNSW Recall@k
  对照、相对 18.4 基线变化与选型结论；全档不达标时明确写「无达标档位」，不再回退最小档或写
  「改用 PG 后端」。19.3 基线见 `docs/reviews/2026-12-26-plan-19.3-kb-capacity.md`。
- **质量门禁**：PG 检索结果与 SQLite 逐项一致；每次改动仍须通过
  `tools/eval_kb_retrieval.py --baseline docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json`
  的不劣化门禁。

### 3.5 扫描件离线 OCR 与 xlsx 表格结构（v0.92，PLAN 19.4）

- **PDF 页级触发**：`tools/kb_parsers.py` 逐页读取文本层，文本层非空的页直接用原文；仅空页
  调用离线 OCR（`rapidocr-onnxruntime` 内置 PP-OCRv4 模型 + `pypdfium2` 内置 PDFium 渲染）。
  全程不访问网络、不依赖外部服务；依赖缺失或模型加载失败自动降级并告警。
- **配置**：`KB_OCR_ENABLED`（默认 `1`，`0/false/no/off` 关闭）、`KB_OCR_MIN_CONFIDENCE`
  （默认 `0.60`，按字符数加权的页平均置信度低于阈值仍入库但告警「请人工核对」）、
  `KB_OCR_MAX_PAGES`（默认 `50`，`0` 不限，超出页汇总告警）、`KB_OCR_RENDER_SCALE`
  （默认 `2.0`，1.0=72dpi）、`KB_OCR_MODEL_DIR`（可选自定义模型目录）。
- **告警可见**：`build_kb` 返回 `warnings`（`[[文档名, 告警], ...]`，full/incremental/noop
  路径均有），CLI 打印 `WARNING：N 条解析告警…` 汇总，HTTP 重建响应自然透出；告警不写入
  索引 meta，需运维在重建后查看并人工核对低置信页或跳过页。全文档无文本层且 OCR 不可用/
  无文字时文档跳过，`KbParseError` 含「扫描件」。
- **xlsx 表格保留**：每个 Sheet 输出 `## {sheet}` 与 `工作表：{sheet}`；首个「≥2 个非空有效
  单元格且其后仍有非空行」的行作表头，输出 `第{r}行（表头）：A列=…｜B列=…`；数据行输出
  `第{r}行：A列（列名）=值｜…`（只列有效单元）；表头前标题行或无表头 Sheet 输出
  `第{r}行：A列=值`；合并单元格按左上角值填充覆盖区域；行号为实际 Excel 行号，锚点仍为
  `{"kind":"sheet","sheet":sheet,"a":r}`，既有引用预览与 `test_kb_citation` 定位兼容。

### 3.6 文档级可见范围与检索质量运营闭环（v0.94，PLAN 19.6）

- **文档级规则** `server/kb_doc_acl.py`（共享纯标准库模块，沙箱只读挂载
  `/app/kb_doc_acl.py`）：规则存于 `kb/<库名>/doc_acl.json`（`{"version":1,"docs":{文档名:规则}}`，原子写，
  文件损坏整体 fail-closed）。密级 `classification` 取值 `inherit`（默认，不限制）/`public`/`internal`/
  `confidential`/`secret`，可叠加 `allow_users`/`allow_roles`/`allow_departments` 白名单（任一命中即放行）：
  `internal` 要求已登录身份；`confidential` 管理员可见、其他人须白名单命中；`secret` 仅白名单命中（管理员不例外）；
  `public`/`inherit`/`internal` 若配置了白名单，非管理员也须命中。
- **生效入口**：对话内领域包检索工具（`core-knowledge`/`kb-demo`/`kb-finance-demo`，启用规则时扩大候选池至
  200 后再过滤，避免受限文档挤占 topN）、管理面「检索预览」`search_preview`（返回 `doc_acl` 摘要，HTTP 路由自动带
  当前登录身份；脚本/评测不传 actor 时保持旧行为）、原文引用 `/api/kb/source`（拒绝统一 404「文档不存在」）。
  管理 API：`GET/PUT/DELETE /api/admin/kb/{name}/doc-acl`（PUT body `{doc,classification,allow_users,allow_roles,
  allow_departments}`，DELETE `?doc=`；需知识库维护权限；`doc_acl.json` 为保留名不可当普通文档上传/删除）。
- **检索审计** `server/kb_search_audit.py`：独立表 `kb_search_audit`（SQLite/PostgreSQL 双后端），记录查询人、角色、
  部门、知识库、入口（`preview`/`pack_tool`/`source`）、查询词、结果（`ok`/`empty`/`denied`/`error`）、原因、
  命中文档与拒绝文档摘要（仅文档名，最多 200 项，不存正文/片段/标题）。审计写入异常只告警，不阻塞检索。
  查询：`GET /api/admin/kb/search-audit?actor=&kb=&since=&until=&limit=`；导出 CSV（UTF-8 BOM）：
  `GET /api/admin/kb/search-audit/export`（列为时间、查询人、角色、部门、知识库、入口、结果、原因、命中文档、拒绝文档）。
- **badcase → 候选金标 → 评测回归** `tools/kb_badcase.py`：候选默认存 `tools/kb_eval/gold_candidates.json`
  （初始为空，`{"spec":"19.6","version":"1","candidates":[]}`），金标为 `tools/kb_eval/gold_set.json`，
  语料默认 `tools/kb_eval/corpus`。命令（全局参数 `--gold/--candidates/--corpus` 写在子命令前）：
  `list [--status pending|approved|rejected]`、`add --query ... --category ... [--expected doc.md#heading ...] [--note ...]`、
  `from-audit --audit-id N --category ... [--expected ...]`（`source=audit:N`）、`approve <候选id> [--reviewer ...]`
  （追加金标 `qNNN`、金标 `version` 整数 +1、候选标 `approved`）、`reject <候选id> [--reason ...]`。
  分类取值 `verbatim`/`paraphrase`/`cross_term`/`distractor`/`unanswerable`；无期望文档时分类必须 `unanswerable`；
  重复查询（忽略空白/大小写）与语料中不存在的文档名会被拒绝；业务错误退出码 2。审核入库后按 §3.3 评测命令跑一次回归：
  `python tools/eval_kb_retrieval.py --embed fake --rerank off --backends sqlite`。

## 4. 审计动作

以上操作全部落审计（`GET /api/audit` 可查，动作下拉已收录）：

| 动作 | target | detail |
|---|---|---|
| 新建知识库 | 库名 | `owner={operator}`（v0.86 起；对话建库同样记录） |
| 知识库负责人登记失败 | 库名 | `owner={operator}`（管理端点登记 owner 失败时 WARNING + 审计，不回滚目录） |
| 知识库申请提交 | 库名 | `{username}:{role}` |
| 知识库邀请发出 | 库名 | `{target}:{role}` |
| 知识库负责人转让发起 | 库名 | `{actor}->{target}` |
| 知识库成员加入 | 库名 | `{username}:{role};via=apply` 或 `;via=invite` |
| 知识库申请驳回 / 知识库邀请拒绝 | 库名 | `{username}:{role}`（随后另有「审批驳回」） |
| 知识库负责人转让完成 / 转让驳回 | 库名 | `{from}->{to}`（随后另有「审批通过」/「审批驳回」） |
| 知识库成员移除 | 库名 | 被移除用户名 |
| 知识库审批失效 | 库名 | `aid={aid};reason={expired\|not_applicable\|member_removed}`（actor=system） |
| 知识库文档上传 | `库名/文件名` | 字节数 |
| 知识库文档删除 | `库名/文件名` | — |
| 重建知识库索引 | 库名 | `N 份文档 / M 块 / Xms` |
| 知识库批量导入 | 库名 | `N 份 / M bytes`（随后另记一条「重建知识库索引」） |
| 修改包授权 | 包名 | 服务端返回文案（含是否重签） |
| 修改文档可见范围 | `库名/文档名` | 密级或 `removed`（v0.94，文档级 ACL 增删改） |

## 5. 领域包侧的配置事实

`packs/<name>/pack.yaml` 相关字段：

```yaml
name: kb-demo
knowledge_bases: [hr]          # 必须是非空库名列表（小写字母/数字/-/_，≤64）
allowed_roles: [user, approver] # 可省略 = 不限制角色；合法值 user/approver/admin
allowed_departments: [hr]       # 可省略 = 不限制部门；strip 后 ≤64 字
requires_modules: [numpy, fastembed]
tools: [tools/search_hr_knowledge.py]
prompt: prompt.md
```

现役三库与声明包：

| 库 | 声明包 | 授权 | 检索工具 |
|---|---|---|---|
| `common` | `core-knowledge`（平台包） | 不限制 | `search_common_knowledge` |
| `hr` | `kb-demo` | 部门 `hr` | `search_hr_knowledge` |
| `finance` | `kb-finance-demo` | 部门 `finance` | `search_finance_knowledge` |

检索工具内的 `_KB_DIR` 可用环境变量 `KB_COMMON_DIR`/`KB_HR_DIR`/`KB_FINANCE_DIR`
覆盖（容器部署时指向沙箱挂载的 `/kb/...`）。

### 5.1 精排（rerank，v0.87 / PLAN 18.3）

检索链路默认是 BM25 + 向量 → RRF 融合。v0.87 起可在 RRF 之后加一层精排
（cross-encoder），把候选按「问题与条文的相关性」重排。**默认关闭**，关闭时
输出与 v0.86 完全一致（只多两个字段 `reranked` / `rerank_error`）。

| 项 | 口径 |
|---|---|
| 开关 | `RERANK_ENABLED`（`1/true/yes/on` 开启），宿主与容器读同一解析函数 |
| 候选数 | `RERANK_CANDIDATES`（默认 **5**，夹 1..40；v0.87 开发机实测 1 CPU 下单条 500 字约 1.9–4.4s，故默认只精排 5 条）；`search_preview` 通道按 `max(20, CANDIDATES)` 扩池；3 个包工具沿用每通道 `_TOPN = 20`，再按 `candidate_n = min(len(ranked), max(top_k, CANDIDATES))` 从 RRF 列表取候选精排 |
| 模型 | `RERANK_MODEL`（默认 `BAAI/bge-reranker-v2-m3-int8`），镜像内预置，运行期离线 |
| 服务地址 | 容器内 `127.0.0.1:9002`（`RERANK_SERVICE_HOST/PORT`），**不发布宿主端口** |
| 宿主访问 | 经既有 `SANDBOX_URL` + `X-Sandbox-Token` 代理：`GET /rerank/health`、`POST /rerank` |
| 超时 | `RERANK_TIMEOUT`（默认 **15.0s**，夹 0.1..60；`top_k=10` 时 10 条 500 字约 20s 仍会计 `timeout` 并整批退化）、`RERANK_PROBE_TIMEOUT`（默认 1.0s） |
| 失败语义 | 任何失败整批回退 RRF 原序，`reranked=false` + `rerank_error=<码>`，每进程每码一条 WARNING |
| 输出 | 每条新增 `rrf_rank`（融合名次）与 `rerank_score`（成功时 6 位小数），`rank` 重算 |

七个错误码：`service_unavailable`、`probe_failed`、`timeout`、`model_unavailable`、
`inference_error`、`invalid_response`、`invalid_score`。排障顺序：

1. `GET /rerank/health`（带令牌）看四态：`disabled` / `loading` / `model_unavailable` / `ready`；
2. `loading` 说明模型还在加载（首次启动数十秒），稍等重试；
3. `model_unavailable` 说明镜像内没有该模型缓存 → 重建镜像（见 `docs/SANDBOX_OPS.md` §6）；
4. `ready` 但检索仍 `reranked=false` → 看 `rerank_error`：`timeout` 调大 `RERANK_TIMEOUT`，
   `invalid_response` 多为代理/版本不匹配，`invalid_score` 多为模型输出异常。

质量对比用 `python tools/bench_kb_rerank.py --offline --json`（离线确定性，两次输出一致）；
部署侧验证用 `--real`（经代理，需服务就绪）。离线语料与指标留证见
`docs/reviews/2026-12-20-plan-18.3-rerank-quality.md`。

> 隔离说明（P6 已裁决）：启用精排后沙箱内存上限 256m → 2g、CPU 0.5 → 1.0，
> 隔离强度实质下降。只读根文件系统、`cap_drop`、`no-new-privileges`、tmpfs、
> 出网 DROP 五项不变。详见 `docs/SANDBOX_OPS.md`。

## 6. 排障

### 6.1 先跑三处检查

1. 控制台「知识库」页：库是否 `ok`？「声明包 · 授权」是否为空（孤立库）？
2. 在「检索预览」用业务原话复现一次，看 `mode` 与命中的前三条：
   无命中 → 文档/索引问题；命中但答案不对 → 提示词问题。
3. 控制台「生产自检」找 `kb.index`（第 42 项，分组「知识库」）：
   - `fail` 知识库索引缺失 → 目录缺失或未建索引，按 detail 重建；
   - `warn` 知识库索引落后于文档 → 重建；
   - `skip` 没有启用包声明知识库 → 说明当前没有任何启用包在用它。
4. 控制台「系统日志」搜 `build_kb`/`kb`/`知识库`。

### 6.2 症状对照

| 症状 | 可能原因 | 处理 |
|---|---|---|
| 模型答「知识库中未找到相关规定」 | 索引过期 / 问题用词与文档差异大 / 向量未启用 | 重建索引；换更口语化关键词；确认 `EMBED_BACKEND` 与模型已缓存 |
| 模型答「HR 知识库索引不存在…请先用 tools/build_kb.py」 | 该库无 `kb.db` | 重建索引 |
| 引用卡片点开 404「知识库不存在」 | 当前身份无该库授权，或声明包被停用 | 检查 `allowed_roles`/`allowed_departments` 与包启用状态 |
| 引用卡片点开 404「锚点无法定位（文档可能已更新，请重建索引后重试）」 | 文档已更新但索引未重建 | 重建索引 |
| 引用卡片点开 503「共享存储不可用」 | `KB_HOME` 挂载缺失或不可读 | 检查挂载与权限（`file_assets.check_roots()`） |
| 用户在控制台看不到某个库 | 角色/部门不匹配，或库无启用包声明 | 用「检索预览 → 模拟身份」复现该用户，看授权表哪一维拒绝；必要时调 `allowed_*` |
| 用户在控制台看到的库与对话里检索到的库不一致 | 不应发生（同一 `kb_allowed` 链路） | 若出现，先确认是同一身份（`/api/health` 的 `identity`）；再查是否有包在两次请求间被启停 |
| 文档「预览」只显示前 5 行 | 直接开了 `kind=line` 且未给 `a/b` 范围 | 用 `kind=full`（控制台「预览」按钮已默认 full） |
| 文档「下载」得到 404 | 文档名带路径（防穿越）或当前身份无该库权限 | 用文档表里的原名；确认授权 |
| 上传返回 400 | 扩展名不在白名单 / 文件名非法 / 超 50MB（413） | 按页脚提示改名或转格式 |
| 重建返回 409 | 同库已有重建在进行（向量化可能耗时数分钟） | 等待完成后刷新 |
| 检索预览 `mode=bm25` 但期望有向量 | `EMBED_BACKEND` 未配置 / 模型未缓存 / 索引 `has_vec=false` | 看预览返回的 `vector_error`；修好后重建索引 |
| 检索预览/建索引告警「本地嵌入模型不可用」或「本地嵌入模型加载超时」 | 本地缓存缺模型、`EMBED_CACHE_DIR` 未指向离线模型目录，或加载超过 `EMBED_LOAD_TIMEOUT`（默认 10 秒） | 指向 `models/fastembed-cache/` 并保持 `EMBED_LOCAL_FILES_ONLY=1`/`HF_HUB_OFFLINE=1`；检索已自动降级 BM25，重启服务后恢复向量通道 |
| 检索预览 `empty` 但文档明明有这个词 | 索引过期（文档后加）或分词差异（英文大小写/符号） | 先重建；再用文档里的原词复测 |
| 构建输出 `WARNING：N 条解析告警` / 重建返回 `warnings` 非空 | 扫描页 OCR 低置信、空页未识别、OCR 不可用或超过 `KB_OCR_MAX_PAGES`，或个别文档为空/扫描件被跳过 | 按告警中的文档名与页码人工核对原文；扫描件可提高 `KB_OCR_RENDER_SCALE` 或 `KB_OCR_MAX_PAGES`，确认已安装 `rapidocr-onnxruntime`/`pypdfium2` 后重建 |
| 分块弹窗报「索引中没有文档的分块」 | 文档已上传但重建失败/被跳过 | 看「重建」返回与日志，手工 `build_kb.py` 复跑 |
| 导入报「目录层级过深」 | zip 里嵌套超过一层目录 | 重新打包为「一层目录 + 文件」 |
| 导入报「含符号链接条目」 | zip 由 macOS/Linux 打包时带入软链 | 用 `zip -X` 或 Windows 资源管理器重新压缩 |
| 导入报「压缩包内文档全部同名」 | 同名冲突且未勾选覆盖 | 勾选覆盖，或先删库内旧文件 |
| 保存授权返回「授权未生效：…」 | 改完后包状态异常（共享库同名工具等） | 看返回原文修工具名；原文已回滚，未生效 |
| 保存授权后包 `trust=invalid` | 手改 `pack.yaml` 后未重签 | 用控制台改授权（自动重签）或 `tools/sign_pack.py <name>` |
| `kb.index` 为 `skip` 但业务说要用 | 没有任何**启用**的领域包声明库 | 在「领域包授权」给包加库并启用该包 |
| `sandbox.kb_deps` fail | 沙箱镜像缺 numpy/fastembed | 按提示重建沙箱镜像（见 `docs/SANDBOX_OPS.md`） |
| 维护端点返回 403「需要管理员或知识库维护权限」 | 当前用户不是管理员、也不是该库 active owner/editor（或成员已 removed / 库名不对） | 用 `kb_list_members` 核对成员状态；owner/editor 重新上传/重建前先确认登录身份 |
| 成员被移除后仍以为能读库 | 已 `removed` 的成员行否决包 RBAC（v0.86 起）；但包内自包含检索工具未接入成员表 | `/api/kb/source` 应返回 404；若包内检索仍召回该库内容，属已知边界（共享库勿复用包内检索工具，见 §2.7） |
| 对话里 `kb_*` 工具提示需登录 / 无权 | 开放模式无身份；或决议人不是对应 owner/受邀人/受让人；或尝试自批 | 认证模式登录后重试；核对待办列表 `kb_list_my_approvals` 与决议人规则（§2.7） |
| `POST /api/approve` 返回 409「已失效」 | `kb_*` 审批已过期（`expired`）或状态失配（`not_applicable`，如已是成员/owner 已变更） | 查 `GET /api/approvals` 确认状态；需要时重新发起申请/邀请/转让 |

### 6.3 手工核对

```powershell
# 索引元数据
.venv\Scripts\python.exe -c "import sqlite3;print(dict(sqlite3.connect(r'kb/hr/kb.db').execute('select key,value from meta')))"
# 目录与索引时间对比
Get-ChildItem kb\hr | Select-Object Name, Length, LastWriteTime
```

`kb.db.bak` 是上一版索引，索引写入失败时可用于回滚：
`Copy-Item kb\hr\kb.db.bak kb\hr\kb.db -Force` 后重建。

## 7. 维护指引（面向业务侧）

### 7.1 更新频率

- 制度/流程类文档：**变更即上传**（控制台上传会自动重建，几秒到几秒级；
  启用向量时按文档量线性增长）。
- 目录内直接改文件：改完必须点「重建」，否则 `kb.index` 报 `warn`，
  检索结果仍来自旧索引。

### 7.2 失效文档清理

- 废止的制度不要只改标题：在控制台「文档管理」删除并自动重建，
  避免旧条文继续被检索命中。
- 同一主题只保留一份现行版本，避免模型引用到过期版本产生冲突引用。

### 7.3 命名与分库

- 一库对应一个业务域（hr / finance / common），不要按部门拆库。
- 需要按角色/部门隔离时，在「领域包授权」里配置，而不是复制文档到多个库。
- 库名只允许小写字母/数字/`-`/`_`，建议 ≤32 字符。

### 7.4 规模基线

- 单文档上限 50MB；`build_kb` 顺序解析与分块，向量批大小 32。
- 扫描件 PDF 仅空页走 OCR，耗时随 OCR 页数线性增长；默认单文档最多 OCR 50 页
  （`KB_OCR_MAX_PAGES`），大批量扫描件建议拆分文档或提高该上限后在低峰期重建。
- 容量基线（19.3，12 vCPU / dim512 / 30 块每篇；详见
  `docs/reviews/2026-12-26-plan-19.3-kb-capacity.md`）：SQLite 100/300/500 篇 p95 为
  231/757/4275 ms；PG（pgvector HNSW + `kb_postings` SQL BM25）为 149/81/72 ms，三档均
  ≤300ms，建议单库文档数不超过 500 篇（超出扩容、拆分或升级硬件）；SQLite 达标上限 100 篇。
  HNSW Recall@20（ef=100）在 3000/9000/15000 块为 0.985/0.868/0.600，ef=200 升至
  0.985/0.995/0.858；本探针为伪随机向量，真实 embedding 需跑 19.1 评测命令复核。
- 大库上线前请先跑一次 `tools/kb_capacity_probe.py` 记录本机实测耗时，并按需调整
  `KB_INDEX_HNSW_EF_SEARCH`（召回与延迟的权衡）。
- 重建期间旧 `kb.db` 仍可读（原子替换，零窗口）；但重建是进程内 CPU 任务，
  大量文档时建议在低峰期执行。

## 8. 上线前核对表

- [ ] 每个启用的知识库包声明的库都存在于 `KB_HOME` 且 `kb.db` 新鲜（`preflight` 的 `kb.index` 为 `pass`）
- [ ] 每个库至少有一个启用包声明（无孤立库）
- [ ] `allowed_roles`/`allowed_departments` 与制度一致；部门名与 `api_users.department` 同口径
- [ ] 平台包（`core-knowledge`）保持仅读授权，未被误改
- [ ] 强制签名模式下所有改动过的领域包 `trust=signed`
- [ ] 沙箱镜像包含 `numpy`/`fastembed`（`sandbox.kb_deps` 为 `pass`）
- [ ] 启用精排时：`GET /rerank/health` 返回 `ready`，`bench_kb_rerank.py --real` 指标不劣于基线
- [ ] 未启用精排时：`rerank_error` 恒为 `null`、`reranked` 恒为 `false`，检索结果与 v0.86 一致
- [ ] 试问三个真实业务问题，出处卡片能点开原文定位
- [ ] 三个问题在「检索预览」里都能命中（`mode` 符合预期，首条就是目标章节）
- [ ] 用 `tools/build_kb.py` 的同一批文档打一个 zip 走一次批量导入，确认层级与重名提示符合预期
- [ ] 用一个普通用户账号登录控制台，确认「知识库」页签可见且只显示其可检索的库
- [ ] 在「检索预览」选 `user` + 该用户部门，确认授权表结论与该用户实际检索一致
- [ ] 抽查一份文档的「预览」与「下载」，确认内容与 `kb/<库名>/` 下的原件一致
- [ ] 审计日志能看到「知识库文档上传 / 重建知识库索引 / 修改包授权」的记录
- [ ] 用普通用户经对话 `kb_create_library` 建一个共享库，确认其成为 owner，且可在控制台维护文档（上传/删除/导入/重建均 200）
- [ ] 另一用户 `kb_apply_join` → owner 在 `GET /api/approvals` 或 `kb_list_my_approvals` 看到待办并批准 → `/api/kb/mine` 可见该库、`/api/kb/source` 可取原文；越权用户仍 404
- [ ] `kb_remove_member` 移除成员后，该用户 `/api/kb/source` 返回 404（即使包 RBAC 放行）；其待决审批被关闭并记「知识库审批失效」
- [ ] 审计日志能看到 v0.86 新增动作（新建知识库含 `owner=`、知识库成员加入/移除、审批失效等）
- [ ] 文档级密级/白名单抽测：受限文档在检索预览、包工具、`/api/kb/source` 均对未授权用户不可见（v0.94）
- [ ] `kb_search_audit` 可按用户/时间/知识库追溯检索记录，且记录中不含正文/片段；`doc_acl.json` 不在文档列表展示
- [ ] badcase 经 `tools/kb_badcase.py` 导入候选、审核通过后金标 `version` 递增，评测命令返回 0 且指标不劣化
