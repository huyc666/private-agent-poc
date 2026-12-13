# PostgreSQL 备份、恢复与升级安全

适用版本：v0.64。数据库默认目标：RPO ≤ 24 小时，RTO ≤ 30 分钟；
文件资产 RPO 由部署方的共享存储快照/复制策略决定，须单独声明。

## 1. 备份

```powershell
$env:EMBED_BACKEND = "openai"
python tools/pg_backup.py --verify --json
```

- 自动读取 `STATE_BACKEND` / `USAGE_BACKEND` / `CHECKPOINTER`，同一数据库 URL
  只 dump 一次，manifest 记录 `state`、`usage`、`checkpointer` 角色。
- 备份集格式：`pap-pg-<UTC>/manifest.json` + `<db>.dump` + `.sha256`。
  先写 `.staging-*`，全部校验完成后原子改名。
- 默认目录：Windows `%LOCALAPPDATA%\PAP\backups`；Linux
  `~/.local/state/pap/backups`。`BACKUP_DIR` 可覆盖，但不得位于
  `TOOL_WORKSPACE` 内，除非显式设置 `BACKUP_ALLOW_WORKSPACE=1`。
- `--verify` 会恢复到 `pap_verify_*` 临时库，校验 schema 指纹和关键表后删除；
  需要 `PAP_RESTORE_MAINTENANCE_DATABASE_URL`（只从环境变量读取）。
- 无宿主机客户端时自动通过 `kiri` / `docker` 在 `PAP_PG_CONTAINER`
  （默认优先 `poc-postgres`、`pap-replica-pg`）内执行。
- 备份成功后按 `BACKUP_RETENTION_DAYS`（默认 14）与 `BACKUP_MIN_KEEP`
  （默认 3，只统计 `passed`）清理；最新一份与最新已校验一份始终保留。

### 1.1 文件资产备份（v0.64+）

数据库备份不包含 `UPLOADS_DIR`、`OUTPUTS_DIR`、`KB_HOME`。v0.64 不提供
自动文件备份工具，文件资产由部署方使用共享存储快照、存储阵列复制或
离线复制承担：

- 与数据库备份放在同一维护窗口，先停写再拍快照，记录快照时间点；
- 文件 RPO = 最近一次成功快照/复制到故障发生的时间差，不能直接沿用
  数据库的 24 小时目标；数据库 RPO 与文件 RPO 必须分别记录；
- 至少备份上传、产出、KB 源文档；`kb.db` 是派生索引，可以重建，
  但恢复后需要重新执行 `tools/build_kb.py`；
- 跨域目录名（`uploads/<用户域>/` 等）必须原样保留，否则历史消息中的
  附件与下载链接会失效；
- 恢复到新环境时先恢复文件资产到相同逻辑结构，再恢复数据库并启动应用；
- 恢复后抽查上传、产出、KB 各一份文件，并对迁移/恢复结果执行
  `tools/migrate_file_assets.py --verify sha256` 或等效校验。

## 2. 恢复到空库

```powershell
$env:PAP_RESTORE_STATE_DATABASE_URL = "postgresql://..."
python tools/pg_restore.py --set <BACKUP_DIR>\pap-pg-20261212T201500Z --target state
```

恢复工具只写空库：新库自带的空 `public` schema 允许；存在用户表、序列、视图、
类型、函数或扩展时直接拒绝，不自动 `--clean`。目标 URL 只从环境变量或
`--targets-file`（工作区外 JSON，格式 `{"state": "postgresql://..."}`）读取，
不会进入 argv。多数据库备份必须传齐全部目标，工具会先验证所有目标为空，
再开始恢复。

## 3. 临时库校验

```powershell
$env:PAP_RESTORE_MAINTENANCE_DATABASE_URL = "postgresql://.../postgres"
python tools/pg_restore.py --set <备份集> --verify-only --target state
```

校验会创建 `pap_verify_<hash>_<role>` 临时库，恢复后比较 manifest 中的
`schema_sha256` 并查询关键表；任一数据库失败都整体失败，`finally` 中删除全部
本工具创建的临时库。成功后备份 manifest 的 `verification.status` 变为 `passed`。

## 4. 升级门禁与滚动升级

1. 升级前执行 `pg_backup.py --verify`，把备份集复制到异机/NAS。
2. `python tools/preflight.py --strict` 必须通过；`backup.latest_verified`
   要求最近一次 `passed` 备份在 `BACKUP_MAX_AGE_HOURS` 内。`--skip-network`
   不跳过该本地检查。
3. 从负载均衡摘除节点，等待在途请求和租约释放，停止旧进程，部署新版本。
4. 启动后检查未登录/登录健康检查、`state_db`、`usage_db`、
   `GET /api/readiness` 的 `file_assets`，完成一次真实
   `session → token → done` 对话，再重新加入负载均衡。
5. 两节点滚动升级期间只允许 N-1 兼容的加法 schema 变更；删除/改名/收窄类型/
   加不可空无默认列必须拆成 expand/contract 两版。

## 5. 回滚

- 加法 schema 变更：停新节点、回退旧镜像/旧代码，数据库保留。
- 破坏性变更：用已验证备份恢复到新库，切换
  `STATE_DATABASE_URL` / `USAGE_DATABASE_URL` / `DATABASE_URL` 后启动旧版本；
  不覆盖原库。
- 回滚后重跑健康检查、真实对话与 `preflight.py --strict`。

## 6. 限制

v0.64 不提供 WAL 归档/PITR、物理基础备份、跨实例一致性快照、应用层加密
或自动文件备份；离机复制、介质加密、Langfuse/日志/`data/` 与
`uploads/`、`outputs/`、`kb/` 文件资产备份由部署方按现有运维流程承担。

## 7. 真实演练记录（2026-12-12）

环境：kiri 两节点 `replica_acceptance-app1-1`（7201）、`pap-replica-app2`
（7202），共享 PostgreSQL 16.16 `pap-replica-pg`（55432），数据库 `agent_poc`，
`CHECKPOINTER=postgres`。两节点认证关闭、模型为 fake-replica；沙箱不可达导致
领域包工具不加载，不影响健康检查与对话链路。

### AC10 备份、校验与 RPO/RTO

```text
备份命令：python tools/pg_backup.py --verify --json
备份集 ID：20261212T132954Z
created_at：2026-12-12T13:29:54Z
大小：55,838 字节
备份耗时：4.2s
命令总耗时：5.1s
校验：verification.status=passed
恢复耗时：2.66s
RPO：演练开始前即时备份，≈0；回滚前 preflight 显示备份年龄 0.1h
RTO：恢复 2.66s + 旧版冷启动约 4s + 对话；含一次启动参数排查仍 <30min
```

`manifest.json` 记录单库三角色 `state`、`usage`、`checkpointer`，源表行数
`messages=47`、`session_meta=1`、`approvals=0`、`checkpoints=88`。

### AC11 两节点滚动重启

```text
前置会话：ac11-rolling-20261212-2130
停 A：7201 不可用 9.03s；期间 7202 同一会话返回 session→token→done
启 A：约 3s 后 health status=ok / state_db=ok / usage_db=ok
停 B：7202 不可用约 7s；期间 7201 同一会话返回 session→token→done
启 B：约 3s 后 health status=ok / state_db=ok / usage_db=ok
等待 >15s：两节点仍健康；session_locks 中该会话计数为 0
```

滚动重启后两节点均加载当前 v0.61 工作区代码，同一会话在节点切换后继续可用。

### AC12 恢复新库并用 v0.60 回滚

```text
新库：pap_rollback_ac12_2133（空库，含空 public schema）
恢复：python tools/pg_restore.py --set <BACKUP_DIR>\pap-pg-<UTC> \
        --target state --target usage --target checkpointer
恢复耗时：2.66s
恢复后：public 表 21 张；marker 会话 ac10-ac12-1797082083 的 2 条消息存在
旧版：git worktree 8d81a0d（v0.60），python -m server.main --port 7203
健康：status=ok / state_db=ok / usage_db=ok
对话：session→token→done，正常返回
门禁：python tools/preflight.py --only backup.latest_verified --strict 通过
清理：停止 7203 进程、删除旧版 worktree、DROP DATABASE pap_rollback_ac12_2133
```

旧版启动时需关闭 `MCP_ENABLED` / `CONNECTORS_ENABLED` 并指向空 `PACKS_DIR`，
否则连接器初始化会阻塞启动；这是演练环境配置问题，不是数据恢复失败。

### 演练中发现并修复

`python tools/pg_backup.py` / `python tools/pg_restore.py` 以脚本方式运行时，
`sys.path[0]` 是 `tools/`，无法导入 `server.config` / `tools.pg_backup`。已在两个
入口加入仓库根目录回退，并新增 `test_guard_documented_cli_entrypoints_run_as_scripts`
防止回归。修复后备份、校验、恢复均按文档命令成功执行。
