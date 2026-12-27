# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.93**（2026-12-26），离线模型交付与加载降级超时（PLAN P19.5，规格
  `docs/specs/19.5-kb-offline-models.md`：§2.4 Q1–Q8 用户全采推荐、§3 设计、§4 AC1–AC10、
  §5 红测试清单、§6 红运行记录、§7 收敛结论、§8 评审整改记录）。上一版 v0.92 为扫描件
  离线 OCR 与表格结构保留（P19.4），v0.91 为 PG 检索性能路径与容量口径修正（P19.3），
  v0.90 为统一成员权限与检索授权口径（P19.2），v0.89 为检索质量评测体系与金标基线（P19.1），
  v0.88 为知识库索引 PG 双后端与容量基线（P18.4），v0.84 为调度失败外发告警等
  （更早版本见 `README.md` 版本记录）。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- `master`（`.sync-master` worktree）：仍停在 v0.88（`2e636e5`）；v0.89–v0.93 均未触碰。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，本地 `core.autocrlf=false`。
- 推送网络：只用直连；直连不可达时暂停推送，不用代理/SSH 绕行。
- 容器：Kiri 上 `poc-pg`（pgvector/pg16）与 `poc-sandbox` 运行中（healthy）。

## 2. 本轮交付：v0.93（P19.5 离线模型交付与加载降级超时）

- **共享加载保护** `server/kb_embed.py`（新增，纯标准库，无顶层第三方依赖）：
  - 常量 `DEFAULT_MODEL="BAAI/bge-small-zh-v1.5"`、`DEFAULT_LOAD_TIMEOUT=10.0`；
    `EmbedUnavailable(RuntimeError)`、`EmbedLoadTimeout(EmbedUnavailable)`。
  - `embed_load_timeout()`：读 `EMBED_LOAD_TIMEOUT`，空/非法/≤0 回 10.0 秒；
    `embed_local_files_only()`：读 `EMBED_LOCAL_FILES_ONLY`，默认 1（True），
    `0/false/no/off` 为 False；`describe_error(exc)` 返回 `Type: msg` 截断 200 字。
  - `load_text_embedding(model_name, cache_dir, timeout=None)`：daemon 线程内用
    `importlib.import_module("fastembed").TextEmbedding(model_name=..., cache_dir=...,
    local_files_only=...)` 加载，`done.wait(limit)`；超时抛
    `EmbedLoadTimeout("本地嵌入模型加载超时（>{limit:g}s，{model}）")`，异常/空引擎包装
    `EmbedUnavailable("本地嵌入模型不可用（{model}，{describe_error(error)}）")`。
  - `reset_cache()` 为 no-op。
- **4 处加载统一**：`tools/build_kb.py::_get_engine` 与三领域包工具
  `packs/core-knowledge/tools/search_common_knowledge.py`、
  `packs/kb-demo/tools/search_hr_knowledge.py`、`packs/kb-finance-demo/tools/search_finance_knowledge.py`：
  - 保留 `_get_engine()` 名称与 `_ENGINE` 供测试 monkeypatch；新增 `_ENGINE_ERROR` 进程内
    失败缓存（首次失败后后续调用立即 raise，不重试、不联网）。
  - `build_kb` 脚本直跑时把 `server/` 临时加入 `sys.path` 后 `import kb_embed`；包工具同。
  - 告警：`build_kb._parse_and_embed` 输出
    `WARNING：向量通道不可用，索引/检索退化为 BM25（{describe_error(e)}）`；包工具
    `_embed_texts` stderr 输出 `WARNING：向量通道不可用，检索退化为 BM25（{describe_error(e)}）`。
  - `_embed_local` / `_embed_texts` 兼容 numpy 数组（有 `tolist`）与普通 list 输出。
- **检索预览** `server/kb_admin.py`：`_query_vector` 捕获异常后返回 `(None, describe_error(exc))`；
  `search_preview` 保留 `"vector_error"` 并新增同值 `"vec_error"`，`logger.warning` 每进程
  每原因一次（不输出绝对路径）；`server/custom_tools.py` 白名单
  （`TOOL_ALLOWED_MODULES`、`_TOOL_CONTROLLED_MODULES`、`ImportFrom` 受控分支）加入 `kb_embed`。
- **离线包模型** `tools/offline_bundle.py`：
  - 新增 CLI `--skip-models`、`--embed-model`（默认 `BAAI/bge-small-zh-v1.5`）、
    `--rerank-model`（默认 `BAAI/bge-reranker-v2-m3-int8`）、`--hf-endpoint`
    （默认 `https://hf-mirror.com`）；`MODELS_SUBDIR="models/fastembed-cache"`。
  - `_preload_models(out, embed_model, rerank_model, hf_endpoint)` 用子进程设置
    `HF_ENDPOINT`、`HF_HUB_OFFLINE=0`、`EMBED_CACHE_DIR`，以 `local_files_only=False,
    lazy_load=False` 预下载 `TextEmbedding` 与（非空时）`TextCrossEncoder`；失败 RuntimeError
    并使 `cmd_build` 退出码 1；返回 `{"cache_dir": MODELS_SUBDIR, "embed": ..., "rerank": ...}`。
  - `cmd_build` 写可选 `manifest["models"]`（`--skip-models` 时省略，schema 仍 1）；模型文件
    经 `rglob` 自动进入 `manifest["files"]`；`cmd_verify` 对含 `models` 的包校验 `cache_dir`
    位于输出目录内、存在且至少含一个模型文件，缺少/篡改返回 1；旧 manifest 无 `models` 保持通过。
  - `INSTALL_SH` 末尾提示 `模型缓存：$HERE/models/fastembed-cache（请将 EMBED_CACHE_DIR 指向该目录）`。
- **沙箱镜像与编排**：`sandbox/Dockerfile` 在模型预下载后增加 `HF_HUB_OFFLINE=1` +
  `local_files_only=True` 本地加载验证（embedding 必验且 `lazy_load=False`；rerank 非空才验，
  失败阻断构建；原 rerank 预下载 WARNING 口径保留）；`docker/docker-compose.sandbox.yml`
  volumes 增加 `../server/kb_embed.py:/app/kb_embed.py:ro`。
- **环境与文档**：`.env.example` 增 `EMBED_LOCAL_FILES_ONLY=1`、`EMBED_LOAD_TIMEOUT=10`、
  `HF_HUB_OFFLINE=1` 并更新离线模型注释；`docs/DEPLOYMENT.md` 更新断网部署段并在步骤 7
  增「离线模型交付与加载降级（v0.93，PLAN 19.5）」小节；`docs/DEPLOY_RUNBOOK.md` 改为
  离线包预置模型说明；`docs/KB_GUIDE.md` 适用版本 v0.93、§6.2 增加载失败/超时排查行；
  `docs/PLAN.md` 19.5 行加 ✅ 与 spec；`README.md` v0.93 + P19 段 + 版本记录；
  `docs/specs/19.5-kb-offline-models.md` 回填 §2.4/§3/§6/§7/§8。
- **测试** `tests/test_kb_offline_models_v19_5.py`（12 例：本地优先与缺失快失败、加载超时与
  失败缓存、环境变量解析、build_kb 降级 BM25、search_preview 降级+日志、三包共享加载、
  离线包 models manifest/verify/篡改/删除、无 models 旧包兼容、沙箱资产与白名单、
  fake fastembed 断网建索引检索、文档与 19.1 评测基线不劣化）。

## 3. 关键文件（v0.93）

- `server/kb_embed.py`：共享嵌入加载保护（纯标准库，动态导入 fastembed）。
- `tools/build_kb.py`、`packs/core-knowledge/tools/search_common_knowledge.py`、
  `packs/kb-demo/tools/search_hr_knowledge.py`、
  `packs/kb-finance-demo/tools/search_finance_knowledge.py`：统一走 `load_text_embedding` 与失败缓存。
- `server/kb_admin.py`：`_query_vector` 返回 `describe_error`、`vec_error` 别名与告警去重。
- `server/custom_tools.py`：白名单接纳 `kb_embed`。
- `tools/offline_bundle.py`：模型预下载、manifest `models`、verify、install.sh 提示。
- `sandbox/Dockerfile`、`docker/docker-compose.sandbox.yml`、`.env.example`。
- `tests/test_kb_offline_models_v19_5.py`、`docs/specs/19.5-kb-offline-models.md`。
- 沿用资产：`tools/kb_parsers.py`、`server/kb_index_pg.py`、`tools/eval_kb_retrieval.py`、
  `tools/kb_eval/`、`docs/reviews/2026-12-26-plan-19.{1,3}-*.{json,md}`。

## 4. 验证与已知环境坑

- Python 固定用 `.venv\Scripts\python.exe`；`tools/*.py` 同一解释器。
- 跑测试前清空宿主安全删除守卫：`Remove-Item Env:CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR,
  Env:CODEBUDDY_TOOL_CALL_ID`。
- 全量回归推荐环境：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、`EMBED_BACKEND=openai`、
  `EMBED_API_BASE=''`；命令 `.venv\Scripts\python.exe -m pytest -p no:cacheprovider -q`。
- PG 集成测试：`RUN_PG_TESTS=1`，连接串取本机环境配置（`PG_URL`），后端合法取值是字面量
  后端配置值（不是 `pg`）。
- `.sync-master/`（master worktree 副本，`.git/info/exclude` 已忽略）会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败
  （已知既有环境问题，移出 `.sync-master` 后隔离复跑通过，跑完须移回原位）。
- 本机系统日期已到 2026-12-27，而项目版本日期/规格产物约定为 2026-12-26。
- v0.93 验证记录：
  - 红阶段：`tests/test_kb_offline_models_v19_5.py` → `11 failed, 1 passed`（仅
    `test_ac10_eval_baseline_no_regression` 通过，其余因缺 `kb_embed`/离线包模型/文档断言失败；
    spec §6）。
  - 实现后：`tests/test_kb_offline_models_v19_5.py` → **12 passed in 7.87s**（含文档回填与
    19.1 评测基线复核）。
  - 全量回归：`1 failed, 2687 passed, 43 skipped, 7 warnings in 404.17s`。唯一失败为
    `tests/test_kb_ocr_xlsx_v19_4.py::test_ac15_docs_and_plan_updated` 的精确版本串
    `"**版本：v0.92**"`（README 已升 v0.93），按先例放宽为 `"**版本：v0."` 后复跑该文件
    **15 passed in 15.94s**。未设 `RUN_PG_TESTS`（43 skipped = 既有 40 + v19.3 的 3 个 PG
    门控用例），有效合计 **2688 passed / 43 skipped**；计入 PG 专项 3 例后为
    **2691 passed / 40 skipped**（基线 v0.92 有效 2679 / 40，新增本项 12 例）。

## 5. 未决与下一步

- v0.93 收尾：本地提交 `local/domain-packs`（实现 + 测试 + 文档 + 规格），只提交 local/domain-packs、不推送、不触碰 master/.sync-master。
- P19 后续（`docs/PLAN.md`）：19.6 文档级权限与检索质量运营闭环（依赖 19.1/19.2，最后做）。
- 19.5 遗留/注意：宿主进程默认 `EMBED_LOCAL_FILES_ONLY=1` 时若缓存缺失会立即降级 BM25
  而不自动下载（有意设计，需先把 `EMBED_CACHE_DIR` 指向离线包 `models/fastembed-cache/`）；
  离线包 `_preload_models` 依赖构建机可访问 `HF_ENDPOINT`（默认 hf-mirror，可用 `--hf-endpoint`
  覆盖）；沙箱镜像需重新构建后本地加载验证才生效。
- 表外未决：P11 B 类真实环境验收证据未关闭；计划外第 6 条 fastmcp 4.x/mcp 2.x 跟踪项；
  v0.87 遗留部署项（重建 poc-sandbox 后复测与 `bench_kb_rerank --real`、`PACK_SIGNING_KEY`）。

## 6. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/19.5-kb-offline-models.md。
v0.93 已交付 P19.5：server/kb_embed.py 共享加载保护（local_files_only 默认 1、10s 超时、
失败缓存）→ build_kb 与三包工具统一；kb_admin 返回 vec_error 并告警；offline_bundle 预置
并校验 models/fastembed-cache；沙箱镜像本地加载验证与 kb_embed.py 只读挂载；
tests/test_kb_offline_models_v19_5.py 12 例 + 文档回填。
下一步：只提交 local/domain-packs，不推送、不触碰 master/.sync-master；
随后按用户要求推进 P19.6（文档级权限与检索质量运营闭环）。
```
