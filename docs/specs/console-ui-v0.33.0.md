# Spec — 控制台 UI 补齐三期（v0.33.0）

状态：**已实现（v1，实现 + 自动测试 + 真实浏览器三身份验收已完成）**
目标版本：v0.33.0（基线 v0.32.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：`docs/HANDOFF.md` §8 第 1 项「继续前端」；用户指示（m06564）「下一步做控制台UI补齐」、（m06567）「继续前端」

## 1. 背景与目标

### 1.1 现状核实（v0.32.0）

控制台已有 12 个页签，但两个「用户自己会产生数据」的能力面仍只有后端端点，没有界面入口：

| 能力 | 后端 | 控制台 |
| --- | --- | --- |
| 会话记录（对话历史） | `GET /api/sessions`、`GET /api/sessions/{id}/history`、`DELETE /api/sessions/{id}` | 无入口（只能在聊天页侧栏看到自己的最近会话，且不能看别人的） |
| 上传文件 | `GET /api/uploads`、`DELETE /api/uploads/{name:path}` | 无入口（只能通过聊天页附件按钮上传，上传后看不到清单） |

其余候选均**不具备纯前端条件**，本期不做（见 §1.3）。

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 会话记录 | 聊天页只能看自己最近 20 个会话的标题，无法回看内容、无法删除 | 页签内列会话（ID/属主/消息数/最后活跃/首条消息），点开看完整消息（含知识库出处），可删除 |
| 上传文件 | 上传后无任何回看入口，占用空间也无法清理 | 页签内列文件（名/大小/修改时间），可删除 |

### 1.3 非目标（明确不做）

- **不改后端**：两个页签全部复用既有端点，`server/` 零改动。
- **不做产出文件（`outputs/`）页签**：只有 `GET /api/files/{name:path}` 单文件下载，**没有列表端点**，做界面必须先加 `GET /api/outputs`。留待后续（§8 记录）。
- **不做流程草稿页签**：`GET /api/orchestration-drafts/{id}` 只能按 ID 取，无列表端点。
- **不做包市场安装按钮**：安装走 `install_pack_from_market` 的 `interrupt` 审批，只能在图上下文（对话流）里执行。
- **不做上传入口**：本页签只做清单与删除；上传仍走聊天页附件按钮（raw body 端点，需文件选择器与进度反馈，另立一期）。
- **不做上传件下载**：平台没有 uploads 的下载端点（设计取向：文件通过对话让模型读取），页签必须把这一点写进 foot-note，避免用户以为坏了。
- **不做会话续聊**：页签只读回放；接续对话在聊天页进行。

## 2. 总体设计

### 2.1 页签布局

```
用户与 Key 管理 | 审计日志 | 会话记录 | 用量报表 | 包管理 | 上传文件 | 包市场 | 流程实例 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
                            └─── 本次新增（通用页签，不设 data-admin-only）───┘
```

插入位置有语义：会话记录紧跟审计日志（都是「看历史」，且会话是最常查的历史），上传文件紧跟包管理（都是「看本机文件资产」）。

### 2.2 会话记录（`view-sessions`）

- 工具栏：刷新 + 计数（`共 N 个会话（单次上限 200）`）。
- 表列：会话 ID（`td.mono`）/ 属主 / 消息数 / 最后活跃 / 首条消息（`td.detail-cell`，`title` 存全文）/ 操作（查看、删除）。
- 列表：`GET /api/sessions?limit=200`。服务端已按角色裁剪：`user`/`approver` 只列本人，`admin` 列全部。
- 查看：`GET /api/sessions/{id}/history?limit=100`，渲染到 `#sessionDetail`：
  - 头部 `h3`（会话 ID + 消息条数）+ 「收起」按钮（复用 `.detail-head`）。
  - 每条消息一个 `.msg-row`，带角色 pill（user=「用户」/ assistant=「助手」/ 其他原样）、`fmtTime(ts)`、正文（`textContent`，`white-space: pre-wrap`）。
  - assistant 消息若有 `citations`，在正文下列出来源（`doc` + `heading`，`a`–`b` 行），不生成跳转链接（控制台没有知识库原文视图）。
- 删除：`DELETE /api/sessions/{id}`，**必须先 `confirm()`**，文案点明不可逆与覆盖范围（消息、模型上下文、挂起审批）。
- **隐私提示**：admin 查看他人会话时服务端会写通知 + 审计（`admin_view_session`），页头 `p` 与 foot-note 都要写明「管理员查看他人会话会被记录」。

### 2.3 上传文件（`view-uploads`）

- 工具栏：刷新 + 计数（`共 N 个文件`）。
- 表列：文件名（`td.mono`，全局视图下带 `<域>/` 前缀）/ 大小（`fmtSize`）/ 修改时间（`fmtTime`，秒级）/ 操作（删除）。
- 列表：`GET /api/uploads`。`user` 角色只列本域，`approver`/`admin`/开放模式列全部域。
- 删除：`DELETE /api/uploads/{name}`（`encodeURIComponent` 逐段编码，保留 `/`），`confirm()` 后执行。
- foot-note 必须写明：**平台不提供上传件的 HTTP 下载**；需要处理文件时在对话里让模型读取；只有模型产出的文件可在聊天页下载。

### 2.4 角色可见性

两个页签都**不设** `data-admin-only` / `data-roles`，所有角色可见；数据差异由服务端 ACL 表达：

| 角色 | 会话记录 | 上传文件 |
| --- | --- | --- |
| admin | 全部会话（查看他人会话会写通知 + 审计） | 全部域 |
| approver | 仅本人会话 | 全部域（与 `_global_file_view` 同口径） |
| user | 仅本人会话 | 仅本域 |

### 2.5 无障碍与安全约束

- 新 `.ctab` 带 `tabindex="0" role="button" aria-label`；新 `.table-wrap` 带 `tabindex="0" aria-label`（`tests/test_human_centered_ui.py` 自动守护）。
- 会话正文、文件名、首条消息全部用户可控：进 `innerHTML` 前过 `esc()`，消息正文用 `textContent`。
- 删除是不可逆操作，`confirm()` 文案必须写清后果；401 统一回登录（`apiKey=''; showLogin(...)`）。
- 页面零外部依赖，样式复用 `/tokens.css` 变量。

## 3. 测试与验收

`tests/test_console_ui.py` 新增 4 例（原 12 例保留，合计 16 例）：

1. `PUBLIC_TABS` 扩到 5 个（用量 / 上传文件 / 包市场 / 流程实例 / 会话记录），断言无 `data-admin-only`、无 `data-roles`、三属性齐全。
2. `test_v033_views_and_endpoints_are_wired`：两个视图容器存在；`/api/sessions`、`/api/sessions/`、`/api/uploads` 端点与 `loadSessions`/`renderSessions`/`showSessionDetail`/`deleteSession`/`loadUploads`/`renderUploads`/`deleteUpload` 函数存在。
3. `test_v033_session_delete_is_irreversible_and_audited`：删除走 `confirm(` 且文案含「无法恢复」/「挂起审批」；页头与 foot-note 含「会被记录」。
4. `test_v033_uploads_have_no_download_affordance`：页面不含 uploads 下载链接；foot-note 含「不提供」「下载」；会话正文用 `textContent`。

`test_switch_tab_lazy_loads_new_views` 扩展为覆盖全部九个懒加载页签。

人工验收：admin / approver / user 三身份登录 `/console` 核对页签集合与数据范围；admin 打开他人会话后确认通知与审计落库；删除一个测试会话与一个测试上传文件。

## 8. 评审记录

- v1（初稿 + 实现）：新增两个通用页签，`server/` 零改动；会话删除按不可逆治理动作处理（`confirm()` + 明确后果）；上传页签显式声明「无下载端点」，避免把平台设计取向误报成缺陷。
- 实现期无设计变更：按本 spec 原样落地。两处细节补充——`uploadPath()` 逐段 `encodeURIComponent` 以保留路径分隔符；`PUBLIC_TABS` 由 3 项扩到 5 项（会话记录、上传文件与 v0.32.0 三项合并断言）。
- 未做项登记：产出文件页签需新增 `GET /api/outputs` 列表端点；流程草稿页签需新增列表端点；包市场安装按钮需图上下文审批——三项都不是纯前端能补的，留给后续后端小改动。
