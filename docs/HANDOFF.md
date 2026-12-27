# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 当前工作版本：**v0.97**（2026-12-27），版本化评测对比与发布回归门禁（PLAN 21.2，规格
  `docs/specs/21.2-eval-regression-gate.md` v1.0，Q1–Q4 全按推荐 A 已批准）。
- 上一版 **v0.96**（PLAN 21.1 Agent 离线评测）已本地提交 `local/domain-packs`（commit `d9cf4bf`）；
  更早版本 **v0.95**（20.1 生成式卡片）、**v0.94**（P19.6 权限与检索质量闭环）、**v0.93**（19.5 离线模型）、
  **v0.92**（19.4 OCR/xlsx）、**v0.90**（19.2 统一授权）、**v0.84**（17.3 调度失败告警）明细见 `README.md` 与 git。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- 提交约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master。
  本项 v0.97 改动**尚未 git commit**（用户仅授权 v0.96 先本地提交再进入 21.2）。
- `master`（`.sync-master` worktree）：未触碰；`.sync-master` 目录仍在本地（会让
  `tests/test_kb_rerank.py` 共享模块单源用例假失败，全量回归时临时移出仓库根再移回）。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.97（PLAN 21.2 版本对比与回归门禁）

- `eval_agent_tasks.py`：报告新增 `metadata` 指纹（`git_commit` 短 12 位含 dirty 标记、`app_version`、
  `model_name`、`prompt_hash`、`tools_hash`（内置工具源码指纹）、`kb_snapshot_hash`、Python/平台版本）；
  新增 `--baseline / --compare-out / --compare-md / --allow-regression / --max-regressions /
  --allow-config-mismatch` 一键对比联动；报告退出码优先保留自身评测门禁（1 配置/schema 错误、2 自身或对比门禁未通过）。
- `tools/compare_agent_eval.py`：纯 JSON 对比 CLI 与库函数，输出逐用例 diff（regressed/fixed/
  still_failing/still_passing/added/removed）、`metrics_delta` 与 `latency_avg_delta_ms`、JSON+Markdown 报告。
- 门禁口径：非安全退化默认 0 容忍（`--max-regressions` 可调），成功率下降或非安全退化需 ≥10 字
  `--allow-regression` 理由显式豁免并记入 `waivers`；`security` 与 `approval` 两类退化及越权/审批硬指标永不豁免；
  `gold_version / mode / model` 不一致默认退出码 1，`--allow-config-mismatch` 仅放行记录 warning；`prompt_hash` 变化仅 warning。
- 基线 `docs/reviews/2026-12-27-plan-21.1-agent-eval-baseline.json` 已用 v0.97 重生成（带 metadata，32/32 全过），
  并输出 `docs/reviews/2026-12-27-plan-21.2-baseline-compare.{json,md}`。
- 测试：`tests/test_eval_regression_gate_v21_2.py` 7 例（红：缺 `build_metadata` 与对比模块 → 实现后全绿）。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`；全量回归 env：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、
  `EMBED_BACKEND=openai`、`EMBED_API_BASE=''`，清空 `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`、`CODEBUDDY_TOOL_CALL_ID`。
- 复现命令：`.venv\Scripts\python.exe tools/eval_agent_tasks.py --baseline docs/reviews/2026-12-27-plan-21.1-agent-eval-baseline.json`
  （约 8–15 秒，退出码 0）。
- 全量 pytest 回归：**2723 passed / 43 skipped / 0 failed**（439.20s，临时将 `.sync-master` 移出仓库根并 finally 移回，已确认原位恢复）。

## 4. 未决与下一步

- 本地提交 v0.97 待用户授权；是否 cherry-pick 到 `master` 待确认（21.1/21.2 无内部监管敏感内容）。
- PLAN 后续：21.3（序号 83，提示词/模型离线对比实验与 19.6 badcase 回放，规模 M）。
- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/21.2-eval-regression-gate.md。
v0.97 已交付 PLAN 21.2：metadata 指纹、compare_agent_eval.py 对比门禁与安全永不豁免、--baseline 一键对比。
下一步：确认本地提交 v0.97，随后可启动 21.3。
```
