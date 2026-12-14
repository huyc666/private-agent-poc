# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.69**（2026-12-14），auth 模块拆分与登录锁收窄（PLAN 10.1）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.69 已同步，不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 2026-12-14 全面审核整改已启动：P10 10.1 完成，10.2–10.5 待办。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2213 passed / 32 skipped / 7 warnings**（723.20s）。

## 2. 已实现：v0.69

Spec：`docs/specs/auth-module-governance-v0.69.md`

- `server/auth.py` 拆为 `server/auth/` 包：
  - `schema.py`：连接、建表、凭据散列、`ROLES`/密码参数；
  - `users.py`：用户创建/轮换/改密/角色/部门/吊销/列表/引导管理员；
  - `tokens.py`：`pat-` 令牌签发/解析、`pak-` Key 解析、注销；
  - `directory.py`：目录账号建档/部门同步（单条与批量）；
  - `identity.py`：认证开关、当前角色/部门、SSO 代理白名单与身份解析；
  - `login.py`：登录限流与本地/目录登录编排；
  - `__init__.py`：兼容 facade，重导出全部旧符号并转发 monkeypatch；
    `importlib.reload(auth)` 仍重算代理白名单。
- 锁收窄：`_connect()` 全部在锁外；PBKDF2 校验在限流锁外；
  `_lock` 只保护 SQLite 建表 DDL，`_users_lock` 只包短时用户表写事务，
  `_login_lock` 只包限流读改写与令牌签发短事务；并发登录不再串行。
- 无行为变更：HTTP API、Cookie 会话、登录响应、限流阈值、令牌 TTL、
  PBKDF2 参数、表结构与本地/目录回落规则均未改变。

## 3. 验证

- 红/基线：`tests/test_auth_package_v069.py` 首次
  `5 failed, 2 passed`；实现后通过。
- 定向回归（新测试 + auth/deny-paths/ldap/cookie/admin-users/sso）：
  **161 passed**。
- 公开基线（本工作树）定向回归：**161 passed**（38.53s）。
- 全量（本地开发分支）：`python -m pytest -q` → **2213 passed, 32 skipped, 7 warnings**
  （723.20s）。
- 并发验收：双用户 barrier 同时进入 PBKDF2；五线程同用户错误密码后
  计数达到阈值，正确密码仍被锁定拒绝。
- 未执行真实 Postgres 两节点故障演练（本轮不涉及部署/数据库语义变更）。

## 4. 待办

- 按 `docs/PLAN.md` P10 继续 10.2（包市场 https-only）、10.3（部署组合启动告警）、
  10.4（pack_draft/packs 模块治理）、10.5（SHA-1 指纹替换）。
- 后续非敏感平台改动继续由 `local/domain-packs` 同步至 `master`。

## 5. 关键文件

```text
server/auth/                             认证包（6 子模块 + facade）
server/auth/schema.py                    连接/建表/散列与短时锁
server/auth/users.py                     用户与密码管理
server/auth/tokens.py                    令牌/凭据解析
server/auth/directory.py                 目录账号同步
server/auth/identity.py                  身份解析/代理白名单
server/auth/login.py                     登录编排与限流
tests/test_auth_package_v069.py          边界/facade/锁外/并发验收
docs/specs/auth-module-governance-v0.69.md  spec 与验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
```

预期：分支 `master`；v0.69 已同步；7100 未监听。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.69 已实现 auth 拆包与登录锁收窄，
全量 2213 passed / 32 skipped；facade 与 reload 兼容保留。
下一步按 docs/PLAN.md 做 P10 10.2。
```
