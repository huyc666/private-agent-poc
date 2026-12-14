# 全面审核报告（架构 / 模块化 / 安全 / 高可用）

- 日期：2026-12-14
- 基线：v0.68（分支 `local/domain-packs`，回归基线 2206 tests passed）
- 范围：`server/main.py`、`server/auth.py`、`server/db.py`、`server/state.py`、
  `server/session_lock.py`、`server/instance.py`、`server/agent/checkpointer.py`、
  `server/tools_builtin.py`、`server/readiness.py`、`docker/docker-compose.sandbox.yml`、
  调度 claims、`server/connectors.py`、`server/pack_market.py`、`server/pack_draft.py`
  等核心代码通读 + 全局模式扫描。
- 整改清单：见 `docs/PLAN.md` P10 批次。

## 总体结论

工程成熟度显著高于一般 PoC：已历多轮安全审计与架构评审，fail-closed、纵深防御、
审计留痕成为一致代码惯例。未发现高危缺陷。以下为分维度评价与可改进项。

## 架构（优）

- 分层清晰：`state.py` 是唯一进程级状态属主且不 import 任何 server 模块，
  处于依赖图最底层；`routes/` 按资源域拆 17 个文件；业务包
  （`agent/`、`orchestration/`、`schedulers/`）以 facade + 子模块拆分，
  循环依赖已显式消除。
- 双后端抽象：`db.py` 的 `_PostgresConnection` 用 SQLite 语义适配 psycopg 池，
  `translate_sql` 集中处理方言差异，业务代码无感。
- 无状态化路线正确：会话/审批/租约全部落库，进程内只剩 `AppState` 中的图对象
  与工具注册表，多节点扩展前提已具备。
- 可改进：`pack_draft.py`（111KB）与 `packs.py`（67KB）仍是明显 outliers，
  建议列入下一轮治理；`db.py` 的正则 SQL 翻译较脆弱（列名含逗号场景），
  长期看值得用明确的 PG 分支替代文本改写。

## 代码模块化（良）

- 拆包保留兼容接缝（facade 转发 monkeypatch），并有
  `tests/test_module_boundaries_v068.py` 做边界守卫，防回退机制到位。
- 职责收敛良好：审批样板统一走 `approval.require_approval`，写文件统一走
  `file_assets.atomic_write_*`，异常不回显原始文本是全局一致约定。
- 可改进：`auth.py`（35KB）把用户管理、令牌、登录限流、LDAP 同步、身份解析
  五件事揉在一个模块，且全程用一把 `threading.Lock` 包住整个登录流程
  （含两次建连）；虽把 LDAP 网络调用移到了锁外，但本地校验段仍在锁内
  建连 + PBKDF2，高并发登录下是串行点。建议拆 `auth/` 包并按操作粒度收窄锁。

## 安全（优，少量余项）

已落实的关键防线：

- 凭据只存散列（pak-/pat- 均 sha256，密码 PBKDF2-HMAC-SHA256 20 万次迭代）。
- 登录失败限流落库（LOGIN_MAX_FAILS=5 / LOGIN_LOCK_SECONDS=30，容量上限 10_000）。
- SSO 身份头绑受信代理 IP 白名单；Cookie 会话 CSRF 校验（`X-Requested-With`）。
- `/assets` 白名单路由拒 `..`/反斜杠/NUL/符号链接逃逸。
- 工具层敏感文件拦截（`.env`/`*.db`/dump）+ 行级密钥脱敏 + 用户域隔离；
  `do_delete` 审批门后执行且同样拦敏感文件。
- 连接器入站 HMAC + `hmac.compare_digest`；危险操作审批门（发起人不可自批）。
- 沙箱 fail-closed：只读根、`cap_drop ALL`、no-new-privileges、mem 256m/
  cpus 0.5/pids 64、出网封锁、127.0.0.1 绑定。
- LDAP ldaps 时 `ssl.CERT_REQUIRED`；探针端点认证前豁免且 health 对未认证
  只回最小信息。

可改进项：

- 中：`server/pack_market.py:178,234` 远端索引允许 `http://`（签名校验可兜底，
  注释已有同源校验），建议收紧 https-only。
- 中：LDAP 回落逻辑严谨（本地设密码账号不回退、已吊销不复活、大小写归一），
  但 `ldap3` 简单绑定 + `LDAP_TLS_VALIDATE` 可关（`CERT_NONE`）——建议对
  生产模式做启动告警（对齐 Cookie Secure 的告警惯例）。
- 低：`requirements.txt` 全部 `>=` 浮动下限、无 lockfile，供应链可复现性弱；
  建议产出 `requirements.lock`（pip-compile 或 uv）。注：与 PLAN 9.9 重叠。
- 低：`server/pack_draft.py:255` 用 SHA-1 做内容指纹（非安全用途，去重 hash），
  可接受但建议注释标注或换 sha256 截断。
- 观察：无 CORS 中间件（同源策略天然生效），信息泄露面控制好。

## 高可用（良）

- 机制完备：集群实例登记 + 心跳（10s/45s TTL）、调度选主租约、会话跨进程
  互斥租约（TTL 60s + 心跳 15s + 有界等待 120s）、失联实例孤儿 run 恢复、
  审批异步 worker + 悬挂 resuming 周期收尾、liveness/readiness 分离且探针
  先于认证豁免（依赖故障不拖垮探针）。
- 时钟纪律好：PG 用数据库时钟（`clock_timestamp()`），规避多节点本机时钟漂移
  导致的租约误判。
- 中：SQLite 模式下时间戳用本机 `time.time()`，同机多进程无碍，但跨机多副本
  须 PG——建议 readiness 在 `STATE_BACKEND=sqlite` 且检测到多实例登记时打
  WARNING（目前只在校验文档里约束）。
- 中：`FencedCheckpointer` 的 tombstone 校验是进程内同步 SELECT，注释声称
  「校验→写入无 await 故原子」只在单进程成立；多节点下另一节点 purge 后存在
  TOCTOU 窗口（purge 语义设计是下一拍心跳失败即中止，属可接受残余风险，
  建议在 spec 中显式记录该窗口）。
- 低：`_approval_scan_loop` 依赖 `cluster_ok`，集群登记失败时 fail-closed 整个
  后台执行器关闭——正确，但建议配合运维告警通道（目前只 logger.error，
  无 metrics/webhook 出口）。

## 优先建议（已列入 docs/PLAN.md P10）

1. 拆 `server/auth.py` 并按操作粒度收窄全局锁（登录串行点）。
2. `pack_market` 收紧到 https-only；LDAP 非 TLS 生产启动告警对齐 Cookie Secure 惯例。
3. readiness/启动增加「SQLite + 多实例」与「LDAP 非 TLS」组合告警；
   FencedCheckpointer 多节点 TOCTOU 窗口写入 spec。
4. `pack_draft.py`/`packs.py` 列入下一版模块治理（与 P9 9.8 同批推进）。
5. 依赖 lockfile 归入 P9 9.9 一并验收，不重复立项。
