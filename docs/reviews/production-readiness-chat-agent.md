# 生产就绪评价：对话核心与 Agent（PLAN 11.1）

- 基线：v0.75（2026-12-17）
- 范围：流式对话（SSE）、会话生命周期（tombstone/代际 fencing）、上下文压缩、会话租约、模型接入（Mock/vLLM/云端 API）
- 方法：代码核验 + 既有回归与评审记录（docs/specs/、docs/reviews/）

## 评级：**有条件就绪**

## 五维评价

### 1. 功能完整性 — 良好
- SSE 流式对话完整：模型增量、工具调用事件、审批 interrupt/resume、错误事件语义稳定，112 个流式相关测试文件覆盖契约。
- 会话生命周期闭环：创建（`secrets.token_hex(8)` + 原子抢注）、归属（session_meta 所有权表）、删除（tombstone 永久封禁 + 代际 fencing，v0.17.37/38 两个 P0 级整改收口）。
- 多模型接入三形态：Mock（无 GPU 开发）、vLLM 私有化、云端 API（LiteLLM 网关），`MODEL_NAME` 环境变量切换。
- 缺口：多模态（图片/语音）输入未见支持；对话级导出/归档功能未见。

### 2. 安全合规 — 良好
- 会话归属锁内二次校验（v0.17.33 R1），check-then-act 竞态已闭合。
- FencedCheckpointer 在 aput/aput_writes/put/put_writes 四写点 fail-closed 校验 tombstone（server/agent/checkpointer.py:101）。
- 已知接受项：多节点 FencedCheckpointer 校验→写入存在 TOCTOU 理论窗口，靠 purge 语义兜底（PLAN 10.6 要求写入 spec 接受项，未闭环）。
- 会话租约（server/session_lock.py:29）TTL 60s/心跳 15s/有界等待 120s，跨进程互斥、持有者崩溃可接管，lost 即中止——设计正确。

### 3. 性能与容量 — 及格
- 上下文窗口默认 32768（config.py:153，与自带 vLLM 基线对齐，128k 模型须显式配置）。
- fencing 校验依赖每次实查 DB，POC 单机每轮累计 <20ms（v0.17.38 评审实测）；多节点下此开销随网络延迟放大，生产规模需压测确认。
- 缺口：无对话级 QPS/并发容量基线文档（PLAN 10.6 已立项）。

### 4. 运维可用性 — 良好
- liveness/readiness 分级探针（v0.65），对话路径依赖（state_db、checkpointer、model）均纳入就绪探测且输出脱敏。
- 模型故障时 readiness 能反映，liveness 不被连带拖垮。
- 会话删除清理五覆盖面（消息/checkpoint/缓存/审批/租约）无孤儿残留。

### 5. 文档完备性 — 良好
- 每个关键行为均有 spec（docs/specs/security-hardening-v0.17.37/38 等）与评审处理记录。
- 缺口：面向 FDE 的「对话异常排障手册」（SSE 中断、租约 lost、模型超时三类常见症状）未见。

## 上线前置条件
1. 完成 PLAN 10.6：容量公式与 TOCTOU 接受项文档化。
2. 生产模型（pro 版本）按 AGENTS.md 选型约定做最终验收（研发期 flash 不代表生产效果）。
3. 补 FDE 排障手册（对话三类常见症状）。

## 结论
对话核心是全仓整改轮次最多、防线最密的模块（v0.17.32–0.17.42 连续 P0/P1 收口），代码质量达生产水位；条件集中在容量文档化与最终模型验收，无阻断性缺陷。
