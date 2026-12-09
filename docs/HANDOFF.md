# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，当前分支 **`master`（公开基线）**，跟踪 `origin/master`。
- 当前版本 **v0.53.0（公开基线）**：把 v0.48–v0.53 的平台能力同步到公开基线，**不含任何内部业务领域包、取数连接器与相关文档**。
- 已推送到 `origin/master`（同步提交 `42847ef`，文档提交 `71884fd`，2026-12-09）。
- 全量回归：`python -m pytest -q` → **1618 passed / 28 skipped**（公开基线不含内部业务包测试；定向平台用例 223 passed / 2 skipped）。
- 内部业务领域包仍只在 **`local/domain-packs`** 分支维护，该分支永不推送；两分支拓扑见仓库根 `AGENTS.md`（公开基线保留旧版，未同步本地分支的敏感路径清单）。
- 工作区：本轮同步提交后应为干净状态；`uploads/`、`data/`、`logs/` 均为运行态目录，不入库。

## 2. 公开基线包含什么

- **文档转领域包流水线**：`server/pack_draft.py`、`server/packs.py` 的 spec 读写、`server/routes/pack_drafts.py`、控制台「包草稿」页签。
- **共享公式求值器**：`server/formula_eval.py`；五道门的 G5 与生成包工具共用，禁止 `eval` 与重复解析器。
- **工具导入检查**：`server/custom_tools.py` 的 `check_tool_imports`（默认严格模式、模块白名单、`os` 仅放行 `environ/getenv`）。
- **沙箱**：`sandbox/server.py` 支持 `SANDBOX_HELPER_DIR` 共享辅助模块目录；`docker/docker-compose.sandbox.yml` 只读挂载 `formula_eval.py`。
- **对话工具**：`draft_pack_from_doc`、`list_pack_drafts`、`preview_pack_draft`、`confirm_pack_draft`、`discard_pack_draft`、`edit_pack_draft`、`calculate_formula`。
- **示例包**：`packs/visit-reception-demo`（访客接待费用校验，业务中性样例）。
- **规格文档**：`docs/specs/pack-draft-v0.48.1` 至 `v0.53.0`、`docs/specs/formula-eval-v0.50.0.md`。

## 3. 公开基线不包含什么

- 内部业务领域包（`packs/` 下五个业务包）及其测试、取数连接器、取数脚本、演示库生成脚本。
- `docs/specs/` 下与内部业务包、脱敏、公式审计相关的 spec（含 `pack-from-doc-v0.48.0.md`，该文档引用了内部包规模与样例）。
- `tools/hooks/pre-push`（本地分支的敏感路径拦截钩子）。
- `AGENTS.md` 的本地分支拓扑更新（公开基线保留 origin 版本，避免内部路径清单进入远端）。

## 4. 包草稿流水线

### 4.1 生成

- 入口：对话「用这份文档生成领域包草稿」，或控制台管理员「从修订文档生成既有包的更新草稿」。
- 生成契约：`name/description/prompt/models/tools/skills/env`；阈值三态 `provided/derived/missing`，`provided` 必须带 `source_quote` 原文片段；缺失项只进 `gaps`，不编造数值。
- 更新既有包：注入旧 `models/env`，要求保留规则模型；首次丢失会带旧模型与 G4 问题回灌重试，二次仍丢失写 gap 并阻止落包。
- 草稿落盘：`data/pack_drafts/<draft_id>.json`，原子写；`pending` 草稿默认 TTL 30 天（`PACK_DRAFT_TTL_DAYS`）。

### 4.2 五道门

- **G1 结构**：包名、描述、工具/技能计数、env 键名、工具名与技能名重复。
- **G2 溯源**：`source_quote` 必须在源文档快照中命中（`source.doc_norm`）。
- **G3 代码**：`validate_tool_code(..., strict=True)`，导入白名单与危险调用拒绝。
- **G4 沙箱**：`custom_tools._sandbox_run_tool` 试跑；沙箱不可达时标 `skipped`。
- **G5 公式**：`formula_eval.evaluate` 受限求值，拒绝属性访问、下标、推导式、lambda 与非白名单调用。

### 4.3 编辑与审批

- 字段编辑：`POST /api/pack-drafts/{id}/fields`，支持 `set/add/remove`；结构增删限 `models/tools/skills/permissions/requires_env/requires_modules` 与 `models/<i>/thresholds|formulas`。
- 整份编辑：`POST /api/pack-drafts/{id}/edit`；保存后重跑 G1/G3/G4/G5，`models` 变化时用源文档快照重跑 G2。
- 审批摘要：服务端确定性生成中文摘要（阈值三态、工具/技能、门禁、gaps、更新差异与删除风险），不调用模型。
- 对话确认：走 `approval.require_approval("create_pack"/"update_pack", ...)`；控制台确认由审批人/管理员第三人代批（禁止创建人自审自批），写审计「控制台审批落包」。

### 4.4 落包

- `packs.write_pack_from_spec`：临时目录写入 → `os.replace` 原子换名；更新失败回滚旧包。
- 规则模型写 `<pack>/rules.json`（`{"version":1,"models":[...]}`），不进 `pack.yaml` manifest。
- 有工具时自动复制 `server/formula_eval.py` 到 `tools/formula_eval.py`；工具名 `formula_eval` 为保留名。
- 覆盖更新时拒绝清空旧 `models`/阈值；旧 `rules.json` 损坏时拒绝覆盖。

## 5. 配置项

- `PACK_DRAFTS_DIR`（默认 `data/pack_drafts`）、`PACK_DRAFT_TTL_DAYS`（30）、`PACK_DRAFT_MAX_MODELS`（3）、`PACK_DRAFT_MAX_DOC_CHARS`（20000）、`PACK_DRAFT_MAX_TOTAL_BYTES`（2MB）、`PACK_DRAFT_MAX_PENDING`（10）。
- `SANDBOX_TOOL_IMPORT_STRICT`（默认 true）、`SANDBOX_TOOL_ALLOWED_MODULES`、`SANDBOX_LOCAL_PACKS`、`SANDBOX_HELPER_DIR`（沙箱内默认 `/app`）。
- 其余配置仍走 `.env` / 环境变量；研发与回归用 `deepseek-flash`，正式质量验收按需切 `deepseek-v4-pro`，改后重启生效。

## 6. 运行与验证

- 服务：`http://127.0.0.1:7100`；重启三段式：
  1. `Get-NetTCPConnection -LocalPort 7100 -State Listen` 查 PID；
  2. `Stop-Process -Id <pid> -Force`；
  3. `Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc" -WindowStyle Hidden`。
- 冷启动约 45–60s；`/api/health` 需 Bearer；验收账号口令在 `tools/_login.json`（不入库）。
- 沙箱：Kiri 运行 `poc-sandbox:latest`，映射 `127.0.0.1:9001->9000`；Kiri 异常时 `kiri engine start`，Windows 命名管道未出现则启动 `C:\Users\Lenovo\AppData\Local\Kiri\kiri-win.exe`。
- 控制台：`http://127.0.0.1:7100/console`，「包草稿」页可列表、查看、字段/结构编辑、整份规则定义编辑、确认/放弃。

## 7. 已知问题与限制

- 公开基线没有内部业务领域包，`packs/` 只含平台包、知识库样例、天气样例与 `visit-reception-demo`。
- 旧包没有 `rules.json` 时，首次更新按「旧模型 0 个」处理，无法逐项对比旧阈值。
- 只有 v0.50.0 之后落包/更新的包才自动携带 `tools/formula_eval.py`；更早的包需重新落包或手工补齐。
- 控制台代批不经过 LangGraph 中断现场，采用「审批人/管理员第三人 + 审计」的等价控制；对话内确认仍走审批卡片。
- 字段编辑不支持任意结构增删；超出受控数组范围时走「整份规则定义」编辑。
- `local/domain-packs` 上的脱敏改名与内部包能力不会进入公开基线；两条分支不要直接互相 merge。

## 8. 开工检查

1. `git status` 确认在 `master` 且工作区干净；需要内部包时切 `local/domain-packs`，不要在 `master` 上开发敏感内容。
2. 确认服务与沙箱可用：`/api/health`（Bearer）返回 `mode=live`、`custom_tools_exec=sandbox`、`packs` 全部 `ok/enabled`。
3. 改包草稿相关代码后，先跑 `tests/test_pack_draft.py tests/test_packs_spec.py tests/test_formula_eval.py tests/test_tool_import_guard.py`，再跑全量。
4. 提交前确认没有把内部包、连接器、取数脚本或相关 spec 带进暂存区；`master` 可推送，`local/domain-packs` 永不推送。
