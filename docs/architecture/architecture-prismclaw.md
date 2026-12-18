# PrismClaw 系统架构

> 企业级 B/S 架构的 AI Agent 平台：员工用浏览器打开即用，IT 用一套镜像完成私有化交付。垂直业务以领域包接入，通用任务复用核心 Agent 能力。

**[交互式架构图](diagrams/system-architecture.html)**

---

## 1. 一张图看全系统

```
浏览器（React SPA，零客户端安装）
        │  HTTPS / WSS
        ▼
┌──────────────────────────────────────────────────────┐
│ Nginx：TLS 终结 · 限流 · 反向代理（安全头由 web 容器提供）│
│   / 与 /m/ → web:8080；/api/* → Worker（直连）        │
└───────────────┬──────────────────┬───────────────────┘
                │ 静态页           │ ip_hash 会话粘性
                ▼                  │
┌──────────────────────────┐       │
│ web 容器（nginx:alpine） │       │
│ PC / · H5 /m/ · /api 兜底│       │
└──────────────────────────┘       │
                                   ▼
┌──────────────────────────────────────────────────────┐
│ FastAPI Worker × N（无状态，可水平扩展）              │
│  /api/ws   WebSocket 对话流（流式推送、中断、接管）   │
│  /api/*    REST：会话 / 工作区 / 文件 / 技能 / 设置   │
│  /api/v1/* OpenAI 兼容接口（SSE），对接企业既有系统   │
│  /api/health   /metrics                                │
└───────┬──────────────────────┬───────────────────────┘
        │                      │
        ▼                      ▼
 PostgreSQL 17           Redis 7                  沙箱执行
 会话/记忆/审计/轨迹      会话/锁/亲和/队列          bwrap（进程级）
 VectorChord 向量检索                             Runtime-Agent（容器级）
```

单节点部署可省掉宿主机 Nginx：web 容器同时提供静态页（PC `/`、H5 `/m/`）与 `/api` 反代，
配合应用容器即可构成完整入口（没有 TLS 与限流）；后端本身不再托管静态页。

主侧栏入口收敛为：**新任务**（主工作区）、**能力扩展**、**自动化**、**产出物**（输出文件与预览）、按开通配置显示的**领域工作台**以及**设置**。领域菜单与页面由域清单和编译产物决定，不在系统架构文档中维护具体业务清单。左侧会话按工作区分组，右侧可直接预览与编辑文档，不需要切到别的系统。

---

## 2. 一次对话的处理链路

```
浏览器 ──WSS──▶ /api/ws ─▶ ChatRunner ─▶ ChatService ─▶ Agent Loop
                                                      ├─ LLM 流式输出
                                                      ├─ 工具调用 → RuleGate / pre-tool hooks → 沙箱执行
                                                      └─ 技能调度 / 子代理 / MCP 外部工具
        ◀── chat.delta 逐字上屏 ────────────────────────┘
        ◀── chat.done 归档（与流式内容逐字节一致）
```

要点：正文单 pass 实时推送，不做二次缓冲；客户端刷新后可按事件重建会话（Event Sourcing）。
投递链路（`seq` 对账、`/sync` 契约、客户端两层状态机）见
[Web 层](modules/12-web-layer.md)。

---

## 3. 为什么这么设计

| 决策 | 做法 | 企业收益 |
|------|------|---------|
| **B/S 为主、桌面宠物为可选入口** | React SPA + FastAPI 承载完整工作台；Tauri 宠物只做轻量交办与提醒 | 员工零安装即可使用完整能力；需要常驻入口时安装桌面端，不复制第二套业务系统 |
| **模组化单体而非微服务** | 五层单向依赖 + Protocol 注入，进程内组装 | 单机与集群同一份代码；排障在一个进程内完成，不引入服务网格和分布式事务 |
| **水平扩展靠无状态 Worker** | Redis 会话亲和 + 网关转发 + 目标不可达时强制接管 | 加机器即扩容；滚动升级、单点重启对用户透明，会话不丢 |
| **沙箱与业务进程分离** | bwrap 进程级 / Runtime-Agent 容器级；未配置即拒绝启动 | 不可信代码执行被限制在边界内，满足等保与内审取证要求 |
| **单一事实源** | PostgreSQL 承载会话、记忆、审计、轨迹，VectorChord Suite（`vchord` / `pg_tokenizer` / `vchord_bm25` / `vector`）提供向量与全文检索 | 备份、迁移、审计只面对一个库；不额外引入向量库运维 |
| **Redis 只做易失协调** | 只存会话状态、锁、亲和、队列 | Redis 故障只影响并发协调，不丢业务数据 |
| **领域能力按需装配** | 领域包 + `/api/domains/manifests` 下发菜单与页面 | 同一套前端按客户开通的业务域组合交付，不为单个客户维护前端分支 |
| **OpenAI 兼容入口** | `/api/v1/chat/completions`、`/api/v1/models` | 企业已有应用与 SDK 改一个 base_url 即可接入 |

---

## 4. 分层：五层单向依赖

```
app      (L4) 通信层：HTTP/WS 路由、JWT 认证、网关（不再托管静态页）
  ↓
assembly (L3) 编配层：依赖注入、Bundle 启动、专家运行时装配与热更新
  ↓
runtime  (L2) 运行时层：会话编排、能力刷新、engine 门面（facade）
  ↓
engine   (L1) 引擎层：Agent 循环、工具、记忆、沙箱、领域逻辑
  ↓
schema   (L0) 契约层：Protocol + 数据类型 + 配置，零依赖
```

支撑包：`persistence`（PostgreSQL 实现）、`infra`（连接/路径/日志/安全）、`lib`（通用件，如头像 URL）、`token_counting`（token 计数）。
`src/prismclaw/deploy/` 是纯 SQL 资产（非包），不参与依赖图。

硬规则（分类规则）：

| 规则 | 内容 |
|------|------|
| app → engine 禁直连 | `app` 不得直接 import `engine`，须经 `runtime.facade`（app 消费 engine 能力的唯一通道，纯 re-export） |
| 工具/契约归位 | 无状态工具、契约类型按归类迁支撑包或 `schema`（路径工具→`infra`、头像 URL→`lib`、文本/ID/时间→`schema/shared`、契约类型→`schema`），不为它们新增 facade 镜像 |
| TYPE_CHECKING 同约束 | 类型标注的 import 与运行时同受合同约束；不启用工具的 `exclude_type_checking_imports`，防绕闸 |

方向全集：

| 方向 | 约束 |
|------|------|
| 下层 → 上层 | 禁止（`schema`/`engine`/`runtime`/`assembly` 不得 import 更上层） |
| 支撑包 → 业务层 | 禁止（`persistence`/`infra`/`lib`/`token_counting` 不得 import `engine`/`app`/`assembly`/`runtime`） |
| `schema` 零依赖 | 禁上层与 `persistence`/`lib`；允许 `TYPE_CHECKING` 引 `infra` 纯配置类型，运行时只依赖合法支撑包 `infra`/`token_counting` |

顶层包记账：`src/prismclaw/` 顶层包固定为 `{app, assembly, runtime, engine, schema, infra, persistence, lib, token_counting}`。新增顶层包必须先改本节架构图与 `tests/architecture` 清单，禁止先加包后补图。

检查机制：

| 检查 | 一句话职责 |
|------|-----------|
| import-linter 8 合同（c1–c8，`backend/pyproject.toml`，CI backend-lint） | 机器化分层红线：c1 `schema` 零上行依赖、c2 `app`↛`engine`、c3 域↛核心上层（唯一豁免 `prismclaw.app.auth.auth.get_current_user`）、c4 域间独立、c5–c8 上行与支撑包回望全禁 |
| 快照断言（`tests/architecture` + `frozen_ignores.json`） | `ignored_imports` 只减不增，修完必须删 ignore |
| 顶层包清单断言（`tests/architecture`） | 顶层目录必须恰好等于记账集合 |
| TC-only 断言（`tests/architecture`） | `schema`→`infra` 只准出现在 `TYPE_CHECKING` 块内 |
| 前端域边界检查器（`frontend/tests/domain-imports.test.mjs`） | 域源码禁核心私有面（stores/context/裸存储键/跨域互引） |

这样做的原因：换存储实现不动业务逻辑，换传输层不动引擎，测试可用假实现替换；同时防止仓库随时间腐化成"处处互相引用"的泥球。

---

## 5. 部署形态

| 形态 | 适用 | 组成 | 沙箱 |
|------|------|------|------|
| 单节点全栈 | 中小规模、私有化交付 | `compose.yaml`：app + PG + Redis + Runtime-Agent + MCP 容器 | 容器级 |
| 多 Worker | 高并发、高可用 | `compose.multi.yaml`：nginx + web + 3×Worker + PG + Redis | 进程级 bwrap |

`deploy/` 按容器平铺：`postgres/`、`redis/`、`runtime/`、`mcp/`、`app/`、`web/`、`nginx/`
各一个目录，容器的镜像/端口/资源/挂载只写在自己的 `compose.yaml` 片段里；
另有 `templates/`（容器视角模板）、`configs/`（运行期整目录挂载）与 `scripts/`（初始化脚本）。
两个入口文件用 compose 的 `include:` 汇总片段，并只声明形态差异 —— 因为 include
不支持「后引入片段覆盖先引入片段」，差异（单节点 vs 多 Worker）只能写在入口文件顶层。

日常运维只需三条命令：

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d   # 启动 / 升级
curl -fsS http://127.0.0.1:8000/api/health                                  # 健康检查
docker compose exec postgres pg_dump -U postgres prismclaw > backup.sql     # 备份
```

"操作简单"的具体落点：

- 首次启动自动建表、自动创建管理员（bootstrap 环境变量）；扩展只在空数据卷上由 initdb 创建
- 前端静态资源由 web 镜像提供（PC `/`、H5 `/m/`），应用后端不再托管 SPA
- 共享配置以 `backend/configs/` 为唯一来源并直接只读挂载；`deploy/configs/` 只保存容器视角的 `server/infra` 覆盖与 `mcp.json`，`deploy/.env` 保存部署密钥
- 领域通过 `deploy/.env` 的 `PRISMCLAW_DOMAINS` 裁剪，web 与 app 镜像拿到同一个值

完整步骤见 [DEPLOY.md](../../deploy/DEPLOY.md)。

---

## 6. 功能模块索引

| # | 模块 | 一句话职责 | 文档 |
|---|------|-----------|------|
| 1 | 执行引擎 | 系统提示装配、Agent Loop、工具调度、终止与恢复 | [01](modules/01-execution-engine.md) |
| 2 | 技能系统 | 技能发现/激活/调度/遵从度 | [02](modules/02-skill-system.md) |
| 3 | 专家体系 | 专家/团队/技能/连接器、作用域治理、热更新 | [03](modules/03-expert-system.md) |
| 4 | 沙箱安全 | 门控决策、隔离执行、审计、DLP | [04](modules/04-sandbox-security.md) |
| 5 | 记忆系统 | 四层记忆、写入仲裁、检索降级 | [05](modules/05-memory-system.md) |
| 6 | Dreaming | 三阶段记忆整理与治理 | [06](modules/06-dream-engine.md) |
| 7 | 上下文压缩 | 窗口几何、预算编排、历史压缩、保真校验 | [07](modules/07-context-compression.md) |
| 8 | MCP 集成 | 外部工具协议适配与网络 ACL | [08](modules/08-mcp-integration.md) |
| 9 | 子代理 | 定义、同步/并行执行、后台派发、结果回收 | [09](modules/09-subagent.md) |
| 10 | 工具集 | 内置 bash/文件/搜索工具 | [10](modules/10-toolkit.md) |
| 11 | LLM 服务 | 多 Provider 适配、流式、回退 | [11](modules/11-llm-service.md) |
| 12 | Web 层 | HTTP/WS、认证、路由、会话 | [12](modules/12-web-layer.md) |
| 13 | 运行时管理 | 工作区执行、沙箱、Runtime-Agent 路由 | [13](modules/13-runtime-management.md) |
| 14 | 审查系统 | 文档变更审查与内容存储 | [14](modules/14-review-system.md) |
| 15 | 策展器 | 后台扫描与记忆毕业 | [15](modules/15-curator.md) |
| 16 | 调度器 | 定时任务调度与执行 | [16](modules/16-scheduler.md) |

业务域规范 → [功能架构](biz_domain/domain-bundle-design.md)、[分包标准范本](biz_domain/domain-package-template.md)。域自身的功能设计文档随对应后端或前端分包存放（`backend/src/subpackages/<域>/docs/` 或 `frontend/subpackages/<域>/docs/`），不进入架构目录。

子代理后台执行（`dispatch_mode=background`、状态机、取消与终态投递）的设计细节见 [09-subagent.md](modules/09-subagent.md) 的「后台执行」一节。

---

## 7. 贯穿全局的设计约束

| 约束 | 含义 |
|------|------|
| **Fail-closed** | 未注册工具按最严分类；关键基础设施未配置则拒绝启动，不降级放行 |
| **只收紧不放松** | 策略覆盖、意图信号只能升级管控，不能绕过基线策略 |
| **终止权单一** | 循环终止只有一处判定，避免多个模块各自打断导致行为不可解释 |
| **检索 fail-open** | 记忆检索超时/异常时走确定性降级，绝不挂起用户回合 |
| **事件即真相** | 会话状态由事件流投影重建，前端与后端逐字节一致 |
| **单一事实源** | 业务数据只落 PostgreSQL；缓存与队列仅做协调 |
| **写侧受控词表** | 记忆类型、置信度、来源阶段在写入时归一，查询侧不做猜测 |
| **能力与部署形态绑定** | 依赖单进程的增强能力（如子代理后台执行）只在单副本启用；多副本时从工具契约移除并显式拒绝，不静默降级 |

---

## 8. 后端工程质量

后端质量门禁由 `.github/workflows/tests.yml` 执行，配置位于 `backend/pyproject.toml`。
检查直接覆盖当前代码，不使用存量 baseline 或差异豁免。

### 8.1 类型、Lint 与格式

在 `backend/` 下对应的本地命令：

```bash
python -m mypy src/prismclaw
python -m ruff check src tests --select E,F,I,UP,B
python -m ruff format --check src tests
```

根目录 `scripts/` 的三个生成器另跑同一套规则（配置在仓库根 `ruff.toml`，
`backend/` 的 `[tool.ruff]` 按「离文件最近的配置」管不到它们）：

```bash
python -m ruff check scripts --select E,F,I,UP,B
python -m ruff format --check scripts
```

| Job / 步骤 | 范围与规则 |
|---|---|
| `backend-types` | `src/prismclaw` 全量 mypy strict；安装 `[postgres,dev]` 以解析数据库依赖符号 |
| `backend-lint` | `src` 与 `tests` 的 `E,F,I,UP,B` |
| `backend-lint` | `src` 与 `tests` 的格式一致性（`ruff format --check`） |
| `backend-lint` | 根目录 `scripts/` 的同一套 lint 与格式规则 |

mypy 配置为 `python_version = "3.12"`、`strict = true`、`plugins = ["pydantic.mypy"]`。
第三方库缺少类型信息时，在 `[[tool.mypy.overrides]]` 中按模块设置
`ignore_missing_imports`；不维护源码树内的第三方类型桩，也不设置 per-module strict
白名单。`tests/` 不做 strict 类型检查，测试替身不纳入生产类型契约。

Ruff 显式选择 `E`（错误）、`F`（未使用导入、未定义名称等）、`I`（import 排序）、
`UP`（语法现代化）、`B`（常见缺陷）。`pyproject.toml` 的全量 `select` 还包含
`N/ANN/ASYNC/SIM`，不作为本门禁的规则集：

- `N815` 涉及 HTTP/JSON 的 camelCase 外部契约，不能统一改成 snake_case；
- `ANN` 中的 `ANN401` 覆盖插件协议、JSON payload 和运行时边界的有意 `Any`，
  测试夹具还存在大量缺少返回/参数注解的噪声；
- `ASYNC240` 的阻塞文件调用需要单独调整执行模型，不能机械替换；
- `SIM` 与其余命名规则属于可选的风格改进。

格式检查覆盖生产代码、测试代码和根目录 `scripts/`；需要统一排版时执行
`python -m ruff format src tests`（`scripts/` 用仓库根 `ruff.toml` 再跑一次
`python -m ruff format scripts`）。`.prismclaw` 与
`src/subpackages/*/_manifest_generated.py`、`src/prismclaw_*/_manifest_generated.py`
不参与 Ruff 检查和格式化：前者是技能扩展资产，后两者是 Node 生成且被
`.gitignore` 排除的域 manifest。排除的实质是让本地闸门与 CI 一致——CI 的
`backend-lint` 跑在干净 checkout 上，这两个 manifest 根本不存在（唯一生成点是
前端 job 的 `gen:domains`），本地多出它们才会红；而强制的 `E501` 恰好是行宽规则，
让 Node 复刻 Ruff 的宽字符折行只会引入第二个事实源。其他生成物的模板必须直接
产出符合 formatter 的形状，文档样式生成物仍由各自的 `--check` 校验。

mypy 与 Ruff 在 `dev` extra 中精确固定为 `mypy==2.1.0`、`ruff==0.15.14`。
两个工具的 minor 版本都可能改变推断、规则或格式化结果；lint 与 format 必须使用同一
Ruff 版本，升级工具作为独立变更处理。

类型修复应补齐真实契约，例如 Protocol 成员、可空值收窄和请求依赖类型，不能把运行期
容错改成未经验证的属性假设，也不能用 `cast` 掩盖调用链的形状不一致。确需局部豁免时，
使用带理由的窄范围 `# type: ignore[code]`。

### 8.2 上下文预算守门

`backend-context-budget` job 运行预算、配置、压缩、溢出形态和静态壳相关测试，
并拦截对已删除预算配置路径的引用：

```bash
! grep -rnE 'context\.budget\.|budget\.(window_tokens|system_zone_tokens|dynamic_zone_tokens|output_reserve_tokens|subcaps)' \
    src/prismclaw --include='*.py'
```

窗口与压缩配置见 [07 — 上下文压缩](modules/07-context-compression.md) 的
「配置边界与窗口事实源」和「预算几何」。

### 8.3 全量回归

`backend-tests-full` 跑整个 `tests/`（`python -m pytest tests -q -m "not render"`），
装 `[postgres,dev]`，`npm ci` 一次 docx 评审桥（评审交付的用例会真的调 Node 脚本），
并起一个 `redis:7` service 把 `PRISMCLAW_TEST_REDIS_URL` 指过去——不起它，
`integration` 那 4 条会自行 skip，覆盖率只是账面数字。

存在这个 job 的原因：其余 job 都是分域子集，合起来只覆盖收集量的一部分
（1179 / 2995）。新增测试文件如果忘了登记进某个分域清单，就等于没人跑过它。
分域 job 保留是为了先红、快定位，不是覆盖率来源。

唯一不在这个 job 里跑的是 `-m render`：它需要 LibreOffice，由
`backend-prismdoc-render` 单独执行。

`.prismclaw` 下的技能资产测试也在同一个 job 里跑（`Run skill asset tests`）。
它们不在 `testpaths`（= `tests`）里，主套件静默收不到；当前 6 个 `test_*.py`、
76 条用例（另 48 条 subtest），是 `tests/` 那 2995 条之外的独立一笔。步骤只传
`find .prismclaw -type d -name tests` 得到的目录，不传整个 `.prismclaw`：后者会把
`skills/pdf/scripts/check_bounding_boxes_test.py` 一起收进来（它匹配 `*_test.py`，
但其实是技能包里的手工校验脚本），一收集就报错。

同一 job 还跑技能包自带的包级校验（`Validate expert packages`）：扫
`scripts/validate_package.py` 与 `scripts/check_package.py` 两类文件名
（`family-team` 用的是后者，只按前者找会正好漏掉它），
四个包各一个，都只读 package 目录、发现错误即 `exit 1`，所以任一脚本失败这一步就红。
`tests/engine/experts/test_package_baseline.py` 只对 `family-team`
那个起了子进程，其余三个此前无人调用。`validate_handoff.py` / `validate_report.py` /
`validate_source_ledger.py` 要喂具体产物路径，不属于包级门禁；其中 handoff 那两个
已被各包自己的 `tests/test_package_contract.py` 直接 import 覆盖。
