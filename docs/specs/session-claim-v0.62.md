# 遗留匿名会话归属收紧与显式认领（v0.62）

日期：2026-12-13　来源：`docs/PLAN.md` P9 9.1（P0）
状态：**已实现 / 已验证（v0.62，2026-12-13）**

流程档位：Full（安全敏感、跨 chat / REST / 列表 / 删除 / 审计 / 前端管理台）。
裁剪：纯匿名会话不做自动改归属，不做匿名会话内容迁移，不改开放模式会话语义；
混合存量沿用 v0.17.40 最早非 anonymous 发言者归一化。
评审：独立评审已完成，随后进入红测试与实现。

## 1. 背景与目标

当前认证模式下仍保留「anonymous 宽恕」：只要 `session_meta.owner_id` 为
`anonymous`，任意登录用户都可以读取、续聊和删除该会话。

| 位置 | 现状 |
|---|---|
| `server/routes/sessions.py:19` `_can_access_session` | `owner_id in (本人, "anonymous")` 放行 |
| `server/routes/chat.py:34` `_chat_session_denied` | 快查同样接受 `anonymous` |
| `server/routes/chat.py:58` `_chat_session_verdict` | 锁内终判同样接受 `anonymous` |
| `server/sessions.py:299` `register_session` | 既有归属为 `anonymous` 时返回 `"ok"`，允许他人续用 |
| `server/sessions.py:362` `resolve_owner` | 纯 `anonymous` 存量会话回填为 `anonymous` |
| `server/sessions.py:121` `list_sessions` | 按消息 `user_id` 过滤，不看 `session_meta.owner_id` |

该宽恕来自开放模式（`AUTH_ENABLED=false`）的历史兼容，但在认证部署中意味着：
任何登录用户只要拿到一个遗留匿名 `session_id`，就能接续其模型上下文并读写内容；
approver 也同样可访问。v0.17.40 只收紧了「混合真人发言」的存量会话，纯匿名会话
仍是全球可读写的缺口。

目标：

- 移除认证模式下对未认领匿名会话的长期宽恕；
- 提供显式、一次性、原子、可审计的认领入口，普通用户认领给自己，管理员可代认领；
- 列表、详情、chat、删除、通知与 checkpointer 使用同一归属口径；
- 保持开放模式（无认证演示）行为不变；
- 保持删除 tombstone 终局语义，认领不能复活已删除会话。

## 2. 需求与约束

### 2.1 范围

做：

- 认证模式下，`owner_id == "anonymous"` 不再被任何普通用户/approver 隐式放行；
- 新增 `POST /api/sessions/{session_id}/claim`：
  - 普通用户/approver 只能把匿名会话认领给自己（目标归属恒为当前登录用户）；
  - admin 可指定已存在用户作为归属，用于代认领/迁移；
  - 仅接受 `owner_id == "anonymous"` 且未删除的会话；
  - 原子完成 `anonymous → 指定用户`，并发认领只有一个成功；
  - 成功后写审计 `session_claim`（actor、role、target=新属主、detail=会话 ID）；
- 会话列表改为按 `session_meta.owner_id` 归属过滤，认领后的会话立即出现在新属主列表；
  meta 缺失的存量会话仍按 `resolve_owner` 回填后判定；
- admin 会话列表支持按 `owner=anonymous` 筛选与分页，确保超过单页上限的存量
  匿名会话仍可被发现和认领；
- 普通用户界面增加自助认领入口：会话面板提供「认领会话」，当前会话加载失败时
  就地提供「认领此会话」；管理台增加 admin 代认领操作；
- 更新 `docs/SECURITY.md` 的匿名宽恕边界与部署迁移说明；
- 补充越权、认领、并发、删除、开放模式与列表回归用例。

不做：

- 不自动把**纯匿名**会话分配给任何猜测的「最早发言者」；混合会话沿用
  v0.17.40 已有的「最早非 anonymous 发言者」归一化规则；
- 不迁移消息记录里的 `user_id`，不重写 checkpointer thread；
- 不提供匿名会话的公开只读浏览或分享链接；
- 不改变开放模式（`AUTH_ENABLED=false`）下无身份、不过滤的既有演示语义；
- 不新增数据库表；复用 `session_meta` 与 `audit_log`；
- 不实现批量认领脚本或其它迁移运维自动化；迁移由管理台逐条认领。

### 2.2 约束

- **fail-closed**：归属无法判定、目标用户不存在、会话已删除时一律拒绝，不猜测。
- **信息不泄露**：非 admin 对未认领/他人会话的详情、删除、认领统一返回
  `403` 或 `404`（tombstone 语义沿用现有 404），不透露会话内容或历史发言者。
- **一次性与原子性**：认领必须使用带条件的单条更新
  （`WHERE owner_id='anonymous' AND deleted IS NULL`），不能先读后写。
- **审计不可省**：成功认领写 `audit_log`；审计写入失败不阻塞主链路，但记录告警。
- **双后端**：SQLite 与 PostgreSQL 的 `session_meta` 语义一致。
- **兼容性**：开放模式、admin 全局视图、tombstone 后不可复活、会话删除编排、
  SSE 错误语义保持不变；只移除认证模式下的 anonymous 隐式放行。

### 2.3 已确认决策

| 编号 | 问题 | 决策 |
|---|---|---|
| Q1 | 普通用户能否认领任意匿名会话？ | 能，但必须已登录并显式触发认领；服务端生成的 `session_id` 为 16 位 hex（兼容客户端自报 ID），界面不列出未认领会话。 |
| Q2 | admin 能否代他人认领？ | 能，目标必须是已存在账号；用于部署迁移。 |
| Q3 | 认领后消息与 checkpoint 是否迁移？ | 不迁移；归属只看 `session_meta`，模型上下文继续使用原 `thread_id`。 |
| Q4 | 未认领匿名会话是否对 admin 只读可见？ | 是，保留 admin 全局治理视图；普通用户/approver 不可见。 |
| Q5 | 纯匿名存量会话是否自动归属？ | 不自动归属，避免错误认领；由用户或管理员显式认领。 |
| Q6 | `owner_id=anonymous` 但已有真人消息的混合会话怎么办？ | 视同 v0.17.40 的混合存量：归最早的非 anonymous 发言者，不进入认领池；仅“全部 user 消息均为 anonymous”的会话可认领。 |

### 2.4 待澄清

无阻塞项。若用户希望认领前必须由第二名管理员审批，可在实现前追加为独立 AC；
本 spec 默认「显式调用 + 审计」即可。

已知边界：普通用户丢失会话 ID 且本地 `poc_session` 已不存在时，无法自助找回；
需管理员在管理台定位后按会话 ID 代认领。认领成功后不提供改派 API，管理台
必须在提交前二次确认目标用户，避免误操作。

## 3. 技术方案

### 3.1 归属判定收口

- `server/sessions.py:resolve_owner` 统一负责归属归一化：
  - meta 缺失：沿用现有回填；
  - meta 存在且 `owner_id != anonymous` 或已 tombstone：原样返回；
  - meta 为 `anonymous` 且存在非 anonymous 的 user 消息：按 v0.17.40 规则
    条件更新为最早的非 anonymous 发言者（`WHERE owner_id='anonymous' AND
    deleted IS NULL`），再回读；纯 anonymous 会话保持 anonymous。
- `server/routes/sessions.py:_can_access_session`：非 admin 仅放行
  `resolve_owner(session_id) == identity["username"]`；`anonymous` 不再匹配任何
  用户名。
- `server/routes/chat.py:_chat_session_denied` / `_chat_session_verdict`：删除
  `"anonymous"` 宽恕；除 tombstone 检查外，非 admin 一律以 `resolve_owner`
  的结果判定（空会话仍走 register_session 抢注）。
- `server/sessions.py:register_session`：既有归属非本人时返回 `"taken"`，
  不再把 `anonymous` 视为可复用归属。
- 纯匿名会话归一化结果仍为 `anonymous`，但该结果不再产生访问权，只能通过
  显式认领转为命名归属。

### 3.2 会话列表口径

`server/sessions.py:list_sessions` 改为以 `resolve_owner` 归一化后的归属为准：

- admin/开放模式：行为不变，返回全部会话；
- 普通用户/approver：只返回 `owner_id == username` 的会话；
- 对 meta 缺失或 meta 为 anonymous 的存量会话，先按上述 `resolve_owner`
  归一化再过滤；
- 归属过滤必须在 SQL 查询内完成后再 `LIMIT`，不能先取最近 N 条再在应用层
  过滤（否则大量他人/匿名会话会把本人结果挤出列表）；
- `GET /api/sessions` 增加 admin 专用查询参数 `owner=anonymous` 与 `offset`
  （普通用户/approver 传入时忽略 owner 过滤，offset 仅作用于本人结果），
  用于管理台分页发现未认领会话；响应保持原字段。
- 为 `session_meta(owner_id)` 增加幂等索引（SQLite/PostgreSQL 同名），
  避免按归属过滤/管理员匿名筛选退化为全表扫描；不新增表。
- 继续保持现有「仅返回有消息的会话」行为；无消息的 `session_meta` 行不进入
  列表，只能凭 ID 认领；
- 返回字段保持 `session_id, user_id, messages, last_active, first_message` 兼容，
  其中 `user_id` 表示当前归属，避免前端因消息作者仍是 anonymous 而误显示。

### 3.3 认领端点

`POST /api/sessions/{session_id}/claim`，请求体可选：

```json
{"owner": "alice"}
```

- 认证关闭：`401`（开放模式不做认领，行为保持不过滤）。
- 普通用户/approver 携带非空 `owner` 且不等于本人：`403`；`owner` 缺失或空白
  一律按本人处理。
- admin 指定 `owner`：目标必须是存在且未吊销的账号，否则 `404`；目标不得为
  `anonymous`；未指定或空白时默认自己。`api_users.expires_at` 仅表示 API Key
  过期，不等同账号注销，不作为目标有效性判据；请求体 `owner` 限 64 字并 trim。
- 先调用 `resolve_owner`：meta 缺失但有消息时按存量规则回填；仍无归属
  （无 meta 且无 user 消息）返回 `404`。
- 已删除 / tombstone：所有角色 `404`，不复活；必须先判 `deleted IS NOT NULL`，
  再做「已是目标本人」幂等判断，不能因 owner 匹配而把已删除会话返回 200。
- 归属不是 `anonymous`：
  - 已是目标本人：幂等 `200 {"ok": true, "owner": 本人}`，不重复审计；
  - 已是他人：非 admin `404`（不泄露存在性）；admin `409`。
- 归属为 `anonymous` 时调用 `claim_session`：
  - 成功：`200 {"ok": true, "owner": 新属主}`，写审计；
  - `taken`（并发被抢）：回读 meta，若 owner 已等于目标本人则幂等 `200`
    且 `deleted IS NULL` 才幂等 `200`（不重复审计，覆盖同一用户并发/重试）；
    回读已删除则 `404`；否则非 admin `404`、admin `409`；
  - `deleted` / `missing`：`404`。

新增 `server/sessions.py:claim_session(session_id, owner_id) -> str`，返回
`"ok" | "taken" | "deleted" | "missing"`，在单个事务内执行条件更新：

```sql
UPDATE session_meta
   SET owner_id = ?
 WHERE session_id = ?
   AND owner_id = 'anonymous'
   AND deleted IS NULL
```

影响行数为 0 时回读 meta 区分 `taken` / `deleted` / `missing`；不允许覆盖
已命名归属。认领与删除并发时以数据库提交顺序为准：认领先提交则随后仍可被
删除（删除终局）；删除先提交则认领返回 `deleted`。

所有返回幂等 `200` 的分支都必须在最终回读时确认 `deleted IS NULL`，不能仅凭
内存中的旧 `get_meta` 结果；删除与幂等判断并发时以删除为终局。

认领端点必须直接调用 `_acl_identity`：认证关闭时它返回 `None`，端点据此回
`401`，不能沿用开放模式的无身份分支，也不能把无身份请求当作 admin。

### 3.4 前端与管理台

- `web/index.html` 会话面板新增「认领会话」按钮：用户粘贴会话 ID（或带会话 ID 的
  链接，界面提取路径末段）后调用认领端点；成功即刷新列表并打开该会话。
  非 admin 的 `404` 统一提示「会话不存在、已删除或已被他人认领」，不展示内容。
  开放模式（health 返回 `auth_enabled=false`）不显示认领入口。
- 存量浏览器兼容：页面启动时若 `localStorage.poc_session` 指向的会话在
  `loadHistory` 返回 403，界面就地显示「该会话尚未归属，认领给我」按钮；
  `401` 不显示（先登录），`404` 直接清理本地指针并提示会话不可用。
  认领成功则重新加载历史；认领返回 `404`/`409` 均按不可用处理并清理指针。
  网络错误、`5xx`、认领 `403` 保留指针并提示重试，不能误清用户唯一凭证。
  此路径是普通用户找回自己旧匿名会话的主入口。
- 不提供「所有未认领匿名会话」列表：普通用户必须持有会话 ID/链接或本地指针，
  避免把认领变成任意浏览。
- `web/console.html` 会话列表增加「认领」按钮（仅 admin 可见），弹出用户名输入；
  输入框提供现有用户列表的 `datalist`（来自 `/api/admin/users`），空白表示
  认领给当前 admin；提交前显示「会话 ID + 目标用户」二次确认；成功后刷新列表。
- 管理台提供「仅看未认领」筛选与上一页/下一页（`offset` 分页），并保留一个
  直接输入会话 ID 的认领入口，覆盖不在当前页的存量会话。
- admin 代他人认领成功后，向新属主写一条 `action="claim"` 会话通知
  （`admin_id=actor`），避免归属变更无感知；通知失败不阻塞认领。
- 认领后的会话按新归属出现在列表；不改现有 SSE 交互与消息渲染。

### 3.5 审计与迁移

- 审计动作：`session_claim`；调用
  `audit.log(actor, role, "session_claim", target=新属主, detail="session:<id>")`。
- 认领后不再提供改归属接口；目标用户后续被吊销时，其会话保留为 admin 可读、
  可删的审计对象，不做自动回收或再分配（避免隐式越权）。
- 部署说明：认证环境升级后，纯匿名历史会话默认对普通用户/approver 不可见；
  admin 在管理台按需认领或代认领，认领前不删除、不迁移任何数据。
- `docs/SECURITY.md` 更新第 158 行边界：纯匿名遗留会话由「宽恕保留」改为
  「显式认领后可用」。

## 4. AC 台账

| AC | Given / When / Then | 层级 |
|---|---|---|
| S1 | 认证模式，会话 owner=`anonymous`；普通用户/approver 调用列表、详情、chat、删除 → 列表不返回，详情/chat/删除 403/404；无内容泄露 | API |
| S2 | 普通用户从会话面板输入 ID，或从旧 `localStorage.poc_session` 加载失败提示中点击认领 → 200，owner 更新，写 `session_claim` 审计；界面刷新并打开会话，随后列表、详情、chat、删除、通知均按本人放行 | API/前端 |
| S3 | 同一会话再次由他人认领：非 admin `404`、admin `409`，owner 不变；已认领本人重复认领 → 200 幂等且不重复审计；同一用户并发认领时后到者回读 owner 后仍得 200；并发条件更新只有一个成功 | 单元/API |
| S4 | admin 指定已存在且未吊销用户代认领 → 成功、审计 actor/role 正确、target 为目标用户，并给新属主写 `claim` 通知；指定不存在、已吊销用户或 `anonymous` → 404，owner 不变 | API |
| S5 | 非 admin 携带 `owner=他人` 认领 → 403；approver 同样；body 为空恒认领给自己 | API |
| S6 | 会话已 tombstone 或完全不存在 → 认领 404，tombstone 不复活；认领与删除并发时删除终局，幂等 200 回读也必须校验 deleted；删除后任何角色都不能恢复访问 | API |
| S7 | meta 缺失或 meta 为 anonymous 的混合存量会话，均归一化为最早非 anonymous 发言者 → 第三方读写/认领仍拒；本人照常访问；不进入匿名认领池 | 单元/API |
| S8 | 未认领匿名会话在 admin 全量列表中仍可见；认领后从 anonymous 归属切到新属主，旧属主列表不再出现 | API/前端 |
| S9 | 认领不修改消息 `user_id` 与 checkpointer thread；认证聊天继续原上下文；连接器入站注册也不再复用 anonymous 归属；删除仍执行完整 `_purge_session` 编排 | 集成 |
| S10 | `AUTH_ENABLED=false` 开放模式：无认领端点可用（401），列表/聊天/删除行为与升级前一致 | API |
| S11 | `tests/test_session_acl.py` 中 anonymous 放行断言改为拒绝/认领后放行；新增 `tests/test_session_claim_v062.py`；全量回归通过 | 回归 |
| S12 | 普通用户界面失败态：历史 403 显示认领按钮，401 不显示，404 清理本地指针；认领 `404/409` 均提示不可用并清理指针，不泄露所属用户名；切换身份沿用既有 `poc_session` 清理 | 前端 |
| S13 | 普通用户列表在存在大量他人/匿名会话时仍返回本人最近会话，`limit` 在归属过滤后生效；无消息空会话不出现在列表但仍可按 ID 认领 | API |
| S14 | 纯 anonymous 会话（全部 user 消息均为 anonymous）保持 anonymous 并可被认领；含任意非 anonymous user 消息的会话不得被普通用户认领 | 单元/API |
| S15 | admin 用 `owner=anonymous` + `offset` 可翻到超过单页的旧匿名会话并认领；普通用户传 `owner=anonymous` 看不到他人/匿名会话；管理台筛选、直接 ID 认领与目标用户二次确认可用 | API/前端 |

## 5. 实现与验证

- 实现：`server/sessions.py` 新增原子 `claim_session` 与归属归一化、列表按有效归属过滤；
  `server/routes/sessions.py` 收紧 ACL 并新增 claim 端点、匿名筛选与 offset；
  `server/routes/chat.py` 移除 anonymous 宽恕；SQLite/PostgreSQL 增加 owner 索引；
  `web/index.html` 增加认领入口与 403 自助认领；`web/console.html` 增加
  admin 代认领、仅看未认领与 offset 分页。
- 定向回归：`tests/test_session_claim_v062.py`、`tests/test_sessions.py`、
  `tests/test_session_acl.py`、`tests/test_console_ui.py` → **57 passed**。
- 生命周期/并发/PostgreSQL：`tests/test_session_lifecycle.py`、
  `tests/test_session_delete_concurrency.py`、`tests/test_state_db_postgres.py`
  → **32 passed, 7 skipped**。
- 评审补强：通知与 admin 查看审计改用 `resolve_owner` 有效归属；历史 404
  显示「会话不可用」；列表命名归属走 `session_meta(owner_id)` 索引分支。
- 定向回归（含 `tests/test_console_ui.py`）→ **59 passed**。
- 全量回归：`python -m pytest -q` → **2126 passed, 30 skipped, 4 warnings**
  （718.35s）。
- 真实浏览器验收：隔离库下完成普通用户自助认领、admin 代认领通知与匿名
  会话分页。
