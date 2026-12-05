# PrismClaw — multi-stage production Dockerfile.
#
# Stage 1: Build frontend (Node.js)
# Stage 2: Install Python deps into /install prefix
# Stage 3: Runtime (non-root, minimal)
#
# Build:
#   docker build -t prismclaw:latest .
#
# 私有化部署裁剪（只编译启用的域）：
#   docker build --build-arg PRISMCLAW_DOMAINS=legal -t prismclaw:legal .
#
# Run (via compose):
#   docker compose -f deploy/compose.multi.yaml up -d
#
# 仓库三目录布局（backend/ · frontend/ · mcp_servers/）：容器内镜像此布局，
# 使 resolve_project_root() 的 backend/ 前缀 markers 在 dev 与容器中行为一致。

# Pin Python patch version to avoid :slim (mutable) tag drift between builds.
# Bump deliberately after scanning with `docker scout cves`.
ARG PYTHON_VERSION=3.12.7

# ── 域裁剪参数 ──────────────────────────────────────────────────────
# 空值 = 全量编译（读取 scripts/compile/domains.yaml）;
# 逗号分隔 = 仅编译指定域，例如 PRISMCLAW_DOMAINS=legal
ARG PRISMCLAW_DOMAINS=""

# ── Stage 1: Frontend build ───────────────────────────────────────────
FROM node:20-alpine AS frontend-builder
ARG PRISMCLAW_DOMAINS
WORKDIR /app

# 复制配置和生成脚本，根据域裁剪配置生成前端映射
COPY scripts/compile/domains.yaml ./scripts/compile/domains.yaml
COPY scripts/compile/domains-registry.mjs ./scripts/compile/domains-registry.mjs
COPY frontend/subpackages/ ./frontend/subpackages/
# 生成脚本会校验每个启用域自带 backend/src/subpackages/<域>/pyproject.toml，
# 缺文件直接 exit 1。Stage 1 原先只拷了前端与脚本，导致构建必然失败。
COPY backend/src/subpackages/ ./backend/src/subpackages/
RUN PRISMCLAW_DOMAINS=${PRISMCLAW_DOMAINS} node scripts/compile/domains-registry.mjs

# 安装前端依赖并构建（_lazy_map.generated.ts 已在 frontend/src/domains/ 下）
#
# 包管理器是 pnpm（仓库有 frontend/pnpm-lock.yaml，且 ba100dc 已删除
# package-lock.json）。此前这里用 npm ci + COPY package-lock.json，本地有
# 未跟踪的残留 lock 文件时能过，干净检出必定报
# "/frontend/package-lock.json: not found"。
# NPM_REGISTRY 仅用于覆盖 registry（pnpm 也读 npm config）。
ARG NPM_REGISTRY=https://registry.npmjs.org
# 锁文件是 lockfileVersion '9.0'（pnpm 9+ 的格式），与 pnpm 10 兼容。
# 但 pnpm-workspace.yaml 只写了 allowBuilds 占位、没有 packages 字段，
# pnpm 9 会直接报 "packages field missing or empty" 而无法启动；pnpm 10
# 允许空 workspace。故这里钉 pnpm 10，与仓库本地开发版本保持一致。
ARG PNPM_VERSION=10.34.4
WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm config set fetch-retries 5 \
    && npm config set fetch-retry-maxtimeout 120000 \
    && npm install -g "pnpm@${PNPM_VERSION}" \
    && pnpm install --frozen-lockfile
COPY frontend/src/ ./src/
COPY frontend/public/ ./public/
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json frontend/tsconfig.app.json frontend/tsconfig.node.json ./
RUN npm run build

# ── Stage 1b: Node 运行时（glibc 版，供 app 容器内的 npx 型 MCP 使用）──
# 不能复用 frontend-builder（alpine/musl），运行阶段是 debian/glibc。
FROM node:20-bookworm-slim AS node-runtime

# ── Stage 2: Python dependency build (main + domain modules) ─────────
FROM python:${PYTHON_VERSION}-slim AS builder
ARG PRISMCLAW_DOMAINS
WORKDIR /build

# 从 Stage 1 复制域裁剪变量（Stage 1 有 Node.js 已执行生成脚本）
COPY --from=frontend-builder /app/scripts/compile/out/.domains.env ./scripts/compile/out/.domains.env

# 安装主包（核心，域包依赖此）。源码稍后复制以利用 Docker 层缓存分离依赖与代码。
# 加 pip 重试：默认只重试 5 次且超时 15s，跨海缆下载大 wheel 时偶发
# "JSONDecodeError: Unterminated string"（元数据被截断）会让整个构建失败。
ENV PIP_RETRIES=10 PIP_TIMEOUT=120
COPY backend/pyproject.toml ./backend/pyproject.toml
RUN pip install --no-cache-dir --prefix=/install "./backend[postgres]"

# 复制主包源码（域模块安装依赖此结构：PRISMCLAW_BACKEND_PATHS 形如 backend/src/subpackages/<域>）
COPY backend/src/ ./backend/src/

# 根据 .domains.env 只安装启用的域模块（各域有自己的 pyproject.toml 声明 entry-point + 依赖）
#
# --no-deps 是必须的：域包把 `prismclaw>=0.1.0,<2.0.0` 写成硬依赖，但 prismclaw
# 从未发布到 PyPI（私有包）。上面主包是用 `--prefix=/install` 装的，该前缀不在
# 构建期 sys.path 上，pip 解析域依赖时看不到它 → 转而查 PyPI → 必然
# "No matching distribution found" 失败。主包及其全部依赖已由上一 RUN 装齐，
# 域包自身的第三方依赖（目前没有）请在 domains.yaml 里另行登记。
RUN set -a && . scripts/compile/out/.domains.env && set +a && \
    IFS=','; for path in $PRISMCLAW_BACKEND_PATHS; do \
      if [ -d "$path" ]; then \
        echo "  ↳ Installing domain: $(basename $path)"; \
        pip install --no-cache-dir --no-deps --prefix=/install "$path"; \
      fi; \
    done

# ── Stage 3: Runtime ──────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim
WORKDIR /app

# Runtime system deps: tini for signal forwarding, curl for healthcheck
# bubblewrap：bash 工具的进程隔离（sandbox.enforce=true 时必需）
# libicu72：officecli（.NET 单文件）运行时硬依赖，缺失报 HRESULT 0x8007000E
# libreoffice-writer：提供 soffice，PrismDoc .docx → .pdf 渲染用
# fonts-noto-cjk：中文 PDF 缺字体时会输出方块字
# 合成一层 apt，列表只清理一次。
RUN apt-get update && apt-get install -y --no-install-recommends \
    tini curl bubblewrap \
    libicu72 \
    libreoffice-writer \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# PrismDoc 导出端点在本容器执行（不是 runtime-agent），故 app 镜像同样需要
# officecli；与 runtime-agent 共用同一份安装脚本，版本/哈希只维护一处。
ARG OFFICECLI_VERSION=v1.0.163
ARG TARGETARCH
COPY deploy/scripts/install-officecli.sh /tmp/install-officecli.sh
RUN OFFICECLI_VERSION="${OFFICECLI_VERSION}" TARGETARCH="${TARGETARCH}" \
    sh /tmp/install-officecli.sh \
    && rm -f /tmp/install-officecli.sh

# Python deps from builder (includes domain modules)
COPY --from=builder /install /usr/local

# Application source — 镜像仓库 backend/ 布局，使 resolve_project_root() markers 一致
COPY backend/src/ ./backend/src/
# 域 manifest 必须在源码之后落盘：Stage 1 已按 domains.yaml 生成
# `<域>/_manifest_generated.py` 并校验，但该文件被 .gitignore 排除，干净检出时
# 宿主机不存在——`COPY backend/src/` 带不进来。漏掉这步，`get_manifest()`
# 里的 `from .._manifest_generated import MANIFEST` 会在运行期抛
# ModuleNotFoundError（启动时域注册与 /api/domains 都会触发）。
# 放在 source 之后，确保生成物覆盖任何陈旧副本。
COPY --from=frontend-builder /app/backend/src/subpackages/ ./backend/src/subpackages/
# 表结构 SQL：应用启动时按域执行，镜像内路径与仓库布局保持一致
# （deploy/postgres/sql/，sql_root() 按仓库根推导，扁平化会让本地与容器分叉）
COPY deploy/postgres/sql/ ./deploy/postgres/sql/
# 静态能力权威源：启动时 sync_prismclaw_home() 读它，同步到 ~/.prismclaw/assets。
# 不打进镜像 → assets 为空、技能/插件/子代理全部不可用（启动会直接抛错）。
COPY backend/.prismclaw/ ./backend/.prismclaw/
# 配置不打包进镜像：真实配置含密钥，由 compose 以只读方式挂载到
# /app/backend/configs。镜像内不放 *.yaml，避免密钥随镜像分发。

# Built frontend from Stage 1 — 镜像仓库 frontend/ 布局
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

# docx 原生修订桥在 app 容器内由 backend 子进程调用（docx_review_native.py）。
# frontend-builder 阶段未 COPY frontend/scripts/，故桥脚本直接从构建上下文复制；
# @eigenpal/docx-editor-agents 依赖取自 frontend-builder 的 pnpm 产物。
COPY frontend/scripts/ ./frontend/scripts/
COPY --from=frontend-builder /app/frontend/node_modules/ ./frontend/node_modules/

# Node/npm/npx（glibc 版）— npx 型 stdio MCP 由 app 进程拉起
COPY --from=node-runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Non-root runtime user (UID 10001 to avoid clashing with host users)
# /workspace 必须在此创建并 chown：Docker 命名卷首次挂载到空目录时，
# 会继承镜像内该目录的属主。否则卷为 root:root 0755，非 root 进程
# 无法创建 /workspace/<user_id>/ 等工作区目录。
RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid 10001 --home-dir /app/home --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/home /workspace /runtime/cache/pip /runtime/cache/npm /runtime/cache/uv \
    && chown -R appuser:appuser /app /workspace /runtime
USER appuser
ENV HOME=/app/home
# 主包源码位于 backend/src/，域模块也在此路径下可直接 import
ENV PYTHONPATH=/app/backend/src
# 共享运行时根（与 runtime-agent 共用 prismclaw-runtime 卷）
ENV PRISMCLAW_RUNTIME_ROOT=/runtime
ENV PRISMCLAW_SKILL_RUNTIME=/runtime/skills/_default
# 包管理器缓存落 runtime 卷，避免污染 /app/home
ENV PIP_CACHE_DIR=/runtime/cache/pip
ENV NPM_CONFIG_CACHE=/runtime/cache/npm
ENV UV_CACHE_DIR=/runtime/cache/uv

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --retries=3 --start-period=20s \
    CMD curl -f http://localhost:8000/api/health || exit 1

# Run under tini for proper signal handling; bind to 0.0.0.0 inside container.
CMD ["tini", "--", "python", "-m", "uvicorn", \
     "prismclaw.app:create_app", \
     "--factory", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-access-log"]
