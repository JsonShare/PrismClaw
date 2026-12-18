# 07 — 上下文压缩 (Context Compression)

## 职责概述

上下文压缩系统负责在 Agent 运行过程中管理 token 预算、组装上下文、压缩历史与工具结果，确保 LLM 始终在有效的上下文窗口内运行。它通过分层预算编排、语义保真校验、自适应压缩策略和预测性触发，在信息保留与空间效率之间取得平衡。

核心能力：
- **上下文组装**：意图驱动的检索配额分配 + 记忆格式化 + 证据图构建
- **预算编排**：静态/动态池硬隔离 + 值排序选择 + 溢出逐级披露（持久化→丢弃）
- **历史压缩**：LLM 摘要 + 分块 staging + 确定性 carry-forward + Fact Sheet 注入
- **工具结果压缩**：材质检测 + 语义压缩 + 磁盘持久化 + per-result LLM 摘要
- **语义保真**：PreservationContract + SemanticCapsule + 不变量验证
- **压缩编排**：circuit breaker + 预测性触发 + soft budget 降级
- **Section Retention**：运行终结时一次性收敛为 durable 静态段

## 架构总览

**[查看交互式架构图](../diagrams/07-context-compression.html)**

```
┌─────────────────────────────────────────────────────────────────┐
│                     上下文压缩系统总览                            │
│                                                                 │
│  ┌──────────────────────────────────────────────────────────┐   │
│  │                DefaultContextEngine                        │   │
│  │  assemble() / compact() / ingest() / after_turn()         │   │
│  └──────────────────────────┬───────────────────────────────┘   │
│                             │ 委托                               │
│                             ▼                                    │
│  ┌──────────────────────────────────────────────────────────┐   │
│  │               ContextServiceBundle                         │   │
│  │  一站式组装所有子服务                                        │   │
│  │                                                            │   │
│  │  ┌─────────────────────┐    ┌──────────────────────────┐  │   │
│  │  │ AssembleCoordinator │    │     BudgetOrchestrator    │  │   │
│  │  │ 上下文组装协调       │───→│ 静态池/动态池/结果池/    │  │   │
│  │  │ 意图驱动检索配额     │    │ 历史池 值排序+逐级披露   │  │   │
│  │  └─────────┬───────────┘    └──────────────────────────┘  │   │
│  │            │                                               │   │
│  │            ▼                                               │   │
│  │  ┌──────────────────────────────────────────────────────┐ │   │
│  │  │               Compaction 管线                         │ │   │
│  │  │                                                      │ │   │
│  │  │  ┌───────────────────┐  ┌──────────────────────────┐ │ │   │
│  │  │  │ Compression       │  │  HistoryCompactor        │ │ │   │
│  │  │  │ Orchestrator      │  │  LLM摘要+去重+标识符保持 │ │ │   │
│  │  │  │ CB+预测触发+软降级│──→│  PreservationContract   │ │ │   │
│  │  │  └───────────────────┘  └──────────────────────────┘ │ │   │
│  │  │                                                      │ │   │
│  │  │  ┌───────────────────┐  ┌──────────────────────────┐ │ │   │
│  │  │  │ ResultCompaction  │  │  SummaryEngine           │ │ │   │
│  │  │  │ 材质检测+语义压缩 │  │  staged分块摘要+超时保护 │ │ │   │
│  │  │  │ per-result LLM摘要│  │  fallback无LLM摘要       │ │ │   │
│  │  │  └───────────────────┘  └──────────────────────────┘ │ │   │
│  │  └──────────────────────────────────────────────────────┘ │   │
│  │                                                            │   │
│  │  ┌───────────────────────┐  ┌──────────────────────────┐  │   │
│  │  │ Semantic Fidelity     │  │  SessionStateStore       │  │   │
│  │  │ PreservationContract  │  │  会话级状态持久化         │  │   │
│  │  │ SemanticCapsule       │  │  ContextBlock构建         │  │   │
│  │  │ 不变量验证             │  │  CompactionCheckpoint    │  │   │
│  │  └───────────────────────┘  └──────────────────────────┘  │   │
│  └──────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────┘
```

## 配置边界与窗口事实源

### `agent.context` 只有压缩配置

```yaml
agent:
  context:
    compaction:
      model: null
      timeout_seconds: 900.0
      safety:
        enable_autocompact_breaker: true
        enable_soft_budget: true
```

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `compaction.model` | `null` | 历史摘要模型；`null` 沿用主对话模型。只影响摘要调用，不改变主回合窗口和结果区预算 |
| `compaction.timeout_seconds` | `900.0` | 单次摘要调用的安全超时 |
| `compaction.safety.enable_autocompact_breaker` | `true` | 连续失败熔断开关 |
| `compaction.safety.enable_soft_budget` | `true` | 软预算警告与强制收尾开关 |

`ContextConfig`、`CompactionConfig`、`CompactionSafetyConfig` 均为
`extra="forbid"`。`agent.context` 下只接受 `compaction`，压缩段只接受上述字段；
未知键在配置加载时抛出 `ValidationError`，不会被静默忽略。

窗口、输出预留、档位、动态区、静态壳上限、工作集和压缩阈值都没有 YAML 数值键。
提示词正文随包发布在 `engine/compression/prompts/`，算法形状由模块常量定义。

### 模型条目

`models.yaml` 的模型条目提供两个几何输入：

| 字段 | 用途 |
|---|---|
| `context_window` | 模型毛窗口 `w`；缺失或查询失败时按 `UNKNOWN_WINDOW_TOKENS = 32768` 兜底 |
| `max_output_tokens` | 参与输出预留 `r` 的计算 |

窗口解析本身不发起网络请求。`context_preparation` 以请求预备期的
`effective_model` 查询模型注册表；未登记窗口使用 32768。
`resolve_model_max_output()` 对未登记模型仍保留 LiteLLM 能力查询作为
`max_output` 的次要来源，它只影响 `r`，不提供窗口值。

注册表在启动装配时由 `hydrate_spec_registry()` 填充，缺少窗口或输出上限的模型会被
跳过。运行时写回 `models.yaml` 会强制重载 settings，但不会清空并全量重建
`_SPEC_REGISTRY`；已登记模型的旧 spec 保留到重启或显式 `register_model_spec()`。

## 预算几何

### 解析与收口

`engine/compression/zone_budget.py` 是预算几何的唯一实现：

- `resolve()`：根据 `window`、`max_output` 和 `tools_wire` 计算初始预算；
- `complete()`：用本轮冻结提示词的 token 估算收口历史预算；
- `ResolvedBudget`：向下游传递的不可变预算对象。

```text
w         = 模型 context_window，或 32768 兜底
profile   = select_profile(w)
r         = clamp(output_ratio × w, 1024, w / 4)
            max_output ≥ 1024 时，再取 r = min(r, max_output)
s_budget  = system_cap_ratio × w
d         = dynamic_ratio × w
tools     = tools_wire
h_initial = w − r − s_budget − d − tools

shell     = fixed_prompt_tokens   # 两遍实测收口：尾裁后实测壳长真值（含 persona）
h         = w − r − shell − d − tools
keep_recent = int(working_set_ratio × max(0, h))
```

`h_initial` 按静态壳上限给出保守下界；`complete()` 用**两遍实测**收口——第一遍人格全量填入求实测核长，第二遍把 `fixed_prompt_tokens`（尾裁后的实测壳长真值，含专家人格与包裹开销）传入 `shell`，**不做 `min()` 封顶**：核超限真值入账、`still_over_budget_non_truncatable` 如实记录。`complete()` 后的 `history` 是本轮历史预算。

`effective_window = max(0, w − r)` 是软预算的分母，不重复扣减壳、动态区和工具。
`tools_wire` 来自工具注册表的线上 schema token 估算；经过治理过滤的工具子集使用
全量注册表估算，方向上偏保守。

`h ≤ 0` 时 `keep_recent = 0`；预算层不设置额外的小窗口模型禁用状态，后续由请求钳制、
provider 溢出错误和溢出回收处理。

### 自动档位

| 窗口 | 档位 |
|---|---|
| `w < 65536` | `conservative` |
| `65536 ≤ w < 262144` | `balanced` |
| `w ≥ 262144` | `aggressive` |

| 档位 | `output_ratio` | `dynamic_ratio` | `system_cap_ratio` | `working_set_ratio` | `compact_trigger` |
|---|---:|---:|---:|---:|---:|
| `conservative` | 0.25 | 0.06 | 0.20 | 0.06 | 0.60 |
| `balanced` | 0.1875 | 0.09375 | 0.25 | 0.0916 | 0.65 |
| `aggressive` | 0.125 | 0.125 | 0.30 | 0.15 | 0.75 |

`resolve(profile=...)` 的显式档位参数用于测试注入；生产路径按窗口自动选择。

`w=131072`、`max_output=16384`、`tools_wire=6400`、`shell=6400` 时：

```text
r=16384  s_budget=32768  d=12288  h=89600
keep_recent=8207         compact_at=58240（0.65 × h）
```

### 输出预留与发送钳制

`r` 是几何中的输出预留量，不等于每次 API 请求实际使用的 `max_tokens`。
LLM client 发送前仍直接查询模型 spec，以模型 `max_output_tokens` 和请求级上限的较小值
作为目标，再按“毛窗口 − 估算输入 − 默认 1024 headroom”向下钳制。这条发送钳制路径不读取
`ResolvedBudget.reserve`。

`pre_request_pipeline` 将 `input_budget` 设置为
`resolved_budget.window − 图片 token`，供压力观测使用；它不是 `h`，也不直接决定发送钳制。

### 派生参数

```text
PTL 重试保留下限 = keep_recent // 2
摘要分块预算     = keep_recent × 2 / 3
历史压缩触发点   = h × compact_trigger
结果骨架字节阈值 = w × 2（UTF-8 字节）
```

这些量全部由本轮预算派生，不读取独立配置。

## 静态壳、动态区与结果区

### 静态壳段序

静态壳在 `execution/request/system_prompt.py` 中按固定顺序组装（默认 12 段 + 可选专家人格段，共 13 段）。不可剔前缀连续、可剔尾部连续，段序为：

```text
role → principles → rich_output → data_safety → [expert_persona]
→ [delegation] → [expert_discovery] → workspace → tools
→ workspace_env → reference_sources → catalogs → bootstrap
```

`workspace`（路径 / PrismDoc / 历史查找）与 `tools` 不可剔；可剔尾部 = `workspace_env` → `reference_sources` → `catalogs` → `bootstrap`。实际撤除顺序是可剔段物理逆序（不设 tier 排名元数据）：

```text
bootstrap → catalogs → reference_sources → workspace_env（最后撤）
```

`_apply_static_shell_budget()` 只看 `truncatable`，从尾部连续整段丢弃，遇到第一个不可剔段即停止，不在段中挖洞，也不把静态段原位替换成磁盘引用，因此保留内容仍是完整静态前缀。

`build_frozen_prefix(budget=s_budget)` 在静态壳构建时执行一次尾部裁剪；
`turn_preparation` 随后使用同一个 `ResolvedBudget` 和 `s_budget` 对当前布局做分区预算编排。
动态区和结果区可以按信息价值排序、持久化为 `<context-block-ref>` 引用或丢弃，不适用静态壳的
字节前缀约束。

被丢弃的静态段名按丢弃顺序写入 `SystemPromptSectionState.dropped_sections`，随检查点保存，
并在运行终结的 durable 收敛中保留。它区分“被预算裁掉”和“本来不存在”；静态段没有段内
`truncated` / `exhausted` 状态。

`workspace` 段只承载工作区契约，不扫描目录。目录与文件由 `glob`、`grep`、`read` 等工具
按需获取，避免大目录扫描成本和目录变化频繁改写冻结前缀。

### 结果区预算

`_result_budget.py` 中的聚合公式：

```text
工具结果聚合字符预算 = dynamic × RESULT_DYNAMIC_CHARS_FACTOR
ContextBlock 聚合 token 预算 = token_budget × CHARS_PER_TOKEN × CONTEXT_BLOCK_RATIO
```

`RESULT_DYNAMIC_CHARS_FACTOR = 4`、`CHARS_PER_TOKEN = 4`、`CONTEXT_BLOCK_RATIO = 0.6`。
聚合预算随 `dynamic` 单调变化，不设固定字符下界。

单个工具结果的 UTF-8 字节数超过 `resolved_budget.result_skeleton_bytes` 时，先转成结构骨架：
保留错误状态、内容类型和 `structuredContentKeys`，并标记结果已压缩。其余结果按材质执行
持久化、语义压缩、LLM 摘要、聚合裁剪或引用预览。

### 段级展示上限

这些常量只约束对应属主模块的展示或注入，不参与窗口几何：

| 常量 | 值 | 属主模块（相对 `engine/`） |
|---|---:|---|
| `RESULT_PER_RESULT_CHARS` | 8000 字符 | `compression/_result_budget.py` |
| `RUNTIME_STATUS_MAX_CHARS` | 500 字符 | `execution/query/_turn_helpers.py` |
| `L1_SNAPSHOT_TOKEN_CAP` | 650 token | `execution/query/turn_preparation.py` |
| `DOC_INLINE_PER_DOC_TOKENS` | 2500 token | `execution/skills/doc_inline.py` |
| `DOC_INLINE_TOTAL_TOKENS` | 7500 token | `execution/skills/doc_inline.py` |
| `MAX_CONSTRAINTS` | 4 条 | `execution/request/system_prompt.py` |
| `REINJECT_FILE_TOKENS` | 3200 token/文件 | `compression/file_reinjection.py` |
| `PROFILE_MAX_CHARS` | 4000 字符 | `execution/request/system_prompt.py` |
| `PACKAGE_LIST_LIMIT` | 5 条 | `execution/request/system_prompt.py` |
| `PACKAGE_DESC_TOKENS` | 30 token | `execution/request/system_prompt.py` |
| `SUBAGENT_DESC_TRUNCATE` | 100 字符 | `execution/request/system_prompt.py` |
| `ATTACHMENT_CHAR_BUDGET` | 30000 字符 | `execution/request/attachments.py` |

### 治理与缓存常量

常量定义在唯一消费它的模块；跨模块共享时才提升位置。下表是主要策略值，不是 YAML 配置项。

| 域 | 常量与位置 |
|---|---|
| 窗口与档位 | `UNKNOWN_WINDOW_TOKENS`、`RESERVE_FLOOR`、`RESERVE_CAP_DIVISOR`、`KEEP_RECENT_CAP_RATIO`、`PROFILE_THRESHOLD_SMALL/LARGE`、`PROFILE_TABLE`、`TOOL_RESULT_SKELETON_BYTES_PER_TOKEN`（`compression/zone_budget.py`） |
| 压缩治理 | `MAX_COMPACTIONS_PER_SESSION=8`、`MAX_COMPACTION_RETRIES=2`、`MAX_OVERFLOW_RETRY=1`、`MIN_INTERVAL_ENTRIES=25`、`MAX_CONSECUTIVE_FAILURES=3`、`EMERGENCY_RATIO=0.90`、`OVERFLOW_FILL_RATIO=0.99`（`compression/history_compaction.py`） |
| 压缩评估 | `DEFAULT_THRESHOLD=0.75`（`compression/compaction.py`）；`GROWTH_P75_QUANTILE=0.75`（`history_compaction.py`） |
| 预测触发 | `PREDICTIVE_HORIZON=3`、`PREDICTIVE_MIN_SAMPLES=4`（`compression/orchestrator.py`） |
| 软预算 | `SOFT_BUDGET_WARNING_RATIO=0.90`、`SOFT_BUDGET_TERMINATE_RATIO=0.95`，分母均为 `effective_window`（`compression/_soft_budget.py`） |
| PTL 重试 | `MAX_PTL_RETRIES=3`、`PTL_MIN_KEEP_DIVISOR=2`（`compression/_ptl_retry.py`） |
| 分块摘要 | `CHUNK_BUDGET_NUMERATOR=2`、`CHUNK_BUDGET_DENOMINATOR=3`（`compression/history_compactor.py`） |
| 摘要输出 | `SUMMARY_MAX_TOKENS_RATIO=0.8`、重试比例 `0.5`（`compression/summary_engine.py`）；`DEFAULT_COMPACTION_TIMEOUT_SECONDS=900.0`（`schema/config/config.py`） |
| 工具历史 | `TOOL_RESULT_KEEP_RECENT` 分档表、`TOOL_RESULT_KEEP_RECENT_DEFAULT=3`、`TOOL_CALL_SUMMARY_MAX_CHARS=200`（`context/microcompact.py`） |
| 静态壳缓存 | `MAX_STATIC_ENTRIES=64`（`execution/query/_static_context_types.py`；壳缓存 key 为 `ShellCacheKey` 18 元组，含 identity/preferences/bootstrap/expert_positioning digest，会话级 LRU，key 分层/跨会话共享未做）、`MIN_CACHE_TOKENS=1024`、`MAX_CACHE_BREAKPOINTS=2`（`compression/cache_block_packing.py`） |
| 文件与记忆 | `REINJECT_MAX_FILES=5`（`compression/file_reinjection.py`）、`BOOTSTRAP_FILE_WARN_BYTES=10240`（`compression/bootstrap.py`）、`MEMORY_TASK_NOTE_MAX_CHARS=160`（`compression/memory_selector.py`）、`ARCHIVE_CACHE_MAX_ENTRIES=200`（`compression/memory_retriever.py`） |

`EMERGENCY_RATIO` 的分母是 `h`，不能与软预算的 `effective_window` 比例合并。

## 压缩治理、溢出与回退

### 触发与配额

历史压缩由预压缩评估、预测性触发、工作集压力、手动压缩和溢出恢复进入 `try_compaction()`。
检查点记录 `gate`、`reason`、`will_retry`；`gate` 由各调用点显式传入，用于记录本次压缩路径。
回合前 `prepare_turn` / 历史预修剪与溢出恢复分别接线。

- 会话中已有 8 次压缩记录后达到 `MAX_COMPACTIONS_PER_SESSION`，返回 `limit-reached`；
- 单次压缩首次失败后最多再试 `MAX_COMPACTION_RETRIES = 2` 次；
- PTL 路径最多重试 `MAX_PTL_RETRIES = 3` 次；
- 溢出后的“压缩并续跑”全会话最多 `MAX_OVERFLOW_RETRY = 1` 次，与 8 次压缩配额分开计数；
- 两次自动压缩之间按会话树条目数应用 `MIN_INTERVAL_ENTRIES = 25` 冷却；
- 连续失败达到 `MAX_CONSECUTIVE_FAILURES = 3` 次打开自动压缩熔断器。

### 摘要门禁与文件清单

`SummaryEngine` 拒绝 `finish_reason = length` 的半截摘要和含工具调用的摘要；压缩层再拒绝空摘要
及缺少 `first_kept_entry_id` 锚点的结果。拒绝通过 `compaction.summary_rejected{reason}` 记录，
被拒绝的摘要不能成为后续检查点。系统保留原历史，或转入确定性的头部截断回退。

纯截断回退以 `details["fallback"] == "truncate"` 和空摘要识别，并渲染明确提示：被丢弃的是完整
消息而非摘要，细节不可恢复，禁止模型编造。

后续压缩继承同一会话分支祖先检查点中的 `<read-files>` / `<modified-files>` 清单并集；文件从读取
变为修改时移入修改清单。续接语由 `will_retry` 决定：自动续跑使用指令式，不续跑使用陈述式，
并随检查点保存、由投影层追加。

### 溢出识别

`classify_overflow()` 先排除限流，再识别三种形态：

| 形态 | 判据 | 后续 |
|---|---|---|
| `error` | 错误文案命中 context-length 标记；限流文案先排除 | 压缩，允许按配额续跑一次 |
| `silent` | 正常 `stop`，但输入 token（含 cache read）超过毛窗口 | 压缩，不重发成功响应 |
| `filled` | `length`、输出为 0，且输入至少为 `0.99 × w` | 按可恢复长度截断处理，允许按配额续跑 |

`OverflowSignal.model` 必须与当前模型一致，其他模型留下的溢出证据不能触发当前模型压缩。
分类使用 `resolved_budget.window`。溢出恢复使用本轮 `PreparedTurn` 携带的预算对象，不会在
client fallback 换模型后自动重新执行 `resolve()`；`same_model` 只拒绝跨模型证据，不等同于预算重建。

### 软预算与工具历史折叠

```text
token_usage / effective_window ≥ 0.90 → 注入警告
token_usage / effective_window ≥ 0.95 → 抛出 SoftBudgetExhaustedError，停止派发新回合
```

警告指标只在警告真正写入 system 后记录；关闭 `enable_soft_budget` 后不再执行强制收尾。
陈旧工具调用可折叠为 `<previous_tool_call>` 占位符，保留工具名和最多 200 字符的参数/结果摘要。

## 前缀缓存与计量

`cache_block_packing.py` 对 `anthropic/`、`claude-`、`bedrock/anthropic.`、
`vertex_ai/claude-` 前缀使用 Anthropic 缓存块；其他模型走 `FlatStringCacheAdapter`，不发送
`cache_control`。缓存行为由模型族自动判定，不提供额外的模型级格式开关。

每段独立成缓存段（`CacheSegment`），**不与相邻段合并**（`stability` 字段与合并逻辑已删）。断点按「自上一断点**累计** ≥ `MIN_CACHE_TOKENS = 1024` 才在该段末打 `cache_control`、打点后重新计数」动态落点，**不锚段边界**；只落 `cacheable` 段。静态上限 `MAX_CACHE_BREAKPOINTS = 2`，与会话尾断点（`inject_cache_control_breakpoints`，自带上限 2）共享请求级 4 硬限。段序与撤除序见「静态壳、动态区与结果区」，装配视角见 [01-execution-engine.md](01-execution-engine.md)。

`ResolvedBudget` 中的 `shell`、`history`、`dynamic` 和常规压缩触发使用本地 token 估算。
provider usage 不回写预算、不修正 `h`，也不参与常规预测或工作集阈值；它只用于溢出恢复中的
`silent` / `filled` 形态识别和漂移观测。`budget.estimate_drift{model}` 在 `actual > 0` 时记录
`actual − estimate`，不参与决策。

主要可观测信号：

- `budget.spec_miss`：模型能力注册表未命中；
- `compaction.summary_rejected{reason}`：摘要门禁拒绝；
- `compaction.predictive_triggered`：预测性压缩；
- `autocompact.*`：触发、成功、失败、连续失败数和熔断状态；
- `soft_budget.warning_injected`、`soft_budget.ratio_at_warning`、`soft_budget.terminate_triggered`；
- `streaming.llm.context_window_pressure`：请求窗口压力日志与指标。

排查时查看 `zone_pressure` 日志中的 `system/dynamic/result/tools` 实际值与上限，以及
`BudgetAuditTrail` 中的裁剪原因。

## 核心组件

### DefaultContextEngine（`engine/compression/context_engine.py`）

上下文引擎的顶层入口，通过 DI 容器组装各子服务。

- **类**：`DefaultContextEngine`
- **核心方法**：
  - `assemble()` — 组装上下文（委托给 AssembleCoordinator）
  - `compact()` — 压缩历史（委托给 HistoryCompactor）
  - `ingest()` — 摄入消息（委托给 StateContextIngestor）
  - `after_turn()` — 回合后处理（状态重建 + 记忆 after_turn）
  - `consolidate_session()` — 合并会话
  - `get_bootstrap()` — 获取引导上下文
  - `get_l1_snapshot()` — 获取 L1 快照
  - `get_session_state()` — 获取会话状态
  - `set_ports()` — 设置运行时端口（持久化/工作目录）
  - `set_session_store()` — 设置会话存储
- **构造方式**：`DefaultContextEngine` 直接实例化，子服务由 `build_context_service_bundle()` 一次组装

### ContextServiceBundle（`engine/compression/context_bundle.py`）

上下文引擎的子服务集合。

- **数据类**：`ContextServiceBundle`
  - `bootstrap_provider`：BootstrapProvider
  - `memory_retriever`：MemoryRetriever
  - `retrieval_audit_log`：RetrievalAuditLogger | None
  - `state_store`：SessionStateStore
  - `assemble_coordinator`：AssembleCoordinator
  - `summary_engine`：SummaryEngine
  - `history_compactor`：HistoryCompactor
  - `context_ingestor`：ContextIngestor
  - `edge_store`：Any
- **构建函数**：`build_context_service_bundle()` — 一站式组装所有子服务
- **Ingestor**：
  - `StateContextIngestor` — 唯一实现，委托给 `SessionStateStore.ingest_message()`；由 `build_context_service_bundle()` 直接构造，`context_engine.py` 与 `execution/loop/tree_writer.py` 均按 `ContextIngestor` 协议调用它

### AssembleCoordinator（`engine/compression/assemble_coordinator.py`）

上下文组装协调器，编排完整的组装流程。

- **类**：`AssembleCoordinator`
- **核心方法**：
  - `assemble()` — 完整组装流程
  - `set_ports()` — 设置运行时端口
  - `set_memory_core_cache()` — 注入记忆核心缓存
  - `set_session_store()` — 设置会话存储
- **内部方法**：
  - `_ensure_session_state_loaded()` — 确保会话状态已加载
- **组装流程**：
  1. 加载持久化制品 + 历史压缩制品 + 持久化记忆状态
  2. 构建 anchor blocks（memory_block + state_block + history_block）
  3. 推断初始 TaskProfile
  4. 构建 EvidenceStrategy
  5. 检索 L2/L3 + archive 证据
  6. 构建 ContextGraph（evidence_runtime）
  7. 格式化记忆块
  8. BudgetOrchestrator 值排序选择
  9. 结果压缩（compact_context_blocks_for_turn）
  10. 动态预算应用
  11. ContextValidatorChain 验证
- **DynamicContextRouter**：意图驱动的配额分配
  - `allocate_quotas()` — 返回 (l2_quota, l3_quota, archive_limit)
  - analyze 模式：L2+3, archive+2, L3-1
  - execute/edit/create 模式：L3+3, L2-1, archive-1

### BudgetOrchestrator（`engine/compression/budget_orchestrator.py`）

预算编排器，管理静态/动态池的 token 分配与溢出处理。

- **类**：`BudgetOrchestrator`
- **核心方法**：
  - `select_non_static_blocks()` — 值排序选择非静态块
  - `apply_context_layout_budgets()` — 应用上下文布局预算
  - `apply_dynamic_budget()` — 应用动态预算
  - `assess_history_compaction()` — 评估历史压缩需求
- **数据类**：
  - `BudgetDecision`（stage, action, reason, zone, block_id, source, before_tokens, after_tokens）
  - `BudgetAuditTrail`（decisions 列表 + 统计方法）
  - `BudgetApplicationResult`（context_layout + audit_trail）
  - `HistoryCompactionAssessment`（should_compact, trigger_budget, threshold_override, ...）
- **静态壳截断**（`_apply_static_shell_budget()`）：从尾部连续整段丢弃，不落盘、不替换引用；段序、撤除顺序和 `dropped_sections` 见「静态壳、动态区与结果区」。
- **动态池截断优先级**（`_apply_priority_budget()`）：l1_snapshot → hooks_prepend → hooks_append → memory_archives → memory_procedures → attachment_guidance → memory_facts → runtime_context；这块按价值排序、允许 persist 为 `<context-block-ref>`（信息零丢失优先于缓存命中）
- **逐级披露**：`truncate_context_block_for_overflow()` — 持久化→替换为引用→丢弃（仅动态/结果区使用）
- **值排序**：`_context_selection_sort_key()` — (value_category, grounding_required, priority_rank, replaceable, tokens)

### HistoryCompactor（`engine/compression/history_compactor.py`）

历史压缩器，将超出预算的对话历史摘要化。

- **类**：`HistoryCompactor`
- **核心方法**：`compact()`
- **压缩流程**：
  1. 检查 abort_event
  2. `has_real_conversation()` — 过滤空对话
  3. `dedupe_duplicate_user_messages()` — 去重
  4. `build_compaction()` — 构建压缩策略（cut_point）
  5. `strip_tool_result_details()` — 剥离工具结果详情
  6. `filter_oversized_messages()` — 过滤超大消息
  7. `SummaryEngine.summarize_messages()` — LLM 摘要
  8. `extract_identifiers()` — 提取技术标识符（路径/哈希）
  9. 构建 PreservationContract + SemanticCapsule
  10. `validate_semantic_capsule()` — 语义保真验证
  11. 返回 CompactResult

### CompressionOrchestrator（`engine/compression/orchestrator.py`）

压缩编排器，管理压缩触发决策、circuit breaker 与预测性触发。

- **类**：`CompressionOrchestrator`
- **核心方法**：`prepare_turn()` — 回合前压缩准备
- **数据类**：`CompressionPreparation`（action, execution_mode, preflight, history_assessment, ...）
- **执行模式**：`must_block` / `may_defer`
- **Circuit Breaker**：
  - `_circuit_breaker_threshold` — 连续失败阈值（默认 3）
  - `_on_failure()` / `_on_recovery()` — 状态转换
  - `compression.orchestrator.circuit_breaker.failures/tripped/recovered` 指标
- **预测性压缩**：
  - `predict_compaction_trigger()` — 基于 p75 增量率预测触发
  - 三层阈值：Predictive（75%）< Emergency（90%）< Passive（100%）
  - `recent_history_tokens` 快照（最多 20 个）

### History Compaction（`engine/compression/history_compaction.py`）

历史压缩的完整执行逻辑，包含 cooldown、checkpoint、carry-forward。

- **核心函数**：
  - `try_compaction()` — 尝试压缩（含 circuit breaker + hook 通知 + PTL 重试）
  - `maybe_pretrim_history()` — 条件触发压缩（含 cooldown 保护）
  - `recover_from_context_overflow()` — 溢出恢复（force=True）
  - `predict_compaction_trigger()` — 预测性触发
- **溢出恢复接线**：`loop/stream.py` 捕获 `LLMErrorCode.CONTEXT_OVERFLOW` 时调用一次 `recover_from_context_overflow()` 并重启本回合；同一 run 内第二次溢出直接终态，避免无限压缩循环。
- **数据类**：`CompactionOutcome`（ok, compacted, error_code, error_message, result, retry_after, overflow_form）
- **Cooldown**：常量 `MIN_INTERVAL_ENTRIES = 25`（`engine/compression/history_compaction.py`，非配置键）
- **Carry-forward**：`carry_forward_missing_sections()` — 确定性章节前向传递
  - `_CARRY_FORWARD_SECTION_NUMBERS = {7}` — 必须前传的章节号
  - `_VOIDED_MARKERS` — voided/superseded/cancelled/retracted/replaced
- **9-Section 格式**：`extract_sections()` / `_section_is_substantive()` / `_is_voided_section()`
- **Fact Sheet 注入**：`_query_messages_for_compaction()` — 压缩时注入不可变事实层
- **Autocompact Breaker**：`AutocompactBreaker`（is_open/increment/reset）

### Result Compaction（`engine/compression/result_compaction.py`）

工具结果压缩器，管理 per-result 的材质检测与压缩策略。

- **核心函数**：
  - `compact_tool_results_for_turn()` — 同步回合压缩
  - `compact_tool_results_for_turn_async()` — 异步回合压缩（含 LLM 摘要）
  - `compact_context_blocks_for_turn()` — ContextBlock 压缩
- **数据类**：
  - `ResultCompactionArtifact`（tool_call, result, material_type, strategies, ...）
  - `ResultCompactionTurn`（artifacts, aggregate_budget_chars, replacement_state）
  - `ContextBlockCompactionArtifact`（block, material_type, strategies, ...）
- **压缩策略链**：
  - `per_result_persist` — 磁盘持久化
  - `semantic_compress` — 语义压缩
  - `per_result_llm_summarize` — per-result LLM 摘要
  - `aggregate_budget_compact` — 聚合预算压缩
  - `reference_preview` — 引用预览
  - `frozen_reference_reuse` — 冻结引用复用
- **材质类型**（`ResultMaterialType`，Literal 类型别名）：command_output / retrieval_list / long_web_page / document_extraction / structured_dataset_preview / generic_text
- **ReplacementDecision**：每次压缩记录替换决策，支持冻结重放

### SummaryEngine（`engine/compression/summary_engine.py`）

摘要引擎，管理 LLM 摘要的 staged 执行与超时保护。

- **类**：`SummaryEngine`
- **核心方法**：`summarize_messages()`
- **内部方法**：`_run_summarizer_guarded()`
- **Staged 摘要**：
  - `split_into_chunks()` — 按 chunk_token_budget 分块
  - `summarize_in_stages()` — 多阶段摘要（每块独立摘要 → 合并摘要）
- **异常**：`CompactionTimeoutError` / `CompactionAbortedError`
- **回退**：`fallback_summary()` — 无 LLM 时的结构化摘要
- **原因码**：不再有独立的分类函数；各返回点直接构造 `CompactResult(reason_code=...)`，取值受 `prismclaw/schema/content/compaction.py` 的 `CompactionReasonCode` 约束
  - compacted / no_compactable_entries / below_threshold / already_compacted_recently / live_context_still_exceeds_target / summary_rejected / summary_failed / handler_error / timeout / aborted / prompt_too_long / compaction_failed / provider_error_4xx / provider_error_5xx / unknown

### Semantic Fidelity（`engine/compression/semantic_fidelity.py`）

语义保真系统，确保压缩不丢失关键不变量。

- **核心函数**：
  - `build_preservation_contract()` — 构建保持契约
  - `build_semantic_capsule()` — 构建语义胶囊
  - `validate_semantic_capsule()` — 验证胶囊（检查 required invariants）
  - `fidelity_metadata()` — 保真元数据
- **数据结构**：PreservationContract + SemanticCapsule + CompressionValidationResult
- **不变量类型**：identifier / fact / constraint / decision / question
- **提取**：`_extract_identifiers()` — 正则提取路径和哈希
- **验证**：required invariants 必须出现在 summary 中

### Hardening（`engine/compression/hardening.py`）

压缩硬化，包含标识符保持指令、分块摘要与 carry-forward。

- **关键常量**：`IDENTIFIER_PRESERVATION_INSTRUCTIONS` — 标识符保持指令
- **关键常量**：`HARDENED_SUMMARIZER_SYSTEM_PROMPT` — 加固摘要提示
  - 包含两条硬约束：用户事实必须存活；已废弃需求必须作为 voided 存活
- **核心函数**：
  - `has_real_conversation()` — 检测真实对话
  - `strip_tool_result_details()` — 剥离工具结果 details 字段
  - `filter_oversized_messages()` — 过滤超大消息
  - `split_into_chunks()` — 按 token 预算分块
  - `summarize_in_stages()` — 多阶段摘要
  - `carry_forward_missing_sections()` — 确定性章节前传
  - `extract_sections()` — 提取 9-Section 编号段落
  - `sanity_check_token_estimate()` — token 估算合理性检查

### Section Retention（`engine/compression/retention.py`）

系统提示段保留策略，只在运行终结、快照落盘前收敛一次。

- **核心函数**：`retain_durable_static_sections(state)` — 保留静态段、丢弃全部动态段，把快照定格到 `lifecycle_phase="durable"`（`cache_break_sections` 同步收敛到仍存在的静态段名）
- **唯一调用方**：`preservation.cleanup_preservation_runtime_on_terminal_exit()`
- **不做的事**：运行中的段集合由每轮重建决定（`execution/query/turn_preparation.py`），不再有 preflight / snapshot / unchanged 三态，也不存在通用的段保留应用函数

### TaskProfileInference（`engine/compression/task_profile_inference.py`）

任务画像推断，从对话内容推断执行模式与材质类型。

- **类**：`TaskProfileInference`
- **核心方法**：
  - `infer(prompt, messages, memory_blocks)` — 一次性推断 `TaskProfile`（含 execution_mode）
- **执行模式推断规则**（`infer` 内部）：
  - tool_turn_seen → "execute"
  - edit/modify/fix/... → "edit"
  - execute/run/apply/... → "execute"
  - create/write/draft/... → "create"
  - review/analyze/why/... → "analyze"
  - 含"?"且无文档/表格 → "answer"
  - requires_grounding → "analyze"
  - 默认 → "mixed"
- **材质检测**：tool_result / code / image / document / text / retrieval_result

### SessionStateStore（`engine/compression/state_store.py`）

会话状态存储，管理会话级的状态持久化与 ContextBlock 构建。

- **类**：`SessionStateStore`
- **核心方法**：
  - `get_state()` / `get_existing_state()` — 获取状态
  - `hydrate_state()` — 从外部补充状态
  - `ingest_message()` — 摄入消息
  - `rebuild_from_messages()` — 从消息重建
  - `build_memory_block()` — 构建记忆 ContextBlock（priority=critical, truncatable=False）
  - `build_context_block()` — 构建上下文 ContextBlock（priority=high, truncatable=True, delta diff）
- **辅助类**：`CompactionCheckpoint` / `take_checkpoint()` — 压缩检查点与回滚

### AssemblyStateBundle（`engine/compression/assembly_state.py`）

组装状态集，管理检索查询的构建。

- **数据类**：`AssemblyStateBundle`（anchor_blocks, merged_state_payload, retrieval_query, anchor_sources）
- **构建函数**：`build_assembly_state_bundle()`
- **检索查询构建**：`build_state_driven_retrieval_query()`
  - 从 task_spec + prompt + state_payload 构建
  - 包含：task_goal, task_mode, primary_goal, decisions, constraints, open_questions, facts, recent_messages
  - `_MAX_SECTION_ITEMS = 4`、`_MAX_RECENT_MESSAGES = 3`

### Evidence Runtime（`engine/compression/evidence_runtime.py`）

证据图构建器，将检索结果组装为 ContextGraph。

- **核心函数**：`build_context_graph()`
- **图结构**：ContextGraph（packets + edges + metadata）
- **边类型**：anchors / supports / supersedes / derived_from / related_to

### Preservation（`engine/compression/preservation.py`）

技能调用态与运行时状态的投影，以及运行终结时的收敛清理。

- **核心函数**：
  - `project_preservation_runtime()` — 投影保持运行时（系统提示段 + 技能调用态同步到 ToolContext）
  - `project_active_skill_invocation()` — 投影技能调用
  - `cleanup_preservation_runtime_on_terminal_exit()` — 终端退出清理
- **段保留活路径**：只有 `cleanup_preservation_runtime_on_terminal_exit()` 一处——调用 `retain_durable_static_sections()` 裁掉动态段、`retain_durable_records()` 收敛技能记录，变更时才回写快照

### BootstrapProvider（`engine/compression/bootstrap.py`）

引导上下文提供器，加载系统指令文件。

- **类**：`BootstrapProvider`
- **核心方法**：`get_bootstrap()`
- **默认文件列表**：/etc/prismclaw/AGENTS.md, ~/.prismclaw/assets/AGENTS.md, .work/AGENTS.md, AGENTS.md 等
- **常量**：`BOOTSTRAP_FILE_WARN_BYTES = 10_240`

### Fact Sheet（`engine/compression/fact_sheet.py`）

结构化事实层，永不压缩、永不丢弃。

- **核心函数**：
  - `load_fact_sheet()` — 从 SessionTree 加载事实表
  - `save_fact_sheet()` — 增量保存事实表（只保存 diff）
  - `render_fact_sheet_text()` — 渲染为可读文本（含 P3-FUS-01 脱敏）
- **VOID 语义**：值为 "VOID" 的键从事实表中移除
- **事实来源**：本模块只负责读写与渲染，没有 LLM 提取路径。事实由 `save_fact_sheet()` 写入的 `CustomEntry("fact_sheet")` 增量条目累积（无变更时不追加），注入侧由 `turn_preparation.py`（每轮）与 `_query_messages_for_compaction()`（压缩时）调用 `load_fact_sheet()` + `render_fact_sheet_text()`

### Digest（`engine/compression/digest.py`）

确定性摘要，用于缓存键与变更检测。

- **核心函数**：
  - `canonicalize_for_digest()` — 规范化（排除时间戳等不稳定键）
  - `canonical_json_dumps()` — 规范化 JSON
  - `digest_hex()` — SHA 摘要
  - `build_tool_pool_id()` — 构建请求工具 schema 指纹

### Dedup（`engine/compression/dedup.py`）

消息去重器，在压缩前消除重复用户消息。

- **核心函数**：
  - `normalize_for_dedup()` — NFC 规范化 + 空白折叠 + 小写
  - `dedupe_duplicate_user_messages()` — 时间窗口去重
- **常量**：
  - `DEFAULT_WINDOW_SECONDS = 60.0` — 去重时间窗口
  - `DEFAULT_MIN_CHARS = 24` — 最小去重字符数

## 关键数据流

### 1. 上下文组装流（Assemble）

```
DefaultContextEngine.assemble()
  → AssembleCoordinator.assemble()
    → _ensure_session_state_loaded() (加载持久化状态)
    → SessionStateStore.build_memory_block() + build_context_block()
    → build_assembly_state_bundle() (构建检索查询)
    → TaskProfileInference.infer() (推断任务画像)
    → MemoryRetriever.build_evidence_strategy() + retrieve_evidence()
    → build_context_graph() (构建证据图)
    → MemoryFormatter.format_blocks_from_packets()
    → BudgetOrchestrator.select_non_static_blocks() (值排序)
    → compact_context_blocks_for_turn() (结果压缩)
    → BudgetOrchestrator.apply_dynamic_budget() (动态预算)
    → ContextValidatorChain.validate_and_transform()
    → 返回 AssembleResult
```

### 2. 历史压缩流（Compact）

```
DefaultContextEngine.compact()
  → HistoryCompactor.compact()
    → dedupe_duplicate_user_messages()
    → build_compaction() (计算 cut_point)
    → strip_tool_result_details() + filter_oversized_messages()
    → SummaryEngine.summarize_messages()
      → split_into_chunks() → summarize_in_stages()
    → extract_identifiers() (技术标识符保持)
    → build_preservation_contract() + build_semantic_capsule()
    → validate_semantic_capsule() (语义保真验证)
    → 返回 CompactResult
```

### 3. 压缩编排流（CompressionOrchestrator）

```
CompressionOrchestrator.prepare_turn()
  → preflight (prepare_turn_callable)
  → _build_compaction_policy() (构建压缩策略)
  → BudgetOrchestrator.assess_history_compaction() (评估)
  → [预测性触发] predict_compaction_trigger()
    → 三层: Predictive(75%) < Emergency(90%) < Passive(100%)
  → [Circuit Breaker] 连续失败 ≥ threshold → 跳过
  → maybe_pretrim_history() (条件触发)
    → [Cooldown] min_interval_entries 检查
    → try_compaction() (含 PTL 重试 + hook 通知)
    → [Carry-forward] carry_forward_missing_sections()
    → [Soft Budget] evaluate_soft_budget()
  → 返回 CompressionPreparation
```

### 4. 工具结果压缩流

```
compact_tool_results_for_turn() / compact_tool_results_for_turn_async()
  → 对每个 result:
    → _materialize_single_result() (持久化决策)
    → _semantic_compact_text() (语义压缩)
    → [async] run_per_result_fork_agent() (per-result LLM 摘要)
  → 聚合预算检查
  → _aggressively_compact() (超预算时激进压缩)
    → _persist_reference() 或 truncate_tool_result()
  → _attach_compaction_metadata()
  → ReplacementDecision 记录
  → 返回 ResultCompactionTurn
```

## 对外接口

| 接口 | 来源 | 说明 |
|------|------|------|
| `DefaultContextEngine.assemble()` | `context_engine.py` | 上下文组装 |
| `DefaultContextEngine.compact()` | `context_engine.py` | 历史压缩 |
| `DefaultContextEngine.ingest()` | `context_engine.py` | 消息摄入 |
| `DefaultContextEngine.after_turn()` | `context_engine.py` | 回合后处理 |
| `DefaultContextEngine.consolidate_session()` | `context_engine.py` | 会话合并 |
| `AssembleCoordinator.assemble()` | `assemble_coordinator.py` | 组装协调 |
| `BudgetOrchestrator.assess_history_compaction()` | `budget_orchestrator.py` | 历史压缩评估 |
| `CompressionOrchestrator.prepare_turn()` | `orchestrator.py` | 压缩准备 |
| `HistoryCompactor.compact()` | `history_compactor.py` | 历史压缩 |
| `SummaryEngine.summarize_messages()` | `summary_engine.py` | LLM 摘要 |
| `compact_tool_results_for_turn()` | `result_compaction.py` | 工具结果压缩 |
| `compact_context_blocks_for_turn()` | `result_compaction.py` | ContextBlock 压缩 |
| `build_preservation_contract()` | `semantic_fidelity.py` | 保真契约 |
| `validate_semantic_capsule()` | `semantic_fidelity.py` | 语义保真验证 |
| `carry_forward_missing_sections()` | `hardening.py` | 章节前传 |
| `BootstrapProvider.get_bootstrap()` | `bootstrap.py` | 引导上下文 |
| `load_fact_sheet()` | `fact_sheet.py` | 加载事实表 |

## 依赖关系

- **LLM Client**：SummaryEngine 摘要、per-result LLM 摘要
- **MemoryStore**：记忆检索（L2/L3/L4）
- **SessionStore**：会话级持久化（SessionTree + CompactionEntry）
- **WorkspaceStore**：引导文件加载
- **EdgeStore**：证据图构建
- **Redis**：记忆检索缓存、归档缓存
- **CompressionRuntimeState**：运行时状态（circuit breaker、预测快照、breaker 状态）
- **ContextValidatorChain**：上下文安全验证
- **SandboxPolicy**：MCP sandbox 集成
- **jieba**：中文分词（Attribution）
