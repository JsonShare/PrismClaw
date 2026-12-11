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
#   APT_MIRROR     把 Ubuntu 官方源主机替换为镜像站主机（默认阿里云；清华 ubuntu-ports
#                  的 arm64 索引长期与 Release 不同步，会 Hash Sum mismatch 卡死构建）
#   PYTHON_MIRROR  Python 源码包目录前缀（默认清华镜像；官方 ftp 慢 80 倍）
#   NODE_REGISTRY  NodeSource 安装脚本地址（NodeSource 无国内镜像，只有官方）
#   NGINX_REPO     nginx.org mainline apt 源（nginx.org 无国内镜像，只有官方）
#   PYTHON_VERSION / NODE_VERSION / NGINX_VERSION  精确版本

ARG UBUNTU_VERSION=24.04
FROM ubuntu:${UBUNTU_VERSION} AS base
ENV DEBIAN_FRONTEND=noninteractive
ARG APT_MIRROR=
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && rm -rf /var/lib/apt/lists/*

# ── Python 3.12.7（源码编译）─────────────────────────────────────────
FROM base AS python
ARG PYTHON_VERSION=3.12.7
ARG APT_MIRROR=
# 官方 www.python.org 实测 13 KB/s，27MB 的源码包要下 33 分钟；清华镜像 1.1 MB/s，
# 大小与官方完全一致（27 016 272 字节）。海外构建可传
# --build-arg PYTHON_MIRROR=https://www.python.org/ftp/python 换回官方。
ARG PYTHON_MIRROR=https://mirrors.tuna.tsinghua.edu.cn/python
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) \
    && apt-get install -y --no-install-recommends \
        build-essential wget \
        libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev \
        libffi-dev liblzma-dev libncursesw5-dev tk-dev uuid-dev \
    && rm -rf /var/lib/apt/lists/*
RUN wget -q "${PYTHON_MIRROR}/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tgz" -O /tmp/python.tgz \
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
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) \
    && apt-get install -y --no-install-recommends "nginx=${NGINX_VERSION}-1~noble" \
    && rm -rf /var/lib/apt/lists/* \
    && nginx -v
