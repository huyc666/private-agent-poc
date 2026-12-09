# 包草稿 v0.51.0：字段级编辑与审批摘要

状态：已实现（v0.51.0）

## 1. 背景

v0.49.0 的草稿编辑只接受整份 spec JSON。FDE 和业务审批人面对阈值、env、工具代码时，仍要自己找字段、改 JSON、担心括号和转义；v0.50.0 的更新草稿虽然有 Markdown diff，但审批人仍要逐段读技术差异。

本期目标：

1. 控制台提供字段级表单，按「描述 / 提示词 / 环境变量 / 规则模型 / 工具 / 技能」分组编辑。
2. 后端按字段路径批量保存，保存后自动复检门禁。
3. 为每份草稿生成确定性的中文审批摘要，说明用途、阈值、变化、门禁、缺口和审批建议。
4. 审批卡片和审批 args 携带摘要，审批人不必打开 JSON。

## 2. 范围

### 2.1 字段编辑 API

`POST /api/pack-drafts/{draft_id}/fields`

```json
{
  "edits": [
    {"path": "env/RECEPTION_MEAL_LIMIT", "value": "150"},
    {"path": "models/0/thresholds/0/expr", "value": "160"}
  ]
}
```

约束：

- 仅创建人可编辑，且草稿必须为 `pending`。
- 单次 1–200 项；任一项失败则整批不保存。
- 路径格式 `a/b/0/c`；顶层只允许 `version/description/prompt/permissions/env/requires_env/requires_modules/models/tools/skills`。
- 包名不可修改；数组只能修改已有下标，不能借字段编辑新增/删除模型或阈值（结构性变更走高级 JSON）。
- 字典只允许已有子键；`env` 例外，可新增 `env/KEY`，键名须匹配 `^[A-Za-z_][A-Za-z0-9_]*$`。
- `env/KEY = null` 删除该键；阈值对象的 `env = ""` 归一为 `null`。

### 2.2 保存与复检

`edit_pack_draft_fields` 深拷贝 spec → 逐项应用 → 调 `_save_edited_spec`：

- 校验包名、`env/tools/skills/models` 类型、2MB 上限。
- 数学符号归一化。
- 重跑 G1、G3、G4、G5；`models` 未变时复用原 G2，变化时 G2 标 `skipped`。
- 重新生成 `diff`（更新草稿）与 `approval_summary`，写审计「编辑包草稿」。

整份 JSON 编辑 `POST /api/pack-drafts/{id}/edit` 复用同一保存函数，行为一致。

### 2.3 审批摘要

`build_approval_summary(spec, gaps, gates, old=None, update_of="")` 为纯函数，不调用模型。

创建草稿：

- 包名与用途；
- 规则阈值（provided 当前值 / derived 表达式 / missing 待补充），最多 8 条；
- 工具、技能；
- 门禁、缺口、审批建议。

更新草稿：

- 目标包与更新后用途；
- 描述、版本、提示词长度、env、阈值、公式、工具、技能变化，最多 14 条；
- 删除 env/阈值/公式/工具/技能时提示「删除能力」风险；
- 门禁、缺口、审批建议。

更新包如果未保存规则模型（`read_pack_as_spec` 的 `models` 为空），不逐条伪造「新增阈值」，合并为「新增 N 项规则阈值（旧包未保存规则模型）」。

摘要写入草稿 `approval_summary`，并在以下位置展示/传递：

- `preview_text` 的「### 审批摘要」；
- 控制台详情顶部摘要框；
- `confirm_pack_draft` 的审批 args `summary`（截 700 字）。

### 2.4 控制台

- 详情页在元信息后显示审批摘要。
- spec 区域先显示字段编辑器，再保留只读/可编辑的「高级：整份 spec（JSON）」。
- 字段控件：布尔 checkbox、数字 number、长文本/代码 textarea、列表/空对象 JSON textarea。
- 只收集真正变化的字段；数字与 JSON 在前端校验，失败不请求。
- 保存成功 toast 首行，刷新详情与清单。

## 3. 测试

- 字段路径修改成功并刷新摘要/G2。
- 非法路径、越界下标、包名、env 键名、非创建人。
- 更新草稿字段编辑后 diff 与摘要刷新。
- 审批摘要覆盖阈值表达式/env 变化、删除能力风险、旧包无模型时的合并文案。
- 确认落包审批 args 携带摘要。
- 控制台静态断言：字段编辑器、摘要框、`/fields`、保存文案。
- 路由错误映射：字段编辑失败 → 400。

全量回归：**2000 passed / 28 skipped**（v0.50.0 为 1992 / 28，本期新增 8 例）。

## 4. 验收记录

真实服务（`deepseek-flash`，81 工具 / 11 包）重启后：

- 对 `visit-reception-demo` 的 pending 更新草稿调 `/fields`，一次修改 `env/RECEPTION_MEAL_LIMIT=150`、阈值 expr、source_quote。
- 返回「已保存：3 项字段修改」，G1/G3/G4/G5 通过，G2 `skipped`。
- 详情摘要在原更新摘要后追加阈值变化；`diff` 含「#### 规则阈值」。
- 控制台脚本通过 Node 语法检查。

## 5. 已知限制

- 字段编辑不支持新增/删除模型、阈值、公式、工具、技能；这些结构性变更走高级 JSON。
- 手工改 `models` 后 G2 只能 `skipped`，因为草稿不保存原文档全文。
- 更新包不持久化规则模型，旧包阈值无法逐项对比，摘要按「旧包未保存规则模型」合并说明。
- 已生成草稿的 `approval_summary` 是落盘快照；代码升级后旧草稿要重新保存/编辑才会用新摘要逻辑重建。
