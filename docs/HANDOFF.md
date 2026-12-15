# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.72**（2026-12-15），pack_draft/packs 模块治理（PLAN 10.4）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.72 已同步，不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 2026-12-14 全面审核整改：P10 10.1–10.4 完成，10.5 待办。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2244 passed / 32 skipped / 7 warnings**（851.32s），
  警告仅为 ldap3、LangGraph 既有弃用提示。

## 2. 已实现：v0.72

Spec：`docs/specs/pack-module-governance-v0.72.md`

- `server/pack_draft.py` 拆为 `server/pack_draft/` 包：`text`、`store`、`gaps`、
  `diff`、`parsing`、`postprocess`、`gates`、`generation`、`review`、`editing`、
  `console` 共 11 个子模块。
- `server/packs.py` 拆为 `server/packs/` 包：`store`、`registry`、`loader`、
  `scaffold`、`spec_io` 共 5 个子模块。
- 旧导入路径保留为薄 facade，转发 monkeypatch 与模块级可变对象
  （`_scan_cache`/`_disabled`/`_injected_env`），`tools_admin` 依赖的函数
  `__doc__` 不变。
- 层级单向、子模块不导入 facade；唯一真实环（草稿补缺口需回写）
  以函数内延迟导入打破，并由边界测试固化。
- 行为零变更：函数签名、日志文本、门禁判定、草稿与包目录格式、
  spec 上限常量（3/2/40）、`CORE_VERSION=0.17.7` 均未改。

## 3. 验证

- 新增 `tests/test_pack_modules_v072.py` → **12 passed**。
- 定向回归：`tests/test_packs.py tests/test_pack_draft.py
  tests/test_packs_spec.py tests/test_pack_lifecycle.py
  tests/test_pack_migration.py` → **185 passed, 2 skipped**（10.69s）。
- 关联回归：`tests/test_module_boundaries_v068.py tests/test_connectors.py
  tests/test_agent_units.py tests/test_deny_paths.py
  tests/test_orchestration_boundaries.py tests/test_kb_citation.py
  tests/test_packs_approvals.py tests/test_tools_admin.py
  tests/test_pack_market.py` → **187 passed, 2 skipped**（435.25s）。
- 全量回归：`python -m pytest -q` → **2244 passed, 32 skipped, 7 warnings
  in 851.32s**（基线 2232 + 新增 12 用例）。

## 4. 待办

- PLAN P10 剩余 10.5（缺口 ID 指纹由 sha1 改为 sha256 截断并注明非安全用途）。

## 5. 关键文件

```text
server/packs/                               包扫描/注册/装载/脚手架/spec 落盘
server/pack_draft/                          草稿仓/缺口/差异/生成/门禁/编辑
tests/test_pack_modules_v072.py             v0.72 边界用例（12）
docs/specs/pack-module-governance-v0.72.md  spec 与验证记录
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
先读 docs/HANDOFF.md。v0.72 已把 pack_draft/packs 拆成子模块包 + 薄 facade，
旧导入路径与 monkeypatch 接缝保持不变，行为零变更。定向 185 passed、
关联 187 passed、全量 2244 passed。下一步：PLAN 10.5。
```
