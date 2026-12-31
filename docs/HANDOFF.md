# HANDOFF — 当前工作状态（2026-12-31）

## 1. 分支与边界（长期有效）
- 当前分支 `local/domain-packs`；边界约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（除非用户当轮明确要求同步 master 或直连推送）。
- 22.7（v0.105）已完成实现、文档同步与本地提交（`187cf5d`）；master 远端已同步推送至 v0.104 对应基线（`cce4bed`）。
- 历史锚点（保留兼容断言）：v0.84、v0.90、v0.92（含 19.4 OCR/表格加固）、v0.93、v0.94、v0.95、v0.99.1。
- master 历史同步哈希锚点：`05718d5`（21.6 v0.100）、`d5beaef`（master 推送基线）、`a63cf9f`（22.1 本地提交）。

## 2. 当前工作：PLAN 24.1 已完成实现与自动验收
- 状态：**24.1 已实现并全量通过；仅余人工 `/docs` 签收与是否提交的确认**。
- 规格：`docs/specs/24.1-architecture-api-contracts.md`；Q1–Q4 全 A 已获批准，目标版本暂定 v0.106。
- 验收：`docs/reviews/24.1-architecture-api-contracts-acceptance.md`。
- 交付：`docs/ARCHITECTURE.md`、19 个路由模块清单、12 核心操作 Pydantic 契约、89 paths / 96 operations 快照与完整兼容 diff。
- SSE 保持现有流，不做生产逐 token 校验；声明 11 类事件、稳定错误码及真实错误媒体类型。
- 响应模型统一 `response_model_exclude_unset=True`，保留旧接口字段缺席/null 语义。
- `tools/api_contract.py` 提供 export/check/diff、确定性快照、递归结构比较和机器 JSON 报告。
- `docs/api/COMPATIBILITY.md` 记录兼容规则及三个前端的核心字段消费清单。

## 3. 验证与下一步
- 契约 + 架构 + 历史相关复验：47 passed；锁定 `.venv` 的 runtime/dev lock check 均一致。
- 全量 pytest：**2830 passed / 45 skipped / 78 warnings / 465.66s**。
- v0.105 → 当前：0 breaking / 6 review / 9 compatible；review 均为预期 SSE 声明或错误码登记。
- 当前快照自比较：0 breaking / 0 review / 0 compatible。
- 全量测试按既有流程临时隔离 `.sync-master` 并 finally 恢复，未改其内容；未改依赖。
- 交付边界：按用户指令本地提交并同步 `master`，不推送远端；具体提交哈希以 `git log` 为准。
- 人工待办：在 `/docs` 检查 chat SSE schema、登录/审批/KB/容量响应及通用错误体；下一项经确认后进入 24.2 spec。

## 4. 架构治理计划
- 2026-12-31 用户确认将架构重构列入计划；`docs/PLAN.md` 已新增 P24（24.1–24.7，全局序号 96–102）。
- 路线：API 契约与测试基线 → Vue 3 + TypeScript + Vite 前端渐进迁移 → 后端启动装配、热点模块与数据边界治理 → 动态 facade 收敛。
- 保留 FastAPI 模块化单体，不拆微服务、不全面 ORM、不一次性重写；P24 为非阻断 P2，不抢占 22.6 真实栈容量验收。
- 当前实施项为 24.1「架构基线与核心 API 契约」；Q1–Q4 已批准，按规格的 AC1–AC6 与 TDD 顺序实施。
