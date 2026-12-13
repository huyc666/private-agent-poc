# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.63**（2026-12-13），多节点调度与滚动升级安全。
- 分支：`local/domain-packs`。v0.62 已提交为 `301be76`；v0.63 已实现、
  通过全量回归与两节点手工演练，**尚未提交**。
- 公开基线：`master` 保持 v0.61（`4bdea83`）；`local/domain-packs` 永不推送。
- 开发服务：`http://127.0.0.1:7100` 当前未监听。
- 全量回归：**2137 passed / 30 skipped / 4 warnings**（635.63s），警告仅为
  ldap3 与 LangGraph 弃用提示。

## 2. 已实现：v0.63

Spec：`docs/specs/multi-node-scheduling-v0.63.md`

- 实例与租约：新增 `server/instance.py`，进程唯一 `INSTANCE_ID`、实例心跳
  （10s / TTL 45s）、`cluster_instances`、`cluster_leases`、数据库时钟。
- 调度领导者：`server/schedulers.py` 通过 `scheduler` 租约选出单领导者
  （TTL 60s / 续约 20s），仅领导者执行 `process_due` 与周期恢复；上传事件
  仍由所有节点即时认领。
- 运行租约：`workflow_schedules` 增加 `running_owner` /
  `running_heartbeat`（TTL 90s / 心跳 15s）；`workflow_trigger_attempts` 与
  `workflow_instances` 增加 owner。过期接管同事务清除旧租约并标记旧实例
  失败；旧 owner 心跳、步骤写入、终态写入均被 owner 条件阻断。
- 启动/周期恢复：`recover_orphaned_runs` 只处理死亡实例拥有的记录；旧版
  空 owner 记录（含无残留租约的 attempt）保留 3600s 宽限。启动不再全局
  清理审批记录或调度租约。
- 审批执行：`approvals.resume_heartbeat`（TTL 120s / 心跳 30s）；消息写回
  前先原子占终态，租约丢失或终态被接管时旧 worker 不再写会话；正常停机
  标记在途 resume 为「停机取消」。
- 迁移：PostgreSQL 逻辑表 17→19；`tools/migrate_db.py` 将
  `cluster_instances` / `cluster_leases` 列为瞬态表，不复制运行数据。
- 文档：`docs/CONCURRENCY.md` 增加多节点恢复边界；
  `docs/DEPLOYMENT.md` 增加步骤 5b（多节点前提、滚动升级、故障演练）。

## 3. 验证

- 多节点/调度/审批定向：
  `tests/test_multi_node_runtime.py` + `tests/test_workflow_schedules.py` +
  `tests/test_approval_worker.py` + `tests/test_state_db_postgres.py`
  → **105 passed, 7 skipped**。
- PostgreSQL 门控/审批/工作流：
  `tests/test_state_db_postgres.py` + `tests/test_approval.py` +
  `tests/test_approval_worker.py` + `tests/test_workflow_instances.py`
  → **65 passed, 7 skipped**。
- 全量：`python -m pytest -q` → **2137 passed / 30 skipped / 4 warnings**
  （635.63s）。
- 新增红测试：`tests/test_multi_node_runtime.py` 覆盖实例判死、领导者租约、
  运行租约接管、dead-owner 恢复、旧 owner 写栅栏、审批 resume 心跳。
- M11/M12 两节点手工演练通过：本地 Kiri + postgres:16 + 两节点
  `pap-replica:local` 共享同一 PostgreSQL。运行中重启非 leader 不影响在途
  任务；优雅停 leader 后约 8.1 秒接任；`kill -9` 后 55 秒内不接管、约
  60 秒判死恢复（实测 64.341 秒），旧实例/attempt 正确收尾且 trigger 未重复
  执行；审批悬挂心跳超 TTL 后转 failed。细节见 `.runtime/m11/evidence.txt`。

## 4. 待办

- v0.63 变更尚未提交；提交前可先审查 `git diff`，确认后再本地提交。
- 下一项 PLAN 9.3：PostgreSQL 备份/灾备；需另写 spec 后评审。

## 5. 关键文件

```text
server/instance.py                        实例/领导者/租约与数据库时钟
server/schedulers.py                      owner 运行租约、dead-owner 恢复、领导者循环
server/orchestration.py                   实例 owner 与终态/步骤写栅栏
server/approval.py                        resume 心跳、owner fence、过期重置
server/approval_worker.py                 resume 心跳与终态先占后写
server/main.py                            启动登记、恢复、fail-closed 与停机顺序
server/db.py                              PostgreSQL DDL / 19 张逻辑表
tools/migrate_db.py                       瞬态集群表不参与迁移复制
tests/test_multi_node_runtime.py          M1–M8 核心红测试
tests/test_workflow_schedules.py          ac8/ac14/ac15 多节点语义
tests/test_approval_worker.py             resume 心跳与 worker fence
docs/specs/multi-node-scheduling-v0.63.md spec 与实施/验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
kiri ps
```

预期：分支 `local/domain-packs`；v0.63 变更尚未提交；7100 未启动。
M11 演练容器为临时环境，可按需用
`kiri compose -f .runtime/m11/compose.yml -p m11 up -d` 复现。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.63 已实现，全量回归 2137 passed / 30 skipped，
M11/M12 两节点手工演练已通过，变更尚未提交。下一步审查 diff 后本地提交，
或开始 PLAN 9.3（PostgreSQL 备份/灾备）spec；local/domain-packs 永不推送。
```
