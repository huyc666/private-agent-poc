# Spec — 沙箱与部署安全门禁（v0.66）

> 状态：**已批准**（2026-12-14）。
> 来源：`docs/PLAN.md` 9.6，依赖 7.4（沙箱镜像自动构建）。

## 1. 背景与问题

v0.65 已完成 liveness/readiness 与流量治理。下一项是 PLAN 9.6：
沙箱与部署安全门禁。当前仍有以下缺口：

1. `SANDBOX_LOCAL_PACKS` 默认把 `core-knowledge,kb-demo,kb-finance-demo`
   放回主进程执行，原因是沙箱镜像没有 `numpy/fastembed`。这使知识库工具
   绕过了 PLAN 9.6 要求的统一沙箱边界。
2. 真实模型模式下仍允许显式 `CUSTOM_TOOLS_EXEC=local`，`auto` 也可在
   沙箱不可达时回退本地；生产 preflight 只在 `sandbox.exec_mode` 中
   间接覆盖，没有独立的“本地执行例外”失败项。
3. `sandbox.deps` 只做 `warn`，知识库检索依赖没有进入生产门禁。
4. `gateway/litellm_config.yaml` 自带 POC 默认 master key 与 DeepSeek
   云端 fallback；preflight 对空 master key 只 `warn`，对云端 fallback
   也只 `warn`，生产可能带着默认密钥或云端回退上线。
5. 沙箱容器只读挂载了 `custom_tools`、`packs` 与 `formula_eval.py`，
   没有挂载 `kb/`；三个 KB 工具在沙箱内找不到 `kb.db`。
6. 沙箱镜像没有预置 embedding 模型缓存；即使安装了 `fastembed`，运行期
   无出网也无法首次下载模型。

目标：消除主进程执行例外，真实模型模式下自定义工具只能走沙箱；生产
preflight 对本地执行例外、未验签包、非 Secure Cookie、默认网关密钥和
未批准的云端 fallback 给出 `fail`；知识库检索全部在沙箱通过；HTTP 直连
与包篡改验收通过。

## 2. 目标与非目标

### 2.1 目标

- `SANDBOX_LOCAL_PACKS` 默认空集合；真实模型模式下即使配置了值也不得
  命中主进程执行，统一按沙箱 fail-closed。
- 真实模型模式下 `CUSTOM_TOOLS_EXEC` 的有效值只能是 `sandbox`；
  `local`/`auto` 不再允许回退主进程，preflight 给出独立失败项。
- 沙箱基础镜像预装知识库依赖（`numpy`、`fastembed`、`onnxruntime`），
  并在镜像内预置 embedding 模型缓存，运行期断网可检索。
- `docker/docker-compose.sandbox.yml` 只读挂载 `kb/` 到 `/kb`，通过
  `KB_COMMON_DIR/KB_HR_DIR/KB_FINANCE_DIR` 指向对应库。
- 生产 preflight 新增/收紧以下失败项：
  - 本地执行例外（`SANDBOX_LOCAL_PACKS` 非空）；
  - 真实模式显式本地/自动执行模式；
  - 知识库依赖在沙箱内缺失；
  - 网关 master key 为空或仍为 POC 默认值；
  - 网关配置含未批准的云端模型或 fallback。
- 保留并验证既有门禁：`PACK_SIGNING_KEY` 为空 fail、启用包未通过
  验签 fail、`AUTH_ENABLED=true` 且 `AUTH_COOKIE_SECURE=false` fail。
- 真实沙箱集成验证：
  - 三个 KB 工具（`search_common_knowledge`、`search_hr_knowledge`、
    `search_finance_knowledge`）均通过 `/run_tool` 在沙箱执行并返回结果；
  - 沙箱内 HTTP/HTTPS 直连外网被阻断；
  - 对已签名包做内容篡改后验签失败、整包不可用。

### 2.2 非目标

- 不新增沙箱运行时或替换容器隔离方案。
- 不修改知识库内容、检索算法或引用格式。
- 不引入镜像签名、SBOM、依赖漏洞扫描（PLAN 9.9）。
- 不实现全 API 限流、费用配额或模型超时（PLAN 9.7）。
- 不改变 `/api/health`、`/api/liveness`、`/api/readiness` 的 v0.65 契约。
- 不把 `PACK_SIGNING_KEY` 写入仓库或日志；只检查是否配置。

## 3. 现状与影响面

| 组件 | 现状 | 本项影响 |
|---|---|---|
| `server/config.py:178` | `SANDBOX_LOCAL_PACKS` 默认三个 KB 包 | 默认改为空集合；保留显式配置但真实模式不生效 |
| `server/custom_tools.py:418` | 真实模式默认 sandbox，但显式 local/auto 可回退本地 | 真实模式强制 sandbox；local/auto 告警并 fail-closed |
| `server/custom_tools.py:631` | 命中 `SANDBOX_LOCAL_PACKS` 时 `make_local_tool()` | 仅在 Mock 开发模式允许；真实模式忽略该例外 |
| `server/preflight.py` | 缺本地执行例外检查；网关空 key/云端 fallback 仅 warn | 新增失败项并收紧为 fail |
| `sandbox/requirements.base.txt` | 只有 fastapi/uvicorn/opentelemetry | 增加 numpy/fastembed/onnxruntime 锁版本 |
| `sandbox/Dockerfile` | 不预置 embedding 模型 | 构建期下载模型到镜像内只读缓存 |
| `docker/docker-compose.sandbox.yml` | 未挂载 `kb/` | 只读挂载 `../kb:/kb:ro` 并注入 KB 目录变量 |
| 三个 KB 工具 | 依赖 `numpy`/`fastembed`，默认读仓库 `kb/<name>` | 沙箱内通过 `/kb/<name>` 读取 |
| `docs/DEPLOYMENT.md`、`docs/PRODUCTION.md` | 仍描述 KB 包本地白名单 | 更新为沙箱统一执行与门禁说明 |

## 4. 关键决策

| ID | 决策 | 理由与被否方案 |
|---|---|---|
| D1 | `SANDBOX_LOCAL_PACKS` 默认空；真实模型模式下该集合不生效 | 保留配置项兼容开发环境，但生产边界不能由包名白名单打开主进程执行。 |
| D2 | 真实模型模式下 `CUSTOM_TOOLS_EXEC` 只能是 `sandbox`；`local`/`auto` 在运行时按 sandbox 处理并告警 | 避免“配置错但能跑”的静默降级；开发回退仅保留在 `MOCK_LLM=true`。 |
| D3 | preflight 新增 `sandbox.local_exec`，直接检查原始配置，而不是只看解析后的执行模式 | 运行时已把 local/auto 纠正为 sandbox；若只看解析结果会漏报错误配置。 |
| D4 | preflight 新增 `sandbox.local_packs`，非空即 fail；Mock 模式也不放行 | 生产自检不应接受任何主进程执行例外；开发环境可不运行该检查。 |
| D5 | 知识库依赖放入 `sandbox/requirements.base.txt` 并锁版本，同时在 KB 包 `requires_modules` 声明 | base 保证默认镜像可用；manifests 让依赖诊断和自动构建保持同口径。 |
| D6 | KB 数据通过 `../kb:/kb:ro` 挂载，容器环境设置 `KB_COMMON_DIR=/kb/common`、`KB_HR_DIR=/kb/hr`、`KB_FINANCE_DIR=/kb/finance` | 不修改三个工具代码；只读挂载保持最小权限，且与现有 `KB_*_DIR` 契约一致。 |
| D7 | 构建期预置 embedding 模型到 `/opt/fastembed-cache`，运行期设 `EMBED_CACHE_DIR` 与 `HF_HUB_OFFLINE=1` | 沙箱运行期无出网，首次下载模型必失败；构建期可走内网镜像源。 |
| D8 | 模型缓存预置失败不阻断镜像构建，但 KB 依赖检查仍要求 `fastembed` 模块存在；检索保留 BM25 降级 | 避免模型下载源不可用导致整镜像无法构建；功能不静默消失，检索仍可用。 |
| D9 | 网关空 master key 与未批准云端 fallback 从 warn 提升为 fail | PLAN 9.6 明确要求生产 preflight 对默认密钥/云端回退 fail；warn 不足以阻止上线。 |
| D10 | 包签名与 Secure Cookie 沿用现有检查，不新增第二套逻辑 | `secrets.pack_signing`、`packs.trust`、`auth.cookie_secure` 已覆盖目标，只补验收测试防回退。 |
| D11 | HTTP 直连验收定义为沙箱出网封锁的真实容器测试，不新增应用层代理 | 现有 `entrypoint.sh` 已在容器网络命名空间封锁出站；用真实 `/run` 验证即可。 |

## 5. 技术方案

### 5.1 运行时执行边界

1. `server/config.py`：
   - `SANDBOX_LOCAL_PACKS` 默认值改为 `""`。
   - 注释说明该变量仅用于 Mock 开发，真实模式不生效。

2. `server/custom_tools.py`：
   - `exec_mode_config()` 在 `MOCK_LLM=false` 时把 `local`/`auto` 归一为
     `sandbox`，并打一次 60 秒限频 WARNING。
   - `build_tool()` 的本地白名单分支增加 `config.MOCK_LLM` 条件；真实模式
     即使 `SANDBOX_LOCAL_PACKS` 非空也走沙箱。
   - 沙箱不可达时仍返回 `sandbox-down`，不加载任何工具。

3. `server/preflight.py`：
   - 新增 `sandbox.local_exec`：`MOCK_LLM=false` 且原始
     `CUSTOM_TOOLS_EXEC` 为 `local/auto` 时 fail；Mock 时 skip。
   - 新增 `sandbox.local_packs`：集合非空时 fail，详情只显示包名。
   - 新增 `sandbox.kb_deps`：存在启用且声明 `knowledge_bases` 的包时，
     通过沙箱 `/modules` 检查 `numpy`、`fastembed`；缺失或不可达 fail。
     `--skip-network` 时 skip。
   - `secrets.gateway_master_key`：空值由 warn 改 fail。
   - `residual.gateway_fallback`：含云端模型或 fallbacks 时由 warn 改 fail。
   - 其余签名/Cookie 检查保持不变。

### 5.2 沙箱镜像与挂载

1. `sandbox/requirements.base.txt` 增加并锁定：

```text
numpy==2.5.4
fastembed==0.9.1
onnxruntime==1.32.0
```

2. `sandbox/Dockerfile`：
   - 增加 `ARG SANDBOX_EMBED_MODEL=BAAI/bge-small-zh-v1.5`。
   - 在安装依赖后执行一次模型预热，缓存目录固定为
     `/opt/fastembed-cache`；失败只打印 WARNING，不使构建失败。
   - 设置运行期 `EMBED_MODEL`、`EMBED_CACHE_DIR`、`HF_HUB_OFFLINE=1`。

3. `docker/docker-compose.sandbox.yml`：
   - 只读挂载 `../kb:/kb:ro`。
   - 注入 `KB_COMMON_DIR=/kb/common`、`KB_HR_DIR=/kb/hr`、
     `KB_FINANCE_DIR=/kb/finance`、`EMBED_CACHE_DIR=/opt/fastembed-cache`。

4. 三个 KB 包的 `requires_modules` 增加 `numpy`、`fastembed`，与 base
   依赖保持同口径。

### 5.3 生产门禁矩阵

| 检查 ID | 失败条件 | 处置 |
|---|---|---|
| `sandbox.local_exec` | 真实模式原始执行模式为 `local` 或 `auto` | 改 `CUSTOM_TOOLS_EXEC=sandbox` |
| `sandbox.local_packs` | `SANDBOX_LOCAL_PACKS` 非空 | 清空变量并重建沙箱 |
| `sandbox.exec_mode` | 有效模式不是 `sandbox`，或沙箱不可达 | 启动沙箱并设 `CUSTOM_TOOLS_EXEC=sandbox` |
| `sandbox.kb_deps` | 启用 KB 包但沙箱缺 `numpy/fastembed` | 重建沙箱镜像 |
| `secrets.pack_signing` | `PACK_SIGNING_KEY` 为空 | 配置随机密钥 |
| `packs.trust` | 启用包未通过验签 | 用 `tools/sign_pack.py` 重签 |
| `auth.cookie_secure` | 认证开启但 Cookie 非 Secure | 设 `AUTH_COOKIE_SECURE=true` |
| `secrets.gateway_master_key` | master key 为空或为 POC 默认值 | 生成随机密钥并同步 `LLM_API_KEY` |
| `residual.gateway_fallback` | 网关含云端模型或 fallbacks | 删除云端回退或换第二套自建模型 |

### 5.4 文档

- `docs/DEPLOYMENT.md`：删除“KB 包本地白名单”说明，改为沙箱挂载与依赖。
- `docs/PRODUCTION.md`：更新 preflight 表格与生产检查清单。
- `docs/DEPLOY_RUNBOOK.md`：补充沙箱镜像重建、模型缓存与 KB 验收命令。

## 6. 验收 ledger

| ID | 验收项 | 验证方式 |
|---|---|---|
| S1 | `SANDBOX_LOCAL_PACKS` 默认为空 | 单元测试读取配置与构造工具 |
| S2 | 真实模式本地白名单不生效，KB 包走沙箱 | 单元测试 monkeypatch 白名单并断言构造路径 |
| S3 | 真实模式 `local/auto` 归一为 sandbox，不可达时 `sandbox-down` | `tests/test_custom_tools.py` 矩阵 |
| S4 | `sandbox.local_exec` 对 local/auto fail，Mock skip | `tests/test_preflight.py` |
| S5 | `sandbox.local_packs` 非空 fail | `tests/test_preflight.py` |
| S6 | 包签名为空、启用包未验签、篡改包 fail | `tests/test_preflight.py`、`tests/test_packsign.py` |
| S7 | Cookie 非 Secure fail | `tests/test_preflight.py` |
| S8 | 网关空 key、POC 默认 key、云端 fallback fail | `tests/test_preflight.py` |
| S9 | 沙箱镜像 `/modules` 返回 `numpy/fastembed` 为 true | 真实容器集成测试 |
| S10 | 三个 KB 工具全部通过 `/run_tool` 在沙箱返回结果 | 真实容器集成测试 |
| S11 | 沙箱内 HTTP/HTTPS 直连外网均被阻断 | `tests/test_integration_docker.py` |
| S12 | 已签名包内容篡改后 trust 变 invalid，preflight fail | 单元测试 + 真实 preflight |
| S13 | 生产基线在全部门禁满足时 `ok=true` | `tests/test_preflight.py` |
| S14 | `--skip-network` 不发起 KB 依赖探测且标记 skip | `tests/test_preflight.py` |
| S15 | 文档更新完成，不出现主进程白名单指引 | 文档检索 |
| S16 | 全量回归通过，真实沙箱验收记录留档 | `pytest` + 手工演练 |

## 7. 实施顺序

1. 先写红测试：配置默认值、真实模式边界、preflight 新检查、KB 沙箱集成。
2. 调整 `server/config.py` 与 `server/custom_tools.py` 执行边界。
3. 调整 `server/preflight.py` 门禁与检查注册表。
4. 更新沙箱依赖、Dockerfile、compose 挂载与 KB 包清单。
5. 跑单元测试与全量回归。
6. 重建沙箱镜像，执行三个 KB 工具的真实容器验收、出网封锁与篡改演练。
7. 更新文档并记录验收结果。

## 8. 验证记录

### 8.1 自动化测试

- 红测试（实现前）：`tests/test_preflight.py`、`tests/test_custom_tools.py`、
  `tests/test_tool_import_guard.py`、`tests/test_integration_docker.py`、
  `tests/test_sandbox_deployment_assets_v066.py` 共 **13 failed / 104 passed**
  （9.70s）。失败项均为预期缺口：真实模式仍走本地执行、网关空 key/云端
  fallback 仍为 warn、新增 preflight ID 不存在、沙箱资产与 KB manifest 未更新。
- 实现后定向：上述专项 5 个文件共 **129 passed**（14.45s）。
- 相邻回归：**194 passed / 2 skipped**（234.66s）。
- 全量回归：`python -m pytest -q` → **2175 passed / 31 skipped /
  4 warnings**（1002.94s），警告仅为 ldap3 与 LangGraph 弃用提示。
- S12 包篡改：`test_packs_trust_flags_tampered_pack` 使用真实
  `packsign.sign_pack_files()` 签名后篡改 `pack.yaml`，断言
  `packs.trust` 为 fail 且详情包含包名；未使用伪造信任状态。
- S13 生产基线：`test_baseline_all_checks_and_no_fail` 在全部门禁满足时
  断言 `ok=true` 且无 fail。
- S14 `--skip-network`：`test_network_checks_skipped_without_network` 断言
  `sandbox.kb_deps` 为 skip，且不调用沙箱网络探针。

### 8.2 真实沙箱验收

- 镜像构建：`docker compose -f docker/docker-compose.sandbox.yml build`
  成功；构建期通过 `SANDBOX_HF_ENDPOINT=https://hf-mirror.com` 预热
  `BAAI/bge-small-zh-v1.5`，镜像内 `/opt/fastembed-cache` 约 91MB；
  容器 `/health` 返回 200。
- 真实容器集成：`RUN_DOCKER_TESTS=1 pytest tests/test_integration_docker.py`
  中沙箱相关 7 项全部通过，包含：
  - `/modules?names=numpy,fastembed` 两项均为 true（S9）；
  - `search_common_knowledge`、`search_hr_knowledge`、
    `search_finance_knowledge` 三个 KB 工具经 `/run_tool` 返回结果，
    无「索引不存在」「沙箱执行失败」（S10）；
  - 容器内访问 `http://example.com` 与 `https://www.baidu.com` 均被
    出网规则阻断（S11）；
  - 错误令牌请求返回 401，子进程环境清除与代码/包工具执行用例通过。
- 说明：同一集成文件中的 Langfuse（3100）与 Postgres（5432）用例因对应
  集成服务未启动而报连接/连接池错误，与沙箱改动无关；沙箱用例全部通过。

### 8.3 文档与门禁检索

- 已更新 `.env.example`、`docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、
  `docs/DEPLOY_RUNBOOK.md`；`docs/DEPLOYMENT.md` 已移除“沙箱不部署时自定义
  工具回退本地执行”的旧描述，真实模式明确为 fail-closed。
- 在 `.env.example` 与 `docs/DEPLOYMENT.md`、`docs/PRODUCTION.md`、
  `docs/DEPLOY_RUNBOOK.md` 检索 `SANDBOX_LOCAL_PACKS`：仅保留“默认空、
  真实模式不生效、仅 Mock 开发使用”的说明，无生产主进程白名单指引。
- `sandbox/Dockerfile` 增加 `SANDBOX_HF_ENDPOINT`，资产测试同步断言镜像
  预热走可配置镜像源；运行期仍为 `HF_HUB_OFFLINE=1`。
