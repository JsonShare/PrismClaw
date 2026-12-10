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
POST /files/mkdir          # 创建目录
POST /files/write_text     # 写入文本
POST /files/delete         # 删除路径
POST /files/move           # 移动/重命名
GET  /files/search         # 文件名搜索（rglob）
GET  /files/export         # ZIP 导出 outbox/ 目录

# workspace.py — workspace_router
GET    /workspaces           # 列出用户工作区
POST   /workspaces           # 创建工作区
DELETE /workspaces/{id}      # 删除工作区
GET    /workspaces/outbox   # 聚合交付物文件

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
  → workspace_id 校验（clean_workspace_id 白名单 + 目录存在性）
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
    → 扩展名阻止列表检查
    → 噪声过滤（.DS_Store / __MACOSX）
    → 磁盘预检
    → 路径安全校验
    → 分块流式写入
    → 返回 uploaded + skipped 列表
```

### 业务域 handoff 与文件上传不变量

业务域把任务交给核心会话页时，使用前端公开 handoff 通道，不直接调用本层的聊天 HTTP/WS 接口，也不自行上传任务文件。

```text
业务域选择 File + 组装参数
  → submitHandoff({ files, workspaceId, expertId, skillIds, autoSend, onComplete })
  → 核心校验全部指定技能可用（缺项则取消，不过滤后继续）
  → 按目标 workspaceId 创建会话
  → 核对返回的专家状态（显式路由被降级则删除空会话并取消）
  → 原子切换工作区 / 会话 / 预填
  → ChatArea 调用 POST /api/files/upload?workspace_id=<会话工作区>&session_id=<新会话>
  → 填充文本、专家、技能
  → autoSend 时走普通 chat.send 链路
```

必须保持以下不变量：

1. **先建会话，后上传**：上传查询参数必须带本会话 `session_id`，否则后端可能创建临时会话，文件与对话会话错配。
2. **工作区同源**：上传的 `workspace_id`、会话绑定工作区、`chat.send` 的 `workspace_id` 必须一致；后端按会话工作区解析附件路径。
3. **域不落盘**：业务域只做文件选择与本地校验，不调用上传接口、不保存上传三态、不拼装 `FileBlock.path`。
4. **终态回传**：核心在 `committed` 时回传 `sessionId / workspaceId / title`；专家不可用、技能目录加载失败或任一指定技能缺失、建会话失败、上下文取消或被新交接取代时分别回传失败或取消终态，且只回调一次。显式 handoff 不沿用推荐问题的“专家无效则标准模式”降级。
5. **取消清理**：等待技能或建会话期间上下文失效，旧交接不得继续提交；已创建但未提交的空会话必须删除。
6. **协议分层**：handoff 使用 `files?: File[]`，不再保留旧 `attachments` 字段；消息协议中的 `AttachmentBlock[]` 仍由核心在发送时生成，两者不是同一层契约。历史消息中的附件只从结构化 file/image blocks 展示与收集，不再解析旧“已上传附件”纯文本列表，也不兼容 `source_name` 选择附件。

完整字段与前端时序见 [业务域分包标准范本 · §5.6](../biz_domain/domain-package-template.md)。

### 交付契约与产物门禁

交付型技能在 SKILL.md frontmatter 声明 `delivery_contract`；引擎在 run 启动时解析契约名，写入唯一持久输入 `TaskSpec.delivery_contracts`，再展开到 `RunRequest.delivery_contracts`，终态由完成门禁做结果导向校验。恢复与确认续跑只按持久 `TaskSpec` 校验并重建合同，不因当前技能 manifest 或会话 header 变化而改写原验收条件。契约定义通用的必需产物匹配规则、outbox 写策略和提交工具名，不包含具体业务 id、业务字段或文件生成逻辑。

```text
技能声明 delivery_contract
  → RunPreparer 收集契约名 → TaskSpec / RunRequest.delivery_contracts
  → Agent 按技能契约调用提交工具
  → 工具校验业务输入并生成 outbox/<job_id>/ 产物
  → ArtifactScanner 增量扫描 → event:outbox → 交付物面板
  → CompletionKernel 统一验收并写 review_decision_record
  → TERMINATE/blocked_no_progress → SERVER_ERROR(code=delivery_missing, review_decision_id?)
  → /messages、/sync 投影 delivery_error（不新增持久消息）
```

边界：

1. **智能任务页与核心分工**：走 Agent 交付的页面只收集输入、组装参数并走 handoff；文件上传、会话、流式消息、产物扫描和交付面板由核心承载。纯业务功能或域内检索是否自建 API，由 `biz_domain/` 的跨域规范决定。
2. **判断与执行分离**：Agent 负责需要语义理解的判断和结构化结论；确定性工具负责校验、定位、文件生成和审计记录。具体结论 schema、锚点规则和格式策略属于对应工具及业务域文档。
3. **结果导向门禁**：门禁只认同 task 的有效产物证据是否满足 `DeliveryContract.required_artifacts`，不认“是否调用过某工具”或模型自己的交付声明。新 task 不得继承其他 task 的产物；恢复/确认续跑可合并同一 task 历史 evidence 中由真实 `wrote_paths` 记录的 outbox 文件与本次增量，避免重启后把本任务此前已生成的交付物误判为缺失。
4. **outbox 写策略按契约声明**：`tool_exclusive_outbox=true` 时，结构化 `write` / `edit` 写 outbox 会被 dispatch 层拒绝，工作稿应写入 `tool_results/`；`submit_tool` 只提供拒绝提示中的工具名。该策略不全局强制，模型自产产物型契约可保持 outbox 可写。bash 重定向无法可靠拦截，仍由工作区规则约束。
5. **失败显式化**：未声明交付契约、也未调用 `present_files` 的普通 run 不触发文件完成门禁；系统不再从自然语言路径猜测必须生成或修改哪些文件。完成内核判定 `TERMINATE/blocked_no_progress` 后，Web 将其映射为 `SERVER_ERROR(code=delivery_missing)`；仅在审查记录已持久化时携带 `review_decision_id`。失败不再通过 `chat.done.aborted` 表达，也不依赖 Web 二次扫描 outbox。
6. **终态投影边界**：已流式输出的 assistant entry 不撤回。`/messages`、`/sync` 按 `(task_id, source_user_entry_id)` 读取最新审查记录，仅在 `TERMINATE + blocked_no_progress + verdict=blocked + 存在未满足准则` 时返回 `delivery_error`；`turn_order` 只负责显示排序，seq 继续负责增量同步。完全没有可挂靠 assistant 组时返回 `projection_only=true` 的 system 兜底项，该项不持久化、不占历史 offset、不计入 `message_count`。
7. **动态激活的持久化边界**：启动时显式选择及自动激活得到的合同会持久化到 `TaskSpec`；运行中 `activate_skill` 产生的 `RuntimeControlArtifact.delivery_contracts` 只追加到 `CompletionState`，不会回写原 `TaskSpec`。同一 task/run 的 v14 快照会持久化已展开的 criteria、`delivery_contracts` 名称与 revision，因此恢复/确认续跑可恢复这些动态义务；新 task 仍只从自己的 `TaskSpec` 构建。搜索命中与命令身份不自动扩大验收范围。
8. **PrismDoc 不是必经链路**：交付工具生成的文件是否进一步物化或进入 PrismDoc，由文件类型和通用物化规则决定；交付契约本身不要求写 `.pdoc`。

各业务的具体输入、产物形态、结论 schema 与已知限制，放在对应业务域自己的 `docs/`，不在本节展开。

### PrismDoc Word 导出排版契约

PrismDoc 屏幕 tokens 与 Word 打印主题共用唯一事实源 `scripts/compile/document-style.json`，由 `scripts/compile/document_style.py` 生成 `prismdoc-tokens.generated.css`、`export/theme.py` 和 `document/numbering.py`，禁止手改生成物。该契约只服务 PrismDoc 导出，不是 Agent 自由生成 Word 的全局运行时规范。

当前导出中式版式：A4、四边 72pt；主标题方正小标宋简体 + Times New Roman 16pt 居中且无首行缩进；一级章节 SimHei 15pt、二级至六级章节 SimHei 14pt；正文仿宋_GB2312 14pt、1.5 倍行距、段前后 0、两端对齐、首行缩进 28pt；标题统一墨色且不加粗。H4–H6 保留独立 Heading4/5/6 样式与级别，不压成正文。首行缩进同时写 `firstLineChars=200` 与 `firstLine=560`，兼容 Word 与 LibreOffice；自动列表不叠加正文首行缩进。

PrismDoc 导出不经过 Markdown 中转：`export/model.py` 将 JSONContent 解析为最小内容 IR，`export/compile.py` 直接生成段落、run、hyperlink、原生 numbering、checkbox SDT 和表格命令，`export/office.py` 按固定 200 条/批调用 OfficeCLI 并负责失败关闭与临时目录清理。保存后先执行 `officecli validate`，再由 `export/verify.py` 直接读取 `word/document.xml`、编号和超链接关系，逐块核对文本、Tab/段内换行及其位置、链接文本区间与 URL/锚点、关键行内格式（粗体/斜体/删除线/下划线/代码底纹/高亮，含链接内层 run 格式）、段落对齐、未知段落样式、表格结构、列表 start/level/实例唯一性和复选框状态；不一致即导出失败，不返回部分文件。有序列表使用原生连续编号，只消费 `start` 与层级，不把编辑器展示用的 `item.number` 当作另一套编号事实源。已软删文稿与不存在文稿一样不可导出。

表格单元格使用独立的紧凑段落格式，不套用正文首行缩进与 1.5 倍行距；只有显式 `tableHeader` 所在行设置重复标题。H4–H6、列表/引用中的代码块与引用段落、列表嵌套均保留；列表/引用中的表格或 HR、单元格内列表等复杂嵌套不做近似几何转换，明确返回 `EXPORT_UNSUPPORTED_CONTENT`。有序/无序/任务列表保留真实结构，任务复选框不是 `[ ]` 文本。图片因当前内容模型只有 `src/alt`、导出链不读取二进制，块级或行内图片均保留 `[图片：alt]` 可见占位并返回 `image`；`colspan/rowspan/colwidth` 无法保真几何结构，但单元格文字和段落保留，返回 `table_layout`。其余已支持格式不再误报降级，未知节点/mark、参差表格和超过 63 列等无法保持内容/结构的情况返回 `EXPORT_UNSUPPORTED_CONTENT`。手动导出通过 `X-PrismDoc-Export-Degraded` 暴露降级代码，前端在导出状态行显示；自动导出记录相同代码。

**边界**：Agent 经 bash/officecli、领域脚本等自由生成的 Word 属于另一条链路，不由 PrismDoc 导出模块扫描或改写，也不经过 chat/run 生命周期的隐式后处理。两者可以采用相近的版式参数，但实现与发布节奏独立，禁止技能反向 import `prismclaw.engine.document.export`。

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
| `GET/POST/DELETE /api/workspaces*` | HTTP | 工作区管理 |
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
