# v0.58.1 缺口类型中文化

## 1. 目标

缺口类型在代码、草稿 JSON 与 API 中继续使用稳定的英文机器码，用户界面与对话预览统一显示中文同义名称。

内部字段不变：

- `kind`：英文/符号机器码，如 `missing_threshold`。
- `severity`：`blocking` / `advisory`。
- `label`：中文展示名，作为兼容兜底。

## 2. 实现

### 2.1 服务端

`server/pack_draft.py` 新增 `_gap_kind_label(item)`：

- 仅按 `kind` 查中文映射；
- 未知类型返回「其他」，不把英文机器码透传到界面。

`preview_text` 的缺口行改为：

```text
- [提示 · 未量化标准] gap-xxxxxxxxxx <缺口原文>
```

### 2.2 控制台

`web/console.html` 新增 `PACK_GAP_KIND_LABELS` 与 `packDraftGapKindLabel(item)`：

- 缺口列表在阻断/提示徽标后显示中文类型；
- 确认弹窗逐项展示「【中文类型】缺口原文」；
- 未知 `kind` 显示「其他」。

中文映射：

| kind | 界面名称 |
|---|---|
| `rules_lost` | 规则模型丢失 |
| `g3_syntax` | 工具代码语法错误 |
| `g2_traceability` | 溯源未通过 |
| `source_quote` | 原文依据未命中 |
| `deferred_standard` | 未量化标准 |
| `percent_standard` | 百分比标准 |
| `missing_threshold` | 阈值缺失 |
| `other` | 其他 |

## 3. 测试

- 新增 `test_preview_gap_type_uses_chinese_label`：预览出现「未量化标准」，不出现 `deferred_standard`。
- 新增 `test_gap_kind_label_falls_back_to_other`：未知 `kind` 与空条目均回退「其他」。
- 控制台静态用例增加中文映射、`packDraftGapKindLabel`、`gap-type` 与中文类型标记。
- 定向：`python -m pytest tests/test_pack_draft.py tests/test_console_ui.py -q` → **105 passed**。
- 全量：`python -m pytest -q` → **2070 passed / 28 skipped**（629.39s）。

### 3.1 真实界面验收（2026-12-12）

环境：本机 `http://127.0.0.1:7100`，管理员 `ui-check-admin` 与审批人
`finance_auditor`。验收夹具 `pkd-5b5e0e0e0e0e0e0e` 含两项提示级缺口：
`deferred_standard` 与 `missing_threshold`。

| 验收项 | 实际操作与结果 | 结论 |
|---|---|---|
| 包草稿列表缺口列 | 显示 `2 项 · 未量化标准、阈值缺失`，不出现英文 `kind` | 通过 |
| 详情缺口徽标 | 两项均显示「提示」徽标 +「未量化标准」/「阈值缺失」中文类型 | 通过 |
| 确认弹窗 | 逐项显示「【未量化标准】缺口原文」与「【阈值缺失】缺口原文」 | 通过 |
| 对话预览 | 缺口行显示 `[提示 · 未量化标准]` 与 `[提示 · 阈值缺失]` | 通过 |

验收中发现列表缺口列原先只显示 `N 项 · 阻断 M`，没有中文类型；已补为
「数量 + 中文类型 + 阻断数」，并增加静态用例约束 `renderPackDrafts`
使用 `packDraftGapItems` 与 `packDraftGapKindLabel`。验收夹具已删除。

## 4. 验收标准（AC 账本）

| # | 验收标准 | 验证证据 |
|---|---|---|
| AC1 | 草稿 JSON 与 API 的 `gap_items[].kind` 保持英文机器码，`severity`、`label` 字段不变 | `test_gap_items_classification_and_confirmation_state` 断言 `kind == deferred_standard` |
| AC2 | 对话预览的缺口行只显示中文类型，不出现英文 `kind` | `test_preview_gap_type_uses_chinese_label`；§3.1 对话预览 |
| AC3 | 包草稿列表缺口列显示「数量 + 中文类型 + 阻断数」，不显示英文 `kind` | `test_console_renders_gap_tabs_and_confirm_dialog` 对 `renderPackDrafts` 的静态断言；§3.1 列表 |
| AC4 | 详情缺口徽标与确认弹窗均显示中文类型，弹窗格式为「【中文类型】缺口原文」 | 控制台静态用例；§3.1 详情与确认弹窗 |
| AC5 | 未知 `kind` 在服务端与控制台均回退为「其他」，不透传机器码 | `test_gap_kind_label_falls_back_to_other`；控制台 `packDraftGapKindLabel` 的 `|| '其他'` 静态断言 |
| AC6 | 同一缺口在预览、列表、详情、确认弹窗中的中文名称一致 | §3.1 使用同一夹具逐项实测；各渲染入口共用 `packDraftGapKindLabel` / 相同映射 |
