# v0.54.0 包草稿质量评测基线

状态：已完成

## 1. 背景与目标

v0.48–v0.53 的文档转领域包能力一直靠人工验收：每次切 pro、挑几份文档、手动看阈值和五道门，结果不可重复，也无法横向比较 flash 与 pro。本期把手工验收固化成一套可重复运行的评测基线：

- 固定语料：每份文档配一份期望标准（阈值、缺口范围、可选工具探针）。
- 固定流程：生成草稿 → 五道门 → 阈值比对 → 可选落包与工具探针。
- 固定输出：JSON + Markdown 报告，记录通过率、阈值命中、耗时、模型调用次数与 token。
- 与运行时隔离：评测使用临时 `PACKS_DIR` / `PACK_DRAFTS_DIR` / 数据库，不污染服务数据。

本期不修改生成提示词、门禁逻辑或落包行为，只新增评测工具、语料与测试；评测暴露的问题留待下一轮加固。

## 2. 语料

目录：`evals/pack_drafts/corpus/<case>/`

- `doc.md`：输入文档。
- `expect.json`：期望标准。

当前 5 个用例：

| 用例 | 场景 | 期望阈值 | gaps | 工具探针 |
|---|---|---|---|---|
| `reception` | 客户接待费用 | 180、2 倍、400、5000、10000 | 0–1 | `check_reception_cost(3000, 10)` 含 1200 |
| `travel` | 差旅费用 | 600、100 | 1–3 | 无 |
| `contract` | 合同付款与违约 | 30%、5%、0.05%、30 天、1000000、500000、2000000 | 0–1 | 无 |
| `procurement` | 采购审批与比价 | 5000、50000、10000、3 家 | 0–1 | 无 |
| `expense-deadline` | 报销时限 | 30 天、90 天、5000 | 0–1 | 无 |

`travel` 故意留出缺口：文档只给一线城市住宿标准与伙食补助，二线城市标准写「自行确定」。期望模型把它标成 `missing`，不得编造数值。

## 3. 评分规则

### 3.1 阈值匹配

按「数值 + 原文片段」一对一匹配，不依赖模型自拟的 env 名。原因：同一标准在不同模型下可能叫 `MEAL_LIMIT`、`MEAL_COST_LIMIT` 或 `RECEPTION_MEAL_LIMIT`，env 名不稳定。

- 数值容差：绝对 `1e-4`，或相对 `0.1%`，取较大者。
- 原文片段：规范化空白后做子串匹配，但数字边界必须完整。例如 `5%` 不能命中 `0.05%`。
- 百分数等价：期望项可写 `values`，如 `[0.3, 30]`、`[0.0005, 0.05]`，接受小数或百分数写法。
- 同一标准多种措辞：期望项可写 `quotes`，如 `["2 倍", "比例超过 2"]`。
- 代码兜底：`allow_code: true` 时，若阈值表没有该数值，会到 `models[].formulas[].expr` 与工具代码里找常量。用于「标准被实现进工具而不是阈值表」的情况；只对明确声明的期望项生效。
- 三态分池：`provided` 与 `derived` 分开匹配；`missing` 不计入命中率。
- 额外 `provided` 阈值会记录在 `threshold_extra`，不直接判失败，供人工查看。

### 3.2 通过条件

单个用例同时满足以下条件才算通过：

1. G1–G5 全部 `pass`。
2. 期望阈值全部命中（准确率 100%）。
3. gaps 数量落在期望区间。

生成/解析错误单独记为 `error`，不计通过，阈值命中按 0 计。

## 4. 执行器

命令：`tools/eval_pack_drafts.py`

```powershell
python tools/eval_pack_drafts.py --repeat 2 --out data/eval/baseline-flash
python tools/eval_pack_drafts.py --model deepseek-v4-pro --timeout 900 --out data/eval/baseline-pro
python tools/eval_pack_drafts.py --case reception --keep
```

主要参数：

| 参数 | 说明 |
|---|---|
| `--corpus` | 语料根目录，默认 `evals/pack_drafts/corpus` |
| `--out` | 报告输出目录，默认 `data/eval` |
| `--model` | 覆盖 `.env` 的 `MODEL_NAME` |
| `--case` | 只跑指定用例，可重复 |
| `--limit` | 最多跑 N 个用例 |
| `--repeat` | 每个用例重复次数，默认 1；质量对比建议 2–3 |
| `--timeout` | 单例超时秒数，默认 900；pro 单次调用可达数分钟 |
| `--confirm` | 额外走一次临时落包，验证 `write_pack_from_spec` |
| `--probes` | 执行 `expect.json` 里的工具探针 |
| `--keep` | 保留临时目录与草稿，便于排查 |
| `--strict` | 有未通过用例时退出码 1 |

隔离方式：

- 启动时把 `PACKS_DIR`、`PACK_DRAFTS_DIR`、`USAGE_DB`、`STATE_DB` 指向本次运行的临时目录。
- 每个用例结束调用 `discard_pack_draft`；`--confirm` 落出的包在临时 `PACKS_DIR` 内，随临时目录删除。
- 评测不调用服务 7100，直接使用 `pack_draft` / `packs` / `custom_tools`，因此服务是否重启不影响评测。

计量：

- 通过 LangChain callback 读取 `usage_metadata`，累计模型调用次数、输入/输出 token。
- token 为模型返回的 usage 数据，不同提供商的口径可能略有差异。

## 5. 基线结果（2026-12-09）

### 5.1 flash（`--repeat 2`）

- 通过 **7/10**，平均阈值命中 **90%**，总耗时 **378.3s**，模型调用 **20** 次，tokens **133,627**。
- 报告：`data/eval/baseline-flash-v054/`（已 gitignore）。

未通过：

- `expense-deadline#1`：G5 fail，`payment_blocked: 非法常量 False`、`payment_allowed: 非法常量 True`。
- `travel#1`：G4 fail，两个工具 `name 'os' is not defined`。
- `procurement#2`：生成失败，两次输出均 `JSONDecodeError`，未落草稿。

### 5.2 pro（`--timeout 900`）

- 通过 **3/5**，平均阈值命中 **97%**，总耗时 **1048.7s**，模型调用 **10** 次，tokens **110,357**。
- 报告：`data/eval/baseline-pro-v054/`（已 gitignore）。

未通过：

- `contract`：6/7，缺 `0.05%` 违约金日费率阈值。
- `expense-deadline`：G5 fail，`missing_document_return_rule: 非法常量 False`、`missing_document: 非法常量 False`。

### 5.3 解读

单次或两次运行只能作为样本，不能当成稳定质量分。同日多轮的差异说明：

- pro 上一轮 `procurement` 因 G2 伪造公式引用失败，本轮通过；`reception` 上一轮缺 2 倍阈值，本轮通过。
- flash 的 JSON 解析失败在 `travel`、`procurement` 都出现过，约每 10 次生成 1 次。
- 两轮 flash 的合同用例都能命中 0.05% 费率，pro 本轮漏掉，说明「费率是否进入规则模型」存在模型间与轮次间差异。

## 6. 评测暴露的问题

1. **布尔常量公式**：模型把 `payment_allowed = True` / `missing_document = False` 写进 `models[].formulas[].expr`，G5 以「非法常量」拒绝。布尔判断应放在工具代码或阈值 `expr` 中，公式只保留数值表达式。
2. **工具缺 `import os`**：生成工具直接使用 `os.environ` 但未导入，G4 报 `name 'os' is not defined`。提示词需要明确「使用 os 必须先 import os」。
3. **JSON 输出不稳定**：flash 偶发两次尝试都不是合法 JSON。现有生成循环只做一次 JSON 修复重试；可考虑多候选代码块提取或增加一次重试。
4. **费率阈值缺失**：pro 有时只把 0.05% 写进工具代码，不写进 `models`。行为可能正确，但更新草稿的 diff、审批摘要和规则审计看不到该标准。
5. **G2 能抓到伪造引用**：同日另一轮 pro 的 `procurement` 出现 `budget.公式 overspend_amount: 未命中`，说明溯源门有效，但模型输出不稳定。

## 7. 测试

- 新增 `tests/test_pack_eval.py`：13 例，覆盖语料加载、坏 `expect.json`、数值/片段匹配、百分数等价、数字边界、备选原文、代码兜底、derived 池、gaps/门禁失败、Markdown 渲染。
- 定向：`python -m pytest tests/test_pack_eval.py -q` → 13 passed。
- 全量回归见 README 版本记录与 HANDOFF。

## 8. 限制

- 语料只有 5 份，覆盖接待、差旅、合同、采购、报销；行业面还不够宽。
- 期望标准是人工整理的「最低必含项」，不校验工具计算细节；工具探针目前只有接待一例。
- 阈值匹配按数值与原文，不校验单位换算是否正确（例如把 0.05% 写成 0.0005 还是 0.05/100 都接受）。
- pro 单轮成本高，默认只跑 1 次；正式对比建议至少 2 次并记录方差。
- 报告目录 `data/eval/` 已 gitignore，不随仓库提交；需要留档时手动复制到 `docs/` 或制品库。
