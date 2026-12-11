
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
    WSM_LOG_LEVEL=INFO
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) \
    && apt-get install -y --no-install-recommends tini ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 10002 agentuser \
    && useradd -u 10002 -g agentuser -m -s /usr/sbin/nologin agentuser
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin
USER agentuser
EXPOSE 9002
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9002/health', timeout=3).status==200 else 1)"
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "web_search_mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "9002"]
