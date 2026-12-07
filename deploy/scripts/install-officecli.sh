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

# GitHub release 直连在弱网下实测仅 11 KB/s（35MB 文件需 50+ 分钟）。
# 官方安装脚本（install.sh）默认优先用 d.officecli.ai 镜像、GitHub 兜底，
# 这里沿用同一策略；实测镜像约 1.08 MB/s。两者都强制 SHA256 校验，
# 镜像无法篡改二进制。政企内网可设 OFFICECLI_URL 指向自有镜像。
official_url="https://github.com/iOfficeAI/OfficeCLI/releases/download/${OFFICECLI_VERSION}/officecli-linux-${asset}"
mirror_url="https://d.officecli.ai/releases/download/${OFFICECLI_VERSION}/officecli-linux-${asset}"
if [ -n "${OFFICECLI_URL:-}" ]; then
  urls="${OFFICECLI_URL}"
else
  urls="${mirror_url} ${official_url}"
fi
downloaded=0
for url in ${urls}; do
  i=1
  while [ "$i" -le 3 ]; do
    rm -f /tmp/officecli
    # urlretrieve 的默认 Python UA 会被 d.officecli.ai 的 CDN 用 403 拒绝；
    # 显式带浏览器 UA 可正常下载（实测容器内两源均 200）。超时 30s 避免
    # 大文件下载卡死，失败由外层重试兜底。
    if python - "$url" <<'PY'
import sys, urllib.request
url = sys.argv[1]
req = urllib.request.Request(
    url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
)
with urllib.request.urlopen(req, timeout=30) as r, open("/tmp/officecli", "wb") as f:
    while True:
        chunk = r.read(1024 * 1024)
        if not chunk:
            break
        f.write(chunk)
PY
    then
      downloaded=1
      break
    fi
    if [ "$i" -lt 3 ]; then
      sleep 5
    fi
    i=$((i + 1))
  done
  [ "$downloaded" -eq 1 ] && break
done
if [ "$downloaded" -ne 1 ]; then
  echo "officecli download failed from all sources" >&2
  exit 1
fi
echo "${sha}  /tmp/officecli" | sha256sum -c -
install -m 0755 /tmp/officecli /usr/local/bin/officecli
rm -f /tmp/officecli
officecli --version
