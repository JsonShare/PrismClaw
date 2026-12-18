# 01 — 执行引擎 (Execution Engine)

> 源码目录：`backend/src/prismclaw/engine/execution/`

## 职责概述

执行引擎是 PrismClaw Agent 的运行时核心，负责系统提示装配、LLM 流式交互、工具调度、状态持久化和迭代控制。其设计哲学是 **"骨架与肌肉分离"**：`run_loop()` 作为纯控制流骨架不依赖任何子系统，只消费 `LoopConfig` 的三个端口（Prepare / Stream / Execute）与可选插槽；`wiring.build_loop_config()` 是唯一知道子系统存在的端口绑定点，`runtime.build_runtime()` 负责装配 `LoopRuntime`（预算、完成内核、终态文案、责任投影器）。

## 架构总览

**[查看交互式架构图](../diagrams/01-execution-engine.html)**

```
┌─────────────────────────────────────────────────────────────────┐
│                     Execution Engine 总览                        │
│                                                                 │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              Runner (run_agent_stream)                     │  │
│  │  session 初始化 → TaskSpec 构建 → 循环运行 → teardown      │  │
│  └─────────────────────────┬─────────────────────────────────┘  │
│                            │                                    │
│  ┌─────────────────────────▼─────────────────────────────────┐  │
│  │              Agent Loop (run_loop)                         │  │
│  │  纯控制流骨架，3 端口 + 可选插槽，单层 while True 循环      │  │
│  └──┬──────────┬──────────┬──────────┬──────────┬────────────┘  │
│     │          │          │          │          │                │
│     ▼          ▼          ▼          ▼          ▼                │
│  ┌──────┐  ┌──────┐  ┌──────┐  ┌──────┐  ┌──────┐             │
│  │Query │  │Dispatch      │  │Skills│  │Check-│  │State │      │
│  │PreReq│─→│Pipeline+Exec │─→│Dis-  │  │point │  │Govn- │      │
│  │Pipe  │  │+StreamingEx  │  │patch │  │State │  │ance  │      │
│  └──────┘  └──────┬───────┘  └───────┘  └──────┘  └──────┘      │
│                    │                                             │
│     ┌──────────────▼──────────────┐                             │
│     │  wiring.build_loop_config    │                             │
│     │  PreparePort → prepare_turn │                             │
│     │  StreamPort  → stream_llm   │                             │
│     │  ExecutePort → tools/HITL   │                             │
│     │  should_continue → Decision │                             │
│     └─────────────────────────────┘                             │
│                                                                 │
│  循环: prepare_turn → stream_llm                                 │
│        → should_continue(preflight) → before_tool               │
│        → execute_tools → after_tool → should_continue(post)     │
│        ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ↺ TurnUpdate.restart  │
└─────────────────────────────────────────────────────────────────┘
```

### 核心子目录

| 子目录 | 职责 |
|--------|------|
| `loop/` | Agent 循环骨架、run 级容器、终态副作用 |
| `dispatch/` | LLM 流式调用管道、工具执行编排、StreamingExecutor 并发 |
| `query/` | PreRequestPipeline — LLM 请求功能性管道 |
| `request/` | 系统提示装配 — 静态壳、每轮 suffix、动态块布局（本文件 §12） |
| `checkpoint/` | RunState 模型、RunStateMachine 状态机 |
| `capabilities/` | CapabilityCatalogService — 运行时目录 |
| `state/` | 无工具回合治理 |
| `skills/` | 技能系统（独立文档 02-skill-system.md） |

## 核心组件

### 1. Agent Loop (`loop/agent_loop.py` + 六个 stage 模块)

**核心函数：`run_loop()`**（`agent_loop.py` 只保留这一个函数）

纯控制流骨架，消费 `LoopConfig` 的三个端口 + 可选插槽：

| 端口 / 插槽 | 签名 | 作用 |
|------------|------|------|
| `PreparePort.prepare_next_turn` | `(state) -> TurnUpdate` | 每轮上下文重建 |
| `StreamPort.stream_llm` | `(state) -> AsyncIterator` | LLM 流式调用，写入 `state.llm_outcome` |
| `ExecutePort.execute_tools` | `(state, response, calls)` | 工具执行 + 技能分发 + 落树 |
| `ExecutePort.before_tool_call` | `(before_ctx) -> BeforeToolCallResult \| None` | 冻结签名 + 安全门 |
| `ExecutePort.after_tool_call` | `(after_ctx) -> AfterToolCallResult \| None` | 完成契约收敛提示 |
| `LoopConfig.should_continue` | `(state, response, *, event) -> Decision` | 续跑 / 终态唯一裁决 |
| `ExecutePort.persist_denied_turn` | `(state, response, blocked)` | 全拒回合落树 |
| `ExecutePort.persist_clarified_turn` | `(state, response, calls, ask_id, answer)` | HITL 回合落树 |
| `ExecutePort.check_hitl` | `(state, calls) -> HITLCheckResult` | AskUserQuestion 识别 |
| `ExecutePort.wait_for_clarification` | `(hitl) -> str \| None` | 等待用户作答（不落树，由 persist 统一落树） |
| `LoopConfig.get_steering_messages` | `() -> list[str]` | iteration 边界取 steering（可选） |

**Stage 模块划分**（`loop/`，各模块第一参数统一为 `rt: LoopRuntime`）：

| 模块 | 职责 |
|------|------|
| `agent_loop.py` | `run_loop` 纯控制流，不 import 任何 deps 子系统 |
| `runtime.py` | `LoopRuntime`（唯一 run 级容器）+ `build_runtime()` 原地装配 |
| `wiring.py` | `build_loop_config(rt)`：原地装配后把 stage 函数绑定到端口 |
| `terminal.py` | 幂等终态 `terminate`、`persist_snapshot_fn` / `mark_task_blocked` / `record_review_outcome`、HITL、steering |
| `continue_.py` | `should_continue`：统一续跑/终态决策 |
| `tools.py` | `gate_tool_call` / `after_tool_call` / `execute_tools` |
| `turn_prepare.py` | `prepare_next_turn`：每轮上下文重建 |
| `stream.py` | `stream_llm`：LLM 调用 + usage 埋点 + context_overflow 恢复 |

**核心数据流：**

```
prepare_next_turn
       → stream_llm
       → should_continue(preflight)
       → before_tool_call
       → execute_tools
       → after_tool_call
       → should_continue(post-turn)
```

**轮次重启机制：** 单层 `while True` 循环，通过 `TurnUpdate.restart` 和 `continue` 实现轮次重启，而非嵌套循环。

**回调注入点详解：**

| 循环阶段 | 回调注入点 | 说明 |
|---------|-----------|------|
| 上下文准备 | `prepare_next_turn` | PreRequestPipeline 9 步管道 + 压缩重启；预算/上下文指令在 `stream_llm` 内以 `directives.render` 追加进 system，`state.pending_messages`（工具循环指导等）在此合并进 override 的 appended_messages |
| LLM 流式 | `stream_llm` | 流式调用 LLM，收集 usage；入口自增 `steps_spent`，按 STREAM 相位评估预算并注入 system 指令 |
| 预检 | `should_continue` (pre) | abort / 工具循环（预算经 `CompletionKernel` 内的 `BudgetPolicy` 统一裁决）检查 |
| 工具执行前 | `before_tool_call` | 冻结工具签名 + pre-tool hooks 拦截（PRE_TOOL hooks 在 dispatch 层逐调用派发） |
| 工具执行 | `execute_tools` | 工具执行 + Skill dispatch |
| 工具执行后 | `after_tool_call` | 完成契约机械核验；无缺口时注入一次收尾提示（POST_TOOL hooks 在 dispatch 层逐调用派发） |
| 轮次后检 | `should_continue` (post) | 工具循环 / 所有工具被拒 / abort 检查；终态交由 `CompletionKernel` 唯一裁决 |

**AgentCallbacks**（`schema/agent/callbacks.py`）将分散在 `AgentRunnerDeps` 上的行为回调收敛为单一 dataclass：

```python
@dataclass(slots=True)
class AgentCallbacks:
    on_compaction_node: Callable[..., None] | None = None
    on_mcp_death: Callable[[str], Awaitable[None]] | None = None
    on_subagent_progress: Callable[[Any], Awaitable[None]] | None = None
```

| 回调 | 职责 | 调用时机 | 返回值 |
|------|------|---------|--------|
| `on_compaction_node` | 通知压缩节点产生 | 压缩完成后 | `None`（同步） |
| `on_mcp_death` | 处理 MCP 服务器断连 | MCP 连接死亡时 | `Awaitable[None]` |
| `on_subagent_progress` | 转发子代理进度 | 子代理执行期间 | `Awaitable[None]` |

约束：所有回调均可为 `None`（循环引擎调用前必须检查）；回调中不得抛出未处理异常；异步回调应有超时保护。

**端口绑定**：`wiring.build_loop_config(rt)` 是唯一知道子系统存在的地方。`run_loop()` 不直接 import HookDispatcher 或完成控制子系统，所有行为通过 `LoopConfig` 的端口注入，确保循环骨架纯化、子系统可独立替换、测试友好。`LoopRuntime` 是单次 run 的**唯一状态容器**，字段按「入参 / run 级状态 / 装配产物 / 可变标志」四组组织，无运行期行为。

### 2. Runner 入口 (`loop/runner.py`)

**核心函数：`run_agent_stream()`**（约 130 行）

只保留三段职责：

1. `RunPreparer.prepare()` 判定启动路径，返回 `EarlyExit | LoopRuntime`
2. 正常路径：`build_loop_config(rt)` 装配 → 构建 `RunLoopState` → `run_loop()` → 回填 run 级结果
3. `finally` 统一调用 `run_teardown(rt)`

Session 初始化、TaskSpec 构建、Hook dispatch、ToolContext 构造、Recovery 模式与确认流程由 `loop/preparer.py` 承担；遥测、skill 清理、ownership 释放与 SESSION_END 通知由 `loop/teardown.py` 承担。

### 3. LLM 流式管道 (`dispatch/pipeline.py`)

**核心函数：`call_llm_stream_with_outcome()`**

基于 `_OutcomeHolder` 模式，四种结果类型：

| 类型 | 语义 |
|------|------|
| `LLMStreamResult` | 正常流式输出 |
| `LLMStreamError` | 错误（含 retry 逻辑） |
| `LLMStreamRetry` | 需要重试 |
| `LLMStreamNoResponse` | 无响应 |

流式事件类型：`TextChunk`（即时正文推送，零缓冲）、`ReasoningChunk`、`HeartbeatEvent`、`IterationBoundary`（迭代切段信号）、`ToolCallStart`/`ToolCallEnd`、`Done`（仅终态信号与 usage/message id）、`ErrorEvent`（含可选 `review_decision_id`；类型定义来自 `schema/content/streaming.py`）

错误处理策略：
- `AgentTimeoutError` / idle timeout → retry
- `AgentAbortedError` → 终止
- `LLMError` → 按 `rate_limit` / `server_error` / `connection_error` 分类处理

> `AgentTimeoutError`、`AgentAbortedError` 定义于 `schema/shared/exceptions.py`；`LLMError` 定义于 `schema/llm/errors.py`

### 4. 工具执行编排 (`dispatch/execution.py`)

核心编排流程：

```
execute_tool_calls_for_turn()
    → parse_tool_calls()
    → postprocess_tool_results()
    → project_tool_result_entries()
    → persist_projected_tool_result_entries()
```

子代理调度不在本层：`sub_agent` 工具是普通内置工具（`engine/subagent/tool.py`），由 `SubAgentTool.execute()` 自己完成深度校验 → 目标解析 → sync/parallel/background 分发。

**Error Fatigue 机制：** 连续 3 次相同错误注入 critic advisory，避免无限重试。

### 5. StreamingExecutor (`dispatch/streaming_executor.py`)

并发执行模型：

| 工具类型 | 并发策略 | 实现 |
|----------|---------|------|
| safe_tools（只读） | 并行 | Semaphore（默认并发 10） |
| non_safe_tools | 串行 | FIFO Lock |

并发安全性判断优先级（`_resolve_is_concurrency_safe()`）：
1. `tool.is_concurrency_safe` 显式声明
2. `side_effect=False` 推断
3. 默认 `False`（安全优先）

### 6. 终态副作用与任务阻断 (`loop/terminal.py`)

终态收敛只做副作用、不做裁决，全部集中在 `terminal.py`：

| 函数 | 职责 |
|------|------|
| `persist_snapshot_fn(rt)` | 持久化当前 `RunSnapshot` |
| `mark_task_blocked(rt, reason)` | 通过 `task_persistence` 提交 `task.block` 变更 |
| `record_review_outcome(rt, record)` | 审查遥测（只度量，不计数） |

结构性仲裁 `evaluate_task_mutation()` 与 `MutationDecision` 位于 `execution/state/task_persistence.py`，与任务变更的持久化同域。

**终态裁决不在本模块**：run 级终态唯一出口是 `control/kernel.py` 的 `CompletionKernel.decide()`；`terminal.terminate()` 只负责收敛副作用（写 `rt.terminated_by`、关闭孤儿工具调用、阻断任务、持久化快照）。

### 7. 核心类型 (`loop/types.py`)

| 类型 | 作用 |
|------|------|
| `RunLoopState` | 跨迭代可变状态（累加计数器、消息队列通道、状态机对象、语义演化对象）；run_loop 以扁平名访问，底部 property 是唯一扁平访问层 |
| `LoopConfig` | 端口配置：`PreparePort` / `StreamPort` / `ExecutePort` + `should_continue` + 可选 `get_steering_messages` |
| `LoopRuntime` | 唯一 run 级状态容器（`runtime.py`）：入参 / run 级状态 / 装配产物 / 可变标志；`build_runtime()` 原地填充并返回同一对象 |
| `BeforeToolCallContext/Result` | 前检上下文（`tool_call` / `args` / `state`）与结果（`block` / `reason`） |
| `AfterToolCallContext/Result` | 后检上下文（`tool_calls` / `state`）与结果（`inject_messages`） |
| `TurnUpdate` | 轮次更新（含 `restart` 标志与 `pending_messages`） |
| `HITLCheckResult` | 人机交互检查结果 |
| `LoopTiming` | 单 iteration 时序统计（`pre_request_pipeline_ms` / `llm_stream_ms` / `tool_execution_ms` / `total_iteration_ms`） |

### 8. RunState & StateMachine (`checkpoint/`)

**`RunState`** 核心运行状态模型（`models.py`）：
- `session_id`, `run_id`, `iteration`
- `retry_state`, `recovery_state`, `loop_state`（run 墙钟起点与步数/工具消耗、工具收尾轮）
- `InvokedSkillState`, `ResumeBoundary`
- `RequestAssemblySnapshot`, `SystemPromptSectionState`

**持久化版本与授权状态**：
- `RunSnapshot` 当前版本为 **16**；显式旧版本/缺必填字段的快照直接拒绝，不做旧会话迁移。`CompletionSnapshot` 持久化完整 `Criterion`（含 `scope/verifier`）、契约来源、修订号、一次性 `repair_used` 与后台 job 的 `job_id/run_id/session_id/status/notified`；同 task 才恢复完成契约，同 run 才恢复 job 对账，running job 恢复为 unknown。`TurnState` 当前为 `turn_state.v5`，`canonical_decision.v3` 与 `capability_decision_bundle.v3` 分别标识治理决策和能力快照；嵌套状态及未知字段同样拒绝，缺省版本仅用于新对象默认构造，旧状态不静默重置。
- `TurnState.discovered_tool_ledger` 在工具结果压缩前合账；`replacement_state` 只通过 `freeze_replacement` 记录 seen 与冻结文本。每轮准备后的完整 turn state 回写 snapshot 与 `ToolContext`。
- 每轮治理后的 canonical `callable_tools` 是执行授权唯一快照。主循环 gate、HITL、preflight、sub-agent 桶、StreamingExecutor 与子代理执行均在 validate/execute 前复核；子代理不继承父级授权快照或 discovery 账本。
- `TaskSpec` 是任务输入的唯一持久位置，保存 `attachment_refs[{path,sha256}]`、`designated_skills` 与可选 `review_contract`；当前消息的 `ref_id` 不持久化，`RunSnapshot` 不另存任务输入副本。`RunRequest.review_contract` 是 preparer 构建/校验 TaskSpec 的启动期暂存值；运行时准则与 outbox 写门控读取 `CompletionState.review_contract`，提交工具可使用 `ToolContext.task_spec.review_contract`，但它与 completion state 同时存在且不一致时直接拒绝。`CompletionKernel.ensure_base_contract()` 每次都将 TaskSpec 基础准则与恢复状态合并，而非 resolved 后立即返回；状态对象本身不依赖 reviewer。`CompletionState.repair_used` 是每个 run 仅一次修复机会的持久布尔状态，不是可配置额度；同 task/run 恢复后不得重置，再次停手进入最终收尾。`ToolContext.completion_reviewer` 由主 loop 装配，供主入口专用提交工具合并物理路径别名；子 loop 不使用该字段。恢复、确认与接管按 `active_context.task_id` 精确读取同一任务的严格 spec，缺失、task 冲突或损坏均 fail-closed；附件在模型与工具执行前重新做词法/no-follow、存在性、SHA 和工作区边界校验，分别报告 `attachment_missing`、`attachment_changed`、`attachment_unsafe`。拒绝确认只关闭旧任务，不读取原件或重建附件授权。
- 完成门禁不再从自然语言猜测 `declared_targets`，也不把读取、审查或修改的输入自动变成必须重写的交付物。`artifact_set` 技能合同只消费 outbox 增量；`present_files` 与专用提交工具追加的 `exact_file` 是明确交付要求，只校验存在、非空及明确请求的格式/模板验收，允许展示既有文件。exact 义务在初始构建、动态追加和评审时按同一 `_physical_path` 身份合并绝对路径/会话虚拟路径别名，跨 session 与无效路径不合并、不丢弃；artifact_set glob 不做物理文件去重。模板回执按 task/session/run、最终物理路径和内容 SHA-256 匹配；普通恢复例外只放宽写入证据的 run 限制，不放宽模板回执。`discussion-sheet-v1` 还要求 `status=passed`、真实单页结果和完整必需 checks，并在评审时确认 LibreOffice 可执行；其他未定义语义检查清单的 verifier 不会凭任意 checks 通过。
- 最终答复先经 `complete_no_tool_turn()` 落树并执行 context finalizer，成功后才调用 `finalize_completion_core()` 提交 `task.complete`；答复持久化失败不会产生 completed。步数接近上限或工具调用进入 `converge_tools` 阈值时，预算 advisory 提供真实剩余工具调用数；final turn 仍以 imperative 指令压制其他 advisory。预算耗尽/后台写入未决时的阶段答复只汇总当前 task/run 的工具计数、实际产物、最近评审 gaps，以及当前 run/session（含子 session）的未确认 write jobs，不复制长工具流水或其他 run 的 job。
- `CompletionState.jobs` 是 detached bash job 的唯一完成状态，`BashTool` detach 时直接登记当前 run/session，父子 loop 共享同一引用。异步 `reconcile_jobs()` 在 `should_continue` 的预处理阶段执行，同步 `CompletionKernel.decide()` 不查询 runtime；预算不允许 I/O 时完全不查询。running/unknown 的 write job 独立阻断 `complete_verified`，running 不消耗 repair；只匹配相同 `run_id` 的当前 root session 及其 `#sub:` 后代，空归属或无关 session 不参与阻断。read job 不阻断。运行时状态块只在状态变化且尚未确认时注入，持久化引用不视为用户已读。

**`RunStateMachine`**（`state_machine.py`）封装 RunState 操作：
- `retry_counts_view()` — 重试计数视图
- `record_retry()` — 记录重试
- `load_tool_loop_state()` — 加载工具循环状态
- `update_tool_loop_state()` — 写回工具循环状态

### 9. 子代理调度（`engine/subagent/`，非本目录）

`execution/` 不持有 handoff 子系统。子代理派发是普通内置工具 `sub_agent`（`engine/subagent/tool.py`）：

- 调用方提供 `agents[]`（1–8 个）+ `execution_mode`（`sync` / `parallel`）+ 可选 `dispatch_mode=background`。
- 深度闸门：`context.subagent_depth >= settings.max_depth` 直接拒绝，子代理不能再创建子代理。
- 团队闸门：团队成员（`scope.member`）派发他人返回 `TEAM_SPAWN_BY_MEMBER`。
- 契约细节见 [09-subagent.md](09-subagent.md)。

### 10. 工具循环策略 (`dispatch/call_handling.py`)

**`evaluate_tool_loop_policies()`** 检查项：

| 策略 | 检测逻辑 |
|------|---------|
| per-tool max uses | 单工具调用次数上限 |
| 重复签名检测 | 相同工具+相同参数 |
| Error fatigue | 连续错误次数 |
| Search-loop detection | 双条件：调用次数 + 输出字符占比 |
| Same-target re-read (Check 5) | 同目标累计读取 ≥ `same_target_read_warn_at`（默认 4）且该目标零写入 → advisory |
| doom-loop 三级阶梯 | 连续相同工具签名 → soft-warn → 纠偏注入（after_tool_call 节流后）→ freeze（只冻结调用，不终止；终态由 CompletionKernel 裁决） |
| 有界循环检测 (Check 2b) | 签名窗口满且独特组合 ≤ 2 的交替打转 → warn（只产嫌疑信号） |
| 失败归因分流 | external 失败（MCP 传输/业务错误、sub-agent 整体失败）不进签名窗口、不计连错，只累计 external 计数 |
| 交付观测 | 有**命名** write 类工具（write/edit 等；bash 整体排除，避免把计算 stdout 的小结果误判为交付）成功执行时，追加进 `delivery_events` 累积台账，不用一次性布尔代替历史证据 |

**核心类型：** `ParsedToolCall`、`ToolLoopOutcome`

**doom-loop 阶梯行为（`doom_loop_threshold` 配置，默认 3）：**

| 阶段 | 条件 | 行为 |
|------|------|------|
| 软告警 | streak == `repeated_tool_signature_threshold` | 注入 legacy 告警 guidance |
| 纠偏注入 | `warn_at` < streak < `absolute_max` | 注入中文纠偏 guidance（action=warn，主循环 continue，调用方 after_tool_call 节流后回流） |
| 冻结 | streak >= `absolute_max`（2×threshold） | action=freeze：注册冻结签名，下一回合 before_tool_call 起 block；模型无视冻结重试达 `escalate_above` → 置 `frozen_call_defied` 嫌疑标志 |

**Check 5 同目标重复读取：**

Check 2 的指纹是「同调用 + 逐字节同结果」，对「同文件不同区间」重读天然失效（每次区间/字节都不同 = 机械层面的新信息）——模型可能 26 轮反复 `sed`/`cat` 同一区间而 L1 全过，直到 L2 评审连击才熔断。

- **计数**：`record_target_observations`（after_tool_call，覆盖本轮全部工具调用；`record_tool_call_observation` 只看首个调用）维护 `ToolLoopState.target_read_counts` / `target_write_counts`。读/写由**结果规模**判别（≥ `_READ_MIN_RESULT_CHARS`=500 字符 = 读取；write 类工具的小结果 = 写入），不解析 shell 语义；bash 多路径等歧义调用不计（宁缺勿错）。
- **触发**：当前调用目标累计读取 ≥ K 且零写入（读后编辑再读是合法模式，写计数即排除）→ `action="warn"` 定向 advisory。**不冻结**——读取是任务刚需（Check 4 能冻 search 是因为搜索可弃）。预警后每 3 次重读再提醒（K 及 K+3、K+6…），无额外状态。
- **配套**：streak=2 注入文案点名重叠重读、提醒执行计划；读取直方图（`build_read_histogram`，top-3）进入评审提示，供停滞判断使用。
- **搜索类工具归 Check 4**（query 目标重复计价在那边），Check 5 显式跳过避免双重预警。

**终态裁决（CompletionKernel）：** 机械层（Check 1-5、冻结阶梯）与 L2 进展评审只产 warn/freeze 引导与**纠偏**信号（偏离只回流纠偏指引，不掐断）；run 级终态**唯一出口**是 `engine/execution/control/kernel.py` 的 `CompletionKernel.decide()`，由 `execution/state/governance.py` 调用。`should_continue` 的 preflight / all_blocked / post 三个站点均只把事件交给内核裁决，不各自 terminate。

**`CompletionKernel.decide(event)` 裁决顺序（首个命中返回）：**

| 顺序 | 条件 | 裁决 |
|------|------|------|
| 1 预算硬上限 | `BudgetPolicy`：步数 / 工具调用 / 墙钟耗尽（DECIDE 相位；工具耗尽让位给 prepare 安排的收尾轮）。`LoopState.started_at` 使用 epoch 秒并在同 run 恢复时保留，`started_at + hard_s` 是唯一绝对截止；`ToolContext.run_deadline_at` 只向子代理和工具分发传播剩余上限，不另建倒计时 | `TERMINATE` |
| 2 非模型停止 | preflight / post 正常推进；`all_blocked` 且恢复额度未尽 | `PROCEED` / `RESTART` |
| 3 全拒熔断 | `all_blocked` 且恢复链耗尽 | `TERMINATE`（全拒不可自愈） |
| 4 成员等待/阻塞 | 最新 accepted handoff 的等待未声明非空 `affected_outputs`，即无法证明只影响局部输出时，失败关闭为全局等待 | `TERMINATE(needs_user_input / blocked_member)`；已声明局部范围的等待只进入 manifest gaps，不阻断其他可推进输出。persistent 成员按稳定 `agent_id` 跨 task 取最新，one-shot 按独立 task/run，避免并行同角色互相清除 |
| 5 未确认后台写入 | 有显式交付契约、`event.is_stop`，且当前 run 的 root 或 `root#sub:` 后代会话存在 running/unknown 写入作业 | `TERMINATE(blocked_background_job)`；其他 run/无关 session 的遗留作业不劫持本次任务，post 仍允许继续对账 |
| 6 无完成契约 | `contract is None` 且无上述成员等待/阻塞；后台 job 只在状态/阶段答复中披露，不单独给普通问答新增产物门禁 | `COMPLETE(complete_open)` |
| 7 申报阻塞 | `declares_blocked` 且评审未通过 | 已有修复尝试或已产生交付物 → `TERMINATE`；否则 `REPAIR`（计入一次修复） |
| 8 评审通过 | 交付契约满足 | `COMPLETE` |
| 9 评审未通过 | 所有 criterion 均为 required；`unmet` 与 `unverifiable` 都不是通过。修复额度未耗尽 → `REPAIR`，耗尽 → `TERMINATE(blocked_no_progress)`，不存在 advisory 二次放行 |

> 机械层与纠偏层的诊断信号（`frozen_call_defied` / `cycling_loop_streak` / `consecutive_errors` / 停滞连击）只作为**纠偏输入**，由 `after_tool_call` 节流后注入 guidance 回流执行内层；它们**不进入**终止判定。

**`DeliveryManifest`（事实交付投影，不是第二套门禁）：** `execution/control/delivery_manifest.py` 在每次 `build_review_record()` 时，按当前 `task_id + request_id + session_id` 从 `EvidenceRecord` 构建清单，并随 `ReviewDecisionRecord.delivery_manifest` 持久化。`requested_items` 只来自当前显式 `CompletionContract`；`selected_members` 只来自真实 `sub_agent/subagent_control` 的 `delivery_facts`（该投影必须随 `EvidenceRecord` 持久化）；`final_artifact_refs` 同时收集 root 与 child 已验证/写入路径；`source_evidence_ids` 指向本 run 的来源证据。未执行的可选成员不会被列为缺员；完整团队报告的必需输出由外部交付规格按 agent/stage 的 `required_outputs` 和真实 execution/submission/artifact 判定，通用内核不硬编码法律领域名单。

整体取值为 `needs_input | blocked | partial | complete_verified | open`。真实 handoff 的 `needs_user_input` 或 blocked 优先于文件契约通过；成员当前执行单元的 rejected、未提交、缺件、partial reason 或显式评审缺口使其成为 partial；历史派发的产物与来源仍保留，但旧拒绝/旧追问不会对最新状态做永久 OR。只有无上述信号且显式机械契约全部通过、内核未作出 `TERMINATE` 时才是 `complete_verified`；`COMPLETE` 以及契约已通过、等待最终答复的 `PROCEED/contract_satisfied_waiting_final` 均可保留该状态。预算等提前 `TERMINATE` 记为 `partial`，对应 review verdict 为 `terminated`（成员等待等阻断码为 `blocked`），不会伪装成完成；`terminal_reason` 只记录实际 `TERMINATE` 码，不记录普通 PROCEED 原因。没有显式契约时为 `open`；只有不存在 accepted/control 成员等待或阻塞的普通问答才按无契约规则 `COMPLETE(complete_open)`，不新增“必须交报告/全员到齐”或“后台必须无 job”的门禁；有交付契约时，当前 run 的未确认写入仍会阻断最终完成。post 工具回合若由内核终止，会先尝试持久化本次评审记录与 manifest；审计持久化失败只记录日志，不跳过统一终态清理。来源覆盖警告保留在 `gaps`，但不把已通过的文件项改判为法律质量合格。

当前边界：自然语言中的“写一份报告”尚未在所有入口自动结构化为 `TaskSpec.review_contract`，因此未声明的报告要求不会被猜测成硬门禁；清单已进入评审记录与 Lead 摘要，终端用户侧统一的“完成/部分完成/缺材料/阻塞”展示仍需接入。机械文件核验和来源取回均不证明法律论证、相关性、风险分级或结论正确。

**失败归因（`ToolResult.error_origin`）：** MCP 传输/业务错误（adapter）与 sub-agent 整体失败（subagent/tool.py）打标 `external`；内置工具错误经 `tool_runtime.error_result(error_origin="internal")` 显式 internal；未打标按 internal 保守处理。external 失败不进 `recent_tool_signatures`（Check 2/2b 无信号）、不计 `consecutive_errors`（Check 3 只管 internal），只累计 `consecutive_external_errors` / `consecutive_external_same_signature` 供纠偏层区分「换源对抗中」与「死磕单一挂掉源」——科研数据源（CNKI 等）连续失败的合法重试不被误杀。

### 11. PreRequestPipeline (`query/pre_request_pipeline.py`)

功能性管道构建 LLM 请求，不修改 tree 或全局状态。
核心类型：`PreparedTurn`

### 12. 系统提示装配 (`request/`)

每轮请求的 system prompt 由 `request/system_prompt.py` 的两个入口拼出：`build_frozen_prefix()` 产出**静态壳**，`build_per_turn_suffix()` 产出**每轮 suffix**，再由 `loop/_turn_helpers.build_turn_context_layout()` 与动态块合并。静态壳按 cache key 复用——`_static_context_types.py` 的 `ShellCacheKey` **18 元组**（workspace/生效模型/可见工具集/技能与子代理目录指纹 + `identity_digest`/`preferences_digest`/`bootstrap_digest`/`expert_positioning_digest` 等），会话级 LRU（`MAX_STATIC_ENTRIES=64`）；壳外的记忆、会话状态、运行时状态每轮重建。段集合由 `PromptMode`（`none` / `expert-member` / `expert-lead` / `subagent`，`engine/experts/scope.py` 的 `resolve_prompt_mode` 由 Scope/会话派生）唯一决定，禁止工具名字符串探测。

**静态壳：最多 13 段（默认 12 段 + 可选专家人格段），顺序即拼接顺序；可剔尾部的物理逆序即撤除序**

| # | section | 构造者 | 可截断 | priority | 撤除序 |
|---|---------|--------|--------|----------|--------|
| 1 | `role` | `build_identity_text()` + `build_preferences_text()` | 否 | critical | — |
| 2 | `principles` | 常量 `_PRINCIPLES_BODY` | 否 | critical | — |
| 3 | `rich_output` | 常量 `_RICH_OUTPUT_BODY` | 否 | critical | — |
| 4 | `data_safety` | 常量 `_SENSITIVE_DATA_SAFETY`，恒注入 | 否 | critical | — |
| 5 | `expert` | `_wrap_xml("expert_persona", inputs.expert_persona)`，无专家时整段缺失 | 否 | critical | — |
| 6 | `delegation` | `delegation_section()`，仅 PromptMode `none`/`expert-lead` 且子代理目录非空 | 否 | high | — |
| 7 | `expert_discovery` | `_build_expert_discovery` 常量，仅 mode=none 且 `<experts>` 目录非空 | 否 | critical | — |
| 8 | `workspace` | `workspace_section()`，仅当有 `workspace_path` | 否 | high | — |
| 9 | `tools` | `tooling_section()`，按实际工具面裁剪路由条款 | 否 | high | — |
| 10 | `workspace_env` | `workspace_env_section()`，bash 在工具面时 | 是 | high | 4（最后撤） |
| 11 | `reference_sources` | 常量 `_REFERENCE_SOURCES_GUIDE` | 是 | high | 3 |
| 12 | `catalogs` | `experts_section` + `skills_section` + `subagents_section`（同嵌于 `<catalogs>`） | 是 | high | 2 |
| 13 | `bootstrap` | 项目约定（如 `AGENTS.md`），可空 | 是 | high | 1（最先撤） |

**两条位置约束**（`test_frozen_prompt_contract` 钉住）：不可剔段前缀连续、`truncatable=True` 段尾部连续——壳段裁剪只从尾部整段丢（保字节前缀），不可剔段之后的可剔段不会被越过；撤除序 = 可剔段物理逆序（bootstrap 最先撤、workspace_env 最后撤），不另设排名元数据（`tier`/`layer` 实体不存在，`PromptSectionSpec` 仅 `name/text/zone/truncatable/cacheable/priority`）。缓存断点不再依赖段序语义（见「缓存与段状态」）。

`role` 与 `expert` 是两个独立段：通用身份不因选择专家而改写，专家人格也不拼进 `<role>`。空文本的段由 `_section()` 返回 `None` 后整段缺失，因此 `delegation` / `workspace` / `catalogs` / `bootstrap` 常为空。expert-member 模式下 `<experts>` / `<expert_discovery>` / `<skills>` 整块省略（`catalogs` 段随之缺失）；`<subagents>` 与 `delegation` 仅 `none` / `expert-lead` 渲染。L1 记忆索引已移出静态壳，避免缓存命中冻结记忆。两模式完整渲染样例可用临时脚本构造 `PromptInputs` 调 `build_frozen_prompt_sections` 重新生成（历史上有《system_prompt 重构后预期输出》golden 文档，已归档删除）。已删机制（不再存在）：`ROLE_OVERRIDE` 常量、`expert_fragments.py` 旧模板、0.5w 人格清空阈值、相邻段合并断点、`tier`/`layer` 实体、`search_experts` 工具。

**每轮 suffix：最多 4 段**

| # | section | 触发条件 | 可截断 |
|---|---------|----------|--------|
| 1 | `hooks_prepend` | hook 返回 prepend | 是 |
| 2 | `l1_snapshot` | L1 索引非空，按 `L1_SNAPSHOT_TOKEN_CAP = 650` token 截断 | 是 |
| 3 | `hooks_append` | hook 返回 append | 是 |
| 4 | `runtime_context` | 恒出（时间行必有） | 否 |

核心提示词不承载业务领域规则。专家人格、专家技能和用户激活的业务能力只在对应专家或技能生效时进入上下文；`domain_advisory` 不是全局固定段。

`runtime_context` 内部按固定子标签拼接：`<system_time>` / `<time_rule>` → `<active_skill>` / `<skill_status>` / `<allowed_tools>` → `<task_spec>`（goal / preflight / constraints）→ 多条 `<strategy>`。

**动态块**

`assemble()` 产出的动态块按序进入布局：`memory_facts`、`memory_procedures`、`memory_archives`、`session_state`、`history_compaction`（占位符，摘要由打包阶段渲染）、`runtime_goal_status` / `runtime_follow_up_attention`；布局阶段再追加 `attachment_guidance`、`extra_system`、`fact_sheet`。

**缓存与段状态**

静态段 `cacheable=True`；每段独立成一个缓存段（**不与相邻段合并**）。缓存断点按「自上一断点**累计** ≥ `MIN_CACHE_TOKENS=1024` 才在该段末打 `cache_control`、打点后重新计数」动态落点（**不锚段边界**），静态上限 `MAX_CACHE_BREAKPOINTS=2`，与会话尾断点（`inject_cache_control_breakpoints`，自带上限 2）共享请求级 4 硬限。动态段通常 `cacheable=False`，会作为尾部内容打包。`SystemPromptSectionState.cache_break_sections` 记录静态和动态记录中 `cacheable=False` 的段名，用于快照与运行终结收敛；实际断点由打包时的累计段长和模型族决定（`describe_strategy` 观测 `cache_breakpoint_count` / `breakpoint_increment_tokens` / `breakpoint_prefix_tokens`）。

**占位符与变量替换**

| 语法 | 作用域 | 缺失 / 特殊行为 |
|------|--------|-----------------|
| `${NAME}`（可含点号） | 专家包内容：技能正文（激活时延迟替换）、hook 命令、command 正文；`PLUGIN.md` 原文注入、不做替换 | 值为 `None` 或键不存在时**保留字面量**；单次替换、不回扫，防止递归 |
| `{ratio:.0%}` | 仅预算警告文本（`compression/prompts/budget_warning.md`） | 模板损坏回落内置警告 |
| `$PRISMCLAW_WORKSPACE` / `$PRISMCLAW_OUTBOX_DIR` / `$PRISMCLAW_UPLOADS_DIR` | 不是引擎替换，而是写给模型看的 bash 环境变量契约 | 仅在 `workspace_path` 与 `session_id` 同时存在时输出 |

结论：没有 Jinja / `{{ }}` 模板；系统提示正文不做占位符替换，所有变量由 Python 函数拼接；`${...}` 只处理 4 个路径变量（`PRISMCLAW_PLUGIN_ROOT` / `PRISMCLAW_PLUGIN_DATA` / `PRISMCLAW_USER_HOME` / `SKILL_DIR`）。

**本轮附件引用目录**：`route_attachments_for_turn()` 合并上传与 `@文件`，按工作区根相对词法路径生成 `AttachmentRef`（仅 `ref_id/path`，`name` 由路径派生），经 `RunPreparer` 注入 `ToolContext.attachment_refs`。canonical `resolve()` 仅用于边界检查与同文件去重，不覆盖原始词法路径，因此审查可在读取前拒绝符号链接。当前会话工具路径由 `attachment_tool_path()` 派生为 `inbox/...`；项目文件加 `project/`；跨会话保留 `sessions/<sid>/...`。根 `.refs/` 与 `inbox/.refs/` 是显式只读引用区，不是固定目录布局；提示只列出本轮真实引用，不让模型主动探测。`submit_document_review` 只接受本轮 `source_ref`，不接受 `source_name`、文件名或路径回退。

**失败与降级**

| 故障 | 行为 | 阻断本轮 |
|------|------|---------|
| `IDENTITY.md` / `PREFERENCES.md` 缺失或为空 | 空串，`role` 段仍出，仅告警一次 | 否 |
| 用户档案超 4000 字符 | `_PROFILE_MAX_CHARS` 硬截断并追加 `…` | 否 |
| 任一 section 构造抛异常 | 无 try/except，异常上抛为准备失败 | 是 |
| hook `before_prompt_build` 抛异常 | 记日志后跳过该 hook，其余继续 | 否 |
| bootstrap 读取失败 | 跳过 `bootstrap` 段 | 否 |
| 专家人格读取失败 | 人格空串 + `EXPERT_UNAVAILABLE` | 否 |
| 人格超不可剔核预算（`s_budget` = zone 档位比例 × 窗口：0.20/0.25/0.30，几何见 [07](07-context-compression.md)） | 两遍实测后按剩余空间降级（`available = s_budget −（core_cost − persona 本体）`，core_cost = 不可剔核段合计、含包裹开销；可剔尾部不与人格竞争）：余量 ≥200t 走 `_truncate_persona_layered` 分层截断（示例/背景/附录类块先撤，保角色头 + 交付/工具规则；仍超退化 `truncate_by_tokens` 保头）；<200t 清零并置 `_EXPERT_PERSONA_DEGRADED` 占位（`<expert_persona>` 段仍渲染、声明人格已省略）；两分支均发 `EXPERT_PROMPT_TRUNCATED` 事件（**替代**旧「超窗即整段置空」事件），不改 header | 否 |
| 非截断段超预算 | 保留全部内容，只记 `still_over_budget_non_truncatable` 审计事件 | 否 |

**已知边界与后续增强**

- **壳缓存 key 未分层**：`ShellCacheKey` 为会话级 18 元组（仍含 `session_id` / `expert_persona_digest`），无专家 overlay、无跨会话内容寻址共享；`skill_catalog_fingerprint` / `subagent_catalog_fingerprint` 仍哈希**全量**目录 ids（作用域内哈希未做）。
- **tools 段未迁出 frozen**：per-turn 增量改道未做；工具面变化会使冻结文本自 tools 段起失效。
- **principles 委派字样未按 mode 条件渲染**：`delegation` 段已按 `PromptMode` 门控，principles 内「委派」措辞未条件化（单专家已禁委派、以自检清单替代）。
- **人格清零后工具面未降级**：清零后仍为受限 `EXPERT_MODE_TOOLS`（半残专家态风险残留）；`<expert_degraded>` 独立标签未做，占位文本渲染在 `<expert_persona>` 段内。
- **跨模式 provider 缓存命中受 wire 层 `tools` schema 变化制约**（Q3）：解耦暂缓，先埋点观测「专家切换频率 × miss 成本」。
- **几何硬锚测试跟改提醒**：`test_expert_prompt_context.py::test_persona_available_floor_boundary_200_vs_199` 用硬锚常量钉住 available=200 截断/199 清零边界；改动核段文案致壳几何漂移时，须按其 docstring 重测跟改。
- **已知取舍**：`_persona_block_is_droppable` 的标题锚定为子串匹配，标题含关键词的规则块（如「## 案例分析规则」）会被整块误撤；`<experts>` 目录 >12 包只记 `logger.warning`（不截断、非降级事件）。
- 缓存断点不锚段边界：按段名锚定断点的断言无效，观测看 `describe_strategy` 的 `cache_breakpoint_count` / `breakpoint_increment_tokens`。

预算常量、裁剪顺序与历史压缩算法见 [07-context-compression.md](07-context-compression.md)，此处只描述装配结构。

### 13. 无工具回合治理 (`state/governance.py`)

**`evaluate_no_tool_governance()`** — 当 Agent 一轮没有调用工具时的治理决策：

| 结果 | 含义 |
|------|------|
| `restart_turn` | 重启本轮 |
| `done` | 完成 |
| `await_confirmation` | 等待确认 |
| `repair` | 修复 |

### 14. CapabilityCatalogService (`capabilities/catalog.py`)

统一运行时目录，三类条目：
- `SkillCatalogEntry`
- `ToolCatalogEntry`
- `AgentCatalogEntry`

### 15. AgentHook 协议与 HookDispatcher (`engine/hooks/`)

**AgentHook Protocol** 定义 Agent 循环的 Hook 协议，由 `HookRegistry` 管理：

```python
@runtime_checkable
class AgentHook(Protocol):
    async def before_prompt_build(self, context: PromptBuildContext) -> PromptBuildResult | None: ...
    async def after_response(self, observation: ResponseObservation) -> None: ...
    async def before_compaction(self, context: CompactionContext) -> None: ...
    async def after_compaction(self, context: CompactionContext, result: CompactResult) -> None: ...
```

| Hook 方法 | 输入 | 返回值 | 职责 |
|-----------|------|--------|------|
| `before_prompt_build` | `PromptBuildContext`（session_id, workspace_id, agent_id, available_tools, prompt, extras） | `PromptBuildResult(prepend, append)` 或 `None` | prompt 构建前注入上下文：`prepend` 前置到系统提示，`append` 追加到末尾 |
| `after_response` | `ResponseObservation`（session_id, assistant_text, tool_calls） | `None` | 观测 LLM 响应，用于审计/统计 |
| `before_compaction` | `CompactionContext`（session_id, workspace_id, agent_id, tokens_before, message_count） | `None` | 压缩前通知 |
| `after_compaction` | `CompactionContext` + `CompactResult` | `None` | 压缩后通知 |

可选方法（通过 `getattr` 发现）：`on_run_start(session_id, control)`、`on_run_end(session_id, terminated_by)`

约束：`before_prompt_build` 返回 `None` 等同于不注入；`HookRegistry.collect_prompt_additions` 聚合所有 hook 的 prepend/append 用 `"\n\n"` 连接；单个 hook 异常不阻塞其他 hook。

**HookDispatcher** 提供更细粒度的事件分发，支持 14 种 `HookEvent`：

| 事件类别 | 事件 |
|---------|------|
| 会话生命周期 | `SESSION_START`, `SESSION_END`, `SETUP`, `STOP` |
| 用户输入 | `USER_PROMPT_SUBMIT` |
| 工具调用 | `PRE_TOOL`, `POST_TOOL`, `POST_TOOL_FAILURE` |
| 压缩 | `PRE_COMPACT`, `POST_COMPACT` |
| Subagent | `SUBAGENT_START`, `SUBAGENT_STOP` |
| 环境 | `FILE_CHANGED`, `CWD_CHANGED` |

调度语义：每个 handler 返回 `HookResult`，第一个 `blocking` 结果停止后续执行；`DENY`/`BLOCK` 拒绝工具调用；`ALLOW` 不覆盖审批门禁（只追加拒绝，从不移除）；默认超时 30 秒。

## 关键数据流

### 主循环数据流

```
用户消息
    ↓
run_agent_stream() → 构建 TaskSpec + RunLoopState
    ↓
run_loop() 循环：
    prepare_next_turn() → 准备轮次上下文（合并 pending_messages）
    stream_llm() → LLM 流式响应
    should_continue(preflight) → 预算 / abort 预检
    before_tool_call() → doom-loop 冻结 + Hook 拦截
    execute_tools() → StreamingExecutor 并发执行
    after_tool_call() → Hook 后处理 + 技能上下文修改
    should_continue(post-turn) → CompletionKernel 终态裁决
    ↓
TurnUpdate.restart → continue（轮次重启）
TurnUpdate.done → 循环结束
```

### Recovery 模式数据流

```
RunState.recovery_state → RunPreparer 构造 RecoveryPolicy(limit, chain)
    → CompletionKernel.decide() 预算 / 恢复熔断
    → LoopRuntime.recovery 供 stage 读取
```

## 对外接口

| 接口 | 函数/类 | 说明 |
|------|---------|------|
| 主入口 | `run_agent_stream()` | Agent 运行入口 |
| 循环骨架 | `run_loop()` | 纯控制流循环 |
| 端口绑定 | `wiring.build_loop_config(rt)` | 原地装配 LoopRuntime 并绑定端口 |
| 运行时装配 | `runtime.build_runtime(rt)` | 原地填充预算 / 完成内核 / 投影器 |
| LLM 调用 | `call_llm_stream_with_outcome()` | 流式 LLM 请求 |
| 工具执行 | `execute_tool_calls_for_turn()` | 工具调度入口 |
| 终态裁决 | `CompletionKernel.decide()` | run 级终态唯一出口 |
| 终态副作用 | `terminal.mark_task_blocked()` / `persist_snapshot_fn()` | 任务阻断与快照持久化 |
| 状态操作 | `RunStateMachine` | RunState CRUD |

## 依赖关系

```
execution/
  ├── loop/agent_loop.py → loop/types.py, loop/_loop_helpers.py,
  │                        control/kernel.py (LoopEvent), dispatch/pipeline.py
  ├── loop/wiring.py → loop/{turn_prepare,stream,tools,terminal,continue_}.py,
  │                    loop/runtime.py, loop/types.py
  ├── loop/runtime.py → control/{kernel,completion,artifacts}.py,
  │                     projection/project.py,
  │                     query/pre_request_pipeline.py
  ├── loop/continue_.py → control/{kernel,completion}.py, loop/terminal.py,
  │                       loop/_loop_helpers.py
  ├── loop/runner.py → loop/{preparer,wiring,teardown,types}.py,
  │                    loop/agent_loop.py
  ├── loop/deps.py → AgentRunnerDeps + 子容器（Dream/Expert/Persistence）
  ├── loop/tree_writer.py → loop/deps.py, loop/_bootstrap_helpers.py,
  │                         schema/session/types.py
  ├── loop/entry_runtime.py → loop/tree_writer.py, loop/deps.py
  ├── dispatch/pipeline.py → (LLM SDK)
  ├── dispatch/execution.py → dispatch/streaming_executor.py,
  │                           dispatch/call_handling.py
  ├── dispatch/streaming_executor.py → (concurrent.futures)
  ├── checkpoint/state_machine.py → checkpoint/models.py
  ├── query/pre_request_pipeline.py → (schema types)
  └── state/governance.py → (schema types)
```

**外部依赖（通过 callback 注入，非直接 import）：**
- `engine/security/gate/` — RuleGate / pre-tool hooks（通过 `before_tool_call` callback）
- `engine/hooks/` — HookRegistry / HookDispatcher（通过 `after_tool_call` callback）
- `engine/execution/skills/` — SkillRuntime（通过工具结果后处理）

**关键源码索引：**

| 概念 | 文件路径 |
|------|---------|
| AgentCallbacks | `schema/agent/callbacks.py` |
| AgentHook Protocol + HookRegistry + HookDispatcher | `engine/hooks/__init__.py` |
| AllowedToolsPolicy | `schema/agent/security.py` |
| Governance 链（9 Reducer） | `engine/toolkit/registry/governance.py` |
| sub_agent 工具 | `engine/subagent/tool.py` |
| Agent Loop 核心（仅 run_loop） | `engine/execution/loop/agent_loop.py` |
| 端口绑定 | `engine/execution/loop/wiring.py` |
| 运行时容器 | `engine/execution/loop/runtime.py` |
| 终态 / HITL / steering | `engine/execution/loop/terminal.py` |
| 续跑与终态裁决 | `engine/execution/loop/continue_.py` |
| 工具执行主流程 | `engine/execution/loop/tools.py` |
| 上下文重建 | `engine/execution/loop/turn_prepare.py` |
| LLM 流式调用 | `engine/execution/loop/stream.py` |
| 循环类型定义 | `engine/execution/loop/types.py` |

## 配置项

| 配置项 | 位置 | 默认值 | 说明 |
|--------|------|--------|------|
| `_resolve_is_concurrency_safe` | `streaming_executor.py` | — | 并发安全判定 |
| Semaphore 并发数 | `StreamingExecutor` | 10 | safe_tools 最大并发 |
| Error fatigue 阈值 | `call_handling.py` | 3 | 连续相同错误注入 advisory |
| Search-loop 条件 | `call_handling.py` | 双条件 | 调用次数 + 输出字符占比 |
| 用户档案字符上限 | `request/system_prompt.py` | 4000 | `_PROFILE_MAX_CHARS`，超出硬截断 |
| 包索引上限 | `request/system_prompt.py` | 5 | `_PACKAGE_LIST_LIMIT`，超出提示用检索 |
