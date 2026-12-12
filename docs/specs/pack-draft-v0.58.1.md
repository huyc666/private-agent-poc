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
- 控制台静态用例增加中文映射、`packDraftGapKindLabel`、`gap-type` 与中文类型标记。
- 定向：`python -m pytest tests/test_pack_draft.py tests/test_console_ui.py -q` → **104 passed**。
- 全量：`python -m pytest -q` → **1669 passed / 28 skipped**。
