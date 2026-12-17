# Spec — 镜像摘要固定、镜像漏洞门禁与离线制品（v0.75）

> 状态：**已实现**（2026-12-16）。来源：`docs/PLAN.md` 9.9 第二部分。
> 前置：v0.74（依赖锁 / SBOM / 依赖漏洞门禁，`docs/specs/supply-chain-lock-v0.74.md`）。

## 1. 背景与问题

v0.74 解决了 Python 依赖的可复现与漏洞门禁，但容器侧仍是三处缺口：

1. **镜像引用浮动**：`docker/*.yml` 里 8 个镜像用可变 tag
   （`vllm/vllm-openai:latest`、`langfuse/langfuse:3`、`minio/minio:latest` 等）。
   同一个 compose 文件在不同日期拉起的是不同镜像，现场无法复现，也无法审计
   「这个版本到底跑的是哪份二进制」。
2. **镜像漏洞无门禁**：v0.74 的门禁只看 Python 包，镜像自带的 OS 包
   （openssl / libc / util-linux）与基础镜像里的 pip、setuptools 完全没纳入判定。
3. **离线部署缺制品**：内网现场无外网，当前只能现场 `pip install` 与
   `docker pull`，既不可行也不可审计；升级与回滚没有可演练的物料。

## 2. 目标与非目标

### 2.1 目标

- 新增 `docker/image-pins.json`：记录每个镜像的 `reference`（原始 tag）、
  `index_digest`（多架构索引摘要）、`platform_digests`（amd64/arm64）、
  `resolved_at` 与解析所用 registry。
- 全部 compose 文件的 `image:` 改为 `<repo>@sha256:<digest>`；
  `tools/pin_images.py` 支持 `--check`（比对 registry 当前摘要，离线可 `--offline`）
  与 `--write`（重新解析并回写 pins 与 compose）。
- 新增 `tools/image_scan.py`：调用 Trivy 扫描镜像，输出
  `docs/sbom/image-scan-v0.75.json`；门禁口径见 §3 D3。
- 新增 `tools/offline_bundle.py`：产出 wheelhouse（`--require-hashes`）、
  镜像 tar（`docker save`）、`MANIFEST.json`（含 sha256）与校验子命令，
  供内网离线安装与回滚。
- 沙箱镜像构建期消除可修复漏洞：基础 OS 包 `apt-get upgrade`、pip/setuptools
  升级到无漏洞版本后**卸载 pip 与 setuptools**（运行期不需要，出网已封锁）。
- preflight 新增 `images.pins`（纯本地静态）：compose 中所有 `image:` 必须带
  `@sha256:`，且与 `docker/image-pins.json` 一致。
- `docs/DEPLOYMENT.md` 增加离线安装、升级与回滚演练步骤。

### 2.2 非目标

- 不引入镜像签名（cosign / notation）与镜像仓库（Harbor）建设，划入后续版本。
- 不替换 Langfuse / ClickHouse / vLLM 的版本选型，只固定当前已验证的摘要。
- 不为 Trivy 建立 CI 定时扫描；门禁仍是本地脚本 + 发布前人工执行。
- 不修复基础镜像中**上游无修复版本**的 OS 高危项（见 §7 已知边界）。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 用「多架构 index digest」而非平台 manifest digest 固定 compose 引用 | compose 拉取时由运行时按本机架构选 manifest；写 index digest 才能同时支持 amd64/arm64。平台 digest 另存 pins 供审计与离线导出 |
| D2 | `minio/minio` 改用 `pgsty/minio`（同源社区构建）并固定摘要 | Docker Hub 官方 `minio/minio` 在本机可达的镜像站全部 403 DENIED，quay 镜像 401；`pgsty/minio` 实测可启动、`/minio/health/live` 200、环境变量契约一致。属显式替换，须在 pins 中记 `replaces` 字段。**项目决定长期采用该镜像，不计划回切官方**（2026-12-17 确认） |
| D3 | 镜像门禁按「是否有修复版本」判定，而非按严重级一刀切 | 实测 `python:3.12-slim`（debian 13.8）有 49 条 HIGH **上游无修复**（util-linux / sqlite / ncurses 家族）。一刀切会让门禁永远红灯，实际结果是门禁被绕过。口径：**CRITICAL 或 HIGH 且 `FixedVersion` 非空 → 阻断**；无修复版本的高危只告警并计入报告 |
| D4 | 门禁白名单必须带「理由 + 到期日」，过期即视为阻断 | 防止白名单变成永久豁免。格式 `docs/sbom/image-scan-allowlist.json` |
| D5 | 沙箱镜像在装完依赖后**卸载 pip / setuptools 并删除 ensurepip** | 实测这两者贡献了唯一 3 条「有修复版本」的漏洞（setuptools 70.3.0 随 pip 的 `_vendor` 分发）。沙箱出网已封锁、运行期不装包，卸载无功能影响，且缩小攻击面 |
| D6 | 构建期用 `apt-get upgrade` + `Acquire::ForceIPv4=true` | 实测容器内默认走 IPv6 会挂死；加 `ForceIPv4` 后 `apt-get update` 从 >18 分钟不完成变为 ~30 秒。升级后 OS 层「有修复版本」的高危从 11 条降到 0 |
| D7 | 离线制品用 wheelhouse + `docker save`，不用私有 registry | 内网现场通常没有 Harbor；tar + wheel 目录是最低依赖的交付形态，且可用 sha256 清单自校验 |
| D8 | preflight 只做静态校验（compose 文本 vs pins 文件），不联网比对 registry | 与 v0.74 的 `supply.lock` 同口径：preflight 契约是只读、2 秒内、零网络 |

## 4. 验收标准

- **AC1**：`docker/*.yml` 中每个 `image:` 均带 `@sha256:`；
  `python tools/pin_images.py --check --offline` 退出 0。
- **AC2**：`docker/image-pins.json` 覆盖全部 compose 镜像，含
  `reference`/`index_digest`/`platform_digests`/`resolved_at`；沙箱本地构建镜像
  单独记在 `local_builds` 并含构建后 digest。
- **AC3**：`python tools/image_scan.py` 产出 `docs/sbom/image-scan-v0.75.json`，
  沙箱镜像「有修复版本的 CRITICAL/HIGH」计数为 0；门禁退出 0。
  用伪造扫描结果验证四档：有修复 HIGH → 阻断；无修复 HIGH → 告警放行；
  白名单命中且在有效期内 → 放行；白名单过期 → 阻断。
- **AC4**：`python tools/offline_bundle.py --out dist/offline-v0.75` 产出
  wheelhouse + 镜像 tar + `MANIFEST.json`；`--verify` 校验全部 sha256 通过；
  在干净 venv 中用 `--no-index --find-links` 安装成功。
- **AC5**：preflight `images.pins` 在 compose 缺摘要、摘要与 pins 不一致时 fail，
  一致时 pass，`network=False` 行为不变。
- **AC6**：升级/回滚演练记录写入 `docs/DEPLOYMENT.md`：沙箱镜像新版本启动 →
  健康检查 → 回滚到上一版本 → 健康检查，两次均通过。

## 5. 影响面

- 新增：`docker/image-pins.json`、`tools/pin_images.py`、`tools/image_scan.py`、
  `tools/offline_bundle.py`、`docs/sbom/image-scan-v0.75.json`、
  `docs/sbom/image-scan-allowlist.json`、`tests/test_supply_chain_v075.py`、本 spec。
- 修改：5 个 `docker/*.yml`（image 改摘要）、`sandbox/Dockerfile`（构建期补丁升级、
  卸载 pip/setuptools）、`server/preflight.py`（新增 `images.pins`）、
  `docs/DEPLOYMENT.md`、`docs/PLAN.md`、`README.md`、`docs/HANDOFF.md`。
- 不涉及 HTTP 接口、数据库结构、前端与领域包。

## 6. 验证记录

**AC1 / AC2（摘要固定）**：`docker/*.yml` 共 9 个外部镜像全部改为
`repo:tag@sha256:<index digest>`，沙箱本地构建单独记入 `local_builds`。
`python tools/pin_images.py --check --offline` → 「镜像摘要校验通过：9 个引用」，
退出 0；`--check`（联网）对 9 个镜像逐个比对 registry 当前摘要，全部一致。
`pin_images.py --write` 已实测可重新解析并回写，13 秒完成。

**AC3（镜像漏洞门禁）**：`python tools/image_scan.py --image poc-sandbox:latest`
→ 201 条（CRITICAL=0 / HIGH=49 / MEDIUM=60 / LOW=72 / UNKNOWN=20），
**有修复版本的 CRITICAL/HIGH = 0**，退出 0，报告写入
`docs/sbom/image-scan-v0.75.json`。未打补丁的旧镜像同一口径下有 11 条可修复
HIGH（libc6/libc-bin、libssl3t64/openssl、libzstd1、passwd/login.defs）+
6 条 pip 漏洞，说明 D5/D6 的补丁确实生效。四档判定（有修复 HIGH → 阻断、
无修复 HIGH → 告警、白名单有效 → 放行、白名单过期 → 阻断）由
`tests/test_supply_chain_v075.py` 用伪造结果覆盖。

**AC3 复核（2026-12-16，三个独立来源交叉验证 49 条 HIGH 确为「上游无修复」）**：
① 归档报告 `docs/sbom/image-scan-v0.75.json`：49 条 HIGH 的 `fixed` 字段
全部为空，19 个包 / 13 个 CVE；② 用当时最新的 Trivy DB（UpdatedAt
2026-12-16T07:07Z）重新扫描 `poc-sandbox:latest`，结果完全一致（201 条，
HIGH=49，`FixedVersion` 全为 null，Status 48 条 `affected` + 1 条
`fix_deferred`，全部落在 `os-pkgs`）；③ 容器内 `apt-get update` 后
`apt-cache policy` 对 19 个包逐个比对，**已安装版本 = 候选版本**，
`apt-get -s upgrade` 为 `0 upgraded`（源含 `trixie` / `trixie-updates` /
`trixie-security`，经 USTC 镜像）；④ Debian Security Tracker 对这 13 个 CVE
在 trixie 上均标注 `vulnerable`（如 CVE-2026-76642 为
`2.41.5-0+deb13u1 vulnerable`）。分布在 util-linux 家族 4 个 CVE×9 包、
ncurses 1×4、sqlite 4×1、systemd 1×2、acl/dpkg/perl 各 1×1。

**AC4（离线制品）**：`python tools/offline_bundle.py --out dist/offline-v0.75`
产出 150 个文件 / 516.2 MB（wheelhouse 144 个 wheel 85.2 MB、4 个镜像 tar
431.8 MB、`requirements.lock`、`install.sh`、`MANIFEST.json`）；
`--verify` → 「150 个文件 sha256 全部一致，4 个镜像包存在」。
干净 venv 用 `pip install --no-index --find-links wheelhouse -r requirements.lock`
离线装 144 个包成功（159 秒），随后 `import fastapi, starlette, langgraph,
fastmcp, psycopg, langfuse` 与 `from server import main, preflight` 均成功
（fastapi 0.168.1 / starlette 1.10.0），`preflight --skip-network` 中
`supply.lock`、`images.pins` 均 pass。

**AC5（preflight）**：`images.pins` 实测 pass（「9 个引用已固定」）；
缺摘要、摘要不在清单、pins 文件缺失三种情况 fail 由
`tests/test_supply_chain_v075.py` 覆盖，`network=False` 行为不变。

**AC6（升级/回滚演练）**：用 HEAD 版 Dockerfile 构建 `poc-sandbox:v074`
作为上一版，与 `poc-sandbox:latest`（`sha256:e505443e5950`）按
`docker-compose.sandbox.yml` 的同一组运行参数依次启动，每轮打 `/health`
与 `/run`：v0.74 → 200/200、v0.75 → 200/200、回滚 v0.74 → 200/200，
`output=5` 一致。升级后 `import pip` 为 `ModuleNotFoundError`、
`command -v pip` 为空。记录写入 `docs/DEPLOYMENT.md` 步骤 11 ⑥。

**构建耗时**：`docker build --no-cache` 全量 424 秒（apt 9 秒、pip 约 350 秒、
embedding 预置与导出约 60 秒）；改用国内 Debian 镜像前，`apt-get update`
在容器内会挂死超过 18 分钟。

**测试**：`tests/test_supply_chain_v075.py` 26 例；与 v0.74 供应链测试合并
50 passed；全量回归见 README 版本记录。

## 7. 已知边界

- 基础镜像 `python:3.12-slim`（debian 13.8）仍有 49 条 HIGH 无修复版本，
  集中在 util-linux / sqlite / ncurses / perl-base。只能等 Debian 出补丁后
  重建基础镜像；门禁对这类项只告警。
- Trivy 的 `fanal` 层缓存以 layer digest 为键；同一 session 连续扫描多个镜像
  可能报 `unknown diffID`，需清 `fanal` 缓存或单独重跑（脚本内已处理）。
- `pin_images.py --check` 依赖 registry 可达；完全离线时只能 `--offline`
  校验 compose 与 pins 自洽，无法发现上游 tag 漂移。
- `pgsty/minio` 是社区构建，长期维护性弱于官方镜像。**项目决定长期采用该镜像，
  不回切官方**（2026-12-17 确认）；风险由 `tools/pin_images.py --check` 的摘要
  比对兜底——上游若改 tag 内容会立刻在门禁暴露，升级须显式 `--write` 并复核。
