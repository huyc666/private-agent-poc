# Spec — auth 模块拆分与登录锁收窄（v0.69）

> 状态：**已验收**（2026-12-14）。来源：`docs/PLAN.md` 10.1、
> `docs/reviews/2026-12-14-comprehensive-review.md`。
> 前置：v0.68 模块治理已完成。

## 1. 背景与问题

`server/auth.py`（约 36KB / 780 行）把五类职责混在同一模块：

1. 用户管理与密码散列（`add_user`/`rotate_user`/`set_password`/`revoke_user`）；
2. 凭据签发与解析（`pat-` 令牌、`pak-` API Key、`_issue_token`）；
3. 登录失败限流（`login_fails`、`LOGIN_MAX_FAILS`）；
4. 目录账号同步（`sync_directory_user(s)`）；
5. 身份解析（`resolve_identity`、`current_role`、`proxy_ip_allowed`）。

同时 `login()` 在全局 `_lock` 内完成**建连、PBKDF2 校验和令牌签发**；
PBKDF2 为 20 万次迭代，耗时数百毫秒，导致不同用户的并发登录被串行化，
高并发时延迟线性累积。

## 2. 目标与非目标

### 2.1 目标

- `server/auth.py` 拆为 `server/auth/` 包：
  `schema.py`（连接/建表/散列基础）、`users.py`（用户与密码管理）、
  `tokens.py`（令牌与凭据解析）、`directory.py`（目录账号同步）、
  `identity.py`（配置开关/当前身份/SSO 身份解析）、
  `login.py`（登录限流与登录编排）。
- `server/auth/__init__.py` 作为薄 facade，保持旧导入路径、全部既有导出名
  与 monkeypatch 接缝；`importlib.reload(auth)` 继续刷新代理白名单配置。
- 登录局部校验段的**建连与 PBKDF2 移出锁外**；临界区只保留短时 DB 读写。
- 并发登录（不同用户）的 PBKDF2 并行执行；同一用户并发失败计数不丢失，
  达到阈值仍会锁定。

### 2.2 非目标

- 不改变 HTTP API、Cookie 会话、登录失败响应（统一 `None`）、限流阈值
  （5 次 / 30s / 10_000 条容量上限）、令牌有效期、PBKDF2 参数或表结构。
- 不改变本地账号优先、目录回落规则、吊销不复活、大小写归一与审计语义。
- 不新增依赖、不引入线程池或异步改造。
- 不改 `server/ldap_auth.py` 的 LDAP 协议实现。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 包内按变化原因拆 6 个子模块 + 薄 facade；子模块只允许向下导入，禁止反向导入 facade | 与 v0.68 模块治理一致，AST 边界测试可固化 |
| D2 | 连接创建 `_connect()` 一律在锁外；PBKDF2 校验在限流锁外执行 | 直接消除高并发登录串行点 |
| D3 | 登录限流读改写用短时 `_login_lock` + 单连接事务；达到阈值时重置计数并写 `lock_until` | 同一用户并发失败计数不丢失，跨请求保持一致 |
| D4 | 用户表写入使用短时 `_users_lock`；`add_user` 用 `INSERT OR IGNORE` 保证重复创建原子性 | 连接与散列计算不占锁；并发创建同一用户只成功一次 |
| D5 | facade 通过 `_OWNERS` 转发属性读写；子模块内部通过模块对象调用可替换接缝（如 `schema._connect`） | 保证 `monkeypatch.setattr(auth, ...)` 作用于真实执行路径 |
| D6 | facade 重新加载时从 `config.AUTH_PROXY_ALLOWED_IPS` 重算 `_allowed_proxy_nets` | 保持既有 `importlib.reload(auth)` 契约 |

## 4. 验收标准

- **AC1**：`server/auth/` 包含 `__init__.py`、`schema.py`、`users.py`、
  `tokens.py`、`directory.py`、`identity.py`、`login.py`，`server/auth.py` 移除。
- **AC2**：包内导入图无环且只向下依赖；任何子模块不导入 `server.auth` facade。
- **AC3**：facade 导出全部旧公开/私有符号；对 `_connect`、`_ensure_schema`、
  `_verify_password`、`_LOGIN_FAILS_MAX`、`_allowed_proxy_nets` 等 monkeypatch
  均转发到属主子模块并影响实际执行路径。
- **AC4**：`importlib.reload(auth)` 后 `_allowed_proxy_nets` 按当前配置重算。
- **AC5**：登录期间 `_connect` 与 `_verify_password` 执行时，`_lock`、
  `_login_lock`、`_users_lock` 均未被持有。
- **AC6**：两个用户并发登录时都能同时进入 PBKDF2（barrier 验证），不串行。
- **AC7**：同一用户 5 个并发错误密码不丢失计数，随后正确密码也被锁定拒绝。
- **AC8**：既有 auth / LDAP / 管理员 / SSO / deny-path 测试与全量回归通过。

## 5. 验证记录

- 红/基线：`python -m pytest -q tests/test_auth_package_v069.py` 首次
  `5 failed, 2 passed`（包结构、facade 子模块、锁外建连/PBKDF2、
  并发登录、并发失败计数均按预期红；AC2 因尚未出现包内文件而空通过）。
- 定向回归：`tests/test_auth_package_v069.py` + `test_auth.py` +
  `test_deny_paths.py` + `test_ldap_auth.py` + `test_auth_cookie.py` +
  `test_admin_users.py` + `test_sso_identity_consistency.py`
  → **161 passed**。
- AC5 以包装 `_connect` / `_verify_password` 记录断言：执行时
  `_lock`、`_login_lock`、`_users_lock` 均未持有。
- AC6 双线程 barrier 验证两个用户同时进入 PBKDF2 并各自成功登录；
  AC7 五线程并发错误密码后计数达到阈值，正确密码仍被锁定拒绝。
- 全量回归：`python -m pytest -q` → **2213 passed, 32 skipped, 7 warnings**
  （723.20s，0:12:03）。
