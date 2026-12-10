# v0.57.2 编辑后缺口重算

## 1. 目标

字段或结构编辑保存后，草稿的 `gaps` 一直沿用生成时的旧值：

- 修好 `source_quote` 后，旧缺口仍显示在详情、列表和审批摘要里；
- 新增 `missing` 阈值后，对应缺口不会出现；
- 删除缺失阈值后，旧缺口也不会消失；
- 更新稿删除规则模型后，只能看到门禁失败，缺口列表没有提示。

本期只修正编辑保存链路的缺口计算，不改变生成时的五道门口径、阈值三态
语义和落包审批流程。

## 2. 改动

### 2.1 后处理支持关闭百分比回填

`server/pack_draft.py::_postprocess_spec` 增加
`backfill_percent: bool = True` 参数。生成链路保持默认值；编辑保存时传
`False`，避免把手动删除的 env 或百分比阈值重新补回。

### 2.2 编辑后重算缺口

新增 `server/pack_draft.py::_edit_gaps`：

- 有源文档快照时，在 `spec` 的深拷贝上调用 `_postprocess_spec`，得到
  三态、布尔表达式、未量化标准等缺口；
- 不修改真实 `spec`，因此手工删除的 env 不会被回填；
- 追加当前门禁可归为缺口的结果：
  - G2 `fail`：`G2 溯源未通过（source_quote 未逐字命中）：...`
  - G3 语法错误：`工具代码语法错误（G3）：...`
  - 更新稿丢失规则模型：
    `更新稿未保留既有规则模型（旧包 N 个模型 / M 个阈值），落包会被阻止；请补齐 models 或放弃`
- 没有 `source.doc_norm` 时保留原缺口，并返回原因。

### 2.3 保存链路

`server/pack_draft.py::_save_edited_spec` 在保存前：

1. 读取 `_draft_doc_norm(draft)` 与 `_base_spec_for(draft)`；
2. `models` 未变化时沿用旧 G2，否则用源文档快照重跑 G2；
3. 重跑 G1/G3/G4/G5；
4. 调用 `_edit_gaps` 并写回 `draft["gaps"]`；
5. 刷新 diff、审批摘要与编辑时间。

保存结果会明确返回 `缺口已重算：N 项`；缺少源文档快照时返回
`缺口未重算：<原因>`。

## 3. 测试

`tests/test_pack_draft.py` 新增 4 例：

1. 改坏 `source_quote` 后出现 source_quote 与 G2 缺口，改回原文后两者
   消失，审批摘要同步刷新。
2. 新增 `missing` 阈值产生「文档未给出阈值」缺口，删除后缺口消失。
3. 未量化标准缺口可由新增的 `missing` 阈值逐字引用覆盖，同时出现该
   阈值的 missing 缺口。
4. 没有源文档快照时保留旧缺口，保存文案包含「缺口未重算」。

现有更新稿删除模型用例增加断言：删除后缺口包含「未保留既有规则模型」。

定向：

- `tests/test_pack_draft.py` → **79 passed**
- `tests/test_pack_draft.py tests/test_packs_spec.py` → **94 passed**

全量：**1663 passed / 28 skipped**。

## 4. 真实冒烟

服务重启加载 v0.57.2 后，用 `uploads/shared/pack-draft-v051-quality.md`
生成草稿 `pkd-743f45f0925d652d`（包名 `gap-recheck-v0572`）。生成结果
G1–G5 全过、缺口 0 项，2 次模型调用、40.2s、11,314 tokens。

通过 `POST /api/pack-drafts/{id}/fields` 将
`models/0/thresholds/0/source_quote` 改为文档中不存在的句子：

- 保存回执：G2 失败，`缺口已重算：2 项`；
- 缺口列表：
  `meal-cost-standard.MEAL_COST_PER_PERSON: source_quote 未在文档中命中，降级为 missing`
  与 `G2 溯源未通过（source_quote 未逐字命中）：...`；
- 审批摘要同步出现 G2 缺口。

改回原文「工作餐人均标准为 180 元。」后：

- G2 恢复 `pass`，`缺口已重算：0 项`；
- 缺口列表清空，审批摘要不再包含 G2 缺口。

草稿验收后已放弃，未落包。

## 5. 限制

1. 没有源文档快照的旧草稿无法重算，只能保留原缺口。
2. G2 失败同时可能产生阈值级 source_quote 缺口和一条汇总缺口，便于审批人
   区分单条引用失败与整门失败。
3. 编辑保存不会自动新增百分比阈值；百分比回填只在生成链路执行。
4. 其他门禁失败（G1/G4/G5）仍以门禁状态呈现，不重复写入 gaps。
