# 09 — 子代理 (Subagent)

## 职责概述

子代理（Sub-agent）模块实现了多代理协作的核心运行机制。它负责：

- 从 `.md` 清单文件发现和注册子代理定义
- 构建子代理的初始消息上下文（零上下文：仅任务封套，不继承父会话历史）
- 执行子代理的 turn 循环，包括 LLM 调用、工具分发和进度上报
- 支持 sync 和 parallel 两种执行模式，以及 `dispatch_mode=background` 的后台派发
- 后台任务的进程内句柄映射、真实取消与终态投递
- 自动从工具调用历史中收集证据（EvidenceRef），并通过域注册的推断器扩展领域字段
- 管理并行任务的生命周期和 follow-up 通知

## 架构总览

**[查看交互式架构图](../diagrams/09-subagent.html)**

```
┌──────────────────────────────────────────────────────────────────┐
│                       SubAgent 三层架构                          │
│                                                                  │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │                   Definition 定义层                          │ │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────────────┐          │ │
│  │  │ Manifest │  │  Parser  │  │    Registry      │          │ │
│  │  │ (模型)   │  │(md→YAML) │  │ (BFS扫描+诊断)   │          │ │
│  │  └──────────┘  └────┬─────┘  └────────┬─────────┘          │ │
│  └─────────────────────────┼──────────────┼────────────────────┘ │
│                            │              │                      │
│                            ▼              ▼                      │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │                     Core 核心执行层                          │ │
│  │  ┌────────────────────────┐  ┌────────────────────────┐    │ │
│  │  │   AgentInstance        │  │   SubAgentExecutor     │    │ │
│  │  │ ┌──────────────────┐   │  │     (生产级门面)       │    │ │
│  │  │ │  LifecycleMixin  │   │  └───────────┬────────────┘    │ │
│  │  │ ├──────────────────┤   │              │                  │ │
│  │  │ │  ContextMixin    │   │  ┌───────────┴────────────┐    │ │
│  │  │ ├──────────────────┤   │  │      Contract          │    │ │
│  │  │ │  LoopMixin       │   │  │ (快照/封套/交接渲染)   │    │ │
│  │  │ └──────────────────┘   │  └────────────────────────┘    │ │
│  │  └────────────────────────┘                                │ │
│  └──────────────────────────────┬──────────────────────────────┘ │
│                                 │                                │
│                                 ▼                                │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │                    Runtime 运行时层                          │ │
│  │  ┌────────────────────┐  ┌────────────────────┐            │ │
│  │  │  ParallelTask      │  │   Follow-up        │            │ │
│  │  │  (Record+Store)    │  │ (快照+通知渲染)     │            │ │
│  │  └────────────────────┘  └────────────────────┘            │ │
│  └─────────────────────────────────────────────────────────────┘ │
│                                                                  │
│  ┌──────────────────────┐  ┌──────────────────────────────────┐ │
│  │    SubAgentTool      │  │       Prompting                  │ │
│  │ (LLM可调用入口)      │  │ (系统提示组装+技能预加载)         │ │
│  └──────────┬───────────┘  └──────────────────────────────────┘ │
│             │ sync/parallel 分发                                  │
└─────────────┼────────────────────────────────────────────────────┘
              ▼
         父代理 LLM
```

## 核心组件

### AgentManifest（定义层）

```python
# definition/manifest.py
class AgentManifest(BaseModel):
    name: str                    # kebab-case 格式，验证器强制
    description: str
    model: str | None
    max_turns: int | None              # alias "maxTurns"
    timeout_seconds: float | None
    preload_skills: list[str]          # alias "skills"
    handoff_submission_enabled: bool   # alias "handoffSubmission"，默认 false
    system_prompt: str
```

验证器：
- `name` 必须匹配 `kebab-case` 正则
- 解析器要求 `name` 与 `.md` 文件名一致

**声明式配置：.md Frontmatter**

Agent 通过 `.md` 文件的 YAML frontmatter 声明自身配置，无需编写 Python 代码。专家包内置的 subagent 文件位于 `~/.prismclaw/assets/experts/<expert>/agents/`，工作区自定义的位于 `<workspace>/.work/agents/`。

```yaml
---
name: chart-watcher                    # 必需。小写字母+数字+连字符，1-64字符
description: 检查指定数据集的完整性并生成报告  # 必需。1-1024字符
model: Qwen3.5-27B                      # 可选。指定模型
max_turns: 15                            # 可选。最大迭代轮次
timeout_seconds: 240.0                   # 可选。超时秒数
preload_skills: [data-validation]        # 可选。预加载技能
handoffSubmission: true                  # 可选。启用 submit_handoff 硬提交协议
---
```

验证规则：`name` 必须与文件名一致。派发时由 `sub_agent` 工具统一校验深度、团队归属与目标存在性；`AgentManifest` 使用 `extra="ignore"`，未识别字段被静默忽略。

### SubAgentRegistry（定义层）

```python
# definition/registry.py
class SubAgentRegistry:
    # 从 <workspace>/.work/agents/ 下 BFS 扫描 <name>.md
    # 构造时自动扫描（__init__），无需显式调用 discover()
    def _do_scan_layer(self, ...)  # 统一扫描器，含硬停保护
    def diagnose(self)             # 各发现层快照 + name mismatch 分析
```

诊断内容（`_FullDiagnostics`）：
1. `layers`（逐层扫描明细：文件、解析结果、硬停）
2. `merged_names`（合并后的代理名清单）
3. `name_mismatches`（manifest.name 与文件 stem / namespace 不一致）
4. `registry_settings`（`enabled` / `max_depth` 快照）

**解析与加载流程**：

```
.md 文件 → parse_agent_md(path) → _extract_frontmatter(content) → yaml.safe_load → AgentManifest(**frontmatter, system_prompt=body)
```

关键组件：

| 组件 | 路径 | 职责 |
|------|------|------|
| `AgentManifest` | `engine/subagent/definition/manifest.py` | Pydantic 数据模型，验证所有字段 |
| `parse_agent_md()` | `engine/subagent/definition/parser.py` | 解析 .md 文件，提取 frontmatter + body |
| `SubAgentRegistry` | `engine/subagent/definition/registry.py` | 项目目录扫描 + 名称去重 |
| `DefaultExpertAgentLoader` | `assembly/experts/agent_manifest_loader.py` | 专家包级 Agent 加载器 |

**目录来源**：项目级 Agent 扫描 `<workspace>/.work/agents/`（`source="project"`）；专家包内 `<expert>/agents/` 由 `DefaultExpertAgentLoader` 在专家包加载时扫描注册（`source="plugin:{expert}"`）。同名以后加载者覆盖；解析错误以 WARNING 记录并跳过。

**运行时加载**：`专家包加载（assembly/experts/load_wiring.py）→ DefaultExpertAgentLoader.scan_agents_dir() → SubAgentRegistry._scan_layer(agents_path, source) → parse_agent_md()`。专家包 Agent 随后与技能、命令共用路径重映射和包根变量替换，`${PRISMCLAW_PLUGIN_ROOT}` 指向实际安装包根；项目注册表在 `__init__` 完成后即完全填充，无懒加载。

### AgentInstance（核心执行层）

```python
# core/instance.py
class AgentInstance(LifecycleMixin, ContextMixin, LoopMixin):
    """状态化执行单元"""
    # 生命周期: created → running → completed/failed/aborted/paused
```

### LifecycleMixin

```python
# core/_lifecycle_mixin.py
class LifecycleMixin:
    def run(self)              # 主入口：深度检查、技能预加载、工具表面治理、上下文构建、循环执行、结果组装
    def _cleanup_light()                   # MCP 清理、hook 注销、文件状态缓存清除

> 注：`_collect_evidence_from_messages()` 和 `_infer_domain_fields()` 是模块级函数（`core/_lifecycle_mixin.py`），而非 LifecycleMixin 的方法。
```

`_TOOL_EVIDENCE_MAP`：工具名 → 证据提取规则的映射，用于从工具调用输出中自动识别并收集 EvidenceRef。

### ContextMixin

```python
# core/_context_mixin.py
class ContextMixin:
    def _build_messages()              # 子会话初始消息：仅任务封套，不携带父会话历史
    def _build_sub_context()           # 创建子 ToolContext，递增 subagent_depth
    def _resolve_model()
    def _resolve_timeout()
    def _collect_memory_injection()
```

子代理上下文只有一种形态：子会话从零开始，只拿到任务封套（任务目标 + 结构化快照），
不加载也不复制父会话的任何消息。跨上下文的状态传递靠 `context_snapshot` 显式握手，
而不是共享历史。

> fork ≠ inherit：`is_fork`（`engine/state/turn_state.py`、`engine/state/versioning.py`
> 的 fork inheritance）是主流程自身分支的状态继承，与子代理上下文无关；
> 子代理既不是 fork 的分支，也不继承任何父会话消息。

### LoopMixin

```python
# core/_loop_mixin.py
class LoopMixin:
    def _settle_tool_surface()     # 工具治理：resolve_registry_tool_governance()
    def _dispatch_tool_calls()     # 委托 execute_preflighted_tool_calls()
    def _emit_progress() / _emit_terminal()  # 进度与终态上报
```

工具表面治理通过 `SettledSubagentToolSurface` 实现，区分 `visible_tool_names` 和 `callable_tool_names`，支持 skill-gated 工具。`submit_handoff` 不进入全局 `EXPERT_MODE_TOOLS` 或 Scope 快照；只有当前 Agent Manifest 显式设置 `handoffSubmission: true` 时，才在每轮工具面中临时加入可见与可调用集合，其他成员和主代理不可见。

### 子代理 turn 循环（`core/_subagent_loop_runner.py`）

循环跑在共享骨架 `engine/execution/loop.run_loop` 上，构造 `prepare / stream /
execute / should_continue` 四端口（`run_subagent_turn_loop`）。

预算与终态：

- 预算与主循环同一实现：`BudgetConfig.from_manifest(max_turns, timeout_seconds)` 经
  `BudgetPolicy.evaluate` 裁决，`LoopState` 承载消耗量（`steps_spent` 在 stream 入口自增）。
  post 相位用 `DECIDE` 判停；fork 走 `BudgetConfig.unlimited()`（全 `None`），永不触顶。
- 墙钟：策略窗口起点与本地 `deadline` 同源（`loop_started_at + max_seconds`），
  `asyncio.wait_for` 负责打断单次调用，两者判定一致、不构成双权威。
- 最后一轮（`turns_left<=1` 或墙钟进入 reserve 窗口）在 system 注入 `final_turn`
  指令（`directives.render(audience=CALLER)`，逼模型输出结构化结论）；接近上限时注入
  `budget_advisory` 收敛提醒，进入最后一轮后由 `final_turn` 压制。每轮按状态重算，
  不设一次性标志，也只改 system、不追加 messages。
- 每次 LLM 等待使用 `BudgetDecision.per_call_cap_s`，而不是只等待整个 run 的硬截止；
  日志 `llm_request_budget` 记录剩余硬时间、单次 cap 和本轮是否冻结工具。末轮
  `freeze_tools=True` 时不再提供可执行工具。
- 单次调用因 cap/硬截止超时且仍有至少 1 秒预算时，最多追加一次无工具的短交付请求，
  要求只返回简短 envelope、状态、关键缺口和已有 artifact refs。该请求仍受剩余硬截止
  约束，并通过 `PackedLLMRequest.max_output_tokens` 设置 1600 token 的硬输出上限；
  底层 `LLMError(TIMEOUT)` 与 `asyncio.TimeoutError` 走同一恢复路径。空响应、再次超时
  或 `finish_reason=length` 的截断收尾立即进入 timeout 终态，不按成功交付，也不循环
  重试。此机制不能保证模型一定产出合法 handoff，也不能替代完整产物落盘。普通轮次的
  `finish_reason=length` 语义仍需单独治理，不能由本机制推定所有长输出问题已解决。
- 开启 `handoffSubmission` 后，模型在未 accepted 的情况下输出无工具调用的最终文本时，循环注入一次 `delivery_correction` 并重新规划；指令只陈述本次真实工具调用记录，要求先补实际读取/写入再提交。若已经处于 `last_turn`、预算将停止或纠偏已用过，则不再追加 LLM 轮次，直接以 `delivery_incomplete` 终止。第二次仍无提交同样进入该终态。
- 两次 `submit_handoff` 校验/产物检查失败后，工具设置 rejected 终态，循环以 `handoff_rejected` 结束，不再继续普通文本循环。accepted 后才允许借 `should_break_after_results` 以 `break_flag` 提前收敛；未开启该协议的其他工具保持原有 break-flag 语义。
- 触顶终态：`outcome=budget_exhausted`、进度 `partial_status=truncated`；
  协作路径的 `AgentRunRecord.status` 记 `succeeded`，并行任务的
  `ParallelTaskRuntimeRecord.status` 记 `completed`（预算是跑到边界，不是执行故障）；
  有实质工具结果时 `tool_result.is_error=False`，父级可正常采用部分产出。

### SubAgentExecutor（核心执行层门面）

```python
# core/executor.py
class SubAgentExecutor:
    def run(self, task, *, background=False, task_id=None)
        # 单点写入记录：scheduled → running → 终态（_finalize 唯一出口）
        # 结果上盖章 SubagentEnvelopeArtifact（含 task_id）
    def launch_background(manifest, task, parent_ctx, *, call_id="", context_snapshot=None)
        # 闸门 → TaskManager.spawn → 登记 task_id → 立即返回 task_id
```

### SubagentResultEnvelope（合约层）

```python
# core/contract.py
def build_context_snapshot()          # 从父 ToolContext 构建 SubagentContextSnapshot
def coerce_context_snapshot()         # 强制类型转换
def render_context_snapshot()         # 渲染为消息格式
def render_task_envelope()            # 渲染任务封套
def normalize_result_envelope_text()  # 规范化结果文本
def parse_subagent_result_envelope()  # 解析结构化结果
def render_result_envelope_handover() # 渲染交接格式
```

`_collect_prior_evidence()` 从 session state 中提取 EvidenceRef；`_wrap_plaintext_result()` 将自由文本结果解析为 `SubagentResultEnvelope`。

结果解析采用**部分成功**而非“一处类型错误即丢弃整个 envelope”：

- 接受直接 JSON 对象或单个明确的 `json` 代码围栏；不扫描任意花括号，不猜测修复损坏 JSON。
- `findings`、`decisions`、`open_questions`、`recommended_next_actions` 允许字符串或对象，对象原样保留；`evidence` 的字符串形式会归一化为文本证据。
- 辅助字段无法通过完整模型校验时，仍保留可确认的 `summary`、`handoff` 和 `artifact_refs`，并在 `parse_warnings` 说明损失；不能据此宣称 handoff 已通过团队 schema。
- 对象型列表进入会话状态时以稳定 JSON 文本保留，不再被 `_string_list()` 静默丢弃。

### 包级 Handoff 运行时校验

`core/handoff_validation.py` 按成员所属专家包根读取 `references/handoff-schema.json`，使用 `Draft202012Validator` 校验，不执行包内 Python 校验脚本。`AgentCatalogEntry.expert_root` 从专家描述符传递到运行时目录；聚合多个成员时按每个 `agent_name` 分别解析包根，不能复用首个成员的 schema。

校验状态为 `not_configured | not_provided | valid | invalid | error`。错误最多保留 8 条路径和消息，完整错误总数写入 `error_count`；结果同时进入：

- `SubagentResultItem.handoff_validation`；
- `SubagentEnvelopeArtifact.handoff_validation`（单成员）；
- `metadata.results` 和父级可读 handover 提示。

`invalid` 只表示交接结构不合格，不把旧文本 envelope 的历史 `success` 改写成失败，也不会自动重试。主理人提示要求 `valid` 才能作为完整阶段交接，`not_provided` 不得称为已交接，`partial` 必须列出未完成项；这目前是主理人验收协议，**不是代码级 Workflow 完成门禁**。显式开启 `handoffSubmission` 的成员另有交付终态：`delivery_incomplete/handoff_rejected` 会使单成员 `ToolResult.is_error=True`，并在多成员聚合中计为失败；即使非成功分支保留了可解析、schema 也合法的旧文本 handoff，其 `submission_status` 仍是 `not_submitted/rejected`，不能冒充 accepted 交付。普通 `timeout/budget_exhausted` 的已有部分文本沿用旧的可读部分结果语义，不等于通过提交验收。

对配置了包级 schema 的专家，聚合器只补入运行时可证实的身份/执行字段：`schema_version`、`handoff_id`、`task_id`、`agent_name/from_agent`、可确定的 `to_agent`、实际 `task_goal`，以及由本次执行 outcome 映射的 `execution.member_status`。已有非空值不覆盖，`status`、`workflow`、`stage`、`retrieval_status`、真实 `retry_count` 和业务结论仍由模型/调用方或重试记录负责；聚合器不会在无法证明历史重试次数时默认填 0。补全字段记录在独立的 `runtime_fills`，不混入解析警告；更新后的 handoff 同时写回父级可见 envelope，原始 `final_text` 保留用于追溯。未配置包级 schema 的专家不注入这套团队字段。

`artifact_validation` 独立于 handoff schema：它检查 `artifact_refs` 中的 `outbox/`、`project/`、`sessions/` 和工作区内绝对路径是否真实存在于当前工作区，拒绝 `..`/越界路径；`request:`、`task:`、`run:` 等运行时 ID 只跳过，不误判为文件。结果状态为 `no_file_refs | valid | missing | unavailable`，进入每个 `SubagentResultItem`、单成员 artifact 和父级可读提示。**文件存在仍不等于内容正确或法律质量合格。**

团队提示词采用 artifact-first：完整矩阵、时间线、来源台账、期限表和长报告写入成员 `outbox/`，`artifact_refs` 保存定位；最终 envelope 只携带短摘要、关键发现/缺口和下一阶段必需的小型 `stage_payload`。父级通过 `child_session_id` 和 `[child_artifact_locator]` 定位成员产物，而不是复制完整长 handoff。模型声称“已写入”不能替代 `artifact_validation` 的真实文件检查。

### `submit_handoff` 受控提交

`engine/toolkit/handoff_submission.py` 提供 `submit_handoff`，参数为短 `summary`、独立 `handoff` object、真实 `artifact_refs` 和可选 `partial_reason`。summary 上限 4000 字符、handoff 序列化上限 40000 字符；完整矩阵/台账必须先写 artifact，不靠放大最终输出或轮次解决。

执行顺序固定为：同 `call_id` 幂等重放检查 → accepted/rejected 状态检查 → 参数大小与类型检查 → 运行时身份补全 → 包级 JSON Schema → artifact 存在性 → 写入本次 child session 的 `handoffs/<attempt>-<handoff_id>.json` → 设置 accepted 与 break 标志。最多两次提交尝试；第二次失败进入 rejected。`task_id` 优先使用本次成员执行的 `parallel_task_id`，`run_id` 使用 `subagent_run_id`，不会把继承的根任务 ID 当作成员 ID。实际提交时，`from_agent/agent_name/task_id` 等发送者身份以本次 child execution 为准，模型填入的 `commercial-team-member` 这类限定名会被校正为包 schema 中的裸成员 ID；旧文本聚合仍保留“已有非空值不覆盖”的兼容策略。`status/workflow/stage/retrieval_status` 等业务字段仍由模型提供；未知的 `retry_count` 可省略，不能猜 0。

提交事实写入 `SubagentEnvelopeArtifact.submission_status/handoff_id` 和每个 `SubagentResultItem`，取值包括 `accepted | rejected | not_submitted | legacy_parsed | not_required | not_configured`。`legacy_parsed` 只表示从旧最终文本解析出 handoff，**不等于 accepted**；普通窄任务文本回答可为 `not_required`。这些状态与 execution `outcome`、artifact 检查和业务交付是否充分是不同维度。团队执行账本与 `DeliveryManifest` 已在后续切片接入，见下文“本轮真实执行账本”和执行引擎文档；它们不把 accepted 等同于法律任务完整。

accepted 结果进入父级聚合时使用 `projection="accepted_compact"`：清空父级投影中自动证据的长 `quoted_text`，并将超过 500 字符的 `task_goal` 替换为带 `task_id` 的“完整目标见提交记录”引用。executor/run 原始结果与提交文件仍保留完整 goal、工具轨迹和证据，校验发生在投影前；不得把该父级投影当作另一份原始 handoff 或据此重放业务校验。`partial_reason` 随结果 envelope 保留。通过 `artifact_validation` 确认真实存在的 child artifact 还会写入 `sub_agent` 结果的 `runtime_control.evidence_files`，由主循环既有 EvidenceRecord 归入 root task/run；它只建立文件与执行证据映射，不代表法律内容合格。

### SubAgentTool（工具暴露）

```python
# tool.py
class SubAgentTool:
    name = "sub_agent"
    tool_class = "write"
    read_only_allowed = True
    side_effect = True
    effect_class = "local_mutation"
    visibility_scope = "main_only"

    # parameters 属性：动态注入 agent_name enum（来自 CapabilityCatalogService）
    def execute()               # 深度校验 → 解析代理 → 按 dispatch_mode 分发 now/background
    def _run_single_agent()     # 深拷贝上下文 → 构建 TaskRuntimeContext → executor.run()
    def _run_parallel_agents()  # asyncio.gather + 异常归一化
    def _aggregate_results()    # 合并多代理 SubagentResultEnvelope（去重证据、综合置信度）
    def _aggregate_background_results()  # 后台派发回执：task_id + 进行中状态，不含结果正文
```

### ParallelTaskRuntimeRecord

```python
# 契约定义在 schema/agent/types.py（原 runtime/parallel.py 迁入）
class ParallelTaskRuntimeRecord(BaseModel):
    schema_version: Literal["parallel_task.v3"]
    task_id: str
    agent_id: str                   # (agent_id, task_id) 组合唯一
    owner_session_id: str
    root_run_id: str | None       # ToolContext.request_id；旧记录为 None
    source_call_id: str | None
    task_goal_preview: str | None # 最多 240 字符，仅供状态视图辨认
    kind: Literal["subagent", "fork"]
    status: Literal["scheduled", "running", "completed", "failed", "cancelled"]
    created_at_epoch_ms: int
    started_at_epoch_ms / completed_at_epoch_ms: int | None
    result_summary / error_summary: str | None
    run_id: str | None
    agent_name: str | None
    agent_source: str | None
    projection_payload: dict

class ParallelTaskStore(Protocol):
    def append() / get() / list_for_session()

class SessionParallelTaskStore:
    """session-store-backed 实现；append 依赖 commit_events 的内部锁，不再外层加锁"""
```

### 本轮真实执行账本与状态查询

`ParallelTaskRuntimeRecord` 是一次性与协作子代理共用的真实派发记录，不另建“团队成员应到名单”。`root_run_id` 使用父 `ToolContext.request_id`；`subagent_control(action="list")` 只返回当前 root run 的 task，旧记录或缺少 `request_id` 的上下文不会被猜归到本轮。按 `agent_id` 过滤时同时接受运行时实例 ID 与包内裸成员名。

`action="status"` 接受 `agent_id + task_id`，返回 `execution_status/outcome/submission_status/submission_attempts/handoff_id/artifact_status/missing_artifacts/open_questions/partial_reason` 等小投影。已确认不存在 `AgentSession` 的 one-shot task 以 `agent=null` 返回真实 task 状态，不伪装成 persistent agent；其他存储/归属故障不被吞成 one-shot。指定 task 有 `run_id` 时，persistent 状态顶层的 `run` 精确读取该 Run，active/latest 另列，避免旧 task 查询串到新 Run。`lifecycle/status` 过滤只保留符合条件的 persistent agent 对应 task，不会把全部 one-shot task 无条件清空。

`sub_agent` 聚合结果还生成 `runtime_control.delivery_facts`：实际执行成员、提交计数、handoff 状态、真实存在的 artifact、缺口与来源数，并透传 `lifecycle/submitted_at`。父级可读摘要只显示 `executed/accepted/rejected/source_retrievals/missing_artifacts` 和 `needs_user_input/blocked`；未出现的成员就是本轮未执行，不能按团队 roster 推断缺员。完整事实进入 root `EvidenceRecord.delivery_facts`，供 `DeliveryManifest` 使用。

`member_facts.latest_member_facts` 是等待/阻断与当前执行状态的统一投影：persistent 成员按稳定 `agent_id` 跨子 task 取最新状态；one-shot 与缺少 lifecycle 的旧记录按独立 `task_id/run_id` 隔离，同一角色的并行一次性派发不会互相清除。排序优先使用 handoff 的真实 `submitted_at`，缺失或非法时回退证据创建时间与 append 次序。被拒绝或未提交记录不产生 `needs_input/blocked`；历史 artifacts/source 仍保留，旧追问和旧 partial reason 不覆盖同一执行单元的最新完成状态。

persistent `send` 首次成功、`resume` 成功且结果非错误时会写入 `submission_status=control_followup` 的受控 root 证据（`origin=main`、`tool_name=subagent_control`），表示旧等待已被后续控制动作取代；它不是 accepted handoff，也不宣称完成。失败的 resume（包括 `recovery_blocked`）不产生该事实；send 的幂等重放不重复写，之后真实 handoff 仍可重新报告等待/阻塞。成员事实的 `run_id` 是该成员 `active_run_id`，root 请求单独记录为 `root_run_id`，消息幂等键不会冒充执行 run。无法归属到具体成员的顶层 `open_questions/partial_reasons` 不按 evidence_id 回填；仅单成员记录可把这些字段归给唯一成员。

### 语义进展信号

主循环和子代理循环在工具批次完成后，对**全部并行调用结果**计算原始内容指纹。主循环在结果压缩/持久化前缓存指纹，避免每次不同的 `<persisted-output tool_use_id=...>` 引用把相同内容误判为新事实。成功的新内容、真实 write/edit 元数据、accepted `submit_handoff`、成功成员结果或声明文件会清零连续无进展计数；错误、阻塞和被拒绝的提交不算新事实。

连续 3 个无进展回合只注入一次结构化选择：取得具体新证据、派发能补缺口的新成员、向用户追问，或停止并说明 partial/blocked。它不直接终止 run、不冻结整个检索工具类，也不设置固定阶段 DAG。指纹只保存哈希，容量为最近 64 个结果，因此不能证明超长历史中的所有重复；最终预算/恢复终态仍由 `CompletionKernel` 裁决。

### 子代理来源证据

child loop 从真实成功的外部来源工具结果生成有界 `SourceEvidence`，保存在 `SubagentEnvelopeArtifact.source_evidence` 与每个 `SubagentResultItem`，经 `sub_agent` 聚合映射到 root `EvidenceRecord.source_evidence`。直接来源保留 child run/session/tool call 身份；嵌套成员的原始 child 身份不被父级覆盖，重复投影按 child run、call ID 和请求/响应哈希去重。来源正文不随证据模型复制，详见 08-mcp-integration.md。

### 后台执行

`background` 是 `sub_agent` 的调用参数，而非 manifest 属性（一次调用可含多个 agent，manifest 级开关会产生混合语义）：

```json
{"dispatch_mode": "now | background", "agents": [{"agent_name": "...", "task": "..."}]}
```

若模型把整个 `agents` 数组再次 JSON 编码成字符串，入口仅在该字符串可完整解析为 JSON 时归一化；唯一键为 `agents` 且值为数组的单层 `[{"agents": [...]}]` 包装也会解包。解析后的对象、成员归属、任务字段及数量仍走原有校验。损坏 JSON、YAML 和普通文本不做猜测性解析；若字符串因 `task` 内未转义引号而损坏，只返回修正提示，不尝试改写任务正文。

派发后立即返回任务列表，不含结果正文：

```
已派出 2 个后台子任务：
- pt:3f9a1c2d8e4b explore（进行中）
- pt:7c21b45f0a9d apply（进行中）
完成状态会自动更新；后台派发返回 (agent_id, task_id)，用 subagent_control 的 status 查询、interrupt 停止（除 list 外必须同时提供两个键）。
```

状态机与写入约束：

```
scheduled ──► running ──► completed / failed / cancelled
```

- `launch_background` 先做本会话 `scheduled|running` 计数闸门（`max_parallel_per_turn`），再 `TaskManager.spawn(category="subagent", owner=session_id)`，并登记 `task_id → (TaskManager, managed_task_id)`（`engine/subagent/core/executor.py`）。
- 记录只由 `run()` 写：`scheduled → running` 在执行开始前落库，使闸门统计与真实执行一致；终态唯一出口 `_finalize`，正常/异常/取消三条路径统一写终态并触发投递。
- 中断经 `subagent_control` 的 `interrupt` 执行：先用 `(agent_id, task_id)` 组合键定位任务，`task_id` 与所属 `agent_id` 不匹配时返回明确错误；中断在安全边界生效，绝不沿用父任务的 `managed_task_id`（那等于终止整轮父会话）。
- 父 run 中止时，`_background_main` 监听共享 `abort` Event 并取消内层 run，长工具调用无需等待循环检查点。
- 投递：终态经 `subagent_terminal_sink` 写入会话队列并推送 `subagent_trace`（`sub_session_id="background:<task_id>"`），下一轮 note 携带 `task_id` 指针。running 阶段不推送，避免无 run 的孤立条目。
- 自动开轮不做：`_run_chat` 以用户消息为可见内容，合成「后台完成」消息会污染会话树；完成信息由下一轮 note 呈现。

部署约束：后台能力只在单副本、无网关分流时启用。注册工具时以 `settings.affinity.enabled` 推导 `allow_background`；开启即从 schema 移除 `dispatch_mode`，显式调用返回错误，不静默降级。

能力边界：子代理 loop 为 `headless=True` 且未装配 `check_hitl`，后台子代理无法向用户请求审批。

P1b（多副本）未实现，开放前必须先修复以下单进程假设：

| 失效点 | 修法 |
| --- | --- |
| 后台 task 在进程内，崩溃即丢 | 独立 `run_id` claim ownership，心跳 + TTL；启动时扫描无主非终态记录，置 `failed` 或重放 |
| 闸门「读-判-写」非原子 | Redis Lua 原子占位（检查 + 写入 running） |
| `SessionQueue` 为进程内字典 | 唤醒经网关路由到归属 worker，或改由 Redis 队列投递 |
| affinity TTL 短于任务时长 | 后台任务续期 affinity，或在任务运行期持有归属 |

### Follow-up 通知

```python
# runtime/follow_up.py
class SessionFollowUpSnapshot:
    parallel_task_summary: dict | None
    parallel_task_attention: dict | None
    follow_up_attention: dict | None

def session_follow_up_snapshot()    # 构建快照
def render_follow_up_status()       # 渲染状态文本
def build_session_follow_up_note()  # 构建 session 注入笔记
```

note 只在存在活跃任务（scheduled/running），或任务记录出现在最后一条 assistant 消息之后时注入；已被回复覆盖的旧任务不重复提示。

### 系统提示组装

```python
# prompting.py
def compose_subagent_system_prompt()    # system_prompt + preload_catalog_block + preload_instructions_block + memory_block
def resolve_preloaded_skill_context()   # 从当前 SkillView 解析本包技能，按需加载正文并内联 references/*.md
def render_preloaded_skill_catalog()
def render_preloaded_skill_instructions()
```

### 常量硬上限

```python
# core/constants.py
TIMEOUT_HARD_CEILING_S = 1800.0   # 30 分钟
MAX_FILES_PER_LAYER = 200
MAX_FILE_BYTES = 256_000
```

## Agent 职责边界与工具权限

### 内置 Agent（3 个）

| Agent | 职责 | 工具 |
|-------|------|------|
| **explore** | 只读核对事实与出处：位置、现状、原文；不评判方案、不改文件 | 共享 `EXPERT_MODE_TOOLS`（约束靠 system_prompt 的只读要求） |
| **apply** | 在划定范围内落地改动并自验生效；不扩大范围、不代替验收 | 共享 `EXPERT_MODE_TOOLS` |
| **verify** | 独立验收结论或产出是否成立，给出可复现依据；只验不改 | 共享 `EXPERT_MODE_TOOLS` |

三个内置 Agent 用**动词**命名，表示它们是宿主提供的动作单元；专家包内的 Agent 用名词（职业角色）命名。
两者共用同一 Registry 与生命周期，但归属不同：内置 Agent 的 `expert_name is None`，只有它们进入固定 prompt 索引。


`EXPERT_MODE_TOOLS` 的实际内容（`engine/execution/tools/expert_mode.py:3`，共 15 项）：
`read`、`write`、`edit`、`glob`、`grep`、`bash`、`todo_write`、`present_files`、
`ask_user_question`、`activate_skill`、`skill_search`、`tool_search`、`memory`、
`submit_document_review`、`submit_discussion_sheet`（后两项受技能白名单与审阅绑定约束，
root-only 守卫见「专家包委派」）。
MCP 能力不在此集合内，需经 `tool_search` 发现后使用。

`memory` 虽在同一白名单内，但它的 `visibility_scope="main_only"`，治理层会对
`actor_identity="subagent"` 剥除它（`tool_hidden_for_subagent`）：记忆由主链路的
专家会话读写，子代理只引用不落库，避免并行子代理互相污染记忆。

协作拓扑：不设固定的角色瀑布流或必经审查节点。主 Agent 负责规划、任务拆解、
写入范围分工、冲突裁决、架构取舍与最终综合；子代理只承担边界清晰的能力单元。
三个动作单元共用同一套生命周期和结果契约，子代理上下文一律为零上下文（只接收任务封套）。
工具面不来自 manifest 声明——无专家作用域的子代理统一拿 `SUBAGENT_TOOL_SURFACE`
（即 `EXPERT_MODE_TOOLS`，`restricted=True` 永不回退全放行）；有专家作用域时由
`resolve_subagent_surface()` 裁决：团队成员取 `member` 面，团队 lead 取 `active`
面并保留 `deferred` 槽位（含 `DEFERRED_TEAM_TOOLS`），见
`engine/subagent/tool_surface.py`。

垂直领域能力由独立维护的专家包提供（目录唯一真源是内联 `<experts>`，`sub_agent` 按包名派发），系统不内置具体领域
专家。专家包可以携带领域指令、技能和专用数据源配置；内置 Agent 只提供与领域无关的
通用动作单元，避免同一职责在内置角色与专家包中重复定义。

### 生命周期与协作

| 维度 | `one_shot` | `persistent` |
|------|-----------|--------------|
| 身份 | 一次调用一个 `agent_id` / `run_id` | 同一 `agent_id` 跨多个 `run_id` |
| 后续交互 | 不支持 | `send` / `status` / `list` / `interrupt` / `resume` / `close` |
| 后台执行 | 1–8 个并行或顺序任务 | 每次 spawn 只允许一个，依赖持久 lease |
| 恢复 | 不恢复 | 未决工具副作用需 `confirm_recovery` 才能继续，且不重放原调用 |

多 Agent 结果以独立 `results[]` 返回，保留各自的证据、结论与置信度；聚合器不自动
去重、不合并结论、不计算全体最低置信度，综合由主 Agent 完成。

### 专家领域 Agent

专家包下的领域 Agent 聚焦特定业务域。团队专家
（`expertType=team`）在会话启动时由 `engine/execution/loop/preparer.py` 注册
`team_create`（`TeamCreateTool`）：派发前必须先注册当次运行的团队成员，仅当前 team
lead 可派发成员，成员之间不可互连（`team_guard.py`）。工具面不区分内置与专家 Agent：
两者统一取 `SUBAGENT_TOOL_SURFACE` 的 `EXPERT_MODE_TOOLS` 白名单，只在激活 Skill 时
再按 skill 的 `allowed_tools` 收窄内置工具（MCP 连接器工具不经该白名单）。专家包 Agent MD 若声明 `tools` / `allowed_tools`
会在校验期直接报 `MANIFEST_AGENT_TOOLS_FORBIDDEN`。

| 维度 | 内置 Agent | 专家领域 Agent |
|------|-----------|-----------|
| **定位** | 与领域无关的通用能力单元（查事实/做产出/验收） | 特定业务域的一次性工作流（监控/审查/分析） |
| **工具权限** | `SUBAGENT_TOOL_SURFACE`（`EXPERT_MODE_TOOLS`，restricted） | 同一工具面；领域能力经 skill / MCP 注册表提供 |
| **编排** | 主 Agent 直接派发，支持持久协作 | 从内联 `<experts>` 目录取包名，`sub_agent` 填包名派发（后端动态构建执行体，见「专家包委派」） |
| **调度** | 主 Agent 按需派发 | 同样按需派发；周期运行需主 Agent 经 `schedule` 工具触发，系统无 agent 级调度器 |
| **安全性** | 工具面 + 生命周期边界 | 同一工具面 + 业务级约束（system_prompt 声明"此 Agent 不会做的事"） |

### 专家包委派（流程 B · 动态构建执行体）

`sub_agent(agent_name=<专家包名>)` 由后端当次解析该包 lead 并构造一次性专家执行体，模型只填包名（逐字取自内联 `<experts>`）。`sub_agent` 解析顺序（`tool.py`）：技能直配 `_DirectAgentEntry` → `catalog.get_agent_entry`（核心子代理 / 团队成员 / canonical `pkg:lead`）→ 未命中且 `team_name is None` 时走 `resolve_package_lead_entry(catalog, 包名)`（`toolkit/registry/discovery.py`，按包内 `.plugin/plugin.json` 的 `agentName` 定位 lead 条目）；仍未命中报错 + `_closest_match` 提示，不降级到别的包。

作用域与执行体：

- `build_dispatch_scope(owner=包名, expert_type, lead_agent, allowlist=frozenset(preload_skills), member=False, disabled_member_tools=…)` 一次性调用级作用域，不持久化、不写 `header.expert_id`、不改父会话专家状态（激活红线见 [03-expert-system.md](03-expert-system.md)），`persona_source=None`。
- 人格 = 包内 `agents/<lead>.md` 的 `manifest.system_prompt`（与流程 A 同一 content pipeline）；lead 技能可见面 = `preload_skills`（与流程 A `_lead_allowlist` 同口径，不看整包技能）。
- 团队包先 `_register_dispatch_team` → `ensure_team_registered` 幂等注册；lead 可派成员、`guard_dispatch` 拦非本团派发，成员再派被 `TEAM_SPAWN_BY_MEMBER` 拒；团队工具面含包声明 `memberDisabledTools` 裁剪（`apply_member_tool_policy`）。深度预算 `max_depth + (1 if is_team_lead)`：主 0 → lead 1 → 成员 2。
- 执行器语义不变（判 `subagent_depth`/`headless`/子会话，与执行体怎么构造无关）：`SubAgentExecutor` 跑完即弃，产物在子会话 outbox。

能力边界四条硬约束：

| 约束 | 机制 |
|------|------|
| submit 工具仅 root | `submit_document_review` 拒 `subagent_depth or parent_session_id`、`submit_discussion_sheet` 拒 `subagent_depth`，`visibility_scope="main_only"`；子代理只能交回主代理统一提交 |
| 恒 headless | `ask_user_question` 被 `HeadlessModeReducer` 隐藏；问题写 envelope `open_questions` 由主代理代问 |
| 输出为 JSON envelope | `summary` 短摘要 + 结构化字段，多成员合计约 8500 字符内联预算超限折叠 |
| 产物落子会话 outbox | `[child_artifact_locator]` 只读定位，不进主会话交付面板，由主代理转述/`present_files`/提交 |

已删机制：`search_experts` 工具（目录唯一真源 = 内联 `<experts>`）；不新增 `dispatch_expert`——委派统一走 `sub_agent`。

### 工具权限隔离机制

**AllowedToolsPolicy**（`schema/agent/security.py`）：

```python
class AllowedToolsPolicy(BaseModel):
    allow_all: bool = True           # True = 白名单模式关闭，允许所有工具
    allowed_names: tuple[str, ...] = ()  # 白名单
    denied_names: tuple[str, ...] = ()   # 黑名单

    def allows(self, tool_name: str) -> bool:
        if tool_name in self.denied_names: return False
        if self.allow_all: return True
        return tool_name in self.allowed_names
```

决策逻辑：黑名单优先 → `allow_all=True` 允许所有不在黑名单中的 → `allow_all=False` 仅允许白名单。

**Governance 链**（`engine/toolkit/registry/governance.py`）：

```
AllowedToolsPolicy → ToolOwner → ActorIdentity → ServerReadOnly → HeadlessMode
→ DeferredTool → SkillGated → ExpertToolSurface → Discovery
→ ResolvedToolSet { visible, callable, searchable, denied, decision_trace }
```

| Reducer | 作用 |
|---------|------|
| `AllowedToolsPolicyReducer` | 基于白名单/黑名单过滤**内置**工具可见性和可调用性；MCP 工具（`executor_kind=mcp_remote`）豁免，由连接器链路（owner 作用域 / 只读闸门 / 审批）治理 |
| `ToolOwnerReducer` | 按 `allowed_tool_owners` 收窄工具面，与执行期归属门控同一谓词 `owner_allowed()` |
| `ActorIdentityReducer` | 根据调用者身份（main/subagent）限制工具 |
| `ServerReadOnlyReducer` | 只读服务器（`server_read_only`）仅允许只读工具 |
| `HeadlessModeReducer` | 无界面模式下移除交互式工具 |
| `DeferredToolReducer` | 隐藏需要发现但尚未发现的工具 |
| `SkillGatedReducer` | 技能门控——仅激活技能声明的工具 |
| `ExpertToolSurfaceReducer` | 按专家工具面收窄内置工具；子代理读 `member` 槽位，lead 的 `deferred` 工具需发现后解锁 |
| `DiscoveryReducer` | 发现机制相关限制 |

**运行时权限解析**：子代理不读 manifest 的工具声明，由 `resolve_subagent_surface()`
给出工具面（无专家作用域为 `EXPERT_MODE_TOOLS`，团队成员为 `member` 面，团队 lead 为
`active` + `deferred` 面）；激活 Skill 时再按 `allowed_tools_override` 取交集
（`effective = surface ∩ skill.allowed_tools`，仅对内置工具生效，MCP 工具不经白名单）。
每次 child run 从空 `turn_state`、
空 `callable_tools` 与空 `resolved_toolset` 开始，不继承父级已解锁工具。

## 关键数据流

### 同步子代理执行流

```
SubAgentTool.execute()
  → depth 检查（max_depth）
  → CapabilityCatalogService 解析 agent_name
  → _run_single_agent()
    → 深拷贝 ToolContext
    → 构建 TaskRuntimeContext
    → SubAgentExecutor.run()
      → 创建 AgentInstance
      → ParallelTaskRecord: scheduled → running
      → LifecycleMixin.run()
        → 技能预加载（resolve_preloaded_skill_context）
        → 工具表面治理（_settle_tool_surface）
        → 上下文构建（ContextMixin._build_messages）
        → turn 循环（_subagent_loop_runner.run_subagent_turn_loop）
        → 证据收集（_collect_evidence_from_messages，模块级函数）
        → 结果组装
      → ParallelTaskRecord: running → completed/failed
      → SubagentEnvelopeArtifact 盖章
  → parse_subagent_result_envelope()
```

结果 envelope 的 `summary` 承载可直接汇总的自包含摘要（状态、关键结论、冲突、
未决项和产物路径），完整分析与长表格写入成员 `outbox/` 或可选的 `handoff`
JSON object，不要求把整份 YAML/JSON 再转义进 `summary`。解析器只把“整段可解析、
同时含非空 `stage`/`status` 和阶段数组”的旧 `summary` 提升为 `handoff`；
Markdown 报告和损坏的嵌套 JSON 不做猜测性修复。对象形式的
`confidence_assessment` 会序列化为文本，避免因类型偏差丢弃整个有效 envelope。

handover 的完整结构保留在 `ToolResult.metadata.results` 与持久化会话中；模型侧
渲染在大型 `handoff` 时优先保留状态、缺口、冲突和未决项，并显式列出未展开的
键。`findings`、`open_questions` 等风险条目和证据索引不按条数丢弃，只限制单条
过长文本。多成员调用另有**整次结果约 8500 字符**的合计内联预算：超限时逐步折叠
可选段、普通 findings 和证据描述，但不按成员先后丢弃后续失败/未决信号，极端
情况下仍保留每个成员的状态与子会话定位。该预算保护避免整个子代理结果被压缩成
“读取原始归档”的提示，不替代各团队自己的 handoff schema 校验、事实核验或阶段门禁。

派发稳定键由 root run、成员名、`purpose` 与规范化任务输入（task、context snapshot、模型覆盖）的 SHA-256 组成，不再使用父调用 `call_id + 序号`，也不接受模型传入旧 `request_id`。同键运行中派发等待现有执行，已成功 run 直接从持久结果重建，不再次执行；不同 purpose、输入版本或 root run 使用不同 agent/run。失败 run 仅允许以 `resumed_from_run_id` 启动一次 attempt=2 的重试，第三次同键派发返回第二次结果；取消、中断和 recovery_blocked 不自动重试。同键任务内容不一致仍由初始 task 校验拒绝，不会静默复用。

子代理拥有独立会话和 `outbox/`。聚合结果携带可信的 `child_session_id`，渲染层
据此生成 `[child_artifact_locator]`：成员视角的 `outbox/<文件>` 在父会话应映射为
`sessions/<编码后的子会话目录>/outbox/<文件>`，通过 workspace resolver 只读访问，
禁止写入其他会话。运行时不复制成员产物，也不把 `tool_results/` 原始归档等同于
`outbox/` 交付物。

### 并行子代理执行流

```
SubAgentTool._run_parallel_agents()
  → asyncio.gather(*[_run_single_agent(agent) for agent in agents])
  → 异常归一化（ExceptionGroup → 单一错误）
  → _aggregate_results()
    → 合并 SubagentResultEnvelope
    → 去重 EvidenceRef
    → 综合评估 overall_confidence
```

### 后台子代理执行流

```
SubAgentTool.execute(dispatch_mode="background")
  → _run_single_agent(background=True)
    → child_context 按引用回填 abort / task_manager / subagent_terminal_sink
    → SubAgentExecutor.launch_background()
      → 闸门（本会话 scheduled|running < max_parallel_per_turn）
      → task_id = pt:xxxxxxxxxxxx
      → TaskManager.spawn("subagent:<task_id>", _background_main, category="subagent")
      → register_background_handle(task_id, manager, managed_task_id)
      → 立即返回 task_id（不等待执行）
  → _aggregate_background_results()  # 派发回执，无结果正文

后台协程 _background_main()
  → asyncio.wait(run_task, abort_watcher)
  → SubAgentExecutor.run(background=True, task_id=...)
    → 写入 scheduled → running
    → LifecycleMixin.run()
    → _finalize(status)  # completed / failed / cancelled
      → 落库终态 → subagent_terminal_sink → subagent_trace 推送
  → unregister_background_handle(task_id)
```

### 证据自动收集流

```
_collect_evidence_from_messages()（模块级函数）
  → 遍历工具调用历史
  → _TOOL_EVIDENCE_MAP 映射提取
  → _infer_domain_fields()
    → 遍历域注册的 EvidenceInferencer（核心不含领域规则）
    → 返回 {domain}.{field} → domain_extensions
```

## 对外接口

| 接口 | 类型 | 说明 |
|------|------|------|
| `SubAgentTool` (name=`sub_agent`) | 工具 | LLM 调用子代理的入口，支持 sync/parallel/background |
| `SubAgentExecutor.launch_background()` | 方法 | 后台派发：闸门 + TaskManager 登记，秒回 task_id |
| `cancel_background_task()` | 函数 | 按 task_id 经进程内句柄映射真实取消 |
| `subagent_control` | 工具 | 子代理 status / list / interrupt / send / resume / close（main_only，不 skill_gated） |
| `SubAgentRegistry.__init__()` | 方法 | 构造时自动扫描并注册所有子代理清单 |
| `SubAgentRegistry.diagnose()` | 方法 | 3 类缺口诊断 |
| `SubAgentExecutor.run()` | 方法 | 执行子代理的统一门面 |
| `ParallelTaskStore` | 协议 | 并行任务持久化接口 |
| `SubagentResultEnvelope` | 数据合约 | 结构化结果合约（evidence, findings, decisions, open_questions） |
| `AgentManifest` | 数据模型 | 子代理定义清单 |
| `build_context_snapshot()` | 函数 | 从父上下文构建快照 |
| `render_result_envelope_handover()` | 函数 | 渲染交接格式 |

## 依赖关系

```
子代理模块
  ├── engine.services.llm              — LLM 调用（client）
  ├── engine.toolkit                    — 工具注册与执行
  ├── engine.subagent.definition        — 自身定义层
  ├── engine.subagent.runtime           — 自身运行时层
  ├── schema.agent                      — RunRequest, ToolContext, AgentDeps
  ├── schema.session                    — SessionTree, SessionStore
  ├── persistence.session               — session 存储
  ├── persistence.lock                  — 分布式锁
  ├── engine.execution.skills          — 技能预加载与 runtime
  ├── engine.security.sandbox           — 沙箱策略
  ├── infra.redis                       — 并行任务、分布式锁
  └── infra.settings                   — 配置
```

## 配置项

| 配置 | 位置 | 说明 | 默认值 |
|------|------|------|--------|
| `TIMEOUT_HARD_CEILING_S` | `core/constants.py` | 超时硬上限 | `1800.0` (30 min) |
| `MAX_FILES_PER_LAYER` | `core/constants.py` | 每层最大文件数 | `200` |
| `MAX_FILE_BYTES` | `core/constants.py` | 单文件最大字节数 | `256_000` |
| `AgentManifest.max_turns` | `.md` frontmatter | 自定义 turn 上限（`>=1`，无上界；缺省回落默认值） | — |
| `AgentManifest.timeout_seconds` | `.md` frontmatter | 自定义超时 | — |
| `AgentManifest.preload_skills` | `.md` frontmatter | 预加载技能列表（alias `skills`） | `[]` |
| `AgentManifest.model` | `.md` frontmatter | 指定模型 | — |
| `SubAgentConfig.max_parallel_per_turn` | `schema/config/config.py` | 本会话同时执行的子代理上限（含后台闸门） | `5` |
