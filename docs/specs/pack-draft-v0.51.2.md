# 包草稿 v0.51.2：更新草稿规则模型保真

日期：2026-12-09

分支：`local/domain-packs`

实现提交：`c8fe588`

## 1. 背景

v0.51.1 用 `deepseek-v4-pro` 复测既有包更新时发现：更新草稿虽然通过了 G1–G5，但 `models=[]`、`env={}`，只保留了工具代码。diff 因此显示「删除 5 个 env」和工具修改，规则阈值全部丢失；若直接落包，会把已有包的规则模型静默删掉。

根因有两层：

1. `server/packs.py::write_pack_from_spec()` 只把 `spec["models"]` 当作生成期数据，从未写入包目录；`read_pack_as_spec()` 固定返回 `"models": []`。更新生成器看不到旧包的规则模型，自然无法保留。
2. 生成提示词虽然要求保留工具、技能和环境变量，但没有把 `models` 列为必须保留项，也没有在丢失时做确定性回灌。

本版同时修复 pro 验收暴露的运行时问题：文档生成包只登记 env 键名，`pack.yaml` 中值为空串；生成工具用 `os.environ.get(KEY, fallback)` 读取阈值时拿到空串，`float("")` 直接失败。

## 2. 目标

- 规则模型随包持久化，更新时可读回、可 diff、可审计。
- 更新草稿丢失旧规则模型时自动回灌一次；第二次仍丢失则写入 gap，并由落包层拒绝静默删除。
- 空 env 默认值按「未设置」处理，让工具里的默认值真正生效。
- 不改变 `pack.yaml` 中 env 键的语义：env 仍用于用户覆盖阈值，规则模型存入独立侧车文件。

非目标：

- 不自动把文档数值写入 env；用户仍可在控制台配置覆盖值。
- 不改变 G2 的溯源规则；字段编辑改 `models` 后仍只能 `skipped`，需人工复核。

## 3. 实现

### 3.1 规则模型持久化

- `write_pack_from_spec()` 在包目录写入 `rules.json`：

```json
{"version": 1, "models": [ ... ]}
```

- `rules.json` 只在 `models` 非空时写入，不进入 `pack.yaml` manifest，也不计入工具/技能清单。
- `read_pack_as_spec()` 读取 `<pack>/rules.json`，把 `models` 放入返回 spec；缺失时返回空列表，JSON 损坏、顶层不是列表或条目不是对象时抛 `ValueError`（文案含 `规则模型文件 rules.json ...`）。
- `rules.json` 与包文件一起走临时目录 + 原子替换，更新失败回滚时不会留下半份模型。

### 3.2 落包保护

`write_pack_from_spec(spec, overwrite=True)` 在覆盖旧包前读取旧 `rules.json`：

- 旧包有模型、新 spec 没有任何模型 → 拒绝：
  `更新失败：新 spec 未包含规则模型（旧包 N 个模型 / M 个阈值），拒绝静默删除；请补齐 models 或放弃更新`
- 旧包有阈值、新 spec 阈值数为 0 → 拒绝：
  `更新失败：新 spec 未包含任何规则阈值（旧包 M 个），拒绝静默删除；请补齐 models 或放弃更新`
- 旧 `rules.json` 损坏 → 拒绝覆盖并提示修复或放弃。

允许在文档明确取消某条规则时减少阈值，但必须由新 spec 显式给出保留后的模型；保护只拦截「整包模型/阈值被清空」。

### 3.3 生成期保真

- `_GEN_SYSTEM` 新增第 9 条：更新既有包时 `models` 与 `env` 必须保留，并按新文档调整；只有文档明确取消某项规则时才删除；无法判断时保留旧规则，不要清空 `models`。
- 更新 HumanMessage 明确要求：新文档调整阈值时，在新 `models` 中保留对应阈值并更新 `expr/env/source_quote`，不能只改工具代码。
- `_rule_stats(spec)` 统计模型数与阈值数。每轮生成后比较旧/新计数；`lost_rules` 为真时，首次尝试把 G4 issues 与旧 models JSON（截 6000 字符）一起回灌，要求重出完整 JSON。
- 第二次仍丢失时，不阻断草稿生成，但写入 gap：
  `更新稿未保留既有规则模型（旧包 N 个模型 / M 个阈值），落包会被阻止；请补齐 models 或放弃`
- 该 gap 会进入预览、审批摘要与确认前检查；落包层再执行 §3.2 的硬拒绝，形成双保险。

### 3.4 空 env 默认值

- `server/packs.py::effective_env()` 把 `None` 与空白字符串视为未设置，不再返回给工具加载器。
- 沙箱模式不再把空串放进 `/run_tool` 的 `env`；本地模式也不再向进程环境注入空串。
- 生成工具里 `os.environ.get("LIMIT", "220")` 在包默认值为空时正确得到 `"220"`，而不是 `""`。
- `pack.yaml` 的 env 键仍然保留，控制台仍可看到并覆盖；只是空值不参与运行时注入。

## 4. 测试

新增/调整用例：

- `tests/test_packs_spec.py::test_write_pack_persists_rule_models`：`rules.json` 往返、`read_pack_as_spec()` 读回、不进入 manifest 工具列表。
- `tests/test_packs_spec.py::test_overwrite_rejects_rule_model_loss`：空 models、空阈值、损坏 `rules.json` 三种覆盖均拒绝。
- `tests/test_pack_draft.py::test_update_draft_retries_when_models_lost`：第一次空模型、第二次补齐，LLM 调用 2 次，无 lost gap。
- `tests/test_pack_draft.py::test_update_draft_marks_lost_models_and_blocks_confirm`：两次都丢失 → 写 gap，确认落包返回拒绝文案，草稿仍为 pending。
- `tests/test_packs.py::test_effective_env_omits_empty_defaults`：空默认值不注入；外部显式值仍优先。

回归结果：全量 `2007 passed / 28 skipped`（v0.51.1 为 2002 / 28）。

## 5. pro 端到端验收

模型：`deepseek-v4-pro`。服务：`http://127.0.0.1:7100`，81 工具、11 包全部 `ok/enabled`、`custom_tools_exec=sandbox`。

### 5.1 新建基线包

- 文档：`uploads/shared/pack-draft-v051-quality.md`（180 元/人、陪同 2 倍、纪念品 400 元、预算 5000/10000 元）。
- 草稿 `pkd-cf41765b45f10185`，包名 `reception-v052-pro`，3 个模型 / 5 个阈值 / 5 个 env 键，G1–G5 全部 pass，0 gaps。
- `finance_auditor` 第三人代批落包；`rules.json` 读到 3 个模型 / 5 个阈值。

### 5.2 更新草稿

- 文档：`uploads/shared/pack-update-v051-pro.md`（220 元/人、陪同 2 倍、纪念品 450 元、预算 6000/12000 元）。
- 草稿 `pkd-e29265ed736f6c3a`，目标 `reception-v052-pro`；模型 3 个 / 阈值 5 个 / env 5 键，G1–G5 全部 pass，0 gaps。
- diff 正确显示阈值 `180→220`、`400→450`、`5000→6000`、`10000→12000`，无删除风险；摘要列出 4 个阈值调整。
- 第三人代批成功后，`rules.json` 仍为 3 个模型 / 5 个阈值，表达式为 `220 / 2 / 450 / 6000 / 12000`，env 键对应 5 个 `RECEPTION_*`。

### 5.3 空 env 修复验证

初次落包后，`purchaser` 调用生成工具返回：

```
沙箱执行失败: could not convert string to float: ''
```

修复 `effective_env()` 后重启服务，同一组输入返回正确结果：

- 工作餐 3000 元 / 10 人 → 人均 300，超标 800 元。
- 来访 6 人 / 陪同 4 人 → 比例 0.67，合规。
- 纪念品 500 元 → 超 450 元标准 50 元，需单独审批。
- 预算 13000 元 → 超过 12000 元，需分管领导审批。

验收后已删除测试包 `packs/reception-v052-pro`，所有测试草稿均为 confirmed/discarded；服务恢复 `deepseek-flash`，带 Bearer 健康检查为 `mode=live`、`deepseek-flash`、81 工具、11 包全部 `ok/enabled`。

## 6. 已知限制

- 字段编辑器仍不支持新增/删除模型、阈值、公式、工具、技能；结构性变更走高级 JSON。
- 手工改 `models` 后 G2 只能 `skipped`，因为草稿不保存原文档全文；需要严格复检时应重新生成或补充源文档。
- v0.51.2 之前落下的旧包没有 `rules.json`；首次更新时旧模型数按 0 处理，不会被误判为删除，但也无法逐项对比旧阈值。
- 只有落包时带 `models` 或来自 v0.50.0 之后版本的包才会自动携带 `tools/formula_eval.py`；更早的旧包需重新落包或手工补 helper。
- 公开基线 `master` 尚未同步 v0.37–v0.51 的非敏感平台能力。

## 7. 验收结论

v0.51.2 解决了「更新草稿丢失规则模型」和「空 env 导致生成工具崩溃」两个真实问题。规则模型现在有持久化、生成回灌、gap 提示和落包硬拒绝四层保护；pro 模型完成新建、更新、第三人代批和对话计算全链路验收。
