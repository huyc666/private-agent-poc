# Spec — 控制台 UI 补齐（v0.31.0）

状态：**已实现（v1.1，实现 + 自动测试 + 浏览器人工验收已完成）**
目标版本：v0.31.0（基线 v0.30.0）
流程档位：生产化加固（规模 M，无 PLAN 序号）
出处：`docs/HANDOFF.md` §1「下一步方向」第 2 项；用户指示（m03971）「下一步做控制台UI补齐」

## 1. 背景与目标

### 1.1 现状核实（v0.30.0）

| 能力 | 后端 | 控制台 |
| --- | --- | --- |
| 企业连接器（v0.26.0） | `GET /api/connectors` | 无入口 |
| 沙箱镜像自动构建（v0.28.0） | `POST /api/admin/sandbox/rebuild` | 无入口 |
| 系统错误日志（v0.29.0） | `GET /api/admin/logs` | 无入口（只能 curl / CLI） |
| 生产就绪自检（v0.30.0） | `POST /api/admin/preflight` | 无入口（只能 CLI） |

控制台 `web/console.html` 现有 5 个页签：用户与 Key 管理 / 审计日志 / 包管理 / 审批 / 记忆管理。v0.26–v0.30 新增的四项能力全部只能通过命令行或 HTTP 直接调用，FDE 现场运维需要手抄 curl 命令。

### 1.2 与目标的差距

| 能力 | 现状 | 目标 |
| --- | --- | --- |
| 连接器 | 只能读 `connectors/*.json` 或 curl | 页签内查看注册表全量、启用状态、入站开关、RBAC 与工具清单 |
| 沙箱 | 只能 curl rebuild | 页签内看到执行模式 / 自动构建开关，预演依赖与重建镜像（二次确认） |
| 日志 | 只能 curl 或翻文件 | 页签内按级别 / 关键字 / 时间过滤 + 分页，含 traceback |
| 自检 | 只能跑 CLI | 页签内一键运行（可跳过网络），按组展示 34 项结果与修复提示 |

### 1.3 非目标（明确不做）

- 不做连接器 JSON 在线编辑器：注册表仍以文件为唯一写入点（改文件后热加载），避免把「写配置」变成需要事务与校验的第二条路径。
- 不做日志外送（ELK/Loki）配置界面。
- 不做沙箱镜像内模块明细的在线编辑；依赖仍由 `pack.yaml` 的 `requires_modules` 声明。
- 不新增任何后端端点，不改后端行为；本次只补前端与测试。
- 不做实时日志 tail（轮询流式）；查询是显式动作。

## 2. 总体设计

### 2.1 页签布局

```
用户与 Key 管理 | 审计日志 | 包管理 | 连接器 | 沙箱 | 系统日志 | 生产自检 | 审批 | 记忆管理
                                    └────── 本次新增（均 data-admin-only="1"）──────┘
```

新增页签插在「包管理」之后、「审批」之前：左侧是「看现状」（用户/审计/包/连接器/沙箱），中间是「排障与上线」（日志/自检），右侧是「处置」（审批/记忆）。

### 2.2 连接器页签（`view-connectors`）

数据源 `GET /api/connectors`（普通登录用户可读，页面仍按 admin 展示）。工具栏显示全局开关（`CONNECTORS_ENABLED`）与刷新按钮。

表格列：名称 / 类型（`http` 或 `mcp`）/ 状态（启用·停用）/ 入站（开·关）/ 工具 / 可用角色 · 部门 / 描述。

只读。底部说明：注册表是 `connectors/<name>.json`，改 `enabled` 后下一轮对话热加载。

### 2.3 沙箱页签（`view-sandbox`）

顶部状态卡取 `/api/health` 的 `custom_tools_exec` 与 `sandbox_auto_build`（控制台本来每 5 秒轮询 health，复用同一份数据，不再发额外请求）。执行模式文案：

| 值 | 文案 |
| --- | --- |
| `local` | 主进程直跑（无隔离） |
| `sandbox` | 沙箱容器（已隔离） |
| `sandbox-down` | 沙箱不可达（工具不可用） |
| `auto` | 自动（沙箱优先，不可达回退主进程） |

两个动作按钮：

- **预演依赖** → `POST /api/admin/sandbox/rebuild` `{dry_run:true,recreate:true}`，只汇总并写 `sandbox/requirements.pack.txt`。
- **重建镜像** → 同端点 `dry_run:false`，先弹 `confirm()` 明确「会重建镜像并重启 `poc-sandbox` 容器，期间工具调用短暂中断」。

结果区：状态文案（成功绿色 / 失败红色条）、镜像名与清单路径、依赖表（模块 → 声明它的包）、`output` 放 `<pre>` 并限高滚动。

### 2.4 系统日志页签（`view-logs`）

过滤器：级别（全部 / INFO / WARNING / ERROR / CRITICAL，语义是「最低级别」）、关键字、起始时间、结束时间（`datetime-local`，转 epoch 毫秒）。分页固定 `size=50`，上一页/下一页。

表格列：时间 / 级别 / logger / request_id / 消息。消息用 `white-space: pre-wrap` 展示 traceback 换行，`max-height` 限高内部滚动，避免一条栈把整页撑开。底部显示命中的日志文件与大小。

### 2.5 生产自检页签（`view-preflight`）

工具栏：「运行自检」按钮 + 「跳过网络」复选框（默认不勾）。结果：

- 汇总区四个 pill：通过 / 警告 / 失败 / 跳过，外加耗时。
- 表格按 `group` 分组（组标题行），每行：状态 / 检查项标题 / 详情 / 修复提示。
- `ok=false` 时顶部出现红色横幅，写明失败条数。

自检不自动运行：含网络探测（单次 2 秒超时），必须由用户显式触发。

### 2.6 无障碍与安全约束

- 每个新 `.ctab` 必须带 `tabindex="0" role="button" aria-label`；每个新 `.table-wrap` 必须带 `tabindex="0" aria-label`（`tests/test_human_centered_ui.py` 已守护）。
- 所有服务端字符串插入 `innerHTML` 前必须过 `esc()`。
- 写操作走 `api()` 封装（自动带 Bearer + `X-Requested-With`），401 统一回登录，403 提示无权限。
- 页面零外部依赖：样式内联或复用 `/tokens.css`，脚本内联。

## 3. 测试与验收

新增 `tests/test_console_ui.py`（复用 `test_human_centered_ui.py` 的 `HTMLParser` 手法）：

1. 四个新页签存在，`data-view` 分别为 `view-connectors` / `view-sandbox` / `view-logs` / `view-preflight`，且均为 `data-admin-only="1"`。
2. 四个新视图容器存在，且各自包含至少一个 `table-wrap`（沙箱页允许无表格时也必须带 aria-label）。
3. 所有 `.ctab` / `.table-wrap` 三属性齐全（既有断言已覆盖，新增元素自动纳入）。
4. 关键端点字符串存在于脚本：`/api/connectors`、`/api/admin/sandbox/rebuild`、`/api/admin/logs`、`/api/admin/preflight`。
5. 关键函数存在：`loadConnectors`、`runSandboxRebuild`、`loadLogs`、`runPreflight`，且 `switchTab` 内对新页签有懒加载分支。

人工验收：

1. admin 登录 `/console`，四个新页签可切换，内容与 curl 结果一致。
2. 沙箱页「预演依赖」返回依赖表；「重建镜像」有二次确认（不在验收中真跑构建）。
3. 日志页按 `ERROR` 过滤能查到历史错误并展开 traceback；分页可翻页。
4. 自检页运行后 counts 与 `python tools/preflight.py --json` 一致。

## 8. 评审记录

- v1（初稿）：新增四个只读/低频写页签，不改后端；沙箱重建保留二次确认；自检不自动运行。
- v1.1（实现期）：
  - **`total` 语义已核实**：`server/errorlog.py:335` 的 `total = len(matched)` 是过滤后的真实命中数（不是本页条数），前端 `Math.ceil(total / size)` 翻页与「上一页/下一页」禁用态因此正确，无需改为 `has_more`。
  - **不新增后端**：四项能力全部复用 v0.26–v0.30 已交付端点，`server/` 零改动（`git diff --stat` 只含 `web/console.html` 与文档）。
  - **沙箱重建只验确认框**：人工验收点「重建镜像」只断言 `confirm()` 弹出并 `dismiss()`，不真跑 `docker compose build`，避免验收动作改变本机镜像状态。
  - **AX 映射噪声**：浏览器无障碍树把 `.ctab` 报成 `checkbox`（`role="button"` 的 AX 映射），属工具表现，不是实现缺陷；点击行为与键盘可达性正常。
  - **懒加载**：四个页签在首次 `switchTab` 时才请求，避免控制台首页多发 4 个请求；沙箱页状态行复用既有 5s `/api/health` 轮询（新增 `lastHealth` 缓存），不额外发请求。
  - 自动测试 7 例全绿（`tests/test_console_ui.py`），与 `tests/test_human_centered_ui.py` 合计 16 例。
