# API 与 SSE 兼容规范

## 1. 基线与命令

当前机器基线是 `docs/api/openapi.json`，由 FastAPI 应用确定性导出，禁止手改来掩盖代码差异。

```powershell
python tools/api_contract.py export --output docs/api/openapi.json
python tools/api_contract.py check --baseline docs/api/openapi.json --json-output docs/api/reports/current-check.json
python tools/api_contract.py diff --old docs/api/baselines/openapi-v0.105.json --new docs/api/openapi.json --json-output docs/api/reports/v0.105-to-v0.106.json
```

- `export`：只生成 OpenAPI，不启动 lifespan、模型、连接器或业务写入。
- `check`：比较当前应用与当前基线；无差异或仅兼容差异返回 0。
- `diff`：比较两个指定快照；`review` 或 `breaking` 返回 1，输入/解析错误返回 2。
- JSON 报告包含 `status`、`counts` 和逐项 `changes`，可供后续 CI/发布门禁调用。本仓库当前未新增 CI 平台配置，不能把“可被 CI 调用”写成“已有在线 CI 通过”。

## 2. 变更分级

| 变更 | 分级 | 处理 |
|---|---|---|
| 删除路径或方法、改变路径/方法 | breaking | 阻断；先立新 spec、消费者迁移和版本窗口 |
| 删除成功状态或既有媒体类型 | breaking | 阻断 |
| 新增状态或媒体类型 | review | 核对消费者和错误处理，不静默放行 |
| 旧空 JSON 成功占位校正为实际 SSE | review | 仅限原 schema 无类型/字段/约束；真实 JSON schema 删除仍为 breaking |
| 新增必填请求字段、原字段变必填 | breaking | 阻断 |
| 删除响应字段、改字段名、类型或可空性 | breaking | 阻断；递归展开 `$ref` 后比较 |
| 既有必填响应字段变可选 | breaking | 阻断 |
| 新增可选响应字段 | compatible | 允许；仍需真实负载测试 |
| 新增必填响应字段 | review | 评估旧消费者和生产者覆盖率 |
| 删除枚举值、收窄可空性或新增请求枚举约束 | breaking | 阻断 |
| 新增枚举值 | review | 检查前端分支与未知值降级 |
| 给旧的泛化 object 补描述性 object schema | compatible | 仅限不收窄既有 wire shape 的契约补全 |
| 新增/删除 SSE 事件类型 | review / breaking | 更新 spec、前端处理和流式测试 |
| 既有 SSE 事件字段破坏 | breaking | 与普通响应字段同规则 |
| 新增 `x-error-codes` 错误码 | review | 检查消费者分支与运维处理 |

工具将 `review` 与 `breaking` 都返回非零，区别是前者可在 spec 评审后接受，后者必须按破坏性升级流程处理。

## 3. 快照更新流程

1. 修改模型/路由后先导出到临时候选文件，不直接覆盖基线。
2. 用 `diff` 比较旧基线与候选文件，阅读每条 change；不能只相信摘要计数。
3. `compatible` 变更补对应真实负载测试后，再正式 `export` 更新 `docs/api/openapi.json`。
4. `review` 变更须在原 spec 记录消费者、错误和回退影响；`breaking` 变更须先另立 spec 和迁移窗口。
5. 最后执行 `check`、契约测试和全量回归，并提交代码、模型、快照、报告与文档于同一变更集。

`docs/api/baselines/openapi-v0.105.json` 是 24.1 实施前冻结的历史对照，不是以后每次改动的当前基线。

## 4. 核心前端消费表

| 操作/事件 | 消费者 | 当前稳定依赖 |
|---|---|---|
| `GET /api/health` | `web/assets/chat/main.js`、`web/assets/console/main.js` | `auth_enabled`、可选 `identity.username/role/department`；完整变体的运行状态字段 |
| `POST /api/auth/login` | 两个前端主模块 | 成功状态、HttpOnly `pap_token` Cookie；响应 `token/expires_at/identity` 为程序化客户端兼容字段 |
| `POST /api/auth/logout` | 两个前端主模块及 API 客户端 | `{ok}` 与清除 Cookie |
| `POST /api/chat` | `web/assets/chat/main.js` | 每个 `data:` 行一个 JSON；`session/reasoning/token/tool/progress/citations/ui_card/approval_required/approval_pending/done/error` |
| `GET /api/kb/mine` | 聊天与知识库使用侧 | `libraries/count`、库名、文档/索引状态与描述 |
| `GET /api/admin/kb` | `web/assets/console/main.js` | `libraries/declared_missing/supported_exts/scope_packs`、库文档与索引状态 |
| `POST /api/admin/kb` | `web/assets/console/main.js` | 创建请求、`ok/name/message`、400/403 错误 |
| `GET /api/admin/kb/{name}/search` | `web/assets/console/main.js` | `fused/bm25/vector/mode/doc_acl/reranked/elapsed_ms`，命中排名、片段和可空精排字段 |
| `GET /api/approvals` | 两个前端主模块 | 顶层 `approvals`，记录 `aid/tool/args/status/created/decided/user_id/decided_by/resume_state` |
| `POST /api/approve` | 两个前端主模块 | `approval_id/approve` 请求；`ok/error`，保留 200 业务失败、403 与 409 |
| `POST /api/approvals/{aid}/retry` | `web/assets/console/main.js` | `ok/error`，403 与 404 |
| `GET /api/admin/capacity/metrics` | `web/assets/console/capacity.js` | `counters/recent_runs/histograms/business/model_admission/pg_pool/scheduler/gpu_vllm/scaling_rules` 及单 run 账本 |

`web/assets/chat/main.js` 对 SSE 的 `approval_required.approval_id/tool/args` 和 `approval_pending.approval_id/tool` 有直接依赖；`token.content` 顺序拼接形成答复，`done` 是正常终态。新增事件必须让旧前端可忽略，不得改变既有事件语义。

容量 `recent_runs` 与单 run 账本只允许脱敏运行标识、状态和阶段耗时；不得新增 `session_id/task_id/question`、消息正文或凭据。GPU 不可用时保留状态，不用 0 冒充已抓取。

## 5. 错误与 Cookie 兼容事实

- 普通管理错误继续使用 `{"error": str}`；FastAPI 请求校验 422 保留 `{"detail": [...]}`。
- 登录开放模式返回 400，失败返回 401；成功同时设置 HttpOnly、SameSite=Lax Cookie，`AUTH_COOKIE_SECURE=true` 时带 Secure。
- Cookie 身份的非 GET/HEAD/OPTIONS API 写请求继续要求 `X-Requested-With: XMLHttpRequest`；login/logout 按既有规则豁免。
- `/api/approve` 的不存在或已决议当前返回 HTTP 200 + `not_found_or_decided`；无权限是 403，非适用审批可为 409。
- `/api/approvals/{aid}/retry` 无权限是 403，非 `approved + failed` 是 404 + `not_retryable`。
- SSE `error.code` 是可选机器码；新增固定码时同步登记的 `x-error-codes` 和消费者评审。自由文本错误不虚构稳定机器码。

## 6. 测试边界

- `tests/test_api_contracts_v24_1.py` 覆盖核心 OpenAPI、真实 HTTP 负载、11 类 SSE 样本、完整 Mock LLM 流、CLI 和破坏性负向 diff。
- `tests/test_architecture_baseline_v24_1.py` 覆盖 96 操作、依赖方向、文档清单、前端字段抽样和快照一致。
- 测试使用隔离 SQLite/Mock LLM，不访问真实外部服务。通过契约测试不等于真实模型质量、浏览器 E2E 或生产容量验收通过。
- 人工打开 `/docs` 检查 12 个核心操作及 SSE schema；字段删除与可选字段新增的负向/正向实验已由自动测试执行，可按第 3 节流程人工复验。
