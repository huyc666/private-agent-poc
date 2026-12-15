# Spec — 部署组合启动告警（v0.71）

> 状态：**已验收**（2026-12-15）。来源：`docs/PLAN.md` 10.3、
> `docs/reviews/2026-12-14-comprehensive-review.md`（TOCTOU 条目）。
> 前置：v0.70 已完成。

## 1. 背景与问题

单看每一项配置都合法，但组合起来会破坏部署语义：

- `STATE_BACKEND=sqlite` 只适合单实例。多实例共用同一 SQLite 文件时，
  租约、审批 worker 与调度会互相覆盖，且 SQLite 的写锁竞争会让心跳
  超时、实例被误判死亡。当前只有 `preflight` 显式检查会提示，正常
  lifespan 启动日志不会暴露该组合。
- LDAP 已启用但连接串是 `ldap://`（明文 389）或 `LDAP_TLS_VALIDATE=false`
  （跳过证书校验）时，账号口令与目录数据在链路上明文传输或可被中间人
  冒充。开发环境常用明文 LDAP 调试，但生产模式（真实模型）下该组合
  应给出明确告警，而不是静默接受。
- `FencedCheckpointer` 的 tombstone 校验是进程内同步 SELECT，
  「校验 → 写入」之间无 await 只在单进程事件循环内原子；多节点共享
  Postgres 时，另一节点在两步之间 purge 会留下一个窗口。该窗口的
  残余风险可接受（purge 语义为下一拍心跳失败即中止），但未在 spec
  的已知限制中显式记录，评审要求补记。

## 2. 目标与非目标

### 2.1 目标

- lifespan 启动时补两项组合检查，触发时输出明确 WARNING（与
  `AUTH_COOKIE_SECURE` 告警同一惯例，不阻断启动）：
  1. `STATE_BACKEND=sqlite` 且检测到其他活实例登记；
  2. LDAP 已启用且（非 `ldaps://` 或 `LDAP_TLS_VALIDATE=false`），
     仅在真实模型模式（`MOCK_LLM=false`）告警。
- 单实例 SQLite、纯本地 LDAP 开发（mock 模式）不告警。
- 将 `FencedCheckpointer` 多节点 TOCTOU 窗口写入
  `docs/specs/multi-node-scheduling-v0.63.md` 的已知限制，并在
  `docs/specs/security-hardening-v0.17.38.md` §3.7 交叉引用。

### 2.2 非目标

- 不阻断启动、不改任何配置默认值。
- 不改 `preflight` 既有检查（两者互补：preflight 面向显式自检，
  lifespan 面向日常启动日志）。
- 不为 SQLite 增加跨进程锁或自动降级；不为 LDAP 增加 StartTLS。
- 不改变 `FencedCheckpointer` 的行为或 tombstone 语义。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 多实例检测只在 `instance.register()` 成功后进行，用 `live_ids()` 排除自身 | 登记失败已 fail-closed 并有关闭执行器的 error 日志，不再叠加噪音 |
| D2 | 用 `live_ids()`（`stopped_at IS NULL` 且心跳未过期）而非 `dead_ids()` | 只对真正同时在线的实例告警，残留历史行不误报 |
| D3 | LDAP 判据为 `ldap_auth.enabled()` + scheme/校验位 | `enabled()` 已包含半配置过滤，避免对未生效配置告警 |
| D4 | 「生产模式」判据采用 `not config.MOCK_LLM` | 仓库无 APP_ENV，`MOCK_LLM` 是既有的事实生产/开发分界（custom_tools 同口径） |
| D5 | 告警前缀 `[instance]` / `[auth]`，措辞含具体配置项名 | 便于日志检索与运维对照 `.env` |

## 4. 验收标准

- **AC1**：`STATE_BACKEND=sqlite` 且存在另一活实例时，lifespan 输出含
  `STATE_BACKEND` 与「多实例」语义的 WARNING；仅本实例登记时不告警。
- **AC2**：LDAP 启用 + `ldap://` 或 `LDAP_TLS_VALIDATE=false` 且
  `MOCK_LLM=false` 时，lifespan 输出含 `LDAP_TLS_VALIDATE`/`ldaps` 的
  WARNING；`ldaps://` + 校验开启时不告警。
- **AC3**：mock 模式（`MOCK_LLM=true`）下明文 LDAP 不告警；LDAP 未启用
  或半配置（缺 BASE_DN 等）不告警。
- **AC4**：`multi-node-scheduling-v0.63.md` 已知限制新增 FencedCheckpointer
  多节点 TOCTOU 条目；`security-hardening-v0.17.38.md` §3.7 增加交叉引用。
- **AC5**：既有实例/多节点/LDAP/认证测试全部通过，全量回归无新增失败。

## 5. 影响面

- 修改：`server/main.py`（lifespan 两条告警）、`tests/test_deployment_warnings_v071.py`
  （新增）、`docs/specs/multi-node-scheduling-v0.63.md`、
  `docs/specs/security-hardening-v0.17.38.md`、`docs/PLAN.md`、
  `docs/HANDOFF.md`、`README.md`。
- 不涉及配置项新增、数据库结构或接口协议变更。

## 6. 验证记录

- 红基线：实现前 `python -m pytest -q tests/test_deployment_warnings_v071.py`
  → **6 failed, 5 passed**（两项 lifespan 告警缺失；TOCTOU 未入 spec）。
- 实现后：`tests/test_deployment_warnings_v071.py` → **13 passed**。
- 定向回归：`tests/test_multi_node_runtime.py tests/test_ldap_auth.py
  tests/test_auth_cookie.py tests/test_preflight.py` → **108 passed**。
- 全量回归：`python -m pytest -q` → **2232 passed, 32 skipped, 7 warnings
  in 834.26s**（v0.70 基线 2219 passed + 本版 13 个新用例）。
- 过程记录：首轮全量出现 2 个顺序污染失败（`test_workflow_drafting`、
  `test_workflow_listing`），根因为 AC2 用例在 `MOCK_LLM=false` 下真实
  装配模型并留下全局 `STATE.llm`；AC2 已改为 `agent.build_agent` no-op
  注入，仅验证告警路径，之后三文件定向 127 passed、全量复跑通过。

## 7. 实现要点

- `server/main.py` 新增两个私有函数，便于单测直接调用：
  - `_warn_sqlite_multi_instance(cluster_ok)`：`cluster_ok` 为真、
    `STATE_BACKEND == "sqlite"` 且 `instance.live_ids()` 排除自身后非空
    时告警，最多列出 5 个对端 ID。
  - `_warn_ldap_weak_transport()`：`ldap_auth.enabled()` 为真且
    （scheme 非 `ldaps` 或 `LDAP_TLS_VALIDATE=false`）时，仅在
    `MOCK_LLM=false`（生产模式）告警；开发模式只记 debug。
- lifespan 中 SQLite 检查紧跟 `instance.register()`；LDAP 检查紧跟
  `AUTH_COOKIE_SECURE` 告警，保持 `[auth]` 前缀一致。
- `tests/test_deployment_warnings_v071.py` 13 个用例：AC1 两项走 lifespan
  集成（预置 `cluster_instances` 活对端行），其余直调私有函数；AC4 以
  文档文本断言锁定两条记录，防止后续编辑回退。
