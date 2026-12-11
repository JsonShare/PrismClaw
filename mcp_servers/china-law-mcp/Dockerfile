#
# china-law-mcp — 法条检索 MCP 服务（容器形态）。
#
# 构建上下文是服务目录本身（compose 中 `context: ../../mcp_servers/china-law-mcp`）。
#
# 为什么保留源码目录而不只装 wheel：official.py 用
# `Path(__file__).resolve().parents[2] / "vendor"` 定位 vendored 的上游 server，
# parents[2] 在 src 布局下等于本目录的父级。装进 site-packages 后该路径会指向
# python3.12/，vendor 就找不到了。故运行时用 PYTHONPATH=/app/src 让源码副本生效，
# wheel 只负责把依赖装进 site-packages。

FROM prismclaw/base-python:3.12.7-ubuntu24.04 AS builder
ARG UV_INDEX_URL=
ARG PIP_INDEX_URL=
ENV PIP_NO_CACHE_DIR=1 \
    PIP_RETRIES=10 \
    PIP_TIMEOUT=120 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_HTTP_TIMEOUT=120
# uv 从 PyPI 安装而非 COPY ghcr.io 镜像：后者在弱网下经常 pull 截断，
# 且只是为了一个静态二进制；pip 源已由 UV_INDEX_URL / PIP_INDEX_URL 统一控制。
RUN if [ -n "${PIP_INDEX_URL}" ]; then export PIP_INDEX_URL="${PIP_INDEX_URL}"; fi \
    && pip install --no-cache-dir --retries 10 --timeout 120 uv==0.5.9
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN if [ -n "${UV_INDEX_URL}" ]; then export UV_INDEX_URL="${UV_INDEX_URL}"; fi \
    && uv pip install --system --python /usr/local/bin/python .

FROM prismclaw/base-python:3.12.7-ubuntu24.04 AS runtime
ARG APT_MIRROR=
ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src
# git 是运行期必需：上游 server 在语料仓库里跑 git 读历史/按日期取条文。
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) \
    && apt-get install -y --no-install-recommends tini ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10002 agentuser \
    && useradd -u 10002 -g agentuser -m -s /usr/sbin/nologin agentuser
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
WORKDIR /app
COPY src ./src
COPY vendor ./vendor
USER agentuser
EXPOSE 9003
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9003/health', timeout=3).status==200 else 1)"
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "china_law_mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "9003"]
