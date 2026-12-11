#!/usr/bin/env bash
# 统一镜像构建入口：唯一负责「用哪个 buildx 状态目录、构建哪些平台、要不要先建底座」。
#
#   bash deploy/scripts/build-images.sh                    # 底座 + 业务镜像（本机架构）
#   bash deploy/scripts/build-images.sh --no-base          # 只构建业务镜像（底座已就绪）
#   bash deploy/scripts/build-images.sh --no-base web app  # 只重建指定服务
#   bash deploy/scripts/build-images.sh --platform linux/amd64,linux/arm64   # 双架构交付
#   bash deploy/scripts/build-images.sh --no-base -f deploy/compose.multi.yaml web prismclaw  # 多 Worker 形态
#
# 调用方：make docker-build / make docker-build-amd64、deploy/scripts/update-stack.sh。
# 构建源（PIP_INDEX_URL / NPM_REGISTRY / APT_MIRROR / UV_INDEX_URL）只由 compose 片段里的
# ${VAR-default} 决定，本脚本不读、不传、不设默认——第二份定义迟早与 compose 漂移。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

# 业务镜像 tag 的唯一产生地在 lib/image-tag.sh；compose 片段用 ${PRISMCLAW_TAG:?} 读取，
# 缺了直接报错。构建侧与部署侧都必须 source 同一份逻辑，否则两边各算一个 tag。
source "$ROOT/deploy/scripts/lib/image-tag.sh"
echo "→ 镜像 tag：${PRISMCLAW_TAG}"

# 用法（由文件头注释生成，改注释即可，不必再同步一处行号）：
usage() {
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "${BASH_SOURCE[0]}"
}

# macOS 上 buildx 把构建活动记录写到 ~/.docker/buildx/activity，rename 会因
# provenance xattr 报 EPERM，整个构建直接中止：报错信息只说 "failed to update
# builder last activity time"，看不出是状态目录权限问题。该目录只是遥测、不进入
# 产物，统一挪到 /tmp。非 Darwin 不设，避免把已有自定义 builder 的状态目录藏起来。
if [ -z "${BUILDX_CONFIG:-}" ] && [ "$(uname)" = "Darwin" ]; then
    export BUILDX_CONFIG=/tmp/prismclaw-buildx-cfg
fi
if [ -n "${BUILDX_CONFIG:-}" ]; then
    mkdir -p "$BUILDX_CONFIG"
fi

# 输出不是终端时（重定向到日志 / CI），BuildKit 的 TTY 进度条会退化成整段静默：
# 上一次部署有 9 分钟只看到一行 "Building"，出问题无法定位。plain 逐行给步骤名。
if [ -z "${BUILDKIT_PROGRESS:-}" ] && [ ! -t 1 ]; then
    export BUILDKIT_PROGRESS=plain
fi

# 串行构建：compose build 默认并行，6 个镜像同时 apt 会全部挤在 Docker Desktop 的
# http.docker.internal:3128 代理上。实测那时索引下载掉到 15–39 kB/s，且 apt 收到的
# arm64 索引与 Release 哈希对不上（Hash Sum mismatch），整轮构建白等 9 分钟后 exit 100；
# 同一 URL 单线程取回则 1.6 MB/s、哈希正确。apt 层一旦建成即被缓存，串行只在首次付费。
export COMPOSE_PARALLEL_LIMIT="${COMPOSE_PARALLEL_LIMIT:-1}"

build_base=1
platform=""
compose_file="deploy/compose.yaml"
services=()
while [ $# -gt 0 ]; do
    case "$1" in
        --no-base)
            build_base=0
            ;;
        --platform)
            shift
            platform="${1:-}"
            ;;
        --platform=*)
            platform="${1#*=}"
            ;;
        -f | --file)
            shift
            compose_file="${1:-}"
            ;;
        --file=*)
            compose_file="${1#*=}"
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        -*)
            echo "未知参数：$1（可用：--no-base、--platform <列表>、-f <compose 文件>；不带横线的参数按服务名处理）" >&2
            exit 2
            ;;
        *)
            services+=("$1")
            ;;
    esac
    shift
done
if [ "$build_base" = "0" ] && [ -n "$platform" ]; then
    echo "→ 跳过底座却指定了平台：请先自行构建 ${platform} 的底座镜像" >&2
fi

# 双架构必须与 compose.multiarch.yaml 一起构建：同一 tag 先后构建两个平台会让
# 后一次替换镜像索引，丢掉前一个架构。该片段只声明 platforms，构建源仍来自各
# service 的 compose 片段。换成自定义 -f 时不叠加：那种文件的服务集合未知，
# 硬塞会报 unknown service。
compose=(-f "$compose_file")
if [ -n "$platform" ]; then
    if [ "$compose_file" = "deploy/compose.yaml" ]; then
        compose+=(-f deploy/compose.multiarch.yaml)
    else
        echo "→ 注意：-f 与 --platform 同用，不再自动叠加 compose.multiarch.yaml（请自行声明 platforms）" >&2
    fi
fi

# 构建前断言：compose 必须把所有业务镜像解析到本次 tag。少了这一步，某个片段若还写着
# 字面量 tag，构建会「成功」退出却打出一套旧 tag 镜像——今天 3 个 MCP 镜像就是这样静默
# 退回旧 tag 的，直到肉眼查 docker images 才发现。底座镜像不在此列（它是内容描述式 tag）。
mismatched="$(docker compose "${compose[@]}" config --images 2>/dev/null \
    | grep '^prismclaw/' | grep -v '^prismclaw/base-' | grep -v ":${PRISMCLAW_TAG}$" || true)"
if [ -n "$mismatched" ]; then
    echo "❌ 以下镜像没有解析到 tag ${PRISMCLAW_TAG}：" >&2
    printf '%s\n' "$mismatched" >&2
    echo "   多半是某个 compose 片段或 mcp.service.yaml 还写着字面量 tag；跑 make mcp-scan 重新生成后再试。" >&2
    exit 1
fi

if [ "$build_base" = "1" ]; then
    echo "→ [1/2] 构建基础镜像（python / node / nginx）..."
    PLATFORM="$platform" bash deploy/scripts/build-base-images.sh
else
    echo "→ [1/2] 跳过基础镜像（--no-base）"
fi

# 标签拼装里每个变量都要写花括号：bash 3.2（macOS 自带）会把紧跟在裸 `$var` 后的
# 全角字符首字节吞进变量名，报 "label?: unbound variable"，且只在对应的值非空时才炸。
services_csv="${services[*]:-}"
label="业务镜像"
if [ -n "$services_csv" ]; then
    label="${label}：${services_csv}"
fi
if [ -n "$platform" ]; then
    label="${label}（平台 ${platform}）"
fi
echo "→ [2/2] 构建${label}..."
# 构建源不在这里透传：compose 片段已用 ${VAR-default} 读环境变量（含 deploy/.env），
# 再补一遍 --build-arg 等于给同一件事开第二条优先级通道（CLI --build-arg 会盖掉
# service 自己声明的 args），是纯冗余。
# 单服务构建也走这里：macOS 上任何一次裸 `docker compose build` 都会撞 buildx
# activity EPERM，只有经过本脚本才带着正确的 BUILDX_CONFIG。
docker compose "${compose[@]}" build ${services[@]+"${services[@]}"}
