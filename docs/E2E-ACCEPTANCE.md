# 真实浏览器端到端验收清单（E2E Acceptance）

来源：docs/PLAN.md 后续轮次待办 #5（AC11，部署期人工验收项，测试框架无法替代）；
docs/specs/security-hardening-v0.17.37.md（AC11 定义）；
docs/reviews/2026-11-01-v0.17.37-architecture-rereview.md §3（人工 E2E 须执行并留证）。

范围（限 AC11 原文，用户裁决 2026-11-03）：① 登录/登出/会话恢复；
② HttpOnly 凭据不可读；③ 恶意 docx 渲染无脚本执行；④ mock 演示流审批 UI
出现与决议后恢复执行。**Secure Cookie 链路为部署期（HTTPS 前置）待验项，
本机 localhost 无法验证，不得标记为通过。**

## 一、前置条件与启动

```powershell
# 1. 建验收用户（审批职责分离：发起人与决议人不得为同一人，v0.17.41）
.venv\Scripts\python.exe tools\manage_users.py list
.venv\Scripts\python.exe tools\manage_users.py add e2eapprover --role approver
#   ↑ 打印一次性 pak- Key，立即保存（控制台「用 Key 进入」用）
.venv\Scripts\python.exe tools\manage_users.py passwd admin --password "<测试口令>"
.venv\Scripts\python.exe tools\manage_users.py passwd e2eapprover --password "<测试口令>"

# 2. 投放恶意 docx（验收后删除）：kb/hr/evil-e2e.docx，正文含
#    <img src=x onerror=alert(1)> 等标签字面量（构造脚本见 tests/test_kb_source_xss.py
#    的 _mk_evil_docx；kb/hr 由 kb-demo 包声明，admin 或 hr 部门账号可见）

# 3. 启动（Mock 演示模式 + 强制认证；PowerShell 环境变量优先于 .env）
$env:MOCK_LLM="true"; $env:AUTH_ENABLED="true"
.venv\Scripts\python.exe server\main.py --port 7100
```

预期启动日志含 `AUTH_COOKIE_SECURE=false` 的 HTTPS WARNING（本地 HTTP 属预期，
不阻断）。访问入口：聊天页 http://127.0.0.1:7100/ ，控制台
http://127.0.0.1:7100/console 。

## 二、分链路步骤表

### E2E-1 登录 / 登出 / 会话恢复（Cookie 迁移全流程）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. 未登录访问 `/` | 出现登录遮罩，API 返回 401 | | |
| 2. 账号密码登录 admin | 登录成功进入聊天页；响应 `Set-Cookie: pap_token=...; HttpOnly; SameSite=Lax` | | |
| 3. 发一条消息再刷新页面 | 会话仍在（Cookie 会话恢复），无需重新登录 | | |
| 4. 点击登出 | 返回登录遮罩；`Set-Cookie` Max-Age=0；刷新后仍须登录 | | |

### E2E-2 HttpOnly 凭据不可读（AC11 核心）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. 登录后 DevTools Console 执行 `document.cookie` | 输出中**无** `pap_token` | | |
| 2. DevTools → Application → Cookies | 可见 `pap_token` 条目且 **HttpOnly 列勾选**（HttpOnly 含义：JS 不可读，非 DevTools 不可见条目本身） | | |
| 3. 页面 JS 全局搜索 localStorage | 无 `pat-` 令牌残留（v0.17.37 起登录态不落 localStorage） | | |

### E2E-3 恶意 docx 渲染无脚本执行（AC11 核心）

前置：登录态下打开
`/api/kb/source?kb=hr&doc=evil-e2e.docx&kind=para&a=1&b=99`。

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. 打开原文页，全程监听 dialog/console/pageerror | 无 alert/confirm 弹窗；无注入脚本产生的 pageerror | | |
| 2. 检查渲染 DOM | 攻击载荷以**转义文本**可见（如 `<img src=x onerror=alert(1)>` 显示为文字），DOM 中不存在对应 `<img>`/`<script>` 节点 | | |
| 3. 检查响应头 | 渲染页带 `Content-Security-Policy`（nonce 版）与 `X-Frame-Options` | | |

### E2E-4 mock 演示流审批 UI 链路（中断 → 决议 → 恢复）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. admin 聊天页发送「创建一个领域包」 | 流式回复中出现审批卡片（approval_required，含审批单号），流挂起等待决议 | | |
| 2. 另开控制台标签页，用 e2eapprover 的 pak- Key「用 Key 进入」→ 审批面板 | 可见该 pending 审批单（发起人 admin） | | |
| 3. e2eapprover 在面板批准 | 决议成功（职责分离：决议人 ≠ 发起人，不自批） | | |
| 4. 回到聊天标签页 | 流恢复执行，输出「审批已通过」与执行结果，done 事件收尾 | | |
| 5. 对照：admin 尝试决议本人发起的审批单 | 被拒（forbidden，v0.17.41 自批分离） | | |

### E2E-5 部署期待验项（本机不可验，HTTPS 前置部署时执行）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. HTTPS 前置（反向代理终止 TLS）+ `AUTH_COOKIE_SECURE=true` 部署 | 登录响应 `Set-Cookie` 含 `Secure`；浏览器仅在 HTTPS 回传 Cookie | — | **部署期待验** |
| 2. HTTP 直连绕过代理访问 | Cookie 不回传，会话失效 | — | **部署期待验** |

### E2E-6 用户记忆链路（v0.20.0，记忆管理）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. 普通用户登录，对话发送「记住我偏好中文回复」 | 模型调用 save_memory 确认已记住 | | |
| 2. 控制台 → 记忆管理页签 | 可见刚创建的记忆条目（分类/内容/过期时间） | | |
| 3. 编辑内容并保存、再删除 | 操作即时生效 | | |
| 4. 新开会话 | 模型开场即知用户偏好（记忆已注入系统提示） | | |
| 5. 另一普通用户登录控制台 | 看不到他人记忆（按用户隔离） | | |

### E2E-7 管理操作通知链路（v0.22.0，隐私合规）

| 步骤 | 预期 | 实际 | 结论 |
|---|---|---|---|
| 1. 普通用户创建会话并留一句消息 | 会话已记录 | | |
| 2. admin 账号在控制台/会话记录中打开该会话 | 查看成功（管理全局视图） | | |
| 3. 普通用户重新打开该会话 | 对话底部出现「管理员操作提醒」横幅（含操作人/时间），确认后消除 | | |
| 4. 审计日志查询 | 存在 admin_view_session 记录 | | |

## 三、留证要求

- 每条链路至少一张关键截图（登录后 Cookie 面板 / 恶意文档渲染页 / 审批卡片与
  面板决议），截图**不入 git**，存仓库外目录并在下方执行记录中登记位置。
- 结论只写「通过 / 未通过（原因）/ 未验证（原因）」，不得编造。
- 部署期待验项（E2E-5）在 HTTPS 部署后补验并回填。

## 四、本轮执行记录

### 2026-11-03 本机执行（v0.17.43，验收人：Trae Agent 驱动真实浏览器）

环境：Windows 本机 + 内嵌 Chromium 浏览器；`MOCK_LLM=true AUTH_ENABLED=true`，
端口 7100；验收账号 e2e-admin（admin，Cookie 登录）/ e2e-approver（approver，
控制台 pak- Key 进入，职责分离）。恶意文档 kb/hr/evil-e2e.docx（正文含
`<img src=x onerror=alert(1)>`、`<script>alert(2)</script>` 字面量），验收后已删除。

| 链路 | 结论 | 关键观测 |
|---|---|---|
| E2E-1 登录/恢复/登出 | **通过** | 未登录出遮罩且 `/api/usage` 401；登录 200，`Set-Cookie: pap_token=pat-…; HttpOnly; Max-Age=43200; Path=/; SameSite=lax`；发消息后刷新页面会话恢复（遮罩关闭、历史 2 条）；登出后刷新仍须登录（Cookie 服务端失效） |
| E2E-2 HttpOnly 不可读 | **通过** | 登录态下 `document.cookie` 为空串（无 pap_token）；localStorage 仅 `poc_session`（8 位会话 ID，非令牌）；Set-Cookie 头实测含 HttpOnly。DevTools Application 面板项未单独截图（自动化工具无法操作 DevTools 面板），由响应头 + JS 不可读两项功能证据佐证 |
| E2E-3 恶意 docx 无脚本执行 | **通过** | 原文页正常加载（无 alert 阻塞、无注入相关 console/pageerror）；DOM 中无 `<img>`/注入节点，攻击载荷以转义文本显示；响应头实测 `Content-Security-Policy: default-src 'none'; script-src 'self' 'nonce-…'` + `X-Frame-Options: SAMEORIGIN`；服务端日志含 `/api/kb/sanitize` 200（消毒通道生效） |
| E2E-4 审批 UI 链路 | **通过** | 「创建一个领域包」触发审批卡片（approval_required，create_pack）；admin 点本人审批单「批准」被 403 forbidden（自批分离，服务器日志 `POST /api/approve 403`）；e2e-approver 控制台批准（审批单 0629584aa06b，决策人 e2e-approver）；聊天页流恢复输出「审批已通过」+ create_pack 执行结果。注：首轮因处置耗时超 APPROVAL_TIMEOUT 已超时，第二轮在时限内完成批准 |
| E2E-5 Secure Cookie | **未验证（部署期待验）** | localhost HTTP 下浏览器不接受 Secure Cookie，无法本机验证；HTTPS 前置部署后按 §二 E2E-5 补验 |

证据（截图，不入 git）：`C:\Users\Lenovo\AppData\Local\Temp\trae\screenshots\`
e2e1-logged-in.png、e2e1-session-restored.png、e2e1-after-logout.png、
e2e3-evil-docx.png、e2e4-self-approve-forbidden.png、e2e4-approval-resumed.png 等 7 张。
（Temp 目录重启后可能清理；部署期复验时重新留证。）

### 2027-01-01 本机人工执行（v0.106 / 24.2，验收人：用户）

环境：Windows 本机 + Chromium（DevTools Network / Console / Application，审批环节另开无痕窗口）；
`tools/frontend_test_server.py --port 7100` 启动隔离真实 FastAPI（临时根在仓库外，`MOCK_LLM=true`、
`AUTH_ENABLED=true`、`AUTH_COOKIE_SECURE=false`）；账号 `e2e-admin`（admin）、`e2e-approver`（approver）、
`e2e-user`（user），口令不入档；恶意文档 kb `rules` / doc `rules.docx`（正文含
`<img src=x onerror=alert(document.domain)>` 与 `<script>window.__docxXss='executed'</script>` 字面量）。
助手逐项给出步骤，用户手工操作并回传截图；截图仅在仓库外临时目录，未入库。

| 链路 | 结论 | 关键观测 |
|---|---|---|
| F1 登录 / 恢复 / 登出（E2E-1 / E2E-2） | **通过** | 未登录出现登录遮罩；登录后 `localStorage` 只有 `poc_user` / `poc_session`（无 `pat-` / `pak-` 令牌），`document.cookie` 为空串，`pap_token` 为 HttpOnly、SameSite=Lax、Path=/；发消息后刷新恢复历史；登出回登录遮罩，`/api/sessions` → `{"error":"unauthorized"}`。登出后 Console 的 401 为未登录后台轮询，属既有预期 |
| F2 聊天 SSE | **通过** | `/assets/chat/sse.js` 200 `application/javascript` no-store 124 字节（兼容 re-export）；`/assets/dist/sse.js` 200 同类型 no-store 540 字节（TS 产物）；`POST /api/chat` 200、`text/event-stream; charset=utf-8`、`Transfer-Encoding: chunked`；Mock 回复与工具调用正常；「**Mock 模式**」提示只出现一次，刷新回放一致 |
| F3 审批与职责分离（E2E-4） | **通过** | admin 发「创建一个用于浏览器验收的领域包。」出现 `create_pack`（`name=office-ops`）审批卡；本人批准 → 卡片提示「无权限决议该审批（需 approver/admin）」，`POST /api/approve` → 403；无痕窗口 `e2e-approver` 在控制台「审批」页签批准（审批单 `786e92dd6744`，决策人 `e2e-approver`）；admin 聊天页出现「审批已通过」+ `create_pack` 执行结果（`packs/office-ops` 已创建） |
| F4 KB/文档安全（E2E-3） | **通过** | 预览 `/api/kb/source?kb=rules&doc=rules.docx&kind=full`：载荷以可见文本显示、无弹窗；`window.__docxXss` → `undefined`、`document.querySelectorAll('img').length` → `0`，Console 无错误；响应头 `Content-Security-Policy`（`default-src 'none'`、`script-src 'self' 'nonce-…'`、`frame-ancestors 'self'` 等）与 `X-Frame-Options: SAMEORIGIN` |
| F5 控制台/RBAC | **通过** | `e2e-user` 登录 `/console`：角色徽标「用户」，默认「记忆管理」，仅通用页签可见，管理页签（用户与 Key 管理、审计日志、包管理、调度、连接器、沙箱、系统日志、生产自检、容量观测、审批）均不可见；`GET /api/admin/users` → `{"error":"需要管理员角色"}`（403） |
| E2E-5 Secure Cookie | **未验证（部署期待验）** | 本机 HTTP 刻意 `AUTH_COOKIE_SECURE=false`，HTTPS 前置部署后补验 |

观察：F3 批准后新建包已真实落盘并热挂载（日志 `[packs] 包「office-ops」已挂载 1 个工具`，隔离根
`packs/office-ops/` 含 `pack.yaml`、`prompt.md`、`tools/quarter_of.py`，控制台「包管理」可见工具 `quarter_of`）。
但 `MOCK_LLM=true` 下固定剧本没有调用新建包工具的分支，问「8月是第几季度」只得到 Mock 兜底引导语；
新建包的工具需真实模型决策，未在本机验证，不属 24.2 回归，本轮未改该剧本。

## 五、自动化浏览器基线（24.2）

自 24.2 起，上述四条链路及控制台 RBAC 由 Playwright + Chromium 在真实 FastAPI 上自动回归，
见 `docs/FRONTEND.md` 与 `docs/reviews/24.2-frontend-build-browser-acceptance.md`：

| 自动化链路 | 对应历史项 | 隔离条件 | 结论 |
|---|---|---|---|
| F1 登录、恢复、登出 | E2E-1 / E2E-2 | 每测试独立临时根与 BrowserContext | 通过（自动） |
| F2 聊天 SSE | 普通聊天流 | `MOCK_LLM=true`（仅模型边界） | 通过（自动） |
| F3 审批与职责分离 | E2E-4 | admin 发起、自批 403、另一 approver 批准并续跑 | 通过（自动） |
| F4 KB/文档安全 | E2E-3 | 隔离 KB 中恶意 docx 原文页、CSP nonce | 通过（自动） |
| F5 控制台/RBAC | 新增 | admin 与普通 user 双上下文、直接 API 403 | 通过（自动） |
| F6 记忆管理切片（24.3） | 新增 | admin 新建（默认 `fact`）/筛选/合并建议与合并/编辑/删除；user 默认落记忆页仅见本人、无管理页签；401 回登录遮罩「凭据无效，请重新登录」不弹失败 toast | 通过（自动） |

- 自动化入口：`npm run test:e2e`（`web/tests/e2e/`、`tools/frontend_test_server.py`）；不连接
  既有开发/生产服务，不写仓库内状态，不在报告中记录测试口令。
- 自动通过只代表 Chromium + Mock LLM + 隔离环境下的行为基线，不替代真实模型质量、生产
  容量验收，也不替代人工对聊天页与控制台的最终签收。
- 部署期待验项不变：E2E-5（HTTPS Secure Cookie）仍需在 HTTPS 前置部署后补验。
- 人工检查项已于 2027-01-01 由用户在本机按 F1–F5 手工完成并签收（见 §四）；自动结果不替代该人工记录。
- 24.3（v0.107，记忆管理 Vue 切片）自动基线：`npx playwright test --reporter=line` **8 passed（37.6s）**、无重试；
  同时修复 F4 用例因 24.2 导航分组默认折叠 `knowledge` 分类而直接点 `[data-view="view-kb"]` 超时的遗留缺口
  （先点 `.cgroup[data-group="knowledge"]`，产品行为无回归）。证据与命令见
  `docs/reviews/24.3-console-memory-vue-slice-acceptance.md`。

### 2027-01-01 本机人工签收（v0.107 / 24.3，验收人：用户）

环境：`tools/frontend_test_server.py --port 7100` 隔离真实 FastAPI（全新临时根 `%TEMP%\pap-manual-24.3-20270101-2212`，
`MOCK_LLM=true`、`AUTH_ENABLED=true`、`AUTH_COOKIE_SECURE=false`、只监听 `127.0.0.1`）；账号 admin / `e2e-user`
由临时 `fixture.json` 提供，口令不入档。用户手工操作后回复「我已全部操作，符合签收要求」；本轮为口头确认，未回传截图。

| 链路 | 结论 | 人工检查内容 |
|---|---|---|
| admin 记忆管理全链路 | **通过** | 「会话与用量」→「记忆管理」进入切片；新建记忆（类别留空默认 `fact`，原生 `prompt` 文案与旧版一致）；按启用/类别筛选查询；下方合并建议出现并点「合并」（`confirm` 文案「确认合并？保留记忆 {id}，删除 1 条。」）；编辑与删除（`PATCH`/`DELETE` 对应 `prompt`/`confirm` 文案）；刷新后数据保持 |
| user 隔离与 RBAC | **通过** | `e2e-user` 登录 `/console` 默认落在记忆管理，仅见本人记忆，不出现管理分类/管理页签；直接 `GET /api/admin/users` 403「需要管理员角色」 |
| 凭据过期（401） | **通过** | 清除 `pap_token` 后点「查询」回到登录遮罩并显示「凭据无效，请重新登录」，不出现「加载记忆列表失败」toast |

- 隔离环境旁证：验收后隔离库 `user_memories` 仅剩 1 条 admin 的 `fact` 记忆（新建 3 条 → 合并 2 条 fact → 编辑/删除偏好项后的剩余项），与操作路径一致。
- 结论：人工签收已完成；详见 `docs/reviews/24.3-console-memory-vue-slice-acceptance.md` §8。E2E-5（HTTPS Secure Cookie）仍为部署期待验。
