# Spec — pack_draft / packs 模块治理（v0.72）

> 状态：**已验收**（2026-12-15）。来源：`docs/PLAN.md` 10.4。
> 前置：v0.69 auth 拆包（facade 范式）已完成。

## 1. 背景与问题

`server/pack_draft.py`（约 111KB / 2356 行 / 85 个顶层函数）与
`server/packs.py`（约 67KB / 1236 行 / 38 个顶层函数）是仓库中最后两个
超大单文件模块，职责高度混合：

- `pack_draft.py` 同时承担草稿仓读写、缺口分类与人工确认、spec 差异与
  审批摘要、源文档与模型输出解析、spec 后处理、五道门、生成编排、
  预览/确认/放弃、字段编辑与控制台通道。
- `packs.py` 同时承担包扫描与清单解析、禁用名单持久化、启用判定、
  工具/提示词/技能装载、包脚手架（创建/签名/删除）与文档转包落盘。

单文件导致阅读、评审与定点修改成本高，也容易出现跨职责的隐式耦合
（例如扫描缓存与启用名单共用模块全局）。v0.68/v0.69 已用「子模块包 +
薄 facade」治理 `orchestration`/`schedulers`/`agent`/`auth`，本项沿用
同一范式收尾。

## 2. 目标与非目标

### 2.1 目标

- `server/packs.py` 拆为 `server/packs/` 包：
  `store.py`（目录/清单解析与扫描缓存）、`registry.py`（禁用名单与启用
  判定）、`loader.py`（env 注入与工具/提示词/技能注册）、
  `scaffold.py`（创建/签名/删除）、`spec_io.py`（spec 读写与原子落盘）。
- `server/pack_draft.py` 拆为 `server/pack_draft/` 包：
  `text.py`、`store.py`、`gaps.py`、`diff.py`、`parsing.py`、
  `postprocess.py`、`gates.py`、`generation.py`、`review.py`、
  `editing.py`、`console.py`。
- 两个 `__init__.py` 作为薄 facade：保持旧导入路径、全部既有导出名、
  真实函数对象（`__doc__` 可被 `tools_admin` 直接使用）与 monkeypatch
  接缝；`packs.os`/`packs.config`/`packs.packsign`/`pack_draft.custom_tools`
  等子模块对象仍可被测试替换。
- 新增包边界测试：结构、导入方向、无环、facade 转发、共享可变对象同一性。

### 2.2 非目标

- 不夹带行为变更：函数签名、返回值、日志文本、错误信息、门禁判定、
  草稿文件格式、包目录布局、`CORE_VERSION`、spec 上限常量
  （`SPEC_MAX_TOOLS=3` / `SPEC_MAX_SKILLS=2` / `SPEC_MAX_ENV_KEYS=40`）
  全部保持原值。
- 不改 HTTP API、控制台协议、配置项或 DB schema。
- 不重构 `_GEN_SYSTEM` 提示词内容，不调整五道门的判定逻辑。
- 不做 SHA-1 指纹替换（PLAN 10.5 独立立项）。

## 3. 关键决策

- **D1 按职责切分，层级单向**：`packs` 为
  `store(0) < registry(1) / scaffold(1) / spec_io(1) < loader(2)`；
  `pack_draft` 为 `text(0) < store(1) / gaps / parsing / postprocess /
  gates < diff(3) < generation / review < editing / console`。子模块只允许
  导入同级或更低层，禁止导入 facade。
- **D2 唯一真实环用函数级延迟导入打破**：`gaps._ensure_gap_items()` 需要
  回写草稿（`store._save_draft`），而 `store._load_draft()`/`list_drafts()`
  需要补全缺口（`gaps._ensure_gap_items`）。保留 `gaps → store` 模块级
  导入，在 `store` 的两个函数体内延迟 `from . import gaps`，环只在运行期
  按调用方向解开；边界测试把「唯一允许的延迟导入」固化为断言。
- **D3 跨模块引用一律使用下划线别名**：生成结果统一为
  `from . import gaps as _gaps` 并改写为 `_gaps._xxx`。原因：原文件存在
  大量同名局部变量（`diff_pack_specs` 内 `text`、`build_approval_summary`
  参数 `gaps`、`draft_pack_from_doc` 内 `text`/`gaps`/`gates`），直接
  改写裸名会被局部绑定遮蔽，产生 `AttributeError`。
- **D4 模块级可变状态集中且保持同一对象**：`_scan_cache` 只留在
  `packs/store.py`（`invalidate_scan_cache`/`scan_packs` 的 `global` 必须
  同模块）；`_disabled` 在 `packs/registry.py`、`_injected_env` 在
  `packs/loader.py`。其他子模块通过模块对象访问，facade 导出同一引用，
  不复制——`packs._disabled.clear()` 等测试直读仍然生效。
- **D5 facade 沿用 auth 范式**：`_OWNERS` 映射符号到 owner 子模块，
  `_FacadeModule.__getattribute__` 按 owner 取属性（保证
  `monkeypatch.setattr(packs, "scan_packs", x)` 落到真实调用模块），
  `__setattr__` 在 owner 未登记时遍历子模块兜底。
- **D6 函数内延迟导入上跳一级**：原 `from . import sandbox_build` /
  `auth` / `audit, usage` / `tools_builtin` 属于包外模块，拆包后统一改为
  `from .. import ...`；`from . import gaps` 这类包内延迟导入保持一级。
- **D7 共享公式求值器路径**：`write_pack_from_spec` 复制
  `formula_eval.py` 到新包 `tools/` 的源路径，由
  `Path(__file__).with_name(...)` 改为
  `Path(__file__).resolve().parents[1] / "formula_eval.py"`（子模块深了一层）。

## 4. 验收标准

| 编号 | 验收点 | 用例 |
|---|---|---|
| AC1 | 两个包目录齐备，旧 `server/packs.py`、`server/pack_draft.py` 已移除 | `test_ac1_package_layout_and_legacy_file_removed` |
| AC2 | 子模块只导入同级/更低层，无环 | `test_ac2_submodule_imports_downward_acyclic`、`test_ac2_only_expected_deferred_sibling_import` |
| AC3 | facade 导出与 owner 一致，工具描述函数保留 `__doc__` | `test_ac3_facade_exports_real_functions_and_owners` |
| AC4 | facade 上的 monkeypatch 落到 owner 子模块 | `test_ac4_monkeypatch_on_facade_reaches_owner` |
| AC5 | `_disabled`/`_injected_env`/`os`/`config`/`packs` 为同一对象 | `test_ac5_shared_mutable_state_keeps_identity` |
| AC6 | 扫描缓存仍由 `store` 单点持有并失效 | `test_ac6_scan_cache_stays_inside_store` |
| AC7 | `scan_packs` 以模块内名字查找 `_parse_pack`（异常隔离可测） | `test_ac7_scan_pack_uses_module_local_parse` |
| AC8 | spec 上限常量、`CORE_VERSION`、生成器提示词关键约束不变 | `test_ac8_generation_prompt_and_spec_limits_unchanged` |

既有回归：`tests/test_packs.py`、`tests/test_pack_draft.py`、
`tests/test_packs_spec.py`、`tests/test_pack_lifecycle.py`、
`tests/test_pack_migration.py` 全绿，覆盖草稿全生命周期、包扫描/启用/
签名/删除、文档转包落盘与旧包迁移。

## 5. 实现要点

### 5.1 packs 包

| 文件 | 行数 | 内容 |
|---|---|---|
| `store.py` | 305 | `NAME_PATTERN`/`KB_NAME_PATTERN`/`CORE_VERSION`、`_version_tuple`、`_check_core_version`、`_packs_dir`、`_new_pack_info`、`_parse_pack`、`_resolve_in_pack`、`_scan_cache`、`invalidate_scan_cache`、`scan_packs`、`_mark_shared_kb_tool_conflicts` |
| `registry.py` | 120 | `_DISABLED_SCHEMA`、`_disabled`、`_disabled_db_connect`、`load_disabled_packs`、`_persist_disabled`、`_env_enabled`、`is_enabled`、`enabled_packs`、`list_packs`、`_toggle_pack`、`disable_pack`、`enable_pack` |
| `loader.py` | 182 | `_injected_env`、`effective_env`、`load_pack_tools`、`prompt_fragments`、`register_pack_skills`、`_file_sig`、`_rel_key`、`packs_signature` |
| `scaffold.py` | 110 | `create_pack`、`sign_pack`、`delete_pack` |
| `spec_io.py` | 300 | `SPEC_MAX_*`、`read_pack_as_spec`、`_load_pack_models`、`_is_legacy_pack_dir`、`is_legacy_pack`、`_threshold_count`、`_threshold_number`、`_infer_threshold_value`、`_backfill_threshold_values`、`write_pack_from_spec` |
| `__init__.py` | 110 | facade（`_OWNERS` + `_MODULES` + `_FacadeModule`） |

### 5.2 pack_draft 包

| 文件 | 行数 | 内容 |
|---|---|---|
| `text.py` | 30 | `_norm_ws`、`_normalize_formula`、`_normalize_spec_math`、`_clip` |
| `store.py` | 95 | `DRAFT_ID_PATTERN`、`_drafts_dir`、`_draft_path`、`_load_draft`、`_save_draft`、`_drop_source_snapshot`、`_pending_count`、`cleanup_expired_drafts`、`list_drafts` |
| `gaps.py` | 142 | 缺口分类/生成、`_ensure_gap_items`、`confirmation_state`、`_store_gap_ack`、`_rule_stats`、`_gate_line` |
| `diff.py` | 398 | `diff_pack_specs`、`_describe_spec_changes`、`build_approval_summary`、`_base_spec_for`、`_refresh_draft_change` |
| `parsing.py` | 150 | `_resolve_doc`、`_draft_doc_norm`、`_parse_spec_output`、`_usage_from_response`、`_invoke_llm` |
| `postprocess.py` | 272 | 公式/布尔规整、阈值回填、导入修复、`_postprocess_spec` |
| `gates.py` | 109 | `gate_structure`/`gate_traceability`/`gate_code`/`gate_sandbox`/`gate_formula`/`run_gates` |
| `generation.py` | 184 | `_GEN_SYSTEM`、`draft_pack_from_doc` |
| `review.py` | 162 | `preview_text`、`preview_pack_draft`、`confirm_pack_draft`、`discard_pack_draft` |
| `editing.py` | 351 | `edit_pack_draft`、`edit_pack_draft_fields`、结构增删改与重新过门 |
| `console.py` | 105 | `confirm_pack_draft_console`、`draft_detail`、`list_drafts_for`、`list_pack_drafts` |
| `__init__.py` | 187 | facade（同上） |

### 5.3 拆分方式

按 AST 顶层语句整体搬迁（不重写函数体），跨模块引用改写为
`_<module>.<name>`；import 裁剪到实际使用；每子模块各自
`logging.getLogger(__name__)`。原文件先以 `git show HEAD:` 导出副本再
生成，保证可复跑与可对照。

## 6. 验证记录

- 定向回归（包/草稿/落盘/生命周期/迁移）：
  `tests/test_packs.py tests/test_pack_draft.py tests/test_packs_spec.py
  tests/test_pack_lifecycle.py tests/test_pack_migration.py`
  → **185 passed, 2 skipped**（10.69s）。
- 关联回归（模块边界/连接器/agent/deny-path/编排/引用/审批/管理工具/包市场）：
  `tests/test_module_boundaries_v068.py tests/test_connectors.py
  tests/test_agent_units.py tests/test_deny_paths.py
  tests/test_orchestration_boundaries.py tests/test_kb_citation.py
  tests/test_packs_approvals.py tests/test_tools_admin.py
  tests/test_pack_market.py` → **187 passed, 2 skipped**（435.25s）。
- 新增边界测试：`tests/test_pack_modules_v072.py` → **12 passed**（1.86s）。
- 全量回归：见 README 版本记录与 `docs/HANDOFF.md`。

### 6.1 过程中暴露并修复的问题

1. **局部变量遮蔽**：首轮生成按裸名改写，`diff_pack_specs` 的局部
   `text`、`build_approval_summary` 的参数 `gaps`、`draft_pack_from_doc`
   的局部 `text`/`gaps`/`gates` 覆盖了子模块名，导致
   `AttributeError: 'list' object has no attribute '_gap_items_from_texts'`。
   改为作用域栈（模块/函数/类各自收集绑定，含参数、赋值、for、with、
   except、import、推导式）判定遮蔽 + 一律下划线别名后消除。
2. **`logger` 未随符号搬迁**：生成器跳过顶层 `logger` 赋值，但子模块
   内仍有 `logger.warning(...)`，运行期
   `AttributeError: module 'server.packs.store' has no attribute 'logger'`。
   改为按「实际使用 logger」自动补 `import logging` 与
   `logger = logging.getLogger(__name__)`。
3. **延迟导入层级**：原 `from . import sandbox_build/auth/audit, usage/
   tools_builtin` 拆包后指向包内不存在的名字
   （`ImportError: cannot import name 'sandbox_build' from 'server.packs'`）。
   统一改为 `from .. import ...`，包内 `gaps` 延迟导入保持一级。
4. **共享公式求值器路径**：`Path(__file__).with_name("formula_eval.py")`
   拆包后指向 `server/packs/formula_eval.py`，落包报
   「共享公式求值器源文件缺失」。改为 `parents[1]`。
5. **`store.list_drafts` 缺延迟导入**：只给 `_load_draft` 加了
   `from . import gaps`，`list_drafts` 仍引用 `_gaps` →
   `NameError: name '_gaps' is not defined`。两处一致补齐。

## 7. 已知边界

- `ast.unparse` 重排了代码格式（引号风格、括号换行、注释缩进），
  行数由 2356/1236 变为 2185/1127；逻辑语句与字符串常量未改动，
  日志与用户可见文本保持一致。
- facade 每次属性读取都按 owner `importlib.import_module`（模块已缓存，
  开销为 dict 查找），与 auth/v0.68 包同一实现，未引入额外行为。
- `_GEN_SYSTEM` 仍以 f-string 在导入期读取 `packs.SPEC_MAX_*`；
  运行时改常量不会重建提示词（与原实现一致）。
