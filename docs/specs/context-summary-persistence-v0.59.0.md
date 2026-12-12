# 多副本会话上下文一致性（v0.59.0）

## 1. 背景

会话、审批、租约与审计已落到 STATE_DB，但上下文压缩摘要仍只存在
`server/agent.py` 的进程内 `_compact_cache`。多副本部署时，请求换到另一
副本后读不到已有摘要，模型视野会从「摘要 + 近期窗口」退化为纯窗口裁剪，
表现为跨副本对话失忆、重复摘要和 token 浪费。

本版只解决摘要的跨副本一致性，不改变摘要生成提示词、触发阈值和窗口算法。

## 2. 目标与非目标

目标：

- 同一会话的压缩摘要写入 STATE_DB，任一副本可读取；
- 摘要绑定会话 `generation`，删除后的旧代际写入 fail-closed；
- 会话删除时物理清除摘要；
- DB 不可用时回退进程内缓存/纯窗口模式，不阻断对话。

非目标：

- 不解决 LangGraph checkpointer 自身的多副本一致性（生产仍要求
  `CHECKPOINTER=postgres`）；
- 不实现摘要的实时广播或主动失效；同代际并发写按后写覆盖；
- 不迁移或重算历史会话摘要，首次读取缺失时按正常压缩流程生成。

## 3. 设计

### 3.1 存储

新增 STATE_DB 表 `context_summaries`：

| 列 | 类型 | 说明 |
|---|---|---|
| `session_id` | TEXT PK | 会话 ID |
| `summary` | TEXT | 当前滚动摘要 |
| `count` | INTEGER | 已摘要的消息条数 |
| `generation` | INTEGER | 写入时的会话代际 |
| `version` | INTEGER | 摘要格式版本，当前为 1 |
| `updated` | REAL / DOUBLE PRECISION | 写入时间 |

`server/context_summary.py` 负责建表、读写与删除；SQLite 保持零额外组件，
PostgreSQL 同步加入 `db.PG_TABLES` 与 `db.PG_DDL`。

### 3.2 读取

`get(session_id)` 只返回同时满足以下条件的行：

- 会话未删除（`session_meta.deleted IS NULL`，无 meta 行视为活跃）；
- 有 `session_meta` 行时，摘要代际与当前会话代际一致；
- `version` 等于 `SUMMARY_VERSION`。

读取到摘要时写入进程内 `_compact_cache`，保留既有 `_pre_model_hook` 的
零改动路径；后续轮次不再重复读库。

### 3.3 写入

`save(session_id, summary, count, generation)` 在写库前校验：

- 无 `session_meta` 行时只接受代际 0；
- 有 meta 行时必须未删除且 `generation` 相同；
- 同代际重复写入允许，更新为最新摘要。

`prepare_compaction(session_id, generation)` 在 LLM 摘要成功后写穿数据库；
写穿失败只记日志，仍保留本次进程内缓存，避免影响当前回复。代际校验失败
（会话已删除/已换代）则丢弃本次摘要，不再写进程内缓存。

### 3.4 删除

`_purge_session` 在写 tombstone、删除消息、清理审批与租约后，调用
`context_summary.delete(session_id)` 物理删除摘要。极端并发下仍有晚到
写入时，`deleted` 校验会 fail-closed；删除摘要本身失败只记日志，残留行
因 tombstone 与代际校验不可读。

### 3.5 失败语义

- 读库异常：视为无持久化摘要，继续使用进程内缓存；
- 写库异常：保留进程内缓存，当前副本本轮仍可正常压缩；
- 删除清理异常：记日志后继续，tombstone 已阻止读取；
- 摘要可重建，因此任何 DB 故障都不应中断对话。

## 4. 验收标准（AC 账本）

| AC | 标准 | 证据 |
|---|---|---|
| AC1 | 摘要可写入并读取，字段完整 | `test_context_summary_roundtrip_and_delete` |
| AC2 | 会话删除后读取不到摘要 | 同上；`test_context_summary_rejects_stale_generation_and_tombstone` |
| AC3 | 旧代际与 tombstone 写入被拒 | `test_context_summary_rejects_stale_generation_and_tombstone` |
| AC4 | 清空进程内缓存后，压缩准备可从 DB 恢复摘要 | `test_prepare_compaction_loads_persisted_summary` |
| AC5 | 新摘要成功生成后写穿 DB | `test_prepare_compaction_write_through_to_db` |
| AC6 | 会话删除端点清除持久化摘要 | `test_ac3_purge_covers_all_stores` |
| AC7 | PostgreSQL DDL 与表清单包含新表 | `test_postgres_ddl_includes_context_summaries` |

## 5. 兼容性

- SQLite 老库首次访问时自动建表，无需手工迁移；
- PostgreSQL 启动时由幂等 `PG_DDL` 建表；
- 不改变现有 API、SSE 事件与前端行为；
- `version` 预留摘要格式升级：升级后旧行自动失效，由新版本重新生成。
