# 包草稿 v0.49.1：公式符号归一化与更新链路加固

状态：已实施。前置：`docs/specs/pack-draft-v0.49.0.md`。

## 1. 目标

针对 v0.49.0 真实更新冒烟暴露的粗糙点做小范围收口：

1. 模型常把公式写成 `×`、`÷`、`−`、`≤`、`≥` 等 Unicode 符号，G5 不应因此误红；
2. 生成提示词应明确要求 ASCII 数学符号；
3. 更新草稿不得因模型漏写版本号而把既有包降级；
4. 控制台代批落包后应立即重建 Agent 图，不能要求人工重启才挂载新包。

## 2. 验收标准

- AC1 公式归一化：模型阈值 `expr`、`op` 以及公式 `expr` 中的常见 Unicode 数学符号，在草稿落盘前统一转成 ASCII；手工编辑保存时同样归一化。
- AC2 求值兜底：`_eval_formula` 在解析前再次归一化，历史草稿中的 Unicode 公式也能完成 G5 复算。
- AC3 提示词约束：`_GEN_SYSTEM` 明确要求公式与比较只使用 ASCII `+ - * / % < <= > >= == !=`。
- AC4 版本保留：更新既有包时，若模型输出缺少 `version` 且目标包有版本，草稿沿用目标包版本，避免落包默认成 `0.1.0`。
- AC5 落包即生效：控制台确认接口返回成功时，同步调用 `tools_admin._reload_graph()`。
- AC6 真实验收：pro 模型对 `visit-reception-demo` 的 150 元更新首稿 G5 直接通过，公式落盘为 ASCII；第三人代批后包内容正确。

## 3. 设计

### 3.1 公式归一化

`server/pack_draft.py` 新增：

- `_FORMULA_SYMBOLS = str.maketrans({...})`：覆盖全角/半角乘除、加减、百分号、比较符、括号与逗号；
- `_normalize_formula(expr) -> str`：单表达式翻译；
- `_normalize_spec_math(spec) -> None`：遍历 `models[].thresholds[].expr`、`thresholds[].op`、`models[].formulas[].expr`。

调用点：

- `_postprocess_spec` 在模型字段归一化后调用；
- `edit_pack_draft` 在类型与体积校验后调用；
- `_eval_formula` 解析前调用，作为历史草稿与绕过入口的兜底。

主要映射：`× ✕ ✖ ＊ · ⋅ → *`、`÷ ／ → /`、`− – — － ﹣ → -`、`＋ → +`、`％ → %`、`≤ ≦ → <=`、`≥ ≧ → >=`、`≠ → !=`、`＜ ＞ ＝ → < > ==`，以及全角括号/逗号。

### 3.2 提示词

`_GEN_SYSTEM` 新增第 7 条：公式和比较运算符只能使用 ASCII 形式，不得输出 Unicode 数学符号。

### 3.3 更新版本保留

`draft_pack_from_doc(..., target_pack=...)` 在后处理之后检查：

```python
if old_version and not str(spec.get("version") or "").strip():
    spec["version"] = old_version
```

只补空值，不覆盖模型显式给出的版本号。

### 3.4 控制台落包后重载

`POST /api/pack-drafts/{id}/confirm` 成功（`status == 200`）后懒导入 `tools_admin` 并调用 `_reload_graph()`，与对话工具确认路径一致。失败时不重载。

## 4. 非目标

- 不做自然语言公式解析，只做符号替换；
- 不自动升级版本号，也不阻止模型主动升级；
- 不改变五道门的判定口径；
- 不处理沙箱不可达时的 G4 `skipped` 语义。

## 5. 测试

- `tests/test_pack_draft.py`：
  - 提示词包含 ASCII 规则；
  - `_normalize_formula` 与 `_eval_formula` 的 Unicode 兜底；
  - `_postprocess_spec` 同时归一化阈值与公式；
  - 编辑草稿保存后阈值 `expr/op` 为 ASCII；
  - 更新草稿保留既有版本号并写入 `pack.yaml`；
  - 控制台确认路由成功后触发图重载。
- 全量回归：1979 passed / 28 skipped。

## 6. 实现评审记录

### 6.1 pro 真实更新冒烟

- 输入：`uploads/shared/pack-update-demo.md`，要求把 `visit-reception-demo` 工作餐人均标准更新为 150 元，其余不变。
- 草稿：`pkd-b902068d847b3926`，G1/G2/G3/G5 pass，G4 skipped（沙箱不可达），gaps 为空。
- 阈值落盘：`150 <= RECEPTION_MEAL_LIMIT`、`1.5 <= RECEPTION_COMPANION_RATIO`、`300 <= RECEPTION_GIFT_LIMIT`、`0 > None`（derived）；公式 `meal_total - 150 * headcount`，全部为 ASCII。
- 版本：`0.2.0`；首轮未修复版本保留时曾出现空版本，已由 AC4 修复并用测试锁定。
- `finance_auditor` 第三人代批成功，`packs/visit-reception-demo` 原子更新为 150 元口径；对话复算 2000 元 / 10 人 → 超标 500 元。
- 冒烟后已把样例包恢复到仓库基线的 120 元口径。

### 6.2 收尾复检

- 恢复 Kiri 引擎与 `poc-sandbox` 容器后，对同一草稿 `pkd-b902068d847b3926` 重跑五道门：G1–G5 全部 pass，G4 空参冒烟返回 `need_more_info` 且工具无异常。
- `/api/health` 显示 `custom_tools_exec=sandbox`、11 个包全部 `ok/enabled`；沙箱可用性不再依赖重启服务。
- 控制台代批后的图重载已修复并单测覆盖；本轮未再重复「确认更新后不重启直接对话调工具」的端到端验证。
