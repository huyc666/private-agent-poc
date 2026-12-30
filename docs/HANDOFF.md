# HANDOFF — 当前工作状态（2026-12-30）

## 1. 分支与边界（长期有效）
- 当前分支 `local/domain-packs`；边界约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（除非用户当轮明确要求同步 master 或直连推送）。
- 22.5（v0.104）已完成实现、文档同步、真实演练与全量验证，并按用户授权本地提交（不推送 master/远端，不动 .sync-master）。
- 历史锚点（保留兼容断言）：v0.84、v0.90、v0.92（含 19.4 OCR/表格加固）、v0.93、v0.94、v0.95、v0.99.1。
- master 历史同步哈希锚点：`05718d5`（21.6 v0.100）、`d5beaef`（master 推送基线）、`a63cf9f`（22.1 本地提交）。

## 2. 本次版本 v0.104（PLAN 22.5）交付内容
- 生产模板：`docker/docker-compose.production.yml`、`gateway/litellm.production.yaml`（纯 ASCII、`fallbacks: []`、`os.environ/LITELLM_MASTER_KEY`）、`.env.production.example`、手册 `docs/ops/production-topology.md`。
- 拓扑守卫：`server/topology_guard.py`（PG 后端/共享 marker/沙箱令牌/连接预算），PG 池配置参数化（`PG_POOL_*`、`PG_CHECKPOINTER_POOL_*`），preflight `topology.multi_node_guard` 与 readiness `topology_guard` 门禁。
- 容量测算：`tools/capacity_sizing.py`（`compute_sizing` 与 `probe_vllm`），无 GPU 如实 `gpu_measured=false`、`weight_load_status=not_run_no_gpu`。
- 真实演练：`tools/run_topology_drill.py --run` + `tools/topology_drill/`（独立 Kiri 网络/卷/容器，不触碰现役 `poc-postgres`/`poc-sandbox`），报告落盘 `docs/reviews/2026-12-30-plan-22.5-topology-sizing.{json,md}`。

## 3. 验证状态
- AC1–AC7 定向测试 7 passed；跨节点一致性 5/5、fail-closed 5/5、故障项 5/5 全部实测通过。
- 全量 pytest（移出 `.sync-master` 并在 finally 移回）：2782 passed / 45 skipped / 0 failed（633.15s）。
- 提交后补充文档一致性同步：PRODUCTION/CONSOLE_GUIDE/FDE_TROUBLESHOOTING 的 preflight 计数 42→43、DEPLOYMENT 池参数化说明、HEALTH_READINESS 多节点 topology_guard 说明、.env.production.example 去除冗余镜像变量、compose pg-init 挂载路径与 pg_hba 复制放行修正。
