# 会话交接（HANDOFF）

维护规则：本文件只描述「当前状态」，每次交接时整体覆盖重写；变更历史由 git 和 `docs/specs/` 承担，不在本文件累积。

## 1. 现状

- 项目：Private Agent Platform（PAP），仓库 `E:\codebase\GitHub\private-agent-poc`，当前分支 **`master`**（公开基线），跟踪 `origin/master`。
- 当前版本 **v0.57.2**：在 v0.57.1 基础上修复字段/结构编辑后的缺口重算。
- 实现提交 `b8d3ddc`；文档随本提交发布，已推送 `origin/master`。
- 全量回归：`python -m pytest -q` → **1663 passed / 28 skipped**（2026-12-10）。
- 定向用例：草稿+规格 94 passed。
- 工作区：干净；`uploads/`、`data/`、`logs/` 均为运行态目录，不入库。

## 2. 能力范围

- **文档转领域包流水线**：`server/pack_draft.py`、`server/packs.py` 的 spec 读写、`server/routes/pack_drafts.py`、控制台「包草稿」页签。
- **质量评测**：`server/pack_eval.py`、`tools/eval_pack_drafts.py`、`evals/pack_drafts/corpus/`（接待、差旅、合同、采购、报销 5 份语料）；输出 JSON + Markdown 报告，支持 `--repeat`、`--model`、`--timeout`。
- **旧包迁移**：`server/pack_migration.py`、`tools/migrate_legacy_packs.py`（扫描、按包迁移、`--strict` 复检）。
- **生成可观测**：草稿 JSON 记录调用次数、总耗时、LLM 耗时与 token（含逐轮分项）；对话回执、预览、列表/详情 API 与控制台同步展示。
- **共享公式求值器**：`server/formula_eval.py`；五道门的 G5 与生成包工具共用，禁止 `eval` 与重复解析器。
- **工具导入检查**：`server/custom_tools.py` 的 `check_tool_imports`（默认严格模式、模块白名单、`os` 仅放行 `environ/getenv`）。
- **沙箱**：`sandbox/server.py` 支持 `SANDBOX_HELPER_DIR` 共享辅助模块目录；`docker/docker-compose.sandbox.yml` 只读挂载 `formula_eval.py`。
- **对话工具**：`draft_pack_from_doc`、`list_pack_drafts`、`preview_pack_draft`、`confirm_pack_draft`、`discard_pack_draft`、`edit_pack_draft` 等。
- **示例包**（6 个）：`core-knowledge`、`core-utils`、`kb-demo`、`kb-finance-demo`、`visit-reception-demo`、`weather-ops`。
- **规格文档**：`docs/specs/pack-draft-v0.48.1.md` 至 `pack-draft-v0.57.2.md`、`docs/specs/pack-migration-v0.55.0.md`、`docs/specs/pack-observability-v0.56.0.md`、`docs/specs/formula-eval-v0.50.0.md`。

## 3. 包草稿流水线

### 3.1 生成

- 入口：对话「用这份文档生成领域包草稿」，或控制台管理员「从修订文档生成既有包的更新草稿」。
- 生成契约：`name/description/prompt/models/tools/skills/env`；阈值三态 `provided/derived/missing`，`provided` 必须带 `source_quote` 原文片段。
- 更新既有包：注入旧 `models/env`，要求保留规则模型；首次丢失会带旧模型与 G4 问题回灌重试，二次仍丢失写 gap 并阻止落包。
- 生成指标：`model_calls`、`elapsed_ms`、`llm_elapsed_ms`、输入/输出/总 token，逐轮 `calls[]` 记录耗时与 token；JSON 修复、G4 回灌与规则模型回灌等重试都计入。
- JSON 解析：多代码块候选 + 一次额外重试（最多 3 次调用），`attempts` 如实记录。
- 生成加固：布尔常量不得写入公式（降级为 missing 并记 gap）；工具代码使用 `os` 时自动补 `import os`；文档百分比标准未进入 `models.thresholds` 时回灌为 `provided` 阈值并写入 env；G2 溯源失败回灌一次，仍失败记 gap，不伪造引用。
- 未量化标准兜底：文档出现「由各单位自行确定」「另行规定」「不作统一规定」等表述时，按句补 gap；只有 `missing`/`legacy` 阈值的逐字引用可覆盖，`provided` 阈值抄整段原文不能掩盖。
- G3 语法回灌：工具代码 `SyntaxError` 与 G4/规则模型共用一次回灌，提示带工具名、错误与行号；二次仍失败保留 G3 `fail` 并记 gap。
- 草稿落盘：`data/pack_drafts/<draft_id>.json`，原子写；`pending` 草稿默认 TTL 30 天（`PACK_DRAFT_TTL_DAYS`）。

### 3.2 五道门

- **G1 结构**：包名、描述、工具/技能计数、env 键名、工具名与技能名重复。
- **G2 溯源**：`source_quote` 必须在源文档快照中命中（`source.doc_norm`）。
- **G3 代码**：`validate_tool_code(..., strict=True)`，导入白名单与危险调用拒绝；语法错误进入一次回灌，二次失败保留 `fail`。
- **G4 沙箱**：`custom_tools._sandbox_run_tool` 试跑；沙箱不可达时标 `skipped`。
- **G5 公式**：`formula_eval.evaluate` 受限求值，拒绝属性访问、下标、推导式、lambda 与非白名单调用。

### 3.3 编辑与审批

- 字段编辑：`POST /api/pack-drafts/{id}/fields`，支持 `set/add/remove`；结构增删限 `models/tools/skills/permissions/requires_env/requires_modules` 等受控数组。
- 整份编辑：`POST /api/pack-drafts/{id}/edit`；保存后重跑 G1/G3/G4/G5，`models` 变化时用源文档快照重跑 G2。
- 缺口重算：v0.57.2 起保存时在 spec 副本上重跑三态后处理、未量化标准与百分比规则，但不回填手工删除的 env；G2 失败、G3 语法错误和更新稿丢失规则模型会重新进入 gaps。无源文档快照时保留原缺口并提示「缺口未重算」。
- 审批摘要：服务端确定性生成中文摘要（阈值三态、工具/技能、门禁、gaps、更新差异与删除风险），不调用模型。
- 对话确认：走 `approval.require_approval("create_pack"/"update_pack", ...)`；控制台确认由审批人/管理员第三人代批（禁止创建人自审自批），写审计「控制台审批落包」。

### 3.4 落包与迁移

- `packs.write_pack_from_spec`：临时目录写入 → `os.replace` 原子换名；更新失败回滚旧包。
- 规则模型写 `<pack>/rules.json`（`{"version":1,"models":[...]}`），不进 `pack.yaml` manifest。
- 有工具时自动复制 `server/formula_eval.py` 到 `tools/formula_eval.py`；工具名 `formula_eval` 为保留名。
- 覆盖更新时拒绝清空旧 `models`/阈值；旧 `rules.json` 损坏时拒绝覆盖。
- 旧包迁移：`python tools/migrate_legacy_packs.py --strict`；只从 `pack.yaml` 数值 `env` 生成 `status="legacy"` 的既有阈值，不猜测判定表达式，并补齐共享 `tools/formula_eval.py`。旧包更新放宽工具数、技能数、代码体积（64KB）与新包 import 白名单，只保留 import 拒绝表；G1 使用旧包上限、G3 只查拒绝表、G4 跳过，G2 仍检查新文档新增/修改的阈值。

## 4. 配置项

- `PACK_DRAFTS_DIR`（默认 `data/pack_drafts`）、`PACK_DRAFT_TTL_DAYS`（30）、`PACK_DRAFT_MAX_MODELS`（3）。
- `SANDBOX_TOOL_IMPORT_STRICT`（默认 true）、`SANDBOX_TOOL_ALLOWED_MODULES`、`SANDBOX_LOCAL_PACKS`、`SANDBOX_HELPER_DIR`。
- 其余配置走 `.env` / 环境变量；研发与回归用 flash 模型，正式质量验收按需切 pro，改后重启生效。

## 5. 运行与验证

- 服务：`http://127.0.0.1:7100`；重启三段式：
  1. `Get-NetTCPConnection -LocalPort 7100 -State Listen` 查 PID；
  2. `Stop-Process -Id <pid> -Force`；
  3. `Start-Process -FilePath "python" -ArgumentList "-m server.main" -WorkingDirectory "E:\codebase\GitHub\private-agent-poc"`。
- 冷启动约 45–85s；`/api/health` 需 Bearer；验收账号口令在 `tools/_login.json`（不入库）。
- 沙箱：Kiri 运行 `poc-sandbox:latest`，映射 `127.0.0.1:9001->9000`；Kiri 异常时先 `kiri engine start`。
- 控制台：`http://127.0.0.1:7100/console`，「包草稿」页可列表、查看、字段/结构编辑、整份规则定义编辑、确认/放弃。
- 定向测试：`python -m pytest tests/test_pack_draft.py tests/test_packs_spec.py tests/test_pack_migration.py tests/test_pack_eval.py -q`。
- 全量回归：`python -m pytest -q`（约 15–20 分钟）。
- 质量评测：`python tools/eval_pack_drafts.py --repeat 1 --model <模型名>`；迁移复检：`python tools/migrate_legacy_packs.py --strict`。

## 6. 已知问题与限制

- 迁移只生成数值阈值，不推断判定表达式；G2/G4 因缺少新文档或沙箱不可达时按原因跳过，需人工复核。
- 只有 v0.50.0 之后落包/更新的包才自动携带 `tools/formula_eval.py`；更早的包用迁移工具补齐或重新落包。
- 控制台代批不经过中断现场，采用「审批人/管理员第三人 + 审计」的等价控制；对话内确认仍走审批卡片。
- 字段编辑不支持任意结构增删；超出受控数组范围时走「整份规则定义」编辑。
- JSON 解析最多 3 次调用，仍失败时草稿报错、不落盘。
- 评测为离线基线，固定 5 份语料；新增业务场景需补充语料与期望阈值。
- 未量化标准兜底基于中文正则，新增同义措辞（如「授权下级确定」）需扩充规则。
- 未量化标准只进入 gaps，不阻止确认落包；与现有 missing 阈值语义一致。
- G3 语法回灌只做一次；二次失败仍允许确认，由审批人根据 failed 门判断。
- flash procurement 的语法错误为偶发，本期通过单元用例覆盖回灌路径，未在真实评测中稳定复现同一错误。
- 没有源文档快照的旧草稿编辑后无法重算缺口，只能保留原缺口。
- 编辑后缺口只覆盖文档规则、G2/G3 与规则模型丢失；G1/G4/G5 仍以门禁状态呈现，不重复写入 gaps。

## 7. 开工检查

1. `git status` 确认在 `master` 且工作区干净。
2. 确认服务与沙箱可用：`/api/health`（Bearer）返回 `mode=live`、`custom_tools_exec=sandbox`、`packs` 全部 `ok/enabled`。
3. 改包草稿相关代码后，先跑定向测试（见第 5 节），再跑全量回归。
