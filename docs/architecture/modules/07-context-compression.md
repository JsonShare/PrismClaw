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
- **静态壳截断**（`_apply_static_shell_budget()`）：只从尾部**连续整段丢弃**，遇到第一个不可剔段即停。撤除序就是段序倒序：bootstrap → catalogs → reference_sources → workspace → tools（`truncatable=False` 的 role / expert / principles / rich_output / delegation / data_safety / expert_discovery 排在前，不进候选）。不落盘、不替换引用——任何原位改写都会让壳不再是上一次全壳的字节前缀（INV5/验收 13）。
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
- **预测性压缩**（v4.0）：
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
- **数据类**：`CompactionOutcome`（ok, compacted, error_code, error_message, result）
- **Cooldown**：常量 `MIN_INTERVAL_ENTRIES = 25`（`engine/compression/history_compaction.py`，非配置键）
- **Carry-forward**（C-1）：`carry_forward_missing_sections()` — 确定性章节前向传递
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
  - `carry_forward_missing_sections()` — 确定性章节前传（C-1）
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

## 配置项

以下为 `agent.context.compaction.*` 的**全部**真实键（与 `CompactionConfig` /
`CompactionSafetyConfig` 逐字对齐；两者均为 `extra="forbid"`，写错键启动即失败）。

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `model` | null | 摘要使用的模型；null 表示沿用主对话模型。只影响历史摘要那一次 LLM 调用，**不改变主回合的上下文几何** |
| `timeout_seconds` | 900.0 | 单次压缩的安全超时（秒） |
| `safety.enable_autocompact_breaker` | true | Kill switch：连续失败熔断 |
| `safety.enable_soft_budget` | true | Kill switch：软预算告警/终止 |

只有四个键，因为它们是**外部约束**（调哪个模型、等多久）与**应急开关**（不改代码就能关掉
某条自动行为），剩下的东西全都不该进配置：

- **几何量**（保留最近段、结果区上界）由 `ResolvedBudget` 按激活模型窗口派生——换一个小窗口
  模型不应该需要同步改 yaml；
- **算法形状**（预测轮数、冷却条目数、熔断次数、分块比例、PTL 保留量）是常量，见下表；
- **提示词正文**随包发布，见 `engine/compression/prompts/`。

上一版这里有 9 个顶层键 + 6 个子模型（`chunk_token_budget`、`ptl_min_keep_tokens`、
`microcompact_*`、`history.*`、`safety.max_consecutive_failures`、`safety.soft_budget.*`
共 19 行）。那些键几乎全部只被一处代码读取、没有一个部署改过，留成配置只会制造
「代码默认值 vs 配置默认值」两个真值源。

`agent.context` 在 `ContextConfig.extra="forbid"` 下**只接受 `compaction` 一个键**：窗口、预留、
分区比例、档位阈值全部由激活模型的 `capabilities` 与 `zone_budget` 推导。因此不存在
`threshold` / `system_budget` / `dynamic_budget` / `result_budget` / `history_budget` 这类
"预算面"配置项——写进 yaml 会在启动时报 `extra_forbidden`。同理，压缩超时不是
`compaction_timeout_s` 而是 `timeout_seconds`，断路器阈值不是一个配置键而是常量
`MAX_CONSECUTIVE_FAILURES`。

以下是**模块常量而非配置键**（要改得改代码，位置见右列，写进 yaml 无效）。
每个常量只在**唯一消费它的模块**里定义一次；不存在集中常量表：

| 常量 | 值 | 位置 |
|------|----|------|
| `DEFAULT_THRESHOLD` | 0.75 | `engine/compression/compaction.py` |
| `EMERGENCY_RATIO` | 0.90 | `engine/compression/history_compaction.py` |
| `SOFT_BUDGET_WARNING_RATIO` | 0.90 | `engine/compression/_soft_budget.py` |
| `SOFT_BUDGET_TERMINATE_RATIO` | 0.95 | `engine/compression/_soft_budget.py` |
| `MIN_INTERVAL_ENTRIES` | 25 | `engine/compression/history_compaction.py` |
| `MAX_CONSECUTIVE_FAILURES` | 3 | `engine/compression/history_compaction.py` |
| `PREDICTIVE_HORIZON` | 3 | `engine/compression/orchestrator.py` |
| `PREDICTIVE_MIN_SAMPLES` | 4 | `engine/compression/orchestrator.py` |
| `MAX_PTL_RETRIES` | 3 | `engine/compression/_ptl_retry.py` |
| `MAX_COMPACTIONS_PER_SESSION` | 8 | `engine/compression/history_compaction.py` |
| `CHUNK_BUDGET_NUMERATOR` / `CHUNK_BUDGET_DENOMINATOR` | 2 / 3 | `engine/compression/history_compactor.py` |
| `PTL_MIN_KEEP_DIVISOR` | 2 | `engine/compression/_ptl_retry.py` |
| `BOOTSTRAP_FILE_WARN_BYTES` | 10240 | `engine/compression/bootstrap.py` |
| `DEFAULT_COMPACTION_TIMEOUT_SECONDS` | 900.0 | `schema/config/config.py`（与 `compaction.timeout_seconds` 的默认值同一处） |
| `TOOL_RESULT_KEEP_RECENT` | 按工具分档 | `engine/context/microcompact.py` |
| `ARCHIVE_CACHE_MAX_ENTRIES` | 200 | `engine/compression/memory_retriever.py` |
