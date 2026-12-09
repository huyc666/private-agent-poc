# v0.57.0 包草稿生成加固

## 1. 目标

v0.54.0 质量评测暴露了五类生成稳定性问题。本期只做针对性加固，
不改变五道门判定口径、阈值三态语义与既有提示词风格：

1. 布尔常量写进公式表达式，G5 以「非法常量」拒绝。
2. 工具代码使用 `os.environ` 却漏写 `import os`，G4 运行失败。
3. flash 偶发连续输出非 JSON，草稿生成直接失败。
4. pro 偶尔只把费率写进工具代码，没有写入 `models.thresholds`。
5. pro 偶发伪造 `source_quote`，G2 溯源失败。

## 2. 改动

### 2.1 布尔常量（`server/pack_draft.py`）

- 生成提示词规则 7 明确：`formulas[].expr` 只写数值表达式，禁止
  `True/False` 等布尔常量；布尔判断移入工具代码或阈值 `expr` 比较式。
- 新增 `_strip_boolean_exprs(spec)`：后处理阶段扫描阈值与公式的
  `expr`，命中布尔常量则清空 `expr`、阈值同时清空 `env/op`，
  状态降级为 `missing`，按模型聚合一条 gap。
- 通用 missing gap 通过对象 id 跳过已降级项，避免同一问题记两条。

### 2.2 缺失 `import os`

- 提示词规则 3 增加「使用 os 前必须先写 import os」。
- 新增 `_ensure_import(code, module)`：用 `ast` 检测 `module.attr`
  使用但未 import 时，在模块 docstring / `__future__` import 之后
  插入 `import module`；语法错误代码原样返回，操作幂等。
- 新增 `_ensure_tool_imports(spec)`，生成结果进入后处理前统一补齐。

### 2.3 JSON 多候选与额外重试

- 新增 `_json_candidates(output)`：依次收集全部 ```json / ``` 代码块、
  全文、首个 `{` 到末个 `}` 的片段，去重后逐个解析。
- 新增 `_parse_spec_output(output)`，返回首个合法 JSON 对象及错误类型。
- 生成循环上限由 2 次提升为 3 次（一次额外重试）；解析失败时追加
  「只输出一个修正后的 ```json 代码块」提示。
- `metrics.attempts` 继续逐次记录，`calls` 如实反映全部模型调用。

### 2.4 百分比阈值回灌

- 提示词新增规则 10：文档中的百分比标准（费率、比例、折扣等）
  必须写入 `models.thresholds`，不能只写在工具代码里。
- 新增 `_backfill_percent_thresholds(...)`：在阈值数值推断完成后扫描
  文档中的 `x%`，若 `models.thresholds` 中没有「数值 + 原文片段」
  对应的 provided 阈值，则按所在句逐字生成 `source_quote`，回灌一条
  `status="provided"` 的阈值，并生成唯一 `PCT_*` env 键写入 `spec.env`。
- 已有阈值（含 derived）数值与原文片段命中时不重复回灌；文档没有
  `models` 时记一条聚合 gap。

### 2.5 G2 回灌一次

- G2 失败时追加溯源修复提示，回灌一次；提示明确「无法逐字引用时
  标为 missing，不要编造引用」。
- 回灌后仍失败则记 gap，保留模型原始 `source_quote`，不修改、不伪造。
- G4/规则模型回灌与 G2 回灌各自最多一次，共用 3 次调用上限。

## 3. 回归数据

### 3.1 自动化测试

- `tests/test_pack_draft.py` 新增 9 例：布尔常量降级、百分比回灌、
  `import os` 补齐、多代码块解析、JSON 额外重试（两次/三次）、
  生成后补 `import os`、G2 回灌一次、G2 两次仍失败记 gap。
- 定向：`tests/test_pack_draft.py tests/test_pack_migration.py`
  → **82 passed**。
- 全量回归见 README 版本记录与 HANDOFF。

### 3.2 flash 基线（10 例 = 5 用例 × 2 轮）

命令：

```powershell
python tools/eval_pack_drafts.py --model deepseek-flash --repeat 2 `
  --out data/eval/v057-flash
```

结果：**8/10 通过，阈值命中 100%**，400.0s，20 次调用，130,797 tokens。

| 用例 | 门禁 | 阈值 | gaps | 结果 |
|---|---|---|---|---|
| contract#1/#2 | 5/5、5/5 | 7/7、7/7 | 0、0 | 通过 |
| expense-deadline#1/#2 | 5/5、5/5 | 3/3、3/3 | 1、0 | 通过 |
| procurement#1 | 3/5 | 4/4 | 0 | 未通过：G3/G4 代码语法错误 |
| procurement#2 | 5/5 | 4/4 | 0 | 通过 |
| reception#1/#2 | 5/5、5/5 | 5/5、5/5 | 0、0 | 通过 |
| travel#1 | 5/5 | 2/2 | 0 | 未通过：gaps 低于期望 1 |
| travel#2 | 5/5 | 2/2 | 1 | 通过 |

### 3.3 pro 基线（10 例 = 5 用例 × 2 轮）

命令：

```powershell
python tools/eval_pack_drafts.py --model deepseek-v4-pro --timeout 900 `
  --repeat 2 --out data/eval/v057-pro
```

结果：**8/10 通过（去重 4/5 用例），阈值命中 100%**，2040.8s，
20 次调用，257,221 tokens。

| 用例 | 门禁 | 阈值 | gaps | 结果 |
|---|---|---|---|---|
| contract#1/#2 | 5/5、5/5 | 7/7、7/7 | 0、0 | 通过 |
| expense-deadline#1/#2 | 5/5、5/5 | 3/3、3/3 | 0、0 | 通过 |
| procurement#1/#2 | 5/5、5/5 | 4/4、4/4 | 0、0 | 通过 |
| reception#1/#2 | 5/5、5/5 | 5/5、5/5 | 0、0 | 通过 |
| travel#1 | 5/5 | 2/2 | 0 | 未通过：gaps 低于期望 1 |
| travel#2 | 4/5 | 2/2 | 1 | 未通过：G4 引用未定义函数 |

轮次方差：contract 244.4s/245.0s、expense-deadline 174.5s/173.1s、
procurement 209.3s/168.0s、reception 218.5s/259.7s、
travel 197.6s/150.7s。用例级差异集中在 travel。

另跑 contract 单例冒烟：pro **7/7、五门全过**，242.9s、29,867 tokens。

### 3.4 对照 v0.54.0

| 指标 | v0.54.0 | v0.57.0 | 变化 |
|---|---|---|---|
| flash 通过 | 7/10 | 8/10 | +1 |
| flash 阈值命中 | 90% | 100% | +10pp |
| pro 通过 | 3/5（单轮） | 8/10（4/5 去重） | +1 用例 |
| pro 阈值命中 | 97.1% | 100% | +2.9pp |
| 布尔常量 G5 | expense-deadline 两例失败 | 4/4 轮通过 | 已修复 |
| 漏 `import os` | travel#1 G4 失败 | travel#1 两模型 G4 通过 | 已修复 |
| JSON 解析 error | flash 1 例 | 20 轮无 error | 已消除 |
| contract 阈值 | pro 6/7 | 4/4 轮 7/7 | 已修复 |
| G2 伪造引用 | 同日 pro 采购出现 | 20 轮 G2 全过 | 未复现 |

## 4. 遗留问题

1. **travel 用例不稳定**：flash#1、pro#1 都出现 gaps=0（漏报「二线城市
   标准由各单位自定」），pro#2 出现 `calculate_lodging_excess` 未定义。
   属于模型输出波动，五门在后一种情况下正确拦截；本期未改 travel
   专项后处理。
2. **flash procurement#1 代码块损坏**：`check_bid_comparison` 语法错误，
   G3/G4 正确拒绝；同一配置第 2 轮通过，未定位到稳定的触发条件。
3. **G2 回灌只做了离线用例验证**：本期 20 轮基线未复现伪造引用，
   真实模型下的回灌后修复/记 gap 路径尚无线上样本。
4. **百分比回灌按文档全量扫描**：非标准语境中的百分比也可能被回灌为
   provided 阈值；本期语料未出现误伤，扩大语料后需复核。
5. **提示词变长**：pro 单例 token 均值约 22.1k → 25.7k（含 repeat 2、
   额外工具），成本上升需在后续版本观察。
