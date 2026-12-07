#!/usr/bin/env bash
# 初始化 deploy/configs/ 的容器视角覆盖配置。
#
# 用法：bash deploy/scripts/init-configs.sh
#
# 配置单一来源：
#   backend/configs/*.yaml          共享正式配置（模型/Agent/记忆/安全/Assets），直接挂载进容器
#   deploy/configs/*.example.yaml   容器视角覆盖示例（server/infra），入库、脱敏
#   deploy/configs/*.yaml           容器视角正式覆盖，含真实值、不入库
#   deploy/configs/mcp.json         部署生成物，入库
#
# 已存在的正式覆盖文件不覆盖；收尾只比较键名，不输出任何配置值。
# 若 backend/configs/models.yaml 仍含示例占位值，脚本以非零码退出。

set -euo pipefail

# 以脚本自身位置定位仓库根，不依赖调用方的 cwd
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_DIR="$ROOT/deploy/configs"
BACKEND_CONFIG_DIR="$ROOT/backend/configs"

# 每项格式：<示例绝对路径>:<正式目标文件名>
TEMPLATES=(
  "$ROOT/deploy/configs/server.example.yaml:server.yaml"
  "$ROOT/deploy/configs/infra.example.yaml:infra.yaml"
)

# 只取 ^\s*[A-Za-z_]+: 的键名；注释与值一律不读、不输出
keys() {
  sed -nE 's/^[[:space:]]*([A-Za-z_]+):.*/\1/p' "$1" | sort -u
}

mkdir -p "$TARGET_DIR"

echo "初始化 deploy/configs/ 容器视角覆盖（已存在的文件不覆盖）..."
for entry in "${TEMPLATES[@]}"; do
  src="${entry%%:*}"
  name="${entry##*:}"
  dst="$TARGET_DIR/$name"
  if [ -e "$dst" ]; then
    echo "  跳过（已存在）：deploy/configs/$name"
    continue
  fi
  if [ ! -f "$src" ]; then
    echo "错误：缺少示例 ${src#$ROOT/}" >&2
    exit 1
  fi
  cp "$src" "$dst"
  echo "  已生成：deploy/configs/$name"
done

echo
echo "键名检查（只比键名，不输出任何配置值）..."
for entry in "${TEMPLATES[@]}"; do
  src="${entry%%:*}"
  name="${entry##*:}"
  dst="$TARGET_DIR/$name"
  [ -f "$dst" ] || continue
  missing="$(comm -23 <(keys "$src") <(keys "$dst") | paste -sd, -)"
  if [ -n "$missing" ]; then
    echo "  deploy/configs/$name 缺少示例键：$missing —— 升级后新增字段需人工合并"
  fi
done

echo
MODELS_FILE="$BACKEND_CONFIG_DIR/models.yaml"
if [ ! -f "$MODELS_FILE" ]; then
  echo "错误：缺少 backend/configs/models.yaml；请从 models.example.yaml 创建并填写真实模型配置。" >&2
  exit 2
fi
if grep -Eq 'your-(model|embedding-model|vision-model)|YOUR_API_KEY' "$MODELS_FILE"; then
  echo "错误：backend/configs/models.yaml 仍含示例占位值，尚未配置大模型。" >&2
  echo "      请编辑该文件，填写真实 provider / model / base_url / api_key 后重新执行本脚本。" >&2
  exit 2
fi

echo "启动：docker compose -f deploy/compose.yaml --env-file deploy/.env up -d"
