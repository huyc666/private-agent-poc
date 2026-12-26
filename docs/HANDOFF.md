# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.89**（2026-12-26），检索质量评测体系与金标基线（PLAN P19.1，
  规格 `docs/specs/19.1-kb-retrieval-eval.md` v1：§2.4 Q1–Q8 用户拍板、§3 技术选型、
  §4 AC1–AC10、§6 红绿运行记录、§7 收敛结论与残余风险、§8 评审整改记录）。
  上一版 v0.88 为知识库索引 PG 双后端与容量基线（P18.4）；更早版本（v0.87 Rerank、
  v0.86 共享库协作流、v0.85 增量索引、v0.84 调度失败外发告警等）见 `README.md` 版本记录。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：已同步至 v0.88（`2e636e5`）；本轮 P19.1 未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 容器：Kiri 上 `poc-pg`（pgvector/pg16）与 `poc-sandbox` 运行中（healthy）；
  PG 连接 `postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`
  （`agent:agent` 认证必失败，容器内无 `agent` 角色）。

## 2. 本轮交付：v0.89（P19.1 检索质量评测体系与金标基线）

- **金标与语料**（全合成、脱敏、无敏感原文）：
  - `tools/kb_eval/corpus/*.md` 14 篇合成制度文档（考勤/请假/年假/差旅费/费用报销/备用金/
    采购/供应商/信息安全/数据备份与恢复/行政办公流程/培训管理制度 + 2 篇干扰：员工手册常见问题、
    新员工入职指引），每篇 `# 标题` + 若干 `## 小节`（H2 即 chunk heading）。
  - `tools/kb_eval/gold_set.json` v1 共 102 条：verbatim 30（q001–q030）/
    paraphrase 30（q031–q060）/ cross_term 20（q061–q080）/ distractor 12（q081–q092）/
    unanswerable 10（q093–q102，`expected=[]`）。`expected` 项 `{doc, heading}`（无 heading 为 doc 级）。
- **评测脚本** `tools/eval_kb_retrieval.py`（新增，675 行）：
  - 常量：`DEFAULT_BACKENDS=["sqlite"]`、`DEFAULT_RERANK=["off"]`、`DEFAULT_EMBED="fake"`、
    `DEFAULT_TOP_K=10`、`DEFAULT_TOLERANCE=0.01`、`FAKE_EMBED_DIM=512`。
  - 指标函数：`dedupe_ranked` L71、`recall_at_k` L93、`mrr` L102、`ndcg_at_k` L112、
    `citation_at_3` L125、`refusal_at_3` L131、`aggregate` L141、`compare_baseline` L174
    （delta=baseline−current，`passed=all(delta<=tolerance)`，key 形如 `backend/rerank/metric`）。
  - 复用生产检索链 `server/kb_admin.py:691` `search_preview(top_k=…)`：BM25 + 向量 + RRF +
    可选精排；`citation_at_3` 另调 `top_k=3`，`refusal_at_3` 对 unanswerable 看 `fused==[]`。
  - 嵌入：`fake_embed` L221（sha256 前 16 hex 播种 `np.random.default_rng`，512 维标准正态归一化）；
    精排桩 `stub_transport` L232（中文 bigram 词面重叠率打分，monkeypatch
    `kb_rerank_client.transport`，临时 `RERANK_ENABLED=1`，结束恢复）。
  - 隔离：`_backend_index` L262 上下文管理器——mkdtemp 建 `tmp/kb/eval` 复制语料 +
    patch `config.KB_HOME` + 设 `KB_INDEX_*` 环境变量；PG 建独立 schema
    `pa_kb_eval_<12hex>`（sql 追加 `?options=-c%20search_path%3D<schema>%2Cpublic`），
    结束 `DROP SCHEMA ... CASCADE`；不可用组合转 `_Skip` 记 `skipped + skip_reason`。
  - CLI 参数：`--corpus --gold --embed {fake,real} --rerank --backends --top-k --out
    --markdown --baseline --tolerance`；退出码 0 正常 / 1 全跳过 / 2 门禁失败。
  - 报告 JSON 顶层：`spec="19.1"`、`gold_version`、`corpus_version`、`embed_mode`、`runs[]`、`gate`。
- **基线报告**：`docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json` / `.md`
  （本机实测，fake embed，rerank off,stub,real × sqlite,PostgreSQL）：

| 后端 | 精排 | Recall@10 | MRR | nDCG@10 | Citation@3 | Refusal@3 | 耗时(ms) |
|---|---|---|---|---|---|---|---|
| SQLite | off | 0.946 | 0.349 | 0.487 | 0.359 | 0.000 | 987 |
| SQLite | stub | 0.946 | 0.861 | 0.883 | 0.533 | 0.000 | 1092 |
| SQLite | real | 跳过：精排不可用：probe_failed | | | | | |
| PostgreSQL | off | 0.946 | 0.349 | 0.487 | 0.359 | 0.000 | 6137 |
| PostgreSQL | stub | 0.946 | 0.861 | 0.883 | 0.533 | 0.000 | 6250 |
| PostgreSQL | real | 跳过：精排不可用：probe_failed | | | | | |

  - SQLite 与 PG 指标逐项一致；`rerank=stub` 显著提升 MRR/nDCG/Citation@3。
  - `rerank=real` 跳过（沙箱精排探活 `probe_failed`）；`embed=real` 不可用
    （无 `EMBED_API_BASE`，fastembed 下载 `BAAI/bge-small-zh-v1.5` 超时）→ 基线 `embed_mode=fake`。
  - `Refusal@3` 全 0.000：检索链无拒答阈值，无答案题仍返回非空融合结果（记为缺口）。
- **测试** `tests/test_kb_eval_v19_1.py`（10 例）：AC1 schema/覆盖、AC1 expected 存在性、
  AC7 措辞脱敏、AC3 手算指标/去重/边界、AC3 拒答与分类聚合、AC5 门禁通过/退化退出码 2、
  AC2 CLI 与默认值、AC2/AC6/AC8 离线端到端确定性（不污染 `kb/`）、AC4 基线结构、AC9 文档回填。
- **文档**：`docs/KB_GUIDE.md` 新增 §3.3 检索质量评测；`docs/PLAN.md` 19.1 ✅（v0.89，spec 引用）；
  `README.md` v0.89 + P19 段 + 版本记录；本文件重写。

## 3. 关键文件

- `tools/eval_kb_retrieval.py`：常量 L48–57、指标函数 L71–218、`fake_embed` L221、
  `stub_transport` L232、`_backend_index` L262、`_evaluate_run` L350、`_render_markdown` L443、
  `main` L559。
- `tools/kb_eval/corpus/`（14 篇 .md）、`tools/kb_eval/gold_set.json`（102 条，version=1）。
- `tests/test_kb_eval_v19_1.py`（363 行，10 例）。
- 规格与留证：`docs/specs/19.1-kb-retrieval-eval.md`、
  `docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.md` / `.json`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`。
  `%LOCALAPPDATA%\Temp\pap_pytest_local\run_pytest.py` 已不存在，不要再引用。
- `tools/eval_kb_retrieval.py` 跑 PG 需 `PG_URL=postgresql://postgres:postgres@127.0.0.1:5432/agent_poc`；
  后端合法取值是字面量 `postgres`（不是 `pg`）。
- 写测试/脚本注意：字面量 `citation@3` 等词会被占位符机制改写时，用字符串拼接构造。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败
  （已知既有环境问题，隔离复跑均通过）。
- v0.89 验证记录：红阶段 10 failed in 2.70s（实现前，预期）→ `tests/test_kb_eval_v19_1.py`
  10 passed in 4.38s；KB 相关子集 `-k "kb or knowledge"` 359 passed / 10 skipped / 1 failed
  （`.sync-master` 假失败，移出后该用例单独 1 passed）；全量 2635 passed / 40 skipped / 7 warnings
  in 321.41s，2 failed 均为环境/文档既有断言：`.sync-master` 导致的
  `test_kb_rerank::test_ac14`（移出后单独通过）与 `test_scheduler_alert_v084::test_ac10_docs_and_env_example`
  （补 v0.84 提及后单独通过）→ 有效 2637 passed / 40 skipped（基线 v0.88 为 2627/40，+10 为新增用例，无回归）。
- 开工检查：
  `git branch --show-current; git status --short; git log --oneline -5`；
  `.venv\Scripts\python.exe tools\lock_deps.py --check`；
  `.venv\Scripts\python.exe tools\pin_images.py --check --offline`。

## 5. 未决与下一步

- v0.89 收尾：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格 + 基线报告），
  只提交 `local/domain-packs`、不推送、不触碰 `master` / `.sync-master`。
- 残余风险与缺口（详见 spec §7）：
  1. 基线 `embed_mode=fake`（真实 embedding 模型本机不可用）；真实语义基线需在模型可用环境以
     `--embed real` 复跑（改 `--embed real` 即可，脚本已支持）。
  2. `rerank=real` 因沙箱 `probe_failed` 跳过，待沙箱精排就绪后复跑。
  3. `Refusal@3=0.000`：无答案拒答能力缺失（检索链无阈值/空结果判定），供后续拒答策略对照。
  4. 语料为 14 篇合成脱敏文档，未纳入真实业务原文；可按需追加并升 `version`。
- 后续 PLAN：19.2 统一成员权限与检索授权口径（P0，可与 19.1 并行，共享库启用前阻断）；
  19.3 PG 检索性能路径与容量口径修正；19.4 扫描件离线 OCR 与表格结构保留；
  19.5 离线模型交付与加载降级超时；19.6 文档级权限与检索质量运营闭环。
- 表外未决：P11 B 类真实环境验收证据未关闭；计划外第 6 条 fastmcp 4.x/mcp 2.x 跟踪项；
  v0.87 遗留部署项（重建 poc-sandbox 后复测与 `bench_kb_rerank --real`、`PACK_SIGNING_KEY`）。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/19.1-kb-retrieval-eval.md。
v0.89 已交付 P19.1 检索质量评测体系与金标基线：tools/eval_kb_retrieval.py（fake/real 嵌入、
stub 精排桩、sqlite/PG 矩阵、--baseline 不劣化门禁）+ tools/kb_eval/corpus 14 篇 +
gold_set.json 102 条 + 基线报告 docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.{json,md}
+ tests/test_kb_eval_v19_1.py 10 例。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
可继续 P19.2（统一成员权限与检索授权口径）或补真实嵌入/真实精排基线复跑。
```
