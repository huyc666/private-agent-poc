# 代码沙箱运维手册

适用版本：v0.77+。面向部署方运维与 FDE，覆盖沙箱的构建、令牌、出网封锁、
限额、依赖与故障处置。安全设计背景见 `docs/SECURITY.md` 第三章，
首次部署步骤见 `docs/DEPLOYMENT.md` 步骤 3。

## 1. 它在链路上的位置

```text
浏览器 / 连接器
      │
   Agent (7100)  ──HTTP + X-Sandbox-Token──▶  沙箱 (127.0.0.1:9001)
      │                                          │
   packs/ custom_tools/ kb/ ──只读挂载──────────▶ │ 子进程 python -I
                                                  ▼
                                          无出网（iptables DROP）
```

- Agent 侧配置：`CUSTOM_TOOLS_EXEC`（`sandbox` / `local` / `auto`）
- 沙箱侧配置：`SANDBOX_AUTH_TOKEN`、`SANDBOX_RUN_TIMEOUT`
- 只监听 `127.0.0.1:9001`，不对外暴露；跨机部署需自行决定暴露方式并加固

`CUSTOM_TOOLS_EXEC` 的三种取值：

| 值 | 行为 | 适用 |
|---|---|---|
| `sandbox` | 只走沙箱；沙箱不可达时自定义工具全部清空（fail-closed） | 生产 |
| `auto` | 真实模式（`MOCK_LLM=false`）下等价于 `sandbox` | 兼容旧配置 |
| `local` | 主进程内执行，**无隔离** | 仅本地开发 |

真实模式下选 `local`，preflight 的 `sandbox.local_exec` 会 fail，
`sandbox.exec_mode` 也会 fail。这不是可以「先跑起来再说」的项。

## 2. 容器约束一览

`docker/docker-compose.sandbox.yml` 固化了六层约束，改这个文件前先读注释：

> 本文命令用 `kiri`（本机容器运行时，Docker 兼容）。`docker` CLI 的 context
> 已指向 kiri，两者可互换；客户环境若用原生 Docker，把 `kiri` 换成
> `docker` 即可，参数一致。

| 约束 | 值 | 作用 |
|---|---|---|
| 端口 | `127.0.0.1:9001:9000` | 只绑回环，不暴露到网络 |
| 根文件系统 | `read_only: true` | 运行期不可写镜像层 |
| 临时目录 | `tmpfs /tmp:size=64m` | 唯一可写位置，重启即清 |
| 能力 | `cap_drop: [ALL]` + `NET_ADMIN/SETUID/SETGID` | `NET_ADMIN` 只给 entrypoint 建 iptables，`SETUID/SETGID` 用于降权到 `sandbox` 用户 |
| 提权 | `no-new-privileges:true` | 子进程无法再提权 |
| 资源 | `mem_limit 2g`、`cpus 1.0`、`pids_limit 64` | 单容器上限（v0.87 起放宽，见 §2.1） |

运行期环境：`SANDBOX_RUN_TIMEOUT=15`（单次执行超时）、`MAX_OUTPUT=8000`
（输出截断）、`HF_HUB_OFFLINE=1`（禁止联网下载模型）。

只读挂载：

| 宿主路径 | 容器内 | 用途 |
|---|---|---|
| `custom_tools/` | `/tools:ro` | 对话式创建的自定义工具 |
| `packs/` | `/packs:ro` | 领域包工具 |
| `kb/` | `/kb:ro` | 知识库数据（`common` / `hr` / `finance`） |
| `server/formula_eval.py` | `/app/formula_eval.py:ro` | 公式求值辅助 |

**不要把 `internal` 网络用在这里。** compose 注释已写明：`internal` 网络下
docker-proxy 无法桥接，`127.0.0.1:9001` 不会监听。出网封锁靠 entrypoint
里的 iptables，不靠网络模式。

### 2.1 资源放宽与精排服务（v0.87，PLAN 18.3）

启用知识库精排后，容器内多一个常驻的模型服务（`sandbox/rerank_server.py`）：

| 项 | 值 | 说明 |
|---|---|---|
| 监听 | 容器内 `127.0.0.1:9002` | **不发布宿主端口**，宿主经 `/rerank` 代理访问 |
| 进程 | 单线程 `HTTPServer` + 1 个启动期初始化线程 | 非 ThreadingHTTPServer，避免并发抢内存 |
| 资源 | `mem_limit 2g`、`cpus 1.0` | 原 256m/0.5 放不下 cross-encoder（约 0.57 GB 权重） |
| 线程数 | `OMP_NUM_THREADS=1`、`TOKENIZERS_PARALLELISM=false`、`RAYON_NUM_THREADS=1` | 防止隐式线程池把 `pids_limit 64` 顶穿 |
| 探活 | `GET /rerank/health`（带 `X-Sandbox-Token`） | 四态：`disabled`/`loading`/`model_unavailable`/`ready` |
| 模型 | 构建期 `SANDBOX_RERANK_MODEL` 预下载到 `/opt/fastembed-cache` | 运行期 `HF_HUB_OFFLINE=1`，不联网 |

**隔离强度实质下降**（P6 已裁决并接受）：内存约 8 倍、CPU 翻倍。只读根文件系统、
`cap_drop: ALL`、`no-new-privileges`、`tmpfs`、出网 DROP 五项不变；但同 UID 的
工具子进程理论上可读 `/proc/<pid>/environ` 或直连 loopback 9002——本部署不声称
容器内强隔离，跨租户隔离靠「一租户一容器」。

不启用精排时（`RERANK_ENABLED=0`，默认）模型服务进程**仍会启动**（入口脚本不解析开关，
一律拉起并跑探针），但服务不加载模型：`/rerank/health` 返回 200 `enabled:false, ready:false`，
探针立即以 0 通过，不占模型内存（RSS 仅解释器本身）；compose 的 `mem_limit` 是上限而非预占。

`pids_limit 64` 的核算：uvicorn 1 + 精排服务主线程 1（+ 初始化线程 1）+ 每次工具
调用的 `python -I` 子进程 + AnyIO 线程池。实测触顶再评估调到 96。

## 3. 日常检查（30 秒）

```powershell
# 1) 容器在跑、健康
kiri ps --filter name=poc-sandbox
curl -s http://127.0.0.1:9001/health
# 期望：{"status":"ok","timeout":15,"tools_dir":"/tools","packs_dir":"/packs"}

# 2) Agent 视角的执行模式
curl -s http://127.0.0.1:7100/api/health | ConvertFrom-Json | Select-Object custom_tools_exec
# 期望：sandbox

# 3) 鉴权真的开着（不带令牌应 401）
curl -s -o NUL -w "%{http_code}`n" -X POST http://127.0.0.1:9001/run `
  -H "Content-Type: application/json" -d '{\"code\":\"print(1)\"}'
# 期望：401
```

`/health` 是**免认证**的，只返回状态与目录，不返回令牌或挂载细节；
`/run` 与 `/run_tool` 才需要 `X-Sandbox-Token`。

## 4. 出网封锁验证

entrypoint 在启动 uvicorn 前执行三条规则：

```sh
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -j DROP
```

即「回环放行 + 已建立连接放行 + 其余全丢」。验证方法：

```powershell
# 带令牌执行一段会出网的代码，应超时或被拒
$token = (Select-String -Path .env -Pattern '^SANDBOX_AUTH_TOKEN=(.+)$').Matches[0].Groups[1].Value
curl -s -X POST http://127.0.0.1:9001/run `
  -H "Content-Type: application/json" -H "X-Sandbox-Token: $token" `
  -d '{\"code\":\"import socket;s=socket.create_connection((\\\"1.1.1.1\\\",80),timeout=3);print(\\\"REACHED\\\")\"}'
# 期望：输出里是超时/网络不可达异常，而不是 REACHED
```

也可以在容器内直接看规则：

```powershell
kiri exec poc-sandbox iptables -L OUTPUT -n
```

预期三条：`ACCEPT lo`、`ACCEPT ctstate RELATED,ESTABLISHED`、`DROP all`。

**回归演练**：升级镜像或改 entrypoint 后必须重跑一次上面的出网用例。
这是 P11 评价里 B 类「沙箱出网封锁重放」的证据来源。

## 5. 令牌一致性

三处必须同值，任何一处不一致都会导致「Agent 调工具全部 401」：

1. 仓库根 `.env` 的 `SANDBOX_AUTH_TOKEN`（Agent 读）
2. 沙箱容器的环境变量（compose 从 shell 环境或 `docker/.env` 解析）
3. 若用 `kiri run` 手工起容器，命令行 `-e SANDBOX_AUTH_TOKEN=...`

推荐固定做法：

```powershell
$env:SANDBOX_AUTH_TOKEN = (Select-String -Path .env -Pattern '^SANDBOX_AUTH_TOKEN=(.+)$').Matches[0].Groups[1].Value
kiri compose -f docker/docker-compose.sandbox.yml up -d --force-recreate
```

令牌轮换的完整步骤见 `docs/KEY_ROTATION.md` 第 6 节。

`SANDBOX_OPEN_MODE=true` 是**仅为兼容存量**的逃生口：它让沙箱接受无令牌
调用。生产环境必须为 `false`，否则 preflight 的 `sandbox.auth` fail。

## 6. 依赖与镜像构建

### 6.1 依赖从哪来

只有 `pack.yaml` 里声明了 `requires_modules` 的**已启用**包，才会进入
沙箱依赖清单。流程（`server/sandbox_build.py`）：

1. 汇总已启用包的 `requires_modules` → `{模块名: [声明它的包]}`
2. 模块名按白名单正则 `^[A-Za-z_][A-Za-z0-9_.\-]*$` 过滤，非法名剔除并告警
3. 原子写入 `sandbox/requirements.pack.txt`（文件头三行注明「请勿手工编辑」）
4. `docker compose build --build-arg SANDBOX_PIP_INDEX_URL=...` 后 `up -d`

未声明依赖的包不需要重建镜像——纯 Python 标准库工具直接可用。

### 6.2 两种触发方式

**控制台**：「代码沙箱」页 →「预演依赖」（dry run）→ 确认清单 →「重建镜像」。

**命令行**：

```powershell
# 预演：只写清单，不动容器
curl -s -X POST http://127.0.0.1:7100/api/admin/sandbox/rebuild `
  -H "Content-Type: application/json" -H "Authorization: Bearer <admin-key>" `
  -d '{\"dry_run\": true}'

# 真实重建
curl -s -X POST http://127.0.0.1:7100/api/admin/sandbox/rebuild `
  -H "Content-Type: application/json" -H "Authorization: Bearer <admin-key>" `
  -d '{\"dry_run\": false, \"recreate\": true}'
```

对话里让 Agent 调 `rebuild_sandbox_image` 也可以，但要过审批门。

### 6.3 时间与失败

| 环节 | 超时 | 失败表现 |
|---|---|---|
| pip 安装 + 构建 | `SANDBOX_BUILD_TIMEOUT`（默认 900 秒） | `镜像构建失败（退出码 N，详见 output）` |
| 容器重启 | 120 秒 | `镜像已构建但容器重启失败（退出码 N）` |
| 精排模型预热 | 构建期无独立超时 | 失败仅 `WARNING: rerank model preload skipped`，不阻断构建（精排届时不可用） |
| 无 docker | — | `未找到 docker 命令，无法构建沙箱镜像` |

构建期间 `poc-sandbox` 会短暂不可用，工具调用中断。**生产放在维护窗口**，
控制台页面也这么提示。

国内网络下 `SANDBOX_PIP_INDEX_URL` 默认指向清华源；`sandbox/Dockerfile`
的 apt 层固定 `Acquire::ForceIPv4=true`——IPv6 不通的环境下不加这个会挂死
超过 18 分钟（已踩坑）。

### 6.4 镜像版本与 `/modules`

Agent 通过 `GET /modules?names=a,b,c` 判断模块是否齐备（一次最多 64 个，
只返回布尔值，不泄露版本）。探测结果缓存 30 秒。

旧镜像没有这个端点，会返回 404。此时 `sandbox_build.py` 记一条
`[sandbox-build] 沙箱镜像缺少 /modules 端点（镜像版本过旧，请重建沙箱镜像）`
并返回 `None`——按 fail-closed 处理，视为「依赖全部缺失」。处置就是重建镜像。

### 6.5 依赖缺失的判定口径

`missing_modules()` 返回 `(缺失列表, 口径)`，口径有三种：

| 口径 | 含义 |
|---|---|
| `local` | 主进程执行模式，直接 `importlib.util.find_spec` |
| `sandbox` | 沙箱可达，按 `/modules` 结果判定 |
| `sandbox-down` | 沙箱不可达，**全部视为缺失**（fail-closed） |

`sandbox-down` 下自定义工具会被整体清空，`/api/health` 的
`custom_tools_exec` 会显示 `sandbox-down`。这不是「工具坏了」，是设计如此。

## 7. 限额调整

### 7.1 单次执行超时

`SANDBOX_RUN_TIMEOUT`（compose 环境变量，默认 15 秒）。超时后子进程被杀，
返回 `{"error": "执行超时（>15s），已终止"}`。

调大前先想清楚：这是**单次工具调用**的上限，不是整轮对话。整轮受
`CHAT_TURN_TIMEOUT`（默认 300 秒）约束。把沙箱超时调到 60 秒，意味着
一个卡死的工具能占住 60 秒的对话并发槽。

改完必须重建容器（环境变量不热更新）：

```powershell
$env:SANDBOX_RUN_TIMEOUT = "30"
kiri compose -f docker/docker-compose.sandbox.yml up -d --force-recreate
```

### 7.2 CPU / 内存 / 进程数

改 compose 的 `cpus` / `mem_limit` / `pids_limit`。参考口径：

- 沙箱的 `/run`、`/run_tool` 是同步 `def`，FastAPI 交给线程池执行，
  所以**并发能力受 `cpus` 与 `pids_limit` 双重约束**：0.5 核大约能扛
  单路 CPU 密集工具，多路并发会排队变慢，而不是直接失败
- `pids_limit 64` 要留够 Python 子进程 + 线程；调小会导致 `fork` 失败
- 内存 256m 是「能跑 pandas 小表」的下限；装重依赖（numpy/scipy）后
  需要同步上调，否则会被 OOM kill

调整后跑一次真实工具调用确认，不要只看 `/health`。

### 7.3 与对话并发的关系

沙箱不是对话并发的瓶颈，`CHAT_GLOBAL_CONCURRENCY`（默认 8）才是。
沙箱侧的经验值：单个 0.5 核容器可支撑约 8 路并发工具调用（每次 15 秒内），
再高就调 `cpus`。容量公式见 `docs/DEPLOYMENT.md` 步骤 5f。

## 8. 故障处置

| 现象 | 判定 | 处置 |
|---|---|---|
| `/api/health` 的 `custom_tools_exec` = `sandbox-down` | 沙箱不可达 | `kiri ps` 看容器；`kiri logs poc-sandbox --tail 50`；确认 9001 在监听 |
| 工具调用报 401 | 令牌两侧不一致 | 按第 5 节重新注入令牌并重建 |
| `/run` 返回 503 `sandbox auth token not configured` | 容器侧没拿到令牌 | compose 的 `${SANDBOX_AUTH_TOKEN:-}` 没解析到，改用显式 `$env:` 注入 |
| 工具报「模块缺失」 | 镜像没装该依赖 | 确认包 `requires_modules` 已声明 → dry run 看清单 → 重建镜像 |
| 日志出现 `/modules` 404 | 镜像过旧 | 重建镜像 |
| 构建卡在 apt | IPv6 不通 | 确认 Dockerfile 里 `Acquire::ForceIPv4=true` 仍在 |
| 构建卡在 pip | 源不可达 | 换 `SANDBOX_PIP_INDEX_URL` 或走内网镜像 |
| 执行报「执行超时」 | 工具本身慢 | 先优化工具；确需更长时间再调 `SANDBOX_RUN_TIMEOUT` |
| 容器反复重启 | 镜像坏了 / entrypoint 失败 | `kiri logs` 看 iptables 是否因缺 `NET_ADMIN` 报错 |
| OOM（容器被 kill） | 内存不够 | 上调 `mem_limit`，或让工具分块处理 |

排查顺序固定：**容器在不在 → `/health` 通不通 → 令牌对不对 → 依赖齐不齐 →
工具本身有没有问题**。前四步都能用一条 curl 判定，不要一上来就读工具代码。

## 9. 升级与回滚

沙箱镜像是独立制品，升级不影响 Agent：

```powershell
# 升级前留基线（HANDOFF 里记录的是 sha256）
kiri tag poc-sandbox:latest poc-sandbox:backup-$(Get-Date -Format yyyyMMdd)

# 重建
# （走第 6.2 节的 rebuild 接口，或 kiri compose build && up -d）

# 验证三件事
curl -s http://127.0.0.1:9001/health
# 出网封锁用例（第 4 节）
# 一个真实工具调用

# 回滚
kiri tag poc-sandbox:backup-20261217 poc-sandbox:latest
kiri compose -f docker/docker-compose.sandbox.yml up -d --force-recreate
```

镜像里卸载了 pip/setuptools 并删除 ensurepip（v0.75 漏洞门禁），所以
**不能在运行中的容器里 `pip install`**。加依赖只能走「声明 → 重建」。

## 10. 上线前核对表

- [ ] `CUSTOM_TOOLS_EXEC=sandbox`，`SANDBOX_OPEN_MODE=false`
- [ ] 容器只绑 `127.0.0.1:9001`，`read_only`、`cap_drop ALL`、
      `no-new-privileges` 均在
- [ ] 不带令牌 `POST /run` 返回 401
- [ ] 出网用例未返回 `REACHED`
- [ ] `sandbox.reachable`、`sandbox.auth`、`sandbox.exec_mode`、
      `sandbox.local_exec`、`sandbox.local_packs` 全 pass
- [ ] `sandbox.deps` 无缺失（或已确认缺失项不影响启用包）
- [ ] 镜像 sha256 记入交接记录，保留上一版 tag 作回滚
- [ ] `SANDBOX_LOCAL_PACKS` 为空（生产不允许本地包目录绕过）
