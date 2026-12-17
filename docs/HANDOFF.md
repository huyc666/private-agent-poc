# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.75**（2026-12-16），镜像摘要固定 + 镜像漏洞门禁 + 离线制品
  （PLAN 9.9 第二部分，9.9 至此全部交付）。
- 分支：`master`（公开基线）；v0.75 已提交并推送到 `origin/master`。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 全量回归在本地开发分支执行；master 与之一致（差异仅为内部监管领域包）。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 换行：`.gitattributes` 为 `* text=auto eol=lf`，仓库本地 `core.autocrlf=false`。
- 推送网络：只用直连（仓库级 `http.proxy`/`https.proxy` 已置空）；直连不可达
  时暂停推送等恢复，不用代理绕行。
- **待推送**：master 领先 `origin/master` 若干文档提交（推送规范 + 交接记录）；
  直连恢复后 `git -C .sync-master push origin master` 即可。
- 全量回归：**2299 passed, 32 skipped, 7 warnings in 651.71s**（`.venv` 内执行）。
- 镜像：`poc-sandbox:latest` = `sha256:e505443e5950`（已按新 Dockerfile 重建），
  `poc-sandbox:v074` 保留作回滚基线。

## 2. 已实现：v0.75

Spec：`docs/specs/image-pinning-v0.75.md`（已验收，D1–D8 / AC1–AC6）

- `docker/image-pins.json`：9 个外部镜像的 `reference` / `index_digest` /
  `platform_digests` / `resolved_at`，外加 `local_builds`（沙箱构建后 image id）。
  `pgsty/minio` 记 `replaces: minio/minio:latest`。
- 5 个 compose 的 `image:` 全部改为 `repo:tag@sha256:<index digest>`。
- `tools/pin_images.py`：`--write` 解析并回写 pins 与 compose；
  `--check [--offline]` 比对 registry 当前摘要（离线只校验自洽），退出 0/1/2。
  支持 `PAP_DOCKER_HUB_MIRROR` 走国内镜像站。
- `tools/image_scan.py`：Trivy 扫描 → `docs/sbom/image-scan-v0.75.json`。
  门禁：`CRITICAL`/`HIGH` 且 `FixedVersion` 非空 → 阻断；无修复版本 → 告警。
  白名单 `docs/sbom/image-scan-allowlist.json` 必须带 `reason` + `expires`。
  扫描前清 `fanal` 缓存规避 `unknown diffID`。
- `tools/offline_bundle.py`：wheelhouse（`--require-hashes`）+ `docker save`
  镜像 tar + `requirements.lock` 副本 + `install.sh` + `MANIFEST.json`；
  `--verify` 校验 sha256；`--skip-wheels` / `--skip-images` / `--images` 可选。
- `sandbox/Dockerfile`：
  - `ARG SANDBOX_APT_MIRROR=https://mirrors.ustc.edu.cn`，构建期改写
    `debian.sources`，全部 apt 命令带 `Acquire::ForceIPv4=true`；
  - `apt-get upgrade` 补 OS 包，装 iptables；
  - 装完依赖后 `pip uninstall -y pip setuptools` 并删 `ensurepip`。
- `server/preflight.py`：新增 `images.pins`（本地静态，零网络），
  compose 缺摘要 / 摘要不在清单 → fail。
- 文档：`docs/DEPLOYMENT.md` 步骤 11（离线制品、升级、回滚、镜像门禁、演练记录）、
  `docs/PLAN.md` 9.9 标记完成、README 版本与版本记录。

## 3. 验证

- `python tools/pin_images.py --check --offline` → 9 个引用通过，退出 0；
  联网 `--check` 与 registry 逐个比对一致。
- `python tools/image_scan.py --image poc-sandbox:latest` → 201 条
  （CRITICAL=0 / HIGH=49 / MEDIUM=60 / LOW=72 / UNKNOWN=20），
  **可修复的 CRITICAL/HIGH = 0**，退出 0。旧镜像同口径有 11 条可修复 HIGH
  + 6 条 pip 漏洞。
- `python tools/offline_bundle.py --out dist/offline-v0.75` → 150 文件 / 516.2 MB
  （144 wheel 85.2 MB，4 个镜像 tar 431.8 MB）；`--verify` 全部 sha256 一致。
- 干净 venv 离线安装 144 包成功（159s），`from server import main, preflight`
  可导入；`preflight --skip-network` 中 `supply.lock` / `images.pins` 均 pass。
- 升级/回滚演练：v0.74 → v0.75 → 回滚 v0.74，三阶段 `/health` 与 `/run`
  均 200（`output=5`）；v0.75 内 `import pip` 为 `ModuleNotFoundError`。
- `docker build --no-cache` 全量 424s（apt 9s；改国内源前 apt 会挂死 >18 分钟）。
- `tests/test_supply_chain_v075.py` **26 passed**；与 v0.74 合并 50 passed；
  全量 **2299 passed / 32 skipped**（651.71s）。

## 4. 待办

- 依赖跟踪：`fastmcp 4.x`（等 mcp 2.x 生态）、`langfuse 5.x`、`orjson`
  上游修复版；上游一有修复就重跑 `tools/lock_deps.py` + 全量回归。
- 镜像侧：`python:3.12-slim` 仍有 49 条无修复 HIGH（util-linux / sqlite /
  ncurses / perl-base），等 Debian 补丁后重建基础镜像并重跑 `image_scan.py`。
- `pgsty/minio` 是社区构建；官方 `minio/minio` 恢复可达后应回切并更新 pins。

## 5. 关键文件

```text
docker/image-pins.json                        镜像摘要清单（本版新增）
tools/pin_images.py                           摘要解析/回写/校验（本版新增）
tools/image_scan.py                           Trivy 镜像门禁（本版新增）
tools/offline_bundle.py                       离线制品打包/校验（本版新增）
docs/sbom/image-scan-v0.75.json               镜像扫描报告（本版新增）
docs/sbom/image-scan-allowlist.json           门禁白名单（本版新增，当前为空）
docs/sbom/pap-0.75.cdx.json                   SBOM（147 组件）
docker/docker-compose*.yml                    镜像已固定摘要
sandbox/Dockerfile                            国内 apt 源 + OS 补丁 + 去 pip
server/preflight.py                           新增 images.pins 检查
tests/test_supply_chain_v075.py               v0.75 用例（26）
docs/specs/image-pinning-v0.75.md             spec 与验证记录
docs/DEPLOYMENT.md                            步骤 11：离线/升级/回滚/门禁
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
.venv\Scripts\python.exe tools\pin_images.py --check --offline
.venv\Scripts\python.exe tools\lock_deps.py --check
```

预期：分支 `local/domain-packs`；工作区干净；7100 未监听；
摘要校验「9 个引用」通过；锁校验「一致」。
注意：`tools/*.py` 与 `pytest` 必须用 `.venv\Scripts\python.exe`，
系统 Python 3.12 缺 cyclonedx 且依赖版本旧，会让 v0.74 供应链用例误报。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.75 已实现：compose 全部镜像固定 index digest
（docker/image-pins.json + tools/pin_images.py）、Trivy 镜像门禁
（tools/image_scan.py，口径「有修复版本才阻断」）、离线制品
（tools/offline_bundle.py，wheelhouse + docker save + MANIFEST）、
沙箱镜像构建期补丁与去 pip、preflight images.pins。
实测：沙箱可修复高危 0、离线制品 150 文件校验通过、干净 venv 离线装 144 包、
升级/回滚三阶段健康检查全 200、全量 2299 passed。
已提交并推送（本地 2512dde，master c2e52b9）。
```
