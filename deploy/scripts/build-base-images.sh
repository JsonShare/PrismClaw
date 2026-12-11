#!/usr/bin/env bash
# 构建统一 Ubuntu 24.04 基础镜像（Python / Node / Nginx 三层）。
# 必须在仓库根或任意目录执行；脚本以自身位置定位仓库根。
#
# 用法：
#   bash deploy/scripts/build-base-images.sh
#   APT_MIRROR=https://mirrors.tuna.tsinghua.edu.cn bash deploy/scripts/build-base-images.sh
#   PLATFORM=linux/amd64,linux/arm64 bash deploy/scripts/build-base-images.sh  # 双架构底座
#
# 镜像标签与 Dockerfile 的 ARG 默认值保持一致；改版本时两处必须同步。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# 用位置参数而不是空数组展开：macOS 自带 Bash 3.2 在 set -u 下展开空数组会报
# "unbound variable"，位置参数 "$@" 在无参数时始终安全。
set --
# macOS 上 ~/.docker/buildx/activity 的 rename 会报 EPERM；默认使用独立状态目录。
if [ -z "${BUILDX_CONFIG:-}" ] && [ "$(uname)" = "Darwin" ]; then
  export BUILDX_CONFIG=/tmp/prismclaw-buildx-cfg
  mkdir -p "$BUILDX_CONFIG"
fi
# 平台：默认本机架构；交付 Intel 服务器时设 PLATFORM=linux/amd64,linux/arm64
# 一次构建两个平台，不能分两次覆盖同一 tag（后者会丢掉前一个架构）。
if [ -n "${PLATFORM:-}" ]; then
  set -- "$@" --platform "$PLATFORM"
fi
# apt 源与 Python 源码包默认清华镜像：官方源跨洋弱网下底座构建常卡数十分钟
# （实测 python.org 13 KB/s、清华 1.1 MB/s）。
# NODE_REGISTRY 是 NodeSource 安装脚本地址、NGINX_REPO 是 nginx.org apt 源，这两家
# 都没有国内镜像（清华/阿里/华为/USTC/腾讯全 404），只能留官方。
# 网络良好时设 APT_MIRROR= 即可回退官方源：因此这里必须用 `${VAR-default}`，
# 换成 `:-` 会把「显式留空」当成未设置、又填回镜像站，逃生口就永远打不开。
export APT_MIRROR="${APT_MIRROR-http://mirrors.tuna.tsinghua.edu.cn}"
export PYTHON_MIRROR="${PYTHON_MIRROR-https://mirrors.tuna.tsinghua.edu.cn/python}"
for var in APT_MIRROR PYTHON_MIRROR NODE_REGISTRY NGINX_REPO PYTHON_VERSION NODE_VERSION NGINX_VERSION; do
  if [ -n "${!var:-}" ]; then
    set -- "$@" --build-arg "$var=${!var}"
  fi
done

cd "$ROOT"
docker buildx build -f deploy/base/Dockerfile --target python \
  -t prismclaw/base-python:3.12.7-ubuntu24.04 "$@" .
docker buildx build -f deploy/base/Dockerfile --target node \
  -t prismclaw/base-node:20.20.2-ubuntu24.04 "$@" .
docker buildx build -f deploy/base/Dockerfile --target nginx \
  -t prismclaw/base-nginx:1.31.10-ubuntu24.04 "$@" .
