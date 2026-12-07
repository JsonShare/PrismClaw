# PrismClaw 构建与部署快捷命令
# 运行 `make help` 查看所有可用命令

.PHONY: help \
        dev-cloud build-cloud run-cloud stop-cloud \
        docker-build docker-update docker-build-amd64 docker-save-images docker-run docker-stop docker-logs \
        mcp-dev mcp-test mcp-http \
        mcp-law-http mcp-law-test mcp-law-corpus mcp-law-index \
        test

help:
	@echo "PrismClaw 部署管理命令:"
	@echo ""
	@echo "  ================ 云端 Web 服务部署 (B/S) ================"
	@echo "    make dev-cloud         本地开发: 启动 Vite 和 Uvicorn"
	@echo "    make build-cloud       构建前端静态资源到 frontend/dist (pnpm，同 scripts/build-frontend.sh；生产由 web 镜像构建)"
	@echo "    make run-cloud         启动后端 API (同 scripts/start.sh)"
	@echo "    make stop-cloud        停止后端 API (同 scripts/stop.sh)"
	@echo "    make docker-build      构建 Docker 镜像 (project=prismclaw)"
	@echo "    make docker-build-amd64 交叉构建 amd64 镜像 (Intel 服务器部署)"
	@echo "    make docker-save-images  导出镜像 tar 包到 dist/ (docker load 用)"
	@echo "    make docker-update     一键更新: 构建→滚动更新→健康校验→镜像指纹"
	@echo "    make docker-run        启动全栈容器 (postgres + redis + app)"
	@echo "    make docker-stop       停止并移除容器"
	@echo "    make docker-logs       跟踪应用日志"
	@echo ""
	@echo "  ================ web-search-mcp ================"
	@echo "    make mcp-test          运行 web-search-mcp 单测"
	@echo "    make mcp-dev           以 stdio 模式手工冒烟（JSON-RPC 经 stdin/stdout）"
	@echo "    make mcp-http          以 streamable-http 模式本地启动 (:9002)"
	@echo ""
	@echo "  ================ china-law-mcp (conda pyclaw) ================"
	@echo "    make mcp-law-corpus    拉取语料到 ~/.prismclaw/database (两份克隆)"
	@echo "    make mcp-law-test      运行 china-law-mcp 单测"
	@echo "    make mcp-law-http      以 streamable-http 启动 (:9003，核心 Agent 与法律知识库页共用)"
	@echo "    make mcp-law-index     构建/增量更新全文索引（缺失时全量，约 8 分钟）"
	@echo ""
	@echo "  ================ 测试 ================"
	@echo "    make test              全量单测"
	@echo ""
	@echo "  静态页由 web 镜像提供（PC /、H5 /m/）；宿主机 nginx 反代 / 与 /m/ 到 :8080，/api 直连 worker"
	@echo "  参考配置见 deploy/nginx/nginx.conf（整份主配置，不能放进 sites-available）"

# ---------- 测试 ----------

test:
	cd backend && python -m pytest tests/ -q

# ---------- web-search-mcp (独立 MCP 服务，运行环境 conda pyclaw) ----------
# 依赖安装（一次性）: uv pip install -e mcp_servers/web-search-mcp \
#                        --python $(conda info --base)/envs/pyclaw/bin/python

MCP_DIR := mcp_servers/web-search-mcp
MCP_PY := conda run -n pyclaw python

mcp-test:
	cd $(MCP_DIR) && $(MCP_PY) -m pytest -q

# 引擎通过 backend/configs/mcp.json 走 streamable-http；此 target 仅用于
# 手工冒烟（JSON-RPC 经 stdin/stdout）。
mcp-dev:
	cd $(MCP_DIR) && $(MCP_PY) -m web_search_mcp --transport stdio

# 需要 WSM_TOKEN，例如: WSM_TOKEN=dev-token make mcp-http
mcp-http:
	@if [ -z "$${WSM_TOKEN:-}" ]; then echo "✗ 请先设置 WSM_TOKEN"; exit 1; fi
	cd $(MCP_DIR) && $(MCP_PY) -m web_search_mcp --transport http --host 0.0.0.0 --port 9002

# ---------- china-law-mcp (中国法律检索，运行环境 conda pyclaw) ----------
# 跑的是官方 server 的只读副本（mcp_servers/china-law-mcp/vendor/global-law），18 个工具。
# 语料是 global-law 克隆：CLM_GLOBAL_LAW_ROOT 指向它，make mcp-law-corpus 可拉取。
# 依赖安装（一次性）: conda run -n pyclaw pip install -e mcp_servers/china-law-mcp
#
# 只起一份 HTTP 实例：核心 Agent（backend/configs/mcp.json）与法律知识库页
# （backend/src/subpackages/legal）都连它，不再各自拉 stdio 子进程。

LAW_MCP_DIR := mcp_servers/china-law-mcp
LAW_PY := conda run -n pyclaw python
DB_DIR ?= $(HOME)/.prismclaw/database
GLOBAL_LAW_DIR ?= $(DB_DIR)/global-law
ACTS_DIR ?= $(DB_DIR)/china-law

# 拉取两份语料（存在就跳过）；之后启动时自动把 china-law 链成 global-law/china/national/acts
mcp-law-corpus:
	@test -d $(GLOBAL_LAW_DIR)/.git || git clone --depth 1 https://github.com/lexifina/global-law $(GLOBAL_LAW_DIR)
	@test -d $(ACTS_DIR)/.git || git clone https://github.com/lexifina/china-law $(ACTS_DIR)
	# commit-graph 写在 china-law 仓库里才有用：历史读取发生在它内部
	cd $(ACTS_DIR) && git commit-graph write --reachable --changed-paths

mcp-law-test:
	cd $(LAW_MCP_DIR) && PYTHONPATH=src $(LAW_PY) -m pytest -q

# 索引与语料同级：$(DB_DIR)/law-fts/law-fts.db（用户指定的硬约束）。
# 索引缺失时 build 自动全量；已存在则按 git diff 增量（秒级）。
# 日常由 start-local.sh 的 `--ensure` 后台对齐，这个目标用于手动补建/排障。
mcp-law-index:
	cd $(LAW_MCP_DIR) && $(LAW_PY) -m china_law_mcp.index.build

# 本地只绑 127.0.0.1：该实例只服务本机后端，不对外暴露（容器部署另见 deploy/mcp）。
mcp-law-http:
	cd $(LAW_MCP_DIR) && PYTHONPATH=src $(LAW_PY) -m china_law_mcp \
		--transport http --host 127.0.0.1 --port 9003

# ---------- 云端 Web 部署 (FastAPI + React) ----------

dev-cloud:
	@echo "提示：法律检索需要先单独起一份 MCP HTTP 实例（核心 Agent 与知识库页共用）："
	@echo "  终端 0: make mcp-law-http"
	@echo ""
	@echo "提示：请在两个终端分别运行:"
	@echo "  终端 1: cd backend && uvicorn prismclaw.app:create_app --factory --reload --port 8000"
	@echo "  终端 2: cd frontend && npm run dev"

build-cloud:
	@echo "→ 正在生成域分包注册表（根据 scripts/compile/domains.yaml 裁剪）..."
	node scripts/compile/domains-registry.mjs
	@echo "→ 正在安装后端业务域模块（仅启用的域）..."
	@set -a && . scripts/compile/out/.domains.env && set +a && \
		IFS=','; for path in $$PRISMCLAW_BACKEND_PATHS; do \
			if [ -f "$$path/pyproject.toml" ]; then \
				echo "  ↳ $$(basename $$path)"; \
				pip install -e "$$path" -q 2>&1 || echo "  ⚠ Failed: $$path"; \
			fi; \
		done
	@./scripts/build-frontend.sh

run-cloud:
	@./scripts/start.sh

stop-cloud:
	@./scripts/stop.sh

docker-build: mcp-scan
	@echo "→ 正在构建统一 Ubuntu 24.04 基础镜像..."
	bash deploy/scripts/build-base-images.sh
	@echo "→ 正在构建 Docker 镜像 (project=prismclaw)..."
	docker compose -f deploy/compose.yaml build

docker-run: mcp-scan
	@echo "→ 正在启动 Docker 容器 (project=prismclaw, 端口 8000)..."
	docker compose -f deploy/compose.yaml up -d

# 一键更新：构建（层缓存跳过未变更）→ 滚动更新 → 健康校验 → 镜像指纹
docker-update:
	bash deploy/scripts/update-stack.sh

# 双架构构建（Intel/AMD 服务器交付 + 本机 arm64 运行）：底座 + 6 个业务镜像
# 一次构建同时产出 amd64/arm64 的 manifest list，不能分两次覆盖同一 tag。
# QEMU 模拟较慢属正常；依赖源默认清华/npmmirror，可用环境变量覆盖。
UV_INDEX_URL ?= https://pypi.tuna.tsinghua.edu.cn/simple
# app/runtime 的 pip 与 app 的 npm 也必须显式走国内源；只配 UV_INDEX_URL
# 会让 Python 业务镜像继续直连官方 PyPI，跨洋下载降至 10–20 KB/s。
PIP_INDEX_URL ?= https://pypi.tuna.tsinghua.edu.cn/simple
NPM_REGISTRY ?= https://registry.npmmirror.com
# 裸 ubuntu 无 ca-certificates，APT 镜像源必须用 HTTP 而非 HTTPS
APT_MIRROR ?= http://mirrors.tuna.tsinghua.edu.cn
# macOS 上 ~/.docker/buildx/activity 的 rename 会报 EPERM（与残留文件无关），
# 用独立 BUILDX_CONFIG 把 buildx 状态目录挪到可写位置绕开（详见 DEPLOY.md §3）
export BUILDX_CONFIG ?= /tmp/prismclaw-buildx-cfg
docker-build-amd64: mcp-scan
	@echo "→ [1/2] 构建双架构底座镜像（python/node/nginx）..."
	PLATFORM=linux/amd64,linux/arm64 bash deploy/scripts/build-base-images.sh
	@echo "→ [2/2] 一次构建双架构业务镜像（amd64 + arm64）..."
	docker compose -f deploy/compose.yaml -f deploy/compose.multiarch.yaml build \
		--build-arg UV_INDEX_URL=$(UV_INDEX_URL) \
		--build-arg PIP_INDEX_URL=$(PIP_INDEX_URL) \
		--build-arg NPM_REGISTRY=$(NPM_REGISTRY) \
		--build-arg APT_MIRROR=$(APT_MIRROR)

# 导出镜像 tar 包（含多架构 manifest），拷到服务器后 docker load
docker-save-images:
	@mkdir -p dist
	docker save prismclaw/app:1.0.0.0 prismclaw/agent-standard:1.0.0.0 \
		prismclaw/agent-restricted:1.0.0.0 prismclaw/web:1.0.0.0 \
		prismclaw/mcp-china-law:1.0.0.0 prismclaw/mcp-web-search:1.0.0.0 \
		prismclaw/mcp-lightrag:1.0.0.0 \
		| gzip > dist/prismclaw-images-$(shell date +%Y%m%d).tar.gz
	@echo "→ 已导出 dist/prismclaw-images-$(shell date +%Y%m%d).tar.gz"

# 只滚动更新 + 校验，不重建镜像（配合 docker cp 场景慎用）
docker-update-nobuild:
	bash deploy/scripts/update-stack.sh --no-build

# 扫描 mcp_servers/*/mcp.service.yaml，重生成 compose 片段与生产连接器注册表
mcp-scan:
	@echo "→ 扫描 MCP 服务并生成 compose 片段..."
	@python3 scripts/gen-mcp-services.py

# CI / 提交前检查：生成产物是否与 mcp_servers/ 源不一致
mcp-check:
	@python3 scripts/gen-mcp-services.py --check

docker-stop:
	@echo "→ 正在停止 Docker 容器 (project=prismclaw)..."
	docker compose -f deploy/compose.yaml down

docker-logs:
	@echo "→ 跟踪日志 (Ctrl+C 退出)..."
	docker compose -f deploy/compose.yaml logs -f prismclaw
