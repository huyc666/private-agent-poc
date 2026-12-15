# Spec — 依赖锁定、SBOM 与漏洞门禁（v0.74）

> 状态：**已验收**（2026-12-16）。来源：`docs/PLAN.md` 9.9（P2，M）。
> 前置：无（P10 全部交付后的首个 P9 遗留项）。

## 1. 背景与问题

`requirements.txt` 的 23 个直接依赖全部是 `>=` 浮动下限，实际装到哪个版本
取决于安装当天 PyPI 的解析结果。由此产生三个问题：

1. **不可复现**：同一提交在不同日期、不同机器上装出的依赖树可能不同，
   现场问题无法在实验室复现。
2. **无物料清单**：客户安全审计要求提交「生产环境装了哪些组件、什么版本、
   什么许可证」，当前只能临时 `pip freeze`。
3. **漏洞无门禁**：`docs/CODING-STANDARDS.md` §7 要求 requirements 变更时跑
   `pip-audit`，但只靠人工记忆，没有可执行的判定脚本，也没有 CI 兜底
   （仓库无 `.github`）。

`sandbox/requirements.base.txt` 已锁版本但不带哈希；`requirements-dev.txt`
同样只有下限。

## 2. 目标与非目标

### 2.1 目标

- 生成带 sha256 哈希的运行时依赖锁 `requirements.lock`，安装侧可
  `pip install --require-hashes` 严格校验。
- 提供锁文件生成/校验脚本 `tools/lock_deps.py`，把源清单指纹写进 lock 头部，
  使「requirements.txt 改了但没重锁」可被机器检出。
- 提供 SBOM 生成脚本 `tools/gen_sbom.py`，输出 CycloneDX JSON 到
  `docs/sbom/`，随版本归档入库。
- 提供漏洞门禁脚本 `tools/supply_chain_check.py`：直接依赖命中必须为 0，
  传递依赖命中列出并默认阻断（可显式 `--allow-transitive` 放行并留记录）。
- preflight 新增 `supply.lock` 检查（纯本地、零网络）：lock 缺失、无哈希、
  源指纹不匹配均为 fail。

### 2.2 非目标

- 不改 `requirements.txt` 的版本区间与依赖集合（仅锁，不升级/降级）。
- 不做容器镜像 digest 固定、离线制品打包与回滚演练（划入 v0.75，
  需 `kiri engine start`）。
- 不引入 CI 平台（仓库无 `.github`，门禁以本地脚本 + 自检清单落地）。
- 不把 pip-tools / cyclonedx 变成运行时依赖（仅 dev 工具链）。

## 3. 关键决策

| ID | 决策 | 理由 |
|---|---|---|
| D1 | 自研 `tools/lock_deps.py` 生成 lock，版本取当前 `.venv` 实测版本、哈希取 PyPI 元数据 | 先试过 `pip-compile --generate-hashes`：164 条精确 pin 回溯 30 分钟无输出，4 条小样本 27s 可过，瓶颈是回溯规模；自研生成器直接复用「已跑过全量回归」的实测组合，秒级完成 |
| D2 | lock 头部写 `# source-sha256: <sha256(requirements.txt)>` 自定义行 | 锁生成器本身不记录源文件指纹；自定义行让「源改了没重锁」零成本可检 |
| D3 | 运行时与开发工具链分两个 lock（`requirements.lock` / `requirements-dev.lock`） | 部署机不应安装 pytest/pip-audit；dev lock 以 `-c requirements.lock` 约束，避免两套版本漂移 |
| D4 | SBOM 用 CycloneDX JSON 入库到 `docs/sbom/` | CycloneDX 对 Python 生态与 Grype/Trivy 支持最好；单文件数百 KB，入库可接受，且满足「随发布归档」 |
| D5 | 漏洞门禁以 `pip-audit --format json` 的解析结果为准，直接依赖命中必须 0 | 与 CODING-STANDARDS S5 现有口径一致；pip-audit 不提供 CVSS 等级，故不虚构「高危」分级，改为直接/传递两档 |
| D6 | 门禁在 pip-audit 无法完成扫描时 fail-closed | 扫描失败不等于无漏洞；离线环境需显式 `--skip-audit` 并留记录 |
| D7 | preflight 只做本地静态校验，不联网跑 pip-audit | preflight 契约是「2 秒超时、只读」，网络扫描放独立脚本 |

## 4. 验收标准

- **AC1**：`requirements.lock` 存在，每个包都有 `==` 版本与至少一个
  `--hash=sha256:`；覆盖 `requirements.txt` 全部直接依赖；`pip install
  --dry-run --require-hashes -r requirements.lock` 在干净 venv 中可解析通过。
- **AC2**：`python tools/lock_deps.py --check` 在 lock 与源清单一致时退出 0；
  修改 `requirements.txt` 任一字节后退出 1 并指明指纹不匹配。
- **AC3**：`python tools/gen_sbom.py` 生成 `docs/sbom/pap-<version>.cdx.json`，
  `bomFormat == "CycloneDX"`、`specVersion` 存在、组件数 ≥ 150、每个组件含
  `name`/`version`/`purl`。
- **AC4**：`tools/supply_chain_check.py` 用伪造的 pip-audit JSON 验证三档：
  直接依赖命中则退出 1；仅传递依赖命中默认退出 1、加 `--allow-transitive`
  退出 0；无命中退出 0。pip-audit 执行失败退出 1（fail-closed）。
- **AC5**：preflight `supply.lock` 在 lock 缺失/无哈希/源指纹不匹配时 fail，
  一致时 pass，且 `network=False` 下行为不变。
- **AC6**：`docs/DEPLOYMENT.md` 增加锁安装与离线安装说明；
  `docs/CODING-STANDARDS.md` §7 自检清单改为引用门禁脚本。

## 5. 影响面

- 新增：`requirements.lock`、`requirements-dev.lock`、`tools/lock_deps.py`、
  `tools/gen_sbom.py`、`tools/supply_chain_check.py`、`docs/sbom/`、
  `tests/test_supply_chain_v074.py`、本 spec。
- 修改：`server/preflight.py`（新增一项检查）、`sandbox/requirements.base.txt`
  （基础镜像依赖同步升到与主环境一致，并注明 otel 1.46.0 仍须排除）、
  `tests/test_sandbox_build.py`、`tests/test_sandbox_deployment_assets_v066.py`、
  `docs/DEPLOYMENT.md`、`docs/CODING-STANDARDS.md`、`docs/PLAN.md`、
  `README.md`、`docs/HANDOFF.md`、`.gitignore`（忽略 `.runtime/` 与临时 venv）。
- 不涉及运行时配置项、数据库结构、HTTP 接口与前端。

## 6. 验证记录

验收日期 2026-12-16，环境 Python 3.12.10 / pip 26.3.1，全部命令在项目根目录执行。

- **AC1**：`requirements.lock` 147 个包、3049 行，每包 `==` 版本 + 至少一个
  `--hash=sha256:`，头部含 `# source-sha256: d4f36418…ee04c71`。干净 venv
  （`python -m venv` 新建，未装任何包）执行
  `pip install --require-hashes -r requirements.lock -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 30 --retries 2`
  → 147 包全部解析、哈希校验通过，**243 秒，退出码 0**。
  直连 `pypi.org` 时索引解析超时（单包元数据 16s 以上），内网/国内部署应指向镜像源。
- **AC2**：`python tools/lock_deps.py --check` → `[runtime] 一致` / `[dev] 一致`，退出 0；
  改 `requirements.txt` 任一字节后退出 1 并列出「源指纹不匹配」。
- **AC3**：`python tools/gen_sbom.py` → `docs/sbom/pap-0.73.cdx.json`，
  147 个组件 / 148 条依赖关系 / 87 372 字节，`bomFormat == "CycloneDX"`、
  `specVersion == "1.6"`；147 个组件全部含 `name`/`version`/`purl`/哈希，
  62 个未安装（Linux 专用）包无许可证信息，按 D4 只记名称/版本/哈希。
- **AC4**：`python tools/supply_chain_check.py --allow-transitive --report docs/sbom/audit-v0.74.json`
  → 扫描 166 个包（147 运行时 + 16 dev + 环境内其他），退出 0；
  告警 1 项：`orjson==3.13.0`（传递依赖，PYSEC-2026-4403/4404/4405/4406，**无修复版本**，
  PyPI 项目最新即 3.13.0）。默认（不加 `--allow-transitive`）同一扫描退出 1 并阻断该包，
  确认门禁判定生效。三档伪造 JSON 用例见 `tests/test_supply_chain_v074.py`。
- **AC5**：`python tools/preflight.py --only supply.lock` → 通过（147 个包，哈希齐全，0 ms）；
  lock 缺失/无哈希/源指纹不匹配三例均 fail，见 `tests/test_supply_chain_v074.py`。
- **AC6**：`docs/DEPLOYMENT.md` 步骤 0 增加 `--require-hashes` 安装、离线 wheelhouse
  安装与三条门禁命令；`docs/CODING-STANDARDS.md` §7 两条自检项改为引用
  `tools/lock_deps.py` / `tools/supply_chain_check.py` / `tools/gen_sbom.py`。
- **回归**：`python -m pytest -q` → **2273 passed, 32 skipped, 7 warnings in 522.80s**
  （v0.73 基线 2249 passed；新增 `tests/test_supply_chain_v074.py` 24 例，
  含换行指纹、公开锁/SBOM 不含内部监管标识、取数服务无额外第三方依赖三项守卫）。

### 6.1 过程记录（问题与修法）

1. **pip-compile 不可用**：`%TEMP%\pt-venv` 安装 `pip-tools==7.7.0`，
   `pip-compile --generate-hashes --resolver=backtracking --constraint <164 行 freeze>`
   跑 30+ 分钟无输出（缓存涨到 894MB）；改为自研生成器后 30 秒内完成。
2. **lock 头部中文导致 pip-audit 崩溃**：`UnicodeDecodeError: 'gbk' codec can't
   decode byte 0x80 in position 14`（pip-requirements-parser 在 Windows 用 GBK
   自动解码）。修法：lock 头部注释全部改为 ASCII。教训：机器可读文件的注释一律 ASCII。
3. **`_parse_lock` 把哈希行当选项行**：`--hash=sha256:` 被 `startswith("-")`
   先吞掉，147 包全部误报「缺少哈希」；修法是把哈希判断移到选项判断之前。
4. **dev lock 混入 Linux 专用包**：排除运行时包时只用了 win32 闭包，
   `jeepney`/`secretstorage`/`uvloop` 被写进 dev lock；修法是三平台运行时闭包取并集。
5. **PyPI 元数据抓取偶发超时**：单包 `TimeoutError` 会让整次生成中断。
   修法：重试 5 次、超时 60s，并支持 `LOCK_DEPS_PYPI_JSON_BASE` 指向内部镜像的 JSON API。
6. **starlette 1.7.0 的 TestClient 缓冲整个响应体**：`client.stream()` 在无限流上永久阻塞
   （`tests/test_capacity_timeout_quota_v067.py::test_s5_disconnect_…` 卡死）。
   最小复现定位到 `starlette/testclient.py` 用 `io.BytesIO()` 累积 body、只有
   `more_body=False` 才 `seek(0)` 返回；1.9.0 起改为 `_TestClientResponseStream`
   真正流式。随依赖升级一并升到 1.10.0 后该用例恢复。

## 7. 已知边界

- lock 固定的是「当前回归验证过的版本」，不是「最新版本」；升级依赖需重跑
  `tools/lock_deps.py` 并全量回归。
- 哈希只覆盖 PyPI 制品完整性，不证明包本身无恶意代码；供应链信任仍依赖
  上游审计与 `pip-audit` 漏洞库。
- Windows 与 Linux 的 wheel 集合不同，lock 同时收录 win32/linux/darwin
  三平台哈希，体积因此偏大（3049 行）。
- `orjson==3.13.0` 有 4 条 PYSEC 记录且上游无修复版本；门禁默认会阻断，
  生产巡检使用 `--allow-transitive` 并在本 spec 留档。上游发布修复版后
  应立即升级并重跑全量回归。
