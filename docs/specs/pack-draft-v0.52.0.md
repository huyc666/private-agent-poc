# 包草稿 v0.52.0：控制台结构性编辑

## 1. 目标

v0.51.x 已支持按字段路径修改草稿，但新增或删除模型、阈值、公式、工具、技能仍要打开「高级：整份 spec」JSON。v0.52.0 把常见结构操作收进受控编辑协议，让非技术用户可以在控制台完成：

- 新增 / 删除规则模型；
- 在指定模型下新增 / 删除阈值与公式；
- 新增 / 删除工具、技能；
- 新增 / 删除权限、依赖环境变量、依赖模块。

结构编辑不能绕过既有门禁。每次保存仍执行完整复检，失败项保留在草稿中供人工处理；落包层的「更新不得静默清空规则模型/阈值」硬拒绝继续生效。

## 2. API 契约

复用 `POST /api/pack-drafts/{draft_id}/fields`，不新增路由。请求体：

```json
{
  "edits": [
    {"op": "set", "path": "prompt", "value": "新的提示词"},
    {"op": "add", "path": "models", "value": {"id": "m2", "purpose": "", "thresholds": [], "formulas": []}},
    {"op": "remove", "path": "tools/1"}
  ]
}
```

- `op` 缺省为 `set`，兼容 v0.51.0 客户端。
- `set` 沿用字段路径语义：`a/b/0/c`；包名不可改；数组只能改已有下标；dict 只能改已有子键，`env` 例外可新增键；`env/KEY=null` 删除键。
- `add` 只允许受控容器：顶层 `models`、`tools`、`skills`、`permissions`、`requires_env`、`requires_modules`，以及 `models/<下标>/thresholds`、`models/<下标>/formulas`。
- `remove` 的路径末段必须是数组下标，例如 `models/0`、`models/0/thresholds/1`、`tools/2`。
- 单次最多 200 项编辑；任一项校验失败则整批不保存，返回 `编辑失败：...`。

### 2.1 新增校验

- 标量数组只能追加非空字符串。
- 对象数组只能追加对象；模型必须有 `id`，工具/技能/阈值/公式必须有 `name`。
- 工具名必须匹配 `custom_tools.NAME_PATTERN`；技能名必须匹配 `^[a-z0-9][a-z0-9-]{0,49}$`。
- 模型数不超过 `config.PACK_DRAFT_MAX_MODELS`（3），工具数不超过 `packs.SPEC_MAX_TOOLS`（3），技能数不超过 `packs.SPEC_MAX_SKILLS`（2）。
- 同一数组内模型 `id` 或条目 `name` 不区分大小写去重。
- 新增内容深拷贝后写入草稿，避免调用方引用被后续修改。

### 2.2 保存与复检

结构编辑与字段编辑共用 `_save_edited_spec`：

1. 校验包名、`env/tools/skills/models` 类型与 2MB 上限；
2. `_normalize_spec_math` 归一化 Unicode 数学符号；
3. 重跑 G1（结构）、G3（代码）、G4（沙箱）、G5（公式）；
4. `models` 未变时沿用旧 G2；变化时用 v0.51.3 源文档快照重跑 G2，无法复检则明确 `skipped`；
5. 刷新 diff 与审批摘要，写审计「编辑包草稿」。

落包层 `write_pack_from_spec(..., overwrite=True)` 仍会拒绝更新草稿把旧 `models` 或阈值清空；因此「草稿内先删、落包时拒绝」是有意设计：允许用户先调整结构，由落包门给出最终硬约束和可读错误。

## 3. 控制台

草稿详情新增 `结构编辑` 面板：

- 顶部按钮：添加模型、添加工具、添加技能；
- 模型下嵌套显示阈值与公式，可逐项删除并继续添加；
- 工具、技能、权限、依赖环境变量、依赖模块分列表显示，可逐项删除；
- 新增使用浏览器 `prompt()` 输入名称，自动填入安全占位模板；工具模板带同名函数和 docstring，阈值/公式模板为 `x > 0` 的 `missing` 占位，待用户补文档依据；
- 每次操作直接调用 `/fields`，成功后刷新详情、清单、门禁、摘要与 diff。

面板只对 `can_edit`（创建人且 pending）显示；审批人只读。

## 4. 测试与验收

新增用例覆盖：

- 阈值/模型/工具/技能的增删与列表结果；
- 技能数上限导致整批失败时不产生半写；
- 重复模型、非法工具名、非法删除路径、未支持容器、未知 `op` 拒绝；
- 更新草稿删除模型后保存成功，但确认落包被 `write_pack_from_spec` 拒绝；
- 控制台结构面板静态存在。

定向回归：`python -m pytest tests/test_pack_draft.py tests/test_packs_spec.py tests/test_console_ui.py -q` → 90 passed；全量回归 **2015 passed / 28 skipped**（v0.51.3 为 2010 / 28，本轮新增 5 例）。

真实服务冒烟（7100，`deepseek-flash`，81 工具，11 包）：

- 从 `uploads/shared/pack-draft-v051-quality.md` 生成草稿 `pkd-4df22bf9458793bb`，初始 G4 fail（生成工具跨文件调用 `get_standards`）；
- 添加模型 `manual-model`、添加 derived 阈值，删除两个跨文件工具后 G1–G5 全部 pass；
- 尝试同时添加工具/技能/权限时，技能数超过上限，接口返回 400，复查确认工具与权限均未半写；
- 单独添加工具与权限后门禁仍全过，再逐项删除；全部测试完成后草稿已放弃，未落包。

## 5. 已知限制

- 不支持任意深层数组、排序或批量模板导入；只覆盖上述受控容器。
- 删除最后一个模型/阈值在草稿层允许，更新落包时可能被硬拒绝；创建包可落空规则模型。
- 新增条目使用通用占位内容，仍需在字段编辑或高级 JSON 中补齐文档依据、工具实现和技能步骤。
- 并发编辑没有版本号或乐观锁；后保存者覆盖前者。
