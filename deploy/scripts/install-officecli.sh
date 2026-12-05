#!/bin/sh
# 安装 officecli 单文件二进制 —— app 与 runtime-agent 共用。
#
# 两个 Dockerfile 的构建上下文都是仓库根（compose: context: ../..），
# 因此版本与架构 sha256 只在这份脚本里维护一次，不再各自复制一段 RUN。
# OFFICECLI_VERSION / TARGETARCH 由调用方 Dockerfile 的 ARG 注入；
# TARGETARCH 由 BuildKit 提供（amd64 / arm64）。
# 用镜像自带 python 下载，避免为一次构建引入 curl 依赖。
set -eux

case "${TARGETARCH}" in
  amd64) asset=x64;   sha=ba4d75d293aefee222659793074d569a3f94a34a28e2894bfe6d018015cffa95 ;;
  arm64) asset=arm64; sha=94dd4e1e5db095d2eec691a74c6fd508bf4b651432aade07d41a217cf997ff83 ;;
  *) echo "unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;;
esac

# GitHub 下载偶发 RemoteDisconnected / Read timed out；构建期重试 3 次，
# 每次失败清掉半成品，避免 sha256 校验拿到截断文件。
# OFFICECLI_URL 可由构建方覆盖（例如网络不通时指向 GitHub 代理）；
# 默认仍是官方 release，sha256 校验对任何来源都强制执行。
url="${OFFICECLI_URL:-https://github.com/iOfficeAI/OfficeCLI/releases/download/${OFFICECLI_VERSION}/officecli-linux-${asset}}"
i=1
while [ "$i" -le 3 ]; do
  rm -f /tmp/officecli
  if python -c "import sys,urllib.request; urllib.request.urlretrieve(sys.argv[1], '/tmp/officecli')" "$url"; then
    break
  fi
  if [ "$i" -eq 3 ]; then
    echo "officecli download failed after 3 attempts" >&2
    exit 1
  fi
  i=$((i + 1))
  sleep 5
done
echo "${sha}  /tmp/officecli" | sha256sum -c -
install -m 0755 /tmp/officecli /usr/local/bin/officecli
rm -f /tmp/officecli
officecli --version
