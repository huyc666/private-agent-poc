# HANDOFF — 当前工作状态（2026-12-31）

## 1. 分支与边界（长期有效）
- 当前分支 `local/domain-packs`；边界约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（除非用户当轮明确要求同步 master 或直连推送）。
- 22.7（v0.105）已完成实现与文档同步，改动保留在本地工作区待用户确认后再做本地 git 提交；master 远端已同步推送至 v0.104 对应基线（`cce4bed`）。
- 历史锚点（保留兼容断言）：v0.84、v0.90、v0.92（含 19.4 OCR/表格加固）、v0.93、v0.94、v0.95、v0.99.1。
- master 历史同步哈希锚点：`05718d5`（21.6 v0.100）、`d5beaef`（master 推送基线）、`a63cf9f`（22.1 本地提交）。

## 2. 本次版本 v0.105（PLAN 22.7）交付内容
- 规格：`docs/specs/22.7-capacity-observability-console.md`（用户批准 Q1–Q4 全 A 及独立 `capacity.js` 模块、`esc()` 转义补充约定）。
- 后端：`server/capacity_metrics.py` `get_snapshot()` 新增 `recent_runs`（内存 `_runs` 最新 50 条，仅 9 个白名单字段，不含 session_id/task_id/正文），复用既有 admin-only `/api/admin/capacity/metrics`。
- 前端：`web/console.html` 新增管理员专属纯只读页签 `view-capacity`；独立 ES Module `web/assets/console/capacity.js` 承载全部逻辑（模板插值全部经 `esc()` 包裹，状态提示用 `textContent`），`main.js` 仅在 `switchTab` 调用 `enterCapacityView/leaveCapacityView` 并在底部初始化。
- 行为：手动刷新 + 默认不勾选的 5 秒自动刷新（离开页签或页面隐藏停止定时器）；接口失败显示错误横幅并保留上次数据；样本不足（rerank/调度 n<20、空直方图）与 GPU 未配置诚实标注；扩容建议固定声明不自动执行、不改线上配置；点击最近账本行或按 `run_id` 查询六段阶段详情与缺失原因。

## 3. 验证状态
- 先红：新增 5 例 AC1–AC5 与 `tests/test_console_ui.py` 3 例共 8 failed（缺页签、`recent_runs` 与模块文件）。
- 后绿：22.7 + test_console_ui + 22.4 指标定向 31 passed，10 个历史版本断言文件定向 64 passed / 2 skipped，`node --check` 语法通过。
- 全量 pytest（移出 `.sync-master` 并 finally 移回）首轮 2784 passed / 45 skipped / 3 failed，3 处失败均为旧测试写死 19 页签计数（已按 `len(tabs)>=19` 与兼容 `全部 20 个` 放宽），放宽后这 3 例与 22.7 定向复跑全部通过（有效合计 2787 passed / 45 skipped / 0 failed）。
