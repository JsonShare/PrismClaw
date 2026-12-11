# PrismClaw Runtime-Agent — 工作区执行容器
#
# 构建上下文是**仓库根**（compose 中 `context: ../..`），因此所有 COPY 源
# 都带 `backend/` 前缀。
#
# 构建（tag 自动产生，见 deploy/scripts/lib/image-tag.sh）：
#   bash deploy/scripts/build-images.sh --no-base agent-standard agent-restricted
#
# 该镜像由 deploy/runtime/compose.yaml 静态声明为固定服务
# （agent-standard / -restricted），不再有动态容器创建路径。

# 统一基础环境：Ubuntu 24.04 LTS + 精确 Python 3.12.7 / Node 20.20.2。
# 先执行 bash deploy/scripts/build-base-images.sh 构建基础镜像。

# ── Stage 1: 构建 Python 依赖 ────────────────────────────────────────
FROM prismclaw/base-python:3.12.7-ubuntu24.04 AS builder
ARG PIP_INDEX_URL=

WORKDIR /build
COPY backend/pyproject.toml ./
COPY backend/src/ ./src/
ENV PIP_RETRIES=10 PIP_TIMEOUT=120
RUN if [ -n "${PIP_INDEX_URL}" ]; then \
        export PIP_INDEX_URL="${PIP_INDEX_URL}"; \
        pip config set global.index-url "${PIP_INDEX_URL}"; \
    fi \
    && pip install --no-cache-dir --prefix=/install .

# ── Stage 2: Node 运行时（npx 型 stdio MCP 需要）─────────────────────
FROM prismclaw/base-node:20.20.2-ubuntu24.04 AS node-src

# docx 桥的 ESM 依赖在此阶段安装：npm 缓存留在中间层，不进入最终镜像。
ARG NPM_REGISTRY=https://registry.npmmirror.com
COPY backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/package.json \
     backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/package-lock.json /bridge/
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm ci --omit=dev --prefix /bridge

# ── Stage 3: Runtime ────────────────────────────────────────────────
FROM prismclaw/base-python:3.12.7-ubuntu24.04

ARG TEMPLATE_ID=standard-v1
# officecli 版本与目标架构：TARGETARCH 由 BuildKit 自动注入（amd64/arm64），
# 但它的取值与 officecli 资产名不同，必须显式映射。
ARG OFFICECLI_VERSION=v1.0.163
ARG TARGETARCH
ARG OFFICECLI_URL=
ARG APT_MIRROR=
# 运行期也要联网：npx 型 stdio MCP 是 `npx -y <pkg>` 现拉包，npm 默认打
# registry.npmjs.org（实测 29 KiB/s）。见下面写 /usr/local/etc/npmrc。
ARG NPM_REGISTRY=https://registry.npmmirror.com

LABEL prismclaw.template_id=${TEMPLATE_ID}
LABEL prismclaw.component=runtime-agent

# tini 负责信号转发；bubblewrap 是 bash 工具的进程隔离（agent 默认 enforce）。
# libicu74 是 officecli（.NET 单文件）运行时硬依赖：缺失时报错
# `Failed to create CoreCLR, HRESULT: 0x8007000E`，看似内存不足、实为缺 ICU。
# Ubuntu 24.04 的 ICU 包名是 libicu74（Debian 12 是 libicu72）。
# 合成一层 apt，列表只清理一次。
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) && apt-get install -y --no-install-recommends \
    tini \
    bubblewrap \
    libicu74 \
    && rm -rf /var/lib/apt/lists/*

# app 容器的导出端点与 runtime-agent 的 bash 工具都需要 officecli；
# 两者构建上下文同为仓库根，共用一份脚本，版本/架构哈希只维护一处。
# 脚本内用镜像自带 python 下载，不引入 curl 依赖。
COPY deploy/scripts/install-officecli.sh /tmp/install-officecli.sh
RUN OFFICECLI_VERSION="${OFFICECLI_VERSION}" TARGETARCH="${TARGETARCH}" OFFICECLI_URL="${OFFICECLI_URL}" \
    sh /tmp/install-officecli.sh \
    && rm -f /tmp/install-officecli.sh

# Node / npm / npx（现网 11 个 stdio MCP 全部是 `npx -y <pkg>`）
# Ubuntu NodeSource 路径：/usr/bin/node + /usr/lib/node_modules。
COPY --from=node-src /usr/bin/node /usr/local/bin/node
COPY --from=node-src /usr/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
# 镜像源写进全局 npmrc（$PREFIX/etc/npmrc）：运行期是 agentuser（UID 10002），
# 用户级 ~/.npmrc 会被 HOME 变化带偏，全局级对任何用户/任何 cwd/以及 agent
# 进程拉起的 npx 子进程都生效。
RUN mkdir -p /usr/local/etc \
    && printf 'registry=%s/\n' "${NPM_REGISTRY}" > /usr/local/etc/npmrc

# Python 依赖（含 prismclaw 包）
COPY --from=builder /install /usr/local

# 应用源码 — 镜像仓库 backend/ 布局，使 resolve_project_root() markers 一致
WORKDIR /app
COPY backend/src/ ./backend/src/

# docx 桥依赖：脚本已在 COPY backend/src/ 中，这里补入 node-src 阶段装好的 ESM 依赖。
COPY --from=node-src /bridge/node_modules \
    ./backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/node_modules

# 非 root（UID 10001，与 app 容器一致）
# 两个容器共用 /workspace 卷（workspaces）与 /app/home 卷，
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
