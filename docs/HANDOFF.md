# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 当前工作版本：**v0.98**（2026-12-27），提示词/模型离线对比实验与 badcase 回放（PLAN 21.3，规格
  `docs/specs/21.3-prompt-experiment-badcase.md` v1.0，Q1–Q5 全按推荐 A 批准 + 要求模型环节用 `.env` 真实模型实跑）。
- 已提交历史：**v0.97**（PLAN 21.2 对比门禁，commit `e36541c`）、**v0.96**（PLAN 21.1 Agent 离线评测，commit `d9cf4bf`）；
  更早 **v0.95**（20.1 生成式卡片）、**v0.94**（P19.6 权限与检索质量闭环）、**v0.93**（19.5 离线模型）、
  **v0.92**（19.4 OCR/xlsx）、**v0.90**（19.2 统一授权）、**v0.84**（17.3 调度失败告警）明细见 `README.md` 与 git。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- 提交约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master。
  本项 v0.98 改动**尚未 git commit**（用户尚未授权 21.3 的本地提交）。
- `master`（`.sync-master` worktree）：未触碰；`.sync-master` 目录仍在本地（全量回归时临时移出仓库根再移回）。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.98（PLAN 21.3 提示词/模型实验与 badcase 回放）

- `tools/eval_agent_tasks.py`：`compile_graph(model, system_prompt="")`、`run_all`/`run_case` 支持提示词覆盖与
  `model_name_override`（CLI `--system-prompt-file`、`--model-name`）；不改 `config.SYSTEM_PROMPT`；真实模型挂
  `stream_usage=True` + `UsageCallback` 并用 `session_usage` 兜底计量 token；报告记 `prompt_override_hash`。
- `tools/run_prompt_experiment.py`：≥2 组提示词/模型变体离线对比，输出相对基准 fixes/regressions/胜率、延迟、token、
  `MODEL_PRICES` 成本估算与 Markdown 报告；只给离线建议，绝不自动改线上提示词。
- `tools/import_agent_badcase.py` + `tools/agent_eval/badcase_candidates.json`（初始空列表）：`redact_text` 去凭据并截断，
  支持手工与 19.6 检索候选导入；`approve` 需审核人且整本过 `validate_gold` 后原子入金标，`reject` 不改金标。
- 真实模型对比报告 `docs/reviews/2026-12-27-plan-21.3-real-prompt-experiment.{json,md}`（`.env` `deepseek-flash` 全量 32 条）：
  `baseline_default` 16/32（50%，输入 131,018 / 输出 15,992 tokens），`guided_strict_tools_citations` 13/32（40.62%，
  修复 0 / 退化 3：`appr_delete_reject`、`appr_reject_reason_text`、`ta_read_list_combo`）；差异主要来自金标词面断言
  （「没有/未找到」等）与审批触发预期按脚本措辞设定，真模型常给出同义拒答或先澄清；正式金标仍 32 条未改。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`。21.1/21.2/21.3 定向测试全绿；21.2 AC6 已兼容 README v0.98。
- 全量 pytest 回归（临时将 `.sync-master` 移出仓库根并 finally 移回）：**2728 passed / 43 skipped / 0 failed**（418.84s）。

## 4. 未决与下一步

- 本地提交 v0.98 待用户授权；21.3 是否把 real 模式词面/审批断言改为语义或行为口径另立后续项。
- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/21.3-prompt-experiment-badcase.md。
v0.98 已交付 PLAN 21.3（对比实验 + badcase 审核入库 + deepseek-flash 实跑报告），全量 2728 passed。
下一步：确认是否本地提交 v0.98 到 local/domain-packs。
```
