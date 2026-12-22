# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.87**（2026-12-22），Rerank 精排接入（PLAN P18.3，spec `docs/specs/18.3-rerank.md` v17，手册 `docs/KB_GUIDE.md` §5.1 / `docs/SANDBOX_OPS.md` §2.1）。上一版 v0.86 为共享知识库协作流（PLAN P18.2，spec `docs/specs/18.2-kb-sharing.md`）。
  v0.77–v0.87 的公开平台能力与通用文档已同步到公开基线；不含内部业务领域包、取数连接器及相关内部测试与文档。
- 分支：`master`（公开基线）已推送至 v0.86（`ac5ddd8`）；v0.87 同步本轮在 `master` 上完成本地提交后直连推送（仅直连，不走代理/SSH）。
- 公开基线原则：`master` 只含平台能力、通用技能与公开文档，内部业务领域包、连接器与取数工具一律不进入。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，仓库本地 `core.autocrlf=false`。
- 推送网络：只用直连（仓库级 `http.proxy`/`https.proxy` 已置空）；直连不可达时暂停推送等恢复，不用代理绕行、不改走 SSH。
- 镜像：`poc-sandbox:latest` = `sha256:e505443e5950`，`poc-sandbox:v074` 保留作回滚基线。

## 2. 已同步：v0.77–v0.87

### v0.87（P18.3 Rerank 精排接入）

- 共享纯函数（`server/kb_rerank.py`）：9 个 `RERANK_*` 键运行期读 env（`RERANK_ENABLED` 默认关、`RERANK_MODEL`、`RERANK_CACHE_DIR`、`RERANK_CANDIDATES` 5、`RERANK_TIMEOUT` 15.0、`RERANK_PROBE_TIMEOUT` 1.0、`RERANK_SERVICE_HOST` 仅 loopback、`RERANK_SERVICE_PORT` 9002、`RERANK_SERVICE_URL` 空则推导）；`rerank()` 按 `(-score, baseline_index)` 稳定排序、`round(score, 6)`。
- 宿主薄客户端（`server/kb_rerank_client.py`）：经 `SANDBOX_URL` + `X-Sandbox-Token` 代理先 `GET /rerank/health` 再 `POST /rerank`；7 个错误码（`service_unavailable`/`probe_failed`/`timeout`/`model_unavailable`/`inference_error`/`invalid_response`/`invalid_score`），每进程每码 WARNING 一次，单调 deadline、无重试、无部分排序。
- `search_preview`：在 `conn.close()` 前装配 `rowid → content`（送完整 chunk，非 snippet）；返回顶层新增 `reranked`/`rerank_error`，条目新增`rrf_rank`/`rerank_score`。3 个包内检索工具复用同一契约（`_rerank_hits`），失败退化原序。
- 沙箱常驻服务（`sandbox/rerank_server.py` + `sandbox/rerank_probe.py`）：单线程 stdlib `HTTPServer` 监听 `127.0.0.1:9002`，四态 health（disabled 200 / loading 503 / model_missing 503 `model_unavailable` / ready 200）；唯一 `TextCrossEncoder` 构造点（`local_files_only=True`、`lazy_load=False`、`threads=1`）；entrypoint 在 iptables 后 `env -u` 三键无条件起服务并循环探活（rc=1 每 1s 最多 30 次）；`sandbox/server.py` 新增 `TRUSTED_HELPER_DIR` 常量、`/run_tool` 拒绝调用方覆盖三键、`/rerank/health` 与 `/rerank` 代理（1 MiB 上限，读超时 504 / 连接失败 503 / 其它 502）。
- AST 白名单扩容（`server/custom_tools.py`）：`sqlite3`/`sys`/`numpy`/`fastembed`/`kb_rerank`/`__future__` 入白名单，加 ImportFrom/asname/作用域细则，`vars`/`globals`/`locals` 与常见 dunder 属性拒绝，`make_local_tool` 加载期注入 `server/`。
- 部署：compose `build.args` 三 ARG（`SANDBOX_RERANK_MODEL` 非空默认，构建期预热失败只 WARNING）、`mem_limit: 2g`/`cpus: 1.0`/`pids_limit: 64`、只读挂载 `../server/kb_rerank.py:/app/kb_rerank.py:ro`、不发布 9002；`.env.example` 9 键；`server/preflight.py` 仅更新 `sandbox.kb_deps` 提示（仍 42 项）。
- 质量与测试：`tools/bench_kb_rerank.py --offline --json`（baseline hit@3 0.75 / mrr@5 0.4375，精排后 1.0 / 0.5，两次输出逐字节一致）；`tests/test_kb_rerank.py` 52 例；3 个 KB 包重签（部署方须配同一 `PACK_SIGNING_KEY`）。容器级实测仅开发机数据（`docs/reviews/2026-12-22-plan-18.3-rerank-container-evidence.md`），**不作生产验收证据**。开发机实测发现原默认 20 候选 / 5.0s 超时在 1 CPU 下必然退化，已改为 5 候选 / 15.0s（spec v17 §8.16）。

### v0.86（P18.2 共享知识库协作流）

- 数据层（`server/kb_members.py`）：STATE_DB 新表 `kb_members(kb, username, role, status, invited_by, created, updated)`，PK `(kb, username)`；库内角色 `owner`/`editor`/`viewer`，状态 `active`/`removed`；建库即写入 active owner。表登记 `server/db.py` `PG_TABLES`（**23** 张）/`PG_DDL`、`tools/migrate_db.py` `STATE_TABLES`（**21** 张）+`OPTIONAL_TABLES`（旧 SQLite 源缺表不阻断迁移，不列入 `TRANSIENT_TABLES`）；`doc_fingerprints` 仍只存 `kb.db`。
- 对话工具（`server/tools_kb_collab.py`）：新增 9 个内置工具 `kb_list_libraries`、`kb_create_library`、`kb_apply_join`、`kb_invite_member`、`kb_list_members`、`kb_remove_member`、`kb_transfer_owner`、`kb_list_my_approvals`、`kb_decide_request`；入 `BUILTIN_TOOLS`/`builtin_langchain_tools` 与编排名单 `server/orchestration/constants.py` `FORBIDDEN_TOOL_NAMES`；身份取 `usage.current_identity`，开放/匿名拒绝。
- 审批分流（`server/approval.py` `create_direct_approval`）：`resume_state='direct'`，不落后台恢复队列；`kb_join_request` 决议人 = 库 active owner ∪ 全局 admin/approver（≠申请人；库 owner 即使全局角色为 `user` 也可批），`kb_invite` 仅被邀请人、`kb_owner_transfer` 仅受让人；全部 `kb_*` 禁止自批与空用户名；批准与成员生效（`activate`/`transfer_ownership` CAS）同一事务，`rowcount` 异常回滚；非 `kb_*` 审批路径不变。
- 授权与维护守卫：`server/kb_access.py` `kb_allowed(..., username=None)` 四态——成员 `active` 放行、`removed` 否决（优先于包 RBAC）、无成员行回退既有包声明 RBAC、查询异常 fail-closed；`/api/kb/source`、`/api/kb/mine`/`visible_libraries` 同口径；`/api/admin/kb/{name}` 的 rebuild/上传/删除/导入四端点改由 `_kb_maintain_guard`（admin 或 active owner/editor，其余 403「需要管理员或知识库维护权限」）。
- 审批列表与语义审计：`GET /api/approvals` 在本人发起分支之外合并「待我决议」非过期 pending `kb_*`（`list_decidable_for`/`list_my_pending` 复用 `allowed_to_decide`；按 aid 去重、`created` 倒序、共用 `min(limit if limit > 0 else 50, 200)`、12 列同构）；`POST /api/approve` 仅新增 `not_applicable`→409；过期懒过期 `expired`、状态失配 `not_applicable`（`decided_by='system'`）；锁外 best-effort 语义审计（新建/申请/邀请/加入/驳回/移除/失效等），工具错误脱敏不回显路径与异常原文。
- 测试/文档：`tests/test_kb_sharing_v086.py` 64 例（18 个 AC 共 61 例 + 3 守护）；`tests/test_workflow_drafting.py` 编排名单守护同步、`tests/test_scheduler_alert_v084.py`/`tests/test_state_db_postgres.py` 计数断言 22→23；`docs/KB_GUIDE.md` 增 §2.7 协作流、错误码、审计动作与排障条目；`docs/PLAN.md` 18.2 ✅、`README.md` v0.86；spec 18.2 v3.1（`docs/specs/18.2-kb-sharing.md`）与四轮 spec 评审、两轮代码评审报告。公开基线全量结果见 §3。

### v0.85（P18.1 知识库增量索引）

- 指纹与增量（`tools/build_kb.py`）：`doc = p.name`；对文档原始字节流式 SHA-256（`size` 仅诊断，不依赖 mtime/扩展名）；新表 `doc_fingerprints(doc, sha256, size, indexed_at)` 与 `meta.fingerprint_version="1"` 写入 `kb.db`，随 tmp/`quick_check`/bak/原子替换一起切换。增量模式只解析、分块、嵌入新增或更新文档，未变文档的 `chunks`/`vec` 字节不动；删除/更新先清旧块与指纹，再全量重算 `df`/`meta`；BM25、向量、RRF 算法与检索参数未改。
- 统计与退化：`build()` 保留既有统计键，新增 `incremental`（`mode=incremental/full/noop`、`reason`、`added/updated/deleted/unchanged/reused_chunks/rebuilt_chunks/embedded_chunks/rewritten`）；无变更 `noop/unchanged` 与仅新增不可读文件 `noop/no_effective_changes` 不重写 `kb.db`；旧库缺指纹表/指纹或索引损坏、版本变化、重名文档回退全量（重名不写指纹）；向量引擎不可用或维度不一致整库降级 BM25-only（`has_vec=0/dim=0`、`vec IS NULL`），`has_vec=0` 且探测可用时全量重建恢复向量。
- 删除至空（Q5）：删除最后一个文档写入有效空索引（`docs=0/chunks=0`、`skipped=False`、`rewritten=True`、`has_vec=0/dim=0`、当前 backend/model）；空目录首次构建仍 `skipped=True`。
- 并发与原子性：保留进程内 `_REBUILD_LOCKS` 快速 409；`build()` 增加标准库 `msvcrt`/`fcntl` 跨进程非阻塞 `kb.lock`，覆盖扫描→校验→`os.replace` 全程；占用抛 `BuildBusyError`（`rebuild_library` 映射「正在重建」409，CLI 非零），锁不可用 fail-closed 抛 `RuntimeError`；只读查询不持锁。`kb.lock` 纳入 `server/kb_admin.py` `RESERVED_NAMES`。原子替换三重试、`quick_check`、单版 `kb.db.bak` 与 tmp 清理不变。
- 路由与表结构：上传/覆盖/删除/ZIP 导入后自动调用 `kb_admin.rebuild_library`（路由源码未改）；显式 rebuild 409/404/400 规则不变。`doc_fingerprints` 仅存 `kb.db`，不进入 `server/db.py` `PG_TABLES` 与 `tools/migrate_db.py` `STATE_TABLES`；`PG_TABLES` 保持 22 张，`workflow_scheduler_alerts` 三处登记不变。
- 测试/文档：`tests/test_kb_incremental_v085.py` 41 例（AC1–AC13 + GUARD1–GUARD2）；`tests/test_kb_admin_v079.py` 按 Q5 更新删除最后文档断言；`tests/test_scheduler_alert_v084.py` 文档版本断言放宽为 `v0.`；`docs/KB_GUIDE.md`（v0.85、保留名 `kb.lock`、删空语义、锁说明）、`docs/FDE_TROUBLESHOOTING.md` §2.5（增量/409/锁不可用分诊）、`docs/PLAN.md` 18.1 ✅、`README.md` v0.85；spec 18.1 v2.1 与两轮 spec 评审、代码评审报告。

### v0.84（P17.3 调度失败外发告警）

- 配置（`server/config.py`）：`SCHEDULER_ALERT_WEBHOOK`（空=关闭）、`SCHEDULER_ALERT_THRESHOLD`（默认 3）、`SCHEDULER_ALERT_WINDOW_SECONDS`（默认 3600）、`SCHEDULER_ALERT_TIMEOUT`（默认 5.0）、`SCHEDULER_ALERT_HEADERS`（JSON 串）；`_env_finite` 防 nan/inf。
- 新模块 `server/scheduler_alerts.py`：失败快照、13 键 payload（不含 reason 原文，`reason_code` 四值）、条件 upsert 占位 + 租约去重、token CAS 成功/释放、禁重定向 HTTP POST、后台 daemon 线程在途上限 4。
- 钩子：`claims._audit_failure` 派发告警；`claims._acquire_run` 租约接管旧尝试时补写失败审计/告警；`recover_orphaned_runs` 逐行条件 UPDATE，仅 `rowcount > 0` 记 `abandoned`。
- 状态表：`workflow_scheduler_alerts`（state 库，7 列）登记 `server/db.py` 的 `PG_TABLES`（共 **22** 张）/`PG_DDL`、`tools/migrate_db.py` 的 `STATE_TABLES` + `OPTIONAL_TABLES`、`tests/test_state_db_postgres.py`（`len(db.PG_TABLES) == 22` + PG 门控用例）。
- 测试/文档：`tests/test_scheduler_alert_v084.py` 42 例；`docs/SCHEDULER_OPS.md` §6.1、`docs/FDE_TROUBLESHOOTING.md` §2.7、`docs/PLAN.md` 17.3 ✅、`README.md` v0.84；spec 17.3 v3.1 与四轮 spec 评审、两轮代码评审报告。

### v0.83（P17.2 调度失败可查看）

- `GET /api/admin/schedules`、`GET /api/admin/schedules/{schedule_id}/attempts`（只读、admin 门禁）；最近尝试、连续失败计数、实例明细与 404 语义。
- `claims._finish_attempt()` 对 `failed`/`abandoned` 终态写审计「调度执行失败」；`recover_orphaned_runs()` 清扫补审计；`completed`/`cancelled` 不写。
- 控制台新增「调度」页签（admin-only，共 19 页签），调度表 9 列 + 尝试明细 8 列；`AUDIT_PILL` 增加「调度执行失败」。
- 测试：`tests/test_scheduler_admin_v083.py` 8 例；手册 `docs/SCHEDULER_OPS.md`、`docs/CONSOLE_GUIDE.md` §19。

### v0.82（P17.1 调度失败留痕可诊断）

- `server/schedulers/executor.py`：异常分支日志单行含 `schedule_id`/定义名/异常类型/消息（截断 200 字）；终态 `reason` 带异常消息；非 completed 分支补 WARNING。
- `server/schedulers/store.py`：新增 `_fmt_duration()`；`list_trigger_attempts()` 输出补 `终态`/`耗时`/`run_id`。
- 手册：`docs/SCHEDULER_OPS.md`；测试：`tests/test_scheduler_ops_v082.py` 5 例。

### v0.81（P16 知识库使用侧可见性与授权模拟）

- `server/routes/kb.py`：`kb_source` 增 `kind="raw"`（原文件下载）与 `kind="full"`（整篇渲染）；新增 `GET /api/kb/mine`。
- `server/kb_admin.py`：`search_preview()` 支持 `as_role`/`as_department` 授权模拟并返回 `access` 判定；新增 `visible_libraries()`。
- 控制台：知识库页签全角色可见，管理区按角色显隐，非管理员仅见「我可检索的知识库」；文档预览/下载与授权判定表。
- 测试：`tests/test_kb_scope_v081.py` 18 例；手册 `docs/KB_GUIDE.md`、`docs/CONSOLE_GUIDE.md`。

### v0.80（P15 知识库诊断与批量运维）

- `server/kb_admin.py`：分块明细（offset/limit）、检索预览（hybrid/bm25/vector/empty）、ZIP 批量导入（≤500 条目、≤200MB、白名单后缀、路径校验）。
- `server/routes/kb_admin.py` 新增 3 条端点：`GET /api/admin/kb/{name}/search`、`GET .../chunks`、`POST .../import`；导入成功后自动重建索引并审计。
- 控制台：检索预览卡、批量导入卡、分块弹窗；`docs/KB_GUIDE.md` §2.5/2.6、`docs/FDE_TROUBLESHOOTING.md` §4.11。
- 测试：`tests/test_kb_diag_v080.py` 17 例。

### v0.79（P14 知识库管理面）

- 新增 `server/kb_admin.py` 与 `server/routes/kb_admin.py`（6 条管理端点）：知识库列表/新建/重建、文档上传/删除、领域包授权范围改写（写前校验、强制重签、失败回滚）。
- `tools/build_kb.py` 的 `build()` 返回统计 dict，`meta` 增 `n_docs`/`built_at`；`server/preflight.py` 新增第 42 项 `kb.index`；`server/file_assets.py` 可写范围扩展至 `kb`。
- 控制台新增「知识库」页签（管理区、文档管理、包授权）；手册 `docs/KB_GUIDE.md`；`docs/CONSOLE_GUIDE.md` 18 页签/42 项。
- 测试：`tests/test_kb_admin_v079.py` 21 例（v0.85 更新删除最后文档断言）。

### v0.78（P13 C 类业务裁决）

- 裁决落盘 `docs/reviews/c-class-decisions.md`：C1 终验评测结论（pro 与 flash 对照）、C2 知识库分级口径与 L1–L4 定级表、C3 可观测性默认关闭与五类数据保留口径；三项 C 类缺口全部关闭。
- 文档同步：`docs/reviews/production-readiness-summary.md` 关闭注记、`docs/PLAN.md` P13、`README.md` 版本记录。
- 测试：`tests/test_c_class_decisions_v078.py` 8 例。

### v0.77（P12 上线后运维四本手册）

- 新增 `docs/KEY_ROTATION.md`、`docs/SANDBOX_OPS.md`、`docs/FDE_TROUBLESHOOTING.md`、`docs/CONSOLE_GUIDE.md`；`docs/PLAN.md` 新增 P12；`README.md` 补文档索引与版本记录。
- 同步修正既有文档与代码不一致处（`tools/manage_users.py` 无 `setrole` 子命令、沙箱 `/run`/`/run_tool` 为同步函数走线程池）。
- 测试：`tests/test_ops_manuals_v077.py` 9 例。

### 同批同步的规划与评审文档

- `docs/reviews/production-readiness-*.md`（P11 六域报告 + 总评级）、`docs/reviews/kb-maturity-evaluation-2026-12-18.md`。
- P17 调度失败告警三档立项与交付记录（17.1–17.3）；P18 知识库成熟度整改立项（18.1 已交付 v0.85、18.2 已交付 v0.86、18.3 已交付 v0.87；18.4 未开工）。
- `docs/specs/17.1-scheduler-failure-diagnostics.md`、`docs/specs/17.2-scheduler-admin-view.md`、`docs/specs/17.3-scheduler-alerts.md`、`docs/specs/18.1-kb-incremental-index.md`、`docs/specs/18.2-kb-sharing.md`；`.trae/skills/spec-first/SKILL.md` 通用治理补充。
- 18.1 评审报告：`docs/reviews/2026-12-19-plan-18.1-spec-review.md`、`docs/reviews/2026-12-19-plan-18.1-spec-review-round2.md`、`docs/reviews/2026-12-20-plan-18.1-code-review.md`。
- 18.2 评审报告：`docs/reviews/2026-12-20-plan-18.2-spec-review.md`、`-round2.md`、`-round3.md`、`-round4.md`、`docs/reviews/2026-12-20-plan-18.2-code-review.md`。
- 18.3 评审报告：`docs/reviews/2026-12-20-plan-18.3-spec-review.md` 与 `-round2`…`-round12`、`docs/reviews/2026-12-22-plan-18.3-code-review.md`/`-round2`/`-round3`、`docs/reviews/2026-12-20-plan-18.3-rerank-quality.md`、`docs/reviews/2026-12-22-plan-18.3-rerank-container-evidence.md`。

## 3. 验证

- v0.87 平台改动（公开基线工作树）：`tests/test_kb_rerank.py` 52 例全通过；定向回归 `test_kb_rerank` / `test_tool_import_guard` / `test_sandbox_server` / `test_pack_migration` / `test_kb_admin_v079` / `test_kb_citation` / `test_kb_ingestion` / `test_kb_permissions` / `test_deploy_config` 通过。全量基线仍以 v0.86 公开基线记录为准（v0.87 在开发分支全量 2606 passed / 33 skipped）。
- 全量回归（公开基线工作树，`.venv\Scripts\python.exe -m pytest -q`，独立本地临时目录置于工作区所在盘）：整轮 `10 failed, 2143 passed, 34 skipped, 7 warnings in 655.10s (0:10:55)`；10 例失败均为已知 Windows 环境性抖动（9 例 SQLite `attempt to write a readonly database` 位于 `server/auth/users.py:47` 写入 `api_users`，1 例 `tests/test_scheduler_alert_v084.py::test_ac8_fast_thread_completion_no_leak` 断言 `11 == 12` 的 webhook 回调时序），逐例隔离复跑全部通过（其中 `test_session_acl.py::test_ac1_chat_race_window_admin_global_view_allowed`、`test_session_lifecycle.py::test_ac5_legacy_session_backfill` 首轮隔离仍偶发失败，随后同批复跑 `2 passed` 且各自连续 5/5 通过），合计有效 **2153 passed / 34 skipped**，0 failed，高于 v0.85 基线 2080 / 34。
- `tests/test_kb_sharing_v086.py` 等 P18.2 专项：整轮 246 passed（另 1 例 `test_ac11_concurrent_decide_single_winner` 环境性抖动，隔离复跑 10/10 通过）；GUARD 套件（`test_kb_scope_v081.py`、`test_kb_citation.py`、`test_sso_identity_consistency.py`、`test_kb_incremental_v085.py`、`test_state_db_postgres.py`、`test_scheduler_alert_v084.py`、`test_workflow_drafting.py`）定向：249 passed / 9 skipped（105.33s）。
- 表结构计数三处一致：`server/db.py` `PG_TABLES` 23（v0.86 增 `kb_members`）、`tools/migrate_db.py` `STATE_TABLES` 21 且 `OPTIONAL_TABLES` 追加 `kb_members`、`tests/test_state_db_postgres.py` 断言 23；`doc_fingerprints` 仍仅存 `kb.db`，未登记进 `PG_TABLES`/`STATE_TABLES`；`_assert_table_coverage()` 通过、`PG_DDL` 无 `?` 占位。
- 公开工作树扫描：内部业务领域包、连接器、取数工具、内部测试/文档均不存在；公开文档已按公开基线口径核对。

## 4. 待办

- v0.87 同步提交在 `master` 上完成后直连推送；若直连不可达则暂停，不用代理与 SSH。
- P11 汇总的 **B 类证据**仍未完成：PG 两节点故障演练、滚动升级/回滚证据、备份恢复演练、全量离线回归 + 沙箱出网封锁重放。
- P17 调度失败告警三档已全部交付并关闭；上线前置条件 2「调度失败告警通道验证并文档化」可在 B 类演练中一并留证关闭。
- **P18 知识库成熟度整改**（2026-12-18 立项，PLAN 序号 70–73）：18.1 增量索引（v0.85）、18.2 共享知识库协作流（v0.86）与 18.3 Rerank 精排（v0.87）已交付；18.4 索引 PG 双后端与容量基线待开展。
- 依赖跟踪：`fastmcp 4.x`（等 mcp 2.x 生态）、`langfuse 5.x`、`orjson` 上游修复版；上游一有修复就重跑 `tools/lock_deps.py` + 全量回归。
- 镜像侧：`python:3.12-slim` 仍有 49 条无修复 HIGH（util-linux / sqlite / ncurses / perl-base），等 Debian 补丁后重建基础镜像并重跑 `image_scan.py`。
- `pgsty/minio` 为**长期采用**（2026-12-17 决定，不回切官方）；上游 tag 内容变化由 `pin_images.py --check` 的摘要比对暴露，升级须显式 `--write`。

## 5. 关键文件

```text
server/kb_rerank.py                            v0.87 精排共享纯函数（9 键配置 + rerank）
server/kb_rerank_client.py                     v0.87 宿主薄客户端（X-Sandbox-Token 代理）
sandbox/rerank_server.py                       v0.87 沙箱常驻精排服务（127.0.0.1:9002）
sandbox/rerank_probe.py                        v0.87 启动探针（退出码 0/1/2）
tools/bench_kb_rerank.py                       v0.87 离线质量基准
tests/test_kb_rerank.py                        v0.87 精排用例（52）
docs/specs/18.3-rerank.md                      v0.87 spec（v17）
server/kb_members.py                           v0.86 成员数据层（kb_members 表与 CAS 成员操作）
server/kb_collab.py                            v0.86 协作流核心（建库/邀请/申请/决议/审批分流）
server/tools_kb_collab.py                      v0.86 9 个 kb_* 对话工具
tests/test_kb_sharing_v086.py                  v0.86 协作用例（64）
docs/specs/18.2-kb-sharing.md                  v0.86 spec（v3.1）
docs/reviews/2026-12-20-plan-18.2-spec-review.md
docs/reviews/2026-12-20-plan-18.2-spec-review-round2.md
docs/reviews/2026-12-20-plan-18.2-spec-review-round3.md
docs/reviews/2026-12-20-plan-18.2-spec-review-round4.md
docs/reviews/2026-12-20-plan-18.2-code-review.md
tools/build_kb.py                              v0.85 增量索引/指纹/跨进程锁
server/kb_admin.py                             v0.79–v0.85 管理面、可见性/授权模拟、kb.lock 锁忙映射
tools/migrate_db.py                            STATE_TABLES 21 / OPTIONAL_TABLES（workflow_scheduler_alerts、kb_members）
tests/test_kb_incremental_v085.py              v0.85 增量索引用例（41）
docs/specs/18.1-kb-incremental-index.md        v0.85 spec（v2.1）
docs/reviews/2026-12-19-plan-18.1-spec-review.md
docs/reviews/2026-12-19-plan-18.1-spec-review-round2.md
docs/reviews/2026-12-20-plan-18.1-code-review.md
server/scheduler_alerts.py                     v0.84 调度失败外发告警（新模块）
server/schedulers/claims.py                    v0.83/v0.84 失败审计、告警钩子与孤儿清扫
server/db.py                                   PG_TABLES 23 张（+workflow_scheduler_alerts/kb_members）
tests/test_scheduler_alert_v084.py             v0.84 告警用例（42）
docs/specs/17.3-scheduler-alerts.md            v0.84 spec（v3.1）
docs/specs/17.1-scheduler-failure-diagnostics.md
docs/specs/17.2-scheduler-admin-view.md
server/schedulers/runtime.py                   调度派发闸门（v0.76）
server/schedulers/executor.py                  v0.82 失败诊断日志
server/schedulers/store.py                     v0.82/v0.83 调度列表与尝试明细
server/routes/schedules.py                     v0.83 调度管理只读端点（2 条）
tests/test_scheduler_admin_v083.py             v0.83 调度管理视图 + 失败审计用例（8）
server/routes/kb_admin.py                      v0.79–v0.81 知识库管理端点
server/routes/kb.py                            v0.81 kb_source 增 kind=full/raw + GET /api/kb/mine
server/preflight.py                            _check_kb_index（第 42 项 kb.index）
web/console.html / web/assets/console/main.js v0.79–v0.83 知识库/调度页签与控制台视图
docs/KB_GUIDE.md                               v0.79–v0.86 知识库运维手册
tests/test_kb_admin_v079.py                    v0.79 知识库管理面用例（21，v0.85 Q5 更新）
tests/test_kb_diag_v080.py                     v0.80 检索预览/分块/导入用例（17）
tests/test_kb_scope_v081.py                    v0.81 可见性/授权模拟/预览下载用例（18）
docs/KEY_ROTATION.md                           v0.77 密钥轮换手册
docs/SANDBOX_OPS.md                            v0.77 沙箱运维手册
docs/FDE_TROUBLESHOOTING.md                    v0.77/v0.85 现场排障手册
docs/CONSOLE_GUIDE.md                          v0.77 控制台操作手册
docs/SCHEDULER_OPS.md                          v0.82 调度运维手册
docs/reviews/c-class-decisions.md              v0.78 C 类三项裁决
tests/test_c_class_decisions_v078.py           v0.78 裁决文档断言
tests/test_ops_manuals_v077.py                 v0.77 手册覆盖断言
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
.venv\Scripts\python.exe tools\lock_deps.py --check
.venv\Scripts\python.exe tools\pin_images.py --check --offline
```

预期：工作区干净；7100 未监听；锁校验「一致」；摘要校验「9 个引用」通过。
注意：`tools/*.py` 与 `pytest` 必须用 `.venv\Scripts\python.exe`，系统 Python 3.12 缺 cyclonedx 且依赖版本旧，会让 v0.74 供应链用例误报。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。master 公开基线已同步到 v0.87：
Rerank 精排接入（共享纯函数 kb_rerank、宿主薄客户端经 /rerank 代理、
沙箱常驻 127.0.0.1:9002 服务与探针、AST 白名单扩容、离线质量基准，
PLAN P18.3，默认 RERANK_CANDIDATES=5 / RERANK_TIMEOUT=15.0），
以及共享知识库协作流（v0.86）、知识库增量索引（v0.85）、
调度失败外发告警（v0.84）、知识库管理/诊断/可见性授权模拟、
C 类裁决关闭、四本运维手册。
下一步：18.4 知识库索引 PG 双后端与容量基线。
```
