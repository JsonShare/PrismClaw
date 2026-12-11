#!/usr/bin/env bash
# 一键更新运行栈：构建（Docker 层缓存自动跳过未变更部分）→ 滚动更新 → 健康校验 → 镜像指纹
#
#   bash deploy/scripts/update-stack.sh            # 全流程
#   bash deploy/scripts/update-stack.sh --no-build # 跳过构建，只滚动更新 + 校验
#
# 构建交给 build-images.sh：buildx 状态目录、目标平台在那里一处裁决（构建源归各 compose
# 片段的 ${VAR-default}），这里不再复制一份。本脚本只负责「更新已有栈」的闭环：
# 滚动 → 等就绪 → 留档指纹。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT"

# tag 的唯一产生地与 build-images.sh 共用同一份：滚动更新的 tag 必须与刚构建出来的
# 那个完全一致，否则 compose 会去拉本地不存在的镜像。
source "$REPO_ROOT/deploy/scripts/lib/image-tag.sh"
echo "→ 镜像 tag：${PRISMCLAW_TAG}"

COMPOSE="docker compose -f deploy/compose.yaml"
HEALTH_TIMEOUT=300

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
    # 用法取文件头连续注释块，不再写死行号：改注释就自动生效。
    awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
    exit 0
fi

if [[ "${1:-}" != "--no-build" ]]; then
    echo "→ [1/4] 重扫 MCP 服务并生成 compose 片段..."
    python3 scripts/gen-mcp-services.py

    echo "→ [2/4] 构建镜像（层缓存生效，未变更的服务秒过）..."
    bash deploy/scripts/build-images.sh
else
    echo "→ [2/4] 跳过构建（--no-build）"
fi

echo "→ [3/4] 滚动更新容器..."
$COMPOSE up -d

# 未就绪判定：runtime-init 是一次性初始化，正常退出 0 不算未就绪；其余容器只要
# 不是 running，或健康状态为 starting / unhealthy，都算未就绪。只 grep
# "(health: starting)" 会漏掉 Exited(1) 这类崩溃——容器已经没了，脚本却报
# 「全部服务就绪」，这种假阳性比等超时更糟。
stack_pending() {
    $COMPOSE ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}' \
        | awk -F'|' '
            $1 == "runtime-init" && $2 == "exited" && $4 == "0" { next }
            $2 != "running" || $3 == "starting" || $3 == "unhealthy" {
                printf "%s\t%s\t%s\texit=%s\n", $1, $2, ($3 == "" ? "-" : $3), $4
                bad = 1
            }
            END { if (NR == 0) exit 2; exit bad }
        '
}

echo "→ 等待健康检查（最长 ${HEALTH_TIMEOUT}s）..."
deadline=$((SECONDS + HEALTH_TIMEOUT))
while true; do
    if pending="$(stack_pending)"; then
        echo "✅ 全部服务就绪"
        break
    fi
    if (( SECONDS >= deadline )); then
        echo "❌ 超时：以下服务未就绪" >&2
        printf '%s\n' "$pending" >&2
        $COMPOSE ps -a >&2
        exit 1
    fi
    sleep 5
done

echo "→ [4/4] 当前栈镜像指纹（留档核对用）："
docker compose -f deploy/compose.yaml ps --format '{{.Name}}\t{{.Image}}\t{{.Status}}' | sort
echo "---"
docker images --format '{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.CreatedAt}}' | grep 'prismclaw/' | grep -F "${PRISMCLAW_TAG}" | sort
