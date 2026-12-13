# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.64**（2026-12-13），文件资产共享化。
- 分支：`master`（公开基线），跟踪 `origin/master`。v0.62 为 `22a796a`，
  v0.63 为 `0d476de`，v0.64 为 `2fead1c`。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 开发服务：`http://127.0.0.1:7100` 当前未监听。
- 全量回归：**2147 passed / 30 skipped / 4 warnings**（632.33s），警告仅为
  ldap3 与 LangGraph 弃用提示。
- v0.64 的 S10–S12 已完成：两节点共享目录、共享根故障恢复、真实 NFS
  挂载验收均通过。

## 2. 已实现：v0.64

Spec：`docs/specs/shared-file-assets-v0.64.md`

- 配置：`UPLOADS_DIR`、`OUTPUTS_DIR`、`KB_HOME` 支持环境变量与 `~` 展开；
  未配置时分别保持 `TOOL_WORKSPACE/uploads`、`TOOL_WORKSPACE/outputs`、
  项目根 `kb/`。
- 资产寻址：新增 `server/file_assets.py`，统一 `uploads/`、`outputs/`、
  `kb/` 逻辑路径校验；拒绝绝对路径、控制字符与目录穿越；外部根缺失
  fail-closed，不把未挂载目录当成空目录。
- 原子写：同目录临时文件 `.<name>.pap-tmp-<pid>-<uuid>` + `os.replace`，
  失败清理；上传与产出不再直接覆盖目标文件。
- 接入：`server/routes/files.py`、`server/tools_builtin.py`、
  `server/orchestration.py`、`server/routes/kb.py` 均通过资产解析器访问
  文件；原有用户域、ACL/RBAC、逻辑路径与下载链接保持不变。
- 健康检查：新增免认证 `GET /api/readiness`，检查 State DB 与三个资产根；
  200 返回 `{"status":"ready","file_assets":"ok"}`，503 返回首个异常根。
  `/api/health` 增加 `file_assets` 字段，异常时降级。
- 启动迁移：仅本地工作区内的 uploads/outputs 继续执行旧目录迁移；
  外部共享根跳过并记录 INFO，避免误改共享数据。
- 迁移工具：新增 `tools/migrate_file_assets.py`，支持
  `--source-uploads/outputs/kb`、`--target-uploads/outputs/kb`、
  `--dry-run`、`--verify sha256`、`--force`；默认冲突失败，不删除源。
- KB：`server/kb_access.py` 改读 `KB_HOME`；`tools/build_kb.py` 支持
  `--kb-home` 与环境变量，保留原位置参数用法。
- 文档：`docs/DEPLOYMENT.md` 增加步骤 5c（共享目录、迁移、readiness）；
  `docs/BACKUP_RESTORE.md` 增加文件资产 RPO/恢复顺序；
  `README.md`、`.env.example` 增加三个目录变量。

## 3. 验证

- 红测试：`tests/test_file_assets_shared.py` 首次 **8 failed, 2 passed**，
  失败均对应预期缺口。
- S1–S9：`tests/test_file_assets_shared.py` → **10 passed**。
- 文件/健康/工具/编排/KB 定向组合 → **114 passed**。
- 删除路径/产出/执行/实例/调度/KB 定向组合 → **195 passed, 2 skipped**。
- 全量：`python -m pytest -q` → **2147 passed / 30 skipped / 4 warnings**
  （632.33s，最终代码）。
- `docs/specs/shared-file-assets-v0.64.md` 的 S1–S12 已全部标记通过。
- S10 演练：两节点共享目录下 A 上传、B 列表/读取、上传事件完成、
  output 下载、重启节点后文件仍在。
- S11 演练：共享 `uploads/` 临时移除后两端 readiness 503、业务 503；
  恢复后 2 秒内 readiness 与上传/下载自动恢复，无需重启。
- S12 演练：Kiri WSL 真实 NFS 挂载（节点内 `stat -f` 为 `nfs`），
  跨节点上传/读取/下载、重启和同目录原子覆盖均通过。

## 4. 待办

- v0.64 已提交（含新增 spec、`server/file_assets.py`、
  `tests/test_file_assets_shared.py`、`tools/migrate_file_assets.py`）。
- 下一项 PLAN **9.5：liveness/readiness 与流量治理**（依赖 9.2 + 9.4）。
- 已知部署注意：两节点同时首次启动时，PG checkpointer 迁移可能因并发
  建表报 `pg_type_typname_nsp_index` 唯一键冲突；先启动一个节点或重试
  另一个节点即可，不影响已建表后的重启。

## 5. 关键文件

```text
server/file_assets.py                     共享根、逻辑路径、原子写与可用性
server/config.py                          UPLOADS_DIR / OUTPUTS_DIR / KB_HOME
server/routes/files.py                    上传、下载、清单、删除接入共享根
server/tools_builtin.py                   工具读取/列出/保存/删除接入共享根
server/orchestration.py                   流程附件与文档来源接入共享根
server/routes/kb.py                       KB 源文件 503/404 语义
server/main.py                            readiness、health、启动迁移门控
tools/migrate_file_assets.py              一次性目录迁移与 sha256 校验
tests/test_file_assets_shared.py          S1–S9 自动化验收
docs/specs/shared-file-assets-v0.64.md    spec 与实施/验证记录
docs/DEPLOYMENT.md                        步骤 5c 共享文件资产
docs/BACKUP_RESTORE.md                    文件资产 RPO 与恢复顺序
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
kiri ps
```

预期：分支 `master`；v0.64 已提交；7100 未启动。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.64 文件资产共享化已实现并通过全量回归
（2147 passed / 30 skipped），S10–S12 两节点共享目录、故障恢复与
真实 NFS 验收均通过，已同步到公开基线 master（2fead1c）。下一步进入
PLAN 9.5。local/domain-packs 永不推送。
```
