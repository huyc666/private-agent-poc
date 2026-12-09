# v0.56.0 包草稿生成可观测

## 1. 背景

文档转领域包的一次生成可能包含多轮模型调用：JSON 解析失败会重试，G4 沙箱冒烟失败
或更新稿丢失规则模型时会回灌修复提示再调一次。此前只能从日志或模型侧账单推断成本，
草稿本身不记录调用次数、耗时和 token，控制台也无法比较不同文档或模型的开销。

本期把生成指标固化进草稿：每次生成结束时记录模型调用次数、总耗时、模型耗时、
输入/输出/总 token、模型名，以及每一轮调用的耗时与 token。指标只做观测，不参与
门禁判定，也不改变审批与落包流程。

## 2. 指标结构

草稿 JSON 新增 `metrics` 字段：

```json
{
  "model": "deepseek-flash",
  "calls": 2,
  "elapsed_ms": 34471,
  "llm_ms": 33984,
  "input_tokens": 2286,
  "output_tokens": 10826,
  "total_tokens": 13112,
  "attempts": [
    {"elapsed_ms": 13678, "input_tokens": 1075,
     "output_tokens": 4240, "total_tokens": 5315},
    {"elapsed_ms": 20306, "input_tokens": 1211,
     "output_tokens": 6586, "total_tokens": 7797}
  ]
}
```

- `calls`：实际模型调用次数，包含 JSON 修复、G4 回灌与规则模型回灌重试。
- `elapsed_ms`：从进入生成函数到草稿落盘的总耗时。
- `llm_ms`：各轮模型调用耗时之和；与总耗时之差即后处理、门禁与沙箱冒烟开销。
- `input_tokens` / `output_tokens` / `total_tokens`：各轮 usage 累加；总数为 0 时
  回退为输入 + 输出。
- `attempts`：逐轮记录耗时与 token，顺序与调用顺序一致。
- `model`：优先取模型响应元数据中的模型名，缺失时取当前 `STATE.llm.model_name`。

usage 提取兼容两种常见返回：

1. LangChain `usage_metadata`：`input_tokens` / `output_tokens` / `total_tokens`。
2. `response_metadata.token_usage` 或 `response_metadata.usage`：
   `prompt_tokens` / `completion_tokens` / `total_tokens`。

模型或服务不返回 usage 时，token 字段记 0，调用次数与耗时仍然有效。

## 3. 记录与展示

### 3.1 生成与审计

`server/pack_draft.py`：

- `_usage_from_response(resp)`：统一提取单轮 usage。
- `_invoke_llm(messages, metrics)`：包住 `STATE.llm.ainvoke`，计时并累加指标。
- `draft_pack_from_doc`：生成开始即初始化 metrics，草稿落盘前写入总耗时。
- 审计 detail 追加 `calls=... elapsed_ms=... tokens=...`，便于从审计日志反查成本。

### 3.2 对话与预览

- 对话生成回执新增一行：`生成指标：模型调用 N 次 / 耗时 X.Xs / tokens N`。
- `preview_text` 的 Markdown 预览新增：模型调用、总耗时、LLM 耗时、token 明细。
- `preview_pack_draft`、`list_pack_drafts` 与 `draft_detail` 均返回 `metrics`。

### 3.3 控制台

- 「包草稿」列表新增「生成耗时」列，显示 `N ms` 或 `X.X s`；无指标显示 `—`。
- 详情元信息下方新增「生成指标」行：调用次数、总耗时、LLM 耗时、token
  （入/出）与模型名；`calls=0` 时不渲染。
- 指标不写入草稿 spec，不进入落包产物，也不影响 diff、审批摘要或门禁。

## 4. 测试

- `tests/test_pack_draft.py::test_usage_from_response_variants`：覆盖
  `usage_metadata` 与 `token_usage` 两种返回。
- `tests/test_pack_draft.py::test_draft_records_generation_metrics`：伪造带 usage 的
  模型响应，断言草稿、对话回执、预览、详情与列表均带指标。
- 控制台静态断言新增「生成耗时」、`packDraftDuration` 与「生成指标：」。
- 定向 `tests/test_pack_draft.py tests/test_pack_migration.py tests/test_pack_eval.py`
  **86 passed**。
- 全量回归见 README 版本记录与 HANDOFF。

真实冒烟（`deepseek-flash`，访客接待文档）：

- 草稿包名 `metrics-v056-pro`，G1–G5 全部通过。
- 首轮 G4 失败后自动回灌重试，`calls=2`；总耗时 34.5s，LLM 34.0s，
  13,112 tokens（入 2,286 / 出 10,826）。
- 两轮分项：13.7s / 5,315 tokens，20.3s / 7,797 tokens。
- API 详情与预览均返回同一组指标；冒烟后草稿已放弃，未落包。

## 5. 限制

- token 统计依赖模型服务返回 usage；缺失时显示 0，不代表真实消耗为 0。
- `elapsed_ms` 包含沙箱 G4 冒烟时间，`llm_ms` 只统计模型调用，两者差值可作为
  门禁/沙箱开销参考，但不拆分到每一道门。
- 指标随草稿保存，不进入运行时用量库；跨草稿成本汇总仍需从审计或模型侧账单统计。
- 旧草稿没有 `metrics` 字段，列表显示 `—`，详情不渲染指标行。
