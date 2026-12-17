# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.76**（2026-12-17），容量规划与扩容口径（PLAN 10.6）：
  调度执行并发闸门 + `SCHEDULER_MAX_CONCURRENT`、部署文档步骤 5f、
  FencedCheckpointer TOCTOU 显式接受项。
- 分支：`master`（公开基线）；v0.76 已本地提交，**待推送**。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 全量回归在本地开发分支执行；master 与之一致（差异仅为内部监管领域包）。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，仓库本地 `core.autocrlf=false`。
- 推送网络：只用直连（仓库级 `http.proxy`/`https.proxy` 已置空）；直连不可达
  时暂停推送等恢复，不用代理绕行、不改走 SSH。
- **待推送**：master 领先 `origin/master`（`9c0b848`）若干提交（推送规范、
  v0.76）；直连恢复后 `git -C .sync-master push origin master`。
- 镜像：`poc-sandbox:latest` = `sha256:e505443e5950`，`poc-sandbox:v074`
  保留作回滚基线。

## 2. 已实现：v0.76

Spec：`docs/specs/capacity-scaling-v0.76.md`（已实现，AC1–AC3 全通过）

- `server/config.py`：`SCHEDULER_MAX_CONCURRENT`（默认 2，`minimum=1`，
  非法值告警回退）。
- `server/schedulers/runtime.py`：
  - 模块级 `_GATE` / `_GATE_LOOP` / `_GATE_LIMIT` + `_gate()`，按事件循环
    与上限惰性重建（Semaphore 首次阻塞会绑定循环）；
  - `_run_gated(job)` 在闸门内执行，`started=False` 时被取消直接
    `_finish_attempt(..., "cancelled", "停机取消（排队未执行）")`；
  - `_dispatch` 改为 `create_task(_run_gated(job))`，`_TASKS` 与 done 回调
    语义不变；积压达 `上限 × 8` 的整数倍时 WARNING。
- `server/schedulers/__init__.py`：facade `_OWNERS` 补 `_GATE*` / `_gate` /
  `_run_gated` → `runtime`。
- `docs/DEPLOYMENT.md` 新增「步骤 5f：容量规划与扩容（v0.76+）」：
  ① 三池连接预算（单实例 24，state/usage 同 URL 时 16）与
  `max_connections >= 实例数 × 单实例峰值 + 余量`；
  ② 调度并发纵向/横向口径（横向不提升定时触发吞吐）；
  ③ `CHAT_GLOBAL_CONCURRENCY` 为集群上限；
  ④ 模型侧总并发 ≈ 8 + 1×2×4。
- `docs/specs/multi-node-scheduling-v0.63.md` §8：TOCTOU 改写为显式接受项
  （接受理由、触发条件、影响范围、再评估条件）。
- `.env.example` 增加 `SCHEDULER_MAX_CONCURRENT` 注释项（配比 1:4）。

## 3. 验证

- `tests/test_capacity_scaling_v076.py` **12 passed**。
- `tests/test_workflow_schedules.py tests/test_module_boundaries_v068.py`
  → **73 passed, 1 skipped**（加闸门后既有派发语义未破）。
- 全量回归（本地开发分支，`.venv` 内）：**2311 passed, 32 skipped,
  7 warnings in 864.75s**。

## 4. 待办

- 依赖跟踪：`fastmcp 4.x`（等 mcp 2.x 生态）、`langfuse 5.x`、`orjson`
  上游修复版；上游一有修复就重跑 `tools/lock_deps.py` + 全量回归。
- 镜像侧：`python:3.12-slim` 仍有 49 条无修复 HIGH（util-linux / sqlite /
  ncurses / perl-base），等 Debian 补丁后重建基础镜像并重跑 `image_scan.py`。
- `pgsty/minio` 是社区构建；官方 `minio/minio` 恢复可达后应回切并更新 pins。
- 直连恢复后推送 master。

## 5. 关键文件

```text
server/schedulers/runtime.py                  调度派发闸门（本版改动）
server/config.py                              SCHEDULER_MAX_CONCURRENT
server/schedulers/__init__.py                 facade 转发新增符号
docs/specs/capacity-scaling-v0.76.md          v0.76 spec（本版新增）
docs/specs/multi-node-scheduling-v0.63.md     §8 TOCTOU 显式接受项
docs/DEPLOYMENT.md                            步骤 5f 容量与扩容
tests/test_capacity_scaling_v076.py           v0.76 用例（12）
.env.example                                  调度并发配置注释
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
.venv\Scripts\python.exe tools\lock_deps.py --check
.venv\Scripts\python.exe tools\pin_images.py --check --offline
```

预期：工作区干净；7100 未监听；锁校验「一致」；摘要校验「9 个引用」通过。
注意：`tools/*.py` 与 `pytest` 必须用 `.venv\Scripts\python.exe`，
系统 Python 3.12 缺 cyclonedx 且依赖版本旧，会让 v0.74 供应链用例误报。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.76 已实现：调度执行并发闸门
（SCHEDULER_MAX_CONCURRENT 默认 2，超出在内存排队，停机取消落 cancelled）、
部署文档步骤 5f 容量公式与纵向/横向扩容口径、TOCTOU 显式接受项。
历史：v0.74 依赖锁 + SBOM + 漏洞门禁；v0.75 镜像摘要固定 + 镜像门禁 +
离线制品（tools/pin_images.py、image_scan.py、offline_bundle.py）。
```
