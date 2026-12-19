# 生产就绪评价：工具与沙箱（PLAN 11.2）

- 基线：v0.75（2026-12-17）
- 范围：内置工具（敏感文件拦截/凭据掩码/跨域隔离）、自定义工具对话式创建、沙箱容器（资源限额/出网封锁/权限收敛）
- 方法：代码核验 + 既有 spec 与验收记录

## 评级：**有条件就绪**

## 五维评价

### 1. 功能完整性 — 良好
- 内置文件/检索类工具齐备，统一走「清洗基名 + 用户名哈希域名」的分域隔离（v0.17.32 SEC-2）。
- 自定义工具对话式创建闭环：ast 静态提取签名 → 静态校验 → 人工审批（interrupt，fail-closed）→ 落盘，面向 FDE/业务用户的交互闭环符合用户画像。
- 四级工具挂载（内置 > MCP > 自定义 > 领域包）同名先挂载者优先并告警，语义明确。

### 2. 安全合规 — 优
- 内置工具三重防线：`_SENSITIVE_FILENAME_RE` 拦 .env/*.db/dump（tools_builtin.py:22）、`_redact_secrets` 行级掩码（TOKEN|KEY|SECRET|PASSWORD 等）、`_cross_scope_denied` 覆盖六类分域目录；do_delete 审批门后仍拦敏感文件（纵深）。
- 自定义工具危险模块黑名单（subprocess/ctypes/socket 等，custom_tools.py:56）。
- 执行模式 `CUSTOM_TOOLS_EXEC=auto|sandbox|local`：显式 sandbox 而不可达时 fail-closed 不加载；生产模式默认沙箱（v0.17.32 SEC-3）。
- 沙箱 compose：read_only、cap_drop ALL（仅保留降权所需三项）、no-new-privileges、mem 256m/cpus 0.5/pids 64、127.0.0.1 绑定、出网 iptables 封锁、`SANDBOX_AUTH_TOKEN` fail-closed——容器加固达到较高水位。

### 3. 性能与容量 — 及格
- 沙箱资源硬限额（256m/0.5cpu/64pids）对单任务足够，但并发自定义工具执行共享同一沙箱时吞吐受限；无沙箱池化/并发容量说明。
- 工具调用在主进程内执行（内置工具），长阻塞工具依赖 asyncio.to_thread 隔离，未见统一超时预算表（P9 容量批次已补基础）。

### 4. 运维可用性 — 良好
- 沙箱状态纳入 readiness 8 项探测之一（server/readiness.py CHECK_NAMES 含 sandbox）。
- 沙箱镜像摘要固定（v0.75，`poc-sandbox:v074` 保留回滚基线），构建可复现。
- 自定义工具加载失败有告警路径（限频告警），不会静默吞掉。

### 5. 文档完备性 — 良好
- README「自定义工具（对话式创建）」与「如何扩展一个业务工具」章节面向扩展者。
- 缺口：沙箱运维手册（镜像重建、限额调整、出网白名单变更流程）散见 compose 注释，未独立成文。

## 上线前置条件
1. 沙箱并发容量说明（单沙箱并发上限/池化口径）写入部署文档（并入 PLAN 10.6 容量批次）。
2. 沙箱运维手册独立成文（重建/限额/出网变更）。
3. 定期重放沙箱出网封锁验收（compose 变更后）。

## 结论
工具层是全仓安全纵深最厚的部分之一（三重防线 + 审批门 + fail-closed），沙箱加固规格高于一般 PoC；条件集中在容量文档化与运维手册，无阻断性缺陷。
