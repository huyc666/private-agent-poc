# Spec — 生产就绪自检（Production Preflight，v0.30.0）

状态：**已实现（v1.1，代码 + 自动测试 + 人工验收已完成）**
目标版本：v0.30.0（基线 v0.29.0）
流程档位：生产化加固（规模 M，无 PLAN 序号，PLAN P1–P8 已全部交付）
出处：`docs/HANDOFF.md` §8 第 1 项「生产化加固」；`docs/PRODUCTION.md` 现状核实

## 1. 背景与目标

### 1.1 现状核实（v0.29.0）

| 事实 | 证据 |
|---|---|
| 上线清单仍停在 v0.17.24，包名与版本均过时 | `docs/PRODUCTION.md:1` 标题「（v0.17.24）」；`:13` 要求 `private-agent-poc-v0.17.8.zip`；`:83` 写 `core-utils / weather-ops`（实际包为 `core-knowledge / core-utils / kb-demo / kb-finance-demo / weather-ops`）；`:139` 回滚基线写 v0.12.0 |
| 清单完全没有覆盖 v0.20–v0.29 的六项交付 | 记忆（8.1–8.5）、包市场（7.3）、企业连接器（7.1）、AD/LDAP（7.2）、沙箱镜像自动构建（7.4）、系统错误日志（6.9） |
| 清单只能人工打勾，没有任何可执行校验 | 全仓 `preflight|self.?check|readiness` 零命中；`tools/` 下 13 个脚本无自检工具 |
| 多项 fail-closed 开关默认「开发值」，上线靠人记 | `MOCK_LLM=true`、`PACK_SIGNING_KEY` 空、`SANDBOX_TOKEN` 空、`AUTH_COOKIE_SECURE=false`、`CHECKPOINTER=memory`、`STATE_BACKEND=sqlite` |
| 已有可复用的只读查询面 | `packs.list_packs()`、`connectors.list_connectors()`、`auth.list_users()`、`custom_tools.exec_mode()`、`sandbox_build.missing_modules()`、`packsign.is_enforced()`、`errorlog` 配置项 |

### 1.2 与目标的差距

| 能力 | 现状 | v0.30.0 目标 |
|---|---|---|
| 上线检查 | 人工读 Markdown 逐项打勾 | `python tools/preflight.py` 一条命令输出 pass/warn/fail |
| 配置一致性 | 靠人对照 `.env` | 自动比对：SSO 头 ↔ 代理白名单、部门头 ↔ 身份头、沙箱令牌 ↔ compose、网关 master key ↔ `LLM_API_KEY` |
| 能力可用性 | 靠人工试 | 自动探测沙箱 `/health`、PG 连通性、包依赖口径（`local` / `sandbox`）、连接器入站密钥 |
| 审计留痕 | 无 | `POST /api/admin/preflight` 运行并写审计；结果可被运维脚本消费（`--json`） |
| 文档时效 | 停在 v0.17.24 | 重写为 v0.30.0，覆盖全部已交付能力 |

### 1.3 非目标（明确不做）

- 不做自动修复（不代改 `.env`、不代签包、不代起容器）——自检只读，修复动作仍由运维执行。
- 不做持续监控/告警推送（属后续「监控告警」议题）。
- 不做控制台 UI 页面（保持 API + CLI，控制台 UI 另行立项）。
- 不校验模型效果与业务口径（属人工验收，见 `docs/E2E-ACCEPTANCE.md`）。
- 不改变任何现有运行时行为；不新增默认开启的配置项。

## 2. 总体设计

### 2.1 角色与流向

```
运维/部署者
   │
   ├─ CLI: python tools/preflight.py [--json] [--strict] [--skip-network]
   │        └─→ server.preflight.run()  →  结构化结果 → 终端表格 / JSON
   │
   └─ HTTP: POST /api/admin/preflight   (admin 专属，写审计)
            └─→ asyncio.to_thread(server.preflight.run)

server.preflight.run(checks=None, network=True)
   ├─ 配置类检查（纯读 config / os.environ / gateway yaml）
   ├─ 状态类检查（packs / connectors / auth / sandbox_build，只读）
   └─ 网络类检查（沙箱 /health、PG connect、LLM /models，各 2s 超时，失败不抛）
```

### 2.2 结果模型

每条检查输出：

```python
{
  "id": "auth.cookie_secure",       # 稳定标识，供脚本断言
  "group": "认证",                   # 分组（终端表格分组展示）
  "level": "fail" | "warn" | "info", # 不通过时的严重度
  "status": "pass" | "warn" | "fail" | "skip",
  "title": "浏览器登录 Cookie 已启用 Secure",
  "detail": "AUTH_COOKIE_SECURE=false",
  "hint": "生产必须置于 HTTPS 之后并设 AUTH_COOKIE_SECURE=true",
}
```

`run()` 返回 `{"ok": bool, "counts": {...}, "checks": [...]}`；`ok` 为「无 fail」。`--strict` 时 warn 也计为不通过（退出码 1）。

### 2.3 检查清单

| id | level | 判定 | 依据 |
|---|---|---|---|
| `llm.mock` | fail | `MOCK_LLM` 为真 | Mock 模式不调用真实模型 |
| `llm.base_url` | fail | `LLM_BASE_URL` 为空 | — |
| `llm.context_window` | warn | `CONTEXT_MAX_TOKENS` 与 `MODEL_NAME` 明显错配（模型名含 `deepseek` 且仍为 32768） | v0.17.33 R4 / v0.17.32 SEC-6 |
| `llm.reachable` | warn | `GET {LLM_BASE_URL}/models` 非 2xx（`--skip-network` 时 skip） | — |
| `auth.enabled` | fail | 真实模型下 `AUTH_ENABLED` 为假 | v0.17.6 联动规则 |
| `auth.admin_exists` | fail | `auth.list_users()` 无 `role=admin` 且未吊销 | 无人可管理 |
| `auth.bootstrap_admin` | warn | `AUTH_BOOTSTRAP_ADMIN` 非空（引导已完成应清空） | 避免重复引导 |
| `auth.cookie_secure` | fail | `AUTH_COOKIE_SECURE` 为假 | v0.17.42 生产告警 |
| `auth.sso_whitelist` | fail | 配了 `AUTH_IDENTITY_HEADER` 但 `AUTH_PROXY_ALLOWED_IPS` 为空 | v0.17.4 F2 fail-closed |
| `auth.dept_header` | fail | 配了部门头但未配身份头 | v0.17.11 |
| `secrets.pack_signing` | fail | `PACK_SIGNING_KEY` 为空（强制信任模式未启用） | v0.13.0 |
| `secrets.sandbox_token` | fail | 配了 `SANDBOX_URL` 但 `SANDBOX_TOKEN` 为空 | v0.17.4 F3 |
| `secrets.gateway_master_key` | fail | `gateway/litellm_config.yaml` 的 `master_key` 仍为 `sk-poc-gateway` 且 `LLM_API_KEY` 与之相同 | 生产必换 |
| `residual.deepseek_key` | fail | 环境存在 `DEEPSEEK_API_KEY` | 生产移除开发期残留 |
| `residual.gateway_fallback` | warn | 网关配置仍含 `deepseek` 模型或 `fallbacks` | 生产应删除或换自建模型 |
| `packs.status` | fail | 任一启用包 `status != ok` | `packs.list_packs()` |
| `packs.trust` | fail | 强制模式下有包 `trust != signed` | 验签不通过 |
| `packs.platform` | warn | 无 `platform: true` 包 | 通用知识库缺失 |
| `sandbox.reachable` | fail | 配了 `SANDBOX_URL` 但 `/health` 非 2xx | 沙箱不可达 |
| `sandbox.auth` | fail | 沙箱 `/run` 无令牌返回 200（应为 401/503） | v0.17.4 F3 |
| `sandbox.exec_mode` | fail | 真实模型下 `custom_tools.exec_mode()` 不是 `sandbox` | 自定义代码落主进程 |
| `sandbox.deps` | warn | `sandbox_build.missing_modules()` 仍有缺失 | PLAN 7.4 |
| `connectors.inbound_secret` | fail | 启用且开启入站的连接器，其 `secret_env` 未设置 | PLAN 7.1 |
| `connectors.outbound_url` | warn | 启用连接器 `outbound.url` 为空 | PLAN 7.1 |
| `ldap.tls` | fail | `LDAP_ENABLED` 且 URL 为 `ldap://` 且未启用 TLS 校验 | PLAN 7.2 §2.3 |
| `ldap.config` | fail | `LDAP_ENABLED` 但 BASE_DN / BIND_DN / BIND_PASSWORD 缺失，或自定义 filter 缺 `{username}` | PLAN 7.2 |
| `ldap.tls_validate` | warn | `LDAP_TLS_VALIDATE=false` | 自签证书仅测试 |
| `db.state_backend` | warn | 单机 SQLite（跨机多节点需 postgres） | v0.18.0 |
| `db.checkpointer` | fail | `CHECKPOINTER=memory`（重启丢会话现场） | — |
| `db.reachable` | fail | `STATE_BACKEND=postgres` 但连接失败（`--skip-network` 时 skip） | v0.18.0 |
| `logs.file_enabled` | fail | `LOG_FILE_ENABLED` 为假 | PLAN 6.9 |
| `logs.dir_writable` | fail | `LOG_DIR` 无法创建/写入 | PLAN 6.9 |
| `logs.retention` | warn | `LOG_RETENTION_DAYS < 7` | PLAN 6.9 |
| `paths.data` | fail | `data/` 不存在且无法创建 | 会话/审批/计量落库 |

### 2.4 端点

`POST /api/admin/preflight`（`server/routes/admin_users.py` 追加，复用 `_admin_guard`）：

- 请求体 `PreflightRequest{skip_network: bool = False}`（`server/webdeps.py`）。
- 重活走 `asyncio.to_thread(server.preflight.run, None, not skip_network)`。
- 写审计：`_audit(operator, "生产自检", f"{pass} 通过 / {warn} 警告 / {fail} 失败", role=...)`。
- 返回 `{"ok", "counts", "checks"}`；不做 HTTP 错误码区分（自检结果在体内）。

### 2.5 安全与边界

- 自检**只读**：不写 `.env`、不签包、不启停容器、不改配置。
- 网络探测全部 2s 超时，异常吞掉并转为 `status=fail/skip` + 可读 `detail`，不抛出。
- 不输出任何密钥值：只报「已配置/未配置」；`detail` 里出现的 URL 去掉 userinfo。
- 端点 admin 专属；CLI 在本机运行，天然具备读 `.env` 权限。

## 3. 测试与验收

自动化（`tests/test_preflight.py`，全部离线，网络检查默认关闭）：

1. 全绿基线：Mock 关闭 + 认证/签名/沙箱/日志全配 → `ok=True`，无 fail。
2. `llm.mock` / `auth.enabled` / `auth.cookie_secure` / `secrets.pack_signing` 各自单点置坏 → 对应 id 为 fail。
3. `auth.sso_whitelist`、`auth.dept_header` 组合校验。
4. `packs.status` / `packs.trust` 用临时包目录构造。
5. `connectors.inbound_secret` 用临时注册表构造（启用 + 入站 + 未设密钥）。
6. `ldap.*` 三条（明文 URL、缺 BASE_DN、filter 缺占位符）。
7. `logs.dir_writable` 用不可写路径（或 monkeypatch `Path.mkdir` 抛 `OSError`）。
8. `run()` 在 `network=False` 时把网络类检查标 `skip`，且不发起任何请求。
9. CLI：`--json` 输出可被 `json.loads`；有 fail 时退出码 1；`--strict` 时 warn 也退出 1。
10. 端点：非 admin 403、未认证 401、admin 200 且写审计「生产自检」。

人工验收：

1. 本机开发 `.env`（Mock 关闭、真实模型）运行 CLI → 输出分组表格，至少命中 `secrets.pack_signing`、`sandbox.*`、`db.checkpointer` 等已知项。
2. 临时修好其中一项再跑 → 该项由 fail 变 pass，其余不变（证明无副作用）。
3. admin 调用端点 → 200 且 `audit.query(action="生产自检")` 可查。

## 8. 评审记录

### v1（2026-12-05，初稿）

- 范围收敛为「只读自检 + 文档更新」，不含自动修复与控制台 UI。
- 检查项以现有模块的只读接口为准，不新增运行时状态。

### v1.1（2026-12-05，实现）

- 检查项由 29 条细化为 **34 条**（拆出 `llm.reachable`、`sandbox.auth`、`sandbox.exec_mode`、
  `db.reachable`、`logs.dir_writable` 等可独立定位的项），分组共 10 组（实现期口径更正：
  原稿误写 9 组，实际为 模型 / 认证 / 密钥 / 领域包 / 沙箱 / 连接器 / 目录 / 数据库 / 日志 / 存储）。
- 结果模型按 §2.2 落地：`{ok, counts{pass,warn,fail,skip}, checks[], duration_ms}`，
  每条 `{id, group, level, status, title, detail, hint}`。
- 网络类检查在 `network=False` 时统一 `skip`，不发请求（CLI `--skip-network`）。
- `_safe_url()` 去掉 userinfo 与 query 后才写进 detail，密钥值一律只输出「已配置/未配置」。
- 端点实现放在 `server/routes/admin_users.py`（复用 `_admin_guard` 与 `_audit`），
  始终 200，`ok=false` 由调用方判断。
- 测试 41 例（`tests/test_preflight.py`）。**实现期踩坑**：测试用 `http.server` 桩模拟
  `/v1/models` 时必须在 handler 里读取请求体，否则 Windows 上客户端写 body 会收到
  RST（`ConnectionAbortedError`），造成偶发失败。
- 人工验收（本机真实 `.env`，`--skip-network`）：退出码 1，
  通过 16 / 警告 3 / 失败 4 / 跳过 11；失败项 `auth.cookie_secure`、
  `secrets.pack_signing`、`secrets.gateway_master_key`、`db.checkpointer`，
  均为开发机预期（未置 HTTPS、未配签名密钥、Windows 单机无 PG）。
