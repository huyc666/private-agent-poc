# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.91**（2026-12-26），PG 检索性能路径与容量口径修正（PLAN P19.3，规格
  `docs/specs/19.3-kb-pg-perf.md`：§2.4 Q1–Q8 用户拍板、§3 设计、§4 AC1–AC10、
  §5 红测试清单、§6 红运行记录、§7 收敛结论、§8 评审整改记录 CR-01–CR-06）。
  上一版 v0.90 为统一成员权限与检索授权口径（P19.2），v0.89 为检索质量评测体系与金标基线
  （P19.1），v0.88 为知识库索引 PG 双后端与容量基线（P18.4），v0.84 为调度失败外发告警等
  （更早版本见 `README.md` 版本记录）。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：已同步至 v0.88（`2e636e5`）；v0.89/v0.90/v0.91 均未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 容器：Kiri 上 `poc-pg`（pgvector/pg16）与 `poc-sandbox` 运行中（healthy）；
  PG 连接 `postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`
  （`agent:agent` 认证必失败，容器内无 `agent` 角色）。

## 2. 本轮交付：v0.91（P19.3 PG 检索性能路径与容量口径修正）

- **BM25 物化倒排与 SQL 打分** `server/kb_index_pg.py`：
  - `INDEX_FORMAT = "2"`；DDL 新增 `kb_postings(kb, term, chunk_id, w, PRIMARY KEY (kb, term, chunk_id))`。
  - `write_index`：full 模式先清 `kb_postings`；增量模式先按 `removed_docs ∪ 新块所属文档`
    关联旧 `kb_chunks` 删除 postings，再删旧 chunks/fingerprints；chunk 插入改为
    `INSERT ... RETURNING id` 批量回传 id；按 `w = tf*(k1+1)/(tf+k1*(1-b+b*dl/avgdl))`
    生成 postings 并以 `unnest` 批量写入；meta 强制写入 `index_format="2"`；提交后执行
    `ANALYZE kb_chunks` / `ANALYZE kb_postings`（失败回滚忽略）。
  - `bm25_scores(conn, kb, terms, idf, limit)`：`kb_postings` 按 `chunk_id` 聚合
    `SUM((idf_jsonb ->> term)::float8 * w)`，`ORDER BY score DESC, chunk_id LIMIT N` 后
    仅回表取 top-N `kb_chunks`；保留旧 `bm25_candidates` 供旧索引兼容。
  - `inspect()`：`kb_postings` 不存在或 `meta.index_format != "2"` → `reusable=False`、
    `reason="index_format_mismatch"`，`build_kb` 自动走全量重建；`total_size()` 计入
    `kb_postings`（五表）。
- **HNSW 检索路径与 ef_search** `server/kb_index_pg.py`：
  - `vector_candidates` SQL 去掉 `vec::text` 回传与 `ORDER BY ..., id`，只回传 id/doc/
    heading/content/anchor/distance，触发 `idx_kb_chunks_vec` 索引扫描。
  - 新增 `DEFAULT_HNSW_EF_SEARCH = 100`、`HNSW_EF_SEARCH_DEFAULT` 别名、`hnsw_ef_search()`
    （读 `KB_INDEX_HNSW_EF_SEARCH`，非正整数抛 `KbIndexConfigError`）、
    `set_hnsw_ef_search(conn, value)`（拒绝 bool/≤0，`set_config('hnsw.ef_search', ..., false)` +
    commit）；`connect()` 建连后立即设置并区分 `KbIndexConfigError` / `KbIndexUnavailable`。
- **检索侧与包工具**：`server/kb_admin.py::_preview_channels_pg` 预计算 idf，
  `meta.index_format == "2"` 走 `bm25_scores`，否则回退旧 `bm25_candidates` + Python 打分；
  `packs/core-knowledge/tools/search_common_knowledge.py`、
  `packs/kb-demo/tools/search_hr_knowledge.py`、
  `packs/kb-finance-demo/tools/search_finance_knowledge.py` 的 `_channels_pg` 同比分派
  （仍自包含不 import server）。
- **容量探针** `tools/kb_capacity_probe.py`：
  - `_PG_TABLES` 加 `kb_postings`；`_synth_docs` 正文加入文档序号使块文本/伪向量唯一（CR-01）。
  - `_bench_pg_methods` 新增 `sql_bm25`（df/idf 计时 + `bm25_scores`）与 `hnsw_recall`
    （ef 40/100/200，对同库 numpy 暴力 top-20 真值测 Recall@20）；`_recall_at_k`。
  - `--label`（默认 18.4；19.3 输出 `2026-12-26-plan-19.3-kb-capacity.{json,md}`）、
    `--ef-search`（默认 `40,100,200`）；自动读 18.4 报告作对照；payload 加 `label`。
  - `_suggest` 全档不达标返回 `None`；Markdown 含「无达标档位」、相对 18.4 对照、选型结论；
    文案按后端区分（SQLite「评估切换 PG 后端」，PG「扩容实例、拆分知识库或升级硬件」），
    不出现「改用 PG 后端」。
- **配置与文档**：`.env.example` 增加 `# KB_INDEX_HNSW_EF_SEARCH=100` 并更新 PG BM25 说明；
  `docs/DEPLOYMENT.md` 步骤 7 增 ef_search、旧索引重建、五表清理；
  `docs/KB_GUIDE.md` 顶部适用版本 v0.91、新增 §3.4、更新 §7.4 规模基线；`docs/PLAN.md` 19.3 行
  加 ✅ 与 spec；`README.md` v0.91 + P19 段 + 版本记录。
- **实测与报告** `docs/reviews/2026-12-26-plan-19.3-kb-capacity.{json,md}`
  （12 vCPU / Windows / dim512 / 30 块每篇 / 20 查询）：
  - PG 查询 p95：100/300/500 篇 = **148.7 / 80.7 / 71.7 ms**（18.4 基线 616.0 / 1925.9 /
    2630.7 ms），三档均 ≤300ms；SQLite = 231.0 / 757.4 / 4274.5 ms。建议上限：PG **500 篇**、
    SQLite **100 篇**。
  - PG 基准 15000 块：SQL BM25 p50/p95 30.05/41.82ms vs 旧应用侧 942.59/1000.69ms；
    HNSW 46.87/51.1ms；numpy 暴力 2.34/2.69ms；原生 tsvector 237.94/271.67ms（仅对照）。
  - HNSW Recall@20：3000 块 ef 40/100/200 均 0.985；9000 块 0.6225/0.8675/0.995；
    15000 块 0.3400/0.6000/0.8575（伪随机向量口径，报告已注明）。
- **质量门禁**：`eval_kb_retrieval.py --embed fake --backends sqlite,postgres
  --rerank off,stub,real --baseline docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json`
  → 门禁通过 exit 0；SQLite 与 PG 指标逐项一致（off：recall 0.946 / MRR 0.349 / nDCG 0.487 /
  citation 0.359；stub：MRR 0.861 / nDCG 0.883 / citation 0.533）；real 精排两后端 skipped
  （`probe_failed`）。
- **测试**：新增 `tests/test_kb_pg_perf_v19_3.py` 12 例（AC1–AC9 + 离线/ PG 集成；红 12 failed
  → 绿 12 passed）；既有 `test_kb_pg_backend.py` / `test_kb_pg_parity.py` /
  `test_kb_eval_v19_1.py` 与新测试合集 49 passed。

## 3. 关键文件（v0.91）

- `server/kb_index_pg.py`：`INDEX_FORMAT`、`hnsw_ef_search`、`set_hnsw_ef_search`、`kb_postings`
  DDL、`bm25_scores`、`vector_candidates`、`write_index`、`inspect`。
- `server/kb_admin.py`：`_preview_channels_pg` 按 `index_format` 分派。
- `packs/*/tools/search_*_knowledge.py`（core-knowledge / kb-demo / kb-finance-demo）：`_channels_pg`。
- `tools/kb_capacity_probe.py`：`sql_bm25`、`hnsw_recall`、`--label`、`--ef-search`、`_suggest`、`_render_markdown`。
- `tests/test_kb_pg_perf_v19_3.py`、`docs/specs/19.3-kb-pg-perf.md`、
  `docs/reviews/2026-12-26-plan-19.3-kb-capacity.{json,md}`。
- 沿用资产：`tools/eval_kb_retrieval.py`、`tools/kb_eval/`、
  `docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.{json,md}`、
  `docs/reviews/2026-12-26-plan-18.4-kb-capacity.{json,md}`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`。
- PG 集成测试：`RUN_PG_TESTS=1`、`PG_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`；
  后端合法取值是字面量 `postgres`（不是 `pg`）。
- 写测试/脚本注意：字面量 `citation@3` 等词会被占位符机制改写时，用字符串拼接构造。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败
  （已知既有环境问题，移出 `.sync-master` 后隔离复跑通过，跑完须移回原位）。
- 本机系统日期已到 2026-12-27，而项目版本日期/规格产物约定为 2026-12-26；容量探针生成后
  已将报告改名为约定文件名 `2026-12-26-plan-19.3-kb-capacity.{json,md}`，报告内保留实际
  生成时间。
- v0.91 验证记录：
  - 红阶段：`test_kb_pg_perf_v19_3.py` → `12 failed in 11.29s`（spec §6）。
  - 绿阶段：专项 `12 passed`；与既有 PG/评测测试合集 `49 passed in 14.12s`。
  - 质量门禁：19.1 基线对比 exit 0（SQLite/PG 指标一致；spec §7、报告「质量门禁复核」）。
  - 全量回归：`.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q` → **2661 passed,
    43 skipped, 7 warnings in 418.57s**（未设 `RUN_PG_TESTS`，19.3 的 3 个 PG 集成用例跳过；
    另设 `RUN_PG_TESTS=1` 跑 19.3 专项为 12 passed，故有效合计 **2664 passed / 40 skipped**；
    基线 v0.90 为 2652 passed / 40 skipped，新增 12 例）。

## 5. 未决与下一步

- v0.91 收尾：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格 + 报告），
  只提交 local/domain-packs、不推送、不触碰 `master` / `.sync-master`。
- P19 后续（`docs/PLAN.md`）：19.4 扫描件离线 OCR 与表格结构保留；19.5 离线模型交付与
  加载降级超时；19.6 文档级权限与检索质量运营闭环（依赖 19.1/19.2，最后做）。
  用户已要求依次推进 19.3 → 19.4 → 19.5，每项仍走 spec-first。
- 19.3 遗留/注意：容量探针使用伪随机向量，真实 embedding 下 HNSW Recall 需接真实模型复测；
  19.1 基线中 `rerank=real`（`probe_failed`）与真实嵌入仍不可用、`Refusal@3=0.000` 为既有
  缺口；SQLite 500 篇 p95 波动较大（p50 1124.7ms，p95 4274.5ms），报告如实保留。
- 表外未决：P11 B 类真实环境验收证据未关闭；计划外第 6 条 fastmcp 4.x/mcp 2.x 跟踪项；
  v0.87 遗留部署项（重建 poc-sandbox 后复测与 `bench_kb_rerank --real`、`PACK_SIGNING_KEY`）。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/19.3-kb-pg-perf.md。
v0.91 已交付 P19.3：server/kb_index_pg.py（kb_postings + bm25_scores + HNSW ef_search）+
server/kb_admin.py / 三包工具按 index_format 分派 + tools/kb_capacity_probe.py
（sql_bm25/hnsw_recall/label/ef_search）+ tests/test_kb_pg_perf_v19_3.py 12 例 + 文档/报告回填。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
随后按用户要求继续 P19.4（扫描件离线 OCR 与表格结构保留）。
```
