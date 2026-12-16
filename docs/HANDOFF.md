# 会话交接

> 只记录「现在」。历史见 git 与 `docs/specs/`。

## 1. 现状

- 版本：**v0.74**（2026-12-16），依赖锁定 + SBOM + 漏洞门禁（PLAN 9.9 第一部分）。
- 分支：`master`（公开基线），跟踪 `origin/master`；v0.74 已同步，
  不含内部监管领域包与取数代码。
- 本地开发分支 `local/domain-packs` 永不推送；`master` 只含平台与通用改动。
- 开发服务：`http://127.0.0.1:7100` 未监听。
- 全量回归（本地开发分支）：**2273 passed, 32 skipped, 7 warnings**（通过），
  警告仅为 ldap3、LangGraph 既有弃用提示。

## 2. 已实现：v0.74

Spec：`docs/specs/supply-chain-lock-v0.74.md`（已验收）

- 新增 `tools/lock_deps.py`：按 `.venv` 实测版本生成 `requirements.lock`
  （147 包 / 3049 行，每包 `==` + 多平台 `--hash=sha256:`）与
  `requirements-dev.lock`（16 包，带 `-c requirements.lock`）；头部写
  `# source-sha256: <sha256(requirements.txt)>`；`--check` 做漂移检测。
  支持 `LOCK_DEPS_PYPI_JSON_BASE` 指向内部镜像 JSON API。
- 新增 `tools/gen_sbom.py`：从 lock 生成 CycloneDX 1.6 JSON，
  版本号取 README 顶部；已归档 `docs/sbom/pap-0.74.cdx.json`（147 组件）。
- 新增 `tools/supply_chain_check.py`：pip-audit 门禁，直接依赖命中阻断、
  传递依赖默认阻断（`--allow-transitive` 放行并留档）、扫描失败 fail-closed、
  `--skip-audit` 显式跳过；本次报告 `docs/sbom/audit-v0.74.json`。
- `server/preflight.py` 新增 `supply.lock` 检查（本地静态，零网络）：
  lock 缺失/无哈希/源指纹不符 → fail。
- 依赖升级到当前可用最新版：authlib 1.9.11、joserfc 1.8.0、certifi 2026.11.20、
  dnspython 2.9.2、filelock 4.6.1、pillow 13.0.0、fastembed 0.10.0（解 pillow<13 冲突）、
  fastapi 0.168.1、uvicorn 0.57.0、starlette 1.10.0、opentelemetry 1.46.1、
  huggingface_hub 2.7.0、httpx 0.29.0、httpx2 2.18.1、pytest 9.2.0 等。
  刻意未升：`fastmcp 4.x`（要求 mcp>=2.3，与 mcp 1.x 冲突）、`langfuse 5.x`、
  `mcp 2.x`、`uuid_utils 1.x`（langsmith 要求 <1.0）。
- `sandbox/requirements.base.txt` 同步升级（fastapi 0.168.1 / uvicorn 0.57.0 /
  otel-api 1.46.1 / numpy 2.5.5 / fastembed 0.10.0），注释保留「1.46.0 不可用」的约束。
- 文档：`docs/DEPLOYMENT.md` 步骤 0 改为 `--require-hashes` 安装 + 离线 wheelhouse
  + 三条门禁命令；`docs/CODING-STANDARDS.md` §7 两条自检项改为引用门禁脚本；
  `docs/PLAN.md` 9.9 标注部分交付；README 顶部版本与版本记录 v0.74。

## 3. 验证

- 干净 venv（新建、无包）`pip install --require-hashes -r requirements.lock`
  （清华镜像）→ 147 包全部哈希校验通过，**243s，退出码 0**。
- `python tools/lock_deps.py --check` → runtime/dev 均「一致」，退出 0。
- `python tools/supply_chain_check.py --allow-transitive --report docs/sbom/audit-v0.74.json`
  → 扫描 166 包，退出 0；唯一告警 `orjson==3.13.0`（传递依赖，4 条 PYSEC，
  **上游无修复版本**）。不加 `--allow-transitive` 时同一扫描退出 1。
- `python tools/preflight.py --only supply.lock` → 通过（147 包，哈希齐全）。
- 新增 `tests/test_supply_chain_v074.py` → **24 passed**；
  与 `tests/test_preflight.py` 合跑 **69 passed**。
- 全量回归：`python -m pytest -q` → **2273 passed, 32 skipped, 7 warnings**
  （v0.73 基线 2249 + 新增 24 用例）。

## 4. 待办

- **推送待完成**：`master` 已含 v0.74 全部改动，比 `origin/master` 多 4 个提交，
  尚未推送——本机 GitHub 直连超时、代理 `127.0.0.1:2334` 未监听。网络恢复后执行
  `git push origin master`。
- v0.75（PLAN 9.9 第二部分）：容器镜像固定版本/摘要、离线制品打包与回滚演练，
  需 `kiri engine start` 起引擎做真实构建。
- 依赖跟踪：`fastmcp 4.x`（等 mcp 2.x 生态）、`langfuse 5.x`、`orjson` 上游修复版；
  上游一有修复就重跑 `tools/lock_deps.py` + 全量回归。

## 5. 关键文件

```text
tools/lock_deps.py                            锁生成/校验（本版新增）
tools/gen_sbom.py                             CycloneDX SBOM 生成（本版新增）
tools/supply_chain_check.py                   漏洞门禁（本版新增）
requirements.lock / requirements-dev.lock     运行时/开发锁（本版新增）
docs/sbom/pap-0.74.cdx.json                   SBOM 归档
docs/sbom/audit-v0.74.json                    本次漏洞扫描报告
server/preflight.py                           新增 supply.lock 检查
sandbox/requirements.base.txt                 沙箱基础依赖（已同步升级）
tests/test_supply_chain_v074.py               v0.74 用例（24）
docs/specs/supply-chain-lock-v0.74.md         spec 与验证记录
```

## 6. 开工检查

```powershell
git branch --show-current
git status --short
git log --oneline -3
Get-NetTCPConnection -LocalPort 7100 -State Listen
.venv\Scripts\python.exe tools\lock_deps.py --check
```

预期：分支 `master`；工作区干净；7100 未监听；锁校验输出「一致」。

## 7. 续接提示

```text
先读 docs/HANDOFF.md。v0.74 已落地依赖锁（requirements.lock，147 包带哈希）、
SBOM（docs/sbom/pap-0.74.cdx.json）、漏洞门禁（tools/supply_chain_check.py）与
preflight supply.lock 检查；依赖整体升到当前最新可用版（fastmcp 4.x / langfuse 5.x /
mcp 2.x 刻意未升）；干净 venv 按哈希安装通过（243s），全量 2273 passed。
源清单指纹按 LF 规范化，CRLF 检出不再误报。
```
