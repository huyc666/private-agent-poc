# Spec — 控制台 UI 补齐四期（v0.34.0）

状态：**已实现（v1.1，实现 + 自动测试 + 人工验收已完成）**
目标版本：v0.34.0（基线 v0.33.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：`docs/specs/console-ui-v0.33.0.md` §8 未做项登记；用户指示（m07117）「继续前端」

## 1. 背景与目标

### 1.1 现状核实（v0.33.0）

v0.33.0 收尾时登记了三项「不是纯前端能补」的缺口，本期处理其中两项（第三项见 §1.3）：

| 能力 | 后端 | 控制台 |
| --- | --- | --- |
| 产出文件（`outputs/`） | 只有 `GET /api/files/{name:path}` 单文件下载，**无列表端点** | 无入口；模型产出的文件只能从聊天消息里的下载链接取，事后无法回看 |
| 流程草稿（`orchestration_drafts/`） | 只有 `GET /api/orchestration-drafts/{id}`、`POST .../confirm`、`POST .../discard`，**无列表端点** | 无入口；草稿 ID 只在生成草稿的那一轮对话里出现，过后找不回来 |

两处缺口同构：列表能力已在文件层/编排层实现（`_scope_files()` 上传清单、`list_orchestration_drafts()` 对话工具），只是没有 HTTP 面。

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 产出文件 | 只能靠历史对话里的链接下载，过期会话里找不回来；管理员无法盘点磁盘占用 | 页签列文件（名/大小/修改时间），可下载；`user` 只列本域，`approver`/`admin`/开放模式列全部域 |
| 流程草稿 | 只能凭 ID 取详情；不知道有哪些草稿、各自状态如何 | 页签列草稿（ID/定义名/属主/状态/创建时间/来源），点开看 YAML 与角色-工具矩阵，owner 可确认/丢弃 |

### 1.3 非目标（明确不做）

- **不做产出文件删除**：`outputs/` 没有删除端点，模型产出是交付物而非临时文件，本期不新增删除面。
- **不做包市场安装按钮**：安装走 `install_pack_from_market` 的 `interrupt` 审批，只能在图上下文（对话流）内执行，控制台直调会 fail-closed。
- **不做草稿新建/编辑**：草稿由「文档生成流程」工具产生（含哈希复校验与审批语义），控制台只做查看与终态处置。
- **不做 global 草稿的确认/丢弃**：两条路径都必须经审批，控制台不提供旁路；页面只显示「需在对话里走审批」的说明。
- **不改既有端点行为**：只新增两个只读列表端点，`GET /api/files/{name:path}`、草稿详情/确认/丢弃全部原样。

## 2. 总体设计

### 2.1 页签布局

```
用户与 Key 管理 | 审计日志 | 会话记录 | 用量报表 | 包管理 | 上传文件 | 产出文件 | 包市场 | 流程实例 | 流程草稿 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
                                                        └── 新增 ──┘                    └── 新增 ──┘
```

插入位置有语义：产出文件紧跟上传文件（都是「本机文件资产」，一个只读一个可删，对照着看）；流程草稿紧跟流程实例（草稿是实例的前置态）。

### 2.2 后端：`GET /api/outputs`

`server/routes/files.py` 新增，与 `uploads_list` 同构：

- 作用域：`scope = None if _global_file_view(request) else _user_scope(request)`，复用 `_scope_files(config.OUTPUTS_DIR, scope)`。
- 返回：`{"outputs": [{"name": "<域>/<文件名>", "size": int, "mtime": int(秒)}]}`；相对名恒为「<域>/<文件名>」（与 `uploads_list` 既有口径完全一致，本域视图同样带前缀），作用域差异只体现在**可见条目集合**上。
- `stat()` 失败（遍历与删除竞态）跳过该条。
- 只读：不写审计（下载动作本身已由 `GET /api/files/{name:path}` 记「文件下载」）。

### 2.3 后端：`GET /api/orchestration-drafts`

`server/orchestration.py` 新增 `list_drafts(identity: usage.Identity) -> list[dict]`，与对话工具 `list_orchestration_drafts()` 共用同一套作用域与过滤规则：

- `readable_all = identity.role in ("approver", "admin") or not auth.enabled()`；
- `scopes = _iter_draft_scopes(identity, readable_all=readable_all)`；
- 遍历 `sorted(_draft_dir(scope).glob("*.meta.json"))`，`_read_draft_meta()` 解析失败跳过；
- 非 `readable_all` 时按 `meta.get("owner") != identity.username` 跳过（与详情/丢弃侧同口径，避免列表泄露他人草稿存在性）。

每行字段（白名单，不整包透传 meta，与 `_DRAFT_DETAIL_FIELDS` 同取向）：

```
draft_id / owner / owner_role / scope / definition_name / definition_version
status / created_at / confirmed_at / discarded_at / source_path
is_global / can_confirm / can_discard
```

`can_confirm = is_owner and scope != "global" and status == "pending"`；`can_discard = is_owner and scope != "global" and status != "discarded"` —— 与 `get_draft_detail()` 完全同一判据，前端不自行推断权限。

按 `created_at` 倒序（无该字段的排最后），上限 200 条（超出只截断展示，不报错）。

端点 `server/routes/orchestration_drafts.py` 新增 `GET /api/orchestration-drafts` → `{"drafts": [...]}`，身份经既有 `_identity(request)` 构造（开放模式 open/admin 快照）。

### 2.4 前端：产出文件（`view-outputs`）

- 工具栏：刷新 + 计数（`共 N 个文件`）。
- 表列：文件名（`td.mono`，形如 `<域>/<文件名>`）/ 大小（`fmtSize`）/ 修改时间（`fmtTime`）/ 下载。
- 下载走既有 `GET /api/files/{name}`，`fetch` + `authHdr()` 取 blob 后 `<a download>` 触发（与审计导出同款，见 `#afExport`）——直接 `<a href>` 带不上 Bearer 头。
- 无删除按钮。foot-note 写明：产出文件由模型 `save_output_file` 落盘，只读；下载会计入审计「文件下载」。

### 2.5 前端：流程草稿（`view-drafts`）

- 工具栏：刷新 + 计数（`共 N 份草稿`）。
- 表列：草稿 ID（`td.mono`）/ 定义名 / 属主 / 状态（pill）/ 创建时间 / 操作（查看、确认、丢弃）。
- 状态 pill 映射：`pending` → `st-expired`（等待处置）、`confirmed` → `st-ok`、`discarded` → `st-revoked`（已作废）。
- 确认/丢弃按钮仅在服务端返回的 `can_confirm` / `can_discard` 为真时渲染；global 草稿渲染「需在对话里走审批」的说明。
- 查看：`GET /api/orchestration-drafts/{id}`，渲染到 `#draftDetail`：
  - 头部 `h3`（定义名 + 版本 + 状态）+「收起」（复用 `.detail-head`）。
  - 摘要行：属主 / 域 / 来源文档 / 角色数 / 工具引用数 / 节点数。
  - 角色-工具矩阵：每角色一行，角色名 + 工具名（`textContent`）。
  - YAML 原文：`<pre>` + `textContent`（用户/模型可控内容，禁止 innerHTML）。
  - `validation` 非 ok 时红字提示错误列表。
- 确认/丢弃都必须 `confirm()`，文案点明后果：确认后写入可用定义（个人域立即生效）；丢弃 pending 会删 YAML、confirmed 只清草稿资产（已启用定义不动）。

### 2.6 角色可见性

两个页签都不设 `data-admin-only` / `data-roles`，全角色可见；数据差异由服务端 ACL 表达：

| 角色 | 产出文件 | 流程草稿 |
| --- | --- | --- |
| admin | 全部域 | 全部域（他人草稿只读） |
| approver | 全部域（与 `_global_file_view` 同口径） | 全部域（他人草稿只读） |
| user | 仅本域 | 仅本人域内草稿（global 域草稿由审批人/管理员产生，普通用户不可见，与详情侧同口径） |

### 2.7 无障碍与安全约束

- 新 `.ctab` 带 `tabindex="0" role="button" aria-label`；新 `.table-wrap` 带 `tabindex="0" aria-label`（`tests/test_human_centered_ui.py` 自动守护）。
- 文件名、定义名、属主、来源路径全部用户可控：进 `innerHTML` 前过 `esc()`；YAML、工具名、错误列表一律 `textContent`。
- 下载路径逐段 `encodeURIComponent`（保留 `/`），与上传删除同款。
- 列表端点只读且无审计写入，不引入新的写面；401 统一回登录。

## 3. 测试与验收

后端（新增 `tests/test_outputs_drafts_api.py`）：

1. `GET /api/outputs`：`user` 只见本域；`approver` 见全部域且带前缀；匿名 401；返回字段名/大小/mtime 齐全。
2. `GET /api/orchestration-drafts`：`user` 只列本人草稿（他人草稿不出现）；`approver`/`admin` 列全部且 `can_confirm` 为假；owner 自己的 pending 草稿 `can_confirm`/`can_discard` 为真；global 草稿 `is_global` 真且两标志为假；匿名 401。
3. 字段白名单：响应不含 `target_path` 等内部字段。

前端（`tests/test_console_ui.py`）：

4. `PUBLIC_TABS` 扩到 7 项，两个新页签无 `data-admin-only`/`data-roles`，三属性齐全。
5. 端点与函数接线：`/api/outputs`、`/api/orchestration-drafts`、`/api/files/`、`/confirm`、`/discard`；`loadOutputs`/`renderOutputs`/`downloadOutput`/`loadDrafts`/`renderDrafts`/`showDraftDetail`/`confirmDraft`/`discardDraft`。
6. 草稿 YAML 与角色矩阵走 `textContent`；下载路径逐段编码。
7. 懒加载覆盖两个新视图。

人工验收：admin / approver / user 三身份登录 `/console`，核对两个页签的数据范围；owner 确认并丢弃一份测试草稿；下载一个产出文件。

## 8. 评审记录

- v1：新增两个只读列表端点（`GET /api/outputs`、`GET /api/orchestration-drafts`）+ 两个通用页签。列表字段走白名单，`can_confirm`/`can_discard` 由服务端判定，前端不推断权限；global 草稿只展示不处置，避免绕开审批。
- v1.1（实现期核实，两处口径修正）：
  - **相对名口径**：§2.2 初稿写「本域视图不带前缀」，与实现不符。已改为「相对名恒为 `<域>/<文件名>`」——`uploads_list` 既有行为就是这样，产出文件沿用同一口径，作用域差异只体现在可见条目集合上。前端 `outputPath()` 逐段 `encodeURIComponent` 后直接拼到 `/api/files/` 也能工作，因为 `GET /api/files/{name:path}` 本来就走「域/文件名」的解析。
  - **草稿详情字段全覆盖**：`_draft_detail_payload()` 返回 `_DRAFT_DETAIL_FIELDS` + `yaml` + `role_tools` + `role_count`/`tool_ref_count`/`step_count`，`get_draft_detail()` 再补 `is_global`/`can_confirm`/`can_discard`；前端 `renderDraftDetail()` 用到的键全部对得上，无需兜底分支。
- 验收结果：后端 9 例（`tests/test_outputs_drafts_api.py`）+ 前端 3 例（`tests/test_console_ui.py`，`PUBLIC_TABS` 5→7）；`pytest tests/test_console_ui.py tests/test_human_centered_ui.py` → 27 passed。
