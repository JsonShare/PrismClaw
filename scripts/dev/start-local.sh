#!/usr/bin/env bash
# 本地测试启动：后端 + 本地静态托管（scripts/dev/static-server.mjs 模拟 nginx），
# 直接访问已构建好的前端产物。本脚本不编译任何前端——先跑构建脚本：
#   ./scripts/build-frontend.sh      → frontend/dist       (:5173)
#   ./scripts/build-frontend-app.sh  → frontend-app/dist/h5 (:10086)
# 日志与 PID 在 logs/app/（日志按日期 + 大小滚动，见 backend/infra/logging_setup.py 与 scripts/dev/logger.mjs），
# 停止用 ./scripts/dev/stop-local.sh
set -euo pipefail

source "$(dirname "$0")/../lib/common.sh"

# 后端默认 DSN 为 postgresql+asyncpg，asyncpg 属于可选 extra postgres。
if ! "$PYTHON_BIN" -c "import asyncpg" >/dev/null 2>&1; then
  echo "✗ 后端缺少 postgres 依赖（asyncpg），无法启动："
  echo "    cd backend && uv sync --extra postgres"
  exit 1
fi

# 同一个解释器还要能 import uvicorn。PATH 里若混进别的 python（编辑器内置解释器、
# 其它工具链的 python3 等），后端会瞬间退出，脚本只会等到超时并提示「看 log.log」，
# 真正原因（No module named uvicorn）埋在一行里很难发现。
if ! "$PYTHON_BIN" -c "import uvicorn" >/dev/null 2>&1; then
  echo "✗ 当前 python 缺少 uvicorn：${PYTHON_BIN}"
  echo "    请先激活项目环境（conda activate pyclaw / cd backend && uv sync）再运行本脚本"
  exit 1
fi

PC_DIST="$PROJECT_ROOT/frontend/dist"
MOBILE_DIST="$PROJECT_ROOT/frontend-app/dist/h5"
LAW_MCP_DIR="$PROJECT_ROOT/mcp_servers/china-law-mcp"
WEB_SEARCH_MCP_DIR="$PROJECT_ROOT/mcp_servers/web-search-mcp"
LIGHTRAG_MCP_DIR="$PROJECT_ROOT/mcp_servers/lightrag-mcp"

missing=0
if [ ! -f "$PC_DIST/index.html" ]; then
  echo "✗ 缺少 PC 端产物，请先运行：./scripts/build-frontend.sh"
  missing=1
fi
if [ ! -f "$MOBILE_DIST/index.html" ]; then
  echo "✗ 缺少移动端产物，请先运行：./scripts/build-frontend-app.sh"
  missing=1
fi
[ "$missing" -eq 0 ] || exit 1

if ! command -v node >/dev/null 2>&1; then
  echo "✗ 未找到 node，无法启动静态托管"
  exit 1
fi

# 先停掉上一次启动的进程，避免旧进程占端口
"$PROJECT_ROOT/scripts/dev/stop-local.sh" --quiet || true
BACKEND_LOG="$RUN_DIR/log.log"
PC_LOG="$RUN_DIR/frontend.log"
MOBILE_LOG="$RUN_DIR/frontend-app.log"
# 与后端客户端的日志目录约定一致：logs/mcp_server_<name>/
# （客户端侧由 install_mcp_client_logging 写 logs/mcp_client_<name>/）
# log.log / error.log 由 mcp_logkit 写入（含日期+大小滚动）。
LAW_MCP_LOG_DIR="$PROJECT_ROOT/logs/mcp_server_china-law-mcp"
WEB_SEARCH_MCP_LOG_DIR="$PROJECT_ROOT/logs/mcp_server_web-search-mcp"
LIGHTRAG_MCP_LOG_DIR="$PROJECT_ROOT/logs/mcp_server_lightrag-mcp"
mkdir -p "$LAW_MCP_LOG_DIR" "$WEB_SEARCH_MCP_LOG_DIR" "$LIGHTRAG_MCP_LOG_DIR"
# 超时提示指向 log.log（启动后的日志都在这里）
LAW_MCP_LOG="$LAW_MCP_LOG_DIR/log.log"
# 后端日志由 logging_setup 落盘（log.log / error.log），关掉控制台副本避免重复行；
# stdout/stderr 仍重定向到 log.log，用于兜住 logging 安装前的启动异常。
export PRISMCLAW_LOG_CONSOLE=off

for log in "$BACKEND_LOG" "$PC_LOG" "$MOBILE_LOG"; do
  : >"$log"
done

# 上一进程已停，此时 8000 上若还有监听，一定是别的服务（最常见：docker compose
# 里的 prismclaw 容器还在跑）。不拦的话后端起不来，而 wait_port 会把对方当成本次
# 启动成功——最坏结果是前端连到旧镜像，菜单与后端接口对不上，排查方向全错。
if lsof -nP -iTCP:"$BACKEND_PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "✗ 端口 ${BACKEND_PORT} 已被其它进程占用："
  lsof -nP -iTCP:"$BACKEND_PORT" -sTCP:LISTEN | tail -n +2 | awk '{printf "    %s (pid %s)\n", $1, $2}'
  echo "    若占用者是 docker 里的 prismclaw 容器，先停掉它："
  echo "    docker compose -f deploy/compose.yaml stop prismclaw"
  exit 1
fi

# 先起法律 MCP：后端启动时就会连它（backend/configs/mcp.json 指向 127.0.0.1:9003/mcp），
# 此时若无人监听，后端会连拒 3 次后放弃，知识库页整页显示「服务未就绪」，
# 而本脚本此前只等 8000/5173/10086，于是照样打印「全部已就绪」——登录、菜单都正常，
# 只有知识库坏掉，最容易误判成前端问题。
# 索引对齐必须在起 MCP **之前**发起：MCP 只在启动时挂载索引
# （official.py:_mount_search_index 检查 db 是否已存在）。索引缺失时它
# 会静默退回 git grep——所以编排顺序是「先确保索引存在，再起 MCP」。
#
# `--ensure` 与 `--rebuild` 的区别：索引不存在时只打警告、不构建（首次构建
# 约 8 分钟，不能悄悄塞进启动流程）；索引存在但语料 `git pull` 过了，就增量
# 对齐（通常秒级）。放后台跑，不阻塞启动：SQLite WAL 下读写可并发，增量
# 期间的检索走旧索引，结果最多「略微陈旧」，不会错。
# 语料缺失 / 索引缺失都由 python 侧判定并写日志，这里不做路径猜测。
LAW_INDEX_LOG="$LAW_MCP_LOG_DIR/index.log"
echo "🧩 对齐法律全文索引（后台增量，详见 logs/mcp_server_china-law-mcp/index.log）..."
: >"$LAW_INDEX_LOG"
(cd "$LAW_MCP_DIR" && spawn_detached "$LAW_INDEX_LOG" \
  "$PYTHON_BIN" -m china_law_mcp.index.build --ensure) >/dev/null || \
  echo "  ⚠ 索引对齐未能启动，检索仍可用（走 git grep），详见 $LAW_INDEX_LOG"

echo "⚖️  启动法律知识库 MCP (:${LAW_MCP_PORT})..."
# 与 Makefile 的 mcp-law-http 保持一致：在 MCP 包目录下启动。
# 注入 PRISMCLAW_MCP_SERVER_LOG_DIR / PRISMCLAW_INFRA_PATH 与后端 stdio 分支
# 完全相同（见 engine/mcp/_mixin_connection.py）。进程装上 logkit 后会把
# uvicorn、stdout/stderr、未捕获异常统统一条 logging 记录写进 log.log；
# 这里仍把进程 stderr 指向 boot.log，只为兜住 logkit 安装**之前**的崩溃
# （如 import 失败）——正常情况下该文件始终为 0 字节。
law_pid="$(cd "$LAW_MCP_DIR" && \
  PRISMCLAW_MCP_SERVER_LOG_DIR="$LAW_MCP_LOG_DIR" \
  PRISMCLAW_INFRA_PATH="$PROJECT_ROOT/backend/src/prismclaw/infra" \
  spawn_detached "$LAW_MCP_LOG_DIR/boot.log" \
  "$PYTHON_BIN" -m china_law_mcp --transport http --host 127.0.0.1 --port "$LAW_MCP_PORT")"
echo "$law_pid" >"$RUN_DIR/law-mcp.pid"

# Web 检索 MCP：本地也走 streamable-http（与生产同形态）。backend/configs/mcp.json
# 的 header 用 {env:WEB_SEARCH_MCP_TOKEN}，故这里把同一 token 注入两个进程：
#   - MCP 进程读 WSM_TOKEN（HTTP 分支空 token 直接 503 fail-closed）；
#   - 后端进程从 WEB_SEARCH_MCP_TOKEN 展开 header 占位符（common.sh 已 export）。
echo "🔍 启动 Web 检索 MCP (:${WEB_SEARCH_MCP_PORT})..."
web_search_pid="$(cd "$WEB_SEARCH_MCP_DIR" && \
  WSM_TOKEN="$WEB_SEARCH_MCP_TOKEN" \
  PYTHONPATH="$WEB_SEARCH_MCP_DIR/src${PYTHONPATH:+:$PYTHONPATH}" \
  PRISMCLAW_MCP_SERVER_LOG_DIR="$WEB_SEARCH_MCP_LOG_DIR" \
  PRISMCLAW_INFRA_PATH="$PROJECT_ROOT/backend/src/prismclaw/infra" \
  spawn_detached "$WEB_SEARCH_MCP_LOG_DIR/boot.log" \
  "$PYTHON_BIN" -m web_search_mcp --transport http --host 127.0.0.1 --port "$WEB_SEARCH_MCP_PORT")"
echo "$web_search_pid" >"$RUN_DIR/web-search-mcp.pid"

# LightRAG MCP：同样走 streamable-http。后端把 {env:LIGHTRAG_MCP_TOKEN} 展开进
# Authorization 头，MCP 进程读 LIGHTRAG_TOKEN，两者必须同值（common.sh 已 export）。
# 上游 LightRAG 是用户自部署的宿主机实例，不在本脚本内启动；本地固定 127.0.0.1:9621。
echo "📚 启动 LightRAG MCP (:${LIGHTRAG_MCP_PORT})..."
lightrag_pid="$(cd "$LIGHTRAG_MCP_DIR" && \
  LIGHTRAG_TOKEN="$LIGHTRAG_MCP_TOKEN" \
  LIGHTRAG_UPSTREAM_BASE_URL="http://127.0.0.1:9621" \
  PYTHONPATH="$LIGHTRAG_MCP_DIR/src${PYTHONPATH:+:$PYTHONPATH}" \
  PRISMCLAW_MCP_SERVER_LOG_DIR="$LIGHTRAG_MCP_LOG_DIR" \
  PRISMCLAW_INFRA_PATH="$PROJECT_ROOT/backend/src/prismclaw/infra" \
  spawn_detached "$LIGHTRAG_MCP_LOG_DIR/boot.log" \
  "$PYTHON_BIN" -m lightrag_mcp --transport http --host 127.0.0.1 --port "$LIGHTRAG_MCP_PORT")"
echo "$lightrag_pid" >"$RUN_DIR/lightrag-mcp.pid"

echo "🚀 启动后端 (uvicorn :${BACKEND_PORT})..."
backend_pid="$(spawn_detached "$BACKEND_LOG" \
  "$PYTHON_BIN" -m uvicorn prismclaw.app:create_app --factory \
  --host "$BACKEND_HOST" --port "$BACKEND_PORT")"
echo "$backend_pid" >"$RUN_DIR/backend.pid"

# 本地没有 nginx：用静态服务器托管产物，并把 /api、/v1 反代到后端
start_static() {
  local name="$1" dir="$2" port="$3" log="$4" pid
  echo "🧱 托管 ${name} 静态产物 (:${port})..."
  pid="$(spawn_detached "$log" \
    node "$PROJECT_ROOT/scripts/dev/static-server.mjs" \
    --dir "$dir" --port "$port" --api "http://127.0.0.1:${BACKEND_PORT}" --log "$log")"
  echo "$pid" >"$RUN_DIR/${name}.pid"
}

start_static pc "$PC_DIST" "$PC_PORT" "$PC_LOG"
start_static mobile "$MOBILE_DIST" "$MOBILE_PORT" "$MOBILE_LOG"

echo ""
# set -e 会让任一 wait_port 返回 1 时立即中止，不再往下打印「已启动」
wait_port "$LAW_MCP_PORT" "法律知识库 MCP" "$LAW_MCP_LOG"
wait_port "$WEB_SEARCH_MCP_PORT" "Web 检索 MCP" "$WEB_SEARCH_MCP_LOG_DIR/boot.log"
wait_port "$LIGHTRAG_MCP_PORT" "LightRAG MCP" "$LIGHTRAG_MCP_LOG_DIR/log.log"
wait_port "$BACKEND_PORT" "后端 API" "$BACKEND_LOG"
wait_port "$PC_PORT" "PC 端" "$PC_LOG"
wait_port "$MOBILE_PORT" "移动端" "$MOBILE_LOG"

LAN_IP="$(lan_ip)"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  PrismClaw 本地测试环境已启动（nginx 由静态服务模拟）"
echo ""
echo "  PC 端       http://localhost:${PC_PORT}"
[ -n "$LAN_IP" ] && echo "              http://${LAN_IP}:${PC_PORT}"
echo "  移动端      http://localhost:${MOBILE_PORT}"
[ -n "$LAN_IP" ] && echo "              http://${LAN_IP}:${MOBILE_PORT}"
echo "  API    http://localhost:${BACKEND_PORT}"
echo "  法律 MCP    http://127.0.0.1:${LAW_MCP_PORT}/mcp"
echo "  Web MCP     http://127.0.0.1:${WEB_SEARCH_MCP_PORT}/mcp"
echo "  LightRAG    http://127.0.0.1:${LIGHTRAG_MCP_PORT}/mcp"
echo ""
echo "  日志        logs/app/{log,error,frontend,frontend-app}.log"
echo "  法律 MCP    logs/mcp_server_china-law-mcp/{log,error,boot,index}.log"
echo "  Web MCP     logs/mcp_server_web-search-mcp/{log,error,boot}.log"
echo "  LightRAG    logs/mcp_server_lightrag-mcp/{log,error,boot}.log"
echo "  停止        ./scripts/dev/stop-local.sh"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
