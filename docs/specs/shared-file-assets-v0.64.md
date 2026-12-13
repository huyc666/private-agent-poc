# v0.64 文件资产共享化（PLAN 9.4）

> 状态：已实现；S1–S9 自动化验证通过，S10–S12 手工与部署验收通过。
>
> 对应 PLAN：`docs/PLAN.md` 9.4「文件资产共享化」。

## 1. 背景与问题

当前 uploads、outputs、流程附件与知识库都按单节点本地盘设计：

- `server/config.py:43` 的 `TOOL_WORKSPACE` 是唯一工作区边界；
- `server/config.py:69-70` 的 `UPLOADS_DIR`、`OUTPUTS_DIR` 固定为
  `TOOL_WORKSPACE/uploads|outputs`；
- `server/tools_builtin.py:103` 的 `read_text_file` 只解析
  `TOOL_WORKSPACE` 下的相对路径；
- `server/tools_builtin.py:130`、`:241` 的 `list_uploaded_docs`、
  `save_output_file` 直接读写上述本地目录；
- `server/orchestration.py:497`、`:2524`、`:2605` 的附件与文档解析直接
  拼 `config.UPLOADS_DIR`；
- `server/kb_access.py:12-14` 的知识库根目录固定为仓库内 `kb/`，
  `tools/build_kb.py` 把 `kb.db` 写在同目录。

v0.63 已支持两节点共享 PostgreSQL，但两个节点仍各自读写本机文件。
结果是节点 A 上传的文件在节点 B 列表不可见、附件读取失败、下载 404；
重启或迁移节点会丢失本地盘文件。

本版本只解决「共享 POSIX 文件系统上的文件资产」，不改变用户域、
RBAC、逻辑路径和现有业务接口。

## 2. 目标与非目标

### 2.1 目标

1. uploads、outputs、流程触发/人工任务所需的上传资产、必要的 KB 文件
   可放在 NFS/SMB 挂载的共享目录，多个节点读写同一份数据。
2. 保留现有逻辑路径：`uploads/<域>/<文件名>`、
   `outputs/<域>/<文件名>`、`kb/<库名>/<文档名>`；不改消息、流程实例、
   审批记录中已保存的引用格式。
3. 保留现有用户域与 RBAC：普通用户仍只能访问本域；审批人/管理员/
   开放模式行为不变；跨域请求仍拒绝。
4. 写入使用同目录临时文件 + 原子替换，避免跨节点读到半文件。
5. 共享存储不可用时，readiness 与业务错误语义明确，不回显绝对路径。
6. 明确文件资产与数据库备份、快照、恢复之间的关系和一致性边界。

### 2.2 非目标

- 不接入 S3/OSS/MinIO 等对象存储 API；对象存储作为后续独立立项。
- 不做文件级版本、锁、配额、去重或跨节点缓存。
- 不把 `skills/`、`packs/`、`custom_tools/`、`state.db` 等运行代码或
  数据库文件迁入共享资产目录。
- 不改变上传/下载/流程附件的现有 HTTP 契约与前端页面。
- 不实现 9.5 的完整 readiness 体系；本版本只增加文件资产所需的最小
  readiness 检查，9.5 再统一扩展数据库、模型、沙箱与 worker 检查。

## 3. 现状与影响面

| 位置 | 现状 | 本版本要求 |
|---|---|---|
| `server/routes/files.py` 上传 | `UPLOADS_DIR/<域>/` 直接 `write_text` | 经统一解析器定位；原子写入；503 语义 |
| `server/routes/files.py` 下载/清单 | 直接遍历 `OUTPUTS_DIR` / `UPLOADS_DIR` | 经统一解析器；root 不可用 503 |
| `server/tools_builtin.py:103` | 只允许 `TOOL_WORKSPACE` 下路径 | 逻辑资产前缀映射到共享 root，仍禁止越界 |
| `server/tools_builtin.py:216` | 直接写 `OUTPUTS_DIR` | 原子写入共享 root |
| `server/orchestration.py:488-582` | 附件只读本地 uploads | 同一共享 root，跨域规则不变 |
| `server/orchestration.py:2519-2620` | 文档来源只解析本地 uploads | 同一共享 root，逻辑路径不变 |
| `server/kb_access.py:12-14` | 固定仓库 `kb/` | 可由 `KB_HOME` 指向共享只读目录 |
| `tools/build_kb.py` | 在 `kb/<库>/` 内建索引 | 支持对共享 KB 目录构建；应用侧只读 |
| `server/main.py:319-361` | 启动自动迁移旧目录 | 外部共享 root 时禁用自动迁移 |

## 4. 关键决策

| # | 问题 | 决策 | 理由 |
|---|---|---|---|
| D1 | 共享存储形态 | 只支持挂载到本机的 POSIX 文件系统（NFSv4.1+ 或 SMB3/CIFS 挂载）；不支持对象存储 | 改动最小，现有路径/流式下载/附件预览可直接复用；对象存储需要重写读写接口 |
| D2 | 逻辑路径是否改变 | 不变，仍为 `uploads/...`、`outputs/...`、`kb/...` | 历史消息、流程实例、审批附件已持久化这些引用，改格式需要数据迁移 |
| D3 | 物理根目录如何配置 | `UPLOADS_DIR`、`OUTPUTS_DIR`、`KB_HOME` 三个环境变量；默认保持现有本地路径 | 可分别挂载；未配置时单机行为与今天完全一致 |
| D4 | 路径解析 | 新增 `server/file_assets.py` 统一解析与写入，所有资产读写必须经过它 | 防止端点、工具、编排、KB 各自拼路径后口径漂移 |
| D5 | 写入一致性 | 同目录临时文件 `.<name>.pap-tmp-<pid>-<uuid>` + `os.replace`；失败清理临时文件 | NFS/SMB 同目录 rename 保证读者只看到旧文件或完整新文件 |
| D6 | 同名覆盖 | 保持「后写覆盖前写」，不做锁、版本或冲突提示；覆盖是原子替换 | 不改变现有上传/产出行为；跨节点同时写同名文件属运维可接受边界 |
| D7 | 外部共享 root 的启动迁移 | 当 uploads 或 outputs 不在 `TOOL_WORKSPACE` 内时，启动自动迁移跳过并记日志；迁移用一次性工具显式执行 | 避免两个节点同时搬同一批文件产生竞态 |
| D8 | KB 共享方式 | KB 源文件与 `kb.db` 放共享目录，应用容器只读；索引在维护窗口由单节点构建后原子替换 | SQLite 索引不适合多节点并发重建；构建仍可用现有 `os.replace` 原子切换 |
| D9 | 不可用语义 | 资产 root 不存在/不可读/不可写时，读接口 503、写接口 503；工具返回明确中文错误；`GET /api/readiness` 返回 503 | 不把基础设施故障伪装成 404 或空清单 |
| D10 | 备份边界 | 文件资产不纳入 PostgreSQL 逻辑备份；由共享存储快照/离线复制承担，RPO 由部署方声明；KB 索引可由源文档重建 | 文件与数据库无法做单事务快照；文档化边界比伪一致性更可靠 |

## 5. 技术方案

### 5.1 配置

`server/config.py` 增加：

```python
UPLOADS_DIR = Path(os.environ.get("UPLOADS_DIR",
                  str(TOOL_WORKSPACE / "uploads"))).expanduser().resolve()
OUTPUTS_DIR = Path(os.environ.get("OUTPUTS_DIR",
                  str(TOOL_WORKSPACE / "outputs"))).expanduser().resolve()
KB_HOME = Path(os.environ.get("KB_HOME",
               str(PROJECT_ROOT / "kb"))).expanduser().resolve()
```

约束：

- 未设置环境变量时路径与 v0.63 完全一致。
- root 允许位于 `TOOL_WORKSPACE` 外；但逻辑前缀仍只映射到对应 root。
- 服务启动不因 root 暂时不可用而退出；readiness 与业务请求负责报错。
- 部署方负责挂载与权限（应用进程可读；上传/产出目录可写；KB 只读）。

### 5.2 统一资产解析器

新增 `server/file_assets.py`，只做文件系统边界，不做业务 ACL：

```python
ASSET_PREFIXES = ("uploads", "outputs", "kb")

def root_for(prefix: str) -> Path: ...
def logical_to_physical(logical: str, *, for_write: bool = False) -> Path: ...
def check_roots() -> dict[str, str]: ...
def atomic_write_text(path: Path, text: str) -> None: ...
def atomic_write_bytes(path: Path, data: bytes) -> None: ...
```

规则：

1. 只接受 `uploads/`、`outputs/`、`kb/` 三个逻辑前缀；其他路径仍按
   `TOOL_WORKSPACE` 处理或拒绝。
2. 拒绝绝对路径、空段、`.`/`..` 段、反斜杠归一后越界、控制字符。
3. 解析后必须 `resolve()` 并 `is_relative_to(root.resolve())`；符号链接
   指向 root 外一律拒绝。
4. 写路径的父目录按需创建，但创建后再次校验仍在 root 内。
5. `atomic_write_*` 临时文件必须与目标同目录；`os.replace` 后返回；
   任一步失败清理临时文件并抛 `AssetStorageError`。
6. 业务层错误信息不得拼接物理路径或 `OSError` 原文。

### 5.3 业务接入

- `server/routes/files.py`
  - 上传：`logical_to_physical(f"uploads/{scope}/{safe}", for_write=True)`，
    原子写入；写入成功后照常审计与 `dispatch_upload_event`。
  - 下载/清单/删除：先解析逻辑路径，再走现有 ACL；root 不可用返回 503。
- `server/tools_builtin.py`
  - `read_text_file`：先判断逻辑资产前缀，命中则经解析器读取；未命中
    仍走 `TOOL_WORKSPACE`。`_cross_scope_denied` 继续使用逻辑相对段。
  - `list_uploaded_docs`、`save_output_file`、`do_delete` 改用解析器；
    20KB 读取上限、敏感文件名、白名单后缀、大小上限不变。
- `server/orchestration.py`
  - `_read_upload_attachment`、`_resolve_doc_path` 改用解析器；
    仍然只允许申请人本域上传目录。
  - `outputs/...` 与 `/api/files/...` 的展示引用不变。
- `server/kb_access.py` / `server/routes/kb.py`
  - `_kb_home()` 返回 `config.KB_HOME`；KB 名与文档名的字符校验不变。
  - KB root 不可用返回 503；库/文档不存在仍返回 404，不暴露库清单。
- `tools/build_kb.py`
  - 支持显式 `--kb-home` 或环境 `KB_HOME`；单库构建仍写
    `kb/<库>/kb.db.tmp`，校验后 `os.replace`。

### 5.4 启动迁移

`server/main.py` 的 `_migrate_legacy_file_dirs` 与 `_migrate_scope_dirs`
仅在对应 root 位于 `TOOL_WORKSPACE` 内时执行；外部 root 时记录一条
INFO 日志并跳过。

新增 `tools/migrate_file_assets.py`：

- 参数至少支持源/目标 uploads、outputs、KB 目录，`--dry-run`、
  `--verify sha256`、`--force`。
- 保持 `<域>/<文件名>` 结构；默认不覆盖目标已存在文件，冲突列出后
  非零退出；`--force` 才覆盖。
- 复制后按大小与 SHA-256 校验；源文件不删除，由运维确认后再清理。
- 不迁移 `kb.db.tmp`、`kb.db.bak` 等临时/备份文件。

### 5.5 readiness 与错误语义

新增最小端点：

```text
GET /api/readiness
200 {"status":"ready","file_assets":"ok"}
503 {"status":"not_ready","file_assets":"uploads"}
```

- 免认证、无敏感信息；检查 state DB、uploads、outputs、KB root 是否
  存在且可读，uploads/outputs 额外检查可写。
- 503 只说明依赖不可用，不回显挂载路径、主机名或异常文本。
- `/api/health` 增加 `file_assets` 字段；不可用时 `status=degraded`。
- 业务错误：读/写资产失败统一 `503 {"error":"共享存储不可用"}`；
  `read_text_file` 返回「共享存储不可用，请稍后重试」。

## 6. 安全与一致性

- **ACL 不变**：文件域仍由 `config.user_scope` 生成；端点侧与工具侧
  继续共用同一身份来源。共享存储不提供额外租户隔离，所有访问必须经
  应用层。
- **越界防护**：逻辑路径校验 + `resolve()` + root 包含检查 + 符号链接
  解析；不得因为 root 在外部而放宽 `TOOL_WORKSPACE` 其他文件的读取。
- **敏感文件**：`.env`、`*.db`、备份 dump 等敏感名规则继续生效；共享
  root 中也不得通过 `read_text_file` 读取非资产前缀文件。
- **原子性**：upload 与 `save_output_file` 对读者原子；同名并发写为
  last-writer-wins。
- **跨资源一致性**：文件写入与数据库事务不组成分布式事务。允许出现
  「文件已写、审计/事件失败」的孤儿文件；不允许消息或流程引用一个从未
  完整写入的文件。附件读取失败时保留现有降级行为并记录 WARNING。
- **权限**：应用进程对 uploads/outputs 需读写，对 KB 只需读；共享目录
  建议 0770，禁止匿名/全局可写。

## 7. 备份与恢复

- PostgreSQL 备份（v0.61）不包含 uploads、outputs、KB；本版本不改变
  该边界，但在 `docs/BACKUP_RESTORE.md` 明确文件资产必须另行备份。
- 生产要求：共享存储快照或离线复制与数据库备份同一维护窗口执行；
  记录文件资产 RPO。数据库 RPO≤24h 不自动等于文件 RPO。
- 恢复顺序：先恢复文件资产到相同逻辑目录结构，再恢复数据库并启动；
  跨域目录名必须保持一致，否则历史附件/下载链接失效。
- KB 源文档必须纳入文件备份；`kb.db` 是派生索引，可在恢复后重建。
- 迁移/恢复后运行 `--verify sha256`，抽查上传、产出、KB 各一份文件。

## 8. 验收账本

| ID | 验收标准 | 验证方式 | 初始状态 |
|---|---|---|---|
| S1 | 三个 root 可由环境变量指向工作区外；未配置时路径与 v0.63 相同 | 单测：配置加载 + 默认路径 | 通过 |
| S2 | 节点 A 上传后，节点 B（独立 TestClient/进程）可列表、读取、下载 | 双客户端共享临时 root 集成测 | 通过 |
| S3 | 流程附件与文档来源从共享 root 读取；逻辑路径仍是 `uploads/<域>/<文件>` | 编排附件/文档解析测试 | 通过 |
| S4 | 普通用户跨域列表/下载/删除/工具读取仍拒绝；approver/admin 全局视图不变 | 复用 ACL + 新增共享 root 用例 | 通过 |
| S5 | 同名写入原子：模拟替换前失败，旧文件仍完整；并发写后文件完整且为某一完整版本 | 单测：注入写失败 + 并发线程 | 通过 |
| S6 | uploads/outputs/KB root 不可用时：readiness 503、业务接口 503、工具明确报错、无绝对路径 | 单测：删除/改名 root | 通过 |
| S7 | KB 从 `KB_HOME` 读取；root 不可用 503；文档不存在 404；索引缺失有明确错误 | KB 端点测试 | 通过 |
| S8 | 外部 root 时启动不执行旧目录迁移；本地 root 时保持现有迁移行为 | 启动迁移测试 | 通过 |
| S9 | 迁移工具 dry-run 不写盘；冲突默认失败；`--verify sha256` 通过；不复制临时索引 | 工具单测 + 临时目录 | 通过 |
| S10 | 两节点 Kiri 共享目录：A 上传，B 列表/读取/触发/下载；重启任一节点文件不丢 | 手工演练记录 | 通过 |
| S11 | 共享 root 临时不可用再恢复：readiness 自动恢复，业务无重启恢复 | 手工演练记录 | 通过 |
| S12 | 备份文档明确文件资产 RPO/恢复顺序；真实 NFS/SMB 挂载验收记录 | 文档检查 + 部署验收 | 通过 |

### 8.1 手工验收记录（2026-12-13）

- **S10**：Kiri 两节点（`s10-app1` 7311、`s10-app2` 7312）共享同一目录和
  PostgreSQL。A 上传 `shared/s10-a.txt` 后，B 可见并读取全文；上传事件触发
  `wfs-979bc7426ee5`，实例 `wfi-bd6e29829694` 状态 `completed`；A 生成
  `shared/s10-output.txt` 后 B 下载内容一致；重启 A 后 readiness 200，
  B 仍可列出和下载。首次同时启动时 B 的 PG checkpointer 迁移与 A 发生
  `pg_type_typname_nsp_index` 唯一键竞态，重试启动后成功。
- **S11**：演练中移除共享 `uploads/` 后，两端 readiness 均返回 503
  `{"status":"not_ready","file_assets":"uploads"}`；上传和清单返回 503
  `{"error":"共享存储不可用"}`；`outputs` 清单仍可读，文件下载因总根检查
  返回 503。恢复目录后 2 秒内两端 readiness 自动回到 200，上传、下载
  无需重启即恢复。
- **S12**：在 Kiri WSL 内启动真实 NFS 服务端并挂载到 `/mnt/pap-nfs3`，
  两节点通过 Kiri 绑定该 NFS 目录；节点内
  `stat -f -c %T /srv/pap/share` 返回 `nfs`。A 上传后 B 列表/读取成功，
  A 生成 output 后 B 下载成功，重启 A 后文件仍在；同目录
  `atomic_write_text` 从 v1 覆盖到 v2 后 B 读到 v2。
  本机 WSL `nfsd` 的 NFSv4.1 写入存在内核限制，演练使用 NFSv3 验证
  POSIX 目录与原子 rename 语义；生产仍按部署文档使用 NFSv4.1+/SMB3。

## 9. 测试计划

新增 `tests/test_file_assets_shared.py`，至少覆盖：

- `test_s1_roots_from_env_and_defaults`
- `test_s2_upload_visible_from_second_client`
- `test_s3_workflow_attachment_reads_shared_root`
- `test_s4_cross_scope_denied_on_shared_root`
- `test_s5_atomic_replace_keeps_old_on_failure`
- `test_s6_storage_unavailable_returns_503`
- `test_s7_kb_home_and_missing_index`
- `test_s8_startup_migration_skipped_for_external_root`
- `test_s9_migrate_dry_run_and_conflict`

回归范围：

- `tests/test_deny_paths.py`、`tests/test_main_api.py` 的文件端点；
- `tests/test_outputs_drafts_api.py`、`tests/test_session_claim_v062.py`；
- `tests/test_orchestration.py`、`tests/test_workflow_schedules.py`、
  `tests/test_workflow_instances.py` 的附件/产出；
- `tests/test_kb_*` 与 `tests/test_console_ui.py`；
- 全量 `python -m pytest -q`。

## 10. 实施顺序

1. 写红测试 S1–S9，确认失败原因正确。
2. 增加配置与 `server/file_assets.py`，实现原子写与路径边界。
3. 接入 files 路由、tools、orchestration、KB。
4. 启动迁移门控与 `tools/migrate_file_assets.py`。
5. 最小 readiness、`/api/health` 字段与 503 语义。
6. 全量回归。
7. 更新 `docs/BACKUP_RESTORE.md`、`docs/DEPLOYMENT.md`、`README.md`、
   `docs/HANDOFF.md`。
8. 两节点 Kiri 演练 S10–S11，生产 NFS/SMB 验收 S12。

## 11. 已知边界与风险

- NFS/SMB 的原子 rename 依赖挂载参数与服务器实现；验收必须覆盖
  同目录替换。若存储不保证 rename 原子性，只能降级为「可能短暂看到旧
  文件」，不得出现半文件。
- SQLite `kb.db` 不适合多节点同时写；KB 更新必须在维护窗口单点执行。
- 共享存储故障期间上传/产出不可用；已打开的历史消息仍可读，附件预览
  可能缺失。
- 文件与数据库不做跨资源事务；备份/恢复后可能出现孤立文件或失效引用，
  需以审计和内容清单核对。
- 对象存储、跨地域复制、文件级加密与配额不在本版本范围。

## 12. 已决议事项

2026-12-13 用户批准按以下四项执行：

1. 本版本只支持 NFS/SMB 挂载的 POSIX 目录，对象存储后续独立立项；
2. 新增最小 `GET /api/readiness`，`/api/health` 同步增加文件资产状态；
3. 外部 root 禁用启动自动迁移，改用一次性 `tools/migrate_file_assets.py`；
4. 文件资产按「共享存储快照/离线复制 + 部署方声明 RPO」交付，
   本版本不新增自动文件备份工具。

## 13. 实施与验证记录

- 配置：`UPLOADS_DIR`、`OUTPUTS_DIR`、`KB_HOME` 均支持环境变量与
  `~` 展开，未配置时保持 v0.63 默认路径。
- 核心：新增 `server/file_assets.py`，统一逻辑路径校验、根可用性检查、
  原子写入与固定错误文案。
- 接入：`server/routes/files.py`、`server/tools_builtin.py`、
  `server/orchestration.py`、`server/routes/kb.py`、`server/main.py`
  均通过资产解析器访问文件；ACL/RBAC 与逻辑路径不变。
- 迁移：新增 `tools/migrate_file_assets.py`；`tools/build_kb.py` 支持
  `--kb-home` 与 `KB_HOME`。
- 红测试：首次运行 `tests/test_file_assets_shared.py` 为
  **8 failed, 2 passed**，失败原因均为预期缺口（无配置、无解析器、
  无迁移工具、外部根被迁移）。
- 定向回归：`tests/test_file_assets_shared.py` **10 passed**；
  文件/健康/工具/编排/KB 组合 **114 passed**；
  删除路径/产出/执行/实例/调度/KB 组合 **195 passed, 2 skipped**。
- S10–S12 仍待两节点 Kiri 共享目录演练、共享根临时不可用恢复演练与
  真实 NFS/SMB 部署验收。
