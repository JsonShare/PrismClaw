#!/usr/bin/env bash
# 一键更新运行栈：构建（Docker 层缓存自动跳过未变更部分）→ 滚动更新 → 健康校验 → 镜像指纹
#
#   bash deploy/scripts/update-stack.sh            # 全流程
#   bash deploy/scripts/update-stack.sh --no-build # 跳过构建，只滚动更新 + 校验
#
# 与 make docker-build / docker-run 的区别：本脚本是「更新已有栈」的完整闭环，
# 含健康等待与镜像指纹输出，可直接作为「容器跑的是哪个版本」的证据留档。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT"

COMPOSE="docker compose -f deploy/compose.yaml"
HEALTH_TIMEOUT=300

# macOS Docker Desktop 自愈：buildx 的 last-activity 遥测目录（~/.docker/buildx/activity/）
# 残留后，下次 rename-over 会因 provenance xattr 报 EPERM 导致构建直接失败。
# 注意 builder 名不止一个（default / desktop-linux …），必须整目录清理。
# 这些只是构建活动记录，删除无副作用（buildx 会重建）。
if [[ "$(uname)" == "Darwin" && -d "$HOME/.docker/buildx/activity" ]]; then
    rm -f "$HOME"/.docker/buildx/activity/* "$HOME"/.docker/buildx/.tmp-current* 2>/dev/null || true
fi

if [[ "${1:-}" != "--no-build" ]]; then
    echo "→ [1/4] 重扫 MCP 服务并生成 compose 片段..."
    python3 scripts/gen-mcp-services.py

    echo "→ [2/4] 构建镜像（层缓存生效，未变更的服务秒过）..."
    $COMPOSE build
else
    echo "→ [2/4] 跳过构建（--no-build）"
fi

echo "→ [3/4] 滚动更新容器..."
$COMPOSE up -d

echo "→ 等待健康检查（最长 ${HEALTH_TIMEOUT}s）..."
deadline=$((SECONDS + HEALTH_TIMEOUT))
while true; do
    # 未就绪 = 仍在 starting / unhealthy / restarting 的行（Exited 的 runtime-init 不算）
    not_ready="$($COMPOSE ps | grep -E '\(health: starting\)|\(unhealthy\)|Restarting' || true)"
    if [[ -z "$not_ready" ]]; then
        echo "✅ 全部服务就绪"
        break
    fi
    if (( SECONDS >= deadline )); then
        echo "❌ 超时：以下服务未就绪" >&2
        echo "$not_ready" >&2
        $COMPOSE ps >&2
        exit 1
    fi
    sleep 5
done

echo "→ [4/4] 当前栈镜像指纹（留档核对用）："
docker compose -f deploy/compose.yaml ps --format '{{.Name}}\t{{.Image}}\t{{.Status}}' | sort
echo "---"
docker images --format '{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.CreatedAt}}' | grep 'prismclaw/' | grep '1\.0\.0\.0' | sort
