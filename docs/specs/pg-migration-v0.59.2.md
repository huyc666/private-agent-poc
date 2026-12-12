# PostgreSQL 迁移与门控收口（v0.59.2）

## 1. 背景

STATE_DB 的 PostgreSQL 表清单已扩展到 17 张，但一次性迁移工具
`tools/migrate_db.py` 的表来源映射仍停留在 14 张。真实 PG 门控暴露：

- `test_ac8_sqlite_to_postgres_migration_roundtrip` 在
  `tools/migrate_db.py:116` 抛 `KeyError: 'user_memories'`；
- `tests/test_memories.py` 仍调用无参数版 `ensure_postgres_schema()`；
- PG schema 清单断言和迁移样本仍按 14 张表维护。

新增的 `user_memories`、`session_notifications`、`context_summaries`
属于 STATE_DB，但可能不存在于升级前的 SQLite 源库。迁移工具不能因此
拒绝合法的存量升级，也不能把新增表误归到 USAGE_DB。

## 2. 目标与非目标

目标：

- 迁移工具的表来源映射与 `db.PG_TABLES` 完全一致；
- 迁移前校验映射漂移，新增 PG 表未归类时 fail-closed；
- 旧 SQLite 源库缺少后加的可选状态表时仍可迁移；
- 源库存在新增表时完整复制数据；
- 更新 PG 门控与记忆 schema 用例，使真实 PG 门控恢复全绿。

非目标：

- 不改变表结构、业务字段或现有迁移 CLI 参数；
- 不实现增量迁移或重复迁移合并；
- 不自动把目标 PG 中已有的数据与 SQLite 源库合并；
- 不处理更早版本缺失的 12 张基础状态表。

## 3. 设计

### 3.1 表来源

`tools/migrate_db.py` 的 `TABLE_SOURCES` 覆盖全部 17 张表：

- 15 张状态表来自 `state` 源库：原有 12 张，加
  `user_memories`、`session_notifications`、`context_summaries`；
- 2 张用量表 `usage_records`、`run_records` 来自 `usage` 源库。

迁移开始前执行映射一致性校验：

- `db.PG_TABLES` 中每张表必须有来源；
- `TABLE_SOURCES` 不得包含已从 `db.PG_TABLES` 移除的旧表。

任一条件不满足即抛出 `RuntimeError`，避免再次出现运行到复制阶段才
`KeyError` 的情况。

### 3.2 可选状态表

后加入的三张状态表定义为可选迁移表：

```text
user_memories
session_notifications
context_summaries
```

源库缺少可选表时不视为错误，目标库中由 `PG_DDL` 创建的对应表保持为空。
基础 12 张状态表与 2 张用量表仍是必需表，缺失时继续 fail-fast。

### 3.3 复制

目标 schema 先由幂等 `ensure_postgres_schema` 建齐，再检查全部目标表为空。
复制阶段逐表判断源库是否存在该表：存在则按源表列复制，不存在且属于
可选表则跳过。复制完成后再回填 identity 序列并提交。

## 4. 验收标准（AC 账本）

| AC | 标准 | 证据 |
|---|---|---|
| AC1 | `TABLE_SOURCES` 与 `db.PG_TABLES` 一一覆盖，17 张表均归类 | `test_ac13_migration_sources_cover_all_pg_tables` |
| AC2 | PG 表清单漂移时迁移 preflight fail-closed | `test_ac13_migration_source_coverage_rejects_drift` |
| AC3 | 旧 SQLite 缺少 3 张可选状态表时仍通过源库校验 | `test_ac14_migration_source_check_allows_missing_late_tables` |
| AC4 | 旧 SQLite 迁移到 PG 成功，新增目标表保持空表 | `test_ac14_legacy_sqlite_to_postgres_migration_skips_missing_late_tables` |
| AC5 | 新 SQLite 的 17 张表数据完整迁移，行数与内容一致 | `test_ac8_sqlite_to_postgres_migration_roundtrip` |
| AC6 | PG schema 清单精确包含 17 张业务表 | `test_ac7_postgres_schema_inventory_exact` |
| AC7 | 记忆 schema 契约使用带连接参数的 `ensure_postgres_schema` | `test_ac1_user_memories_schema_sqlite_and_postgres` |

## 5. 兼容性

- 旧 SQLite 升级：缺少可选表时继续迁移，不要求手工补表；
- 新 SQLite 升级：新增状态表随迁移一并复制；
- 目标 PG 非空时仍拒绝覆盖；
- SQLite 默认部署路径不受影响；
- CLI 参数与迁移后 identity 序列行为保持不变。

## 6. 验证（2026-12-12）

- 真实 PG 门控：
  `tests/test_state_db_postgres.py tests/test_memories.py
  tests/test_memory_smart.py tests/test_run_task_attribution.py
  tests/test_session_notifications.py` → **46 passed**（23.76s）。
- 本次 AC 定向：AC1/AC2/AC4/AC5/AC6/AC7 对应 7 个用例 →
  **7 passed**（8.35s）。
- 本地全量：`$env:EMBED_BACKEND='openai'; python -m pytest -q`
  → **2079 passed / 29 skipped**（228.15s）。
