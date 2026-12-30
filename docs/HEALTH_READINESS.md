# 存活与就绪探针（v0.65）

本文面向运维与负载均衡配置，约定两个探针的职责边界、检查项与摘流方式。

## 端点

| 端点 | 认证 | 语义 | 依赖 |
|---|---|---|---|
| `GET /api/liveness` | 免认证 | 进程事件循环可响应即 200 `{"status":"alive"}` | 不查 DB、文件、模型、沙箱 |
| `GET /api/readiness` | 免认证 | 关键依赖可用 200，任一必检项不可用 503 | 按部署形态检查 8 项 |
| `GET /api/health` | 按现有规则 | 人工诊断信息，始终 200（异常时 `status=degraded`） | 不用于摘流 |

两个探针都在认证解析前放行，避免残留 Cookie 在依赖故障时触发认证库查询。
响应带 `Cache-Control: no-store`，不返回 URL、物理路径、模型名、凭据或异常文本。

## readiness 检查项

固定字段：`state_db`、`usage_db`、`checkpointer`、`file_assets`、`model`、
`sandbox`、`scheduler`、`approval_worker`。每项形如：

```json
{"required": true, "status": "ok"}
```

当 `MULTI_NODE_MODE=true` 时额外追加第 9 项 `topology_guard`（多节点拓扑、共享卷 marker 与连接预算 fail-closed，失败返回 503）；单机默认仍为上述 8 项。

`status` 只有 `ok` / `unavailable` / `disabled`；`required=false` 的项不影响
整体 200。按现有配置推导，不新增部署 profile：

| 检查项 | 何时必检 |
|---|---|
| `state_db` / `usage_db` / `file_assets` | 始终 |
| `checkpointer` | `CHECKPOINTER=postgres` |
| `model` | `MOCK_LLM=false` |
| `sandbox` | 有效模式为 `sandbox`；`local` 为 disabled，`auto` 回退仅为提示 |
| `scheduler` | `SCHEDULER_ENABLED=true` 且为单进程 |
| `approval_worker` | 始终 |

部署约束：`WEB_CONCURRENCY>1` 且 `SCHEDULER_ENABLED=true` 时 readiness
直接 503。当前调度器是进程内单例，多 Web worker 必须显式
`SCHEDULER_ENABLED=false`，调度角色放单独单进程节点。

## 探测参数

- `READINESS_CHECK_TIMEOUT=2.0`：单项探测超时，超时按 `unavailable` 处理。
- `READINESS_TOTAL_TIMEOUT=5.0`：readiness 总超时，超过后未完成项按
  `unavailable` 处理，请求不会无限挂起。
- `LLM_READINESS_URL`：真实模型探活地址覆盖；默认 `{LLM_BASE_URL}/models`，
  带 `Authorization: Bearer {LLM_API_KEY}`，只验证 HTTP 2xx，不推理。
- 沙箱探活绕过工具执行侧的 5 秒缓存，确保恢复后及时接流。

可选观测（Langfuse/telemetry）不进入 checks，观测故障不会摘流。

## 负载均衡配置

建议：

- liveness：每 10 秒，超时 2 秒，连续 3 次失败摘流；仅用于进程僵死。
- readiness：每 5 秒，超时 3 秒，连续 2 次失败摘流；连续 2 次 200 恢复接流。
- 业务请求与 readiness 使用同一后端端口；不要用 `/api/health` 做摘流。

Nginx 开源版示例（被动健康检查）：

```nginx
upstream pap_backend {
    server 10.0.0.11:7100 max_fails=2 fail_timeout=10s;
    server 10.0.0.12:7100 max_fails=2 fail_timeout=10s;
}

server {
    location / {
        proxy_pass http://pap_backend;
        proxy_next_upstream error timeout http_502 http_503 http_504;
    }
}
```

启用主动检查的负载均衡器直接对 `/api/readiness` 发 HTTP GET，按
200/503 判定；不要把 401/403 当作健康（探针本身免认证）。

## 故障演练

```bash
# 基线
curl -i http://127.0.0.1:7100/api/liveness
curl -i http://127.0.0.1:7100/api/readiness

# 停 State DB（Postgres 环境）或使 STATE_DB 路径不可写后
curl -i http://127.0.0.1:7100/api/readiness   # 503, checks.state_db=unavailable

# 停模型端点（真实模式）
curl -i http://127.0.0.1:7100/api/readiness   # 503, checks.model=unavailable

# 恢复依赖后
curl -i http://127.0.0.1:7100/api/readiness   # 自动恢复 200
```

两节点演练需同时记录 LB 后端状态：故障节点停止接流期间，另一节点继续
服务；恢复后无需重启进程即可重新接流。
