#!/usr/bin/env bash
# 供 scripts/*.sh `source` 的公共环境（不设置 set -euo pipefail，由各脚本自行声明）。

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$PROJECT_ROOT"

BACKEND_HOST="${BACKEND_HOST:-0.0.0.0}"
BACKEND_PORT="${PRISMCLAW_PORT:-8000}"
PC_PORT="${PC_PORT:-5173}"
MOBILE_PORT="${MOBILE_PORT:-10086}"
LAW_MCP_PORT="${LAW_MCP_PORT:-9003}"
WEB_SEARCH_MCP_PORT="${WEB_SEARCH_MCP_PORT:-9002}"
LIGHTRAG_MCP_PORT="${LIGHTRAG_MCP_PORT:-9004}"
# 本地 dev 的 HTTP MCP 走 streamable-http（与生产一致），HTTP 分支 token
# fail-closed：token 为空时服务返 503。本地给固定开发值，生产用 deploy/.env 强随机值。
WEB_SEARCH_MCP_TOKEN="${WEB_SEARCH_MCP_TOKEN:-local-dev-web-search-token}"
LIGHTRAG_MCP_TOKEN="${LIGHTRAG_MCP_TOKEN:-local-dev-lightrag-token}"
export WEB_SEARCH_MCP_TOKEN LIGHTRAG_MCP_TOKEN

RUN_DIR="$PROJECT_ROOT/logs/app"
mkdir -p "$RUN_DIR"

# 后端 import 根（域分包直接 import subpackages.<domain>）
export PYTHONPATH="$PROJECT_ROOT/backend/src${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_LOCAL_MODEL_COST_MAP=True
export LITELLM_LOG=ERROR

# bwrap 沙箱：仅 Linux 有；macOS 本地关闭强制
if command -v bwrap >/dev/null 2>&1; then
  export PRISMCLAW_SANDBOX_ENFORCE=true
else
  export PRISMCLAW_SANDBOX_ENFORCE=false
fi

# ── 解释器解析 ────────────────────────────────────────────
# 顺序：$PRISMCLAW_PYTHON → pyclaw → backend/.venv → PATH。
# 不依赖 `conda activate`：它在部分 zsh 场景会静默失败。

# 版本 >=3.12 即可，不探测依赖是否装齐。
_python_usable() {
  local bin="$1"
  [ -x "$bin" ] || return 1
  "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

resolve_python() {
  local candidates=() c conda_bin
  # 1. 调用方显式指定
  [ -n "${PRISMCLAW_PYTHON:-}" ] && candidates+=("$PRISMCLAW_PYTHON")

  # 2. conda pyclaw：从 PATH 里的 conda 推导根目录
  if conda_bin="$(command -v conda 2>/dev/null)" && [ -n "$conda_bin" ]; then
    local env_root
    env_root="$(dirname "$(dirname "$conda_bin")")"
    candidates+=("$env_root/envs/pyclaw/bin/python")
  fi

  # 3. uv 环境
  candidates+=("$PROJECT_ROOT/backend/.venv/bin/python")

  # 4. PATH 兜底
  c="$(command -v python 2>/dev/null || true)"
  [ -n "$c" ] && candidates+=("$c")
  c="$(command -v python3 2>/dev/null || true)"
  [ -n "$c" ] && candidates+=("$c")

  local bin
  for bin in "${candidates[@]}"; do
    if _python_usable "$bin"; then
      printf '%s\n' "$bin"
      return 0
    fi
  done
  return 1
}

hash -r 2>/dev/null || true

PYTHON_BIN="$(resolve_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  {
    echo "✗ 找不到可用的 Python 解释器（需要 >=3.12）。"
    echo "  已尝试："
    echo "    • \$PRISMCLAW_PYTHON"
    echo "    • <conda 根>/envs/pyclaw/bin/python"
    echo "    • backend/.venv/bin/python"
    echo "    • PATH 中的 python / python3"
    echo "  修复任选其一："
    echo "    conda create -n pyclaw python=3.12 && conda activate pyclaw"
    echo "    （并在项目根执行 backend 的依赖安装）"
    echo "    cd backend && uv sync --extra postgres"
    echo "    PRISMCLAW_PYTHON=/path/to/python <脚本>"
  } >&2
  exit 1
fi

# 选中的不是 pyclaw 时提示一次
case "$PYTHON_BIN" in
  */envs/pyclaw/bin/python) ;;
  *)
    echo "⚠ 未使用 conda pyclaw 环境，改用：$PYTHON_BIN（$("$PYTHON_BIN" -V 2>&1)）" >&2
    ;;
esac

# 以独立会话启动，避免进程随启动它的终端退出而被清理。
# 用追加模式：日志框架会原地截断滚动，O_APPEND 保证崩溃输出仍落在当前文件里。
spawn_detached() {
  local log="$1"
  shift
  nohup "$PYTHON_BIN" -c '
import os, sys
try:
    os.setsid()
except OSError:
    pass
os.execvp(sys.argv[1], sys.argv[1:])
' "$@" >>"$log" 2>&1 &
  echo $!
}

wait_port() {
  local port="$1" name="$2" log="$3" i
  for i in $(seq 1 90); do
    if lsof -tiTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
      echo "  ✓ ${name} 已就绪 (端口 ${port})"
      return 0
    fi
    sleep 1
  done
  # 必须返回非 0：之前这里 return 0，脚本照样打印「已启动」并 exit 0，
  # 组件实际没起来却报成功，排查时会被完全带偏。
  echo "  ✗ ${name} 启动超时 (端口 ${port})，请查看 ${log}"
  return 1
}

lan_ip() {
  ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true
}
