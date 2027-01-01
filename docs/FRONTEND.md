# 前端开发、构建与测试入口

本文件是 PAP 前端工具链的统一入口，对应 PLAN 24.2 规格
`docs/specs/24.2-frontend-build-browser-baseline.md` 与 24.3 规格
`docs/specs/24.3-console-memory-vue-slice.md`。页面仍由 FastAPI 同源托管：24.2 建立
Vue 3 + TypeScript + Vite + Vitest + Playwright 工具链并迁移无状态 SSE 解析叶模块；
24.3 以「控制台 · 记忆管理」作为首个 Vue 垂直切片（`web/ui/memory/` → `web/assets/dist/memory.js`，
经 `memory-bridge.js` 懒加载），其余页签仍为原生 ES Module 并由 legacy `main.js` 驱动。

## 1. 工具链与安装

- Node `24.22.0`（`.nvmrc`）、npm `12.2.1`（`package.json` 的 `packageManager`）。
- 直接依赖全部精确固定，无 `^`/`~`/Git/file/link 来源；传递依赖由根 `package-lock.json`
  （lockfileVersion 3）锁定版本与完整性哈希。
- 默认安装只走 lock：

```powershell
npm ci --ignore-scripts
```

- Playwright 浏览器是显式独立步骤，不由 npm 安装脚本自动下载：

```powershell
npx playwright install chromium
```

- 生产环境不需要 Node、npm、`node_modules` 或网络；`web/assets/dist/` 是随源码交付的
  已验构建产物。

## 2. 目录与模块边界

| 路径 | 责任 |
|---|---|
| `web/ui/sse.ts` | 唯一 TS 运行时切片：`sseEvents(body)` 异步生成器，按 SSE 规则解析 `data:` 事件 |
| `web/assets/chat/sse.js` | 兼容层，仅 `export { sseEvents } from '/assets/dist/sse.js';` |
| `web/ui/memory/` | 记忆管理切片：`types/api/format/state/main.ts` 与 `MemoryView/MemoryFilters/MemoryTable/MemoryMergeHints.vue`（薄模板、无 `<style>`、无内联事件） |
| `web/ui/shims-vue.d.ts` | `*.vue` 模块声明（`tsc --noEmit` 严格检查用） |
| `web/assets/console/memory-bridge.js` | legacy → 切片的桥接：`initMemoryView(host)` / `enterMemoryView()` / `refreshMemoryView()`，首次进入才动态 `import('/assets/dist/memory.js')` |
| `web/assets/dist/{sse.js,memory.js,manifest.json}` | Vite library 双入口产物与确定性哈希清单（v2） |
| `web/tests/unit/` | Vitest 纯逻辑：SSE 分块/多事件/UTF-8/非法 JSON、认证头、会话 ID、记忆切片状态/API（`memory-state`）与 SSR 渲染（`memory-render`） |
| `web/tests/e2e/` | Playwright 六条链路 F1–F6 与登录/登出辅助 `fixtures.ts` |
| `tools/frontend_test_server.py` | 建立隔离临时目录、测试身份和恶意 docx，启动真实 FastAPI |
| `tools/frontend_supply.py` | lock、产物新鲜度/篡改、SBOM 生成与 audit 判定 |
| `vite.config.ts` / `vitest.config.ts` / `playwright.config.ts` / `tsconfig.json` | 构建、单测、E2E 与严格类型配置 |
| `docs/sbom/frontend-*.cdx.json` / `frontend-audit-*.json` | 前端 CycloneDX SBOM 与 npm audit 判定报告 |

legacy 页面继续按 `/assets/chat/main.js`、`/assets/console/main.js` 加载，不改为单文件
打包应用。`server/main.py` 的 `/assets/{path}` 只放行 `web/assets` 下的 `.js/.css`，
阻止穿越并以 `Cache-Control: no-store` 返回。

## 3. 常用命令

| 命令 | 用途 |
|---|---|
| `npm run dev` | 仍启动 Python 服务（`uvicorn server.main:app --host 127.0.0.1 --port 8000`）；不使用 Vite dev server |
| `npm run typecheck` | `tsc --noEmit`，严格模式检查 `web/ui`、`web/tests/unit`、`web/tests/e2e` |
| `npm run build` | Vite library 双入口构建 `web/ui/sse.ts` → `web/assets/dist/sse.js`、`web/ui/memory/main.ts` → `web/assets/dist/memory.js`，并写 `manifest.json`（v2） |
| `npm run test:unit` | `vitest run`（`web/tests/unit/**/*.spec.ts`，Node 环境） |
| `npm run test:e2e` | `playwright test`（真实 FastAPI + Chromium，F1–F6） |
| `npm run supply:check` | lock、manifest、源码/产物哈希一致性与离线产物规则 |
| `npm run supply:sbom` | 重新生成当前版本 `docs/sbom/frontend-0.107.0.cdx.json` |
| `npm run supply:audit` | 运行 `npm audit --json` 并写判定报告（需要能访问 audit 接口的 registry） |

Python 侧验证（仓库根，使用锁定 `.venv`）：

```powershell
.venv\Scripts\python.exe tools\frontend_supply.py --check
.venv\Scripts\python.exe tools\lock_deps.py --check
.venv\Scripts\python.exe tools\api_contract.py check --baseline docs\api\openapi.json
.venv\Scripts\python.exe -m pytest tests\test_frontend_toolchain_v24_2.py tests\test_frontend_toolchain_v24_3.py -q
```

## 4. TypeScript 切片与兼容层

- `web/ui/sse.ts` 导出 `sseEvents(body: ReadableStream<Uint8Array>): AsyncGenerator<unknown, void, void>`，
  逐行解析以 `data: ` 开头的行并 `JSON.parse` 后 yield；空行、注释行、`event:`/`id:` 行被忽略，
  非法 JSON 与旧实现一致抛 `SyntaxError` 并终止流，`finally` 释放 reader 锁。
- `web/assets/chat/sse.js` 只保留一行 re-export，旧导入方无需改动即可加载构建产物。
- 24.3 记忆切片：纯 TS 逻辑在 `web/ui/memory/{types,api,format,state}.ts`（`createMemoryStore(host)`），
  `main.ts` 导出 `createMemoryApp(host)` 返回 `{ mount(el), load(), unmount() }`；SFC 只做模板绑定与
  事件转发，不写 `<style>`、不用 `v-html`、不挂 `window` 全局。交互弹窗沿用原生 `prompt()`/`confirm()`，
  文案与取消语义与旧实现逐字一致。
- 桥接契约 `MemoryHost = { api<T>(path, init?) => Promise<{ok,status,data}>; toast(msg); onUnauthorized() }`：
  `main.js` 启动时 `initMemoryView({ api, toast, onUnauthorized })`；`isUser` 身份变化走
  `refreshMemoryView()`，切入记忆页走 `enterMemoryView()`（仅首次或无行时查询）。
  `memory.js` 不 import legacy `api.js`/`auth.js`（认证与会话只在 legacy 侧一份）；加载失败时
  `console.warn` + `toast('记忆管理加载失败')` + `#memoryApp` 静态兜底文案，其余页签不受影响。
- 其余 legacy ES Module（聊天、控制台其余 19 个页签、文档预览等）原样维护；后续页面按 24.3 模式
  逐页迁移。

## 5. 确定性构建与 manifest

- Vite 构建两个 library 入口，固定输出 `web/assets/dist/sse.js` 与 `web/assets/dist/memory.js`
  （ES module、不压缩、`target: es2022`、无 sourcemap、不生成内容哈希文件名、无共享 chunk/CSS 产物）。
  `define` 注入 `process.env.NODE_ENV="production"` 与 `__VUE_OPTIONS_API__`/`__VUE_PROD_DEVTOOLS__`/
  `__VUE_PROD_HYDRATION_MISMATCH_DETAILS__ = false`，使 Vue 开发分支被静态消除（`memory.js` 约 150 KB）。
- 构建插件在 `closeBundle` 生成 `web/assets/dist/manifest.json`：

```json
{
  "version": 2,
  "files": { "sse.js": "<sha256>", "memory.js": "<sha256>" },
  "sources": { "web/ui/sse.ts": "<sha256>", "web/ui/memory/main.ts": "<sha256>", "…": "<sha256>" }
}
```

- 清单不含时间戳、本机绝对路径、随机值，也不登记自身哈希，因此连续构建字节一致。
  `sources` 由构建插件自动枚举 `web/ui/sse.ts` 与 `web/ui/memory/**` 全部文件（9 个）。
- `python tools/frontend_supply.py --check` 重新计算哈希并检测：缺件、篡改、产物过期
  （源码已改未重建）、未登记或多余登记的文件、清单登记自身、`*.map` sourcemap、产物内 `http(s)://`
  外链、兼容层不再 re-export `/assets/dist/sse.js`；对 v2 清单另要求 `files` 恰含 `sse.js` 与
  `memory.js`、`sources` 含 `web/ui/sse.ts` 与 `web/ui/memory/main.ts` 且与实际 `web/ui/memory/**`
  文件集合一致，并拒绝产物中裸导入 `vue`（`from "vue"` / `import("vue")`）。
- 体积预算 fail-closed（超限即 `--check` 失败）：`memory.js` 原始 ≤ 480 KiB（491,520 B）且
  gzip level 9 ≤ 150 KiB（153,600 B）；`web/assets/console/main.js` 必须 < 24.2 基线 151,092 B；
  `web/assets/console/console.css` 增幅 ≤ 8 KiB（基线 31,551 B）。当前实测：`memory.js` 149,560 B /
  gzip 36,182 B、`main.js` 147,029 B、`console.css` 31,992 B（+441 B）。
- 外链检查口径：Vue 运行时自带 4 个非网络字面量（`http://www.w3.org/2000/svg`、
  `http://www.w3.org/1998/Math/MathML`、`http://www.w3.org/1999/xlink`、`https://vuejs.org/error-reference/#runtime-`），
  `FRAMEWORK_NON_NETWORK_LITERALS` 在检查前只剔除这 4 项，其余任何 `http(s)://` 仍判定失败。
- 修改 `web/ui/sse.ts` 后必须重新 `npm run build` 并一并更新 `web/assets/dist/`。
  `tests/test_frontend_toolchain_v24_2.py` 会在真实仓库上执行同样的检查。

## 6. 单元测试（Vitest）

- `web/tests/unit/sse.spec.ts`：`event:`/`data:` 行与 CRLF 分隔、跨分块 UTF-8 多字节重组、
  同块多事件、注释行/非 `data:` 行忽略、非法 JSON 与空负载按旧实现拒绝（`SyntaxError`）、
  reader 锁释放。
- `web/tests/unit/auth-session.spec.ts`：legacy `authHdr` 的 `X-Requested-With` CSRF 头、
  可选 Bearer 头，以及 `normalizeSessionId` 对 ID/链接/查询串的归一化。
- `web/tests/unit/memory-state.spec.ts`：fake host 验证 URL 组装（先 `enabled` 后 `category`）、
  401 只调 `onUnauthorized`、失败提示文案、合并建议失败仅 `console.warn`、新建/编辑/删除/合并的
  请求载荷、默认 `fact`、取消/空串不发请求、成功提示与重载。
- `web/tests/unit/memory-render.spec.ts`：`vue` 的 `createSSRApp` + `vue/server-renderer` `renderToString`
  渲染 `MemoryView`（筛选选项、7 列表头、50 字截断与 `title` 全文、转义无注入、`pill` 类、操作按钮
  `data-mem-edit`/`data-mem-del`、合并建议 40 字摘要、无 `onclick`）。
- 当前：`npx vitest run` 4 files / 29 passed。
- Vitest 只覆盖纯逻辑；DOM/Cookie/SSE/审批真实交互由 Playwright 覆盖，不在 jsdom 中冒充
  浏览器验收。

## 7. 真实浏览器链路（Playwright F1–F6）

`npm run test:e2e` 使用 `playwright.config.ts`：Chromium、串行 worker、固定测试端口
`PAP_E2E_PORT`（默认 `8765`）、`reuseExistingServer: false`、`trace: retain-on-failure`、
失败截图；`webServer` 调用 `tools/frontend_test_server.py`。

- 测试服务在系统临时目录创建隔离根（`workspace/`、`packs/`、`skills/`、`tools/`、
  `connectors/`、`logs/`、`kb/`、`uploads/`、`outputs/`、`state.db`、`usage.db`），
  强制 `MOCK_LLM=true`、`AUTH_ENABLED=true`、`MCP_ENABLED=false`、`LANGFUSE_ENABLED=false`，
  只监听 `127.0.0.1`。Mock 仅位于既有模型边界，认证、数据库、KB、审批、SSE 均为真实实现。
  24.3 起另注入 `LLM_BASE_URL=http://127.0.0.1:9/v1`、`LLM_API_KEY=EMPTY`、`MEMORY_DEDUP_TIMEOUT=1`，
  让 `/api/memories/similar` 的 LLM 判重在 1 秒超时后按 `uncertain` 兜底（仍走真实路由与预算），
  合并建议稳定出现且不产生外部网络请求。
- 测试身份（admin / approver / user）与随机口令由 `frontend_test_server.py` 生成，写入
  临时根 `fixture.json` 供 `web/tests/e2e/fixtures.ts` 读取；不写入仓库、日志或报告。
- 端口被占用时服务直接失败，绝不接入已有开发/生产服务；结束（含失败）后清理子进程与
  临时根，删除运行目录（`--root` 可指定并保留，用于调试）。

| 链路 | 文件 | 覆盖 |
|---|---|---|
| F1 登录、恢复、登出 | `web/tests/e2e/f1-auth.spec.ts` | 401/登录遮罩、Cookie 恢复、登出失效、`document.cookie` 与 Web Storage 无凭据 |
| F2 聊天 SSE | `web/tests/e2e/f2-chat.spec.ts` | 流式 UI 完成、正文无重复/截断、历史回放、无 pageerror/5xx/外联 |
| F3 审批与职责分离 | `web/tests/e2e/f3-approval.spec.ts` | admin 发起创建包、自批 403、另一 approver 批准成功、流恢复含 done |
| F4 KB/文档安全 | `web/tests/e2e/f4-document.spec.ts` | 恶意 docx 无 dialog/注入节点、载荷仅转义文本、CSP nonce 与 `X-Frame-Options` |
| F5 控制台/RBAC | `web/tests/e2e/f5-rbac.spec.ts` | admin 可用管理页；普通 user 不见管理操作且直接 API 403 |
| F6 记忆管理切片 | `web/tests/e2e/f6-memory.spec.ts` | admin 新建（默认 `fact`）/筛选/合并建议与合并/编辑/删除全流程；user 默认落记忆页且仅见本人记忆、无管理页签；401 回登录遮罩显示「凭据无效，请重新登录」且无失败 toast |

公共约束：每个测试独立 BrowserContext，跨角色显式双上下文；所有业务请求只允许 loopback，
出现外部 CDN/字体/遥测请求即失败；未处理 pageerror 与同源 5xx 失败（预期 401/403 显式断言）。

### 调试

- 失败时 Playwright 在运行目录 `test-results/` 保留 trace 与截图（已 gitignore）；
  用 `npx playwright show-trace test-results/<case>/trace.zip` 查看。
- 需要保留隔离环境排查服务端日志时：
  `python tools/frontend_test_server.py --port 8765 --root .cache\e2e-root`，并在另一终端用
  `$env:PAP_E2E_ROOT='.cache\e2e-root'; npx playwright test`（服务已占用端口时 Playwright 会
  按 `reuseExistingServer: false` 报错，此时请直接对已启动服务手动复现或改 `PAP_E2E_PORT`）。
- 禁止用固定 `waitForTimeout`/增加默认重试掩盖时序缺陷；等待条件应基于可观察 UI/网络状态。
- Firefox/WebKit 不在 24.2 必过矩阵；HTTPS Secure Cookie 属部署期待验项
  （见 `docs/E2E-ACCEPTANCE.md`）。

## 8. 供应链门禁

`tools/frontend_supply.py` 提供三个子命令：

- `--check`：校验 `.nvmrc`/`packageManager`/`engines` 与精确依赖；`package-lock.json`
  lockfileVersion 3、根依赖与 `package.json` 一致、所有包有版本与 `integrity`、来源仅
  `https://registry.npmjs.org`（拒绝 `http:`/`git`/`file:`/`link`）；校验 `web/assets/dist/`
  完整性、新鲜度和离线规则。
- `--sbom`：调用 `cyclonedx-npm --package-lock-only` 生成 CycloneDX 1.5 JSON
  `docs/sbom/frontend-0.107.0.cdx.json`；组件 purl 全部 `pkg:npm`、去查询参数、按名称排序，
  去掉 `serialNumber`/时间戳，可从当前仓库确定性重建；`dev` 依赖 `scope=optional`，其余
  `scope=required`。与 Python `docs/sbom/pap-*.cdx.json` 分文件维护，互不改写。
- `--audit [--registry URL]`：运行 `npm audit --json` 并写
  `docs/sbom/frontend-audit-0.107.0.json`；输出不可解析时另存 `.raw.txt` 并返回非零。
  判定（`evaluate_audit`）：网络失败/缺 `metadata`/缺 `vulnerabilities`/缺漏洞 `data` 一律
  失败（不得记为通过）；直接依赖命中任意级别漏洞即阻断；传递依赖 `high`/`critical` 阻断，
  `moderate`/`low` 记录放行；初始不放行任何例外。

注意：本机 npm 默认 registry 为镜像源，其 audit 接口返回 404，不能作为漏洞证据。生成实际
audit 报告时显式指定官方 registry：

```powershell
.venv\Scripts\python.exe tools\frontend_supply.py --audit --registry https://registry.npmjs.org
```

当前报告（2027-01-01，0.107.0）：total=0，无阻断项；证据与命令见
`docs/reviews/24.3-console-memory-vue-slice-acceptance.md`（0.106.0 报告保留在
`docs/reviews/24.2-frontend-build-browser-acceptance.md`）。

## 9. 离线交付与生产部署

- 交付/离线副本随源码包含 `web/assets/dist/sse.js`、`web/assets/dist/memory.js` 与
  `manifest.json` 即可；生产运行不需要 Node、npm、`node_modules` 或网络，也不需要构建步骤。
- 不提交/不打包：`node_modules/`、npm cache、Playwright 浏览器目录、`test-results/`、
  `playwright-report/`、`.cache/`、`.frontend-e2e/`、trace、截图、视频或测试凭据
  （见 `.gitignore`）。
- 生产仍由 FastAPI 同源托管；不引入 Vite dev server、SPA 路由、CDN、远程字体或第三方遥测。

## 10. 升级依赖的流程

1. 明确升级动机与目标精确版本（无范围符号、无 Git/file 依赖）。
2. 修改 `package.json` 后在干净环境更新 `package-lock.json`（`npm install --package-lock-only` 或
   `npm ci --ignore-scripts` 验证），确保 lockfileVersion 3、全部 `integrity` 与 `https` 来源。
3. 若 `web/ui/sse.ts` 或 `web/ui/memory/**` 行为受影响或产物格式变化：`npm run typecheck`、`npm run test:unit`、
   `npm run build` 连续两次比对字节、`python tools/frontend_supply.py --check`。
4. 重新生成 SBOM 并确认字节一致：`python tools/frontend_supply.py --sbom`。
5. 用官方 registry 重新审计并保存报告：`python tools/frontend_supply.py --audit --registry https://registry.npmjs.org`；
   有阻断项必须升级到兼容安全版本解决，不得直接加白名单。
6. 运行 `npm run test:e2e`（F1–F6）与全量 Python 测试（含 `tests/test_frontend_toolchain_v24_2.py`
   与 `tests/test_frontend_toolchain_v24_3.py`），
   更新 `docs/sbom/` 证据文件与验收记录。
7. 不执行不透明的第三方 npm 安装脚本；Playwright 浏览器仍按第 1 节显式安装。
