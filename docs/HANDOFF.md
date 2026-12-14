# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.68**（2026-12-14），高复杂度模块治理（PLAN 9.8）。
- 分支：`local/domain-packs`，v0.68 已本地提交（`e1f4e07`）；该分支永不推送。
- 2026-12-14 全面审核（架构/模块化/安全/高可用）已完成：报告
  `docs/reviews/2026-12-14-comprehensive-review.md`，整改项列入
  `docs/PLAN.md` P10（10.1–10.5，无高危项，10.1 auth 拆包先行）。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归：**2206 passed / 32 skipped / 7 warnings**（650.02s），警告仅为
  ldap3 与 LangGraph 弃用提示。
- v0.68 验收 **S1–S15 全部通过**（含红/基线测试、定向回归、真实浏览器冒烟
  与全量回归）。

## 2. 已实现：v0.68

Spec：`docs/specs/module-governance-v0.68.md`

- 后端包拆分，旧导入路径保留为薄 facade（至少保留一个版本）：
  - `server/orchestration/`：`constants`、`definitions`、`attachments`、
    `human_tasks`、`tools`、`instances`、`execution`、`runners`、`drafts`；
  - `server/schedulers/`：`schema`、`store`、`claims`、`executor`、`runtime`；
  - `server/agent/`：`runtime`、`checkpointer`、`state`、`compaction`、
    `streaming`。
- 循环消除：连接器入站对话迁到 `server/inbound_chat.py`，`connectors.py`
  不再导入 `agent`；`approval_worker.py` 只导入 `agent.state` 与
  `agent.streaming`，不依赖 `agent` facade。
- 兼容接缝：facade 的 `__getattribute__`/`__setattr__` 把 monkeypatch 转发到
  属主子模块；`agent.*`、`schedulers.*`、`orchestration.*` 旧测试替换点继续
  生效；`STATE` 仍归 `server/state.py`。
- 前端拆分：`web/index.html` 与 `web/console.html` 只保留页面壳与
  `<script type="module">` 引用；CSS/JS 迁到 `web/assets/chat/`（7 个 JS +
  `chat.css`）与 `web/assets/console/`（7 个 JS + `console.css`）。
- 静态资源路由：`server/main.py` 新增白名单 `GET /assets/{path:path}`，只
  提供 `web/assets/` 下 `.js`/`.css` 常规文件；拒绝 `..`、反斜杠、NUL、
  未知后缀、目录与符号链接逃逸；未知路径统一 404；`Cache-Control: no-store`。
- 无行为变更：HTTP API、SSE 事件、配置默认值、DB schema/迁移、前端 DOM
  标识与文案均未改变。

## 3. 验证

- 红/基线：`tests/test_module_boundaries_v068.py` 首次 `5 failed, 4 passed,
  1 skipped`，缺口与预期一致；迁移后 `9 passed, 1 skipped`（本机不支持
  符号链接）。
- 编排回归 26 文件：`355 passed / 2 skipped`。
- 调度/多节点/就绪/PG 套件：`101 passed / 7 skipped`。
- Agent/审批/连接器/可靠性/容量/压缩/会话/引用套件：修复拆包遗漏的
  `@asynccontextmanager` 与静态源码路径后通过；最终全量覆盖。
- 前端静态 + 边界：`95 passed / 2 skipped`；`test_pack_draft.py -k
  test_console_renders` `4 passed`。
- 浏览器冒烟（S14）：本机 uvicorn（Mock LLM / 密钥登录 / memory
  checkpointer）+ Playwright Edge；`/` 与 `/console` 登录、Mock 对话流、审批
  卡片/面板、管理台 8 个主要视图可用；15 个静态资源全部 200，登录后
  `console_errors=[]`、`page_errors=[]`、`failed_requests=[]`；截图在
  `.screenshots/v068/`。
- 全量：`python -m pytest -q` → `2206 passed, 32 skipped, 7 warnings in
  650.02s (0:10:50)`。

## 4. 待办

- v0.68 已本地提交（`e1f4e07`），未推送 `local/domain-packs`。下一步按既有
  约定将非敏感平台改动同步到 `master` 再推送公开基线。
- 下一项按 `docs/PLAN.md` 继续推进。

## 5. 关键文件

```text
server/orchestration/                     编排包（9 子模块 + facade）
server/schedulers/                        调度包（5 子模块 + facade）
server/agent/                             Agent 包（5 子模块 + facade）
server/inbound_chat.py                    连接器入站对话编排
server/connectors.py                      连接器存取/验签/回调/工具定义
server/approval_worker.py                 只依赖 agent.state/streaming
server/main.py                            /assets/{path:path} 白名单路由
web/assets/chat/                          聊天页 CSS + ES Modules
web/assets/console/                       管理台 CSS + ES Modules
tests/test_module_boundaries_v068.py      边界/兼容/静态资源验收 S1–S12
docs/specs/module-governance-v0.68.md     spec 与验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
```

预期：分支 `local/domain-packs`；v0.68 已提交；7100 未监听。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.68 高复杂度模块治理已实现并本地提交，
全量回归 2206 passed / 32 skipped，S1–S15 全部通过；旧 facade 与
monkeypatch 接缝保留，前端原生 ES Modules 无需构建链。
local/domain-packs 永不推送。
```
