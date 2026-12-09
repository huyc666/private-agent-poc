# v0.48.2 常量阈值与提示词微调（spec）

状态：已实现（2026-12-07）。来源：v0.48.1 pro 模型质量验收的两个发现。

## 1. 问题

1. pro 把「结果大于 0 视为超标」标成 `provided` 但未给 `env`，后处理将其降为
   `missing` 并生成一条 gap。规则本身已由 formulas 表达，这条 gap 是噪声，
   会干扰审批人判断。
2. pro 生成的 `prompt` 偏短（172 字符），只写角色不写关键阈值 / 公式 / 审批
   要求，运行时模型需要先调工具才能解释标准，不利于非技术用户体验。

## 2. 变更

### 2.1 后处理（AC1）

`_postprocess_spec` 对 `status == "provided"` 的阈值按以下顺序判定：

1. 缺 `expr` 或 `op` → `missing` + gap（保持原行为）；
2. `source_quote` 去空白后未在文档命中 → `missing` + gap（保持原行为）；
3. quote 命中但缺 `env` → 改判 `derived`、`env=None`，**不产生 gap**；
4. 其余 → 保持 `provided`，登记 env 键。

理由：常量比较阈值（`x > 0`）不需要部署者覆盖的 env；模型误标不应变成缺失值
告警，但 quote 与表达式仍需可信。

### 2.2 生成提示词（AC2）

- 三态规则补充：「常量比较阈值（如『结果大于 0』）属于 derived，expr/op 保留
  比较口径，env 为 null，不要标 provided」。
- 新增第 6 条硬规则：`prompt` 必须自包含关键标准（阈值数值、计算公式、审批
  要求），不能只写角色，控制在 800 字以内。
- schema 中 `prompt` 字段说明同步补充「须自包含」。

## 3. 验收

- provided + 缺 env + quote 命中 → derived、env None、无 gap；spec.env 不含该键。
- provided + 缺 expr/op → 仍 missing + gap。
- `_GEN_SYSTEM` 含常量阈值与 prompt 自包含两条规则。
- 全量回归通过；服务重启后 `draft_pack_from_doc` 可用。

## 4. 不做

- 不改五道门判定、落包契约与工具数 / 技能数上限。
- 不为缺 env 的 provided 自动生成 env 键名；避免猜测部署者意图。
