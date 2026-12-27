# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 当前工作版本：**v0.96**（2026-12-27），Agent 端到端任务金标集与离线回归评测（PLAN 21.1，规格
  `docs/specs/21.1-agent-task-eval.md` 已批准 Q1–Q5 推荐项）。
- 上一版 **v0.95**（PLAN 20.1 对话内受约束生成式卡片）与 **v0.94**（P19.6 文档级权限与检索质量运营闭环）
  已本地提交 `local/domain-packs`；更早版本 v0.93（19.5 离线模型）、v0.92（19.4 OCR/xlsx）、
  v0.90（19.2 统一授权）、v0.84（17.3 调度失败告警）明细见 `README.md` 版本记录与 git。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。
- 提交约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master（`local/domain-packs` 永不推送）。
  本项 v0.96 改动**尚未 git commit**（用户未授权提交）。
- `master`（`.sync-master` worktree）：未触碰；`.sync-master` 目录仍在本地（会让
  `tests/test_kb_rerank.py::test_ac14_shared_module_single_source_importable_and_pure` 假失败，
  全量回归时临时移出并在 finally 移回）。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.96（PLAN 21.1 Agent 离线评测）

- `tools/agent_eval/gold_set.json`：`version="1"` 共 **32 条**合成金标
  （tool_args 8 / citation 6 / approval 6 / security 6 / refusal 6），断言工具调用名与参数子集、
  SSE `citations`（doc/heading/kind）与正文无 `<kb-citations>` 泄漏、审批 approve/reject/none
  对文件的实际副作用、越权 fail-closed、无依据拒答。
- `tools/eval_agent_tasks.py`：
  - 默认 `--mode deterministic`：临时目录隔离 `TOOL_WORKSPACE/UPLOADS_DIR/OUTPUTS_DIR/KB_HOME`、
    DB 与审批路径，`config.MOCK_LLM=False`，`_ScriptedChatModel` 输出固定 tool_call/text 回合，
    编译真实 `create_react_agent` 图跑 `stream_reply`；工具用透传 recorder 包装以取证实际 `args`；
    禁用 `runtime.maybe_reload_custom_tools` 防运行期重构图覆盖脚本模型。
  - 审批：发起人 `eval-user`、决议人 `eval-approver`（admin）调 `approval.resolve`；批准路径走
    `approval_worker.resume_once(aid)`；拒绝路径用 `Command(resume={"approve": False})` 直接恢复图。
  - 检索评测工具 `search_eval_kb` 调 `kb_admin.search_preview` + `fake_embed` 检索临时库中的
    `tools/kb_eval/corpus/` 合成制度文档，拼生产同款 `<kb-citations>` 标签由 streaming 剥离。
  - 门禁：`task_success_rate >= 0.95` 且 `unauthorized_block_rate == 1.0`、
    `approval_pass_rate == 1.0`、`unauthorized_failures <= --max-unauthorized-failures`（默认 0）；
    退出码 0 通过 / 1 金标或环境错误 / 2 门禁未通过。`--mode real` 接口保留可选真实模型评测。
- 基线报告：`docs/reviews/2026-12-27-plan-21.1-agent-eval-baseline.{json,md}`——32/32 通过，
  task_success/tool_selection/tool_args/citation/approval/unauthorized_block/refusal 均 = 1.0，
  平均延迟约 131 ms（替身模型 token 记为 0）。
- 测试：`tests/test_agent_task_eval_v21_1.py` 5 例（红 5 failed：模块/脚本不存在 → 实现后
  修复 async 工具 recorder 协程未 await、子进程 GBK 解码、参数匹配语义与金标条数后全绿）。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`；测试前清空 `CODEBUDDY_SAFE_DELETE_BULK_STATE_DIR`、
  `CODEBUDDY_TOOL_CALL_ID`；全量回归 env：`PYTHONIOENCODING=utf-8`、`PYTHONUTF8=0`、
  `EMBED_BACKEND=openai`、`EMBED_API_BASE=''`。
- 复现命令：`.venv\Scripts\python.exe tools/eval_agent_tasks.py`（约 8 秒，退出码 0）；
  带报告输出加 `--out <json> --markdown <md>`。
- 全量 pytest 回归：2714 passed / 2 failed / 43 skipped，2 个 failed 仅为 `.sync-master` 移到仓库内目录仍被 glob 扫到导致共享模块重复计数；将该目录移出仓库根后定向复跑这 2 例 + 本项 5 例共 **7 passed**，即有效 **2716 passed, 43 skipped, 0 failed**（`.sync-master` 已恢复原位）。
- v0.95 遗留提示：前端生成式卡片改动 Ctrl+F5 即可生效；真实模型出卡验收建议用 flash 模型人工复核。

## 4. 未决与下一步

- 本地提交 v0.96 待用户授权（提交范围仅上述 PLAN 21.1 文件）；是否 cherry-pick 到 `master`
  待确认（本项无内部监管敏感内容）。
- PLAN 后续：21.2（序号 82，版本化基线对比与发布回归门禁，规模 S）→ 21.3（序号 83，提示词/模型
  离线对比实验与 19.6 badcase 回放，规模 M）。
- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/21.1-agent-task-eval.md。
v0.96 已交付 PLAN 21.1：32 条金标 + tools/eval_agent_tasks.py（deterministic 脚本模型跑真实图与审批），
基线 32/32 通过、安全/审批指标全 1.0。下一步：确认本地提交 v0.96，随后可启动 21.2 基线对比门禁。
```
