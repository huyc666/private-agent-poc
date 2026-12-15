# v0.58.0 草稿缺口闭环与控制台页面减法

## 1. 目标

v0.57.x 的草稿详情把审批摘要、五道门、缺口、完整预览、结构编辑、
字段编辑和高级 JSON 堆在同一页；同时缺口只是提示文本，确认落包时
既不区分严重程度，也不要求审批人逐项确认。结果是：

- 阻断性问题（门禁失败、工具语法错误、更新稿丢失规则模型）仍可被
  审批人直接落包；
- 提示性缺口（缺失阈值、未量化标准、引用未命中）没有确认记录；
- 页面信息密度过高，非技术审批人难以判断当前该做什么。

v0.58.0 的目标是「页面减法 + 缺口闭环」：

1. 缺口结构化为 `blocking` / `advisory` 两级；
2. 门禁 `fail` 与阻断级缺口禁止确认落包；
3. 提示级缺口必须逐项勾选并填写理由，确认记录进入草稿审计；
4. 草稿详情改为页签，概览默认只读，确认落包使用独立弹窗。

本期不改变生成提示词、五道门判定逻辑、阈值三态语义和落包原子写入。

## 2. 缺口模型

### 2.1 字段

草稿 JSON 保留原有 `gaps: list[str]`，新增：

```json
{
  "gap_items": [
    {
      "id": "gap-1a2b3c4d5e",
      "text": "文档未给出阈值：...",
      "kind": "missing_threshold",
      "severity": "advisory",
      "source": "generation"
    }
  ],
  "gap_ack": {
    "ids": ["gap-1a2b3c4d5e"],
    "reason": "已与业务确认，二线城市标准由各单位自行掌握",
    "by": "finance_auditor",
    "ts": 1760000000.0
  }
}
```

`id` 由 `gap-` + `sha256(kind|text)[:10]` 生成，同一缺口在重复加载和
编辑后保持稳定（v0.73 起由 sha1 改为 sha256；该值只用于稳定标识，
不承担防篡改职责，见 `docs/specs/gap-fingerprint-sha256-v0.73.md`）。
`gap_items` 由 `_ensure_gap_items` 从 `gaps` 派生，
旧草稿在读取时自动补齐。

### 2.2 分类

`server/pack_draft.py::_classify_gap(text)` 按文本归类：

| kind | severity | 触发文本 |
| --- | --- | --- |
| `rules_lost` | blocking | 未保留既有规则模型 |
| `g3_syntax` | blocking | 工具代码语法错误 |
| `g2_traceability` | blocking | G2 溯源未通过 |
| `source_quote` | advisory | source_quote 未命中 |
| `deferred_standard` | advisory | 文档存在未量化标准 |
| `percent_standard` | advisory | 文档含百分比标准 |
| `missing_threshold` | advisory | 文档未给出阈值 / 缺 expr/op / 缺少具体数值 / legacy 缺 env / 布尔常量 |
| `other` | advisory | 其他 |

门禁结果单独进入阻断项：只有 `status == "fail"` 算阻断，`skipped`
不阻断。

### 2.3 确认状态

`server/pack_draft.py::confirmation_state(draft)` 返回：

- `gap_items`、`blocking_gaps`、`advisory_gaps`；
- `blockers`：门禁失败描述 + 阻断级缺口；
- `acknowledged_ids`、`unacknowledged_gaps`、`requires_ack`；
- `can_confirm`：无阻断且提示级缺口全部确认。

`_confirmation_error` 统一生成错误文案：

- 有阻断项：`存在阻断项，不能落包`；
- 提示缺口未确认：`还有 N 项提示级缺口未确认`；
- 确认理由少于 2 字：要求填写确认理由。

编辑保存后 `draft.pop("gap_ack", None)`，旧确认记录不再对新缺口生效。

## 3. 确认与落包

### 3.1 对话内确认

`server/pack_draft.py::confirm_pack_draft(draft_id, acknowledged_gaps="",
reason="")`：

1. 先校验 `confirmation_state`；
2. `_do()` 内先写 `gap_ack`，再调用 `packs.write_pack_from_spec`；
3. 审批 args 增加 `acknowledged_gaps` 列表和 `gap_reason`。

`server/tools_admin.py::confirm_pack_draft` 同步增加两个参数并透传，
避免对话确认丢失确认记录。

### 3.2 控制台代批

`confirm_pack_draft_console(draft_id, identity, acknowledged_gaps=None,
reason="")` 保留原有权限检查（审批人/管理员且非创建人），新增：

- 阻断项 → HTTP 409，返回 `blocking` 与 `gap_items`；
- 提示缺口未确认 → HTTP 409，返回 `unacknowledged`；
- 有提示缺口但理由不足 → HTTP 400；
- 成功 → 写 `gap_ack`，状态 `confirmed`，审计 detail 含确认数量与理由。

`POST /api/pack-drafts/{draft_id}/confirm` 接受可选 JSON body：

```json
{
  "acknowledged_gaps": ["gap-1a2b3c4d5e"],
  "reason": "已与业务确认"
}
```

确认成功后仍触发 Agent 图重建。

## 4. 控制台

草稿详情改为五个页签：

- **概览**：审批摘要、五道门、缺口、描述/版本/提示词只读摘要、
  折叠的「编辑基础信息」、折叠的完整预览、确认/放弃操作。
- **规则与阈值**：阈值表（模型/参数/数值/env/expr/状态/原文依据）、
  models 结构编辑与字段编辑。
- **工具与技能**：工具与技能摘要，以及对应结构/字段编辑。
- **环境变量**：env 表、env 字段编辑、权限与依赖结构编辑。
- **高级 JSON**：完整预览与整份 spec 编辑器。

确认按钮在有阻断项时变为「查看阻断项」；否则打开确认弹窗。弹窗：

- 有阻断项时只显示阻断清单和「知道了」；
- 无阻断时列出提示级缺口复选框和理由输入框；
- 前端校验全部勾选且理由不少于 2 字；
- 409 时展示服务端返回的阻断项或未确认项。

列表页缺口列显示 `N 项 · 阻断 M`。

## 5. 测试

`tests/test_pack_draft.py` 新增/调整：

- 缺口分类与 `confirmation_state`；
- 门禁失败时对话确认被阻断；
- 提示缺口必须全部确认且填写理由；
- 控制台门禁失败返回 409；
- 控制台页签与确认弹窗静态结构；
- 既有确认用例补 `acknowledged_gaps` 与 `reason`；
- 更新稿删除模型断言阻断文案。

定向：

- `tests/test_pack_draft.py tests/test_packs_spec.py` → **99 passed**
- 路由/控制台相关四个测试文件 → **103 passed**

全量：`python -m pytest -q` → **1668 passed / 28 skipped**。

### 5.1 真实冒烟与浏览器走查

API 验收：

- 提示级草稿 `pkd-8b0a099b82fe1c02`（`travel-v058-smoke`）不带确认
  直接落包 → HTTP 409；提交 `acknowledged_gaps` 与确认理由后落包成功。
- 阻断草稿 `pkd-d451931afbc03ff4`（`reception-v058-block`）把工具代码
  改坏后 G3/G4 未通过，确认落包 → HTTP 409「存在阻断项，不能落包」。
- 验收完成后已放弃两份草稿，并删除 `packs/travel-v058-smoke/`。

控制台走查：

- 列表显示 28 个草稿；阻断草稿缺口列为「1 项 · 阻断 1」，已落包
  冒烟草稿显示「1 项」。
- 阻断草稿详情页签为「概览 / 规则与阈值 / 工具与技能 / 环境变量 /
  高级 JSON」；概览显示审批摘要、G1/G2/G5 通过、G3/G4 未通过、
  「阻断 1 项 · 提示 0 项 · 阻断项处理前不能落包」，以及阻断缺口
  「工具代码语法错误（G3）：check_reception_compliance: SyntaxError:
  '(' was never closed (line 1)」。
- 当前登录人为草稿创建人时，概览按规则提示创建人需在对话中确认，
  控制台只允许审批人/管理员为他人代批，不显示本人代批按钮。

## 6. 已知限制

- 缺口分类依赖中文文本前缀，提示词或工具文案改动后需要同步更新规则。
- 确认记录只保存最近一次，编辑后清空；历史确认进入审计日志。
- 门禁 `skipped` 不阻断，例如沙箱不可达时 G4 跳过仍需人工判断。
- 旧草稿没有 `gap_items` 时按文本重新分类，可能与生成时分类不完全一致。
