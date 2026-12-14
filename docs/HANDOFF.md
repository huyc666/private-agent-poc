# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.67**（2026-12-14），容量、超时与配额治理（PLAN 9.7）。
- 分支：`master`（公开基线），跟踪 `origin/master`。v0.65 为 `0c96997`，
  v0.66 为 `7f0f5dc`，v0.67 为 `42a4304`；本次同步不含内部监管领域包与
  取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 开发服务：`http://127.0.0.1:7100` 当前未监听。
- 全量回归（本地开发分支）：**2197 passed / 31 skipped / 7 warnings**
  （648.50s），警告仅为 ldap3 与 LangGraph 弃用提示。
- 公开基线（本工作树）定向回归：**443 passed / 7 skipped**（96.53s），覆盖
  v0.67 容量/超时/配额、preflight、连接器、审批 worker、Agent、配置、认证、
  会话租约、用量、Postgres 迁移、草稿确认及 v0.65/v0.66 资产门禁。

## 2. 已实现：v0.67

Spec：`docs/specs/capacity-timeout-quota-v0.67.md`

- 配置新增：`CHAT_MAX_MESSAGE_CHARS=8000`、`LLM_REQUEST_TIMEOUT=60.0`、
  `LLM_MAX_RETRIES=2`、`CHAT_TURN_TIMEOUT=300.0`、
  `API_RATE_LIMIT_PER_MINUTE=120`、`CHAT_GLOBAL_CONCURRENCY=8`、
  `CHAT_USER_CONCURRENCY=2`、`USER_COST_QUOTA_24H=0`、
  `GLOBAL_COST_QUOTA_24H=0`；非法值 WARNING 回退。
- 消息超长：`/api/chat` 在写会话/审批/usage 前返回
  `413 message_too_long` + `Cache-Control: no-store`；连接器入站返回 `400`。
- 模型超时/重试：`STATE.llm` 显式传入 `timeout`/`max_retries`，超时映射 SSE
  `model_timeout`。
- 整轮墙钟：`stream_reply` 超时取消底层流并记 run `timeout`，SSE
  `turn_timeout`；客户端断连记 `cancelled`，租约/并发槽可靠释放。
- 全 API 限流：`server/limits.py` 固定 60 秒窗口 STATE_DB 原子 UPSERT；超限
  `429 rate_limited`+`Retry-After`，探针 `/api/liveness`、`/api/readiness`
  豁免；State DB 不可用 fail-closed `503 service_unavailable`。
- 并发槽：全局/单用户双作用域原子申请，TTL 60s + 心跳 15s，Postgres 使用
  事务咨询锁防多节点抢槽；HTTP/连接器超限 `429 concurrency_limit`；审批
  worker 拿不到槽返回 `skipped` 不认领。
- 费用配额：滚动 24h 汇总 `prompt_cost + completion_cost`；默认关闭零查询；
  启用后入口与每次模型调用前复检，`429 quota_exceeded` / SSE
  `quota_exceeded`；新增 `usage_records(ts)` 索引。
- preflight 新增 `capacity.model_prices`（fail），现 39 项 / 12 组。
- 新增 `tools/capacity_probe.py` 容量压测脚本；S14 结果 PASS（吞吐 7.46
  req/s、ok p50 1490.3ms / p95 1533.2ms、峰值 global=8 / user=2、残留槽位 0、
  loop lag p95 31.7ms）。
- `tools/migrate_db.py` 将 `api_rate_limits`、`concurrency_slots` 列入 State
  表并标记为瞬态表；`db.PG_TABLES` 现为 21 张。

## 3. 验证

- 本地开发分支红测试：`13 failed, 9 errors in 5.95s`。
- 本地开发分支新增 + preflight：`69 passed, 3 warnings`。
- 本地开发分支语义相邻回归 14 文件：`280 passed, 5 warnings in 80.68s`。
- 本地开发分支最终全量：`2197 passed, 31 skipped, 7 warnings in 648.50s`。
- 公开基线定向回归：`443 passed, 7 skipped, 5 warnings in 96.53s`。

## 4. 待办

- v0.67 已同步到公开基线 `master`；如网络不可用尚未推送，执行
  `git -C .sync-master -c http.proxy= -c https.proxy= push origin master`。
- 下一项按 `docs/PLAN.md` 继续推进。

## 5. 关键文件

```text
server/limits.py                           限流、并发槽、滚动 24h 配额
server/routes/chat.py                      长度/配额/并发预检与槽位生命周期
server/agent.py                            LLM 超时/重试、墙钟、配额与取消
server/approval_worker.py                  审批续跑并发槽
server/connectors.py                       入站长度/配额/并发槽
server/main.py                             全 API 限流中间件接入
server/preflight.py                        capacity.model_prices
tools/capacity_probe.py                    S14 容量压测脚本
tests/test_capacity_timeout_quota_v067.py  v0.67 自动化验收
docs/specs/capacity-timeout-quota-v0.67.md v0.67 spec 与验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -4
Get-NetTCPConnection -LocalPort 7100 -State Listen
```

预期：公开基线工作树分支 `master`；v0.67 已提交；7100 未监听。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.67 容量、超时与配额治理已同步到公开基线 master
（42a4304）；公开基线定向回归 443 passed / 7 skipped，本地开发分支全量
2197 passed / 31 skipped。local/domain-packs 永不推送。
```
