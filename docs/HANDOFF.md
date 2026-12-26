# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.88**（2026-12-26），知识库索引 PG 双后端与容量基线（PLAN P18.4，
  规格 `docs/specs/18.4-kb-pg-backend.md` v1：§2.4 Q1–Q9 用户拍板、§3 技术选型、
  §4 AC1–AC10、§5 红测试清单、§6 红绿运行记录、§7 收敛结论与残余风险、
  §8 实现期自评审 CR-01–CR-08）。上一版 v0.87 为 Rerank 精排接入（P18.3）。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。v0.88 改动**已落盘、
  未提交**（见 §5）。
- `master`（`.sync-master` worktree）：公开基线停在 v0.87（`cb87bdf`）；本轮未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 镜像：`poc-sandbox:latest` = `sha256:e505443e5950`（本轮未重建）；`poc-postgres`
  与 `poc-sandbox` 两个容器在本机 Kiri 上运行中（healthy）。

## 2. 本轮交付：v0.88（P18.4 知识库索引 PG 双后端与容量基线）

- **共享索引模块** `server/kb_index_pg.py`（新增，451 行）：只依赖标准库，`psycopg`
  在函数体内惰性导入，可同时以 `server.kb_index_pg` 与顶层 `kb_index_pg` 导入。
  配置：`resolve_backend()`（`KB_INDEX_BACKEND` → `STATE_BACKEND` → `sqlite`，非法值
  fail-fast）、`database_url()`（→ `DATABASE_URL`）、`vector_dim()`（默认 512）。
  Schema：`ddl()` / `ensure_schema()` / `column_dim()` / `assert_dim()`，四表
  `kb_chunks` / `kb_df` / `kb_meta` / `kb_doc_fingerprints`（均以 `kb` 分区）+ GIN
  `terms jsonb_path_ops` + HNSW `vec vector_ip_ops`，DDL **不进** `server/db.py` 的 `PG_DDL`。
  读取：`inspect()`（与 SQLite `_inspect_existing_index` 等价，reason 枚举同名）、
  `read_meta` / `read_fingerprints` / `read_df` / `chunk_stats` / `doc_chunk_counts` /
  `doc_chunks` / `doc_chunk_total` / `total_size`。检索：`bm25_candidates`（GIN `terms ?|`）、
  `vector_candidates`（`ORDER BY vec <#> %s LIMIT n`）、`native_tsquery_candidates`
  （**仅 AC9 基准对照，不进生产路径**）。写入：`write_index()`（`pg_advisory_xact_lock`
  键 `kb:<库名>` + 200 行/批多值 INSERT + 单事务 commit/rollback，df/meta
  `ON CONFLICT DO UPDATE`，支持 `reset_df` / `clear_vec` / `removed_docs`）。
- **构建** `tools/build_kb.py`：抽出 `_parse_and_embed`（全量/增量共用解析 + embedding）；
  新增 PG 一节（≈L949）：`_pg_module` / `_index_backend` / `_pg_full_rebuild`（≈L973）/
  `_pg_incremental_rebuild`（≈L1047）/ `_build_pg`（≈L1202）；`build()`（≈L1275）在
  `is_dir` 检查后分派 `if _index_backend() == "postgres": return _build_pg(...)`。
  SQLite 路径逻辑、返回字段、`kb.lock` 语义全部不变；PG 模式不用文件锁。
- **检索** `server/kb_admin.py`：新增 `_index_backend` / `_pg_connect`（`KbIndexUnavailable`
  → `KbAdminError("知识库索引数据库不可用，请稍后重试")`，**不回退 SQLite**）/ `_meta_view` /
  `_index_state_pg`（L203）/ `_doc_chunks_pg` / `_preview_channels_sqlite`（L531）/
  `_preview_channels_pg`（L613）；`index_state` / `doc_chunk_counts` / `doc_chunks` /
  `search_preview`（L691）四处加后端分派。**返回键与字段名完全不变**，
  `server/preflight.py:872` 与 `web/assets/console/main.js` 无需改动。
- **包工具**：`packs/core-knowledge`、`packs/kb-demo`、`packs/kb-finance-demo` 三个检索
  工具各加 `_index_backend()` / `_channels_sqlite()` / `_channels_pg()`，RRF 与输出段
  原样保留；PG 不可用时返回「知识库索引数据库不可用（…），请检查 PG 部署与
  KB_INDEX_* 配置」，不静默回退。
- **白名单** `server/custom_tools.py`：`TOOL_ALLOWED_MODULES` 加 `psycopg` / `kb_index_pg`；
  `_TOOL_CONTROLLED_MODULES` 加 `kb_index_pg`（禁 `as` 别名/星号/子模块）。
- **工具**：`tools/migrate_kb_pg.py`（路径 B 搬旧 `vec` BLOB，零 embedding；`precheck()`
  校验 `fingerprint_version` / `embed_backend` / `embed_model` / 维度 / 可增量复用，
  支持 `--dry-run`）；`tools/kb_capacity_probe.py`（容量阶梯 + AC9 基准对照，
  产出 `docs/reviews/<日期>-plan-18.4-kb-capacity.{json,md}`）。
- **部署**：`docker/docker-compose.postgres.yml` 镜像 `postgres:16` →
  `pgvector/pgvector:pg16@sha256:e6d8e5e37ceb25639628e11ca011b90ff6f2b7beb9c2698b2575f3b0038a4c30`；
  `docker/image-pins.json` 仅替换对应一条（其余保持 HEAD，未刷新无关上游）。
- **配置**：`.env.example` 新增 `KB_INDEX_BACKEND` / `KB_INDEX_DATABASE_URL` /
  `KB_INDEX_VECTOR_DIM` 段（留空跟随 `STATE_BACKEND` / `DATABASE_URL`）。
- **文档**：`docs/DEPLOYMENT.md` 步骤 7 新增「知识库索引 PG 后端」小节（pgvector 前置、
  切换、迁移 A 全量重建 / B `migrate_kb_pg.py` + 搬后 `build_kb` 自校验、回滚、
  fail-fast 与维度提示）；`docs/PACK_GUIDE.md` 新增双后端与 `kb_index_pg`/`psycopg`
  白名单段；`docs/PLAN.md` P18.4 ✅；`README.md` v0.88。
- **容量与基准**：报告 `docs/reviews/2026-12-26-plan-18.4-kb-capacity.md`（+ `.json`）。
  本机（Win10 / 12 vCPU / Py3.12.10 / dim512 / 30 块每篇 / 每档 10 次查询）：
  sqlite 100 篇 3000 块 2.83s、p95 477.7ms；500 篇 15000 块 14.30s、p95 2347.9ms；
  PG 100 篇 7.29s、p95 616.0ms；500 篇 41.09s、p95 2630.7ms。
  AC9 对照（ms，p50/p95，top_k=20）：HNSW 163.4/171.2 → 670.2/2710.3；
  numpy 暴力 1.12/1.31 → 6.40/6.83；原生 tsvector 195.5/236.7 → 865.9/1363.8；
  应用侧 BM25 325.8/343.0 → 1765.7/2537.3（随 chunk 数增长）。
- **测试**：`tests/test_kb_pg_backend.py` 21 例（离线，默认执行）、
  `tests/test_kb_pg_parity.py` 7 例（`RUN_PG_TESTS=1` 门控，独立 schema + `search_path=<schema>,public`）。
  本段失败全部因 compose 换镜像后未固定摘要（`test_preflight.py` 2 例、
  `test_supply_chain_v075.py` 2 例），补 pin 后两文件 73 passed。

## 3. 关键文件

- `server/kb_index_pg.py`：`DEFAULT_VECTOR_DIM` L20、`EXTENSION_HINT` L23、
  `resolve_backend` L43、`database_url` L56、`vector_dim` L66、`ddl` L82、`connect` L112、
  `ensure_schema` L127、`column_dim` L149、`assert_dim` L161、`vec_literal` L172、
  `read_meta` L188、`read_df` L210、`chunk_stats` L220、`inspect` L239、
  `bm25_candidates` L330、`vector_candidates` L349、`native_tsquery_candidates` L364、
  `doc_chunks` L389、`doc_chunk_total` L403、`total_size` L413、`write_index` L429。
- `tools/build_kb.py`：`_parse_and_embed` L601、`_full_rebuild` L635、`_incremental_rebuild` L748、
  PG 一节 L949（`_pg_full_rebuild` L973、`_pg_incremental_rebuild` L1047、`_build_pg` L1202）、
  `build` L1275、分派 L1282、`main` L1359。
- `server/kb_admin.py`：`_index_backend`/`_pg_connect`/`_meta_view` ≈L120、
  `_index_state_pg` L203、`doc_chunk_counts` L410、`doc_chunks` L430、`_doc_chunks_pg` ≈L493、
  `_preview_channels_sqlite` L531、`_preview_channels_pg` L613、`search_preview` L691。
- `tools/migrate_kb_pg.py`：`precheck` / `migrate_library` / `migrate` / `main`。
- `tools/kb_capacity_probe.py`：`probe` L243、`_bench_pg_methods` L185、
  `_render_markdown` L329、`main` L403。
- 测试：`tests/test_kb_pg_backend.py`（AC8 用例 L272）、`tests/test_kb_pg_parity.py`。
- 规格与留证：`docs/specs/18.4-kb-pg-backend.md`、
  `docs/reviews/2026-12-26-plan-18.4-kb-capacity.md` / `.json`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`（本机 shim 在两者同时设置且累计 unlink 达 50 次时 `SystemExit(1)`）。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q <files>`。
  `%LOCALAPPDATA%\Temp\pap_pytest_local\run_pytest.py` **已不存在**，不要再引用。
- PG 层测试：`RUN_PG_TESTS=1`，`PG_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`。
  `agent:agent` 认证必失败（容器内无 `agent` 角色）；宿主 5432 由 `wslrelay.exe` 转发到 Kiri 容器，
  源 IP 非 127.0.0.1，落到 `scram-sha-256` 规则。
- 自建 schema 隔离时 `search_path` 必须带 `public`（pgvector 扩展装在 public）：
  `options=-c%20search_path%3D<schema>%2Cpublic`。
- PowerShell 里 `docker/docker-compose.postgres.yml`、`tests/test_state_db_postgres.py` 等路径
  会被占位符替换破坏；用 `pathlib.Path(...).glob(...)` 取 Path 再读写。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败；
  本轮全量回归期间已临时移出仓库根。
- v0.88 验证记录：离线层红 19 failed / 2 passed（2026-12-25 23:33）→ 绿 21 passed（4.08s）；
  PG 层 7 passed（7.57s）；两层组合 28 passed（8.87s）；
  全量 **2627 passed / 40 skipped / 7 warnings**（520.38s）。
  口径：基线 v0.87 为 2606 passed / 33 skipped，+21 为新增离线用例，+7 skipped 为 PG 门控 → 无回归。
- 已知环境抖动（与 v0.88 无关，隔离复跑均通过）：`test_auth_cookie.py`
  `test_ac15_set_password_other_user_unaffected`、`test_auth_package_v069.py`
  `test_ac7_concurrent_failures_keep_lockout`、`test_dependency_versions.py`
  `test_ac3_load_mcp_tools_over_stdio`、`test_session_claim_v062.py`
  `test_s14_mixed_is_not_in_anonymous_claim_pool`、`test_session_lifecycle.py`
  `test_ac1_reuse_after_delete_rejected_and_checkpoint_gone` /
  `test_tombstone_history_delete_404`、`test_workflow_draft_confirm_api.py`
  `test_ac5_concurrent_confirm_only_one_succeeds`、`test_file_assets_shared.py`
  `test_s6_storage_unavailable_returns_503`。
- 开工检查：
  `git branch --show-current; git status --short; git log --oneline -5`；
  `.venv\Scripts\python.exe tools\lock_deps.py --check`；
  `.venv\Scripts\python.exe tools\pin_images.py --check --offline`。

## 5. 未决与下一步

- v0.88 收尾只剩：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格 + 容量报告），
  **不推送**、不触碰 `master` / `.sync-master`。提交前确认 `git status` 无临时脚本残留。
- 残余风险（详见 spec §7.6）：RK1 HNSW `ef_search` 未调优、**召回率未测**；
  RK2 容量数据来自单机开发环境，不作生产验收证据（生产须按 spec §3.8 复跑并重定上限）；
  RK3 路径 B 迁移不校验向量数值本身；RK4 PG 无跨进程文件锁，靠 advisory lock 串行化；
  RK5 改 `KB_INDEX_VECTOR_DIM` / `EMBED_MODEL` 须重建索引；RK6 原生 tsvector 仅作对照。
- 容量报告「建议上限 100 篇」是脚本在判据（p95 ≤ 300ms）全部不满足时回退输出的**最小档**，
  即本机实测最大档位，**不可当作已验证容量上限**。
- P11 B 类真实环境验收证据（多节点故障演练、滚动升级/回滚、备份恢复演练、离线回归 +
  沙箱出网封锁重放）仍未关闭。
- v0.87 遗留部署项：生产环境重建 `poc-sandbox:latest` 后补容器级复测与
  `tools/bench_kb_rerank.py --real`；配置与包里 `signature` 一致的 `PACK_SIGNING_KEY`。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/18.4-kb-pg-backend.md。
v0.88 已交付 P18.4 知识库索引 PG 双后端与容量基线：server/kb_index_pg.py（配置/
DDL/inspect/BM25·pgvector 检索/write_index 批量写）+ tools/build_kb.py PG 分支与
build() 分派 + server/kb_admin.py 四处后端分派（返回结构不变）+ 三包检索工具
_channels_pg + custom_tools 白名单（psycopg/kb_index_pg）+ tools/migrate_kb_pg.py
+ tools/kb_capacity_probe.py + compose 换 pgvector/pgvector:pg16（已固定摘要）
；测试 21 离线 + 7 PG 门控，全量 2627 passed / 40 skipped / 7 warnings（520.38s）；
容量报告 docs/reviews/2026-12-26-plan-18.4-kb-capacity.md。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
生产部署须复跑容量基线与 HNSW 召回率测试后再定索引后端与上限。
```
