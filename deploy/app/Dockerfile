# PrismClaw — multi-stage production Dockerfile (backend only).
#
# Stage 1:   Domain registry (Node.js) — generator only: manifest + .domains.env
# Stage 1b:  Node runtime (glibc) — docx bridge dependencies
# Stage 2:   Install Python deps into /install prefix
# Stage 3:   Runtime (non-root, minimal)
#
# Build（tag 由 deploy/scripts/lib/image-tag.sh 产生，不要手写版本号）：
#   bash deploy/scripts/build-images.sh --no-base prismclaw
#
# 私有化部署裁剪（只编译启用的域）：在 deploy/.env 设 PRISMCLAW_DOMAINS，再执行同一条命令。
#
# Run (via compose):
#   docker compose -f deploy/compose.multi.yaml up -d
#
# 容器内镜像 backend/ 布局，使 resolve_project_root() 的 backend/ 前缀 markers
# 在 dev 与容器中行为一致。静态页不再进本镜像，由 deploy/web/Dockerfile 交付。

# 统一基础环境：Ubuntu 24.04 LTS + 精确 Python 3.12.7 / Node 20.20.2。
# 先执行 bash deploy/scripts/build-base-images.sh 构建基础镜像。
# 可选 pip 源：默认官方 PyPI；跨洋网络不稳时用 --build-arg PIP_INDEX_URL=... 覆盖。
ARG PIP_INDEX_URL=
ARG APT_MIRROR=

# ── 域裁剪参数 ──────────────────────────────────────────────────────
# 空值 = 全量编译（读取 scripts/compile/domains.yaml）;
# 逗号分隔 = 仅编译指定域，例如 PRISMCLAW_DOMAINS=legal
ARG PRISMCLAW_DOMAINS=""

# ── Stage 1: Domain registry (generator only) ─────────────────────────
FROM prismclaw/base-node:20.20.2-ubuntu24.04 AS domain-registry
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

# ── Stage 1b: Node 运行时（供 app 容器内的 npx 型 MCP 使用）─────────
# 与 domain-registry 共用同一个 Ubuntu base-node 镜像，避免两套基础环境。
FROM prismclaw/base-node:20.20.2-ubuntu24.04 AS node-runtime

# docx 桥的 ESM 依赖在此阶段安装：npm 缓存留在中间层，不进入最终镜像。
ARG NPM_REGISTRY=https://registry.npmmirror.com
COPY backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/package.json \
     backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/package-lock.json /bridge/
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm ci --omit=dev --prefix /bridge

# ── Stage 2: Python dependency build (main + domain modules) ─────────
FROM prismclaw/base-python:3.12.7-ubuntu24.04 AS builder
ARG PRISMCLAW_DOMAINS
ARG PIP_INDEX_URL
WORKDIR /build

# 从 Stage 1 复制域裁剪变量（Stage 1 有 Node.js 已执行生成脚本）
COPY --from=domain-registry /app/scripts/compile/out/.domains.env ./scripts/compile/out/.domains.env

# 安装主包（核心，域包依赖此）。源码稍后复制以利用 Docker 层缓存分离依赖与代码。
# 加 pip 重试：默认只重试 5 次且超时 15s，跨海缆下载大 wheel 时偶发
# "JSONDecodeError: Unterminated string"（元数据被截断）会让整个构建失败。
ENV PIP_RETRIES=10 PIP_TIMEOUT=120
COPY backend/pyproject.toml ./backend/pyproject.toml
RUN if [ -n "${PIP_INDEX_URL}" ]; then \
        export PIP_INDEX_URL="${PIP_INDEX_URL}"; \
        pip config set global.index-url "${PIP_INDEX_URL}"; \
    fi \
    && pip install --no-cache-dir --prefix=/install "./backend[postgres]"

# 复制主包源码（域模块安装依赖此结构：PRISMCLAW_BACKEND_PATHS 形如 backend/src/subpackages/<域>）
COPY backend/src/ ./backend/src/

# 根据 .domains.env 只安装启用的域模块（各域有自己的 pyproject.toml 声明 entry-point + 依赖）
#
# --no-deps 是必须的：域包把 `prismclaw>=0.1.0,<2.0.0` 写成硬依赖，但 prismclaw
# 从未发布到 PyPI（私有包）。上面主包是用 `--prefix=/install` 装的，该前缀不在
# 构建期 sys.path 上，pip 解析域依赖时看不到它 → 转而查 PyPI → 必然
# "No matching distribution found" 失败。主包及其全部依赖已由上一 RUN 装齐，
# 域包自身的第三方依赖（目前没有）请在 domains.yaml 里另行登记。
RUN if [ -n "${PIP_INDEX_URL}" ]; then export PIP_INDEX_URL="${PIP_INDEX_URL}"; fi \
    && set -a && . scripts/compile/out/.domains.env && set +a && \
    IFS=','; for path in $PRISMCLAW_BACKEND_PATHS; do \
      if [ -d "$path" ]; then \
        echo "  ↳ Installing domain: $(basename $path)"; \
        pip install --no-cache-dir --no-deps --prefix=/install "$path"; \
      fi; \
    done

# ── Stage 3: Runtime ──────────────────────────────────────────────────
FROM prismclaw/base-python:3.12.7-ubuntu24.04
# ARG 不跨阶段继承：runtime 阶段重新声明，apt 源覆盖才生效。
ARG APT_MIRROR=
# 运行期也要联网：npx 型 stdio MCP 是 `npx -y <pkg>` 现拉包，npm 默认打
# registry.npmjs.org（实测 29 KiB/s）。这里把镜像源固化进镜像，见下面写 /usr/local/etc/npmrc。
ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /app

# Runtime system deps: tini for signal forwarding, curl for healthcheck
# bubblewrap：bash 工具的进程隔离（sandbox.enforce=true 时必需）
# libicu74：officecli（.NET 单文件）运行时硬依赖，缺失报 HRESULT 0x8007000E
#   （Ubuntu 24.04 的 ICU 包名是 libicu74，Debian 12 是 libicu72）
# libreoffice-writer：提供 soffice，PrismDoc .docx → .pdf 渲染用
# fonts-noto-cjk：中文 PDF 缺字体时会输出方块字
# 合成一层 apt，列表只清理一次。
RUN if [ -n "${APT_MIRROR}" ]; then \
        sed -i -E "s#^URIs: https?://[^/]+#URIs: ${APT_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources; \
    fi \
    && (apt-get update -o Acquire::Retries=5 -o Acquire::http::Pipeline-Depth=0 || (echo 'apt-get update 失败，5s 后重试一次' && sleep 5 && apt-get update -o Acquire::Retries=5)) && apt-get install -y --no-install-recommends \
    tini curl bubblewrap \
    libicu74 \
    libreoffice-writer \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# PrismDoc 导出端点在本容器执行（不是 runtime-agent），故 app 镜像同样需要
# officecli；与 runtime-agent 共用同一份安装脚本，版本/哈希只维护一处。
ARG OFFICECLI_VERSION=v1.0.163
ARG TARGETARCH
ARG OFFICECLI_URL=
COPY deploy/scripts/install-officecli.sh /tmp/install-officecli.sh
RUN OFFICECLI_VERSION="${OFFICECLI_VERSION}" TARGETARCH="${TARGETARCH}" OFFICECLI_URL="${OFFICECLI_URL}" \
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
COPY --from=domain-registry /app/backend/src/subpackages/ ./backend/src/subpackages/
# 核心表结构 SQL 随核心包进入镜像（backend/src/prismclaw/deploy/sql/），
# 由上面的 COPY backend/src/ 带入；扩展 SQL 只由 postgres initdb 执行。
# 静态能力权威源：启动时 sync_prismclaw_home() 读它，同步到 ~/.prismclaw/assets。
# 不打进镜像 → assets 为空、技能/插件/子代理全部不可用（启动会直接抛错）。
COPY backend/.prismclaw/ ./backend/.prismclaw/
# 配置不打包进镜像：真实配置含密钥，由 compose 以只读方式挂载到
# /app/backend/configs。镜像内不放 *.yaml，避免密钥随镜像分发。

# Node/npm/npx — npx 型 stdio MCP 由 app 进程拉起。
# Ubuntu NodeSource 把二进制放 /usr/bin、全局模块放 /usr/lib/node_modules
# （官方 node 镜像是 /usr/local/bin + /usr/local/lib/node_modules），路径需对齐。
COPY --from=node-runtime /usr/bin/node /usr/local/bin/node
COPY --from=node-runtime /usr/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
# 镜像源写进全局 npmrc（$PREFIX/etc/npmrc = /usr/local/etc/npmrc），不是 ~/.npmrc：
# 运行期用户是非 root（UID 10001），HOME 不固定，写用户级要么被覆盖要么 READONLY。
# 全局级对任何用户、任何 cwd、以及 app 进程拉起的 npx 子进程都生效。
RUN mkdir -p /usr/local/etc \
    && printf 'registry=%s/\n' "${NPM_REGISTRY}" > /usr/local/etc/npmrc

# docx 桥依赖：脚本已在 COPY backend/src/ 中，这里补入 node-runtime 阶段装好的 ESM 依赖。
COPY --from=node-runtime /bridge/node_modules \
    ./backend/src/prismclaw/engine/toolkit/office/docx_review_bridge/node_modules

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
# 共享运行时根（与 runtime-agent 共用 runtime 卷）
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
