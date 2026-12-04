FROM python:3.12-slim

# 构建期 pip 源可覆盖（内网部署指向内部镜像源）
ARG SANDBOX_PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# 出网封锁需要 iptables（见 entrypoint.sh）
RUN apt-get update && apt-get install -y --no-install-recommends iptables \
    && rm -rf /var/lib/apt/lists/*

# 基础运行时依赖锁版本（见 requirements.base.txt 的说明）
COPY requirements.base.txt .
RUN pip install --no-cache-dir -r requirements.base.txt \
    -i ${SANDBOX_PIP_INDEX_URL}

WORKDIR /app

# 领域包依赖清单（PLAN 7.4）：由 server/sandbox_build.py 按各包
# requires_modules 自动生成；默认文件只有注释（不装额外依赖）。
COPY requirements.pack.txt .
RUN pip install --no-cache-dir -r requirements.pack.txt \
    -i ${SANDBOX_PIP_INDEX_URL}

COPY server.py .
COPY entrypoint.sh .

# 非 root 运行（entrypoint.sh 配置完 iptables 后降权到该用户）
RUN useradd -m sandbox && chown -R sandbox /app && chmod +x entrypoint.sh

ENTRYPOINT ["/app/entrypoint.sh"]
