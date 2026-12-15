# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.73**（2026-12-15），缺口 ID 指纹改用 sha256（PLAN 10.5）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.73 已同步，不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 2026-12-14 全面审核整改：P10 10.1–10.5 全部完成。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2249 passed / 32 skipped / 7 warnings**（661.09s），
  警告仅为 ldap3、LangGraph 既有弃用提示。

## 2. 已实现：v0.73

Spec：`docs/specs/gap-fingerprint-sha256-v0.73.md`

- `server/pack_draft/gaps.py::_make_gap_item`：缺口项 ID 摘要由
  `sha1(kind|text)[:10]` 改为 `sha256(...).hexdigest()[:10]`，输出仍为
  `gap-` + 10 位十六进制，接口、前端与 `gap_ack` 格式零变更。
- docstring 明确该 `id` 只用于「同一缺口重复加载后保持稳定」的标识，
  不承担防篡改职责。
- 不做历史 ID 迁移：pending 草稿每次读取由 `_ensure_gap_items` 重算；
  已确认/已放弃草稿的旧 `gap_ack.ids` 仅作审计留痕。
- `server/` 源码不再出现 `sha1(` 调用。

## 3. 验证

- 新增 `tests/test_gap_fingerprint_v073.py` → **5 passed**；
  红基线 **2 failed / 3 passed**。
- 定向回归：`tests/test_pack_draft.py tests/test_pack_modules_v072.py
  tests/test_gap_fingerprint_v073.py` → **103 passed**（5.89s）。
- 扩展回归（含草稿确认 API 与控制台 UI）：
  `tests/test_workflow_draft_confirm_api.py tests/test_console_ui.py`
  → **178 passed**（10.85s）。
- 全量回归：`python -m pytest -q` → **2249 passed, 32 skipped, 7 warnings
  in 661.09s**（基线 2244 + 新增 5 用例）。

## 4. 待办

- PLAN P10 已全部完成；后续工作见 `docs/PLAN.md`。

## 5. 关键文件

```text
server/pack_draft/gaps.py                   缺口分类/结构化/勾选（本版改动点）
tests/test_gap_fingerprint_v073.py          v0.73 用例（5）
docs/specs/gap-fingerprint-sha256-v0.73.md  spec 与验证记录
docs/specs/pack-draft-v0.58.0.md            §2.1 缺口模型（已同步 sha256 表述）
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
```

预期：`master` 工作区干净；7100 未监听。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.73 已把缺口项 ID 指纹从 sha1 换成 sha256 截断，
格式与确认流程不变，全量 2249 passed。P10（10.1–10.5）已全部交付并同步
master；下一步按 docs/PLAN.md 选择后续事项。
```
