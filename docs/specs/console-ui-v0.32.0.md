# Spec — 控制台 UI 补齐二期（v0.32.0）

状态：**已实现（v1.1，实现 + 自动测试 + 真实浏览器三身份验收已完成）**
目标版本：v0.32.0（基线 v0.31.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：`docs/HANDOFF.md` §6 第 1 项「继续前端」；用户指示（m05223）「下一步做控制台UI补齐」、（m05226）「继续前端」

## 1. 背景与目标

### 1.1 现状核实（v0.31.0）

v0.31.0 把连接器 / 沙箱 / 系统日志 / 生产自检四个**运维**页签接进了控制台，但平台上另有三个能力面只有后端端点、没有界面入口：

| 能力 | 后端 | 控制台 |
| --- | --- | --- |
| 用量计量（P2） | `GET /api/usage`、`GET /api/usage/departments`、`GET /api/usage/departments.csv` | 无入口（只能看 `usage.db` 或聊天页底部小面板） |
| 包市场（7.3，v0.25.0） | `GET /api/pack-market/index`、`GET /api/pack-market/files/{zip}` | 无入口 |
| 流程实例 / 人工待办（P4） | `GET /api/workflow-tasks/pending`、`GET /api/workflow-tasks/instances`、`POST /{task_id}/complete` | 无入口（只能在对话流里处理待办） |

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 用量 | 只有聊天页底部的个人小面板 | 独立页签：总量卡 + 按用户表 + 按部门表（管理角色）+ CSV 导出 |
| 包市场 | 只能 curl 索引 | 页签内浏览索引（名称/版本/描述/大小/SHA-256）并按需下载 zip |
| 流程实例 | 只能在对话流里看待办 | 页签内看我的待办（可直接同意/驳回/提交完成）+ 实例列表 + 节点时间线详情 |

### 1.3 非目标（明确不做）

- 不改后端：三个页签全部复用既有端点，`server/` 零改动。
- 包市场只做**浏览与取包**，不做安装/卸载/签名校验操作（安装仍走对话内 `install_pack_from_market` 审批链）。
- 不做图表（折线/饼图）：用量以数值卡与表格呈现，避免为一张图引入前端依赖。
- 不做实时刷新（WebSocket / SSE）：刷新是显式动作，沿用工具栏按钮。
- 不做跨页面的用量钻取（点用户跳会话列表等）。

## 2. 总体设计

### 2.1 页签布局

```
用户与 Key 管理 | 审计日志 | 用量报表 | 包管理 | 包市场 | 流程实例 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
                              └────────────── 本次新增（通用页签，不设 data-admin-only）──────────────┘
```

插入位置有语义：用量在审计之后（都是「看历史」），包市场紧跟包管理（「看本地」→「看市场」），流程实例在连接器之前（业务面在前，运维面在后）。

### 2.2 用量报表（`view-usage`）

- 工具栏：时间范围（全部 / 近 7 / 30 / 90 天）、刷新、导出部门 CSV、右侧计数（`近 N 天 · M 个用户`）。
- 汇总卡 5 张：调用次数 / 输入 tokens / 输出 tokens / 总 tokens / 折算金额（元）。金额说明「未配单价的调用不计入」。
- 「按用户」表：用户 / 调用次数 / 输入 / 输出 / 总 tokens / 总金额。
- 「按部门」表：同列，部门为空显示「未分配」。
- **角色差异由服务端判据表达**：`GET /api/usage` 对 `role=user` 强制 `user_id=本人`；`GET /api/usage/departments` 对 `role=user` 返回 403。前端只在 `dept.ok` 为真时渲染部门块与导出按钮，403 时整块 `display:none`——不在前端猜角色。
- CSV 导出走 `fetch` + `blob` + `<a download>`（带 Bearer 头），文件名 `usage-departments-YYYYMMDD.csv`，服务端已带 UTF-8 BOM。

### 2.3 包市场（`view-market`）

- 表格列：包名 / 版本 / 描述 / 大小 / SHA-256（前 12 位 + title 全文）/ 下载。
- `sha256_status === 'mismatch'` 的条目：包名旁挂「校验失败」pill，版本与描述由服务端置空，下载位替换为「校验失败，禁止下载」——不给按钮，避免点出一个坏包。
- 下载：事件委托 + `fetch('/api/pack-market/files/' + encodeURIComponent(zip))`，成功后 `blob` 下载，失败 `toast('下载失败（无权限或文件已移除）')`；请求期间按钮 `disabled`。
- 空态：提示把带 `.sha256` 旁车的 zip 放进 `data/packs_market` 后刷新。

### 2.4 流程实例（`view-instances`）

- 「我的待办」表：流程 / 节点 / 说明 / 创建时间 / 归属 / 操作。只有 `task.assigned` 为真才渲染同意 / 驳回 / 提交完成三个按钮，非本人显示「非本人任务」（admin 能看到全部待办，但不代签）。
- 「实例列表」表：实例 / 定义 / 状态 / 发起人（含部门）/ 进度（`已完成节点/总节点`）/ 开始 / 结束 / 查看。
- 详情：点「查看」调 `GET /api/workflow-tasks/instances/{id}`，渲染 `details.flow-card` + `ol.flow-steps`，每个节点带状态点、`step_index. description`、状态 pill、角色 / 处理人 / 候选人 / 决定 / 更新时间、`step.detail`；实例级 `error` 单独一行。
- **详情一律用 DOM API + `textContent`**：节点说明、处理人、错误文本都来自流程定义与用户输入，不能走 `innerHTML`。
- 写操作前 `confirm()`；`POST /api/workflow-tasks/{task_id}/complete` body `{action, comment:"", attachments:[]}`，成功后 `toast` 并重载列表。
- 开放模式：`/api/workflow-tasks/pending` 返回 400，前端 `toast('开放模式无用户体系，人工任务不可用')` 并停止。

### 2.5 角色可见性（顺带修一个旧 bug）

v0.31.0 的可见性规则是「没有 `data-admin-only` 即对所有角色可见」。v0.32.0 新增三个通用页签后，这条反推失效：审批页签原本靠 `data-admin-only="1"` 被隐藏，approver 其实**看不到审批页签**（只能靠默认落地页进入）。

改为支持显式角色声明：

```js
const roles = (t.dataset.roles || '').split(',').filter(Boolean);
const allowed = roles.length
  ? roles.includes(me.role)
  : (isAdmin || !t.dataset.adminOnly
     || (isUser && t.dataset.view === 'view-memories'));
```

审批页签改为 `data-roles="admin,approver"`，去掉 `data-admin-only`。最终可见性：

| 角色 | 可见页签 |
| --- | --- |
| admin | 全部 12 个 |
| approver | 用量报表 / 包市场 / 流程实例 / 审批 / 记忆管理 |
| user | 用量报表 / 包市场 / 流程实例 / 记忆管理 |

### 2.6 无障碍与安全约束

- 新 `.ctab` 均带 `tabindex="0" role="button" aria-label`；新 `.table-wrap` 均带 `tabindex="0" aria-label`（`tests/test_human_centered_ui.py` 自动守护）。
- 服务端字符串进 `innerHTML` 前过 `esc()`；流程详情改用 `textContent`，双保险。
- 写操作走 `api()` 封装（Bearer + `X-Requested-With`），401 统一回登录。
- 页面零外部依赖，样式复用 `/tokens.css` 变量。

## 3. 测试与验收

`tests/test_console_ui.py` 新增 5 例（原 7 例保留，合计 12 例；与 `test_human_centered_ui.py` 合计 21 例）：

1. `test_public_tabs_are_visible_to_every_role`：三个新页签存在、无 `data-admin-only` / `data-roles`、三属性齐全；审批页签为 `data-roles="admin,approver"` 且无 `data-admin-only`。
2. `test_v032_views_and_endpoints_are_wired`：三个视图容器存在；8 个端点字符串与 9 个函数名存在。
3. `test_v032_usage_export_and_dept_block_are_role_aware`：部门块与导出按钮存在，403 分支的隐藏语句在脚本里，导出文件名取 `Content-Disposition`（避免 `toISOString()` 的 UTC 跨日偏差）。
4. `test_v032_market_hides_download_when_digest_mismatch`：摘要不符时不渲染下载按钮。
5. `test_v032_flow_card_uses_text_content_not_inner_html`：详情三处走 `textContent`，写操作带 `confirm()`。

`test_switch_tab_lazy_loads_new_views` 扩展为覆盖 v0.31.0 + v0.32.0 全部七个懒加载页签。

人工验收：admin / approver / user 三种身份登录 `/console` 核对页签集合；用量页按用户与部门数据与 `python -c` 直查一致；包市场空态正常；流程实例列表与详情卡可展开。

## 8. 评审记录

- v1（初稿 + 实现）：新增三个通用页签，`server/` 零改动；审批页签改为 `data-roles` 显式声明，修掉 approver 看不到审批页签的旧 bug；流程详情改用 DOM API 拼装以防 XSS；包市场对摘要不符条目禁用下载。
- v1.1（验收）：Playwright + `pap_token` cookie 三身份实测，页签集合与 §2.5 表一致；`user` 请求 `/api/usage/departments` 的 403 是预期行为且页面已隐藏部门块与导出按钮。发现并修掉一处时区缺陷：CSV 导出原用 `new Date().toISOString()` 生成文件名，在北京时间 00:00–08:00 会落到前一天，改为优先取服务端 `Content-Disposition` 的文件名（服务端用本地时区日期）。
