# PrismClaw 统一运行时基础镜像 — Ubuntu 24.04 LTS + 精确版本工具链。
#
# 构建（在仓库根执行）：
#   docker build -f deploy/base/Dockerfile --target python -t prismclaw/base-python:3.12.7-ubuntu24.04 .
#   docker build -f deploy/base/Dockerfile --target node   -t prismclaw/base-node:20.20.2-ubuntu24.04 .
#   docker build -f deploy/base/Dockerfile --target nginx  -t prismclaw/base-nginx:1.31.10-ubuntu24.04 .
# 或一键：bash deploy/scripts/build-base-images.sh
#
# 为什么不用官方 python:3.12.7-slim / node:20-alpine / nginx:1.31-alpine：
#   它们的发行版分别是 Debian 12 / Alpine 3.23 / Alpine 3.24，基础环境不统一。
#   Ubuntu 24.04 自带 Python 3.12.3 / Node 18 / Nginx 1.24，都不是精确版本，
#   所以运行时层必须显式钉到与替换前一致的版本。
#
# 构建参数：
#   APT_MIRROR     把 Ubuntu 官方源主机替换为镜像站主机（如 https://mirrors.tuna.tsinghua.edu.cn）
#   PYPI_MIRROR    传给 pip 的 index-url
#   NODE_REGISTRY  NodeSource 安装脚本地址（默认官方）
#   NGINX_REPO     nginx.org mainline apt 源基础地址
#   PYTHON_VERSION / NODE_VERSION / NGINX_VERSION  精确版本

ARG UBUNTU_VERSION=24.04
FROM ubuntu:${UBUNTU_VERSION} AS base
ENV DEBIAN_FRONTEND=noninteractive
ARG APT_MIRROR=
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i "s|http://archive.ubuntu.com|${APT_MIRROR}|g; s|http://security.ubuntu.com|${APT_MIRROR}|g; s|http://ports.ubuntu.com|${APT_MIRROR}|g" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && rm -rf /var/lib/apt/lists/*

# ── Python 3.12.7（源码编译）─────────────────────────────────────────
FROM base AS python
ARG PYTHON_VERSION=3.12.7
ARG APT_MIRROR=
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i "s|http://archive.ubuntu.com|${APT_MIRROR}|g; s|http://security.ubuntu.com|${APT_MIRROR}|g; s|http://ports.ubuntu.com|${APT_MIRROR}|g" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential wget \
        libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev \
        libffi-dev liblzma-dev libncursesw5-dev tk-dev uuid-dev \
    && rm -rf /var/lib/apt/lists/*
RUN wget -q "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz" -O /tmp/python.tgz \
    && tar -xzf /tmp/python.tgz -C /tmp \
    && cd "/tmp/Python-${PYTHON_VERSION}" \
    && ./configure --prefix=/usr/local --enable-shared --with-ensurepip=install \
        LDFLAGS="-Wl,-rpath /usr/local/lib" \
    && make -j"$(nproc)" \
    && make install \
    && ldconfig \
    && cd / \
    && rm -rf /tmp/python.tgz "/tmp/Python-${PYTHON_VERSION}" \
    && ln -sf /usr/local/bin/python3 /usr/local/bin/python \
    && ln -sf /usr/local/bin/pip3 /usr/local/bin/pip \
    && python --version && pip --version

# ── Node 20.20.2（NodeSource apt）────────────────────────────────────
FROM base AS node
ARG NODE_VERSION=20.20.2
ARG NODE_REGISTRY=https://deb.nodesource.com/setup_20.x
RUN curl -fsSL "${NODE_REGISTRY}" | bash - \
    && apt-get install -y --no-install-recommends "nodejs=${NODE_VERSION}-1nodesource1" \
    && rm -rf /var/lib/apt/lists/* \
    && node --version && npm --version

# ── Nginx 1.31.10（nginx.org mainline apt）───────────────────────────
FROM base AS nginx
ARG NGINX_VERSION=1.31.10
ARG NGINX_REPO=https://nginx.org/packages/mainline/ubuntu
RUN curl -fsSL https://nginx.org/keys/nginx_signing.key \
        | gpg --dearmor -o /usr/share/keyrings/nginx-archive-keyring.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/nginx-archive-keyring.gpg] ${NGINX_REPO} noble nginx" \
        > /etc/apt/sources.list.d/nginx.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends "nginx=${NGINX_VERSION}-1~noble" \
    && rm -rf /var/lib/apt/lists/* \
    && nginx -v
