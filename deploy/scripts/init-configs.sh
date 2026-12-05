#!/usr/bin/env bash
# 初始化 deploy/configs/ 运行期配置：从仓库模板复制到部署目录，已存在的文件不覆盖。
#
# 用法：bash deploy/scripts/init-configs.sh
#
# 模板来源：
#   deploy/templates/{server,infra}.yaml                        容器视角
#   backend/configs/{agent,capability_policy,memory,models,security}.example.yaml
#                                                              宿主机视角（去掉 .example）
#
# 收尾只比较键名、不输出任何配置值：现网文件可能含 API Key，绝不打到终端。

set -euo pipefail

# 以脚本自身位置定位仓库根，不依赖调用方的 cwd
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TARGET_DIR="$ROOT/deploy/configs"

# 每项格式：<模板绝对路径>:<目标文件名>
TEMPLATES=(
  "$ROOT/deploy/templates/server.yaml:server.yaml"
  "$ROOT/deploy/templates/infra.yaml:infra.yaml"
  "$ROOT/backend/configs/agent.example.yaml:agent.yaml"
  "$ROOT/backend/configs/capability_policy.example.yaml:capability_policy.yaml"
  "$ROOT/backend/configs/memory.example.yaml:memory.yaml"
  "$ROOT/backend/configs/models.example.yaml:models.yaml"
  "$ROOT/backend/configs/security.example.yaml:security.yaml"
)

# 只取 ^\s*[A-Za-z_]+: 的键名；注释与值一律不读、不输出
keys() {
  sed -nE 's/^[[:space:]]*([A-Za-z_]+):.*/\1/p' "$1" | sort -u
}

mkdir -p "$TARGET_DIR"

echo "初始化 deploy/configs/（已存在的文件不覆盖）..."
for entry in "${TEMPLATES[@]}"; do
  src="${entry%%:*}"
  name="${entry##*:}"
  dst="$TARGET_DIR/$name"
  if [ -e "$dst" ]; then
    echo "  跳过（已存在）：deploy/configs/$name"
    continue
  fi
  if [ ! -f "$src" ]; then
    echo "错误：缺少模板 ${src#$ROOT/}" >&2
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
    echo "  deploy/configs/$name 缺少模板键：$missing —— 升级后新增字段需人工合并"
  fi
done

echo
echo "启动：docker compose -f deploy/compose.yaml --env-file deploy/.env up -d"
