# HANDOFF — 当前工作状态（2027-01-01）

## 1. 分支与边界（长期有效）
- 当前分支 `local/domain-packs`；边界约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（除非用户当轮明确要求同步 master 或直连推送）。
- 24.1 已本地提交为 `efa20cb`，并按用户指令同步到 `.sync-master` 的 `master` 提交 `0cc70a6`；未推送远端。
- 24.2（v0.106）已完成实现、自动验收与人工签收，按用户指令本地提交到 `local/domain-packs` 为 `7908761`，并 cherry-pick 同步到 `.sync-master` 的 `master` 为 `29d91c3`（父 `0cc70a6`，ahead origin/master 3）；随后按用户指令直连 `git push origin master` 失败（`Recv failure: Connection was reset`），已停止，未改用代理/SSH/重试，`origin/master` 仍为 `cce4bed`，待网络恢复后用户另行要求「重试推送」。
- 24.3（v0.107，控制台记忆管理 Vue 垂直切片）已完成实现、自动验收（AC1–AC6）与人工签收（2027-01-01，验收人：用户，F6 链路全部通过）；已本地提交（v0.107）。
- 24.3 之后按用户指令执行提交/同步 master/直连推送并分别取得授权；敏感包仍只允许本地提交。
- 历史锚点（保留兼容断言）：v0.84、v0.90、v0.92（含 19.4 OCR/表格加固）、v0.93、v0.94、v0.95、v0.99.1。
- master 历史同步哈希锚点：`05718d5`（21.6 v0.100）、`d5beaef`（master 推送基线）、`a63cf9f`（22.1 本地提交）。
- 22.7（v0.105）已实现、文档同步并本地提交为 `187cf5d`。

## 2. 已完成基线：24.1 架构与核心 API 契约
- 规格：`docs/specs/24.1-architecture-api-contracts.md`；验收：`docs/reviews/24.1-architecture-api-contracts-acceptance.md`。
- 已交付 19 个路由模块架构清单、12 核心操作 Pydantic 契约、89 paths / 96 operations 快照和兼容 diff。
- SSE 保持真实流及 11 类事件，不做生产逐 token 校验；响应模型统一 `response_model_exclude_unset=True`，保留旧字段缺席/null 语义。
- 锁定 `.venv` 全量 pytest：2830 passed / 45 skipped / 78 warnings / 465.66s；Python lock check 通过。
- 当前 OpenAPI 自比较 0 breaking / 0 review；v0.105 到 24.1 为 0 breaking / 6 review / 9 compatible，review 均为预期声明登记。
- 仅剩人工 `/docs` 页面签收，不把自动测试通过视为该人工步骤已完成。

## 3. 已交付（v0.106）：24.2 前端行为回归与 Vue/TS 构建基线
- 规格：`docs/specs/24.2-frontend-build-browser-baseline.md`（Q1–Q4 全 A）；验收：`docs/reviews/24.2-frontend-build-browser-acceptance.md`；手册：`docs/FRONTEND.md`；`docs/E2E-ACCEPTANCE.md` 已回填自动基线与 2027-01-01 人工签收记录。
- 固定 Node `24.22.0` / npm `12.2.1`；精确直接依赖 + `package-lock.json` v3；Vue 3/Vite/TypeScript/Vitest/Playwright 工具链就位，但 24.2 不创建 Vue 组件。
- 唯一运行时迁移：`web/ui/sse.ts` 实现 SSE 解析（行为与 legacy 一致），`web/assets/chat/sse.js` 仅保留兼容 re-export；Vite 确定性输出 `web/assets/dist/sse.js` + `manifest.json`（无时间戳/绝对路径/自哈希/sourcemap/外链）。
- 供应链：`tools/frontend_supply.py` 提供 `--check` / `--sbom` / `--audit`；`docs/sbom/frontend-0.106.0.cdx.json`（119 组件）与 `docs/sbom/frontend-audit-0.106.0.json`（官方 registry，total=0）。
- 真实链路：`tools/frontend_test_server.py` 创建隔离临时根、测试身份与恶意 docx，强制 `MOCK_LLM=true` / `AUTH_ENABLED=true`、只监听 127.0.0.1；`web/tests/e2e/` F1–F5 全通过；Vitest 2 文件 6 passed；新增 Python 门禁 15 passed。
- 人工签收（2027-01-01）：用户在本机 Chromium（有头窗口 + 无痕窗口）对 `tools/frontend_test_server.py --port 7100` 的隔离真实 FastAPI 逐项手工操作，F1–F5 全部通过（登录/恢复/登出与 Cookie 不可读、legacy re-export 与 TS 产物及 `/api/chat` 流、自批 403 → approver 批准并恢复、docx 原文页 nonce CSP/XFO 且无脚本执行、user 控制台无管理页签且 `/api/admin/users` 403）；记录见验收报告 §7 与 `docs/E2E-ACCEPTANCE.md` §四，截图未入库。
- 不提交 `node_modules`、浏览器缓存、trace、截图或凭据；生产无需 Node、npm 或网络，`web/assets/dist/` 随源码交付。

## 4. 验证与下一步
- 24.2 时的全量 pytest（锁定 `.venv`，按既有流程把 `.sync-master` 临时移出仓库并在 `finally` 恢复）：2845 passed / 45 skipped / 78 warnings，678.22s，无失败；其后仅加强 E2E 用例并复跑工具链测试 15 passed，详见 `docs/reviews/24.2-frontend-build-browser-acceptance.md`。
- 24.3 全量 pytest（同流程，`.sync-master` 已还原为 `master @ 29d91c3`）：**2863 passed / 45 skipped / 78 warnings，515.22s，exit 0，无失败**；较 2845 新增 18 例 = 24.2 交付后补的控制台美化/滚动/弹窗/导航/卡片与 `source_tree` 回归 8 例 + `tests/test_frontend_toolchain_v24_3.py` 10 例。结果见 `docs/reviews/24.3-console-memory-vue-slice-acceptance.md` §3.1。
- 测试基础设施小修（人工签收后）：`tests/source_tree.py::main_worktree_files` 只扫描主工作树并跳过自带 `.git` 的嵌套 worktree / 克隆 / 子模块；`test_kb_offline_models_v19_5.py::test_ac8_sandbox_assets_and_allowlist` 与 `test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 改用它，新增 `tests/test_source_tree.py`（2 例）。`.sync-master` 留在仓库根内时 `tests/test_kb_offline_models_v19_5.py`、`tests/test_kb_rerank.py`、`tests/test_source_tree.py` 共 66 passed；该小修之后的首轮全量重跑即上面的 24.3 全量（2863 passed）。
- OpenAPI 自比较 0 breaking / 0 review；`tools/lock_deps.py --check` runtime/dev 一致；`tools/frontend_supply.py --check` 通过。
- 连续构建字节一致：`sse.js` sha256 `df384abd…`、`manifest.json` `acdc7b41…`；SBOM 重建字节一致：`be0c9e92…`。
- 自动 E2E 是 Mock LLM + 隔离环境的 Chromium 基线，不代表真实模型质量、生产同构或容量验收；Mock 仅位于模型边界。
- 24.3 已按用户当轮指令本地提交（v0.107）；是否同步 `master`、是否推送远端以用户当轮指令逐步执行（24.2 的推送曾因连接重置暂停，重试需用户明确指令）。
- 24.3 记忆管理 Vue 垂直切片（v0.107，已实现、自动验收通过、人工签收通过）：规格 `docs/specs/24.3-console-memory-vue-slice.md`（Q1–Q6 全 A，用户 2027-01-01 批准「全部按照你的推荐执行」）；验收 `docs/reviews/24.3-console-memory-vue-slice-acceptance.md`。新切片 `web/ui/memory/`（`types/api/format/state/main.ts` + `MemoryView/MemoryFilters/MemoryTable/MemoryMergeHints.vue`，薄模板、无 `<style>`/`v-html`/内联事件）+ `web/ui/shims-vue.d.ts`；桥接 `web/assets/console/memory-bridge.js`（`initMemoryView`/`enterMemoryView`/`refreshMemoryView`，首次进入才动态 `import('/assets/dist/memory.js')`，失败 `console.warn` + `toast('记忆管理加载失败')` + 静态兜底）；`main.js` 删除旧记忆块（147,029 B < 151,092 基线）、`console.html` 记忆区只剩 `<div id="memoryApp"></div>`、`console.css` 追加 `#memoryApp` 限定合并建议样式（31,992 B，+441）；原生 `prompt()`/`confirm()` 与文案逐字保留；不新增 npm 依赖。
- 24.3 构建与门禁：`vite.config.ts` 双入口 (`"sse.js"`/`"memory.js"`)、`vue()`、`define` 编译期常量、manifest `version: 2`（`files` 恰含 `sse.js`+`memory.js`，`sources` = `web/ui/sse.ts` + `web/ui/memory/**` 9 文件）；`tools/frontend_supply.py` 校验 v2 清单、源码集合一致、裸 `vue` 导入、4 个 Vue 非网络字面量之外无 `http(s)://`、预算（`memory.js` 原始 ≤491,520 且 gzip ≤153,600、`main.js` <151,092、`console.css` ≤31,551+8,192）；`tools/frontend_test_server.py` 增 `LLM_BASE_URL=http://127.0.0.1:9/v1`、`LLM_API_KEY=EMPTY`、`MEMORY_DEDUP_TIMEOUT=1` 使判重 1 秒超时按 `uncertain` 兜底且无外呼；`package.json`/lock 升 0.107.0；新 `docs/sbom/frontend-0.107.0.cdx.json`（119 个 `pkg:npm`）与 `frontend-audit-0.107.0.json`（官方 registry，total=0），0.106 证据保留。
- 24.3 自动验收结果：`tsc --noEmit` 0；`npx vitest run` 4 files / 29 passed；`npx playwright test` **8 passed（37.6s）**（F1–F6，无重试，含 monitor；F6 3 例：admin 全流程、user 隔离、401 回登录遮罩）；`pytest tests/test_frontend_toolchain_v24_3.py tests/test_frontend_toolchain_v24_2.py` 25 passed（10+15）；相关 15 个测试文件 194 passed / 1 skipped；`frontend_supply.py --check` 通过；`lock_deps.py --check`、`api_contract.py check` 通过（0 breaking / 0 review）；连续 2 次 `npm run build` 字节一致：`sse.js` 540 B `df384abd…30d3`（与 24.2 一致）、`memory.js` 149,560 B `047695b2…39f0`（gzip 36,182 B）、`manifest.json` 1,225 B `07e6486a…21b6`。
- 24.3 用例修正：F4 因 24.2 导航分组默认折叠 `knowledge` 分类而直接点 `[data-view="view-kb"]` 超时，用例先点 `.cgroup[data-group="knowledge"]`；F6 第 2 例 `logout` 仅存在于聊天页，改为先 `goto('/')` 登出再进 `/console`；`v24_2` 的 audit 原始文件名按项目版本推导、`_copy_project` 适配 v2 清单。
- 24.3 回退演练（AC6）：在仓库外 detached 工作树（基线 `7908761`）复制改动提交为 `90d9f84`、`git revert` 得 `415fef1`，与 `7908761` diff 为空、`npm run build` 复原 24.2 的 `sse.js`+v1 `manifest.json`、`frontend_supply.py --check` 通过、`pytest tests/test_frontend_toolchain_v24_2.py` 15 passed；工作树与 junction 已清理，主线历史未改。
- 24.3 人工签收已完成（2027-01-01，验收人：用户，口头确认「我已全部操作，符合签收要求」，未回传截图）：在 `tools/frontend_test_server.py --port 7100` 隔离真实服务（全新临时根 `%TEMP%\pap-manual-24.3-20270101-2212`，`MOCK_LLM=true`、`AUTH_ENABLED=true`）上，admin 记忆管理新建（默认 `fact`）/筛选/合并建议与合并/编辑/删除、user 默认落记忆管理仅见本人且无管理分类、清除 `pap_token` 后查询回登录遮罩「凭据无效，请重新登录」全部通过；隔离库旁证验收后剩 1 条 admin 的 `fact` 记忆。记录已回填验收报告 §8 与 `docs/E2E-ACCEPTANCE.md`。24.3 已按用户当轮指令本地提交，并随后同步 `master` 与直连推送（结果见本节）。
- 24.2 人工签收已于 2027-01-01 完成（F1–F5 全通过，自动通过不冒充人工签收）；E2E-5 HTTPS Secure Cookie 仍为部署期待验项。
- 人工签收观察：Mock 剧本不会自动调用新建领域包的工具（`office-ops` 已真实落盘并热挂载 `quarter_of`，但 `MOCK_LLM=true` 下问季度只命中兜底引导语），属既有 Mock 限制，真实模型路径未在本机验证，本轮未改 `server/mock.py`。
- 控制台页签美化：`.ctabs` 改为整枚圆角胶囊换行、`.ctab` 加 `white-space: nowrap`，窄屏/移动端保持单行横向滚动并在 `switchTab` 自动把当前页签滚入视野；`tests/test_human_centered_ui.py` 新增 1 例，相关 5 个测试文件 129 passed / 1 skipped。
- 控制台窄屏/移动端适配：≤760px 工具栏自动换行、按钮 `flex: none` 不竖排折字，会话认领输入框与分页统计各占整行，知识库工具栏输入/文件选择整行、卡片加内边距且表格仅在 `.table-wrap` 容器内横向滚动；≤640px 收紧顶栏/主区域留白与标题字号、用户徽标超长省略；工具栏文本输入/下拉/文件按钮统一样式；窄屏 `html, body { overflow-x: hidden; overflow-x: clip; }` 兜底。Playwright 在 320/360/390/480/640/768/900/1366 八档宽度切换全部 20 个页签，均无页面级横向溢出、无竖排按钮；`tests/test_human_centered_ui.py` 新增 1 例。
- 控制台列表→详情自动滚动：`web/assets/console/api.js` 新增 `revealInView(el)`（动态读取吸顶 header 高度 + 12px 安全边距，已完整可见时不滚，否则把详情顶部滚到该位置）；包草稿「查看」、调度「尝试记录」、知识库「文档」、会话、流程实例、流程草稿、容量观测 run 详情与容量错误条统一改走它；`tests/test_human_centered_ui.py` 断言各调用点且除页签横向滚动外不再有 `scrollIntoView`。
- 控制台弹窗美化：`console.css` 重做模态样式（毛玻璃遮罩、入淡/上浮动画、标题与按钮区细分隔线、38px 按钮、整行输入 min-height 40px、非空 `.err` 红色提示条、`.consequence` 信息卡、分块卡片与修复 `var(--line)` 未定义导致的边框丢失）；`#kbScopeRoles` 角色复选框改 `.check-chips` / `.check-chip` 胶囊并限定 `.field > label` 与排除 checkbox，修复窄屏下复选框被拉满整行、文字折行的问题；分块明细弹窗改 `modal modal-wide`（实现原 `max-width:900px` 的宽屏意图）、`#kbChunkBody` 改 `.chunk-body`、分块条目改 `.chunk-card`（`main.js`）。新增测试 `test_console_modals_share_tidy_card_styles_and_role_chips`；Playwright 在 1280×860 与 375×760 实测新建用户/重置密码/轮换/吊销/认领/包授权/分块明细以及落包确认弹窗结构，无页面横向溢出、无 pageerror。
- 控制台导航按分类归纳：`console.html` 20 个页签改为两级 `.cnav`——一级分类条 `.cgroups` 5 枚（知识与文件：知识库/上传文件/产出文件；领域包：包管理/包草稿/包市场；流程与审批：审批/流程实例/流程草稿/调度；会话与用量：会话记录/用量报表/记忆管理；系统与运维：用户与 Key 管理/审计日志/连接器/沙箱/系统日志/生产自检/容量观测），二级 `.ctabs` 只显示当前分类的页签。`main.js` 在 `switchTab` 内同步分类激活态并只显示当前 `.ctabs`，`groupLastView` 记住各分类上次停留的页签，无可见页签的分类按钮按角色隐藏（user/approver 不显示「系统与运维」，approver 流程组显示审批）；分类条窄屏同样在容器内横向滚动并自动滚入当前分类。新增测试 `test_console_nav_groups_tabs_into_categories`；Playwright 在 1366/1280/375/320 与 admin/user/approver 三种角色下遍历全部可见分类与页签，无页面级横向溢出、无 pageerror。
- 控制台卡片留白：知识库、容量观测、包草稿的 `.card` 统一加 14px 卡片间距；带 `h3`/`.toolbar` 的内容卡用 `:has()` 加 14px 16px 内边距（≤760px 收窄为 12px），卡内 `.table-wrap` 负外边距横向铺到卡片边缘，纯表格卡保持贴边；容量观测 `h3` 统一为 14px/600 标题并去默认外边距；`#kbRoleHint` 加内边距、`#scheduleAttemptCard` 加内边距与上间距；`#kbNewName` 宽 240px、`#kbSearchQ` `flex: 1 1 260px` 修复占位提示被裁切。新增测试 `test_console_cards_keep_content_off_borders_with_spacing`；Playwright 实测 1366 知识库/容量观测/包草稿与 390 知识库/容量观测/包草稿、user 角色的只读知识库卡片，无占位裁切、320–1366 各档无页面级横向溢出。

## 5. 架构治理路线
- `docs/PLAN.md` P24（24.1–24.7，全局 96–102）：API 契约 → 前端构建/行为基线 → 记忆与聊天垂直切片 → 后端启动装配、热点模块和数据边界 → 动态 facade 收敛。
- 保留 FastAPI 模块化单体，不拆微服务、不全面 ORM、不一次性重写；后端与前端可分轨，共享 24.1 API 契约；P24 为非阻断 P2，不抢占 22.6 真实栈容量验收。
