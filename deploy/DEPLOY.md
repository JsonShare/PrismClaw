# PrismClaw 部署手册

PrismClaw 采用 B/S 架构：宿主机 Nginx（TLS 终结 + 限流 + 反向代理）→ web 容器（PC 静态页 `/`、H5 静态页 `/m/`，自带 `/api` 反代兜底）→ 多个 Python Worker → PostgreSQL + Redis。
应用后端不再托管静态页；宿主机 nginx 把 `/` 与 `/m/` 反代到 web 容器的 `127.0.0.1:8080`，`/api` 仍直连 worker。
沙箱执行采用双轨：进程级 `bwrap`（多 Worker 部署）与容器化 `Runtime-Agent`（单节点全栈部署）。

---

## 架构概览

PrismClaw 提供两种服务器部署形态，沙箱执行路径随形态切换：

```
┌─────────────────────────────────────────────────────────────────────────┐
│  形态 A: 单节点全栈（compose.yaml）                                      │
│    客户端 → Nginx → web:8080 (静态页 / 与 /m/)                           │
│                   → prismclaw:8000 (/api，Nginx 直连)                    │
│      Docker backend 网络                                                 │
│      ├── web (PC 静态页 + H5 静态页，自带 /api 反代兜底)                 │
│      ├── prismclaw (主应用)                                              │
│      ├── postgres (VectorChord Suite PG17)                               │
│      ├── redis (Redis 7)                                                 │
│      ├── runtime-agent-default:9001  ← STANDARD 沙箱档位                  │
│      └── runtime-agent-restricted:9001 ← STRICT 沙箱档位                  │
│    沙箱: 主应用通过 WorkspaceRuntimeClient（HMAC）远程调用 Runtime-Agent │
│          Runtime-Agent 容器级隔离 + 可选 bwrap 二次隔离                   │
└─────────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────────┐
│  形态 B: 多 Worker 生产（compose.multi.yaml）                            │
│    客户端                                                                │
│      │                                                                   │
│      ▼                                                                   │
│    Nginx (:443 TLS)                                                      │
│      ├── /           → web:8080 (PC 静态页，web 镜像提供)                │
│      ├── /m/         → web:8080 (H5 静态页，web 镜像提供)                │
│      ├── /api/ws     → Worker1:8001 / Worker2:8002 / Worker3:8003 (WS)   │
│      ├── /api/v1/    → Workers (OpenAI-compat SSE)                       │
│      └── /api/       → Workers (REST API)                                │
│          │                                                               │
│          ▼                                                               │
│    Docker backend 网络                                                   │
│      ├── web (静态页；/api 段在多 Worker 形态下不被使用)                 │
│      ├── worker1/2/3 (prismclaw:8000，3 active-active)                   │
│      ├── postgres (VectorChord Suite PG17)                               │
│      └── redis (Redis 7)                                                 │
│    沙箱: 各 Worker 进程内直接调用 BwrapPolicy（bubblewrap 内核级隔离）    │
│          bwrap 缺失时 fail-closed 拒绝启动                               │
└─────────────────────────────────────────────────────────────────────────┘
```

| 部署形态 | 适用场景 | 沙箱后端 | 资源占用 |
|---------|---------|---------|---------|
| 单节点全栈 | 中小规模生产 / 单机私有化 | 容器化 Runtime-Agent | 中（多容器） |
| 多 Worker | 大规模生产 / 高可用 | 进程级 bwrap | 高（多 Worker） |

### 目录结构（按容器平铺）

`deploy/` 下每个容器一个目录，容器的全部参数（镜像、端口、资源、挂载）只在自己目录里；
两个入口文件只负责 `include` 汇总 + 声明两种形态的差异。

```
deploy/
├── compose.yaml            # 入口：单节点全栈
├── compose.multi.yaml      # 入口：多 Worker 生产
├── compose.dev.yaml        # 入口：本地开发（只跑 PG + Redis）
├── postgres/
│   ├── compose.yaml        # PG + 按需 backup（profile: backup）
│   └── extensions.sql      # 仅 initdb 执行；表结构在核心包 deploy/sql/001_core.sql
├── redis/
│   └── compose.yaml
├── runtime/
│   ├── Dockerfile          # 同一 Dockerfile → default-v1 / restricted-v1 两镜像
│   └── compose.yaml        # runtime-init + 两个沙箱档位
├── mcp/
│   ├── compose.generated.yaml   # 生成物：每个 MCP 一个独立容器
│   └── deps.single.yaml         # 生成物：app 对各 MCP 的 depends_on
├── app/
│   ├── Dockerfile
│   ├── compose.yaml        # 单实例 prismclaw
│   └── compose.multi.yaml  # worker1/2/3
├── web/                    # web 镜像：PC 静态页 /、H5 静态页 /m/、/api 反代
│   ├── Dockerfile
│   ├── nginx.conf          # http 上下文片段 → /etc/nginx/conf.d/default.conf
│   ├── security-headers.conf
│   └── compose.yaml        # 127.0.0.1:8080:80，被两个入口 include
├── templates/              # 容器视角模板（入库，无密钥）：server.yaml、infra.yaml
├── configs/                # 运行期整目录挂载到 /app/backend/configs
│   ├── mcp.json            # 生成物，入库
│   └── *.yaml              # 运维配置，不入库（init-configs.sh 生成）
├── scripts/
│   ├── init-configs.sh     # 从模板生成 deploy/configs/*.yaml，不覆盖已有文件
│   └── install-officecli.sh
├── nginx/nginx.conf        # 宿主机主配置（整份配置；两种形态共用；不是容器，不进 compose）
```

> **改 compose 的硬约束**：入口文件通过 `include` 引入片段，而 compose **不支持
> 「后引入的片段覆盖先引入的片段」** —— 只有入口文件的顶层 `services` 能覆盖片段。
> 所以「单节点 vs 多 Worker」的差异必须写进 `compose.yaml` / `compose.multi.yaml`
> 的顶层服务里，不要新建 `postgres/compose.multi.yaml` 这类文件（会被静默忽略）。

### MCP 服务：按目录自动扫描

`mcp_servers/` 下每个服务是**独立容器**，容器定义不手写，由
`scripts/gen-mcp-services.py` 扫描生成（compose 的 `include` 不支持 glob，也没有
服务自动发现，只能靠生成器）。

```
mcp_servers/<name>/
├── Dockerfile          # 必需：容器构建入口
├── mcp.service.yaml    # 必需：端口 / 环境变量 / 挂载 / app 侧连接参数
└── src/ ...
```

**新增一个 MCP 只要三步**：建目录 → 写 Dockerfile → 写 `mcp.service.yaml`，然后

```bash
make mcp-scan     # 重生成三份产物
make mcp-check    # 校验产物是否最新（CI / 提交前）
```

生成器产出（都是提交进仓库的，便于 review）：

| 产物 | 作用 |
|------|------|
| `deploy/mcp/compose.generated.yaml` | 每个 MCP 的 compose service（profile: mcp） |
| `deploy/mcp/deps.single.yaml` | `prismclaw.depends_on` 汇总（`service_healthy` + `required: false`） |
| `deploy/configs/mcp.json` | app 侧连接器注册表（streamable-http） |

容器化规范（两个 MCP 都遵守，新服务照抄）：

- `python -m <pkg> --transport http --host 0.0.0.0 --port <port>`
- 暴露 `GET /health`（Docker HEALTHCHECK 用），MCP 端点在 `/mcp`
- 镜像非 root（UID 10002）+ tini 做 PID1
- HTTP 需要跨容器访问，**stdio-only 的上游要包一层代理**：`china-law-mcp` 的
  [bridge.py](../mcp_servers/china-law-mcp/src/china_law_mcp/bridge.py) 就是拿
  mcp SDK 的 lowlevel `Server` 把 vendor 的 stdio server 转成 streamable-http

`china-law-mcp` 的额外前提：8.7GB 语料必须以**宿主机绝对路径 = 容器内绝对路径**只读挂载
（语料里 `china/national/acts` 是指向 `china-law` 的绝对路径软链，换个挂载点就断，
服务会判定无可用语料并退出）。默认取 `$HOME/.prismclaw/database`，可用
`MCP_LAW_DATA_ROOT` 改写；语料更新（`git pull`）在宿主机做。

### 构建期生成物与部署边界

PrismDoc 的屏幕排版与 Word 导出共用一份**编译期契约**：

```text
scripts/compile/document-style.json
  → scripts/compile/document_style.py
  → frontend/src/components/file/docEditor/prismdoc-tokens.generated.css
  → backend/src/prismclaw/engine/document/export/theme.py
  → backend/src/prismclaw/engine/document/numbering.py
```

原始 `document-style.json` **不在运行时读取**，不需要挂载到容器。前端运行时加载生成的 CSS，后端运行时导入生成的 `theme.py` / `numbering.py`。三份生成物必须随源码提交，`deploy/app/Dockerfile` 会在构建镜像时直接复制这些已生成文件。

**当前部署不会自动执行排版生成器**：`make build-cloud`、`scripts/build-frontend.sh`、`frontend/package.json` 的构建命令和 `deploy/app/Dockerfile` 都只消费生成物，不重新生成，也不修改源码。这样可保证镜像内容确定、可 review，避免生产构建悄悄产生未审查的改动。

若要调整排版，必须在开发阶段完成：

```bash
# 1. 修改唯一事实源
vim scripts/compile/document-style.json

# 2. 重新生成三份产物
python3 scripts/compile/document_style.py

# 3. 只读校验生成物与契约一致
python3 scripts/compile/document_style.py --check

# 4. 跑后端契约测试（也会执行 --check）
cd backend && python3 -m pytest tests/engine/document/test_document_style_contract.py -q

# 5. 提交 JSON 与三份生成物，之后才允许部署
```

部署前建议至少执行第 3 步。当前 CI 尚未把 `--check` 设为强制门禁，`make test` 会覆盖后端契约测试，但直接执行 `python3 scripts/compile/document_style.py --check` 是最短的发布前校验。

> 禁止只提交 `document-style.json` 而不提交生成物，也禁止在容器内手改生成物：前者会让部署继续使用旧版式，后者会在下次生成或一致性检查时被覆盖/拦截。

---

## 一、单节点全栈部署（含 Runtime-Agent 容器化沙箱）

`compose.yaml` 提供**整套应用栈**：PostgreSQL + Redis + PrismClaw 主应用 + 2 个 Runtime-Agent 容器（STANDARD / STRICT 双 tier），以及 `profile: mcp` 下的 MCP 容器。

**默认对外入口是宿主机 nginx**（TLS 终结 + 限流；`/`、`/m/` 反代到 web 容器的 `8080`，`/api` 直连 worker），两种部署形态一致。
不装宿主机 nginx 时，入口是 web 容器的 `http://<主机>:8080`（web 自带 `/api` 反代，但没有 TLS 与限流；发布端口默认只绑 `127.0.0.1`）。
应用与数据库端口一律只绑 `127.0.0.1`，不落公网；远程连库走 ssh 隧道。
本地开发不装 nginx，用 `scripts/dev/static-server.mjs` 模拟同一层代理（见 [§1.6](#16-配置-nginx单节点) 末尾）。

适合中小规模生产部署，单机即可承载完整生产功能。

### 1.1 前置条件

- Docker Engine ≥ 25.0 + Docker Compose ≥ 2.26（Runtime-Agent 用 `volume.subpath` 只挂 assets 子目录）
- Nginx（宿主机安装）+ TLS 证书
- 主机内核支持 user namespace（Runtime-Agent 内 bwrap 需要）

### 1.2 配置环境变量

```bash
cp deploy/.env.example deploy/.env
```

编辑 `deploy/.env`，**必须修改**以下变量：

| 变量 | 说明 | 生成方式 |
|------|------|----------|
| `PRISMCLAW_WEB_JWT_SECRET` | JWT 签名密钥 | `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `WEB_SEARCH_MCP_TOKEN` | 主应用与 web-search-mcp 共享 bearer token | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `POSTGRES_PASSWORD` | PostgreSQL 密码 | 强随机密码 |
| `REDIS_PASSWORD` | Redis 密码 | 强随机密码 |
| `HMAC_SECRET` | 主应用 ↔ Runtime-Agent HMAC 签名密钥 | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD` | 首次启动管理员密码 | 强随机密码 |

> **注意**：Redis 是否启用密码由部署形态决定：启用 `requirepass` 时，必须同时配置 `.env` 中的 `REDIS_PASSWORD`，使主应用与 Worker 能连接。

### 1.3 配置应用

容器读到的配置是 `deploy/configs/` **整目录只读挂载**到 `/app/backend/configs`；没有逐文件覆盖。
仓库只提交脱敏模板，真实配置不入库（`deploy/configs/*.yaml` 已被 `.gitignore` 忽略）。首次部署先生成：

```bash
bash deploy/scripts/init-configs.sh
```

脚本从 `deploy/templates/{server,infra}.yaml`（容器视角模板）与 `backend/configs/*.example.yaml`
（本地开发的宿主视角模板）共生成 7 份配置到 `deploy/configs/`，**已存在的文件不覆盖**；
结束时只报告「模板里有、现有文件里没有的键名」（不输出任何值），升级时按提示人工合并。

至少需要修改：

- `deploy/configs/models.yaml`：LLM / Embedding / Vision / ASR 端点与 API Key
- `deploy/configs/server.yaml`：`channels.web.jwt_secret`，以及 SMTP 的 `enabled`、`host`、`port`、`username`、`from_addr`
- `deploy/configs/infra.yaml`：Redis 与 PostgreSQL 连接串（路径为 `/workspace`、`/runtime`，连接地址为 compose 服务名）

SMTP 密码是唯一的密钥通道：写进 `deploy/.env` 的 `PRISMCLAW_SMTP_PASSWORD`，由 compose 透传给应用，
容器配置中保留 `{env:PRISMCLAW_SMTP_PASSWORD}` 占位符。其余 SMTP 字段不要改成环境变量
（未设置时返回空串，会让 `enabled` 这类 bool 字段校验失败）。

`deploy/configs/mcp.json` 是生成物，由 `make mcp-scan` / `scripts/gen-mcp-services.py` 维护（入库），
不要手改；`assets.yaml` 没有模板也不生成，缺失时用默认值。

### 1.4 构建镜像

```bash
# web 镜像（PC 静态页 + H5 静态页 + /api 反代）
docker compose -f deploy/compose.yaml --env-file deploy/.env build web

# 主应用镜像
docker compose -f deploy/compose.yaml --env-file deploy/.env build prismclaw

# Runtime-Agent 镜像（两种 tier）
docker compose -f deploy/compose.yaml --env-file deploy/.env build runtime-agent-default
docker compose -f deploy/compose.yaml --env-file deploy/.env build runtime-agent-restricted
```

或一次性构建全部：

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env build
```

私有化裁剪在 `deploy/.env` 设置 `PRISMCLAW_DOMAINS`（逗号分隔，空值 = 全量），
compose 的 `build.args` 会把同一个值传给 web 与 app 两个镜像，不需要分别传 `--build-arg`。
详见 [§五 私有化部署裁剪](#五私有化部署裁剪)。

### 1.5 启动服务

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

验证：

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env ps
```

应看到 7 个服务（web + prismclaw + postgres + redis + 2 个 runtime-agent + backup profile）。
关键服务（web / prismclaw / postgres / redis / runtime-agent-*）应均为 `healthy`。

主应用通过环境变量自动配置 Runtime-Agent 路由：

```
PRISMCLAW_RUNTIME_AGENT_URLS={"default-v1":"http://runtime-agent-default:9001","restricted-v1":"http://runtime-agent-restricted:9001"}
```

工具调用流程：
```
Tool → WorkspaceRuntimeClient.bash("ls", tier=STANDARD)
     → HMAC-SHA256 签名 + HTTP POST
     → Runtime-Agent /bash
     → RuntimeExecutor（容器级隔离 + 可选 bwrap）
     → CommandResult
```

### 1.6 配置 Nginx（单节点 upstream 切换）

`deploy/nginx/nginx.conf` 的 `/`、`/m/` 已反代到 web 容器的 `127.0.0.1:8080`，
`/api` 仍走 `upstream prismclaw`。该 upstream 默认指向多 Worker 端口 8001/8002/8003，
**单节点部署必须切换**为 8000：

```nginx
upstream prismclaw {
    # ip_hash: same client IP → same worker (pairs with PrismClaw affinity gateway)
    # ip_hash;            # 单节点无需 ip_hash，注释掉
    server 127.0.0.1:8000 max_fails=2 fail_timeout=10s;
    keepalive 32;
}
```

`deploy/nginx/nginx.conf` 是**整份主配置**（含 `worker_processes`、`events{}`、`http{}`），
安装方式见 [§2.6 配置 Nginx](#26-配置-nginx)：替换主配置，或把 `http` 块并入现有主配置，
不能整份放进 `sites-available/`。

> **本地开发不需要装 nginx**：`scripts/dev/start-local.sh` 会用
> `scripts/dev/static-server.mjs` 模拟同一层代理（`/api`、`/api/ws`、`/api/v1` 转发到
> `127.0.0.1:8000`，并托管 `frontend/dist` 与 `frontend-app/dist/h5`）。
> 容器端口只绑 `127.0.0.1`，所以本地与生产的访问链路一致，唯一差别是代理进程谁在跑。

### 1.7 验证部署

```bash
# 健康检查（经 Nginx 走 https，或在宿主上直连 127.0.0.1:8000）
curl -k https://localhost/health
curl http://localhost:8000/api/health

# Runtime-Agent 健康检查
docker compose -f deploy/compose.yaml exec runtime-agent-default \
  curl -s http://localhost:9001/health
docker compose -f deploy/compose.yaml exec runtime-agent-restricted \
  curl -s http://localhost:9001/health

# 集群状态以上面的 compose ps 与 /api/health（Nginx 别名 /health）为准。
```

### 1.8 停止

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env down      # 停止
docker compose -f deploy/compose.yaml --env-file deploy/.env down -v   # 停止 + 清空数据卷
```

---

## 二、多 Worker 生产部署

3 个 active-active Worker + 共享 PostgreSQL + Redis。Nginx 在宿主机运行。
沙箱采用进程级 bwrap（每个 Worker 进程内直接调用 BwrapPolicy）。

### 2.1 前置条件

- Docker Engine ≥ 25.0 + Docker Compose ≥ 2.26（Runtime-Agent 用 `volume.subpath` 只挂 assets 子目录）
- Nginx（宿主机安装）
- TLS 证书（自签名或 Let's Encrypt）
- **bubblewrap 已安装**（Worker 容器需 `security_opt: seccomp=unconfined`，详见 [§4.3](#43-安装-bwrap)）

### 2.2 配置环境变量

```bash
cp deploy/.env.example deploy/.env
```

编辑 `deploy/.env`，**必须修改**以下变量：

| 变量 | 说明 | 生成方式 |
|------|------|----------|
| `PRISMCLAW_WEB_JWT_SECRET` | JWT 签名密钥 | `python -c "import secrets; print(secrets.token_urlsafe(64))"` |
| `WEB_SEARCH_MCP_TOKEN` | 主应用与 web-search-mcp 共享 bearer token | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `POSTGRES_PASSWORD` | PostgreSQL 密码（用户 `prismclaw`） | 强随机密码 |
| `REDIS_PASSWORD` | Redis 密码 | 强随机密码 |
| `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD` | 首次启动管理员密码 | 强随机密码 |

> **注意**：多 Worker compose 中 PostgreSQL 用户名为 `prismclaw`（与单节点的 `postgres` 不同），DSN 已在 compose 中固化。

### 2.3 配置应用

同 [§1.3](#13-配置应用)：先 `bash deploy/scripts/init-configs.sh` 生成 `deploy/configs/*.yaml`，
再编辑 `deploy/configs/models.yaml`（模型端点与 API Key）、`server.yaml`（JWT / SMTP 非密钥字段）、
`infra.yaml`（Redis / PostgreSQL）。SMTP 密码写进 `deploy/.env` 的 `PRISMCLAW_SMTP_PASSWORD`。
两个 Worker 形态挂同一份 `deploy/configs/`。

### 2.4 构建镜像

```bash
# web 镜像（PC + H5 静态页；/api 段在多 Worker 形态下不被使用）
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env build web

# 应用镜像（worker1/2/3 共用）
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env build prismclaw
```

私有化裁剪在 `deploy/.env` 设 `PRISMCLAW_DOMAINS`，compose 会把同一个值传给 web 与 app。
详见 [§五 私有化部署裁剪](#五私有化部署裁剪)。

### 2.5 启动服务

```bash
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env up -d
```

验证：

```bash
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env ps
```

应看到 6 个服务（web + worker1/2/3 + postgres + redis）均为 `healthy`。

### 2.6 配置 Nginx

静态页由 **web 镜像**提供，不再拷贝 `frontend/dist`：宿主机 nginx 的 `/` 与 `/m/`
都反代到 `127.0.0.1:8080`（web 容器），缓存策略与安全响应头也由 web 容器提供。

`deploy/nginx/nginx.conf` 是**整份主配置**（含 `worker_processes`、`events{}`、`http{}`），
不是 `sites-available` 片段——那几指令不能出现在 `http` 上下文内。两种安装方式选其一：

**方式 A：替换主配置**

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
# 证书放到配置引用的位置（见 §2.7），pid 目录要存在：
sudo mkdir -p /etc/nginx/ssl /var/run/nginx
sudo nginx -t && sudo systemctl reload nginx
```

**方式 B：把 `http` 块内容并入现有主配置**

只把 `worker_processes`、`events{}` 与 `http{}` 各自合并进现有主配置的对应层级，
不要把整份文件塞进 `sites-available/`。合并后同样 `nginx -t` 再 reload。
若用容器临时校验这份配置（`nginx -t`），容器里也要先 `mkdir -p /var/run/nginx`——
配置里的 `pid /var/run/nginx/prismclaw.pid` 所在目录默认不存在。

**upstream 选择**（同一份主配置内）：
- 多 Worker：保留默认 `server 127.0.0.1:8001/8002/8003` 三行 + `ip_hash`
- 单节点：注释三行 + `ip_hash`，启用 `server 127.0.0.1:8000;`

**不装宿主机 nginx 时**：入口是 web 容器的 `http://<主机>:8080`（默认只绑 `127.0.0.1:8080:80`，
需要对外由运维改发布端口）。此时 web 自带 `/api` 反代，但没有 TLS 与限流。

### 2.7 配置 TLS 证书

```bash
# 创建证书目录
sudo mkdir -p /etc/nginx/ssl

# 方式 A：Let's Encrypt（推荐）
sudo certbot certonly --standalone -d your-domain.com
sudo ln -s /etc/letsencrypt/live/your-domain.com/fullchain.pem /etc/nginx/ssl/prismclaw.crt
sudo ln -s /etc/letsencrypt/live/your-domain.com/privkey.pem /etc/nginx/ssl/prismclaw.key

# 方式 B：自签名（仅内部测试环境）
sudo openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
  -keyout /etc/nginx/ssl/prismclaw.key \
  -out /etc/nginx/ssl/prismclaw.crt
```

### 2.8 验证部署

```bash
# 健康检查
curl -k https://localhost/health

# Worker 状态：/api/health 的 cluster_size 与 compose ps 为准。

# Session affinity 明细（redis-cli 进容器查，见 §3.6）
```

---

## 三、运维操作

### 3.1 查看日志

```bash
# 单节点全栈
docker compose -f deploy/compose.yaml --env-file deploy/.env logs -f prismclaw
docker compose -f deploy/compose.yaml --env-file deploy/.env logs -f runtime-agent-default

# 多 Worker
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env logs -f
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env logs -f worker1

# Nginx
sudo tail -f /var/log/nginx/prismclaw-access.log
sudo tail -f /var/log/nginx/prismclaw-error.log
```

### 3.2 扩缩容（仅多 Worker）

修改 `deploy/app/compose.multi.yaml`，增减 worker 数量，同步更新 `deploy/nginx/nginx.conf`
的 upstream 块；web 容器只提供静态页，不参与 worker 扩缩容：

```bash
# 扩展到 5 个 Worker（在 deploy/app/compose.multi.yaml 中添加 worker4/5）
# 然后在 deploy/nginx/nginx.conf 的 upstream 块中添加对应端口
sudo nginx -s reload
```

### 3.3 更新应用

```bash
# 重新构建镜像
docker build -t prismclaw:latest -f deploy/app/Dockerfile .

# 多 Worker 滚动重启
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env up -d --no-deps worker1
# 等待 worker1 healthy 后
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env up -d --no-deps worker2
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env up -d --no-deps worker3

# 单节点全栈重启
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --no-deps prismclaw
```

### 3.4 更新前端

前端（PC 与 H5）随 **web 镜像**发布，不再手工拷贝静态文件：

```bash
# 在仓库根目录，确认 deploy/.env 的 PRISMCLAW_DOMAINS 与上次构建一致
docker compose -f deploy/compose.yaml --env-file deploy/.env build web
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --no-deps web
```

宿主机 nginx 反代的是 web 容器端口，无需改动，也不重载 nginx。
源码本地构建 PC 端用 `pnpm install --frozen-lockfile && pnpm run build`（H5 构建须用 glibc 节点并设置
`TARO_PUBLIC_PATH=/m/`），仅用于本地验证，不用于生产发布。

### 3.5 数据库备份

**方式 A：Docker compose 备份 profile（推荐，仅单节点全栈）**

`deploy/postgres/compose.yaml`（由 `compose.yaml` 经 include 引入）已内置 backup profile，基于 `deploy/postgres/pg_backup.sh`：

```bash
# 触发一次性备份容器（写入 pg-backups 卷，可选 S3 上传）
docker compose -f deploy/compose.yaml --env-file deploy/.env \
  --profile backup run --rm backup

# 启用 S3 上传：在 .env 中设置
# BACKUP_S3_BUCKET=s3://my-bucket/prismclaw
# AWS_REGION=us-east-1
```

backup profile 会自动完成：pg_dump 压缩 → 本地保留 7 天（`find -mtime +7 -delete`）→ 可选 `aws s3 cp` 上传。

**方式 B：手动 pg_dump**

```bash
# 单节点（用户 postgres）
docker compose -f deploy/compose.yaml --env-file deploy/.env exec postgres \
  pg_dump -U postgres prismclaw | gzip > prismclaw_$(date +%Y%m%d).sql.gz

# 多 Worker（用户 prismclaw）
docker compose -f deploy/compose.multi.yaml --env-file deploy/.env exec postgres \
  pg_dump -U prismclaw prismclaw | gzip > prismclaw_$(date +%Y%m%d).sql.gz
```

### 3.6 Redis 运维命令（session affinity / worker 注册表）

```bash
# REDISCLI_AUTH 比 -a 安全（不会出现在 ps 里）
RP=$(grep -E '^REDIS_PASSWORD=' deploy/.env | cut -d= -f2-)

# 1) 会话粘滞键
docker compose -f deploy/compose.yaml exec -e REDISCLI_AUTH="$RP" redis \
  redis-cli --scan --pattern 'prismclaw:affinity:*'

# 2) worker 注册表（成员格式 worker:{hostname}:{pid}:{4hex}）
docker compose -f deploy/compose.yaml exec -e REDISCLI_AUTH="$RP" redis \
  redis-cli ZRANGE prismclaw:workers 0 -1 WITHSCORES

# 3) 清理某个已下线 worker 的遗留成员（先看清 2) 的结果再执行）
docker compose -f deploy/compose.yaml exec -e REDISCLI_AUTH="$RP" redis \
  redis-cli ZREM prismclaw:workers 'worker:<hostname>:<pid>:<hex>'
```

`exec` 进容器执行，所以单节点与多 Worker 都适用（不依赖宿主机能否连到 redis）。

> **不要**无差别 `DEL prismclaw:affinity:*` 或 `FLUSHDB`：那会把在途会话的粘滞信息一并清掉，
> 所有 WebSocket 连接都会漂移到别的 Worker。原 `deploy/scripts/redis_clean.py` 正是这种实现，已删除。

---

## 四、沙箱安全

### 4.1 双轨沙箱架构

PrismClaw 沙箱执行支持两条路径，由部署形态决定：

| 部署形态 | 沙箱后端 | 执行路径 |
|---------|---------|---------|
| 单节点全栈 | 容器化 Runtime-Agent | Worker → HMAC HTTP → Runtime-Agent 容器（+ 可选 bwrap） |
| 多 Worker | 进程级 BwrapPolicy | Worker 进程内直接调用 bwrap |

```
形态 A（单节点）:
  Worker 主进程
    → WorkspaceRuntimeClient.bash(cmd, tier)
      → HMAC-SHA256 签名 + HTTP POST
        → Runtime-Agent (独立容器，PRISMCLAW_WORKSPACE_ID 隔离)
          → RuntimeExecutor（容器级隔离 + 可选 BwrapPolicy）

形态 B（多 Worker）:
  Worker 主进程
    → ToolRuntime.bash(cmd, tier)
      → BwrapPolicy.wrap_bash_command() ← 直接生成 bwrap 参数
        → bwrap 子进程（per-user workspace_root 挂载）
```

### 4.2 进程级 BwrapPolicy（多 Worker 部署）

基于 Linux bubblewrap 的进程级沙箱，在 Worker 进程内直接 fork bash/MCP：

```
Worker 进程（多实例，共享存储 /app/workspaces/）
  │
  ├─ 文件工具（Read/Write/Edit/Grep/Glob）
  │   → WorkspaceResolver 路径边界校验 + sandbox_policy.validate_path()
  │
  ├─ HTTP API（/fs/list /fs/glob /fs/grep）
  │   → _validate_path_within_workspace() 路径遍历防护
  │
  ├─ Bash 工具（RunCommand/Bash）
  │   → 三层安全检查：
  │     1. RuleGate 静态规则（路径逃逸、敏感路径、SSRF）
  │     2. check_network_access() 网络策略检查
  │     3. BwrapPolicy.wrap_bash_command() → bwrap 内核级隔离
  │   → bwrap --bind /app/workspaces/web_{user_id} /workspace
  │     → 只看到自己的工作区，无法访问其他用户数据
  │
  └─ MCP 进程
      → sandbox_policy 守卫 + wrap_mcp_stdio bwrap 包装
```

### 4.3 安装 bwrap

```bash
# Debian / Ubuntu
apt-get update && apt-get install -y bubblewrap

# RHEL / CentOS
yum install -y bubblewrap

# 验证安装
bwrap --version
```

**Docker 镜像中安装**：`deploy/app/Dockerfile` 与 `deploy/runtime/Dockerfile`
均已安装 `bubblewrap`，无需额外改动。

**注意**：Docker 容器内运行 bwrap 需要放宽内核限制：

```yaml
services:
  runtime-agent-default:
    security_opt:
      - seccomp=unconfined   # 必需：默认 seccomp 拦截 unshare / pivot_root
      - apparmor=unconfined
    # 仅 Docker Desktop（LinuxKit）需要，普通 Linux 宿主不要加：
    # cap_add: [SYS_ADMIN]
```

> `deploy/runtime/compose.yaml` 的两个 Runtime-Agent 服务已按上述配置声明（**不含
> `SYS_ADMIN`**），两种形态都经 `include` 继承同一份声明，无需在
> `compose.multi.yaml` 里重复配置。启用 `PRISMCLAW_SANDBOX_ENFORCE=true` 时
> 缺这段配置会让 Runtime-Agent 按 fail-closed 策略拒绝启动（启动自检直接报
> 「bwrap 不可用」，而不是静默降级为无隔离）。
>
> **在 macOS 的 Docker Desktop 上跑 compose**：LinuxKit 会拒绝 `pivot_root`，
> 需要临时加回 `cap_add: [SYS_ADMIN]`，否则两个 Runtime-Agent 起不来。

### 4.4 沙箱配置

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `PRISMCLAW_SANDBOX_ENFORCE` | `true` | `true`=强制 bwrap 隔离；`false`=Passthrough（无隔离，不推荐生产使用） |

**生产环境**：`PRISMCLAW_SANDBOX_ENFORCE=true`（默认），bwrap 缺失时服务拒绝启动（fail-closed）。

### 4.5 容器化 Runtime-Agent（单节点全栈部署）

主应用通过 `WorkspaceRuntimeClient`（HMAC-SHA256 签名）远程调用 Runtime-Agent 容器，每个工作区获得独立容器实例：

| Runtime-Agent 容器 | template_id | SandboxTier | 网络策略 | 适用场景 |
|---|---|---|---|---|
| `runtime-agent-default` | `default-v1` | STANDARD | 共享网络 + 代理白名单 | 通用办公 |
| `runtime-agent-restricted` | `restricted-v1` | STRICT | 完全断网（`--unshare-net`），命令仍可执行 | 医疗 PHI / 高敏感 |

**HMAC 配置**：

| 环境变量 | 说明 |
|---|---|
| `PRISMCLAW_RUNTIME_HMAC_SECRET` | 主应用与 Runtime-Agent 共享的 HMAC 签名密钥 |
| `PRISMCLAW_RUNTIME_HMAC_KEY_VERSION` | 密钥版本（默认 `1`，支持 90 天轮换 + 7 天共存窗口） |
| `PRISMCLAW_RUNTIME_AGENT_URLS` | JSON 路由表 `{"template_id":"http://agent:9001"}` |
| `PRISMCLAW_WORKSPACE_ID` | 容器内绑定的工作区 ID（Runtime-Agent 端校验请求 workspace_id 一致） |

**template_id 路由**：主应用根据工作区 `kind` 选择对应 `template_id`，从 `PRISMCLAW_RUNTIME_AGENT_URLS` 查询对应 Runtime-Agent URL，HMAC 签名后 HTTP POST。

**STRICT 档语义（`runtime-agent-restricted`）**：断网，但**命令照常执行**。

- 断网由 bwrap 的 `--unshare-net` 在内核层强制，实测沙箱内 `ip addr` 无任何 `inet` 地址
- `officecli`、python 脚本等纯本地命令在该档位正常工作（officecli 实测断网下生成 5113 字节 docx）
- 只有真正的联网入口（`http_get`）会被 `check_network_access()` 拒绝
- ⚠️ 不要把「禁止联网」理解成「禁止执行命令」——历史实现曾这样误拦 bash，导致该档位除文件读写外几乎不可用

`--unshare-net` 需要 `NET_ADMIN` 能力。compose 现有的 `seccomp=unconfined` + `apparmor=unconfined` 在普通 Linux 宿主上足够；Docker Desktop 上若 STRICT 容器启动失败，补 `cap_add: [SYS_ADMIN, NET_ADMIN]`。

**双层隔离**：Runtime-Agent 容器自身通过 Docker namespace 实现文件系统/进程隔离（`PRISMCLAW_WORKSPACE_ID` 限定请求范围）；容器内 `RuntimeExecutor` 还会调用 `BwrapPolicy.wrap_bash_command()` 进行 bwrap 内核级隔离（`Dockerfile.runtime-agent` 已安装 bubblewrap 与 libicu72，并内置 officecli）。

### 4.6 workspace_root 传递链

多 Worker 共享存储场景下，每个用户的 bash 命令必须只挂载自己的工作区：

```
HTTP 请求（含 user_id / workspace_id）
  → chat_runner 从 session state 获取 workspace_root
    → RunRequest(sandbox_policy=..., workspace_root="/data/workspaces/web_alice/default")
      → runner 初始化 ToolContext(workspace_root=...)
        → BashTool → runtime.bash(command, workspace_root=...)
          → RuntimeExecutor.bash(command, workspace_root=user_workspace)
            → server.py: _validate_path_within_workspace(workspace_root) ← 防止路径穿越
            → BwrapPolicy.wrap_bash_command(cmd, ctx)
              → _build_bwrap_args(workspace_root, tier)
                → --bind workspace_root /workspace  ← per-user 隔离
```

**安全断言**：`_build_bwrap_args` 在生成 bwrap 参数前会校验 workspace_root 不落在敏感路径内（`/root`、`/home`、`/etc/ssh`、`/etc/shadow`、`/var/lib/docker` 等），如果检测到则抛出 `ValueError` 阻止执行。

### 4.7 隔离级别

| SandboxTier | 文件系统 | 网络策略 | 环境变量 | 适用场景 |
|-------------|---------|---------|---------|---------|
| STANDARD | 工作区读写 + 系统只读 | 共享网络 + 代理白名单 | clearenv + 白名单 | 通用办公 |
| TIGHT | 工作区读写 + 系统只读 | 共享网络 + 代理白名单 | clearenv + 白名单 | 法律案件 |
| STRICT | 工作区读写 + 系统只读 | 完全断网（`--unshare-net`） | clearenv + 白名单 | 医疗 PHI |

### 4.8 网络代理（可选）

STANDARD/TIGHT tier 可通过代理实现域名级网络过滤：

```bash
# 在 Worker 环境变量中配置代理
export PRISMCLAW_SANDBOX_PROXY=http://proxy:3128
```

bwrap 沙箱会将 `https_proxy` / `http_proxy` 注入子进程环境，由代理服务器做域名白名单过滤。

### 4.9 安全效果

| 攻击向量 | 防护层 | 防护机制 |
|---------|--------|---------|
| 文件工具读工作区外 | WorkspaceResolver + validate_path | 应用层阻断 |
| HTTP API 路径穿越 | `_validate_path_within_workspace()` | 服务端 `resolve()` + `relative_to()` 校验，403 拒绝 |
| bash 读其他用户工作区 | BwrapPolicy / Runtime-Agent 容器隔离 | 内核级阻断 — 只挂载自己的 `/workspace` |
| bash 写系统文件 | BwrapPolicy | 内核级阻断 — `/usr` `/lib` `/bin` 只读 |
| bash 读系统敏感文件 | BwrapPolicy | 内核级阻断 — `/root` `/home` `/etc/ssh` 不挂载 |
| bash 网络外泄（STRICT） | BwrapPolicy | 内核级阻断 — `--unshare-net` 或 `PRISMCLAW_ALLOW_NET=false` |
| bash 环境变量密钥泄漏 | BwrapPolicy + env_strip | 内核级 `--clearenv` + 白名单注入 |
| bash 进程逃逸 | BwrapPolicy | 内核级 namespace + seccomp |
| workspace_root 落在敏感路径 | `_HARDCODED_DENY_BIND` 断言 | 启动时 ValueError 阻止 |
| enforce=True 但 bwrap 缺失 | `resolve_sandbox_state()` | fail-closed 拒绝启动 |
| Runtime-Agent 请求伪造 | HMAC-SHA256 + workspace_id 匹配 | 容器外请求被拒（401） |

### 4.10 故障排查

| 症状 | 排查 |
|------|------|
| Worker 启动报 `SandboxStartupError: bwrap binary not found` | 检查 `apt install bubblewrap` 是否成功；检查 `bwrap --version` |
| bash 命令返回 `EPERM` 或 `Permission denied` | bwrap 正常行为——命令尝试访问沙箱边界外的资源 |
| MCP 服务器标记 `failed: sandbox-config` | 检查 MCP 进程是否需要特殊路径或环境变量，在 `default_env_allowlist` 中添加 |
| 容器内 bwrap 报 `Failed to create user namespace` | 添加 `security_opt: - seccomp=unconfined` 到 `deploy/runtime/compose.yaml` |
| workspace_root 报 `ValueError: falls inside denied path` | workspace_root 配置了敏感路径（如 /root、/home），需改为专用数据目录 |
| Runtime-Agent 健康检查失败 | `docker exec runtime-agent-default curl localhost:9001/health` 检查容器内服务 |
| 主应用报 `Runtime-Agent 401 Unauthorized` | HMAC_SECRET 主应用与 Runtime-Agent 不一致；检查 `.env` 与 compose 一致性 |
| 主应用报 `template_id not found in agent URLs` | `PRISMCLAW_RUNTIME_AGENT_URLS` JSON 缺少对应 template_id 条目 |

---

## 五、私有化部署裁剪

PrismClaw 支持按业务域裁剪镜像，减小私有化交付体积。业务域注册表位于 `scripts/compile/domains.yaml`（唯一真实来源）。

### 5.1 启用域

编辑 `scripts/compile/domains.yaml`，将目标域的 `enabled` 改为 `true`：

```yaml
domains:
  medical:
    enabled: true   # 启用医疗域
  legal:
    enabled: false  # 按需启用
```

### 5.2 构建期裁剪

在 `deploy/.env` 设置 `PRISMCLAW_DOMAINS`（逗号分隔，空值 = 全量编译），
compose 的 `build.args` 会把同一个值传给 **web 与 app 两个镜像**，不要只手工 `docker build` 其中一个：

```bash
# deploy/.env
PRISMCLAW_DOMAINS=legal

# 之后正常用 compose 构建
docker compose -f deploy/compose.yaml --env-file deploy/.env build web prismclaw
```

- **app 镜像** Stage 1（`domain-registry`）：执行生成器产出 manifest 与 `scripts/compile/out/.domains.env`，
  运行阶段据此只 `pip install` 启用域的子包
- **web 镜像** PC 阶段：执行同一个生成器产出 `_lazy_map.generated.ts`，`pnpm run build` 只打包启用域的 chunk；
  H5 阶段不消费域产物

若手动分别构建两个镜像而参数不一致，后端多出的域会在前端被跳过，只降级不崩溃。

### 5.3 沙箱模板镜像构建

> 动态容器/沙箱模板体系（`deploy/templates/build.py`、`engine/runtime/template.py`、
> `container_backend.py` 等）已被移除：生产部署走 compose 静态声明两个
> runtime-agent（default / restricted），不再由 app 动态创建容器。

---

## 六、安全注意事项

| 项目 | 说明 |
|------|------|
| TLS | 生产环境**必须**启用 HTTPS，HTTP 自动 301 跳转 |
| 密码 | 所有 `replace-me-*` 占位符**必须**替换为强随机值 |
| HMAC_SECRET | 主应用 ↔ Runtime-Agent 共享密钥，**必须**设置为强随机值（默认 `dev-secret` 不可用于生产） |
| 端口 | 多 Worker 部署中 PostgreSQL/Redis 不暴露到宿主机（仅 backend 网络内部通信） |
| Redis | 多 Worker 部署已禁用 `FLUSHDB` / `FLUSHALL`，防止误操作清空数据 |
| Rate Limiting | 认证接口 5 req/s，聊天接口 10 req/s，通用 API 30 req/s |
| 管理员密码 | 首次启动后 `BOOTSTRAP_ADMIN_PASSWORD` 即失效，不再使用 |
| 镜像版本 | 生产环境建议将 `tensorchord/vchord-suite:pg17-latest` 锁定到不可变 digest（`@sha256:<digest>`） |

---

## 七、云端模式说明

当用户通过非 `localhost`（如公网域名）访问时：
- 前端自动检测并触发 `CLOUD_MODE_REQUIRE_VIRTUAL_WORKSPACE`
- UI 隐藏"选择本地目录"按钮，改为"新建虚拟工作区"
- 后端 `_is_local_request` 拦截器作为第二道防线，拒绝非本地的物理目录绑定请求（403）

---

## 八、故障排查

| 症状 | 排查 |
|------|------|
| Worker 启动失败 | `docker logs prismclaw-worker1-1` 查看错误日志；检查 `.env` 中必填变量 |
| 数据库连接失败 | `docker exec prismclaw-postgres-1 pg_isready -U postgres`（单节点）或 `-U prismclaw`（多 Worker）；检查 `POSTGRES_PASSWORD` 一致性 |
| Redis 连接失败 | `docker exec prismclaw-redis-1 redis-cli -a "${REDIS_PASSWORD}" ping`（多 Worker）；单节点若启用密码同样使用 `-a`，未启用则 `redis-cli ping` |
| Nginx 502 | 检查 Worker 是否 healthy；检查 upstream 端口与 Worker 端口映射一致（单节点 8000 / 多 Worker 8001-8003） |
| WebSocket 断连 | 检查 Nginx `proxy_read_timeout`（默认 600s）；检查 `proxy_set_header Upgrade` |
| 前端白屏 | 检查 `web` 容器是否 healthy、`docker compose logs web`；确认宿主机 nginx 的 `/` 与 `/m/` 反代到 `127.0.0.1:8080`（不再是 nginx `root` 指向静态目录） |
| H5 资源 404 | 确认访问的是 `/m/`（裸 `/m` 会 301）；H5 产物在 web 镜像的 `/usr/share/nginx/html/m`，资源路径以 `/m/` 开头 |
| Runtime-Agent 不响应 | `docker compose -f deploy/compose.yaml logs runtime-agent-default`；检查 HMAC_SECRET 一致性 |
| bwrap 报 user namespace 错误 | Worker 容器添加 `security_opt: - seccomp=unconfined`，或切换到单节点全栈方案 |

---

## 九、已有部署升级（从旧目录边界迁移）

迁移原则：**已有部署的现网配置原样搬入，不用模板重新生成。** 旧形态是容器挂载宿主机的整个
`backend/configs/`，那一份就是现网生效值；`server.yaml` 与 `infra.yaml` 例外，必须用容器视角模板。

本机盘点（只比键路径，未读取值）：

| 文件 | 现网文件 vs 模板 | 结论 |
|---|---|---|
| `models.yaml` | 现网有 4 个真实 provider 与 API Key；模板只有占位 provider | 必须搬 |
| `agent.yaml` | 7 个字段值不同（`budget.*` 4 个、`context.compaction.*` 3 个） | 必须搬 |
| `memory.yaml` | 1 个字段值不同（`evolution.extraction_model`） | 必须搬 |
| `capability_policy.yaml`、`security.yaml` | 与模板逐字段相同 | 搬与不搬结果一样 |
| `assets.yaml` | 含 3 个宿主机路径的目录项 | 现网就是这样跑的，原样搬；是否改用默认值另案 |
| `server.yaml`、`infra.yaml` | 必须用容器视角（`/workspace`、服务名、`{env:}`） | 来自 `deploy/templates/`，**不能**用宿主机版 |

步骤：

1. 拉取代码，构建 web 与 app 镜像（见 §1.4 / §2.4）。
2. `cp backend/configs/{agent,capability_policy,memory,models,security,assets}.yaml deploy/configs/`
   （只拷这些；仓库默认连接器注册表不要拷，`server.yaml`、`infra.yaml` 也不要拷——下一步从容器视角模板生成）。
3. `bash deploy/scripts/init-configs.sh`：只补 `server.yaml`、`infra.yaml` 两份容器视角文件，
   其余已存在则跳过；按脚本输出的缺失键名提示人工合并。
4. 在 `deploy/configs/server.yaml` 填 SMTP 的 `enabled`、`host`、`port`、`username`、`from_addr`；
   密码写进 `deploy/.env` 的 `PRISMCLAW_SMTP_PASSWORD`。
5. 更新宿主机 nginx 主配置（`/`、`/m/` 反代到 `127.0.0.1:8080`），`nginx -t` 后重载。
   注意它是整份主配置，不要放进 `sites-available/`。
6. `docker compose -f deploy/compose.yaml --env-file deploy/.env up -d`。数据库无需操作：
   表与扩展已存在，应用启动时幂等重跑（扩展只在空数据卷上由 initdb 创建）。
