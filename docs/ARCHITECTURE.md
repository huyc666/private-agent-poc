# PAP 架构基线

- 对应：PLAN P24.1 / 全局 96
- 基线：v0.105 行为，24.1 只补契约与文档，不改变业务协议
- 形态：FastAPI 模块化单体；浏览器与 API 同源；SQLite/PostgreSQL 双状态后端
- 全应用快照：89 个 path、96 个 HTTP operation（19 个路由模块 88 个，`server/main.py` 8 个）

## 1. 运行时拓扑

```text
web/chat、web/console
        │ 同源 HTTP / SSE / HttpOnly Cookie
        ▼
FastAPI app（server/main.py）
        │ server/routes/__init__.py 集中注册
        ▼
19 个资源路由 ──► server/webdeps.py 请求模型与身份依赖
        │
        ├─► server/agent/ ──► 模型网关、工具、会话检查点、模型准入
        ├─► server/orchestration/ ──► 多智能体编排与执行
        ├─► server/schedulers/ ──► 定时任务与后台工作
        ├─► server/packs/、server/pack_draft/ ──► 领域包与草稿
        ├─► server/db/（连接/事务原语）与 server/repositories/（领域 SQL）──► SQLite / PostgreSQL
        └─► KB / 文件 / 连接器 / 沙箱 / 精排 / 审计等适配模块
```

`server/main.py` 负责应用创建、中间件、少量页面与健康入口；lifespan 的启动/关闭/回滚编排在
`server/bootstrap/`（24.5 起，`main.py` 仅显式重导出 `lifespan` 与既有测试锚点）；路由不得反向导入它们。
数据访问自 24.6 起：`server/db/` 包（`errors`/`sql`/`schema`/`connection`/`transaction` + `__init__` 显式门面，
包内可补丁名经 `_pkg` 属性访问）负责连接/池、schema 注册表、方言翻译与 `transaction()`/`read()` 原语；
领域 SQL 在 `server/repositories/`（首参 `conn`，不做事务控制、不 commit/rollback/close），
业务模块拥有连接与事务生命周期；其余带 DDL 的模块暂未迁移，`translate_sql` 语义不变。
生产部署可由反向代理终止 TLS，但代理、高可用、共享存储和真实模型拓扑属于部署验收，不因本文档而视为已完成。

## 2. 公开路由清单

| 路由模块 | 责任 | 主要下游依赖 |
|---|---|---|
| `server/routes/auth.py` | 登录、注销、Cookie 与短期令牌 | `server/auth.py`、审计 |
| `server/routes/admin_users.py` | 用户、角色、部门与凭据管理 | `server/auth.py`、审计 |
| `server/routes/usage.py` | 用量、费用与统计查询 | `server/usage.py` |
| `server/routes/files.py` | 上传、产出、下载与删除 | 文件资产、ACL |
| `server/routes/sessions.py` | 会话列表、历史、归属与删除 | `server/sessions.py`、检查点 |
| `server/routes/kb.py` | 使用侧知识库、原文与消毒 | KB 检索、文件资产、ACL |
| `server/routes/kb_admin.py` | 知识库管理、索引、检索诊断与 ACL（薄路由：守卫/校验/状态码） | `server/kb_admin/`（用例层与存储/检索）、领域包 |
| `server/routes/approvals.py` | 审批列表、决议与人工重试 | `server/approval.py`、审批 worker |
| `server/routes/chat.py` | 聊天 SSE、会话归属与背压 | `server/agent/`、会话、准入 |
| `server/routes/memories.py` | 记忆查询、维护与合并 | 记忆存储 |
| `server/routes/orchestration_drafts.py` | 编排草稿与发布流程 | `server/orchestration/` |
| `server/routes/pack_drafts.py` | 领域包草稿、校验与发布 | `server/pack_draft/` |
| `server/routes/packs.py` | 领域包列表、启停与配置 | `server/packs/` |
| `server/routes/workflow_tasks.py` | 工作流任务查询与控制 | 编排执行、任务存储 |
| `server/routes/pack_market.py` | 包市场索引与安装流程 | 包市场、签名与审批 |
| `server/routes/connectors.py` | 企业连接器配置与测试 | 连接器注册与执行 |
| `server/routes/logs.py` | 日志与诊断查询 | 错误日志、审计 |
| `server/routes/schedules.py` | 定时任务定义与执行控制 | `server/schedulers/` |
| `server/routes/capacity_metrics.py` | 容量快照、阶段账本与 Prometheus 指标 | `server/capacity_metrics.py` |

详细字段与状态以 `docs/api/openapi.json` 为机器基线。24.1 详细建模 12 个核心操作，其余操作仍受路径、方法、状态、媒体类型和现有 schema 的兼容检查，不伪造完整领域模型。

## 3. 领域模块与依赖方向

| 模块 | 责任边界 |
|---|---|
| `server/contracts/` | 纯 Pydantic HTTP/SSE 契约；不得导入其他 `server` 运行模块 |
| `server/agent/` | 主对话图、流式事件、模型调用、压缩与运行时装配 |
| `server/orchestration/` | 多智能体编排、执行与恢复 |
| `server/schedulers/` | 调度、后台执行与告警 |
| `server/packs/` | 领域包解析、信任、加载与运行 |
| `server/pack_draft/` | 草稿生成、校验和发布边界 |
| `server/bootstrap/` | lifespan 分阶段启动（日志/集群/存储/配置告警/连接器/沙箱/Agent/后台 workers/采样）、失败回滚与正常关闭；不导入 `server.routes` 或 `server.main` |
| `server/kb_admin/` | 知识库管理包（`common`/`store`/`retrieval`/`acl`/`importer`/`scope`/`audit_trail`/`maintenance`）；包 `__init__` 显式重导出既有公开名与私有锚点，维护动作经包命名空间属性调用可补丁协作者 |
| `server/custom_tools.py` + `server/tool_import_guard.py`/`tool_scope_guard.py`/`tool_sandbox.py` | 自定义工具注册与专属域编排；import 白名单静态校验、包级 RBAC/知识库授权守卫、沙箱探测与执行模式分别拆到三个 `tool_*` 模块，`custom_tools` 静态重导出，沙箱协作者经 `custom_tools` 属性访问以保持 monkeypatch 锚点 |

允许的主要方向是“HTTP 路由 → 领域服务 → 存储/外部适配器”。契约包处于叶子位置，只依赖 Python 类型和 Pydantic。
24.5（v0.108）只做职责拆分与启动编排显式化：端点、schema、错误文案、审计口径与执行模式判定均不变。
既有 AST 门禁继续负责领域包无环与包结构；`tests/test_architecture_baseline_v24_1.py` 增加路由不反向导入主应用、契约包不依赖运行模块的检查。

## 公开接口与兼容层（24.7）

24.7（v0.110）把六个历史拆分包（`server/agent`、`server/auth`、`server/packs`、`server/schedulers`、`server/orchestration`、`server/pack_draft`）各自复制的手写 `_FacadeModule` 收敛到唯一共享实现 `server/_facade.py`：`CompatFacadeModule`（读取活读 owner、声明名写入转发并 `DeprecationWarning`）与 `install_facade(module_name, exports)`。各包 `__init__.py` 只声明 `EXPORTS`（owner 子模块 → 名字元组）并调用 `install_facade(__name__, EXPORTS)`；`install_facade` 校验 owner 子模块可导入、声明名存在、无重复声明，写出 `_OWNERS`（扁平 名字→owner）、`_EXPORTS` 与 `__all__`（公开声明名排序），并把模块类设为 `CompatFacadeModule`。

- 读取：`getattr(pkg, name)` 对声明名每次经 `importlib.import_module(f"{pkg}.{owner}")` 取 owner 当前属性，owner 上 `monkeypatch.setattr(owner, name, ...)` 立即对 facade 可见；读取不产生告警。
- 写入：对声明名 `setattr(pkg, name, v)` 先 `setattr(owner, name, v)` 再发 `DeprecationWarning`（固定文案 `[24.7 弃用] …将在 v0.111 移除…`，`stacklevel=2`），随后写入 facade 自身命名空间；未声明名只写 facade 自身，不再扫描或传播到任何子模块；不再有 `_MODULES`。
- 弃用期限：写转发在 v0.111 移除。生产代码与测试一律直接补丁 owner 子模块（测试别名约定 `from server.<pkg> import <owner> as <pkg>_<owner>`），只有 `tests/test_public_interfaces_v24_7.py` 允许写 facade 验证兼容层本身。
- 非契约静态入口：`__init__.py` 仍保留、但不属于导出契约的静态绑定——`server.auth` 的 `logging`/`audit`/`config`/`db`/`logger` 与 reload 时刷新的 identity 代理网段，`server.packs` 的 `logging`/`os`/`config`/`custom_tools`/`db`/`packsign`/`skills`/`logger`，`server.pack_draft` 的 `logging`/`approval`/`audit`/`auth`/`config`/`custom_tools`/`formula_eval`/`packs`/`usage`/`logger`，`server.orchestration` 从 `.constants` 复制的标准库/第三方/应用模块别名（不含 `STATE`，`STATE` 经 facade 委派到 `server.orchestration.constants`）；`server.agent` 无额外静态入口。这些静态名不在 `_OWNERS` 中，不参与写转发告警，也不进 `__all__`。
- 规范调用/补丁路径：业务代码继续 `from server.<pkg> import <name>` 或 `server.<pkg>.<name>` 读取公开名；测试与协作方补丁直接 `monkeypatch.setattr(owner_module, name, ...)`，不要写 facade。
- 回归门禁：`tests/test_public_interfaces_v24_7.py` 冻结 445 名映射（含 `agent.STATE`→`state`、`orchestration.STATE`→`constants`），校验读活读、写转发告警、未声明名不传播、共享实现单点、reload、独立导入无反向依赖与本文档清单；AST 守卫 `tests/**`（除本文件）对六包 facade 的补丁与直接赋值均为 0。

### 公开名清单（`__all__` 并集，177 名）

| 包 | 公开声明名（`__all__`） |
|---|---|
| `server.agent` | `FencedCheckpointer`、`STATE`、`build_agent`、`close_checkpointer`、`load_mcp_tools`、`maybe_reload_custom_tools`、`parse_citations`、`prepare_compaction`、`session_lock`、`stream_reply` |
| `server.auth` | `LOGIN_LOCK_SECONDS`、`LOGIN_MAX_FAILS`、`MIN_PASSWORD_LEN`、`ROLES`、`add_user`、`bootstrap_admin`、`current_department`、`current_role`、`department_map`、`enabled`、`generate_key`、`list_users`、`login`、`logout`、`proxy_ip_allowed`、`resolve_credential`、`resolve_identity`、`resolve_key`、`resolve_token`、`revoke_user`、`rotate_user`、`set_department`、`set_password`、`set_role`、`sync_directory_user`、`sync_directory_users`、`user_by_name` |
| `server.packs` | `CORE_VERSION`、`KB_NAME_PATTERN`、`NAME_PATTERN`、`SPEC_MAX_ENV_KEYS`、`SPEC_MAX_SKILLS`、`SPEC_MAX_TOOLS`、`create_pack`、`delete_pack`、`disable_pack`、`effective_env`、`enable_pack`、`enabled_packs`、`invalidate_scan_cache`、`is_enabled`、`is_legacy_pack`、`list_packs`、`load_disabled_packs`、`load_pack_tools`、`packs_signature`、`prompt_fragments`、`read_pack_as_spec`、`register_pack_skills`、`scan_packs`、`sign_pack`、`write_pack_from_spec` |
| `server.schedulers` | `ATTEMPT_CAPACITY`、`ATTEMPT_TRIM_RATIO`、`MIN_INTERVAL_SECONDS`、`RUN_LEASE_TTL`、`SCHED_LOOP_INTERVAL`、`STALE_RUNNING_GRACE`、`admin_list_attempts`、`admin_list_schedules`、`create_schedule`、`delete_schedule`、`dispatch_upload_event`、`execute_job`、`is_running`、`list_schedules`、`list_trigger_attempts`、`multi_worker`、`on_file_uploaded`、`process_due`、`recover_orphaned_runs`、`scheduler_loop`、`start_loop`、`stop_loop`、`sweep_stale_running` |
| `server.orchestration` | `ATTACHMENT_PREVIEW_CHARS`、`DRAFT_TOOL_ALLOWLIST`、`FORBIDDEN_TOOL_NAMES`、`GLOBAL_MAX_PARALLEL`、`INSTANCE_ERROR_TRUNCATE`、`INSTANCE_OUTPUT_TRUNCATE`、`INSTANCE_SUMMARY_TRUNCATE`、`MAX_DOC_CHARS`、`MAX_DRAFTS_PER_SCOPE`、`MAX_DRAFT_YAML_BYTES`、`MAX_FANOUT_LIMIT`、`MAX_GENERATION_NOTES`、`MAX_MODEL_CALLS`、`MAX_PARAM_VALUE_LEN`、`MAX_PROMPT_LEN`、`MAX_REQUIREMENTS_CHARS`、`MAX_ROLES`、`MAX_STEPS`、`MAX_TASK_ATTACHMENTS`、`ORCH_TAG`、`RESERVED_TEMPLATE_VARS`、`SAFE_BUILTIN_TOOL_NAMES`、`SAFE_MCP_TOOL_NAMES`、`SAFE_PACK_TOOL_NAMES`、`STATE`、`STEP_DETAIL_TRUNCATE`、`WF_PROGRESS_EVENT`、`WORKER_TAG`、`WORKER_TOOL_ROUNDS`、`abort_instance_for_run`、`available_tools`、`can_view_instance_flow`、`cancel_human_task`、`complete_human_task`、`confirm_draft`、`confirm_orchestration_draft`、`create_human_task`、`create_instance_row`、`create_orchestration`、`definition_hash`、`discard_draft`、`discard_orchestration_draft`、`draft_orchestration_from_doc`、`execute`、`execution_guard`、`finish_instance_row`、`get_draft_detail`、`get_human_task`、`get_instance_flow`、`instance_status_for_run`、`list_drafts`、`list_instance_flows`、`list_orchestration_drafts`、`list_orchestrations`、`list_workflow_instances`、`load_definition`、`load_definition_text`、`render_task_template`、`resolve_definition`、`resolve_user_mapping`、`role_tools`、`run_orchestration`、`run_triggered`、`save_definition`、`tools_for_role`、`update_instance_step`、`validate_definition`、`visible_tool_names`、`wait_human_task` |
| `server.pack_draft` | `DRAFT_ID_PATTERN`、`build_approval_summary`、`cleanup_expired_drafts`、`confirm_pack_draft`、`confirm_pack_draft_console`、`confirmation_state`、`diff_pack_specs`、`discard_pack_draft`、`draft_detail`、`draft_pack_from_doc`、`edit_pack_draft`、`edit_pack_draft_fields`、`gate_code`、`gate_formula`、`gate_sandbox`、`gate_structure`、`gate_traceability`、`list_drafts`、`list_drafts_for`、`list_pack_drafts`、`preview_pack_draft`、`preview_text`、`run_gates` |

### 每包 owner → 名字（445 名，含私有锚点）

| owner 子模块 | 声明名 |
|---|---|
| `server.agent.checkpointer` | `FencedCheckpointer`、`_delegate_async`、`_delegate_sync`、`_make_checkpointer`、`_open_postgres_checkpointer`、`close_checkpointer` |
| `server.agent.streaming` | `_CITE_TAG`、`_INTERNAL_MODEL_TAGS`、`_WF_PROGRESS_FIELDS`、`_WF_PROGRESS_NAME`、`_extract_interrupt`、`parse_citations`、`stream_reply` |
| `server.agent.state` | `_COMPACT_CACHE_MAX`、`_SESSION_LOCKS_MAX`、`_SUMMARY_TMPL`、`_compact_cache`、`_reload_lock`、`_session_locks`、`session_lock`、`STATE` |
| `server.agent.runtime` | `_dynamic_prompt`、`_rebuild_graph`、`build_agent`、`load_mcp_tools`、`maybe_reload_custom_tools` |
| `server.agent.compaction` | `_est_tokens`、`_find_cut`、`_msg_text`、`_pre_model_hook`、`prepare_compaction` |
| `server.auth.schema` | `MIN_PASSWORD_LEN`、`ROLES`、`_PBKDF2_ITERATIONS`、`_connect`、`_db_path`、`_ensure_schema`、`_hash`、`_lock`、`_users_lock`、`generate_key` |
| `server.auth.users` | `_hash_password`、`_verify_password`、`add_user`、`bootstrap_admin`、`department_map`、`list_users`、`revoke_user`、`rotate_user`、`set_department`、`set_password`、`set_role`、`user_by_name` |
| `server.auth.tokens` | `_issue_token`、`logout`、`resolve_credential`、`resolve_key`、`resolve_token` |
| `server.auth.directory` | `sync_directory_user`、`sync_directory_users` |
| `server.auth.identity` | `_allowed_proxy_nets`、`_parse_proxy_allowlist`、`current_department`、`current_role`、`enabled`、`proxy_ip_allowed`、`resolve_identity` |
| `server.auth.login` | `LOGIN_LOCK_SECONDS`、`LOGIN_MAX_FAILS`、`_LOGIN_FAILS_MAX`、`_login_lock`、`login` |
| `server.packs.store` | `CORE_VERSION`、`KB_NAME_PATTERN`、`NAME_PATTERN`、`_check_core_version`、`_mark_shared_kb_tool_conflicts`、`_new_pack_info`、`_packs_dir`、`_parse_pack`、`_resolve_in_pack`、`_scan_cache`、`_version_tuple`、`invalidate_scan_cache`、`scan_packs` |
| `server.packs.registry` | `_DISABLED_SCHEMA`、`_disabled`、`_disabled_db_connect`、`_env_enabled`、`_persist_disabled`、`_toggle_pack`、`disable_pack`、`enable_pack`、`enabled_packs`、`is_enabled`、`list_packs`、`load_disabled_packs` |
| `server.packs.loader` | `_file_sig`、`_injected_env`、`_rel_key`、`effective_env`、`load_pack_tools`、`packs_signature`、`prompt_fragments`、`register_pack_skills` |
| `server.packs.scaffold` | `create_pack`、`delete_pack`、`sign_pack` |
| `server.packs.spec_io` | `SPEC_MAX_ENV_KEYS`、`SPEC_MAX_SKILLS`、`SPEC_MAX_TOOLS`、`_backfill_threshold_values`、`_infer_threshold_value`、`_is_legacy_pack_dir`、`_load_pack_models`、`_threshold_count`、`_threshold_number`、`is_legacy_pack`、`read_pack_as_spec`、`write_pack_from_spec` |
| `server.schedulers.schema` | `ATTEMPT_CAPACITY`、`ATTEMPT_TRIM_RATIO`、`MIN_INTERVAL_SECONDS`、`RUN_LEASE_TTL`、`SCHED_LOOP_INTERVAL`、`STALE_RUNNING_GRACE`、`_SCHED_LOCK`、`_connect`、`_ensure_columns`、`_ensure_schema` |
| `server.schedulers.runtime` | `_GATE`、`_GATE_LIMIT`、`_GATE_LOOP`、`_LOOP_TASK`、`_TASKS`、`_dispatch`、`_gate`、`_run_gated`、`_task_done`、`dispatch_upload_event`、`is_running`、`multi_worker`、`scheduler_loop`、`start_loop`、`stop_loop` |
| `server.schedulers.claims` | `_acquire_run`、`_audit_failure`、`_claim_common`、`_definition_dept_ok`、`_event_vars`、`_finish_attempt`、`_has_legacy_stale`、`_heartbeat_run`、`_heartbeat_run_at`、`_insert_attempt`、`_job`、`_load_for_claim`、`_release_run`、`_resolve_creator`、`_trim_attempts`、`on_file_uploaded`、`process_due`、`recover_orphaned_runs`、`sweep_stale_running` |
| `server.schedulers.store` | `_context_identity`、`_fmt_ts`、`_params_summary`、`_visible_schedules`、`admin_list_attempts`、`admin_list_schedules`、`create_schedule`、`delete_schedule`、`list_schedules`、`list_trigger_attempts` |
| `server.schedulers.executor` | `execute_job` |
| `server.orchestration.constants` | `ATTACHMENT_PREVIEW_CHARS`、`DRAFT_TOOL_ALLOWLIST`、`FORBIDDEN_TOOL_NAMES`、`GLOBAL_MAX_PARALLEL`、`INSTANCE_ERROR_TRUNCATE`、`INSTANCE_OUTPUT_TRUNCATE`、`INSTANCE_SUMMARY_TRUNCATE`、`MAX_DOC_CHARS`、`MAX_DRAFTS_PER_SCOPE`、`MAX_DRAFT_YAML_BYTES`、`MAX_FANOUT_LIMIT`、`MAX_GENERATION_NOTES`、`MAX_MODEL_CALLS`、`MAX_PARAM_VALUE_LEN`、`MAX_PROMPT_LEN`、`MAX_REQUIREMENTS_CHARS`、`MAX_ROLES`、`MAX_STEPS`、`MAX_TASK_ATTACHMENTS`、`ORCH_TAG`、`RESERVED_TEMPLATE_VARS`、`SAFE_BUILTIN_TOOL_NAMES`、`SAFE_MCP_TOOL_NAMES`、`SAFE_PACK_TOOL_NAMES`、`STEP_DETAIL_TRUNCATE`、`WF_PROGRESS_EVENT`、`WORKER_TAG`、`WORKER_TOOL_ROUNDS`、`_ABS_PATH_RE`、`_AGG_KEYS`、`_Abort`、`_BudgetAbort`、`_DRAFT_ID_RE`、`_FenceAbort`、`_NAME_RE`、`_PARAM_KEYS`、`_PARAM_NAME_RE`、`_PARAM_TYPES`、`_ROLE_KEYS`、`_STEP_KEYS`、`_TEMPLATE_REF_RE`、`_TOP_KEYS`、`definition_hash`、`STATE` |
| `server.orchestration.human_tasks` | `_APPLICANT_DEPARTMENT_TOKENS`、`_HUMAN_TASKS`、`_HUMAN_TASKS_LOCK`、`_notify_workflow_done`、`_workflow_participants`、`cancel_human_task`、`complete_human_task`、`create_human_task`、`get_human_task`、`resolve_user_mapping`、`wait_human_task` |
| `server.orchestration.attachments` | `_ATTACHMENT_REF_RE`、`_PROCESS_LABEL_HINTS`、`_attachment_scope`、`_clip_attachments`、`_clip_display`、`_clip_params`、`_clip_prior_steps`、`_collect_attachment_refs`、`_display_value`、`_hint_in_focus`、`_prepare_attachments`、`_read_upload_attachment`、`_request_display` |
| `server.orchestration.tools` | `_CACHE_LOCK`、`_CACHE_MAX`、`_TOOL_CACHE`、`_bind_identity`、`_builtin_tool`、`_deny_text`、`_is_known_tool_name`、`_is_safe_tool_name`、`_known_builtin_tool_names`、`_known_pack_tool_names`、`_pack_tool_meta`、`_registry_signature`、`available_tools`、`execution_guard`、`role_tools`、`tools_for_role`、`visible_tool_names` |
| `server.orchestration.drafts` | `_CONFIRM_DONE`、`_CONFIRM_DONE_LOCK`、`_CONFIRM_DONE_MAX`、`_CONFIRM_DONE_TTL`、`_DRAFT_DETAIL_FIELDS`、`_DRAFT_SYSTEM_PROMPT`、`_DRAFT_WRITE_LOCK`、`_YAML_BLOCK_RE`、`_do_confirm`、`_do_discard`、`_draft_detail_payload`、`_draft_dir`、`_draft_messages`、`_draft_paths`、`_draft_scope`、`_draft_source_path`、`_draft_summary`、`_draft_whitelist_violations`、`_drafts_root`、`_find_draft`、`_invoke_draft_llm`、`_iter_draft_scopes`、`_mark_confirm_done`、`_pending_draft_count`、`_read_draft_meta`、`_resolve_doc_path`、`_role_tools_matrix`、`_split_draft_output`、`_target_definition_path`、`confirm_draft`、`confirm_orchestration_draft`、`discard_draft`、`discard_orchestration_draft`、`draft_orchestration_from_doc`、`get_draft_detail`、`list_drafts`、`list_orchestration_drafts` |
| `server.orchestration.execution` | `_Context`、`_GuardedLLM`、`_content_of`、`_current_step_id`、`_empty_output_note`、`_failure`、`_parse_fanout`、`_run_direct`、`_run_parallel`、`_run_react`、`_step_messages`、`_system_prompt`、`execute` |
| `server.orchestration.instances` | `_INSTANCE_FLOW_SQL`、`_STEP_PROGRESS_STATUS`、`_WF_LOCK`、`_flow_from_row`、`_initial_step_states`、`_new_instance_id`、`_parse_step_states`、`_wf_connect`、`_wf_ensure_schema`、`abort_instance_for_run`、`can_view_instance_flow`、`create_instance_row`、`finish_instance_row`、`get_instance_flow`、`instance_status_for_run`、`list_instance_flows`、`update_instance_step` |
| `server.orchestration.definitions` | `_abs_path_in`、`_identity_from_context`、`_param_value_ok`、`_resolve_trigger_params`、`_target_dir`、`_unknown_fields`、`_validate_params_block`、`_validate_user_mapping`、`_write_scope`、`create_orchestration`、`load_definition`、`load_definition_text`、`render_task_template`、`resolve_definition`、`save_definition`、`validate_definition` |
| `server.orchestration.runners` | `_finish_from_result`、`_format_params_line`、`list_orchestrations`、`list_workflow_instances`、`run_orchestration`、`run_triggered` |
| `server.pack_draft.text` | `_clip`、`_norm_ws`、`_normalize_formula`、`_normalize_spec_math` |
| `server.pack_draft.store` | `DRAFT_ID_PATTERN`、`_draft_path`、`_drafts_dir`、`_drop_source_snapshot`、`_load_draft`、`_pending_count`、`_save_draft`、`cleanup_expired_drafts`、`list_drafts` |
| `server.pack_draft.gaps` | `_GAP_KIND_LABEL`、`_GAP_SEVERITY_LABEL`、`_ack_ids`、`_classify_gap`、`_confirmation_error`、`_ensure_gap_items`、`_gap_items_from_texts`、`_gap_kind_label`、`_gate_blockers`、`_gate_line`、`_has_legacy_thresholds`、`_make_gap_item`、`_rule_stats`、`_store_gap_ack`、`confirmation_state` |
| `server.pack_draft.diff` | `_base_spec_for`、`_change_word`、`_describe_spec_changes`、`_env_labels`、`_formula_items`、`_gate_risk_text`、`_number`、`_refresh_draft_change`、`_threshold_items`、`_threshold_rows`、`_unified`、`build_approval_summary`、`diff_pack_specs` |
| `server.pack_draft.parsing` | `_draft_doc_norm`、`_invoke_llm`、`_json_candidates`、`_metric_int`、`_parse_spec_output`、`_resolve_doc`、`_strip_json_block`、`_usage_from_response` |
| `server.pack_draft.postprocess` | `_BOOL_CONST_RE`、`_DEFERRED_STANDARD_RE`、`_PERCENT_RE`、`_backfill_percent_thresholds`、`_deferred_standard_gaps`、`_ensure_import`、`_ensure_tool_imports`、`_num_close`、`_pct_env_key`、`_postprocess_spec`、`_sentence_quote`、`_strip_boolean_exprs`、`_threshold_covered`、`_threshold_number`、`_tool_syntax_issues` |
| `server.pack_draft.gates` | `_eval_formula`、`gate_code`、`gate_formula`、`gate_sandbox`、`gate_structure`、`gate_traceability`、`run_gates` |
| `server.pack_draft.generation` | `_GEN_SYSTEM`、`draft_pack_from_doc` |
| `server.pack_draft.review` | `_env_consistency_issues`、`confirm_pack_draft`、`discard_pack_draft`、`preview_pack_draft`、`preview_text` |
| `server.pack_draft.editing` | `_FIELD_TOP_KEYS`、`_STRUCT_ITEM_ARRAYS`、`_STRUCT_SCALAR_ARRAYS`、`_STRUCT_TOP_ARRAYS`、`_add_spec_item`、`_edit_gaps`、`_remove_spec_item`、`_save_edited_spec`、`_set_spec_field`、`_structure_array`、`_structure_item_key`、`_sync_env_value_edits`、`edit_pack_draft`、`edit_pack_draft_fields` |
| `server.pack_draft.console` | `confirm_pack_draft_console`、`draft_detail`、`list_drafts_for`、`list_pack_drafts` |

### 弃用记录

| 版本 | 项 | 状态 |
|---|---|---|
| v0.110（24.7） | 六包手写 `_FacadeModule` 收敛到 `server/_facade.py`；`_OWNERS`、`_EXPORTS`、`__all__` 由 `install_facade` 生成 | 已交付（v0.110） |
| v0.110（24.7） | 在六包 facade 上写入声明名（`setattr` 或直接赋值）转发到 owner 并发 `DeprecationWarning` | 已弃用，写转发将在 v0.111 移除 |
| v0.111（计划） | 移除写转发；facade 仅保留读委派（公开名读取仍兼容） | 计划 |

## 4. 五条核心链路定位

| 链路 | 前端消费者 | HTTP/SSE 入口 | 领域与外部依赖 |
|---|---|---|---|
| 登录与身份 | `web/assets/chat/main.js`、`web/assets/console/main.js` | `/api/health`、`/api/auth/login`、`/api/auth/logout` | 认证中间件、`server/auth.py`、Cookie/CSRF |
| 聊天 | `web/assets/chat/main.js` | `POST /api/chat` | `server/agent/`、模型网关、检查点、会话锁与模型准入 |
| 知识库 | `web/assets/console/main.js` | `/api/kb/mine`、`/api/admin/kb`、检索预览 | KB 索引、文档 ACL、领域包、精排 |
| 审批 | 两个前端主模块 | `/api/approvals`、`/api/approve`、人工重试 | 审批存储、worker、审计与执行 fencing |
| 容量观测 | `web/assets/console/capacity.js` | `/api/admin/capacity/metrics` | 业务/模型准入、PG 池、调度、vLLM 指标与内存账本 |

前端实际读取字段及兼容规则见 `docs/api/COMPATIBILITY.md`。SSE 11 类事件及框架格式见 `server/contracts/chat.py`；生产 token 热路径不执行 Pydantic 校验，离线样本和流式集成测试负责逐事件验证。

## 5. 契约边界与已知限制

- 普通 dict 返回可使用 FastAPI `response_model`；直接返回 `JSONResponse` 的端点主要依靠 OpenAPI 声明和真实负载契约测试，不声称框架自动运行时校验。
- 已知稳定字段显式建模，模型 `extra="allow"` 保留现有扩展字段；动态卡片、工具参数、锚点和指标字典保留 `dict[str, Any]`。
- `GET /api/health` 保持公开/完整两种变体；登录继续同时返回兼容 token 并设置 HttpOnly Cookie。
- `GET /api/approvals` 的真实响应是 `{approvals: [...]}`；部分审批业务失败继续返回 HTTP 200 + `error`。
- 422 继续使用 FastAPI `detail`，管理端既有错误继续使用 `error`；本阶段不迁移 RFC 9457。

## 6. P24 阶段责任边界

| 阶段 | 负责 | 明确不在 24.1 实施 |
|---|---|---|
| 24.1 | 架构清单、12 个核心契约、全量 OpenAPI 基线与兼容 diff | 已完成本文档及自动测试范围 |
| 24.2 | Node LTS、Vue/TS/Vite、Vitest/Playwright 与离线构建基线 | 不安装前端框架、不引入 Node 生产运行时 |
| 24.3–24.4 | 控制台和聊天页垂直切片渐进迁移 | 不重写页面、不改变 SSE/RBAC/XSS 防线 |
| 24.5 | lifespan 启动装配、`kb_admin.py`/`custom_tools.py` 热点职责拆分 | 不按行数机械拆文件 |
| 24.6 | `server/db/` 连接、schema、SQL 翻译与 repository/事务边界 | 不全面 ORM 化，不改租约/fencing 语义 |
| 24.7 | 公开接口测试与六个动态 `_FacadeModule` 收敛（已完成，v0.110） | 不在契约批夹带删除兼容层 |

后端继续采用 FastAPI 模块化单体，不拆微服务。P24 是可维护性治理，不替代真实模型质量、生产 preflight、灾备和 22.6 容量门禁。
