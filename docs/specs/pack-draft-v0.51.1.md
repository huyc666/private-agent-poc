# 包草稿 v0.51.1：pro 质量复测修复

日期：2026-12-08

分支：`local/domain-packs`

实现提交：`29049bf`

## 1. 背景

v0.51.0 完成字段级草稿编辑与审批摘要后，用 `deepseek-v4-pro` 做最终端到端质量复测。复测覆盖新建草稿、字段编辑、第三人代批、落包后对话计算和既有包更新 diff。复测发现两个问题：

1. G4 以源码直传方式试跑生成工具时，工具顶部的 `from formula_eval import evaluate` 失败；生成包落盘后 helper 会被复制到 `tools/`，但 G4 试跑只把临时工具目录加入 `sys.path`。
2. 删除没有阈值标签的 env 键时，审批摘要重复输出 `「KEY」（KEY，…）`，空值显示为空白。

## 2. 修复

### 2.1 沙箱共享 helper

- `sandbox/server.py` 的 `_RUNNER` 在 `sys.path.insert(0, tools_dir)` 后读取 `SANDBOX_HELPER_DIR`（默认 `/app`）；目录存在且未在路径中时 `sys.path.append`。
- `docker/docker-compose.sandbox.yml` 设置 `SANDBOX_HELPER_DIR=/app`，并只读挂载 `../server/formula_eval.py:/app/formula_eval.py:ro`。
- 工具临时目录仍排在 helper 前面，生成包自带的 `tools/formula_eval.py` 优先；G4 源码直传时回落到容器内 helper。
- 新增 `tests/test_sandbox_server.py::test_run_tool_imports_shared_helper`，用临时 helper 模块验证源码直传可导入。

### 2.2 审批摘要

- `server/pack_draft.py::_describe_spec_changes` 对 env 新增/删除做标签去重：标签等于键名时只写一次。
- 空值统一显示为 `空`，不再留下 `原值 ` 这类空白。
- 修改项也复用同一显示规则。
- 新增 `tests/test_pack_draft.py::test_approval_summary_env_deletion_without_threshold_label`。

## 3. 回归

- 定向：`tests/test_pack_draft.py tests/test_sandbox_server.py tests/test_packs_spec.py tests/test_formula_eval.py` → 96 passed。
- 全量：**2002 passed / 28 skipped**，耗时 673.55s（v0.51.0 为 2000 / 28）。
- 服务恢复 `deepseek-flash` 后：`mode=live`、`custom_tools_exec=sandbox`、81 个工具、11 个包全部 `ok/enabled`、`calculate_formula` 在工具清单中。

## 4. pro 端到端验收

文档：`uploads/shared/pack-draft-v051-quality.md`（327 字符，工作餐 180 元/人、陪同 ≤ 来访 2 倍、纪念品 400 元/份、预算审批 5000/10000 元）。

### 4.1 新建草稿

- `ui-check-admin` 生成 `pkd-f25d4418e85e39d3`，包名 `reception-v051-pro`，3 工具 / 1 技能 / 5 个 provided 阈值 / 0 gaps。
- 首轮 G1/G2/G3/G5 pass，G4 fail。修复沙箱 helper 路径后，用一次字段保存重跑，G1–G5 全部 pass。

### 4.2 字段编辑与第三人代批

- 一次修改 `env/RECEPTION_MEAL_COST_PER_PERSON=200`、阈值 `expr=200`、提示词 180→200，返回「已保存：3 项字段修改」，G1/G3/G4/G5 pass、G2 skipped。
- `approval_summary` 显示当前值 200，并提示「以下门禁被跳过，需要人工复核：G2」。
- `finance_auditor` 通过控制台代批落包，生成 `packs/reception-v051-pro`（3 工具 / 1 技能 / 5 个 env 键），`pack.yaml` 中 `RECEPTION_MEAL_COST_PER_PERSON: '200'`，`tools/formula_eval.py` 已复制。

### 4.3 落包后对话计算

`purchaser` 实测：

- 3000 元 / 10 人 → 人均 200，超标 1000 元。
- 来访 6 / 陪同 4 → 比例 0.67，合规。
- 纪念品 500 元 → 超 400 标准 100 元，需单独审批。
- 预算 12000 元 → 分管领导审批。

### 4.4 更新草稿

文档：`uploads/shared/pack-update-v051-pro.md`（220 元/人、陪同 2 倍、纪念品 450 元、审批 6000/12000 元）。

- 生成 `pkd-ba2d42542a8a918d`，目标 `reception-v051-pro`，G1–G5 全部 pass。
- diff 正确展示提示词变化、5 个 env 删除项、两个工具实现修改。
- 审批摘要正确提示「本变更包含删除规则参数或能力」，修复后删除文案为 `移除规则参数「KEY」（原值 空）`。
- 模型这次输出的 `models=[]`、`env={}`，只保留了工具代码；摘要因此明确提示删除规则参数。该草稿未落包，验收后已放弃。

## 5. 已知问题

- pro 模型生成既有包更新时可能不保留规则模型与 env，只改工具代码；摘要会提示删除风险，但字段编辑不能新增模型/阈值，需走高级 JSON 或重新生成。
- 字段编辑不支持增删模型、阈值、公式、工具、技能；结构性变更仍走高级 JSON。
- 手工改 `models` 后 G2 只能 `skipped`，因为草稿不保存原文档全文。
- 已生成草稿的 `approval_summary` 是落盘快照；代码升级后旧草稿要重新保存/编辑才会重建。
- 沙箱部署必须提供 `SANDBOX_HELPER_DIR` 并把 `server/formula_eval.py` 挂载进去，否则 G4 源码直传生成工具仍会失败；`docker/docker-compose.sandbox.yml` 已内置。
- 只有 v0.50.0 之后新落/更新的包才带 `tools/formula_eval.py`；旧生成包不会自动获得 helper。
