# 包草稿 v0.51.3：字段编辑后的 G2 可复检

日期：2026-12-09

分支：`local/domain-packs`

实现提交：`ae10718`

## 1. 背景

v0.51.2 解决了更新草稿丢失规则模型的问题，但字段编辑仍有一个明确缺口：草稿只保存源文档的路径、哈希和摘要，不保存原文；控制台修改 `models` 后，`_save_edited_spec()` 无法重跑 G2，只能把 G2 标为 `skipped`。审批人因此无法确认手工改过的阈值是否仍能在源文档中找到依据。

v0.51.3 的目标是让字段编辑后的 G2 尽量可复检，同时在无法复检时给出明确原因，而不是静默跳过。

## 2. 目标

- 新建草稿保存源文档的规范化全文快照，字段编辑改变 `models` 时用它重跑 G2。
- 旧草稿没有快照时，按 `source.path` 重读源文件，并校验 `source.sha256`。
- 源文档不可读、内容已变化或草稿来自对话粘贴时，G2 保持 `skipped`，但 issue 明确说明原因并建议重新生成。
- 草稿详情不暴露源文档全文快照；确认或放弃后删除快照，减少敏感文本留存。

非目标：

- 不改变 G2 的溯源规则，仍要求 `provided` / `derived` 的 `source_quote` 在文档中去空白后逐字命中。
- 不自动修复手工编辑引入的无效引用；G2 只报告问题，由编辑人改成真实原文。
- 不改变结构性增删仍走高级 JSON 的边界。

## 3. 实现

### 3.1 源文档快照

- 生成草稿时，`source` 新增 `doc_norm`，值为 `_norm_ws(text)`：文档全文去空白后的规范化文本，受 20,000 字符文档上限约束。
- 快照只写入 `data/pack_drafts/pkd-*.json`；`draft_detail()` 的 `source` 白名单仍只返回 `path/sha256/chars`，不返回 `doc_norm`。
- 确认落包成功、控制台代批成功或放弃草稿后，`_drop_source_snapshot()` 删除 `source.doc_norm`；pending 草稿保留快照，直到确认、放弃或 TTL 清理。

### 3.2 旧草稿回读

新增 `_draft_doc_norm(draft) -> (text, reason)`：

1. 优先返回 `source.doc_norm`；
2. 没有快照时，用 `_resolve_doc(source.path, created_by)` 重读源文件，仍然只允许 `TOOL_WORKSPACE` 下的本人上传域或 `uploads/shared`；
3. 校验 `sha256(source)`；内容变化时返回 `源文档内容已变化，G2 无法复检；请重新生成草稿`；
4. 源文件不存在、不可读或来自对话粘贴时返回对应原因，例如 `草稿缺少源文档快照，G2 无法复检；请重新生成草稿`。

### 3.3 编辑保存

`_save_edited_spec()` 的 G2 逻辑改为：

- `models` 未变化且旧草稿已有 G2 结果：沿用旧 G2；
- 否则调用 `_draft_doc_norm()`；拿到文档文本时重跑 `gate_traceability(spec, doc_norm)`；
- 拿不到文本时写 `{"status":"skipped","issues":[原因]}`，不伪造通过。

G1/G3/G4/G5 仍按原逻辑重跑；G1 继续附加 env 与阈值三态的交叉校验。字段路径、包名、类型和 2MB 上限校验不变。

## 4. 测试

新增/调整用例：

- `tests/test_pack_draft.py::test_edit_pack_draft_fields_rechecks_g2`：把 `source_quote` 改成文档中不存在的句子 → G2 `fail`；改回真实原文 → G2 `pass`。
- `tests/test_pack_draft.py::test_edit_pack_draft_fields_g2_skipped_without_snapshot`：移除快照并把来源标记为对话粘贴 → G2 `skipped`，issue 含「快照」。
- `tests/test_pack_draft.py::test_draft_doc_norm_snapshot_and_file_fallback`：快照优先、旧草稿按文件回读、sha256 变化时拒绝复检。
- `tests/test_pack_draft.py::test_console_detail_and_list`：详情 `source` 不包含 `doc_norm`。
- `tests/test_pack_draft.py::test_console_confirm_third_party` / `test_discard_flow`：确认或放弃后快照被移除。
- `tests/test_pack_draft.py::test_edit_pack_draft_fields_and_summary` 与 `test_edit_pack_draft_owner_and_gates`：模型变化后的 G2 断言由 `skipped` 改为 `pass`。

定向回归 `tests/test_pack_draft.py` + `tests/test_packs_spec.py`：**66 passed**。

全量回归：**2010 passed / 28 skipped**（v0.51.2 为 2007 / 28）。

## 5. 真实服务冒烟

- 服务：`http://127.0.0.1:7100`，`deepseek-flash`，81 工具，11 包全部 `ok/enabled`，`custom_tools_exec=sandbox`。
- 从 `uploads/shared/pack-draft-v051-quality.md` 生成 `g2-recheck-v0513` 草稿 `pkd-3b6afff72c8a9d92`，G1–G5 全过。
- 通过 `POST /api/pack-drafts/pkd-3b6afff72c8a9d92/fields` 把 `meal_cost_per_person.source_quote` 改成 `文档里没有这句话`：保存结果 G2 `✗`，issue 为 `reception-cost-standard.meal_cost_per_person: source_quote 未命中`。
- 把引用改回 `工作餐人均标准为 180 元。`：G2 恢复 `✓`，其余门保持通过。
- 冒烟结束已放弃该 pending 草稿；未创建 `packs/g2-recheck-v0513`。

## 6. 已知限制

- 没有快照、源文件也已不可用的旧草稿仍只能 `skipped`；需要严格复核时重新生成草稿。
- 快照固定在生成时刻，不跟随源文件后续修改；这是草稿可审计性的预期行为，旧草稿回读路径才做 sha256 变化检查。
- 结构性增删（新增/删除模型、阈值、公式、工具、技能）仍走高级 JSON；本版只改善字段编辑后的 G2。
- 公开基线 `master` 尚未同步 v0.37–v0.51.3 的非敏感平台能力。

## 7. 验收结论

字段编辑修改 `models` 后，G2 不再一律跳过：有源文档快照或可验证的源文件时重新核对引用；无法核对时给出明确原因。真实服务已验证「改坏引用 → G2 fail → 改回 → G2 pass」的闭环，且确认/放弃后不保留源文档全文。
