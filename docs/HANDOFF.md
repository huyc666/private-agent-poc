# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.71**（2026-12-15），部署组合启动告警（PLAN 10.3）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.71 已同步，不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 2026-12-14 全面审核整改：P10 10.1–10.3 完成，10.4–10.5 待办。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2232 passed / 32 skipped / 7 warnings**（834.26s），
  警告仅为 ldap3、LangGraph 既有弃用提示。

## 2. 已实现：v0.71

Spec：`docs/specs/deployment-combination-warnings-v0.71.md`

- `server/main.py` 新增两个启动期检查，均只告警、不阻断启动：
  - `_warn_sqlite_multi_instance()`：`STATE_BACKEND=sqlite` 且注册表里有
    其他活实例时，提示多节点部署应改用 postgres；单实例不告警，
    实例注册失败时不检查。
  - `_warn_ldap_weak_transport()`：LDAP 已启用且使用明文 `ldap://` 或
    `LDAP_TLS_VALIDATE=false` 时告警，仅在真实模型模式（`MOCK_LLM=false`）
    触发，mock 模式只记 debug。
- 告警前缀分别为 `[instance]`、`[auth]`，与既有 Cookie Secure 告警惯例一致。
- `FencedCheckpointer` 多节点 TOCTOU 窗口写入
  `docs/specs/multi-node-scheduling-v0.63.md` 已知边界，并在
  `docs/specs/security-hardening-v0.17.38.md` §3.7 交叉引用。

## 3. 验证

- 新增 `tests/test_deployment_warnings_v071.py` → **13 passed**；
  红基线 **6 failed / 5 passed**。
- 定向回归：`tests/test_multi_node_runtime.py tests/test_ldap_auth.py
  tests/test_auth_cookie.py tests/test_preflight.py` → **108 passed**（54.72s）。
- 全量回归：`python -m pytest -q` → **2232 passed, 32 skipped, 7 warnings
  in 834.26s**（基线 2219 + 新增 13 用例）。
- 注意：真实 lifespan 装配会留下进程级 `STATE.llm`，相关用例需
  monkeypatch `agent.build_agent` 为 no-op，否则污染后续用例。

## 4. 待办

- PLAN P10 剩余 10.4（pack_draft/packs 模块治理）、10.5（SHA-1 指纹替换）。

## 5. 关键文件

```text
server/main.py                                       启动检查与 lifespan
tests/test_deployment_warnings_v071.py               v0.71 用例（13）
docs/specs/deployment-combination-warnings-v0.71.md  spec 与验证记录
docs/specs/multi-node-scheduling-v0.63.md            §8 已知边界（TOCTOU）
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
先读 docs/HANDOFF.md。v0.71 补了两类部署组合启动告警（SQLite 多实例、
LDAP 弱传输），并把 FencedCheckpointer 多节点 TOCTOU 写入 spec 已知边界。
下一步：PLAN 10.4 / 10.5。
```
