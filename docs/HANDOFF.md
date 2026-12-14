# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.66**（2026-12-14），沙箱与部署安全门禁（PLAN 9.6）。
- 分支：`master`（公开基线），跟踪 `origin/master`。v0.65 为 `0c96997`，
  v0.66 为 `7f0f5dc`；本次同步不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 开发服务：`http://127.0.0.1:7100` 当前未监听；`poc-sandbox` 已按根 `.env`
  重建并运行，`/health` 返回 200，镜像内 `/opt/fastembed-cache` 已预热模型。
- 全量回归（本地开发分支）：**2175 passed / 31 skipped / 4 warnings**
  （1002.94s），警告仅为 ldap3 与 LangGraph 弃用提示。
- 公开基线（本工作树）定向回归：**145 passed**（v0.65/v0.66 readiness、
  文件资产、沙箱资产、preflight、自定义工具、工具导入守卫）。

## 2. 已实现：v0.65

Spec：`docs/specs/health-readiness-v0.65.md`

- 新增免认证轻量 `GET /api/liveness`，不查 DB、文件、模型或沙箱；响应
  `{"status":"alive"}`，`Cache-Control: no-store`。
- `GET /api/readiness` 按部署形态并发检查 8 项：`state_db`、`usage_db`、
  `checkpointer`、`file_assets`、`model`、`sandbox`、`scheduler`、
  `approval_worker`；每项只返回 `required` 与
  `ok/unavailable/disabled`，任一必检项失败返回 503，响应不泄露 URL、路径、
  模型名、凭据或异常文本。
- Mock 模式不要求模型、`CHECKPOINTER=memory` 不要求 Postgres、本地沙箱
  不要求沙箱服务、`SCHEDULER_ENABLED=false` 不要求调度 worker；
  `WEB_CONCURRENCY>1` 且开启调度时 fail-closed 503。
- 新增 `READINESS_CHECK_TIMEOUT=2.0`、`READINESS_TOTAL_TIMEOUT=5.0`、
  `LLM_READINESS_URL`；模型探活默认 `GET {LLM_BASE_URL}/models`，可选观测服务
  不进入 checks。
- 负载均衡探针契约与演练步骤见 `docs/HEALTH_READINESS.md`；S1–S15 全部通过，
  S14 两节点共享 PG + LB 故障摘流与恢复演练通过。

## 3. 已实现：v0.66

Spec：`docs/specs/sandbox-deployment-gates-v0.66.md`

- `SANDBOX_LOCAL_PACKS` 默认空，仅在 `MOCK_LLM=true` 时生效。
- 真实模型模式下 `CUSTOM_TOOLS_EXEC=local/auto` 归一为 `sandbox` 并限频告警；
  沙箱不可达时返回 `sandbox-down`，不加载工具，不回退主进程。
- `build_tool()` 本地白名单分支增加 `MOCK_LLM` 条件；真实模式 KB 工具全部
  走沙箱。
- preflight 新增/收紧：`sandbox.local_exec`、`sandbox.local_packs`、
  `sandbox.kb_deps`；空网关 master key 与云端模型/任意网关 fallback 均 fail；
  签名与 Secure Cookie 检查保留。
- 沙箱依赖锁定 `numpy==2.5.4`、`fastembed==0.9.1`、`onnxruntime==1.32.0`；
  三个 KB 包 manifest 同步声明 `numpy`/`fastembed`。
- `sandbox/Dockerfile` 构建期预热 fastembed 模型到 `/opt/fastembed-cache`
  （失败仅 WARNING），运行期 `HF_HUB_OFFLINE=1`；
  `docker/docker-compose.sandbox.yml` 只读挂载 `../kb:/kb:ro` 并注入 KB 目录
  与缓存变量。
- 文档已更新 `.env.example`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、
  `docs/DEPLOY_RUNBOOK.md`。

## 4. 验证

- v0.65 自动化 S1–S13、S15 通过；S14 两节点共享 PG + LB 真实演练通过。
- v0.66 验收 S1–S16 全部通过：真实容器 KB 检索、HTTP/HTTPS 出网封锁、
  错误令牌 401、包篡改 preflight fail。
- 本地开发分支全量：`2175 passed / 31 skipped / 4 warnings`。
- 公开基线定向：`145 passed`（44.12s）。

## 5. 待办

- v0.65/v0.66 已同步到公开基线 `master`；如网络恢复后尚未推送，执行
  `git -C .sync-master push origin master`。
- 下一项按 `docs/PLAN.md` 继续推进。

## 6. 关键文件

```text
server/readiness.py                       readiness 检查注册表与并发探活
server/main.py                            liveness/readiness 端点与认证早放行
server/config.py                          readiness 与沙箱执行配置
server/custom_tools.py                    真实模式执行边界与沙箱探活
server/preflight.py                       生产 preflight 门禁
sandbox/Dockerfile                        模型预热与离线运行
sandbox/requirements.base.txt             KB 依赖版本锁定
docker/docker-compose.sandbox.yml         KB 只读挂载与环境变量
packs/{core-knowledge,kb-demo,kb-finance-demo}/pack.yaml
tests/test_health_readiness_v065.py       v0.65 自动化验收
tests/test_sandbox_deployment_assets_v066.py  v0.66 资产门禁验收
docs/HEALTH_READINESS.md                  负载均衡探针契约与演练
docs/specs/health-readiness-v0.65.md      v0.65 spec 与验证记录
docs/specs/sandbox-deployment-gates-v0.66.md  v0.66 spec 与验证记录
```

## 7. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -4
Get-NetTCPConnection -LocalPort 7100 -State Listen
kiri ps
```

预期：公开基线工作树分支 `master`；v0.66 已提交；7100 未监听；
`poc-sandbox` 运行中。

## 8. 续接提示

```text
先读 docs/HANDOFF.md。v0.65 liveness/readiness 与 v0.66 沙箱/部署安全门禁
已同步到公开基线 master（0c96997、7f0f5dc）；本地开发分支
local/domain-packs 含内部领域包，永不推送。
```
