# PostgreSQL 备份恢复与升级安全（v0.61）

日期：2026-12-12　来源：`docs/HANDOFF.md` 待办「v0.61 PostgreSQL 备份恢复与升级安全」
状态：**已实现并完成真实演练（AC1-AC9 自动化通过；AC10-AC12 已实测）**

流程档位：PLAN 功能（L）；裁剪：页面原型/页面人工测试（纯后端 CLI/运维工具，无页面）；
spec 独立评审：**已完成**（新增对外 CLI、备份/恢复与部署门禁，跨 `tools/`、`server/preflight.py`、部署文档）；
评审报告：`docs/reviews/2026-12-12-plan-v0.61-spec-review.md`。

## 1. 背景与目标

当前生产部署只在小范围文档中写了「备份 PostgreSQL 数据卷」，没有可执行工具、
校验和、保留策略、恢复验证或演练记录：

- `docs/PRODUCTION.md:204`、`docs/DEPLOY_RUNBOOK.md:200` 只有人工备份提示；
- `tools/migrate_db.py:32-44` 的 `_backup()` 只备份 SQLite 源库，不覆盖 PostgreSQL；
- `server/db.py:32-38` 的 17 张业务表清单（DDL 从 `:40` 起）与 LangGraph checkpointer 表都在 PostgreSQL 中，
  仅备份数据卷无法证明备份可恢复，也无法验证版本升级后的回滚路径。

本机现状（2026-12-12 实测）：Windows 宿主机没有 `pg_dump` / `pg_restore`；
kiri 容器 `pap-replica-pg` 内 PostgreSQL 16.16 自带两个客户端；
`agent_poc` 当前约 10 MB。因此 v0.61 不能假设宿主机有 PostgreSQL 客户端。

目标：

- 提供可重复执行的 PostgreSQL 在线逻辑备份，生成校验和、清单和原子备份集；
- 提供只向空库恢复的安全恢复命令，并能恢复到临时库做自动校验；
- 提供保留策略与部署前门禁，缺最新已校验备份时升级自检失败；
- 在真实 kiri 两节点环境完成备份/恢复、RPO/RTO、滚动升级与回滚演练；
- 把备份、恢复、升级、回滚操作固化为可审计的运维文档。

默认可靠性目标（已于 2026-12-12 确认）：

- **RPO ≤ 24h**：日常每日备份 + 每次升级前强制备份；
- **RTO ≤ 30min**：当前 10 MB 级数据，从选择备份到新库可登录、可对话。

## 2. 需求分析与约束条件

### 2.1 功能边界

做：

- 从同一 PostgreSQL 实例备份一个或多个逻辑数据库：`state`、`usage`、
  `checkpointer`；相同 URL 去重，一个数据库只导一次，清单记录它承担的角色；
- 使用 `pg_dump --format=custom` 生成单一备份集，内含 dump、SHA-256、manifest；
- 备份集先写 staging 目录，全部成功后再原子改名为正式目录；
- 备份加进程锁，避免两个 cron/人工任务同时写同一目录；
- 恢复前强制校验 manifest、文件存在性和 SHA-256；目标库非空则拒绝；
- 恢复到临时库后校验 schema 指纹、表集合和关键表可查询，完成后删除临时库；
- 按保留天数和最少保留份数清理旧备份集，永不删除最新一份已校验备份；
- `tools/preflight.py` 增加 `backup.latest_verified` 检查；
- 真实环境演练并记录 RPO/RTO、滚动升级和回滚结果。

不做：

- 不做 WAL 归档、PITR、物理基础备份、流复制或自动主备切换；
- 不提供覆盖线上库的原地恢复；恢复工具只写空库，生产切换由运维改连接串/切库；
- 不把备份上传对象存储，不做应用层加密或不可变存储；离机复制与介质加密由部署方承担；
- 不做跨多个 PostgreSQL 实例的一致性快照；v0.61 只支持同一实例上的多个数据库；
- 不备份 Langfuse 数据库、日志、`data/`、`uploads/`、`outputs/`、`kb/` 文件资产；
- 不实现自动 schema 迁移引擎；滚动升级以「N-1 向后兼容 + 运维流程」保证；
- 不改变 SQLite 后端的备份方式，也不改变现有 `tools/migrate_db.py` 的 SQLite→PG 语义。

### 2.2 约束

- **敏感值红线**：连接串、密码、token 不得出现在日志、manifest、异常文本或命令行参数，
  备份、恢复、临时库校验均适用；备份/恢复/校验命令只接受角色名（如 `--target state`），
  URL 从进程环境变量或受保护的目标文件读取；密码只通过子进程环境变量传递，
  manifest 只记录数据库名和角色，不记录 host/user。
- **fail-closed**：manifest 缺失/损坏、校验和不匹配、目标库非空、schema 指纹不一致时
  一律退出非 0，不尝试“尽量恢复”。
- **旁路不阻塞**：备份/恢复是独立 CLI，不进入对话主链路；失败只影响部署门禁，不影响在线服务。
- **不新增 Python 依赖**：使用标准库 + 已有 `psycopg`，调用 PostgreSQL 客户端二进制。
- **双平台**：Windows 与 Linux 宿主均可运行；无本地客户端时通过 `kiri`/`docker exec`
  在 PostgreSQL 容器内执行 `pg_dump`/`pg_restore`，二进制经 stdin/stdout 流式传输。
- **权限最小化**：备份只需目标库 `CONNECT` + `USAGE` + 表 `SELECT`；自动恢复校验需要
  目标实例的 `CREATEDB`（或提供维护库连接）。权限不足时必须给出可执行提示。
- **备份介质**：默认写 `TOOL_WORKSPACE` 之外的平台数据目录（Windows
  `%LOCALAPPDATA%\PAP\backups`，Linux `~/.local/state/pap/backups`），
  可用 `BACKUP_DIR` 覆盖；实现须拒绝把 `BACKUP_DIR` 放进 `TOOL_WORKSPACE`，
  除非显式设置 `BACKUP_ALLOW_WORKSPACE=1`。该目录与 PG 数据卷必须分离，
  并由部署方复制到异机/NAS。备份文件含业务数据，目录权限须限制为服务账号（0700）。
- **兼容性**：现有 `/api/health`、chat、preflight 的既有字段与退出码不变；
  新 preflight 检查在 `STATE_BACKEND`、`USAGE_BACKEND`、`CHECKPOINTER` 任一为
  `postgres` 时启用；三者均非 PostgreSQL 时跳过。

### 2.3 已确认决策（原待澄清问题）

| 编号 | 问题 | 推荐默认 | 影响 |
|---|---|---|---|
| Q1 | RPO/RTO 是否按 24h / 30min 作为 v0.61 验收目标？ | 是；升级前另做即时备份 | 决定保留策略与演练通过线 |
| Q2 | 默认保留 14 天、至少 3 份已校验备份？ | 是 | 决定磁盘占用与 `preflight` 阈值 |
| Q3 | 默认备份目录放在工作区外，由运维复制到异机？ | 是；`BACKUP_DIR` 可覆盖，禁止默认进 `TOOL_WORKSPACE` | 决定工具默认值与目录权限 |
| Q4 | `preflight.py` 在“无 24h 内已校验备份”时直接 fail？ | 是；三者均非 PostgreSQL 时 skip | 决定升级门禁强度 |
| Q5 | 滚动升级采用「N-1 只做加法 schema 变更」策略，破坏性变更拆两版？ | 是 | 决定升级/回滚演练边界 |

**确认结论（2026-12-12）**：Q1-Q5 全部采用推荐默认值。Q3 经独立评审后修订为
「默认工作区外 + `BACKUP_DIR` 覆盖」，避免模型通过 `read_text_file` 读取备份介质。

## 3. 关键技术与选型决策

### 3.1 逻辑备份而非数据卷快照

候选：

- 直接复制 PostgreSQL 数据卷：快、但必须停库，且无法验证跨版本可恢复性；
- `pg_dump` 自定义格式：在线一致性快照、单文件、可用 `pg_restore` 选择对象；
- `pg_basebackup`：适合物理备份/PITR，但需要复制槽、WAL 和更多运维设施。

选定 **`pg_dump --format=custom`**。当前数据量小，逻辑备份足以满足 RPO/RTO；
自定义格式支持 `pg_restore --list`、并行恢复和 `--single-transaction`，便于自动校验。

### 3.2 客户端发现与容器执行

客户端解析顺序：

1. 显式环境变量 `PG_DUMP_BIN` / `PG_RESTORE_BIN`；
2. 宿主机 `PATH`；
3. `PAP_PG_CONTAINER` 指定的容器；
4. 自动探测常见容器名 `poc-postgres`、`pap-replica-pg`（存在且在运行时）。

选定客户端后先执行 `pg_dump --version` / `pg_restore --version` 并与源服务器
`server_version_num` 比较：`pg_dump` 主版本低于源服务器时直接失败；`pg_restore`
主版本低于备份集记录的 `pg_dump_version` 时直接失败。版本无法确定时同样 fail-closed。

容器模式规则：

- 引擎优先 `kiri`，其次 `docker`；
- `pg_dump` 通过 `exec ... pg_dump` 写 stdout，Python 直接落盘；
- `pg_restore` 从 stdin 读备份，使用 `exec -i`；
- 容器内默认连接 `127.0.0.1:5432`，可用 `PAP_PG_CONTAINER_HOST/PORT` 覆盖；
  只复用 URL 中的用户名、密码、数据库名和 SSL 参数；
- 密码通过 `exec -e PGPASSWORD`（只传变量名，不把值放进 argv）注入。

同一备份集只允许一个 `(host, port)` 源；发现多个实例时直接失败并提示拆分备份。
这是 v0.61 的显式边界，不伪装成跨实例一致性备份。

### 3.3 备份集布局与原子性

```text
$BACKUP_DIR/
  .backup.lock
  .staging-20261212T201500Z/          # 成功后原子改名为正式目录
  pap-pg-20261212T201500Z/
    manifest.json
    agent_poc.dump
    agent_poc.dump.sha256
```

`manifest.json` 关键字段：

```json
{
  "format": "pap-pg-backup/1",
  "backup_id": "20261212T201500Z",
  "created_at": "2026-12-12T20:15:00Z",
  "server_version": "16.16",
  "pg_dump_version": "16.16",
  "databases": [
    {
      "name": "agent_poc",
      "roles": ["state", "usage", "checkpointer"],
      "dump": "agent_poc.dump",
      "sha256": "...",
      "bytes": 1048576,
      "schema_sha256": "...",
      "table_count": 21,
      "source_row_counts": {"messages": 120, "audit_log": 300}
    }
  ],
  "verification": {
    "status": "passed",
    "verified_at": "2026-12-12T20:16:10Z",
    "restored_row_counts": {"messages": 120, "audit_log": 300}
  }
}
```

- `source_row_counts` 仅作参考，不参与严格相等比较；dump 开始后仍可能有在线写入。
- `schema_sha256` 由表、列、类型、可空性、默认值的规范化排序结果计算，恢复校验必须相等。
- `dump`/`.sha256` 路径必须是备份集目录内的单层相对文件名；出现 `..`、绝对路径、
  分隔符或越界路径时按 manifest 损坏处理。
- 只有全部数据库均恢复校验通过且 `verification.status == "passed"` 的备份集才算
  “可部署门禁使用”；任一数据库失败即整体失败并清理全部临时库。
- 正式目录存在即代表备份集完整；staging 目录在异常时清理，不参与保留策略。
- `.backup.lock` 为 JSON：`{"pid": <int>, "created_at": "<UTC>"}`；进程退出或崩溃后，
  若 PID 不存在或锁超过 60 分钟，下一次运行可安全接管并清理遗留 `.staging-*`。

### 3.4 备份命令

```text
python tools/pg_backup.py --verify --json
python tools/pg_backup.py --target state --target usage --retention-days 14 --min-keep 3
```

- 无 `--target` 时自动解析 `STATE_DATABASE_URL`/`USAGE_DATABASE_URL`/
  `CHECKPOINTER` 对应的数据库；相同 URL 去重。
- `--verify` 在备份完成后立即执行 3.5 的临时库校验。
- 默认 `--retention-days 14 --min-keep 3`，备份成功后清理过期集合。
- `--json` 输出仅含备份集路径、数据库名、字节数、耗时和校验状态，不含连接串。

### 3.5 恢复与临时库校验

```text
python tools/pg_restore.py --set <BACKUP_DIR>/pap-pg-20261212T201500Z --target state
python tools/pg_restore.py --set <BACKUP_DIR>/pap-pg-20261212T201500Z --verify-only --target state
```

恢复规则：

- 先校验 manifest 格式、文件存在、SHA-256；
- 默认只恢复到空库：允许系统 schema（`pg_catalog`、`information_schema`、`pg_toast`）
  和新建数据库自带的空 `public` schema；`public` 及任何用户 schema 中不得存在表、
  序列、视图、类型、函数、扩展等用户对象。非空直接拒绝，不自动 `--clean`；
- `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges`；
- 多数据库备份集用可重复的 `--target <role>` 选择角色；URL 从
  `PAP_RESTORE_<ROLE>_DATABASE_URL`（回退到 `STATE_DATABASE_URL` /
  `USAGE_DATABASE_URL` / `DATABASE_URL`）或 `--targets-file <path>` 读取，
  缺映射即失败；`--targets-file` 必须是受保护文件，内容不得回显；
- 恢复后执行 `ANALYZE` 可选，不作为验收条件。

`--verify-only`：

1. 从目标 URL 或 `PAP_RESTORE_MAINTENANCE_DATABASE_URL` / 受保护文件建立维护连接；
   不接受把维护库 URL 直接放在命令行参数；
2. 为每个数据库创建临时库 `pap_verify_<12位哈希>_<角色>`；
3. 恢复并比较全部数据库的 `schema_sha256`、表集合，查询 `messages`、`session_meta`、
   `approvals`、`checkpoints`（存在时）各一次 `SELECT 1` 或 `COUNT(*)`；
4. 全部数据库通过才算 `passed`；任一失败即整体失败，并在 `finally` 中
   `DROP DATABASE ... WITH (FORCE)` 清理本工具创建的全部临时库；
5. 不修改源库、不删除任何非本工具创建的数据库。

### 3.6 保留策略

- 只清理以 `pap-pg-` 开头、结构完整且 manifest 可读的备份集；
- 保留所有未超过 `retention_days` 的集合；
- 始终保留最新一份已校验集合；最新一份未校验集合也保留，但 `preflight` 不会把它算作可用备份；
- `min_keep` 只统计 `verification.status=passed` 的集合；不足时停止删除；
- 删除是整目录删除，不做单文件修剪；
- 清理失败只告警，不把已成功的备份改为失败。

### 3.7 部署门禁

`server/preflight.py` 新增：

- 检查 id：`backup.latest_verified`，分组 `backup`；
- 触发条件：`STATE_BACKEND=postgres`、`USAGE_BACKEND=postgres` 或
  `CHECKPOINTER=postgres` 任一成立；
- 通过条件：`BACKUP_DIR` 中**最新一份 `verification.status=passed` 的备份集**
  manifest 有效、dump 校验和匹配、
  `verification.status=passed`，且 `verified_at` 距今 ≤ `BACKUP_MAX_AGE_HOURS`（默认 24）；
- 失败提示：给出 `python tools/pg_backup.py --verify` 命令；
- 三者均非 PostgreSQL 时返回 `skip`，不制造虚假告警；
- `--skip-network` 只跳过网络检查，不跳过本地备份门禁。

发布清单规定：`python tools/preflight.py --strict` 通过后才可启动新版本。
该门禁是部署流程门禁，不在应用启动时强制，避免服务因备份介质暂时不可读而无法启动。

### 3.8 升级与回滚策略

滚动升级（两节点示例）：

1. 升级前执行 `pg_backup.py --verify`，并复制备份集到异机；
2. 从负载均衡摘除节点 A，等待在途请求结束/租约释放；
3. 停止 A，部署新版本，启动后检查未登录/登录健康检查、`state_db`、`usage_db`；
4. 用真实会话做一次 `session → token → done` 对话，并确认历史可读；
5. A 重新加入负载均衡，观察至少一个心跳周期；
6. 对节点 B 重复 2-5；任一步失败立即停止扩面并按回滚处理。

Schema 兼容规则：

- 新旧版本并行期间，schema 变更必须向后兼容：只允许新增表、新增可空列或带默认值列、
  新增索引；禁止同版本删除/改名/收窄类型/加不可空无默认列；
- 破坏性变更拆成 expand/contract 两版：先加新结构并双写/回填，下一版再删旧结构；
- 版本说明必须标注 schema 变更类型；无标注按“不兼容”处理，禁止滚动升级。

回滚：

- 加法 schema 变更：直接回退旧镜像/旧代码，数据库保留；
- 破坏性变更：用已验证备份恢复到新数据库，切换 `STATE_DATABASE_URL`、
  `USAGE_DATABASE_URL`、`DATABASE_URL` 后启动旧版本；不覆盖原库；
- 回滚后必须重跑健康检查、真实对话和 `preflight.py --strict`。

### 3.9 RPO/RTO 演练

在 kiri 两节点 + 共享 PostgreSQL 环境实测：

- 备份耗时：从命令开始到备份集完成；
- 校验耗时：临时库恢复 + schema/关键表校验；
- RTO：从选定备份到临时库健康、可登录、可完成一次对话；
- RPO：最近一次通过校验的备份时间与演练开始时间的差；
- 滚动升级：逐节点重启，记录摘流、恢复、会话连续性；
- 回滚：恢复备份到新库并切换连接串，记录可用时间。

结果写入本文 §7 与 `docs/BACKUP_RESTORE.md` 的演练记录。

**2026-12-12 实测结果**：备份集 `20261212T132954Z`（55,838 字节）生成并通过
临时库校验，命令总耗时 5.1s（备份 4.2s + 校验约 0.9s）；恢复耗时 2.66s。
演练开始时先做即时备份，RPO≈0；AC12 回滚前 `backup.latest_verified` 显示
备份年龄 0.1h。两节点滚动重启各约 9s/7s，期间另一节点对话正常；恢复到
`pap_rollback_ac12_2133` 后旧版 v0.60（`8d81a0d`）健康检查与对话均通过。
端到端含一次旧版启动参数排查仍远低于 30min RTO。详见 §7。

## 4. 验收标准（AC 账本）

| AC | 验证方式 | 用例/留证 | 红态 | 实现证据 | 收敛 |
|---|---|---|---|---|---|
| AC1 | 单测 | `test_ac1_backup_roles_are_deduped_by_database_url` | 红态 | 定向 19 passed / 1 skipped | 已收敛 |
| AC2 | 单测 | `test_ac2_backup_set_is_atomic_and_checksummed` | 红态 | 定向 19 passed / 1 skipped；verify 失败不发布正式目录 | 已收敛 |
| AC3 | 单测 | `test_ac3_failed_backup_removes_staging_and_lock` | 红态 | 定向 19 passed / 1 skipped | 已收敛 |
| AC4 | 单测 | `test_ac4_retention_keeps_latest_and_minimum_sets` | 红态 | 定向 19 passed / 1 skipped | 已收敛 |
| AC5 | 单测 | `test_ac5_restore_refuses_bad_checksum_and_nonempty_target` | 红态 | 定向 19 passed / 1 skipped | 已收敛 |
| AC6 | 集成测（`RUN_PG_TESTS=1`） | `test_ac6_restore_to_empty_database_with_public_schema` | 红态 | 真实 PG 16.16/kiri `pap-replica-pg` 1 passed | 已收敛 |
| AC7 | 单测 + 集成测 | `test_ac7_verify_restore_drops_temp_database_on_failure` | 红态 | 定向 19 passed / 1 skipped；真实 `--verify` 链路 passed | 已收敛 |
| AC8 | 单测 | `test_ac8_preflight_requires_fresh_verified_backup` | 红态 | 定向 19 passed / 1 skipped；组合定向 83 passed | 已收敛 |
| AC9 | 单测 | `test_ac9_backup_and_restore_do_not_leak_credentials` | 红态 | 定向 19 passed / 1 skipped；容器 `-e` 仅传变量名 | 已收敛 |
| AC10 | 手工实测 | §7 演练记录：备份 + 临时库校验 + RPO/RTO 实测 | 手工留证 | 备份 4.2s/总 5.1s；恢复 2.66s；RPO≈0；RTO<30min | 已收敛 |
| AC11 | 手工实测 | §7 演练记录：两节点滚动升级，逐节点健康与真实对话 | 手工留证 | A 停 9.03s、B 停约 7s；另一节点对话成功；重启后健康 | 已收敛 |
| AC12 | 手工实测 | §7 演练记录：备份恢复到新库并切换连接串完成回滚 | 手工留证 | `pap_rollback_ac12_2133` 恢复+旧版 v0.60 健康/对话通过 | 已收敛 |

AC 说明：

- AC1：`STATE_DATABASE_URL`、`USAGE_DATABASE_URL`、`DATABASE_URL` 指向同一库时
  只生成一个 dump，`roles` 合并为 `state`、`usage`、`checkpointer`。
- AC2：失败注入前不得出现正式目录；成功后 dump、sha256、manifest 齐全，
  且 SHA-256 可被标准工具复核。
- AC3：任一步失败后 staging 删除、锁释放，重复执行可成功。
- AC4：过期集合被删，但最新集合、最新已校验集合和 `min_keep` 份已校验集合始终保留；
  staging 不参与清理。
- AC5：manifest 缺失、sha 不匹配、目标库有用户表/序列/视图/函数、dump 路径越界
  均非 0 退出且不执行 restore。
- AC6：仅含系统 schema 和空 `public` 的新库可恢复；恢复后 schema 指纹一致，
  `messages`/`session_meta`/`approvals` 可查询。
- AC7：临时库恢复失败时仍删除临时库；不遗留 `pap_verify_*` 数据库。
- AC8：无备份/未校验/超过 24h 均 fail；最新备份未校验但较旧备份仍新鲜已校验时 pass；
  `STATE_BACKEND`、`USAGE_BACKEND`、`CHECKPOINTER` 任一为 postgres 即触发；
  三者均 SQLite/内存时 skip；`--skip-network` 不跳过该检查。
- AC9：连接串密码不出现在备份/恢复/校验的日志、manifest、JSON、异常、dry-run 输出
  和子进程 argv/stderr 中；默认 `BACKUP_DIR` 不在 `TOOL_WORKSPACE` 内，
  `read_text_file` 不能读取 dump/manifest。
- AC10-AC12：留证必须包含命令、时间戳、备份集名、耗时、健康/对话结果；
  不得只写“演练通过”。

## 5. 红测试清单

新增 `tests/test_backup_restore_v061.py`：

```text
test_ac1_backup_roles_are_deduped_by_database_url
test_ac2_backup_set_is_atomic_and_checksummed
test_ac3_failed_backup_removes_staging_and_lock
test_ac4_retention_keeps_latest_and_minimum_sets
test_ac5_restore_refuses_bad_checksum_and_nonempty_target
test_ac6_restore_to_empty_database_with_public_schema
test_ac7_verify_restore_drops_temp_database_on_failure
test_ac8_preflight_requires_fresh_verified_backup
test_ac9_backup_and_restore_do_not_leak_credentials
test_guard_backup_rejects_multiple_pg_instances
test_guard_backup_rejects_older_pg_dump
test_guard_restore_never_drops_non_tool_database
test_guard_backup_rejects_manifest_path_traversal
test_guard_backup_recovers_stale_lock_and_staging
test_guard_verify_failure_does_not_publish_backup
test_guard_restore_prefers_pap_restore_env
test_guard_restore_requires_all_targets
test_guard_verify_restore_cleans_all_temp_databases_on_partial_failure
test_guard_documented_cli_entrypoints_run_as_scripts
```

门控：

- AC6、AC7 的真实 restore 用例沿用 `RUN_PG_TESTS=1`，无 PostgreSQL 时 skip；
- 其余用例用临时目录、假 `pg_dump`/`pg_restore` 脚本或 monkeypatch 子进程，
  不依赖真实数据库；
- 既有 `tests/test_preflight.py` 增补 AC8 用例，若文件名不同则以实际文件为准。

**红态：已执行（见 §6）。**

## 6. 红/绿运行记录

基线（v0.60 收尾，HEAD `8d81a0d`）：

```text
$env:EMBED_BACKEND='openai'; python -m pytest -q
2091 passed, 29 skipped, 4 warnings in 247.67s
```

```text
$env:EMBED_BACKEND='openai'; python -m pytest -q tests/test_backup_restore_v061.py
1 failed, 1 skipped, 14 errors in 4.28s
```

分类与预期对照：

- 14 errors：`tools.pg_backup` / `tools.pg_restore` 尚未创建，fixture 按预期失败；
- 1 failed：`server.preflight._check_backup_latest_verified` 尚未实现；
- 1 skipped：AC6 真实 PostgreSQL 恢复用例要求 `RUN_PG_TESTS=1` 与 `PAP_TEST_PG_URL`；
- 无“实现存在但断言不符”的失败，红态符合预期。

## 7. 收敛结论

当前状态：**已收敛（AC1-AC12 全部通过）**。

- Q1-Q5 已确认；独立评审已完成并落 `docs/reviews/2026-12-12-plan-v0.61-spec-review.md`；
- 已吸收 5 项阻塞修订（恢复凭据、空 `public`、checkpointer 门禁、备份目录、已校验口径）；
- 红测试已落并记录红运行（初始 16 个用例：14 errors / 1 failed / 1 skipped，均为预期红态）；
- AC1-AC9 已实现并通过自动化测试；AC6 在真实 PostgreSQL 16.16 上通过；
- AC10 已完成真实验证：备份集 `20261212T132954Z`，55,838 字节，备份 4.2s，
  命令总耗时 5.1s，`verification.status=passed`；恢复 2.66s；RPO≈0；
  `backup.latest_verified` 显示 0.1h；RTO 远低于 30min；
- AC11 已完成：停 A 9.03s 期间 B 同一会话对话成功；停 B 约 7s 期间 A 对话成功；
  两节点重启后 `status=ok`、`state_db=ok`、`usage_db=ok`，`session_locks` 为空；
- AC12 已完成：恢复到 `pap_rollback_ac12_2133`，marker 会话 2 条消息存在；
  旧版 v0.60（HEAD `8d81a0d`）在 7203 启动，健康检查与 `session → token → done`
  对话通过；`preflight --only backup.latest_verified --strict` 通过；事后已清理
  临时库、旧版 worktree 与进程；
- 演练中发现并修复 `python tools/pg_backup.py` / `pg_restore.py` 脚本模式
  `sys.path` 缺少仓库根目录的问题，新增 CLI 入口回归用例；

实现后验证记录：

```text
$env:EMBED_BACKEND='openai'; python -m pytest -q tests/test_backup_restore_v061.py tests/test_preflight.py tests/test_tools_builtin.py
83 passed, 1 skipped in 12.13s

$env:RUN_PG_TESTS='1'; $env:PAP_TEST_PG_URL='postgresql://postgres:postgres@127.0.0.1:55432/postgres'
python -m pytest -q tests/test_backup_restore_v061.py::test_ac6_restore_to_empty_database_with_public_schema
1 passed in 14.59s

$env:EMBED_BACKEND='openai'; python -m pytest -q
2109 passed, 30 skipped, 4 warnings in 241.49s
```

真实 `backup --verify` 演练生成 `pap-pg-<UTC>`，manifest
`verification.status=passed`；临时校验库在 finally 中删除。

## 8. 关联文件（实际）

```text
tools/pg_backup.py                 新增：备份、校验和、manifest、保留策略
tools/pg_restore.py                新增：空库恢复、临时库校验
server/preflight.py                新增 backup.latest_verified
tools/preflight.py                 展示与退出码沿用
server/config.py                   新增 BACKUP_DIR/BACKUP_MAX_AGE_HOURS 等
.env.example                       补充备份配置说明
.gitignore                         忽略仓库内 backups/（仅显式覆盖时使用）
docs/BACKUP_RESTORE.md             新增：备份/恢复/升级/回滚 runbook
docs/PRODUCTION.md                 更新备份与回滚章节
docs/DEPLOY_RUNBOOK.md             更新升级前备份门禁
tests/test_backup_restore_v061.py  新增 AC1-AC9 用例
```
