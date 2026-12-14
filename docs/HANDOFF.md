# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.70**（2026-12-14），包市场远端索引 https-only 收紧（PLAN 10.2）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.70 已同步，不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 2026-12-14 全面审核整改进行中：P10 10.1、10.2 完成，10.3–10.5 待办。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2219 passed / 32 skipped / 7 warnings**（780.09s），
  警告仅为 ldap3、LangGraph 既有弃用提示。

## 2. 已实现：v0.70

Spec：`docs/specs/pack-market-https-v0.70.md`

- `server/config.py`：新增 `PACK_MARKET_ALLOW_INSECURE_HTTP`，默认 `false`。
- `server/pack_market.py`：
  - `_check_scheme()` 默认仅放行 `https`；明文 `http` 在设置 opt-in 前
    直接 `ValueError`，且不触发任何网络请求；
  - opt-in 为真时放行 HTTP 并记录 WARNING，仍保留同源校验；
  - 新增 `remote_index_uses_insecure_http()`，供启动期检查远端索引 scheme。
- `server/main.py`：lifespan 中若 opt-in 为真且远端索引为 HTTP，输出
  明确 WARNING；HTTPS 或未 opt-in 不告警。
- 签名校验、sha256、同源限制、审批与安装流程均未改变。

## 3. 验证

- 红基线：`tests/test_pack_market.py -k "v070 or ac6"` →
  **4 failed, 3 passed**；实现后通过。
- 定向回归：`tests/test_pack_market.py tests/test_pack_lifecycle.py
  tests/test_packsign.py` → **51 passed**（13.20s；最终 conftest 隔离
  改动后复跑 11.73s）；v0.70 子集 → **7 passed**。
- 公开基线（本工作树）定向回归：**51 passed**。
- 全量（本地开发分支）：`python -m pytest -q` → **2219 passed, 32 skipped,
  7 warnings**（780.09s）。
- 既有 AC6 不可达用例改为 `https://127.0.0.1:1/index.json`，保持
  fail-closed 语义；`tests/conftest.py` 隔离 opt-in 配置，避免环境泄漏。

## 4. 待办

- 按 `docs/PLAN.md` P10 继续 10.3（部署组合启动告警）、10.4
  （pack_draft/packs 模块治理）、10.5（SHA-1 指纹替换）。
- 后续非敏感平台改动继续由 `local/domain-packs` 同步至 `master`。

## 5. 关键文件

```text
server/config.py                         包市场 opt-in 配置
server/pack_market.py                    scheme 白名单与启动检查 helper
server/main.py                           lifespan opt-in/HTTP 告警
tests/test_pack_market.py                v0.70 验收与既有回归
tests/conftest.py                        全局配置隔离
docs/specs/pack-market-https-v0.70.md    spec 与验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
```

预期：分支 `master`；v0.70 已同步；7100 未监听。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.70 已实现包市场 https-only 收紧并通过全量回归
（2219 passed / 32 skipped）；默认拒绝明文 HTTP，内网 HTTP 须显式 opt-in
且启动告警。v0.70 已同步 master；下一步按 docs/PLAN.md 做 P10 10.3。
```
