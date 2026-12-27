FROM python:3.12-slim

# 构建期 pip 源可覆盖（内网部署指向内部镜像源）
ARG SANDBOX_PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
# 构建期预置的向量模型；预下载失败记 WARNING，本地加载验证失败则阻断构建
ARG SANDBOX_EMBED_MODEL=BAAI/bge-small-zh-v1.5
# 构建期 HuggingFace 下载端点可覆盖（内网部署指向内部镜像）
ARG SANDBOX_HF_ENDPOINT=https://hf-mirror.com
# 构建期 Debian 软件源（国内镜像实测比 deb.debian.org 快约 20 倍；内网可指向内部源）
ARG SANDBOX_APT_MIRROR=https://mirrors.ustc.edu.cn
# 构建期预置的精排模型（v0.87）。设为空串可跳过预下载与本地验证（离线构建/镜像瘦身），
# 此时运行期须保证 RERANK_MODEL 已在缓存中，否则 /health 报 model_unavailable。
ARG SANDBOX_RERANK_MODEL=BAAI/bge-reranker-v2-m3-int8

# 基础镜像自带的 OS 包补丁（v0.75，spec D6）：升级后「有修复版本」的 OS 高危从 11 条降到 0。
# ForceIPv4 必需——容器内默认走 IPv6 时 apt-get update 会长时间挂死（实测 >18 分钟不完成）。
RUN sed -i "s|http://deb.debian.org/debian-security|${SANDBOX_APT_MIRROR}/debian-security|; \
            s|http://deb.debian.org/debian|${SANDBOX_APT_MIRROR}/debian|" \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get update -o Acquire::ForceIPv4=true \
    && apt-get upgrade -y -o Acquire::ForceIPv4=true \
    && apt-get install -y --no-install-recommends -o Acquire::ForceIPv4=true iptables \
    && rm -rf /var/lib/apt/lists/*

# 基础运行时依赖锁版本（见 requirements.base.txt 的说明）
COPY requirements.base.txt .
RUN pip install --no-cache-dir --upgrade pip setuptools wheel \
    && pip install --no-cache-dir -r requirements.base.txt \
       -i ${SANDBOX_PIP_INDEX_URL}

ENV EMBED_CACHE_DIR=/opt/fastembed-cache
ENV EMBED_MODEL=${SANDBOX_EMBED_MODEL}
RUN mkdir -p /opt/fastembed-cache && \
    HF_ENDPOINT=${SANDBOX_HF_ENDPOINT} HF_HUB_OFFLINE=0 \
    python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='${SANDBOX_EMBED_MODEL}', cache_dir='/opt/fastembed-cache')" \
    || echo "WARNING: embedding model preload failed; BM25 remains available"
RUN HF_HUB_OFFLINE=1 \
    python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='${SANDBOX_EMBED_MODEL}', cache_dir='/opt/fastembed-cache', local_files_only=True, lazy_load=False)"
# 精排模型预下载（约 +0.57 GB）；失败不阻断构建，运行期由 /health 报 model_unavailable
RUN if [ -n "${SANDBOX_RERANK_MODEL}" ]; then \
        HF_ENDPOINT=${SANDBOX_HF_ENDPOINT} HF_HUB_OFFLINE=0 \
        python -c "from fastembed.rerank.cross_encoder import TextCrossEncoder; TextCrossEncoder(model_name='${SANDBOX_RERANK_MODEL}', cache_dir='/opt/fastembed-cache', local_files_only=False, lazy_load=False)" \
        || echo "WARNING: rerank model preload skipped"; \
    fi
RUN if [ -n "${SANDBOX_RERANK_MODEL}" ]; then \
        HF_HUB_OFFLINE=1 \
        python -c "from fastembed.rerank.cross_encoder import TextCrossEncoder; TextCrossEncoder(model_name='${SANDBOX_RERANK_MODEL}', cache_dir='/opt/fastembed-cache', local_files_only=True, lazy_load=False)"; \
    fi
ENV HF_HUB_OFFLINE=1

WORKDIR /app

# 领域包依赖清单（PLAN 7.4）：由 server/sandbox_build.py 按各包
# requires_modules 自动生成；默认文件只有注释（不装额外依赖）。
COPY requirements.pack.txt .
RUN pip install --no-cache-dir -r requirements.pack.txt \
    -i ${SANDBOX_PIP_INDEX_URL}

COPY server.py .
COPY rerank_server.py .
COPY rerank_probe.py .
COPY entrypoint.sh .

# 非 root 运行（entrypoint.sh 配置完 iptables 后降权到该用户）
RUN useradd -m sandbox && chown -R sandbox /app && chmod +x entrypoint.sh

# 运行期不需要包管理器（出网已在 entrypoint.sh 封锁，装包本就不可行）。
# 基础镜像自带的 pip/setuptools 副本是唯一「有修复版本」的残留漏洞来源（spec D5）。
RUN pip uninstall -y pip setuptools \
    && rm -rf /usr/local/lib/python3.12/ensurepip \
    && python -c "import fastapi, uvicorn, fastembed; print('runtime imports ok')"

ENTRYPOINT ["/app/entrypoint.sh"]
