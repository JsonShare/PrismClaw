# PrismClaw Runtime-Agent — 工作区执行容器
#
# 构建上下文是**仓库根**（compose 中 `context: ../..`），因此所有 COPY 源
# 都带 `backend/` 前缀。
#
# 构建：
#   docker build -f deploy/runtime/Dockerfile --build-arg TEMPLATE_ID=default-v1 \
#     -t prismclaw/runtime-agent:default-v1 .
#
# 该镜像由 deploy/runtime/compose.yaml 静态声明为固定服务
# （runtime-agent-default / -restricted），不再有动态容器创建路径。

# Pin Python patch version to avoid :slim (mutable) tag drift between builds.
ARG PYTHON_VERSION=3.12.7

# ── Stage 1: 构建 Python 依赖 ────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim AS builder

WORKDIR /build
COPY backend/pyproject.toml ./
COPY backend/src/ ./src/
RUN pip install --no-cache-dir --prefix=/install .

# ── Stage 2: Node 运行时（npx 型 stdio MCP 需要）─────────────────────
FROM node:20-bookworm-slim AS node-src

# ── Stage 2b: docx 修订桥的 Node 依赖 ─────────────────────────────────
# bash 工具在本容器执行（bash.py 统一走 runtime.bash，无本地 subprocess
# 分支），技能 CLI 会经 build_docx_review_artifact() 用 node 跑
# frontend/scripts/docx-review-bridge.mjs。该脚本是 ESM，
# import '@eigenpal/docx-editor-agents' 不认 NODE_PATH，依赖必须落在
# frontend/node_modules/ 下，与 app 容器布局一致。
FROM node:20-alpine AS docx-bridge-deps
ARG NPM_REGISTRY=https://registry.npmjs.org
ARG PNPM_VERSION=10.34.4
WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm install -g "pnpm@${PNPM_VERSION}" \
    && pnpm install --frozen-lockfile

# ── Stage 3: Runtime ────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim

ARG TEMPLATE_ID=default-v1
# officecli 版本与目标架构：TARGETARCH 由 BuildKit 自动注入（amd64/arm64），
# 但它的取值与 officecli 资产名不同，必须显式映射。
ARG OFFICECLI_VERSION=v1.0.163
ARG TARGETARCH

LABEL prismclaw.template_id=${TEMPLATE_ID}
LABEL prismclaw.component=runtime-agent

# tini 负责信号转发；bubblewrap 是 bash 工具的进程隔离（agent 默认 enforce）。
# libicu72 是 officecli（.NET 单文件）运行时硬依赖：缺失时报错
# `Failed to create CoreCLR, HRESULT: 0x8007000E`，看似内存不足、实为缺 ICU。
# 合成一层 apt，列表只清理一次。
RUN apt-get update && apt-get install -y --no-install-recommends \
    tini \
    bubblewrap \
    libicu72 \
    && rm -rf /var/lib/apt/lists/*

# app 容器的导出端点与 runtime-agent 的 bash 工具都需要 officecli；
# 两者构建上下文同为仓库根，共用一份脚本，版本/架构哈希只维护一处。
# 脚本内用镜像自带 python 下载，不引入 curl 依赖。
COPY deploy/scripts/install-officecli.sh /tmp/install-officecli.sh
RUN OFFICECLI_VERSION="${OFFICECLI_VERSION}" TARGETARCH="${TARGETARCH}" \
    sh /tmp/install-officecli.sh \
    && rm -f /tmp/install-officecli.sh

# Node / npm / npx（现网 11 个 stdio MCP 全部是 `npx -y <pkg>`）
COPY --from=node-src /usr/local/bin/node /usr/local/bin/node
COPY --from=node-src /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# Python 依赖（含 prismclaw 包）
COPY --from=builder /install /usr/local

# 应用源码 — 镜像仓库 backend/ 布局，使 resolve_project_root() markers 一致
WORKDIR /app
COPY backend/src/ ./backend/src/

# docx 原生修订桥：脚本 + ESM 依赖（见 Stage 2b）。
# 技能 CLI 在本容器执行，_repo_root() 从 /app/backend/src 向上找到 /app/frontend/scripts/。
COPY frontend/scripts/ ./frontend/scripts/
COPY --from=docx-bridge-deps /app/frontend/node_modules/ ./frontend/node_modules/

# 非 root（UID 10001，与 app 容器一致）
# 两个容器共用 /workspace 卷（prismclaw-workspaces）与 /app/home 卷，
# UID 必须相同，否则 app 写的文件 agent 读不了、反之亦然。
# /workspace 必须在此创建并 chown：命名卷首次挂载到空目录时继承镜像内
# 该目录的属主；否则卷为 root:root 0755，非 root 进程无法建子目录。
RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid 10001 --home-dir /app/home \
       --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/home /workspace /runtime/skills/_default /runtime/cache/pip \
       /runtime/cache/npm /runtime/cache/uv \
    && chown -R appuser:appuser /runtime /app /workspace
USER appuser

EXPOSE 9001

# 工作区根由 compose 注入（必须与 app 侧 workspaces.default 完全一致）。
# 默认值仅为镜像自测用。
ENV PRISMCLAW_WORKSPACE_ROOT=/app/home/.prismclaw/workspaces
# HOME 与 app 容器一致 → ~/.prismclaw/assets/... 解析到同一路径
ENV HOME=/app/home
# 包位于 /app/backend/src；技能依赖在 runtime 卷
ENV PYTHONPATH=/app/backend/src:/runtime/skills/_default/site-packages
ENV NODE_PATH=/runtime/skills/_default/node_modules
# 共享运行时根（bash.py 会把它 export 给用户命令）
ENV PRISMCLAW_RUNTIME_ROOT=/runtime
ENV PRISMCLAW_SKILL_RUNTIME=/runtime/skills/_default
# 包管理器缓存落 runtime 卷，避免污染 /app/home
ENV PIP_CACHE_DIR=/runtime/cache/pip
ENV NPM_CONFIG_CACHE=/runtime/cache/npm
ENV UV_CACHE_DIR=/runtime/cache/uv

# 镜像内不装 curl，用 python 探活
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:9001/health').status==200 else 1)"

CMD ["tini", "--", "python", "-m", "uvicorn", \
     "prismclaw.engine.runtime.agent.server:app", \
     "--host", "0.0.0.0", "--port", "9001", \
     "--no-access-log"]
