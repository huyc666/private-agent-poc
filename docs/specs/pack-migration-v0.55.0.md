# v0.55.0 既有领域包兼容迁移

## 1. 背景

v0.51.2 起，文档转领域包把规则模型写入 `rules.json`，更新草稿可以逐项对比旧阈值。
但 v0.51.2 之前落地的包只有 `pack.yaml` 的 `env` 默认值，没有规则模型；部分包也没有
`tools/formula_eval.py`。这带来三个问题：

- 更新这些包时，生成器看不到旧阈值，容易把「调数值」误判成「删规则」。
- 旧包工具可能超过文档生成的 20KB/3 工具限制，或合法使用 `numpy`/`fastembed`，
  直接走新包校验会被拒绝。
- v0.50.0 之后的新包依赖共享公式求值器，旧包没有该文件。

本期只做兼容迁移，不重新解释业务口径，不猜测判定表达式。

## 2. 设计

### 2.1 legacy 规则模型

迁移只读取 `pack.yaml` 的 `env` 数值默认值，生成一个 `status="legacy"` 的模型：

```json
{
  "id": "legacy-env",
  "name": "既有环境变量阈值",
  "thresholds": [
    {
      "name": "LIMIT_A",
      "env": "LIMIT_A",
      "value": 10,
      "expr": null,
      "op": null,
      "status": "legacy",
      "source_quote": "pack.yaml: env.LIMIT_A"
    }
  ]
}
```

约束：

- 只登记合法 env 键且值为数字的项；空串、非数字、布尔不登记。
- `expr`/`op` 固定为 `null`，不生成判定表达式。
- `source_quote` 指向 `pack.yaml`，不伪造业务文档引用。
- G2 不检查 legacy；G5 跳过无 `expr` 的条目。
- 更新草稿仍可按 env 键逐项对比旧值，并把 legacy 保留到新规则模型中。

### 2.2 迁移执行

`server/pack_migration.py`：

- `build_legacy_models(env)`：生成 legacy 模型。
- `scan_packs()`：返回每个包的 `has_rules`、`has_helper`、`numeric_env_keys`、工具数等。
- `gate_legacy_structure(spec)`：旧包结构检查，不套用文档生成的工具/技能/代码体积上限。
- `gate_legacy_code(spec)`：只查 import 拒绝表（`strict=False`），允许旧包合法使用
  `numpy`、`fastembed` 等。
- `verify_pack(name)`：G1/G3/G5 实检，G2/G4 明确 `skipped` 并写明原因。
- `migrate_pack(name)`：幂等写入 `rules.json`，复制 `server/formula_eval.py` 到
  `tools/formula_eval.py`；已有文件不覆盖；强制签名模式下重签。

命令行 `tools/migrate_legacy_packs.py`：

```powershell
python tools/migrate_legacy_packs.py            # 只扫描
python tools/migrate_legacy_packs.py --apply --strict
python tools/migrate_legacy_packs.py --apply --pack <name> --json
```

### 2.3 旧包更新兼容

`server/packs.py`：

- 新增 `is_legacy_pack(name)`：无 `rules.json`，或 `rules.json` 带
  `source="pack.yaml:env"` / 任一 `status="legacy"` 阈值，即按旧包处理。
- `write_pack_from_spec(overwrite=True)` 对旧包：
  - 放宽工具数、技能数、env 键数上限。
  - 工具代码上限从 20KB 放宽到 64KB。
  - import 校验只用拒绝表，不套新包白名单。
  - 始终写 `rules.json`；旧包无模型时写入 `source="pack.yaml:env"`，保留兼容标记。
- 新包仍走严格上限与 import 白名单，不受影响。

`server/pack_draft.py`：

- 更新目标为旧包时，草稿记录 `legacy_target=True`。
- `run_gates(..., legacy=True)`：G1 使用旧包上限；G3 只用拒绝表；G4 跳过并说明
  「既有包工具需要业务输入」；G2 仍按新文档检查新阈值引用。
- `_postprocess_spec(..., base_spec=...)` 保留 legacy 阈值、env 和数值；legacy 缺 env
  才降级 `missing` 并记 gap。
- 审批摘要对 legacy 显示「既有配置项，当前值 …（迁移未记录判定表达式）」。
- 预览阈值状态中文化：已提供/推导/缺失/既有。

### 2.4 门禁口径

| 门 | 旧包迁移复检 | 旧包更新草稿 | 新包生成 |
|---|---|---|---|
| G1 结构 | 旧包上限 | 旧包上限 | 严格上限 |
| G2 溯源 | 跳过（无源文档） | 用新文档检查新阈值 | 严格 |
| G3 代码 | 拒绝表 | 拒绝表 | import 白名单 |
| G4 沙箱 | 跳过（需业务输入） | 跳过 | 空参冒烟 |
| G5 公式 | 有 expr 才复算 | 有 expr 才复算 | 全量 |

## 3. 实际迁移

2026-12-09 执行：

```powershell
python tools/migrate_legacy_packs.py --apply --strict
```

- 6 个包全部补齐了 `tools/formula_eval.py`。
- `visit-reception-demo` 写入了 legacy 规则模型，合计 3 个阈值：其原 `pack.yaml`
  的 3 个 env 是空串，迁移前先按工具内已存在的 120/1.5/300 默认值补齐为
  `120`、`1.5`、`300`，再登记为 legacy 阈值。
- 其余 5 个包没有数值 env，不生成空规则模型；首次更新时写入
  `source="pack.yaml:env"` 的兼容标记。
- 迁移后 6 个包复检：**G1 通过、G2 跳过、G3 通过、G4 跳过、G5 通过**
  （`--strict` 退出码 0）。
- 服务重启后真实生成 `visit-reception-demo` 更新草稿
  （目标包 legacy）：G1/G2/G3/G5 通过、G4 跳过；旧 3 个阈值保留并更新为
  220/2/450，另新增 6000/12000 两个预算审批阈值；草稿验收后已放弃，未落包。

## 4. 验证

- `tests/test_pack_migration.py` 12 例：legacy 数值提取、迁移幂等、不覆盖既有规则、
  扫描状态、G2/G4 skipped、G3 允许 `numpy`、legacy 规则经更新 roundtrip、
  超 20KB/4 工具更新、legacy 门禁、provided 与 legacy 混排、审批摘要标记。
- 定向 `tests/test_pack_migration.py tests/test_packs_spec.py tests/test_pack_draft.py`
  → **86 passed**。
- 真实服务更新草稿：保留 legacy 的 3 个阈值键并更新数值，新增 2 个预算阈值；
  G4 显示跳过原因；未发现半写或包目录污染。
- 全量回归见 README 版本记录与 HANDOFF。

## 5. 限制

- legacy 只记录 env 数值，不是完整判定规则；要变成可复算阈值，需要后续用源文档生成
  更新草稿并补齐 `expr/op/source_quote`。
- 旧包更新草稿跳过 G4；需要业务输入的旧工具不做空参冒烟。
- 旧包没有源文档，G2 无法复检历史规则；只检查新文档新增/修改的阈值。
- 迁移不自动改写旧工具代码，也不改变既有包签名以外的运行行为。
- 若旧包 `rules.json` 损坏，`read_pack_as_spec` 会拒绝读取；迁移不会覆盖损坏文件。

## 6. 验收记录

- 迁移脚本幂等复跑：6 包全部 `changed=无`，复检全通过。
- 真实旧包 roundtrip 保留 legacy 阈值与 env 实际值。
- 大工具/多工具旧包更新不再被新包上限拦截；新包仍保持严格校验。
