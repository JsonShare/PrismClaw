# PrismClaw web image — static pages (PC) + /api reverse proxy.
#
# Build context: repo root (context: ../.. in deploy/web/compose.yaml).
#
#   docker build -f deploy/web/Dockerfile -t prismclaw/web:latest .
#   docker build --build-arg PRISMCLAW_DOMAINS=legal -f deploy/web/Dockerfile -t prismclaw/web:legal .
#
# Stages:
#   Stage 1: PC frontend build (node:20-alpine) → html root
#   Stage 2: H5 frontend build (node:20-bookworm-slim) → html root /m/
#   Stage 3: nginx runtime — static pages + /api reverse proxy. "Single node
#            without host nginx" entry; with host nginx, only / and /m/ are
#            proxied to this container's :8080 — /api goes to workers directly.
#
# H5 needs glibc: @tarojs/binding@4.3.2 has no musl build, so its stage cannot
# use node:20-alpine like the PC stage.

# ── Stage 1: PC frontend build ────────────────────────────────────────
FROM node:20-alpine AS pc-builder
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
FROM node:20-bookworm-slim AS h5-builder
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
FROM nginx:1.31-alpine
# 钉小版本：`:alpine` 会随上游漂移，而 1.29+ 对 `listen ... http2` 等语义有调整，
# 浮动 tag 可能让线上配置在某次重建后突然不兼容。1.31.10 是实测版本
# （`docker run --rm nginx:1.31-alpine nginx -v`），与 `:alpine` 同一 digest。
# 升级方式：改这一行的次版本号，重跑 compose config + nginx -t 再合并。
# nginx.conf 是 http 上下文内的片段，覆盖官方镜像自动加载的 default.conf。
COPY deploy/web/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/web/security-headers.conf /etc/nginx/security-headers.conf
COPY --from=pc-builder /app/frontend/dist/ /usr/share/nginx/html/
# H5 lands in its own subdirectory so PC's /index.html is never overwritten.
COPY --from=h5-builder /app/frontend-app/dist/h5/ /usr/share/nginx/html/m/
EXPOSE 80
