# PrismClaw web image — static pages (PC) + /api reverse proxy.
#
# Build context: repo root (context: ../.. in deploy/web/compose.yaml).
#
#   docker build -f deploy/web/Dockerfile -t prismclaw/web:1.0.0.0 .
#   docker build --build-arg PRISMCLAW_DOMAINS=legal -f deploy/web/Dockerfile -t prismclaw/web-legal:1.0.0.0 .
#
# Stages (统一 Ubuntu 24.04 LTS 基础环境；先跑 deploy/scripts/build-base-images.sh):
#   Stage 1: PC frontend build (base-node 20.20.2) → html root
#   Stage 2: H5 frontend build (base-node 20.20.2) → html root /m/
#   Stage 3: nginx runtime (base-nginx 1.31.10) — static pages + /api reverse
#            proxy. "Single node without host nginx" entry; with host nginx,
#            only / and /m/ are proxied here — /api goes to workers directly.
#
# 两个前端阶段共用 Node 20.20.2：@tarojs/binding@4.3.2 需要 glibc，
# Ubuntu 24.04 同时满足 PC 与 H5，不再需要 alpine / bookworm 两套节点。

# ── Stage 1: PC frontend build ────────────────────────────────────────
FROM prismclaw/base-node:20.20.2-ubuntu24.04 AS pc-builder
ARG PRISMCLAW_DOMAINS
WORKDIR /app

# 域裁剪产物：npm run build 内部的 gen:domains 会读这些输入，生成器还会校验
# 每个启用域的 backend/src/subpackages/<域>/pyproject.toml。此处不单独跑生成器，
# 避免同一次构建里执行两遍（spec §5.5：每个用途只调用一次）。
COPY scripts/compile/domains.yaml ./scripts/compile/domains.yaml
COPY scripts/compile/domains-registry.mjs ./scripts/compile/domains-registry.mjs
COPY frontend/subpackages/ ./frontend/subpackages/
COPY backend/src/subpackages/ ./backend/src/subpackages/
# 不拷 frontend/.npmrc：它把 registry 指向国内镜像站，构建机不一定可达。
ARG NPM_REGISTRY=https://registry.npmjs.org
# 锁文件是 lockfileVersion '9.0'（pnpm 9+ 格式），与 pnpm 10 兼容；
# pnpm 9 会因 pnpm-workspace.yaml 无 packages 字段而报错，故钉 10。
ARG PNPM_VERSION=10.34.4
WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm config set fetch-retries 5 \
    && npm config set fetch-retry-maxtimeout 120000 \
    && npm install -g "pnpm@${PNPM_VERSION}" \
    && pnpm install --frozen-lockfile
# postinstall（T4.0）在 pnpm install 时生成 public/file-viewer，
# 随后的 COPY public/ 合并进同一目录，不清空已有文件。
COPY frontend/src/ ./src/
COPY frontend/public/ ./public/
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json frontend/tsconfig.app.json frontend/tsconfig.node.json ./
RUN npm run build

# ── Stage 2: H5 frontend build ────────────────────────────────────────
# bookworm-slim (glibc), NOT alpine: @tarojs/binding@4.3.2 ships only
# darwin and linux-x64/arm64-gnu optional binaries, no musl build.
FROM prismclaw/base-node:20.20.2-ubuntu24.04 AS h5-builder
ARG NPM_REGISTRY=https://registry.npmjs.org
WORKDIR /app/frontend-app

# Install deps first from manifests alone so the layer is cached across
# source changes. --ignore-scripts skips @tarojs/cli's postinstall, which
# downloads an internal plugin; H5 does not need it.
COPY frontend-app/package.json frontend-app/package-lock.json ./
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm config set fetch-retries 5 \
    && npm config set fetch-retry-maxtimeout 120000 \
    && npm ci --ignore-scripts --no-audit --no-fund

COPY frontend-app/ ./
RUN TARO_PUBLIC_PATH=/m/ npm run build:h5

# ── Stage 3: nginx runtime ────────────────────────────────────────────
FROM prismclaw/base-nginx:1.31.10-ubuntu24.04
# 基础镜像已钉 nginx 1.31.10（nginx.org mainline apt 源），升级时改
# deploy/base/Dockerfile 的 NGINX_VERSION 并重建基础镜像，再重跑 compose config + nginx -t。
# nginx.conf 是 http 上下文内的片段，覆盖官方镜像自动加载的 default.conf。
COPY deploy/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/web/security-headers.conf /etc/nginx/security-headers.conf
COPY --from=pc-builder /app/frontend/dist/ /usr/share/nginx/html/
# H5 lands in its own subdirectory so PC's /index.html is never overwritten.
COPY --from=h5-builder /app/frontend-app/dist/h5/ /usr/share/nginx/html/m/
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
