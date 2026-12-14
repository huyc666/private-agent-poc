# Spec — 包市场远端索引 https-only 收紧（v0.70）

> 状态：**已验收**（2026-12-14）。来源：`docs/PLAN.md` 10.2、
> `docs/reviews/2026-12-14-comprehensive-review.md`。
> 前置：v0.69 已完成。

## 1. 背景与问题

`server/pack_market.py` 的远端索引与 zip 下载改造前允许 `http://` 与
`https://`。虽然 sha256 校验、同源校验、包签名与人工审批可兜底，但明文
HTTP 会暴露索引内容与包元数据，并扩大链路被篡改或监听的风险面。

内网仍有少量只提供 HTTP 的包分发站，因此需要保持显式、可审计的兼容
入口，而不是完全禁止。

## 2. 目标与非目标

### 2.1 目标

- 远端索引 URL 默认只允许 `https://`；`http://` 在未显式配置时直接拒绝，
  且不发起网络请求。
- 新增 `PACK_MARKET_ALLOW_INSECURE_HTTP`（默认 `false`）。显式设为真时，
  允许 `http://` 索引及其同源 zip 地址；启动时记录明确 WARNING。
- 同源校验、sha256 校验、包签名校验与审批语义保持不变。

### 2.2 非目标

- 不改内置索引目录的本地文件行为。
- 不改变远端不可达/解析失败时的 fail-closed 行为。
- 不新增 TLS 校验弱化开关，也不新增依赖。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 新增布尔配置 `PACK_MARKET_ALLOW_INSECURE_HTTP`，默认 `false` | 默认安全，兼容需求须明确 opt-in |
| D2 | `http` opt-in 同时约束索引 URL 与 zip URL；zip 仍须同源 | 避免只放行索引却在下载链路留下旁路 |
| D3 | HTTP 仅在 opt-in 时允许；启动日志提示明文风险 | 与 `AUTH_COOKIE_SECURE` 的启动告警惯例一致 |

## 4. 验收标准

- **AC1**：默认配置下，`PACK_MARKET_REMOTE_INDEX_URL=http://...` 被拒绝，
  错误信息明确说明仅支持 HTTPS 及 opt-in 配置项；不触发 `urlopen`。
- **AC2**：默认配置下，`https://...` 远端索引正常解析，同源 HTTPS zip
  条目保留。
- **AC3**：`PACK_MARKET_ALLOW_INSECURE_HTTP=true` 时，HTTP 索引及同源 HTTP
  zip 可解析；不同源 zip 仍被跳过。
- **AC4**：启动时若 opt-in 为真且远端索引为 HTTP，lifespan 记录含
  `PACK_MARKET_ALLOW_INSECURE_HTTP` 的 WARNING；HTTPS 或未 opt-in 不告警。
- **AC5**：既有包市场测试（含 sha256、签名、审批、解包防护）全部通过。

## 5. 影响面

- 修改：`server/config.py`、`server/pack_market.py`、`server/main.py`、
  `tests/test_pack_market.py`、`.env.example`、README、DEPLOYMENT、
  FEATURES、`docs/PLAN.md`、`docs/HANDOFF.md`。
- 不涉及数据库结构与接口协议变更。

## 6. 验证记录

- 红基线：实现前运行 `python -m pytest -q tests/test_pack_market.py -k "v070 or ac6"`
  → **4 failed, 3 passed**（默认 HTTP 未拒绝且仍触发网络访问；opt-in 配置项不存在）。
- 定向回归：`tests/test_pack_market.py tests/test_pack_lifecycle.py
  tests/test_packsign.py` → **51 passed**（13.20s；最终 conftest 隔离
  改动后复跑 11.73s）；v0.70 子集 → **7 passed**。
- 全量回归：`python -m pytest -q` → **2219 passed, 32 skipped, 7 warnings**
  （780.09s）；警告仅为 ldap3 与 LangGraph 既有弃用提示。
- AC 覆盖：AC1/AC4 由默认拒绝与启动告警用例覆盖；AC2/AC3 由 HTTPS 解析、
  HTTP opt-in 同源及异源跳过用例覆盖；AC5 由包市场、生命周期与验签测试覆盖。
