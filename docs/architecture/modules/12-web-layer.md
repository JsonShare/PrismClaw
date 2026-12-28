# 12 — Web 层 (Web Layer)

## 职责概述

Web 层是 PrismClaw 面向用户的 HTTP/WebSocket 交付层，负责：

- 应用生命周期管理（启动/关闭编排、健康检查、基础设施初始化）
- JWT 认证与用户管理
- WebSocket 双向通信（聊天、中止、工具审批、心跳）
- HTTP REST API（会话管理、文件操作、工作区管理、技能/专家、设置、Office 预览）
- OpenAI 兼容 API（`/api/v1/chat/completions`、`/api/v1/models`）
- 多 Worker 网关路由（会话亲和性、消息转发）
- 安全中间件（CSP、HSTS、速率限制、分布式追踪）
- 聊天命令适配（斜杠命令拦截与专家命令路由）

## 架构总览

**[查看交互式架构图](../diagrams/12-web-layer.html)**

```
┌──────────────────────────────────────────────────────────────────┐
│                     Web 请求处理链架构                            │
│                                                                  │
│  ┌───────────────────────────────────────────────────────────┐   │
│  │                   WebSocket 通信层                         │   │
│  │  ┌────────────────────┐  ┌──────────────────────────┐    │   │
│  │  │   WebSocket 端点   │  │   Protocol (消息类型)     │    │   │
│  │  │  (/api/ws)         │  │  ClientMsg / ServerEvent  │    │   │
│  │  └────────┬───────────┘  └──────────────────────────┘    │   │
│  │           │ identify → JWT → dispatch                     │   │
│  └───────────┼───────────────────────────────────────────────┘   │
│              │                                                    │
│              ▼                                                    │
│  ┌───────────────────────────────────────────────────────────┐   │
│  │                    Chat 聊天处理层                         │   │
│  │  ┌────────────┐ ┌───────────┐ ┌───────────────────────┐  │   │
│  │  │ ChatRunner │ │ChatAuth   │ │ SessionQueue          │  │   │
│  │  │ (主循环)   │ │(入队/中止)│ │ (per-conv 队列+审批)  │  │   │
│  │  └─────┬──────┘ └───────────┘ └───────────────────────┘  │   │
│  │        │ event stream (delta+done)                            │   │
│  └────────┼──────────────────────────────────────────────────┘   │
│           │                                                       │
│           ▼                                                       │
│  ┌───────────────────────────────────────────────────────────┐   │
│  │                    Auth 认证层                             │   │
│  │  ┌────────────┐ ┌──────────────┐                          │   │
│  │  │ JWT 签发   │ │ ProfileStore │                          │   │
│  │  │ / 验证     │ │ (用户配置)   │                          │   │
│  │  └────────────┘ └──────────────┘                          │   │
│  └───────────────────────────────────────────────────────────┘   │
│                                                                   │
│  ┌───────────────────────────────────────────────────────────┐   │
│  │                  Gateway 网关路由层                        │   │
│  │  ┌─────────────┐ ┌────────────┐ ┌──────────────────┐     │   │
│  │  │GatewayRouter│ │  Affinity  │ │  Forwarder       │     │   │
│  │  │(路由决策)   │ │(会话亲和性)│ │(Pub/Sub跨Worker) │     │   │
│  │  └──────┬──────┘ └────────────┘ └──────────────────┘     │   │
│  └─────────┼─────────────────────────────────────────────────┘   │
│            │ local / forwarded                                     │
│            ▼                                                       │
│  ┌───────────────────────────────────────────────────────────┐   │
│  │                  Routes HTTP 路由层                        │   │
│  │  ┌──────┐ ┌────────┐ ┌────────┐ ┌──────┐ ┌──────────┐   │   │
│  │  │Files │ │Workspace│ │OpenAI  │ │Skills│ │Settings  │   │   │
│  │  │ CRUD │ │ CRUD   │ │Compat  │ │ 管理 │ │ 管理     │   │   │
│  │  └──────┘ └────────┘ └────────┘ └──────┘ └──────────┘   │   │
│  └───────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────┘
```

## 核心组件

### 应用生命周期（_lifespan.py）

```python
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # 启动编排:
    # 1. load_settings() → resolve_project_root()
    # 2. create_shared_engine(settings.storage) → PostgreSQL 引擎
    # 3. resolve_sandbox_state() → 沙箱策略
    # 4. build_app_infrastructure_bundle() → Redis/锁/SessionStore/TaskManager/WorkerRegistry 等
    # 5. _startup_health_gate() → Redis + PostgreSQL 可达性验证（15 次重试）
    # 6. build_app_runtime_bundle() → RunnerDeps / DreamDispatchConsumer
    # 7. build_app_lifecycle_bundle() → 生命周期管理
    # 8. _init_user_store() → 用户存储（PostgreSQL 优先，降级到配置列表）
    # 9. PgTrajectoryPersistence 初始化
    # 10. Scheduler 系统初始化（RedisSchedulerDispatchQueue + SchedulerEngine + ScheduledRunExecutor）
    #
    # 关闭编排:
    # 1. MCP manager shutdown
    # 2. SchedulerEngine.stop()
    # 3. shutdown_app_runtime()
    # 4. db_engine.dispose()
```

```python
async def _startup_health_gate():
    # 验证 Redis + PostgreSQL 可达性
    # max_attempts=15, interval_seconds=2.0
    # 处理 Docker Compose 启动顺序竞争

async def _init_user_store():
    # PostgreSQL 优先 → 降级到配置列表
    # init_schema() → seed_from_config()
    # 支持 lockout_threshold / lockout_window_seconds / password_scheme

async def _worker_heartbeat_loop()      # Worker 心跳循环
async def _dream_dispatch_health_loop()  # Dream 调度健康监控
```

### 认证（auth/）

```python
# auth/auth.py
def create_jwt(user_id, secret, expires_in=86400) → str
    # HS256 JWT: header.payload.signature
    # payload: {sub: user_id, iat, exp}

def verify_jwt(token, secret) → str | None
    # HMAC 验证 + 过期检查 → 返回 user_id

def get_current_user(request: Request) → str
    # FastAPI 依赖：Bearer token / _token 查询参数 → user_id

def get_domain_user(request: Request, user_id=Depends(get_current_user)) → str
    # 业务域路由的挂载级依赖：验签后写 request.state.user_id

def mount_domain_routers(app: FastAPI, routers: list[tuple[APIRouter, str]]) → None
    # _lifespan 挂载域路由的唯一生产入口，统一注入 get_domain_user
```

### WebSocket 协议（protocol/）

```python
# 客户端消息
@dataclass IdentifyMessage:     type="identify", token, protocol_version
@dataclass ChatSendMessage:     type="chat.send", conversation_id, workspace_id, content, confirmation_decision, attachments, trajectory
@dataclass ChatAbortMessage:    type="chat.abort", conversation_id
@dataclass PongMessage:         type="pong"
@dataclass ToolApproveMessage:  type="tool.approve", approval_id, tool_call_id, approved, reason

# 服务端事件常量
SERVER_HELLO = "hello"
SERVER_READY = "ready"
SERVER_CHAT_DELTA = "chat.delta"
SERVER_CHAT_DONE = "chat.done"
SERVER_CHAT_QUEUED = "chat.queued"
SERVER_REFERENCE = "event:reference"
SERVER_QUESTIONS = "event:questions"
SERVER_OUTBOX = "event:outbox"
SERVER_FILE_CHANGES = "event:file_changes"
SERVER_TASK_RUNTIME = "task.runtime"
SERVER_TASK_TIMELINE = "task.timeline"
SERVER_PING = "ping"
SERVER_ERROR = "error"

def parse_client_message(data) → ClientMessage | None
```

### WebSocket 端点（websocket.py）

```python
@ws_router.websocket("/api/ws")
async def websocket_endpoint(websocket):
    # 1. accept() → 发送 SERVER_HELLO
    # 2. 等待 IdentifyMessage（30s 超时 → close 4001）
    # 3. JWT 验证 → close 4003（无效 token）
    # 4. 协议版本检查 → close 4005
    # 5. 连接数检查 → close 4004（max_connections_per_user）
    # 6. ConnectionRegistry 注册 → 发送 SERVER_READY
    # 7. Affinity force_claim → 工作网关路由
    # 8. 心跳循环 → _heartbeat_loop()
    # 9. 消息分发循环 → _dispatch_loop()

async def _dispatch_loop(state, settings, task_manager):
    # chat.send → _on_chat_send (含命令拦截)
    # chat.abort → _on_chat_abort
    # tool.approve → _on_tool_approve
    # pong → 更新 last_pong

async def broadcast_to_user(app, user_id, event_type, data):
    # 向用户所有活跃 WebSocket 连接广播事件（调度器通知用）
```

### 连接管理（connection.py）

```python
@dataclass
class ConnectionState:
    ws: Any
    ws_session_id: str
    user_id: str | None
    seq: int                      # 消息序列号
    last_pong: float              # 最后 pong 时间
    authenticated: bool
    ws_dead: bool                 # 死 socket 标记（置 True 后永不回退）
    msg_handlers: dict[str, MsgHandler]   # 消息处理器注册表
    get_session_queue: Callable    # session queue 解析器

class ConnectionRegistry:
    # user_id → set[WebSocket] 映射
    def connect / disconnect / count / get_connections / clear

async def send_event(state, event_type, conversation_id, data) → (seq, sent):
    # 源 socket 死亡（ws_dead=True）→ 帧直接改投该用户的活跃 peer 连接
    # （_fanout_to_peer_connections），快速重连零投递间隙；用户完全
    # 不可达（无 peer、网关路由也无接收方）才返回 sent=False。无冷却机制。
```

### 聊天运行器（chat_runner.py）

```python
async def _run_chat(state: ConnectionState, msg: ChatSendMessage):
    # 1. session_id 解析: "web:{user_id}:{conversation_id}"
    # 2. workspace_id 校验（会话绑定一致性）
    # 3. resolve_profile() → 用户配置
    # 4. 构建 RunRequest
    # 5. chat_service.start_conversation() → 异步事件流
    # 6. 事件处理:
    #    - IterationBoundary: 切段（上一轮结束）+ 全量 timeline snapshot
    #    - TextChunk: 即时推送 chat.delta（带 segmentId，零缓冲）
    #    - ReasoningChunk: 时间线推理增量推送
    #    - ToolCallStart: 工具执行开始 + 时间线 step/orphan 卡片
    #    - ToolCallEnd: 工具执行结束 + 时间线更新
    #    - ToolApprovalRequest: 审批请求
    #    - HeartbeatEvent: 阶段心跳
    #    - Done: 仅作为终态信号，chat.done 携带 message_id/usage/aborted
    #    - ErrorEvent: 错误处理
    # 7. 输出文件收集 + 交付物确定
    # 8. 文件变更通知
    # 9. 追问生成 + 引用推送
```

关键机制：
- **正文 = 终态轮 + 会话投影**：所有 `TextChunk` 即时推送 `chat.delta`（带 `segmentId`，零缓冲）。正文只呈现「运行结束时仍在进行的那一轮」的文本；轮次一旦结束（下一轮 `llm_start`）或出现工具调用，其文本即属过程过语，只进执行时间线。`chat.done` 不再携带正文，定稿正文、失败元数据与执行状态统一以 `/messages`、`/sync` 的展示投影为准。
- **chat.done 指数退避**：覆盖 WS 短暂断开（退避序列 0.5, 1, 2, 4, 6, 8, 10, 15s，共 8 次）
- **交付物确定策略**：优先 LLM 通过 `present_files` 主动声明的文件，并与本轮 `ArtifactScanner` 扫到的 `outbox/` 增量取交集（交集为空时退回声明列表）；未声明时以本轮 `outbox/` 增量兜底。最终一律按磁盘 `is_file()` 过滤，不存在的文件不进入 `event:outbox`。

### Session 队列（chat_protocol.py）

```python
class SessionQueue:
    # per-conversation 消息队列与消费者
    _queues: dict[str, asyncio.Queue]
    _consumers: dict[str, str]          # conversation_id → task_id
    _busy: dict[str, bool]
    _abort_events: dict[str, asyncio.Event]
    _run_controls: dict[str, RunControl]
    _approval_runtime: _ApprovalRuntime
    _web_runtime: dict[str, ConversationWebRuntimeProjection]

    async def enqueue(conversation_id, msg, handler) → int  # 返回队列位置
    def get_run_control(conversation_id) → RunControl
    def record_subagent_progress(conversation_id, batch)
    def finish_web_runtime(conversation_id)

class _ApprovalRuntime:
    # 审批/澄清等待机制
    def create_pending()           # 创建待审批记录
    def wait_for_decision()        # 等待用户决策（超时→auto:timeout）
    def submit_user_decision()     # 提交用户决策
    def mark_consumed / mark_stale
    def mark_stale_for_conversation  # abort 时批量标记

class ConversationWebRuntimeProjection:
    loading_active: bool
    subagent_items: dict
    approval_pending_tool_call_ids: set
    timeline_snapshot: dict | None
    tool_calls: list[dict]
```

### 命令适配器（command_adapter.py）

```python
async def try_handle_slash_command(state, msg) → ChatSendMessage | None:
    # 1. _SLASH_COMMAND_RE 匹配 /command_name args
    # 2. ExtensionManager.get_expert_command_runtime(command_name)
    # 3. runtime.build_invocation_prompt(args)
    # 4. 返回修改后的 ChatSendMessage（content → invocation_prompt）
    # 5. 注入 _command_identity（skill_name + expert_name）
    # 未匹配 → 返回 None（走正常聊天流程）
```

### 网关路由（gateway/）

```python
# router.py
class GatewayRouter:
    async def route(session_key, event_payload) → RouteResult  # "local" | "forwarded"
    # 路由逻辑:
    # 1. affinity.resolve(session_key) → owner
    # 2. is_mine(owner) → renew → "local"
    # 3. owner is None → claim → "local" / resolve → "forwarded"
    # 4. forwarder.forward(owner, payload)
    # 5. forward 失败 → force_claim → "local"

# affinity.py
class AffinityRegistry:
    # Redis-backed 会话→Worker 亲和性
    async def resolve(session_key) → str | None
    async def claim(session_key) → bool      # NX + TTL
    async def renew(session_key)              # 刷新 TTL
    async def release(session_key)            # Lua 原子释放
    async def force_claim(session_key)        # 强制抢占

# forwarder.py
class ForwardPublisher:
    # Redis Pub/Sub 发布
    async def forward(target_worker_id, event_payload) → bool  # subscribers > 0

class ForwardConsumer:
    # Redis Pub/Sub 订阅
    async def start()  # 带指数退避重连

# worker_registry.py
class WorkerRegistry:
    # Redis Sorted Set 心跳注册
    async def register()            # ZADD + ZREMRANGEBYSCORE 清理
    async def heartbeat()           # 等同 register
    async def deregister()          # ZREM
    async def active_workers()      # healthy/stale/dead 分类
```

### WebDeps 依赖聚合（deps.py）

```python
@dataclass
class WebDeps:
    # 核心依赖
    session_store: SessionStore
    session_router: SessionRouter
    workspace_base: Path
    runner_deps: AgentDeps
    session_queue: SessionQueue
    connection_registry: ConnectionRegistry
    settings_full: Settings
    # 可选依赖
    redis_client: Any
    memory_store: Any
    task_manager: Any
    sandbox_policy: Any
    scheduler_context: dict | None
    web_settings: Any              # WebSettings
    gateway_router: Any
    mcp_manager: Any
    user_repository: Any
    notification_store: NotificationStoreProtocol | None  # 消息中心公告与已读状态
    # 函数引用（消除 delivery 层直接 import engine 内部）
    apply_settings_fn: Any
    cleanup_working_dir_fn: Any
    upload_fns: Any                # LocalSink / upload_files
    chat_service: Any              # ChatService Protocol
    # ... 更多函数引用

def get_web_deps(request: Request) → WebDeps
def user_root(workspace_base, user_id) → Path  # workspace_base / f"web_{user_id}"
```

### HTTP 路由（routers/）

```python
# files.py — files_router (prefix="/files")
GET  /files/list           # 目录列表（分页、过滤）
GET  /files/text           # 文件文本内容（200KB 上限）
GET  /files/raw            # 原始文件下载（25MB 上限，CSP）
GET  /files/office_preview # Office 转 PDF 预览（LibreOffice headless）
POST /files/upload         # 批量上传（LocalSink + upload_files 管道）
POST /files/upload_project # 工作区 project 区上传（session_id 恒 null 不建会话；path 为工作区根相对、不带 project/ 前缀；暂无核心消费方，由业务域接入）
POST /files/mkdir          # 创建目录
POST /files/write_text     # 写入文本
POST /files/delete         # 删除路径
POST /files/move           # 移动/重命名
GET  /files/search         # 文件名搜索（rglob）
GET  /files/export         # ZIP 导出 outbox/ 目录

# workspace.py — workspace_router
GET    /workspaces           # 列出用户工作区
POST   /workspaces           # 创建工作区（同 id 已存在 → 409，不做覆盖重置；default/保留 id → 400）
PATCH  /workspaces/{id}      # 重命名工作区（只改展示名，不动目录/文件/会话；default/保留 id → 400；不存在 → 404；路径存在但非目录 → 409）
DELETE /workspaces/{id}      # 删除工作区（级联清理会话，响应 {ok, deleted_sessions, failed_sessions}；在途 run → 409；default/保留 id → 400；ok:false = rmtree（含复活复查）全部失败，目录与 meta 均保留、可重试，HTTP 仍 200）
GET    /workspaces/outbox   # 聚合交付物文件

# workspace.py — 工作台元数据信封（workbench-data.json，契约见 biz_domain/domain-package-template.md §4.7）
GET    /workspaces/{id}/workbench-meta   # 单条四态 ok/missing/corrupt/future（future 原始内容走 raw、readOnly=true；不抛不崩）
PUT    /workspaces/{id}/workbench-meta   # 通用受控全量替换；校验矩阵 13 步；挂载了 /api/<domain>/* 的后端域（零配置约定，当前 legal）→ 409 ENVELOPE_DOMAIN_MANAGED；错误体 {"detail":{"code","message"}}
GET    /workbench-meta?domain=&status=&limit=&offset=&includeData=  # 跨工作区扫描（scan_envelopes），分页/摘要投影/损坏不隐藏/future 只读

# notifications.py — notifications_router（由 web_router 挂载到 /api）
GET    /notifications?limit=20&offset=0  # 公告分页；返回全量 unread 与 has_more
POST   /notifications/read-all           # 当前用户全部公告标记已读

# experts.py — experts_router
GET    /experts                                   # 专家包目录（含 members / quickPrompts）
GET    /experts/{expert_id}                       # 专家包详情
GET    /experts/{expert_id}/avatar                # 专家头像（manifest.avatar 指向的包内文件）
GET    /experts/{expert_id}/members/{member_id}/avatar  # 专家团成员头像
POST   /sessions/{session_id}/expert              # 选择会话专家
DELETE /sessions/{session_id}/expert              # 取消会话专家

# openai_compat.py — openai_router (prefix="/api/v1")
POST /api/v1/chat/completions   # OpenAI 兼容聊天（stream/non-stream）
GET  /api/v1/models             # 模型列表
```

### workspace_id 清洗（`prismclaw/infra/workspace_ids.py`）

`clean_workspace_id` 是 workspace id 的**唯一裁决点**（P1 由 `app/web/workspace_ids.py`
下沉到 `infra`，HTTP 面、chat 面、`infra/workspace_paths.py`、工作台信封端点共用单源）：
正则白名单（字母/数字/`_`/`-`/中文，≤64）+ 保留名守卫。保留名（`sessions`/
`biz_domain`/`.work`/点前缀段）及其**大小写变体**一律拒绝——比较一律 `casefold()`
（APFS/Windows 大小写不敏感文件系统上 `Sessions`≡`sessions`，精确大小写比较会让
变体绕过守卫直达系统目录）；`default` 仅精确小写放行，`Default`/`DEFAULT` 等
变体**拒绝而非归一映射**（映射会掩盖调用方传错）。

违规抛 `InvalidWorkspaceIdError`，按面翻译：HTTP 面（`_routes_helpers.
_clean_workspace_id` 薄包装，以及工作台信封端点 `_resolve_workbench_ws_dir` 直调）→ 400
`WORKSPACE_ID_INVALID`；chat 面（WS 消息不过 HTTP 收口点，`_chat_helpers.
_sanitize_workspace_id` 直调）→ 回用户可见错误，不吞异常、不回落其他 id。

两面口径差异（刻意设计，非疏漏）：files 面对 `workspace_id=default` 必须继续
工作（default 是合法工作区），收口点放行精确小写 `default`；workspace CRUD 面
（create/PATCH/DELETE）与工作台信封端点在此之上按 `RESERVED_WORKSPACE_ROOT_NAMES`
**整集**拒绝（连精确 `default` 也不许创建/改名/删除/写信封）。目录遍历统一走
`workspace_paths.iter_workspace_dirs(user_root)`，与上述口径一致。

### 中间件（_middleware.py）

```python
def _install_metrics(app):           # Prometheus FastAPI Instrumentator
    # PRISMCLAW_ENABLE_METRICS (default=True)
    # /metrics 端点

def _install_security_headers(app):  # 安全头注入
    # CSP: default-src 'self'; script-src 'self'; ...
    # X-Content-Type-Options: nosniff
    # X-Frame-Options: DENY
    # Referrer-Policy: no-referrer
    # HSTS (HTTPS only): max-age=31536000; includeSubDomains

def _install_rate_limiter(app):      # slowapi 速率限制
    # PRISMCLAW_ENABLE_RATE_LIMIT (default=True)
    # 100/minute per IP

def _install_tracing(app):           # OpenTelemetry 分布式追踪
    # PRISMCLAW_ENABLE_TRACING (default=True)
    # W3C traceparent 响应头
```

## 关键数据流

### WebSocket 聊天完整流

```
客户端 → ws://host/api/ws
  → websocket_endpoint()
    → accept → SERVER_HELLO
    → IdentifyMessage(token) → JWT 验证 → SERVER_READY
    → ChatSendMessage → _dispatch_loop
      → _on_chat_send
        → try_handle_slash_command()（斜杠命令拦截）
        → enqueue_chat()
          → SessionQueue.enqueue()
          → _consume() → _run_chat()
            → RunRequest 构建
            → chat_service.start_conversation()
            → 事件流处理:
              TextChunk → SERVER_CHAT_DELTA（即时推送，带 segmentId）
              ToolCallStart → 时间线 step/orphan 卡片
              ToolCallEnd → 时间线更新 + SERVER_TASK_RUNTIME
              ReasoningChunk → 时间线推理增量
              Done → SERVER_CHAT_DONE（message_id/usage/aborted，指数退避重试）
                → 输出文件收集 + SERVER_OUTBOX
                → 文件变更 + SERVER_FILE_CHANGES
                → 追问生成 + SERVER_QUESTIONS
                → 引用推送 + SERVER_REFERENCE
            → _persist_execution_timeline()
```

### 多 Worker 会话路由流

```
GatewayRouter.route(session_key, event_payload)
  → AffinityRegistry.resolve(session_key)
    → 已绑定本 Worker → renew → "local"
    → 无绑定 → claim → "local" / 重新 resolve
    → 绑定其他 Worker → ForwardPublisher.forward(owner, payload)
      → Redis Pub/Sub → 目标 Worker ForwardConsumer
      → 无订阅者 → force_claim → "local"
```

### OpenAI 兼容 API 流

```
POST /api/v1/chat/completions
  → get_current_user() → user_id
  → resolve_profile()
  → workspace_id 校验（clean_workspace_id 白名单 + 保留名守卫，语义见「workspace_id 清洗」节 + 目录存在性）
  → SessionRouter.resolve_or_create(f"openapi:{user_id}:{workspace_id}")
  → RunRequest 构建（workspace_tag / unattended=True）
  → stream=True:
    → _stream_sse()
      → SSE: chat.completion.chunk（TextChunk → delta.content）
      → SSE: reasoning_content（ReasoningChunk 透传）
      → SSE: [DONE]
  → stream=False:
    → _complete_response()
      → 收集 TextChunk/ReasoningChunk → 合并响应
```

`session_key` 用独立的 `openapi:` 前缀，**不复用 `web:`**：后者在十余处被当作
会话归属的安全边界校验（`session_id.startswith(f"web:{user_id}:")`），复用会让
API 调用方被当作 Web 用户放行。前缀不同同时实现渠道级记忆隔离。

### 文件上传流

```
POST /files/upload
  → get_current_user()
  → _resolve_workspace_root()
  → LocalSink(root, rel_dir)
  → upload_files(files, sink)
    → 扩展名阻止列表检查（按 split_rel_path 清洗后落盘名 ∪ 原始名判定，防 `evil.exe.` 等清洗后缀绕过）
    → 噪声过滤（.DS_Store / __MACOSX）
    → 磁盘预检
    → 路径安全校验
    → 分块流式写入
    → 返回 uploaded + skipped 列表
```

`POST /files/upload_project` 与上同管道，落点为工作区根相对任意子目录（落点黑名单 `sessions`/`.work`/`.refs`/`documents`/`biz_domain`/点目录，`path` 含 `..` 段一律 400，工作区不存在 → 404 不建目录）。暂无核心消费方，由业务域接入。

**工作台元数据保护（G5）**：工作区根 `workbench-data.json` 是系统元数据（跨域通用信封约定，见 [业务域分包标准范本](../biz_domain/domain-package-template.md)）；`/files/delete`、`/files/move`（src 与 dst 同禁）、`/files/write_text`、`/files/mkdir` 对根级该文件（含同名子路径）一律 400 `"workbench-data.json is system metadata"`，`upload_project` 落点同禁；子目录同名文件是普通用户文件，不受限。已知残余：bash 通道不在本保护内（bash 可删改该文件），本禁令只覆盖文件工具与文件 API。

### 业务域 REST 鉴权流

```text
DomainLifecycleContext.register_route(router, prefix)
  → _lifespan 调 mount_domain_routers(app, domain_routers)
  → include_router(..., dependencies=[Depends(get_domain_user)])
  → get_current_user() 验签并解析 user_id
  → request.state.user_id = user_id
  → 域 api/deps.py::current_user_id(request) 只读 state
  → 域服务按 user_id + 业务 id 解析用户工作区
```

业务域代码不得 import `prismclaw.app.auth`（import-linter c3 零豁免）；域 router 绕过核心挂载直接 include 时，`current_user_id` 因缺少 `request.state.user_id` 返回 401。测试挂载必须复用 `mount_domain_routers`，避免与生产装配漂移。

### 业务域 handoff 与文件上传不变量

业务域把任务交给核心会话页时，使用前端公开 handoff 通道，不直接调用本层的聊天 HTTP/WS 接口，也不自行上传任务文件。

```text
业务域选择 File + 组装参数
  → submitHandoff({ files, workspaceId, expertId, skillIds, autoSend, onComplete })
  → 核心校验全部指定技能可用（等待期间留在来源页）
  → 按目标 workspaceId 创建会话
  → 核对返回的专家状态（显式路由被降级则删除空会话并取消）
  → 进入 chat 并原子切换工作区 / 会话 / 预填
  → ChatArea 调用 POST /api/files/upload?workspace_id=<会话工作区>&session_id=<新会话>
  → 填充文本、专家、技能
  → autoSend 时走普通 chat.send 链路
```

必须保持以下不变量：

1. **先建会话，后上传**：上传查询参数必须带本会话 `session_id`，否则后端可能创建临时会话，文件与对话会话错配。
2. **工作区同源**：上传的 `workspace_id`、会话绑定工作区、`chat.send` 的 `workspace_id` 必须一致；后端按会话工作区解析附件路径。
3. **域不落盘**：业务域只做文件选择与本地校验，不调用上传接口、不保存上传三态、不拼装 `FileBlock.path`。
4. **终态回传与输入保留**：核心在 `committed` 时回传 `sessionId / workspaceId / title`；专家不可用、技能目录加载失败或任一指定技能缺失、建会话失败、上下文取消或被新交接取代时分别回传失败或取消终态，且只回调一次。失败/取消发生在离开来源页之前，域组件仍持有正文与 `File`，可提示后重试。显式 handoff 不沿用推荐问题的“专家无效则标准模式”降级。
5. **取消清理**：等待技能或建会话期间上下文失效，旧交接不得继续提交；已创建但未提交的空会话必须删除。
6. **协议分层**：handoff 使用 `files?: File[]`，不再保留旧 `attachments` 字段；消息协议中的 `AttachmentBlock[]` 仍由核心在发送时生成，两者不是同一层契约。历史消息中的附件只从结构化 file/image blocks 展示与收集，不再解析旧“已上传附件”纯文本列表，也不兼容 `source_name` 选择附件。

完整字段与前端时序见 [业务域分包标准范本 · §5.6](../biz_domain/domain-package-template.md)。

### 本地用户数据隔离

文件名、审查记录、审阅人、会话 ID、未读状态、消息缓存和工作区列表属于用户内容，不得写入跨账号共享的固定 `localStorage` 键。核心使用 `userScope.ts` 的账号命名空间；法律域提交记录与审阅人使用自己的 `history.<userId>` / `reviewer.<userId>` 键。稳定身份取登录缓存的 `userId`，旧缓存缺失时取 JWT `sub`，不使用可修改的显示名。

账号切换时清空并重建会话、消息、未读、专家选择、工作区与待发送预填；主题、字体、面板宽度等设备外观偏好可继续共享。无账号身份时不读取用户历史，也不使用跨账号共享的读取兜底。本地键只用于缓存与直达会话，不替代后端按 `user_id` 做的会话/文件鉴权。

### 交付契约与产物门禁

文档审阅技能以自身目录中的 `review_profile.json` 声明业务协议，并在 `allowed_tools` 中显式授权 `submit_document_review`。引擎把唯一 `DeliveryContract`（qualified skill id + 规范化 profile 快照）写入 `TaskSpec.review_contract`，终态由完成门禁做结果导向校验。恢复与确认续跑只使用持久快照，不因当前技能 manifest、profile 或会话 header 变化而改写原验收条件；旧裸 `contract-review` 与 `delivery_contracts` 不做兼容转换。病例讨论单仍使用独立的显式工具验收，不形成全局审阅契约。

```text
技能 review_profile.json + allowed_tools
  → RunPreparer/动态激活建立唯一 review_contract → TaskSpec / CompletionSnapshot
  → Agent 调用 submit_document_review（动态 Schema 来自同一 profile）
  → 工具生成并发布 outbox/<job_id>/ 产物与回执
  → ArtifactScanner 增量扫描 → event:outbox → 交付物面板
  → CompletionKernel 统一验收并写 review_decision_record
  → TERMINATE/blocked_no_progress → SERVER_ERROR(code=delivery_missing, review_decision_id?)
  → /messages、/sync 投影 delivery_error（不新增持久消息）
```

边界：

1. **智能任务页与核心分工**：走 Agent 交付的页面只收集输入、组装参数并走 handoff；文件上传、会话、流式消息、产物扫描和交付面板由核心承载。纯业务功能或域内检索是否自建 API，由 `biz_domain/` 的跨域规范决定。
2. **判断与执行分离**：Agent 负责需要语义理解的判断和结构化结论；确定性工具负责校验、定位、文件生成和审计记录。具体结论 schema、锚点规则和格式策略属于对应工具及业务域文档。
3. **结果导向门禁**：门禁认同 task 的报告 glob、精确报告、非空、内容 SHA 与 `document-review-receipt-v1` 证据，不认“是否调用过某工具”或模型自己的交付声明。新 task 不得继承其他 task 的产物；恢复/确认续跑可合并同一 task 历史 evidence 中由真实 `wrote_paths` 记录的 outbox 文件与本次增量，避免重启后把本任务此前已生成的交付物误判为缺失。
4. **审阅 outbox 独占**：存在 `review_contract` 时，结构化 `write` / `edit` 写 outbox 会被 dispatch 层拒绝，工作稿应写入 `tool_results/`，结论只能由 `submit_document_review` 发布；普通任务和讨论单不受该全局规则影响。bash 重定向无法可靠拦截，仍由工作区规则约束。
5. **失败显式化**：未声明交付契约、也未调用 `present_files` 的普通 run 不触发文件完成门禁；系统不再从自然语言路径猜测必须生成或修改哪些文件。完成内核判定 `TERMINATE/blocked_no_progress` 后，Web 将其映射为 `SERVER_ERROR(code=delivery_missing)`；仅在审查记录已持久化时携带 `review_decision_id`。失败不再通过 `chat.done.aborted` 表达，也不依赖 Web 二次扫描 outbox。
6. **终态投影边界**：已流式输出的 assistant entry 不撤回。`/messages`、`/sync` 按 `(task_id, source_user_entry_id)` 读取最新审查记录，仅在 `TERMINATE + blocked_no_progress + verdict=blocked + 存在未满足准则` 时返回 `delivery_error`；`turn_order` 只负责显示排序，seq 继续负责增量同步。完全没有可挂靠 assistant 组时返回 `projection_only=true` 的 system 兜底项，该项不持久化、不占历史 offset、不计入 `message_count`。
7. **动态激活的持久化边界**：启动时显式选择、自动激活及运行中 `activate_skill` 得到的 `RuntimeControlArtifact.review_contract` 都会绑定到当前 task；主 loop 在追加完成准则时把新增或变更的唯一契约回写 `TaskSpec`，随后由 completion checkpoint 保存 criteria、`review_contract` 与 revision。恢复时 `ensure_base_contract` 会把 TaskSpec 的基础准则与快照对账，即使旧快照已标记 resolved 也不会漏掉持久绑定；已有 exact 证据准则不会被覆盖。新 task 仍只从自己的 `TaskSpec` 构建。搜索命中与命令身份不自动扩大验收范围，切换另一审阅 qid 会被拒绝。
8. **PrismDoc 不是必经链路**：交付工具生成的文件是否进一步物化或进入 PrismDoc，由文件类型和通用物化规则决定；交付契约本身不要求写 `.pdoc`。

各业务的具体输入、产物形态、结论 schema 与已知限制，放在对应业务域自己的 `docs/`，不在本节展开。

### PrismDoc Word 导出排版契约

PrismDoc 屏幕 tokens 与 Word 打印主题共用唯一事实源 `scripts/compile/document-style.json`，由 `scripts/compile/document_style.py` 生成 `prismdoc-tokens.generated.css`、`export/theme.py` 和 `document/numbering.py`，禁止手改生成物。Word 正文行距使用 `line_spacing.word=1.5x`；屏幕行高使用独立的 `line_spacing.screen_multiple=1.75`（14pt 正文对应 32.6667px），避免把 OOXML 的 1.5 倍行距简单换算成 28px 后屏幕段落过密。该契约只服务 PrismDoc 预览与导出，不是 Agent 自由生成 Word 的全局运行时规范。

当前导出中式版式：A4、四边 72pt；主标题方正小标宋简体 + Times New Roman 16pt 居中且无首行缩进；一级章节 SimHei 15pt、二级至六级章节 SimHei 14pt；正文仿宋_GB2312 14pt、1.5 倍行距、段前后 0、两端对齐、首行缩进 28pt；标题统一墨色且不加粗。H4–H6 保留独立 Heading4/5/6 样式与级别，不压成正文。首行缩进同时写 `firstLineChars=200` 与 `firstLine=560`，兼容 Word 与 LibreOffice；自动列表不叠加正文首行缩进。

PrismDoc 导出不经过 Markdown 中转：`export/model.py` 将 JSONContent 解析为最小内容 IR，`export/compile.py` 直接生成段落、run、hyperlink、原生 numbering、checkbox SDT 和表格命令，`export/office.py` 按固定 200 条/批调用 OfficeCLI 并负责失败关闭与临时目录清理。保存后先执行 `officecli validate`，再由 `export/verify.py` 直接读取 `word/document.xml`、编号和超链接关系，逐块核对文本、Tab/段内换行及其位置、链接文本区间与 URL/锚点、关键行内格式（粗体/斜体/删除线/下划线/代码底纹/高亮，含链接内层 run 格式）、段落对齐、未知段落样式、表格结构、列表 start/level/实例唯一性和复选框状态；不一致即导出失败，不返回部分文件。有序列表使用原生连续编号，只消费 `start` 与层级，不把编辑器展示用的 `item.number` 当作另一套编号事实源。已软删文稿与不存在文稿一样不可导出。

表格单元格使用独立的紧凑段落格式，不套用正文首行缩进与 1.5 倍行距；表头单元格的全部段落显式加粗，含表头单元格的行设置重复标题。独立 HR 仍导出为空段落底边框，但边框与文字间距为 6pt，段前/段后分别为 10pt/12pt，并使用单倍行距、零首行缩进，避免横线与相邻文字贴连。H4–H6、列表/引用中的代码块与引用段落、列表嵌套均保留；列表/引用中的表格或 HR、单元格内列表或嵌套表等复杂结构不做近似转换，明确返回 `EXPORT_UNSUPPORTED_CONTENT`。有序/无序/任务列表保留真实结构，任务复选框不是 `[ ]` 文本。

表格几何只有一套事实：首行逻辑跨度推导网格列数，普通表的 `Table.widths` 按列保存首选 CSS 像素宽度，IR 中的 `0` 表示该列未提供宽度，讨论表可使用空宽度；解析时把 ProseMirror 省略的纵向合并补成物理 `w:tc`，`rowspan=None` 表示 vMerge continuation，正数表示 restart，`colspan` 写 gridSpan。原始单元格宽度按跨度和出现行归一化；只要存在显式宽度，部分缺失列就按 A4 可打印宽度的剩余空间分配，完全未指定时不强行写网格/单元格宽度，而由 OfficeCLI 布局。ProseMirror 显式列宽必须为正数；负值、零、非有限值，以及重叠、越界、纵并超出表格、超宽或超过 63 列均失败关闭，不生成伪成功文件。回读时 `gridSpan` 一旦存在就必须带 ASCII 正整数 `w:val`，不能把缺失/空值默认为 1；`vMerge` 的裸元素表示 continuation，但显式空 `w:val` 在 restart/continuation 位置都无效。`Table.layout` 仅保留讨论表专用布局，不与普通 PrismDoc 表格混用。

图片因导出链不读取二进制，块级、行内及单元格内图片均保留 `[图片：alt]` 可见占位并返回 `image`；这是当前唯一的常规内容降级码。其余已支持格式不再误报降级，未知节点/mark 和无法保持网格/内容的结构返回 `EXPORT_UNSUPPORTED_CONTENT`。手动导出通过 `X-PrismDoc-Export-Degraded` 暴露降级代码，前端在导出状态行显示；自动导出记录相同降级代码。自动导出本身失败时不删除 `.pdoc`，除服务端日志外，还通过现有 `output_files` 消息元数据持久化 `{code: auto_export_failed, format}` 警告；读取导出格式声明失败时只记录日志，不猜测 docx/pdf 格式。同一消息重复收尾时追加新的 `output_files` CustomEntry，GET messages/sync 按最大 `seq` 选择完整快照，不复用旧 entry 改写 parent 链；output 始终按 `data.message_id` 归属，不以 CustomEntry 的 parent 或当前 leaf 分支过滤——旧树 parent repair 可能重挂 parent，而目标消息仍由 `tree.order` 展示；若存在相同 seq 的旧/异常记录，只在同一 `message_id` 的最高 seq 候选内部沿 parent 链排除有候选后代的祖先，后继完整替换祖先；互不可比的末端才做顺序无关的文件/警告合并，不依赖 `entries` 字典顺序或 entry id，也不按当前 leaf 分支过滤；实时 outbox 帧与历史回放均携带该字段，消息交付区提示用户在文稿面板手动导出，不向客户端返回异常正文或服务器路径。历史响应仅在有效快照存在时返回 `output_files/export_warnings`，其中显式空数组是该字段的权威空值（例如只有警告的快照可令 `output_files=[]`），字段缺省表示没有快照；普通规范化后双空记录仍不符合常规写入契约，投影直接忽略；只有显式 `clear=true` 的修正快照可作为撤销旧文件列表的墓碑，此时响应增加 `output_cleared=true`，后端 retain 与前端水合会保留该空正文回合，使 `/sync` 能越过修正 seq 并清除旧卡片。前端据此更新，不把缺省误当成清空旁路状态。只有最新有效快照含文件、有效导出警告或显式 clear 墓碑、正文为空的助手消息才在后端投影和前端历史水合中保留；损坏或非字符串警告字段被丢弃，不会使整个消息列表失败。

聊天回答导出与 PrismDoc 的服务端 Word/PDF 导出是两条独立链路。`MessageBubble` 的 Word `.doc` 与打印 HTML 共用同一份消毒后的正文/图片/文件卡内容；PDF 不再使用 jsPDF/html2canvas 整图裁剪，而是创建隔离的隐藏 iframe，调用浏览器原生打印，由用户在系统对话框选择打印机或“另存为 PDF”。打印样式允许代码块、长文和表格按语义跨页并重复表头，超高图片限制在 245mm 内；原生打印保留文本层。导出有防重入、失败提示及 afterprint/重入/卸载清理；若浏览器未发 afterprint，当前 iframe 在 30 分钟后兜底回收，重入和卸载会取消对应定时器且不会误删新实例。该行为只在 Chromium 定向样本验证，不等于系统打印对话框、Firefox/Safari 或桌面 PDF 查看器已完成人工验收；Word/WPS 打开效果也未签核。

快速回归在 `backend/` 下执行：

```bash
conda run -n pyclaw python -m pytest tests/engine/document tests/app/web/test_prismdoc_export.py -q -m 'not render'
```

讨论单的真实 OfficeCLI 生成、结构回读与六候选 IR 往返另在 `backend/` 下运行；该套件要求 `officecli` 在 `PATH` 上，缺失时显式失败，不得 skip：

```bash
conda run -n pyclaw python -m pytest tests/engine/toolkit/test_discussion_sheet.py -q
```

GitHub Actions 的 `backend-prismdoc-export` job 在安装同一 OfficeCLI 后，将该文件与 PrismDoc 结构/导出测试一起执行。`backend-package` job 显式执行 `tests/test_agent_docx_style.py`、`tests/test_conversation_sync.py`、`tests/test_output_files_metadata.py` 与 `tests/test_reference_sources.py`，覆盖新 DOCX 排版/保护排除/原子写回、交付快照的 seq/增量水位、警告持久化、空正文保留及自动导出/排版异常后的 Done/outbox 收尾；前端统一 Node 步骤执行 `export-warnings`、`chat-store-delivery` 和 `delivery-terminal`，覆盖实时/历史字段层级与 settled 合并。上述结构命令不执行真实 LibreOffice 渲染；`-m render` 的测试必须在安装 OfficeCLI 与 LibreOffice 的环境单独运行，依赖缺失或转换失败不得记为 skip/pass。前端在 `frontend/` 下分别运行 `npm run test:prismdoc-screen`、`npm run test:prismdoc-interaction`、`npm run test:message-pdf`；前两者使用真实 Chromium/Tiptap，后者经真实消息菜单生成打印文档并用 PDF 文本/图像操作核对代码、表格、长文、混合 Markdown、图片和 Word 下载。三者不替代 Word、WPS、系统打印对话框或完整打印分页的人工验收。GitHub Actions 的普通导出 job 执行结构测试，独立 render job 执行渲染测试，前端 job 执行屏幕、交互和聊天打印回归；CI 实际运行结果仍以对应提交的 Actions 记录为准。

**Agent 自由生成 Word 的排版边界**：Agent 经 bash/officecli、通用 Python 脚本等在会话 `outbox/` 中**本轮新建**的 `.docx`，会在聊天产物收尾、output metadata/OUTBOX 推送前调用 `agent_docx_style`，复用 PrismDoc 的 `PrintTheme` 统一中西文字体、字号、1.5 倍行距、正文首行缩进、标题、列表、表格边框/表头和 A4 页面；所有标题（Title/H1–H6）显式清零首行、左右及悬挂缩进，不继承正文两字符缩进，只有普通正文按基线或已有显式缩进处理；样式表与正文 run 的字体颜色统一为纯黑 `000000`，同时移除 `themeColor/themeShade/themeTint`，避免标题或超链接继承蓝色，粗体、斜体、下划线、删除线、字符高亮及表格底纹仍保留；该步骤不是 PrismDoc IR 导出，不把自由 Word 转成 PrismDoc，也不改变其内容、编号、合并单元格、链接、图片和字符强调格式。旧 outbox 路径（包括本轮修改的旧文件）、符号链接/指向旧文件的硬链接、inbox 原件的字节副本、`submit_discussion_sheet` 等业务工具在成功结果 `runtime_control.evidence_files` 中声明的已验收 Word，以及含修订（含 `*Change`）、批注、数字签名、打开/写保护的文件均跳过；超大小/结构上限或损坏文件安全失败。排版采用整包非格式内容指纹校验、同目录临时文件和原子替换，失败保留原文件、不阻断 `chat.done`，并产生固定 `docx_style_failed` 警告（不携带路径或异常详情），经既有 output metadata、GET `/messages`、`/sync`、实时 OUTBOX 与前端水合链路展示。路径授权以本轮 workspace 为可信根，在 run 启动时固定根目录 identity；若该身份无法取得则本轮不授权排版并产生固定失败警告。逐级拒绝 `sessions`、会话目录、`outbox` 及其子目录中的符号链接，并在选择及写回前核对根、祖先与直接父目录 identity；最终 OUTBOX/metadata 文件列表也只接受固定 workspace/session/outbox identity 下的词法 outbox 后代，根或 outbox 被替换时不再把新根中的同名文件声明为本轮交付；这能阻止确定性的会话/ outbox 链接越界、目录替换及外部文件进入交付列表，但不等同于 `openat/renameat` 对所有精确并发竞态的绝对封闭。output metadata 持久化失败不会阻止 `chat.done`，进程内允许收尾重试并有最多三次短延迟后台补偿；连续存储故障、进程崩溃或重启后的持久对账恢复不在该机制的强保证范围内。该自动排版不覆盖 XLSX/PPTX/PDF/HTML，也不重排用户上传原件或合同审查件；真实 Word/WPS/LibreOffice 视觉与分页验收仍需单独执行。技能不得反向 import `prismclaw.engine.document.export` 的 IR/命令生成实现。

### 应用启动编排流

```
_lifespan(app)
  → load_settings() + resolve_project_root()
  → create_shared_engine() → PostgreSQL
  → resolve_sandbox_state()
  → build_app_infrastructure_bundle()
    → Redis / LockManager / SessionStore / TaskManager / WorkerRegistry
    → WorkspaceStore / MemoryStore / DreamDispatchQueue / MCPClientManager
  → _startup_health_gate()  # Redis + PG 可达性
  → build_app_runtime_bundle() → RunnerDeps
  → build_app_lifecycle_bundle()
  → _init_user_store()  # PG → 配置降级
  → PgTrajectoryPersistence 初始化
  → Scheduler 系统初始化
    → SchedulerEngine + ScheduledRunExecutor + SchedulerDispatchConsumer
  → yield（应用运行）
  → finally: shutdown_app_runtime()
```

## 对外接口

| 接口 | 协议 | 说明 |
|------|------|------|
| `ws://host/api/ws` | WebSocket | 主通信通道（聊天/审批/心跳） |
| `POST /api/v1/chat/completions` | HTTP | OpenAI 兼容聊天 API |
| `GET /api/v1/models` | HTTP | 模型列表 |
| `GET/POST /api/files/*` | HTTP | 文件操作（列表/读取/上传/搜索/导出等） |
| `POST /api/files/upload_project` | HTTP | 工作区 project 区上传（session_id 恒 null 不建会话；path 工作区根相对、不带 project/ 前缀；暂无核心消费方，由业务域接入） |
| `GET/POST/PATCH/DELETE /api/workspaces*` | HTTP | 工作区管理（创建/改名/删除） |
| `PATCH /api/workspaces/{id}` | HTTP | 工作区改名（只改展示名，保留 created_at_ms/sandbox_tier） |
| `GET /api/workspaces/outbox` | HTTP | 聚合交付物文件 |
| `GET /api/notifications` | HTTP | 消息中心公告分页（含全量未读数） |
| `POST /api/notifications/read-all` | HTTP | 当前用户全部公告标记已读 |
| `GET /metrics` | HTTP | Prometheus 指标 |

## 依赖关系

```
Web 层
  ├── fastapi / uvicorn              — Web 框架
  ├── slowapi                        — 速率限制
  ├── prometheus_fastapi_instrumentator — 指标
  ├── opentelemetry                  — 分布式追踪
  ├── assembly.runtime_coordinator     — 基础设施/运行时/生命周期 bundle
  ├── engine.services.llm            — LLM 调用
  ├── schema.services.chat_service    — ChatService Protocol
  ├── engine.subagent.runtime        — 并行任务管理
  ├── engine.trajectory.timeline     — 执行时间线
  ├── engine.security.sandbox        — 沙箱策略
  ├── engine.mcp                     — MCP 客户端管理
  ├── engine.dream.dispatch          — Dream 调度
  ├── engine.scheduler               — 调度系统
  ├── engine.execution.skills        — 技能管理
  ├── engine.experts                 — 专家包目录与会话专家选择
  ├── persistence.session            — Session 存储
  ├── persistence.user               — 用户存储（PostgreSQL）
  ├── persistence.lock               — 分布式锁
  ├── persistence.trajectory         — Trajectory 审计
  ├── persistence.scheduler          — 调度器存储
  ├── schema.agent                   — RunRequest, AgentDeps
  ├── schema.session                 — SessionTree
  ├── schema.services                — ChatService, SkillManifest
  ├── schema.protocol                — 协议类型
  ├── infra.redis                    — Redis 客户端
  ├── infra.db                       — PostgreSQL 引擎
  ├── infra.settings                 — 配置
  └── infra.task_manager             — 任务管理
```

## 配置项

| 配置 | 位置 | 说明 | 默认值 |
|------|------|------|--------|
| `PRISMCLAW_ENABLE_METRICS` | `_middleware.py` | Prometheus 指标开关 | `True` |
| `PRISMCLAW_ENABLE_RATE_LIMIT` | `_middleware.py` | 速率限制开关 | `True` |
| `PRISMCLAW_ENABLE_TRACING` | `_middleware.py` | 分布式追踪开关 | `True` |
| 速率限制 | `_middleware.py` | 每 IP 速率 | `100/minute` |
| JWT 过期时间 | `auth/auth.py` | Token 有效期 | `86400` (24h) |
| WS 识别超时 | `websocket.py` | 首条消息超时 | `30s` |
| 心跳间隔 | `WebSettings` | 心跳周期 | — |
| Pong 超时 | `WebSettings` | Pong 响应超时 | — |
| `max_connections_per_user` | `WebSettings` | 每用户最大 WS 连接数 | — |
| 文本预览上限 | `files.py` | 文件文本读取上限 | `200KB` |
| 原始文件上限 | `files.py` | 原始文件下载上限 | `25MB` |
| Office 预览超时 | `files.py` | LibreOffice 转换超时 | `60s` |
| 搜索结果上限 | `files.py` | 文件搜索结果上限 | `2000` |
| 目录列表上限 | `files.py` | 目录列表条目上限 | `5000` |
| chat.done 退避序列 | `chat_runner.py` | 发送失败重试间隔 | `[0.5,1,2,4,6,8,10,15]s` |
| 发送失败冷却 | `connection.py` | WS 发送失败冷却期 | `5s` |
| Affinity TTL | `affinity.py` | 会话亲和性过期 | `300s` |
| Worker 心跳间隔 | `worker_registry.py` | 心跳周期 | `30s` |
| Worker stale 阈值 | `worker_registry.py` | Worker 过期判定 | `90s` |
