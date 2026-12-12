# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），当前分支 **`master`**（公开基线），跟踪 `origin/master`。
- 当前版本 **v0.61.0**（2026-12-12）：PostgreSQL 备份恢复与升级安全。
- 实现与文档随 git 顶部提交发布。
- 全量回归：`EMBED_BACKEND=openai python -m pytest -q` → **1709 passed / 30 skipped**。
- 工作区：干净；`uploads/`、`data/`、`logs/` 均为运行态目录，不入库。

## 2. 能力范围

- **文档转领域包流水线**：`server/pack_draft.py`、`server/packs.py` 的 spec 读写、`server/routes/pack_drafts.py`、控制台「包草稿」页签。
- **缺口闭环**：缺口分为阻断/提示两级；阻断项禁止落包，提示项必须逐项确认并填写理由；确认记录写入草稿与审计。
- **缺口类型中文化**：`kind` 在代码、草稿 JSON 与 API 中保持英文机器码；控制台与对话预览只显示中文同义名称，未知类型显示「其他」。
- **多节点上下文一致性**：滚动压缩摘要持久化到 STATE_DB，绑定会话代际并过滤 tombstone；请求漂移到另一节点后仍可续接「摘要 + 近期窗口」。
- **两节点实测**：在共享 PostgreSQL 与 Postgres checkpointer 上验证摘要续接、流中途删除竞态与摘要存储故障降级；修复 PG 删除分支的占位符/参数数量不一致。
- **整库宕机降级**：PostgreSQL 运行期不可用时统一抛 `DatabaseUnavailable`；健康检查始终 200 并返回 `degraded`，对话开流前返回 503、开流后以 `code=database_unavailable` 的 SSE error 收尾；租约心跳跨断库存活，恢复后无需重启应用。
- **备份与恢复**：`tools/pg_backup.py` 生成单实例逻辑备份，含 SHA-256、manifest、原子发布与保留策略；`tools/pg_restore.py` 只恢复到空库，`--verify-only` 使用临时库校验后清理；恢复凭据只从环境变量或受保护文件读取，不进入 argv。
- **升级门禁**：任一 PostgreSQL 后端启用时，preflight 要求存在新近且 `verification.status=passed` 的备份；默认备份目录在工作区外，读取工具拦截 dump/manifest。
- **PG 迁移与门控**：一次性迁移工具覆盖 17 张 STATE_DB 表；后加的记忆、通知、摘要表按可选表处理，旧 SQLite 缺失时跳过；表来源映射漂移时 fail-closed。
- **产品文案与首页引导**：`docs/PROMO.md` 按企业原生数智化生态定位重写；首页欢迎卡与六个示例覆盖知识、记忆、协同、流程、能力包与企业连接器。
- **控制台页面减法**：草稿详情拆为概览、规则与阈值、工具与技能、环境变量、高级 JSON 五页签。
- **质量评测**：`server/pack_eval.py`、`tools/eval_pack_drafts.py`、`evals/pack_drafts/corpus/`（接待、差旅、合同、采购、报销 5 份语料）。
- **旧包迁移**：`server/pack_migration.py`、`tools/migrate_legacy_packs.py`（扫描、按包迁移、`--strict` 复检）。
- **生成可观测**：草稿 JSON 记录调用次数、总耗时、LLM 耗时与 token；对话回执、预览、列表/详情 API 与控制台同步展示。
- **共享公式求值器**：`server/formula_eval.py`；五道门的 G5 与生成包工具共用。
- **工具导入检查**：`server/custom_tools.py` 的 `check_tool_imports`（严格模式、模块白名单、`os` 仅放行 `environ/getenv`）。
- **沙箱**：`sandbox/server.py` 支持 `SANDBOX_HELPER_DIR` 共享辅助模块目录。
- **示例包**（6 个）：`core-knowledge`、`core-utils`、`kb-demo`、`kb-finance-demo`、`visit-reception-demo`、`weather-ops`。

## 3. 包草稿流水线

### 3.1 生成

- 入口：对话「用这份文档生成领域包草稿」。
- 生成契约：`name/description/prompt/models/tools/skills/env`；阈值三态 `provided/derived/missing`，`provided` 必须带 `source_quote`。
- 更新既有包：注入旧 `models/env`，要求保留规则模型；首次丢失会带旧模型与 G4 问题回灌重试，二次仍丢失写 gap 并在落包层拒绝。
- JSON 解析：多代码块候选 + 一次额外重试（最多 3 次调用）。
- 生成加固：布尔常量不得写入公式；使用 `os` 时自动补 `import os`；文档百分比标准回灌为 provided 阈值；G2 失败回灌一次，仍失败记 gap。
- 未量化标准兜底：按句补 gap，只有 `missing`/`legacy` 阈值的逐字引用可覆盖。
- 草稿落盘：`data/pack_drafts/<draft_id>.json`，原子写；`pending` 草稿默认 TTL 30 天。

### 3.2 缺口模型

草稿同时保留 `gaps` 字符串与 `gap_items` 结构化列表：

```json
{
  "id": "gap-xxxxxxxxxx",
  "text": "原文缺口",
  "kind": "missing_threshold",
  "severity": "advisory",
  "source": "postprocess",
  "label": "阈值缺失"
}
```

- `id` 由 `sha1(kind|text)[:10]` 生成，文本稳定则 ID 稳定。
- 阻断级：`rules_lost`、`g3_syntax`、`g2_traceability`。
- 提示级：`source_quote`、`deferred_standard`、`percent_standard`、`missing_threshold`、`other`。
- 门禁 `fail` 也进入阻断项；`skipped` 不阻断。
- 旧草稿读取时按字符串即时补 `gap_items`，生成/编辑/确认时再写盘。
- `gap_ack` 记录已确认的提示项 ID、理由、确认人和时间；编辑保存后清空。

### 3.3 五道门

- **G1 结构**：包名、描述、工具/技能计数、env 键名、工具名与技能名重复。
- **G2 溯源**：`source_quote` 必须在源文档快照中命中；失败回灌一次，仍失败记 gap。
- **G3 代码**：导入白名单与危险调用拒绝；语法错误进入一次回灌，二次失败保留 `fail`。
- **G4 沙箱**：空参试跑；沙箱不可达时标 `skipped`。
- **G5 公式**：`formula_eval.evaluate` 受限求值。

### 3.4 编辑与确认

- 字段编辑：`POST /api/pack-drafts/{id}/fields`，支持 `set/add/remove`。
- 整份编辑：`POST /api/pack-drafts/{id}/edit`；保存后重跑 G1/G3/G4/G5，`models` 变化时用源文档快照重跑 G2。
- 保存后重算缺口，但不回填手工删除的 env 或百分比阈值。
- 对话确认：仅创建人可发起，走 `approval.require_approval`；阻断项直接拒绝，提示项须带 `acknowledged_gaps` 与理由。
- 控制台确认：`POST /api/pack-drafts/{id}/confirm`，请求体 `{"acknowledged_gaps": ["gap-..."], "reason": "..."}`；仅审批人/管理员可代批，禁止创建人自审自批。
- 阻断返回 409；提示项未确认返回 409；理由少于 2 字或超过 500 字返回 400。

### 3.5 落包与迁移

- `packs.write_pack_from_spec`：临时目录写入 → `os.replace` 原子换名；更新失败回滚旧包。
- 规则模型写 `<pack>/rules.json`，不进 `pack.yaml` manifest。
- 有工具时自动复制 `server/formula_eval.py` 到 `tools/formula_eval.py`。
- 覆盖更新时拒绝清空旧 `models`/阈值；旧 `rules.json` 损坏时拒绝覆盖。
- 旧包迁移：`python tools/migrate_legacy_packs.py --strict`；只从 `pack.yaml` 数值 `env` 生成 `status="legacy"` 阈值，不猜测判定表达式。

## 4. 控制台

- `http://127.0.0.1:7100/console` 的「包草稿」页可列表、查看、编辑、确认与放弃。
- 详情五页签：概览、规则与阈值、工具与技能、环境变量、高级 JSON。
- 概览默认只读，展示审批摘要、门禁、缺口计数与阻断/提示列表。
- 列表缺口列显示 `N 项 · 中文类型 · 阻断 M`；阻断时按钮为「查看阻断项」。
- 确认弹窗逐项勾选提示级缺口并填写理由。

## 5. 配置项

- `PACK_DRAFTS_DIR`（默认 `data/pack_drafts`）、`PACK_DRAFT_TTL_DAYS`（30）、`PACK_DRAFT_MAX_MODELS`（3）。
- `SANDBOX_TOOL_IMPORT_STRICT`（默认 true）、`SANDBOX_TOOL_ALLOWED_MODULES`、`SANDBOX_LOCAL_PACKS`、`SANDBOX_HELPER_DIR`。
- 研发与回归用 flash 模型；正式质量验收按需切 pro，改后重启生效。

## 6. 运行与验证

- 服务：`http://127.0.0.1:7100`；重启三段式：
  1. `Get-NetTCPConnection -LocalPort 7100 -State Listen` 查 PID；
  2. `Stop-Process -Id <pid> -Force`；
  3. `Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "<repo>"`。
- 冷启动约 45–85s；`/api/health` 需 Bearer。
- 沙箱：Kiri 运行 `poc-sandbox:latest`，映射 `127.0.0.1:9001->9000`。
- 全量测试：`python -m pytest -q`。
- 整库断库演练：停止共享 PostgreSQL 后 `/api/health` 返回 `status=degraded`，对话返回可重试错误；恢复 PG 后健康检查与下一轮对话自动恢复。
- 备份与恢复：`python tools/pg_backup.py --verify --json`；恢复用 `PAP_RESTORE_*_DATABASE_URL` 环境变量，命令只传 `--target <role>`。
- 升级门禁：`python tools/preflight.py --only backup.latest_verified --strict`。
- 草稿定向：`python -m pytest tests/test_pack_draft.py tests/test_console_ui.py -q`。
- 本机 fastembed 缓存异常时，可用 `EMBED_BACKEND=openai` 跑全量，回退 BM25。

## 7. 已知边界

1. 旧草稿读取时才补 `gap_items`，不会自动回写磁盘；确认时落盘。
2. 门禁 `skipped` 不阻断；G4 沙箱不可达按 skipped 处理。
3. 编辑后清空 `gap_ack`，必须重新确认提示级缺口。
4. 控制台禁止自审自批；创建人需在对话内发起确认。
5. 提示级缺口只要求知悉与理由，阻断项必须修复。
6. 根目录 0 字节 `state.db` 会触发 warning，不影响运行。
7. 摘要落库解决跨节点续接，不替代 Postgres checkpointer 的跨机会话状态一致性。
8. 旧 SQLite 缺少 `user_memories`、`session_notifications`、`context_summaries` 时可正常迁移，目标 PG 对应表保持为空；基础 12 张状态表仍必须存在。
9. 备份为逻辑备份，不提供 WAL 归档/PITR、跨实例一致性快照或应用层加密；默认承诺 RPO ≤24h、RTO ≤30min。
