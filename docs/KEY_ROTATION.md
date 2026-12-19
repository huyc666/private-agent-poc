# 密钥与凭据轮换手册

适用版本：v0.77+。面向部署方运维与 FDE，覆盖 PAP 运行链路上的全部长期密钥。

## 1. 设计前提（先读这一节）

PAP 的密钥全部是**单密钥**设计：签名、令牌、HMAC 都没有「新旧双密钥并行
验证」的窗口。因此轮换不是「先加新的、再删旧的」，而是
**生成 → 落盘 → 重启 → 验证** 的一次性切换，必须安排在维护窗口内完成。

三条硬约束：

1. **改 `.env` 必须重启进程才生效。** `server/config.py` 在导入时用
   `load_dotenv()` 读一次 `.env`，之后不再重读。容器编排里的
   `${VAR}` 由 compose 在 `up` 时解析，同样不热更新。
2. **失败方向一律是 fail-closed。** 密钥配错、配空、两侧不一致，结果是
   「功能不可用」而不是「降级放行」——这是有意的，见 `docs/SECURITY.md`
   附表的 fail-closed 总表。
3. **不写进 git、不写进工单、不贴聊天记录。** `.env` 与
   `gateway/litellm_config.yaml` 都不入库；轮换记录只写「谁、何时、
   轮换了哪一项、验证结论」，不写密钥值。

生成命令统一用：

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

## 2. 密钥清单

| # | 变量 / 位置 | 作用 | 泄漏影响 | 需重启 | 配套动作 |
|---|---|---|---|---|---|
| K1 | `PACK_SIGNING_KEY`（`.env`） | 领域包内容签名（HMAC-SHA256） | 可伪造任意包签名，绕过供应链校验 | Agent | `tools/sign_pack.py --all` 重签全部包 |
| K2 | 网关 `master_key`（`gateway/litellm_config.yaml`）+ `.env` 的 `LLM_API_KEY` | Agent 调用 LiteLLM 网关的凭据 | 可白嫖模型配额、绕过网关审计 | 网关 + Agent | 两侧必须同值 |
| K3 | `POSTGRES_PASSWORD`（`docker/docker-compose.postgres.yml`）+ 各 `*_DATABASE_URL` | 数据库口令 | 直连库读写、绕过应用层权限 | Agent（+ PG 改密） | 已有数据卷需 `ALTER USER`，改 compose 只对新卷生效 |
| K4 | `SANDBOX_AUTH_TOKEN`（`.env` + compose 环境） | Agent ↔ 沙箱共享令牌 | 可在沙箱内执行任意代码（受容器限额约束） | 沙箱 + Agent | 两侧必须同值 |
| K5 | 连接器 `inbound.secret_env` 指向的变量（如 `PAP_CONNECTOR_IM_SECRET`） | 入站 webhook HMAC 共享密钥 | 可伪造外部事件触发对话 | Agent | 与对端系统协同切换 |
| K6 | `LDAP_BIND_PASSWORD` | 目录服务只读绑定账号口令 | 可枚举/校验域账号 | Agent | 在 AD 侧改密后同步 |
| K7 | `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 观测上报凭据 | 可向观测库写入伪造 trace | Agent | 与 Langfuse 项目密钥一致 |
| K8 | 用户 API Key（`pak-`）/ 登录密码 | 终端用户凭据 | 冒用身份 | 否（即时生效） | CLI 或控制台轮换 |
| K9 | `AUTH_BOOTSTRAP_ADMIN` | 首次启动引导管理员 | 用户表为空时会自动建号 | Agent | 引导完成后**清空**，不是轮换项 |

`AUTH_TOKEN_TTL_HOURS`（默认 12）不是密钥，但属于凭据策略：登录令牌是固定
TTL、到期强制重登、不滑动续签；改密/重置密码/吊销会立即吊销该用户全部令牌。

## 3. K1：包签名密钥（影响面最大，先看）

### 3.1 它保护什么

`server/packsign.py` 对每个领域包计算 HMAC-SHA256，载荷是：

- `pack.yaml`（剔除 `signature:` 行，保证重签幂等）
- `tools/**`、`skills/**`、`prompt.md` 的全部文件
- 规范化后按 `相对路径\0内容sha256\n` 逐文件拼接

签名写成 `signature: "hmac-sha256:<hex>"` 存回 `pack.yaml`。读取失败
（`OSError` / `UnicodeEncodeError` / `RuntimeError`）一律判 `invalid`，
不会「读不到就当通过」。配置了 `PACK_SIGNING_KEY` 即进入强制模式：
未签名或签名不符的包整包不加载。

### 3.2 轮换顺序（顺序错了会全站无包）

密钥一换，磁盘上所有旧签名立刻变成 `invalid`。所以**不能先重启再签名**：

```powershell
# 0) 备份 + 确认包内容就是审计过的版本
git status --short packs/
Copy-Item packs -Destination "packs.bak-$(Get-Date -Format yyyyMMdd-HHmm)" -Recurse

# 1) 生成新密钥并写入 .env（不要用 echo 追加，避免重复行）
#    手工编辑 .env：PACK_SIGNING_KEY=<新值>

# 2) 用新密钥重签全部包（此时旧进程仍在跑，尚未受影响）
.venv\Scripts\python.exe tools\sign_pack.py --all

# 3) 重启 Agent

# 4) 验证
.venv\Scripts\python.exe tools\preflight.py --only secrets.pack_signing,packs.trust
curl -s http://127.0.0.1:7100/api/admin/packs
```

第 0 步不是形式主义：重签会把**当前磁盘内容**固化为可信。如果轮换前包被
人改过而没走审计，重签等于给篡改盖章。先 `git status` / 人工 diff 确认。

### 3.3 验证口径

- `packs.trust` = `pass`（强制验签已生效）
- `secrets.pack_signing` = `pass`（密钥非空）
- `GET /api/admin/packs` 中每个启用包的 `trust` 为 `signed`；
  出现 `invalid` 说明该包内容在签名后被改动，或用了旧密钥签名
- `GET /api/health` 的 `packs` 列表包含全部应有包

### 3.4 失败处置

| 现象 | 原因 | 处置 |
|---|---|---|
| 重启后包全部消失 | 只改了 key 没重签 | 立即 `sign_pack.py --all`，再重启 |
| 单个包 `invalid` | 该包在签名后被改（含换行符差异） | 核对该包 git 历史，确认后单独重签 |
| `sign_pack.py` 报「未配置 PACK_SIGNING_KEY」 | `.env` 未生效或变量名拼错 | 确认在仓库根目录执行、`.env` 有该行 |
| 签名成功但加载仍失败 | 包结构不合法（工具未平铺、技能层级不对） | 看 `/api/admin/packs` 的 `error` 字段 |

回滚：恢复旧 `PACK_SIGNING_KEY` + 恢复 `packs.bak-*`（旧签名仍然有效），
或恢复旧 key 后重签。

## 4. K2：网关 master key

两处必须同值，改一处就会全线 401：

- `gateway/litellm_config.yaml` 的 `master_key`
- `.env` 的 `LLM_API_KEY`

```powershell
# 1) 生成新值，改 YAML 与 .env
# 2) 重建网关容器（litellm 只在启动时读 YAML）
kiri compose -f docker/docker-compose.gateway.yml up -d --force-recreate

# 3) 用新 key 验证网关（应 200，返回模型列表）
curl -s -H "Authorization: Bearer <新key>" http://127.0.0.1:4000/v1/models

# 4) 重启 Agent，再验证一次端到端
curl -s http://127.0.0.1:7100/api/health   # langfuse_connected / model 正常
```

注意 `gateway/litellm_config.yaml` 是纯 ASCII 注释——litellm 按系统默认编码
读 YAML，中文注释在中文版 Windows 上会启动失败。改这个文件时不要顺手
「翻译」注释。

直连 vLLM（不经网关）的部署没有 K2，`LLM_API_KEY=EMPTY` 即可；此时
`secrets.gateway_master_key` 检查会 `skip`。

## 5. K3：PostgreSQL 口令

改 compose 里的 `POSTGRES_PASSWORD` **只对全新数据卷生效**，已有库必须
在库里改：

```powershell
# 1) 库内改密（容器名按实际，POC 为 poc-postgres）
kiri exec poc-postgres psql -U postgres -c "ALTER USER postgres WITH PASSWORD '<新口令>';"

# 2) 同步 .env 里所有含口令的 URL
#    DATABASE_URL / STATE_DATABASE_URL / USAGE_DATABASE_URL
#    PAP_RESTORE_MAINTENANCE_DATABASE_URL（备份校验用）

# 3) 同步 docker/docker-compose.postgres.yml，保证下次重建一致

# 4) 重启 Agent，验证
curl -s http://127.0.0.1:7100/api/readiness     # state_db/usage_db/checkpointer = ok
.venv\Scripts\python.exe tools\preflight.py --only db.reachable
```

备份工具通过容器内 `psql` 执行（`PAP_PG_CONTAINER`，默认优先
`poc-postgres`、`pap-replica-pg`），走本地 socket，不依赖宿主机口令；
但 `--verify` 要连维护库，`PAP_RESTORE_MAINTENANCE_DATABASE_URL` 里的口令
必须同步。

顺序建议：先改库、再改 `.env`、最后重启。反过来会出现一段「Agent 连不上」
的 503 窗口。

## 6. K4：沙箱共享令牌

两侧必须同值：

- Agent 侧 `.env` 的 `SANDBOX_AUTH_TOKEN`
- 沙箱容器的环境变量 `SANDBOX_AUTH_TOKEN`

compose 里写的是 `SANDBOX_AUTH_TOKEN: "${SANDBOX_AUTH_TOKEN:-}"`，由
compose 在 `up` 时从 **shell 环境或 compose 文件同目录的 `.env`** 解析
（即 `docker/.env`，不是仓库根 `.env`）。所以最稳的做法是显式注入：

```powershell
# 1) 生成新令牌，写入仓库根 .env 的 SANDBOX_AUTH_TOKEN
# 2) 用同一个值重建沙箱
$env:SANDBOX_AUTH_TOKEN = "<新令牌>"
kiri compose -f docker/docker-compose.sandbox.yml up -d --force-recreate

# 3) 重启 Agent

# 4) 验证：带令牌 200，不带令牌 401
curl -s http://127.0.0.1:9001/health
curl -s -o NUL -w "%{http_code}`n" -X POST http://127.0.0.1:9001/run `
  -H "Content-Type: application/json" -d '{\"code\":\"print(1)\"}'
```

第 4 步第二个命令预期 `401`——这是「鉴权真的开了」的证据。若返回 `503`
且 body 为 `sandbox auth token not configured`，说明容器侧没拿到令牌。

细节与故障处置见 `docs/SANDBOX_OPS.md`。

## 7. K5：连接器入站 HMAC 密钥

每个连接器 JSON 用 `inbound.secret_env` 声明变量名（例如
`connectors/im-notify.json` → `PAP_CONNECTOR_IM_SECRET`），密钥值放在
`.env`。验签算法（`server/connectors.py::verify_inbound`）：

```text
signature = hex(hmac_sha256(secret, f"{timestamp}\n" + raw_body))
请求头：X-PAP-Timestamp: <unix 秒>
        X-PAP-Signature: <hex>    # 容忍 "sha256=" 前缀
时间窗：|now - timestamp| <= CONNECTOR_INBOUND_WINDOW（默认 300 秒）
```

轮换步骤：

1. 生成新值，写入 `.env` 对应变量
2. 通知对端系统同步改值（单密钥，无法灰度）
3. 重启 Agent
4. 让对端发一条测试事件，预期 200；用旧密钥签名应得 401

自测脚本（不依赖对端）：

```python
import hashlib, hmac, json, time, urllib.request

secret = "<新密钥>".encode()
body = json.dumps({"text": "轮换连通性测试", "user": "ops"}).encode()
ts = str(int(time.time()))
sig = hmac.new(secret, f"{ts}\n".encode() + body, hashlib.sha256).hexdigest()
req = urllib.request.Request(
    "http://127.0.0.1:7100/api/connectors/inbound/im-notify", data=body,
    headers={"Content-Type": "application/json", "X-PAP-Timestamp": ts,
             "X-PAP-Signature": sig})
print(urllib.request.urlopen(req, timeout=120).read().decode())
```

失败对照：`401 unauthorized` = 签名或时间戳不符（先查时钟偏移）；
`503 inbound disabled` = `secret_env` 指向的变量为空。

## 8. K6：LDAP 绑定口令

在 AD / LDAP 侧改服务账号口令后，同步 `.env` 的 `LDAP_BIND_PASSWORD`
并重启 Agent。验证：

```powershell
.venv\Scripts\python.exe tools\preflight.py --only ldap.config,ldap.tls,ldap.tls_validate
```

然后用一个域账号实际登录一次（控制台登录页），看 `[ldap]` 日志有无
`invalidCredentials`。绑定账号只读即可，不要给写权限。

## 9. K7：Langfuse 凭据

两处必须一致：

- `.env` 的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`
- `docker/docker-compose.langfuse.yml` 的
  `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` / `LANGFUSE_INIT_PROJECT_SECRET_KEY`

`INIT_*` 只在 Langfuse **首次初始化空库**时生效。已有数据卷想换项目密钥，
必须在 Langfuse 控制台里重建 API Key，然后只改 `.env` 并重启 Agent——
改 compose 的 `INIT_*` 不会改已有库。

同一文件里还有三个必须在**首次启动前**固定的值：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `NEXTAUTH_SECRET` | `CHANGEME-nextauth-secret` | 会话签名，默认值等于没有 |
| `SALT` | `CHANGEME-salt` | 口令散列盐 |
| `ENCRYPTION_KEY` | `CHANGEME...` | 加密存储的第三方凭据 |

`ENCRYPTION_KEY` 上线后再改，已有密文将无法解密。它不是常规轮换项：
首次部署时生成并归档，之后只在「确认可以丢弃历史密文」时更换。

轮换后验证：`GET /api/health` 的 `langfuse_connected` 为 `true`，
并在 Langfuse 里看到新的 trace。

## 10. K8：用户凭据（日常最高频）

### 10.1 API Key

```powershell
# 换发（旧 Key 立即失效，可顺带重设有效期）
.venv\Scripts\python.exe tools\manage_users.py rotate alice --days 90

# 吊销（Key + 全部登录令牌立即失效，保留审计记录）
.venv\Scripts\python.exe tools\manage_users.py revoke alice

# 查看状态（正常 / 已吊销 / 已过期）
.venv\Scripts\python.exe tools\manage_users.py list
```

明文 Key 只在创建/轮换时打印一次，库里只存 sha256。控制台「用户与 Key
管理」页做同样的事，弹窗里提供复制按钮。

### 10.2 登录密码

```powershell
.venv\Scripts\python.exe tools\manage_users.py passwd alice
```

不带 `--password` 时交互输入（推荐，避免留在 shell 历史）。改密会吊销该
用户**全部**登录令牌，所有端需要重新登录。密码最短 8 位（`MIN_PASSWORD_LEN`），
库中为 PBKDF2-SHA256 加盐散列（20 万次迭代）。

### 10.3 离职处置顺序

1. `revoke <用户名>`（立即断掉 Key 与令牌）
2. 控制台「会话记录」里检查该用户名下未认领会话，必要时认领转交
3. 若该用户是审批人，补一个同角色账号，避免审批池无人
4. 审计页按操作人筛一遍，确认离职前无异常动作

`revoke` 不可恢复：误吊销只能换用户名重建，历史审计仍保留。

## 11. K9：引导管理员变量的收尾

`AUTH_BOOTSTRAP_ADMIN` 只在「认证已开启且用户表为空」时创建账号。引导完成
后应把它从 `.env` 清空：留着不会立刻出问题，但一旦用户表被清空（换库、
误删），会静默重建一个管理员。preflight 的 `auth.bootstrap_admin` 会对
残留给 warn，就是提醒这件事。

## 12. 轮换记录模板

每次轮换在运维台账里记一行，不要记密钥值：

| 日期 | 密钥 | 操作人 | 窗口 | 验证结论 | 回滚点 |
|---|---|---|---|---|---|
| 2026-12-17 | K1 PACK_SIGNING_KEY | ops-a | 21:00–21:20 | `packs.trust=pass`，12 包全 `signed` | `packs.bak-20261217-2100` + 旧 key 归档 |

## 13. 上线前核对表

- [ ] K1–K4 均为随机值，不是 POC 默认值（`secrets.*` 三项 pass）
- [ ] K5 每个启用的入站连接器都有密钥（`connectors.inbound_secret` pass）
- [ ] `AUTH_BOOTSTRAP_ADMIN` 已清空（`auth.bootstrap_admin` 非 warn）
- [ ] Langfuse 三个 `CHANGEME` 已替换
- [ ] 网关 YAML 已删云端模型与 fallback（`residual.gateway_fallback` pass）
- [ ] 旧密钥归档在密码库（不是 git、不是共享盘明文）
- [ ] `python tools/preflight.py --strict` 无 fail
