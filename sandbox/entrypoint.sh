#!/bin/sh
set -e

# ---- 出网封锁（在容器网络命名空间内生效）----
# 只放行回环与「入站连接的响应流量」，其余出站全部丢弃。
# 效果：run_python_code / run_tool 在容器内执行的不可信代码无法访问外网或内网，
# 而宿主机经 127.0.0.1:9001 发布的入站连接不受影响（走 INPUT 路径）。
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -j DROP

# ---- 精排模型服务（v0.87，PLAN P18.3）----
# 始终以 sandbox 用户在容器内 127.0.0.1:9002 拉起常驻模型服务（不发布宿主端口）；
# RERANK_ENABLED 为真才在服务内加载模型（由共享 kb_rerank 解析，shell 不解析开关/端口）。
# 随后循环运行探针：rc=0 就绪或明确关闭 / rc=1 仍在加载（每秒重试，最多 30 次）
# / rc=2 终态不可用（放弃等待，主服务照常启动，检索退化为 RRF 顺序）。
# 启动前剔除三个沙箱保留变量，避免把执行令牌与 helper 覆盖入口带进模型进程。
env -u SANDBOX_AUTH_TOKEN -u SANDBOX_OPEN_MODE -u SANDBOX_HELPER_DIR \
    OMP_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false RAYON_NUM_THREADS=1 \
    su sandbox -s /bin/sh -c "python /app/rerank_server.py" &
tries=0
while [ "$tries" -lt 30 ]; do
  rc=0
  su sandbox -s /bin/sh -c "python /app/rerank_probe.py" || rc=$?
  if [ "$rc" -eq 0 ] || [ "$rc" -eq 2 ]; then
    break
  fi
  tries=$((tries + 1))
  sleep 1
done

# 降到非 root 沙箱用户运行服务（子进程同用户，且除 NET_ADMIN 外无任何 capabilities）
exec su sandbox -s /bin/sh -c "uvicorn server:app --host 0.0.0.0 --port 9000"
