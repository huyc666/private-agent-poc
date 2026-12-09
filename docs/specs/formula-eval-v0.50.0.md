# 共享公式求值器 v0.50.0

状态：已实施。前置：`docs/specs/pack-draft-v0.49.1.md`。

## 1. 目标

用户要求「公式计算应该用工具」，并确认「两层都覆盖」：

1. G5 公式门不再维护手写 AST 求值器；
2. 文档生成的领域包工具在运行时也不靠模型心算，而是调用同一个安全求值器；
3. 模型在对话中可以显式调用 `calculate_formula` 做可复核的算术。

## 2. 验收标准

- AC1 单一实现：新增 `server/formula_eval.py`，G5 与生成包工具共用 `normalize()` / `evaluate()`。
- AC2 安全边界：只接受数值、变量、四则/整除/取模/幂、比较、`and/or/not`、`abs/min/max/round`；拒绝属性访问、下标、列表推导、lambda、`eval/exec`、`__import__` 等节点。
- AC3 G5 兼容：`_eval_formula` 委托 `evaluate(expr, name_default=1.0)`，历史草稿的 Unicode 公式仍能复算；极端幂运算的 `OverflowError` 记 G5 issue，不打断生成。
- AC4 生成包：`write_pack_from_spec` 在包有工具时自动写入 `tools/formula_eval.py`，并拒绝把工具命名为保留名 `formula_eval`；helper 不进入 `pack.yaml` 工具清单。
- AC5 执行环境：沙箱 `_RUNNER` 与本地 `make_local_tool` 都把工具目录加入 `sys.path`，支持 `from formula_eval import evaluate`。
- AC6 对话工具：新增内置 `calculate_formula(expression, variables_json="{}")`，支持变量 JSON；布尔返回 `true/false`，整数浮点去掉 `.0`，失败返回「计算失败：…」。
- AC7 真实验收：在重建后的 `poc-sandbox` 容器里运行生成包工具，`amount - limit * headcount` 对 2000/150/10 返回 `500`。

## 3. 设计

### 3.1 求值器

`server/formula_eval.py`：

- `normalize(expr) -> str`：把 `× ÷ − ≤ ≥ ≠`、全角括号/逗号等统一转 ASCII；
- `evaluate(expression, variables=None, name_default=None)`：受限 AST 求值；
- 变量必须是数值或数值字符串；布尔值拒绝；
- `Pow` 限制指数绝对值 ≤ 64、底数绝对值 ≤ 1,000,000；
- `name_default` 仅用于 G5 冒烟，未提供变量统一代入 1.0。

### 3.2 G5 与工具层

- `server/pack_draft.py` 删除原手写 AST 求值器与 `_FORMULA_SYMBOLS`，`_normalize_formula` 与 `_eval_formula` 分别委托 `formula_eval.normalize` / `formula_eval.evaluate`。
- `_GEN_SYSTEM` 新增第 8 条：工具内动态公式统一 `from formula_eval import evaluate`，不要 `eval/exec`，不要重复实现公式解析；包会自动携带 `formula_eval.py`。
- `server/tools_builtin.py` 新增 `calculate_formula`；`server/tools_admin.py` 注册为 LangChain 工具。

### 3.3 落包与加载

- `write_pack_from_spec` 写完工具后，把 `server/formula_eval.py` 复制到 `tools/formula_eval.py`；
- `custom_tools.TOOL_ALLOWED_MODULES` 加入 `formula_eval`；
- `custom_tools.make_local_tool` 临时插入工具目录到 `sys.path`，加载后移除；
- `sandbox/server.py` 的 `_RUNNER` 在加载工具前 `sys.path.insert(0, tools_dir)`。

### 3.4 不改动范围

- `packs/core-utils/tools/calculator.py` 保持不动：该包已有签名，改动会使签名失效；`calculator` 继续作为纯算术工具，新共享求值器用于 G5 与新生成包。
- 不把 `formula_eval` 暴露为可导入的 `server` 模块；生成的工具只拿到同目录的受限副本。

## 4. 测试

- 新增 `tests/test_formula_eval.py`：变量/比较/布尔/函数、`name_default`、未定义变量、危险节点、布尔变量、超大幂、`calculate_formula` 工具输出。
- `tests/test_packs_spec.py`：落包复制 helper、helper 不进入 manifest、本地实际调用返回 `500.0`、保留名拒绝。
- `tests/test_tools_admin.py`：内置工具清单包含 `calculate_formula`。
- 定向 113 passed；全量 **1992 passed / 28 skipped**。

## 5. 实现评审记录

### 5.1 沙箱真实冒烟

- 首次在旧 `poc-sandbox` 镜像中执行生成包工具失败：`ModuleNotFoundError: No module named 'formula_eval'`。原因是镜像内仍是旧 `_RUNNER`，未把 `/packs/<name>/tools` 加入 `sys.path`。
- 执行 `kiri compose -f docker/docker-compose.sandbox.yml build` 并重建容器后，同一工具在沙箱内返回 `500`。
- 容器重建时必须把 `SANDBOX_AUTH_TOKEN` 传入 compose 环境；否则 `/run_tool` 按 fail-closed 返回 503。
- 该修复是运行环境变更，部署时不能只重启 Agent 服务，必须重建/重启沙箱镜像。

### 5.2 设计取舍

- 没有把 `formula_eval` 放进 `core-utils`：避免修改已签名包；改为落包时复制权威实现，保证新包自包含。
- 没有让工具直接 import `server.formula_eval`：沙箱只挂载包目录，且 `server` 在拒绝模块表中；复制 helper 同时保持安全边界。
- `calculate_formula` 是模型显式工具，不替代 G5；G5 仍做声明公式的静态冒烟，工具负责真实变量计算，二者共用同一求值口径。
