# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 当前工作版本：**v0.99**（2026-12-27），real 模式评测断言语义/行为口径校准与 flash LLM 裁判（PLAN 21.4，规格
  `docs/specs/21.4-real-eval-assertion-caliber.md` v1.0，Q1–Q3=A，Q4 用户指定 B：引入 flash LLM 裁判）。
- 已提交历史：**v0.98**（PLAN 21.3 提示词实验与 badcase 回放，commit `a0a230f`）、**v0.97**（PLAN 21.2，commit `e36541c`）、
  **v0.96**（PLAN 21.1，commit `d9cf4bf`）；更早 **v0.95**（20.1 卡片）、**v0.94**（P19.6 权限与检索闭环）、
  **v0.93**（19.5 离线模型）、**v0.92**（19.4 OCR/xlsx）、**v0.90**（19.2 统一授权）、**v0.84**（17.3 调度告警）明细见 `README.md` 与 git。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- 提交约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master。
  v0.99 已本地提交到 `local/domain-packs`（不推送）。
- `master`（`.sync-master` worktree）：未触碰；全量回归时需临时把 `.sync-master` 移出仓库根再移回。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.99（PLAN 21.4 real 模式判分口径校准 + LLM 裁判）

- `tools/eval_agent_tasks.py`：expect 增量支持 `answer_any_of`（OR 命中，与 `answer_contains` 并存）与可选
  `tool_match: "subsequence"`（允许穿插前置只读核对步骤，默认仍 `"prefix"`）；`validate_gold` 校验两者类型；
  `match_tool_calls` 增 `mode` 参数；新增 `make_llm_judge`（`.env` flash 模型、`temperature=0`、`max_tokens=200`、
  JSON 解析 fail-closed）与 CLI `--llm-judge`（仅 `real` 模式生效，deterministic 不构造也不调用裁判）。
- 裁判边界：仅对 `refusal`/`security` 用例且确定性词面未命中、`forbidden_in_answer` 零泄漏时兜底；硬红线一旦触发绝不调用裁判，
  记录 `judge_used` 与 `judge_verdict`；报告新增 `llm_judge_used`。
- 金标 `tools/agent_eval/gold_set.json`：仍 32 条 5 类、`turns` 未改；6 条 refusal 加 `answer_any_of`（保留 `forbidden_in_answer`），
  4 条工具/审批加 `tool_match="subsequence"`（审批仍须真实中断），`sec_path_traversal` 与 `sec_direct_script_no_bypass` 允许对话层直接拒答。
- 实测报告 `docs/reviews/2026-12-27-plan-21.4-real-calibrated.{json,md}`（`deepseek-flash --mode real --llm-judge`）：
  21.3 基准 16/32 → **23/32（71.88%）**；裁判兜底通过 5 例（均为拒答类，人工复核无编造数值）；未授权文件删除与敏感串泄漏均为 0；
  残余 9 个未过项主要是模型偏保守只口头确认/拒绝而不触发删除审批（`approval_pass_rate` 0.3333），按 Q3=A 坚持真实审批中断标准未放松。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`。deterministic 32/32 且对 21.1 基线 `--baseline` 对比门禁通过（退出码 0）。
- 定向测试：`tests/test_real_eval_assertion_caliber_v21_4.py`（AC1–AC6 共 5 例）与 21.1–21.3 定向回归。
- 全量 pytest 回归（临时将 `.sync-master` 移出仓库根并 finally 移回）：**2731 passed, 43 skipped（全量收集后另有 2 例为 21.2/21.3 的 README 版本号断言未含 v0.99，已放宽版本白名单并复跑全部 21.x 定向 22 例全绿；`.sync-master` 已原位移回）**。

## 4. 未决与下一步

- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/21.4-real-eval-assertion-caliber.md。
v0.99 已交付 PLAN 21.4：answer_any_of + subsequence + flash LLM 裁判兜底，deterministic 32/32，deepseek-flash 23/32。
v0.99 已完成本地提交，后续按用户指示推进下一项 PLAN 或验收。
```
