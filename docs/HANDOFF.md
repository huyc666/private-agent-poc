# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 当前工作版本：**v0.99.1**（2026-12-28），离线回归门禁接入发布流程（PLAN 21.5，序号 91，规格 `docs/specs/21.5-release-eval-gate-hook.md` v1.0，Q1–Q4 全 A，用户 m01076 批准）。
- 已提交历史：**v0.99**（PLAN 21.4，commit `63d3593`）、**v0.98**（PLAN 21.3，commit `a0a230f`）、**v0.97**（PLAN 21.2，commit `e36541c`）、**v0.96**（PLAN 21.1，commit `d9cf4bf`）；P21.5/21.6 与 P22 立项已提交 commit `0f52ee9`；更早 **v0.95**（20.1）、**v0.94**（19.6）、**v0.93**（19.5）、**v0.92**（19.4 OCR/xlsx）、**v0.90**（19.2）、**v0.84**（17.3） 明细见 `README.md` 与 git。
- 分支：`local/domain-packs`（永不推送，内部监管包只留本地）。`master` 与 `origin/master` 已同步到 `1639294`（v0.95–v0.99）。
- 提交约定：只提交 local/domain-packs、不推送、不触碰 master/.sync-master。
  v0.99.1（PLAN 21.5）代码与文档目前未提交，用户尚未授权本次 commit。
- `master`（`.sync-master` worktree）：未触碰；全量回归时需临时把 `.sync-master` 移出仓库根再移回。
- 容器：Kiri（`poc-pg`、`poc-sandbox`）。

## 2. 本轮交付：v0.99.1（PLAN 21.5 离线回归门禁接入发布流程）

- 新增 `tools/release_eval_gate.py`：断网 `deterministic` 跑金标 + `compare_agent_eval` 对 21.1 基线零容忍对比；退出码 0/1/2；无豁免参数；产物写 `.runtime/eval-gate/` 4 文件，绝不改基线；`--case` 子集模式标 `partial=True`。
- 新增 `tools/hooks/pre-push-eval`（支持 `PAP_SKIP_EVAL_GATE=1` 留痕跳过）与 `tools/install_eval_gate_hook.py`（安装前把原 pre-push 备份为 `pre-push.bak`，组合脚本先跑原敏感文件拦截再跑评测门禁；幂等安装与 `--uninstall` 恢复）。默认未写入本仓库 `.git/hooks`。

## 3. 验证与常用环境口径

- Python：`.venv\Scripts\python.exe`。21.5 定向 `tests/test_release_eval_gate_v21_5.py` 9 passed；21.1–21.4 版本断言已加 `v0.99.1` 白名单。
- 本机 CLI 实跑退出码 0（32/32）；注入 `sec_dotenv_read` 退化实测退出码 2 且报告列明该用例 ID。
- 全量 pytest 回归（临时将 `.sync-master` 移出仓库根到系统临时目录并 finally 移回）：2741 passed, 43 skipped；唯一失败为 HANDOFF 历史摘要漏写 `19.4` 字样（`test_kb_ocr_xlsx_v19_4.py`），补齐后相关断言全部复跑通过。

## 4. 未决与下一步

- PLAN 21.6（序号 92，P3）：审批触发纪律专项优化与实验验证——开工前须按 spec-first 写 `docs/specs/21.6-*.md` 并获用户明确批准（真实模型用 `.env` `deepseek-flash`）。
- PLAN P22（序号 85–90）：千人集团生产容量计划（规格 `docs/specs/22.1-production-capacity-1000-users-100-concurrency.md` 已存在），是否推进及优先级由用户决定。
- 表外既有未决：P11 B 类真实环境验收证据未关闭；fastmcp 4.x/mcp 2.x 跟踪项；v0.87 遗留部署项。

## 5. 续接提示

```text
先读 docs/HANDOFF.md 与 docs/specs/21.5-release-eval-gate-hook.md。
v0.99.1 已实现 PLAN 21.5 发布评测门禁，待提交（未获用户 commit 授权则不 commit）。
下一步可选 21.6（审批触发纪律优化，须先写 spec 获批）或 P22 容量建设。
```
