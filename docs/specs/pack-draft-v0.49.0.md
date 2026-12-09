# 包草稿 v0.49.0：草稿编辑与既有包更新

状态：已实施。前置：`docs/specs/pack-draft-v0.48.1.md`、`pack-draft-v0.48.2.md`。

## 1. 目标

补齐包草稿生命周期里缺失的两段：

1. **落包前可修正**：生成的草稿不能只靠重新生成碰运气，创建人应能直接编辑 spec，保存后自动复检，再走确认。
2. **既有包可演进**：文档变化时，应能基于现有领域包生成「更新草稿」，看到新旧差异，审批后原子替换，而不是删包重建。

## 2. 验收标准

- AC1 编辑：pending 草稿的创建人可在对话或控制台提交完整 spec JSON；包名不可改；保存后重跑 G1/G3/G4/G5，模型部分未变时保留原 G2，模型部分变化时 G2 标 `skipped` 并注明「手工编辑后未复检原文」。
- AC2 更新生成：`draft_pack_from_doc(..., target_pack="<name>")` 读取现有包完整内容（提示词/工具代码/技能/env），要求模型输出完整新 spec；包名锁定为目标包；草稿记录 `update_of` 与 Markdown `diff`。
- AC3 差异可见：预览与控制台展示描述、提示词、env、工具、技能的新增/修改/删除，以及提示词和代码的受限 unified diff。
- AC4 原子更新：确认更新草稿时先写临时目录，再把旧包换为备份、临时目录换为目标；任一步失败回滚旧包，不留半成品。
- AC5 权限与审计：编辑仅创建人；落包仍走原审批（对话内 `update_pack` 审批，控制台审批人/管理员非本人代批）；编辑与更新落包均写审计。
- AC6 控制台：包草稿详情展示更新目标与 diff；创建人对 pending 草稿可编辑 JSON 并保存复检。

## 3. 设计

### 3.1 编辑

- `pack_draft.edit_pack_draft(draft_id, spec_json) -> str`：只接受 dict；`name` 与草稿不一致直接拒绝；体积沿用 2MB 上限。
- 手工编辑是权威内容，不再跑 `_postprocess_spec`（没有原文可重放）；gaps 保留生成时结果，不自动重算。
- 门禁：G1 增加「provided 阈值 env 必须登记在 spec.env」交叉校验；G2 在 `models` 未变化时沿用旧结果，变化时 `skipped`；G3/G4/G5 重跑。
- 控制台 `POST /api/pack-drafts/{id}/edit`，body `{"spec": {...}}`；仅 owner + pending，失败 403/404/409/400。

### 3.2 更新生成

- `packs.read_pack_as_spec(name) -> dict`：从包目录还原与生成器同构的 spec；包不可用/清单损坏时拒绝。
- `diff_pack_specs(old, new) -> str`：生成 Markdown 差异，单段 unified diff 截断，总长上限 20KB。
- `draft_pack_from_doc` 新增 `target_pack`：现有 spec 以 JSON 注入 HumanMessage，并附「保持包名、未要求处不要改、输出完整 spec」约束；既有内容超过 200k 字符拒绝，避免撑爆上下文。
- 更新草稿不检查「包名已存在」；落包时 `write_pack_from_spec(spec, overwrite=True)`。

### 3.3 原子覆盖

`write_pack_from_spec(..., overwrite=False)`：

1. 仍先完整写入 `packs/.tmp-<name>-<hex>/`；
2. `overwrite` 时校验目标存在，`os.replace(target, .bak-<name>-<hex>)`；
3. `os.replace(tmp, target)`；失败则把备份换回；
4. 成功后删除备份；任一步失败清理临时目录。

签名、缓存失效、审计沿用创建路径；更新动作审计为「包草稿更新落包」。

### 3.4 对话工具

- `draft_pack_from_doc(doc_path, doc_text, requirements, target_pack="")`
- `edit_pack_draft(draft_id, spec_json)`

控制台与对话共用同一组 `pack_draft` 函数。

## 4. 非目标

- 不做 patch 级增量生成：更新仍由模型输出完整 spec，diff 只用于审阅。
- 不保存原始文档全文，因此手工改模型后无法重放 G2；以 `skipped` 明示。
- 不自动改版本号、不自动启用/停用目标包、不提供删包/改名。

## 5. 测试

- `tests/test_packs_spec.py`：包读取回环、覆盖成功、覆盖失败回滚。
- `tests/test_pack_draft.py`：diff 结构、更新草稿生成与确认、编辑权限/门禁、工具注册、控制台静态断言。
- 全量回归 + 7100 服务冒烟。

## 6. v1.1 实现评审记录

### 6.1 补充控制台管理员生成入口

真实冒烟发现：对提示词自带强约束的既有包（如 `visit-reception-demo` 明确写「不得修改或放宽 120 元 / 1.5 倍 / 300 元」），运行时 Agent 会拒绝调用 `draft_pack_from_doc(target_pack=...)`，理由是修订稿缺少发文号/生效日期、不能自行放宽阈值。这是预期的角色边界，不是生成链路故障。

因此新增 `POST /api/pack-drafts/update`（`server/routes/pack_drafts.py`）：仅 `admin` 可用，body 为 `{target_pack, doc_path|doc_text, requirements}`，由后端直接调用生成流水线，绕过运行时包提示词；控制台包草稿页提供目标包下拉、文档路径与要求输入。生成人仍不能自批，落包须由其他 `approver/admin` 在控制台代批，审计照常记录。

### 6.2 冒烟中发现并修复的两个缺陷

- **包名被文档路径覆盖**：`draft_pack_from_doc` 先令 `target` 保存目标包名，随后误用 `target, rel, err = _resolve_doc(...)` 把 `target` 覆盖成 `Path`，导致 `spec["name"]` 变成 `WindowsPath`，JSON 序列化报 `TypeError: Object of type WindowsPath is not JSON serializable`。已改为独立的 `doc_file` 变量，并新增 `doc_path + target_pack` 回归用例。
- **更新草稿丢失既有 env 值**：`_postprocess_spec` 会把 `spec["env"]` 重建为只含键名的空值表。更新既有包时，现在会在后处理之后用旧 spec 回填「新值为空且旧值非空」的 env，避免用户配置的阈值被重置；新增断言覆盖草稿与落包后的 `pack.yaml`。

### 6.3 真实验收结果

- 文档 `uploads/shared/pack-update-demo.md`：工作餐人均 150 元、陪同不超过来访 1.5 倍、礼品不超过 300 元、超标金额 = 实际总额 - 150 × 人数、双签。
- 控制台管理员生成草稿 `pkd-3d76cba1c10040fc`，`update_of=visit-reception-demo`；G1–G4 pass，G5 fail，原因是模型公式使用 Unicode 乘号 `×`，受限求值器报 `invalid character '×' (U+00D7)`。
- diff 正确显示版本 `0.1.0→0.2.0`、提示词 448→493 字符、工作餐标准 120→150、工具与技能同步修改。
- 用内联编辑把 `×` 换成 `*`、`−` 换成 `-` 后，复检 G1/G3/G4/G5 全过，G2 因模型部分被手工编辑标 `skipped`。
- `finance_auditor` 作为第三人代批成功，包原子更新；对话复算 2000 元 / 10 人 → 工作餐上限 150 元、超标 500 元，行为与更新后的工具一致。
- 冒烟后已把 `packs/visit-reception-demo` 恢复到仓库基线的 120 元样例，避免样例包与其源文档口径不一致；更新草稿与审计记录保留在 `data/pack_drafts/`（gitignored）。

### 6.4 测试与遗留

- 全量回归：**1975 passed / 28 skipped**（v0.48.2 为 1963 / 28，本期新增 12 例）。
- 服务冒烟：`deepseek-flash`、80 个工具、11 个包全部 `ok/enabled`。
- 已知限制：G5 不自动归一化 Unicode 运算符（`×`、`−`），生成结果可能需要人工编辑；编辑后 G2 只能标 `skipped`，因为草稿不保存原文全文；本期不自动改版本号、不自动启停目标包。
