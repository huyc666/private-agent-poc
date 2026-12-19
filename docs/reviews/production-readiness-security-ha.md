# 生产就绪评价：安全与高可用（PLAN 11.5）

- 基线：v0.75（2026-12-17）
- 范围：认证体系（密码{{PASSWORD_jr6cqtk2}}限流/CSRF）、供应链治理（锁/SBOM/门禁/镜像固定）、HA 骨架（无状态实例/探针/双后端）
- 方法：代码核验 + 2026-12-14 全面审核与 2026-12-16 HA 复核

## 评级：**有条件就绪**

## 五维评价

### 1. 功能完整性 — 良好
- 认证四通道：密码（PBKDF2-SHA256 200k 迭代，schema.py:15）、SSO 头、Bearer（pak-/pat-）、Cookie（HttpOnly/SameSite=Lax），优先级 SSO>Bearer>Cookie。
- HA 骨架完整：实例心跳 10s/TTL45s、调度选主租约 60s、作业原子认领、双后端（SQLite/PG）适配层。
- 供应链：依赖锁 + CycloneDX SBOM + 依赖/镜像双层漏洞门禁 + 镜像摘要固定 + 离线制品（v0.74/75 闭环）。

### 2. 安全合规 — 优
- 登录限流 5 次锁 30s 落库（容量上限防表膨胀）；v0.69 已收窄全局锁（建连+PBKDF2 移出锁内）。
- CSRF 纵深：Cookie 身份写操作必须携带 X-Requested-With（main.py:254），login/logout 豁免合理。
- LDAP 回落防提权（本地设密码账号不回退、吊销不复活）；ldaps 强制证书校验，非 TLS 部署启动 WARNING。
- 身份解析唯一入口 resolve_identity + 请求级不可变快照（ContextVar），调岗口径一致（v0.17.39）。
- 供应链门禁 fail-closed：白名单每条须 id/reason/expires、过期即阻断，当前为空。

### 3. 性能与容量 — 及格
- PG 连接池 min1/max8/timeout5（db.py:367）——N 实例部署需 `max_connections ≥ N×8+余量`（PLAN 10.6 已立项）。
- 登录锁收窄后 PBKDF2 不再串行化全局登录，但单实例 PBKDF2 200k 迭代仍是 CPU 密集点，暴力破解防护与拒绝服务间平衡依赖限流。
- 缺口：认证 QPS 基线、池耗尽行为压测未见。

### 4. 运维可用性 — 良好
- 部署组合启动告警（v0.71）：SQLite+多实例、LDAP 非 TLS、Cookie 非 Secure、SSO 头配置不完整——把错误部署挡在明处。
- readiness 8 项依赖探测输出脱敏；liveness 不被依赖故障连带。
- 备份恢复有专文（docs/BACKUP_RESTORE.md），滚动升级/回滚列入 P9 最终验收证据清单。

### 5. 文档完备性 — 良好
- SECURITY.md 维护 fail-closed 总表与部署红线；供应链 spec（v0.74/75）含验收证据。
- 缺口：容量公式（PLAN 10.6）、TOCTOU spec 接受项、密钥/证书轮换手册。

## 上线前置条件
1. 完成 PLAN 10.6（容量公式 + TOCTOU 接受项）。
2. P9 最终生产验收证据：PG 两节点故障/恢复、滚动升级/回滚、备份恢复实操记录。
3. HTTPS/反向代理前置部署（Cookie Secure 前提）在目标环境验证。

## 结论
安全维度是全仓最强项（fail-closed 贯穿始终、整改轮次密集、供应链双层门禁）；HA 骨架正确但未经真实多节点故障演练——「骨架就绪、证据待补」，条件集中在验收证据与容量文档化。
