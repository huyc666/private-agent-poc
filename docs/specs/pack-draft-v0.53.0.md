# v0.53.0「发布质量回归」（含阈值数值回填与摘要去重）

> 版本：v1 · 2026-12-09 · 本版本不引入新功能，目标是 pro 模型下端到端质量验收与缺陷修复。

## 1. 目标与范围

- 用 `deepseek-v4-pro` 对文档转领域包链路做发布前回归：新建、更新、字段编辑、结构编辑、五道门、审批摘要、对话工具调用、控制台浏览器走查。
- 样例文档：`uploads/shared/pack-draft-v051-quality.md`（接待）、`uploads/shared/pack-update-v051-pro.md`（接待更新）、`uploads/shared/pack-draft-quality-probe.md`（差旅，含刻意缺失阈值）、`uploads/shared/pack-regression-procurement-v053.md`（采购）、`uploads/shared/pack-regression-contract-v053.md`（合同）。
- 验收后恢复 `deepseek-flash` 与 11 包基线。

## 2. 发现并修复的缺陷

### 2.1 阈值数值与环境变量为空（回填）

- 现象：pro 生成的草稿阈值 `expr` 只有变量名、没有数值，`env` 全部空串；落包后 `pack.yaml` 的 env 为空（`effective_env` 视为未设置，工具靠代码内 fallback 才能算对），审批摘要显示「当前值（空）」，更新 diff 没有数值变化。
- 修复：
  - `server/packs.py` 新增 `_threshold_number`、`_infer_threshold_value(threshold)`（依次取 `value` → 纯数字 `expr` → `source_quote` 中唯一数字）、`_backfill_threshold_values(models, env, fill_env=True)`；`read_pack_as_spec()` 与 `write_pack_from_spec()` 落包前回填（manifest 的 env 写实际数值）。
  - `server/pack_draft.py` `_GEN_SYSTEM` schema 增加 `"value"`，规则 1 要求 provided 阈值同时给 `env/value/expr/op/source_quote`（`value` 为纯数字无单位，与 env 一致）；`_postprocess_spec` 推断 `value` 并写入 env 实际值，无法推断 → 降级 missing 并记 gap `provided 缺少具体数值，降级为 missing`。
  - `gate_sandbox` 用 env 实际值做冒烟（无值才回退 `"100"`）；`preview_text` 阈值表新增「数值」列；diff 与审批摘要携带数值；`_save_edited_spec` 以 `fill_env=False` 回填。
  - `web/console.html` 字段标签新增 `value: '数值'`。

### 2.2 审批摘要阈值/env 重复行（去重）

- 现象：更新草稿中同一阈值既输出「调整「KEY」：180 → 220」又输出阈值行，重复。
- 修复：`_describe_spec_changes` 构建 `threshold_env_updates`（同 env 键且数值变化的阈值集合），跳过对应 env「调整」行；新增 `tests/test_pack_draft.py::test_approval_summary_deduplicates_threshold_env_change`。

## 3. 回归结果

- 接待新建（180/2/400/5000/10000）：G1–G5 全过、0 gaps、5 个 provided 阈值均带 value/env/source_quote；落包后 `pack.yaml` env 有实际值；对话 3000 元/10 人→超标 1200、陪同 4/来访 6=0.67 合规、纪念品 500→超 100、预算 13000→两级审批。
- 接待更新（220/2/450/6000/12000）：G1–G5 全过、models 保留（1 模型/5 阈值）、diff 显示 4 个阈值数值变化且摘要无重复行；代批落包后对话 3000 元/10 人→超标 800。
- 差旅缺失值探针：G1–G5 全过、1 gap（二线城市标准 missing/env None，未编造数值）。
- 合同（0.3/0.05/1000000/0.0005/30/500000/2000000）：G1–G5 全过、0 gaps；0.05% → 0.0005 单位换算正确。
- 浏览器控制台走查（CUA）：包草稿列表（23 份，gaps 列、状态徽标）、详情页审批摘要、五道门徽标、阈值表「数值」列、结构编辑器（增删按钮）、字段编辑器（分组控件）、高级 JSON、放弃按钮均正常渲染。

## 4. 测试

- 新增/修改测试：`test_postprocess_three_states`（断言 env 与 value 实际值）、`test_preview_text_shows_threshold_value`、`test_write_pack_backfills_env_from_threshold_value`、prompt 断言含 `value`、`test_approval_summary_deduplicates_threshold_env_change`。
- 全量回归：**2018 passed / 28 skipped**（937s；v0.52.0 基线 2015 / 28，本轮净增 3 例）。

## 5. 清理与恢复

- 删除测试包 `packs/reception-v053b-pro`，恢复 11 包基线；回归草稿均 confirmed/discarded。
- `.env` 恢复 `MODEL_NAME=deepseek-flash` 并重启服务验证。

## 6. 限制与后续

- pro 生成仍偶发首轮工具必填参数无默认值，依赖 G4 回灌重试。
- 旧包无 `rules.json` 时首次更新旧模型数按 0 处理。
- `master` 仍未同步 v0.37–v0.53 非敏感能力。
