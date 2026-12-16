# 上下文窗口配置清单（对齐代码实测状态）

> 本文**只写代码实测状态**，不写设计意图。凡本文与代码不符，以代码为准并修本文。
> 设计论证与取舍见 `context-window-sdd.md`；实施状态见其 §11.5。
>
> 核验方式（改本文前先跑一遍）：
>
> ```bash
> cd backend && PYTHONPATH=src python -c "
> from prismclaw.schema.config.config import CompactionConfig
> from prismclaw.engine.context.context_constants import SEGMENT_CAPS, PROFILE_TABLE
> print(list(CompactionConfig.model_fields)); print(SEGMENT_CAPS); print(PROFILE_TABLE)"
> ```

---

## ① 用户可配

### 1.1 `agent.context` — 只有 `compaction` 一个键

```yaml
agent:
  context:
    compaction:
      # 见 1.3
```

`ContextConfig` 是 `extra="forbid"`：`agent.context` 下写任何其它键（**包括已删除的
`budget`**）都会在启动时 `ValidationError`，而不是被静默忽略。

> **作用域边界（实测）**：`extra="forbid"` 覆盖 `agent.context` 与 `compaction` 两层
> （`CompactionConfig.model_config` 与 `CompactionSafetyConfig.model_config` 均为
> `{"populate_by_name": True, "extra": "forbid"}`）。`compaction` 内写未知键同样报
> `extra_forbidden`，不存在"静默丢弃"这一层。

窗口、输出预留、动态区、分区全部**零配置**：由 `models.yaml` 的模型条目 + `zone_budget`
的档位比例推导，没有任何可写数值。

### 1.2 模型面：`models.yaml` 的模型条目（窗口的唯一事实源）

| 键 | 状态 | 说明 |
|---|---|---|
| `context_window` | 保留 | `w ≡ 该模型的 context_window`；缺失 → `UNKNOWN_WINDOW_TOKENS`(32768) 兜底。无 override、无放大路径 |
| `max_output_tokens` | 保留 | 参与 `r` 推导 |

**要改窗口或输出预留，改这里**——`agent.context` 下已无任何预算数值键。

### 1.3 压缩面：`agent.context.compaction` — 4 个键

```yaml
compaction:
  model: null                    # 摘要模型；null = 沿用主对话模型
  timeout_seconds: 900.0         # 单次压缩的安全超时
  safety:
    enable_autocompact_breaker: true
    enable_soft_budget: true
```

实测 `list(CompactionConfig.model_fields) == ['model', 'timeout_seconds', 'safety']`、
`list(CompactionSafetyConfig.model_fields) == ['enable_autocompact_breaker', 'enable_soft_budget']`。

**为什么只剩四个**（INV13 / D30）：留下的是**外部约束**（调哪个模型、等多久）与
**应急开关**（不改代码、不重启就能关掉某条自动行为）。其余全部移出配置面：

| 曾经是配置键 | 现在是什么 | 为什么 |
|---|---|---|
| `history.min_interval_entries`(25) | 常量 `MIN_INTERVAL_ENTRIES` | 算法形状，无人调过 |
| `history.preamble_no_tools`(true) | **不变量**：摘要永不许调工具 | 留开关等于允许"让摘要器去调工具"这种错配置 |
| `history.predictive_horizon`(3) / `predictive_min_samples`(4) | 常量 `PREDICTIVE_HORIZON` / `PREDICTIVE_MIN_SAMPLES` | 算法形状 |
| `history.prompt.enabled` / `template` / `strip_analysis_block` | 随包发布的提示词（`engine/compression/prompts/`） | 提示词正文不该是部署参数 |
| `tool_results.per_result_summary.*`（4 键） | `RESULT_MATERIAL_CAPS` 分档 + 常量 | 与段级 cap 双源 |
| `safety.max_consecutive_failures`(3) | 常量 `MAX_CONSECUTIVE_FAILURES` | 熔断阈值不是应急手段，"调成 4"不解决线上问题 |
| `safety.soft_budget.warning_ratio`(0.9) / `terminate_ratio`(0.95) / `warning_template` | 常量 `SOFT_BUDGET_WARNING_RATIO` / `SOFT_BUDGET_TERMINATE_RATIO` + 内置文案 | 同上 |
| `ptl_min_keep_tokens`(6400) | 由 `keep_recent / PTL_MIN_KEEP_DIVISOR` 派生 | 几何量必须随窗口走，固定值在小窗口上等于"保留全部" |
| `chunk_token_budget`(8000) | 由 `keep_recent × CHUNK_BUDGET_NUMERATOR/DENOMINATOR` 派生 | 同上 |
| `microcompact_keep_recent` / `microcompact_mode` | 常量 `TOOL_RESULT_KEEP_RECENT` 分档表 | 分档按工具类型定，不是部署参数 |
| `history.keep_recent_tokens` | **早已删除**（A3），由 `ResolvedBudget.keep_recent`（`working_set_ratio × h`）派生 | 保留最近段是几何量 |

---

## ② 代码常量（不在配置面）

### 2.1 档位表（按 `w` 自动选）

```
w < 65536          → conservative
65536 ≤ w < 262144 → balanced      # 含 131072
w ≥ 262144         → aggressive
```

| profile | `output_ratio` | `dynamic_ratio` | `system_cap_ratio` | `working_set_ratio` | `compact_trigger` |
|---|---|---|---|---|---|
| `conservative` | 0.25 | 0.06 | 0.20 | 0.06 | 0.60 |
| **`balanced`** | 0.1875 | 0.09375 | 0.25 | 0.0916 | 0.65 |
| `aggressive` | 0.125 | 0.125 | 0.30 | 0.15 | 0.75 |

`balanced` @ `w=131072`、实测壳 6400：`r=24576`、`d=12288`、`s_budget=32768`、
`h=89600`、`keep_recent=8207`、触发点 `0.65×h=58240`。

### 2.2 `SEGMENT_CAPS`（12 项，段级展示上限，不参与几何）

| 键 | 值 | 单位 |
|---|---|---|
| `result_per_result_chars` | 8000 | 字符 |
| `runtime_status` | 500 | token |
| `l1_snapshot` | 650 | token |
| `doc_inline_per_doc_tokens` | 2500 | token |
| `doc_inline_total_tokens` | 7500 | token |
| `max_constraints` | 4 | 条 |
| `reinject_file_tokens` | 3200 | token/文件 |
| `profile_max_chars` | 4000 | 字符 |
| `package_list_limit` | 5 | 条 |
| `package_desc_tokens` | 30 | token |
| `subagent_desc_truncate` | 100 | 字符 |
| `attachment_char_budget` | 30000 | 字符 |

> 已删除 9 项旧分区 cap（`bootstrap`/`persona`/`catalogs`/`reference_sources`/`workspace`/
> `tools`/`tool_result_bytes`/`summary_tool_result_chars`/`l1_snapshot_lines`）：几何按档位
> 比例给 `s_budget` 后，这些逐段 cap 全仓零查找点（同名字符串只是 section 名）。

### 2.3 由 `h` 派生的运行期参数（不可配）

```
keep_recent  = working_set_ratio × h           # complete() 用实测壳长重算
compact_at   = compact_trigger × h             # 历史压缩触发点
ptl_min_keep = keep_recent / PTL_MIN_KEEP_DIVISOR
chunk        = keep_recent × CHUNK_BUDGET_NUMERATOR / CHUNK_BUDGET_DENOMINATOR
```

`ptl_min_keep_tokens`(6400) 与 `chunk_token_budget`(8000) 曾经是 `agent.context.compaction`
下的两个配置键，B1② 把它们收进常量表并按上式派生——固定值在 `w ≲ 8K` 上会退化为
"保留全部"，即几何量被部署参数压过。

### 2.4 单一常量表 `context_constants.py`（实测 68 个导出）

> 核验：`PYTHONPATH=src python -c "import prismclaw.engine.context.context_constants as c; print(len(c.__all__))"`
> 逐项以 `__all__` 为准，下表只按域分组举例，不重复抄名单。

| 分组 | 代表常量 |
|---|---|
| 窗口/预留 | `UNKNOWN_WINDOW_TOKENS`(32768)、`RESERVE_FLOOR`(1024)、`RESERVE_CAP_DIVISOR`(4) |
| 档位 | `select_profile`、`PROFILE_TABLE`、`SEGMENT_CAPS`（§2.2） |
| 保留最近段 | `KEEP_RECENT_CAP_RATIO`(0.5) |
| 压缩阈值（分母不同，不得合并） | `DEFAULT_THRESHOLD`(0.75)、`EMERGENCY_RATIO`(0.9)、`GROWTH_P75_QUANTILE`(0.75)、`SOFT_BUDGET_WARNING_RATIO`(0.9)、`SOFT_BUDGET_TERMINATE_RATIO`(0.95) |
| 压缩治理 | `MIN_INTERVAL_ENTRIES`(25)、`MAX_CONSECUTIVE_FAILURES`(3)、`PREDICTIVE_HORIZON`(3)、`PREDICTIVE_MIN_SAMPLES`(4)、`MAX_COMPACTIONS_PER_SESSION`(8)、`MAX_COMPACTION_RETRIES`(2)、`MAX_OVERFLOW_RETRY`(1)、`OVERFLOW_FILL_RATIO`(0.99) |
| PTL 重试 | `MAX_PTL_RETRIES`(3)、`PTL_MIN_KEEP_DIVISOR`(2) |
| 分块摘要 | `CHUNK_BUDGET_NUMERATOR`(2) / `CHUNK_BUDGET_DENOMINATOR`(3)、`SUMMARY_MAX_TOKENS_RATIO`(0.8)、`SUMMARY_MAX_TOKENS_RATIO_RETRY`(0.5) |
| 摘要超时 | `DEFAULT_COMPACTION_SAFETY_TIMEOUT_S`(900.0) |
| 缓存 | `MAX_STATIC_ENTRIES`(64)、`MIN_CACHE_TOKENS`(1024) |
| 换算 | `CHARS_PER_TOKEN`(4) |
| 结果压缩 | `RESULT_DYNAMIC_CHARS_FACTOR`(4)、`CONTEXT_BLOCK_RATIO`(0.6)、`RESULT_MATERIAL_CAPS`、`RESULT_MATERIAL_SQUEEZE_CAPS`、`TOOL_RESULT_KEEP_RECENT`、`RESULT_TRUNCATE_*` |
| 语义摘要抽取 | `SEMANTIC_SUMMARY_*`（14 项） |
| 回退摘要 | `FALLBACK_SUMMARY_*`（4 项） |
| 溢出/限流识别 | `CONTEXT_LENGTH_ERROR_MARKERS`、`RATE_LIMIT_TOKENS_MARKER` |
| 记忆选择器 | `MEMORY_TASK_NOTE_MAX_CHARS`(160) |
| 其它 | `BOOTSTRAP_FILE_WARN_BYTES`(10240)、`REINJECT_MAX_FILES`(5)、`TOOL_RESULT_SKELETON_BYTES_PER_TOKEN`(2) |

> **结果区已无绝对下界**（B3①）：`RESULT_MIN_CHARS`(2000) 与 `RESULT_MIN_BLOCK_CHARS`(1200)
> 已删除。旧实现 `max(2000, dynamic × 4)` 在 `w=2048`（`d=122`）上给出 2000 字符的聚合预算，
> 等于 `effective_window` 的 130%——预算比整个窗口还大。现在聚合预算纯派生
> `dynamic × RESULT_DYNAMIC_CHARS_FACTOR`，随窗口单调、无平台期。

---

## ③ 已删除（迁移对照）

### 3.1 预算面 6 键 → 0 键（`agent.context.budget` 整块已不存在）

| 删除 | 归于 |
|---|---|
| `window_tokens` | `models.yaml` 的 `context_window` / 32768 兜底 |
| `system_zone_tokens` | `system_cap_ratio × w`（`s_budget`） |
| `dynamic_zone_tokens` | `dynamic_ratio × w` |
| `output_reserve_tokens` | `r` 公式 + 模型 `max_output_tokens` |
| `history_floor_min` / `history_floor_divisor` | 删除（`h` 是余量，无地板语义） |
| `ContextBudgetConfig`（类） | **删除**；`agent.context` 的 `extra="forbid"` 继续拦旧键 |

### 3.2 压缩面：真正已删的

| 删除 | 说明 |
|---|---|
| `predictive_threshold` | 与档位 `compact_trigger` 重复；`HistoryCompactor` 改用 override/`DEFAULT_THRESHOLD` |
| `tool_results.per_result_char_cap` | 值与 `SEGMENT_CAPS["result_per_result_chars"]` 重复 |
| `tool_results.aggregate_char_budget` | 零读取，改由动态区推导 |
| `context_blocks.*`（整块 `ContextBlockBudgetConfig`） | 零读取，由 `CONTEXT_BLOCK_RATIO` 等常量承担 |
| `summary_output_token_cap` | 零读取 |
| `history.keep_recent_tokens` | A3：双源合并为 `ResolvedBudget.keep_recent`（`working_set_ratio × h`）派生 |
| `history.min_interval_entries` / `preamble_no_tools` / `predictive_horizon` / `predictive_min_samples` | B1②：全部收进常量表（`MIN_INTERVAL_ENTRIES` 等），`preamble_no_tools` 升为不变量 |
| `history.prompt.enabled` / `template` / `strip_analysis_block` | B1②：提示词随包发布，不再是部署参数 |
| `tool_results.per_result_summary.*`（4 键） | B1②：`RESULT_MATERIAL_CAPS` 分档 + 常量 |
| `safety.max_consecutive_failures` / `safety.soft_budget.*`（3 键） | B1②：常量 `MAX_CONSECUTIVE_FAILURES` / `SOFT_BUDGET_*` + 内置文案 |
| `ptl_min_keep_tokens` / `chunk_token_budget` | B1②：由 `keep_recent` 派生（§2.3） |
| `microcompact_keep_recent` / `microcompact_mode` | B1②：`TOOL_RESULT_KEEP_RECENT` 分档表 |
| `HistoryCompactionConfig` / `SoftBudgetConfig` / `ToolResultCompactionConfig` / `PerResultSummaryConfig`（4 个类） | B1②：连同 6 个子模型一起删除 |

> **现在只有 4 个键**（§1.3）：`model` / `timeout_seconds` /
> `safety.enable_autocompact_breaker` / `safety.enable_soft_budget`。上表里"B1②"的那些键
> 全部有活消费者，但消费者改吃常量表——**有消费者不等于必须是配置**，判断标准是
> "换模型时需不需要跟着改"。
>
> `tool_results.per_result_summary.target_chars` 从未存在于 schema。

### 3.3 子额度与死代码

| 删除 | 归于 |
|---|---|
| `subcaps.{runtime_status, l1_snapshot, doc_inline_*, max_constraints, reinject_file_tokens}` | 并入 `SEGMENT_CAPS`（D31） |
| `schema/config/compaction_defaults.py`（整文件） | 对应配置键已删，成为无主默认值 |
| 内联魔数 `emergency_ratio=0.90`、`ratio=0.6`、`max_constraints=4`、`MAX_ENTRIES=32` | 改从 `context_constants` 导入 |

---

## 4. 一页速查

```
用户可配：agent.context.compaction（4 个键）+ models.yaml 的模型条目
预算面：  零配置。写 agent.context 下任何非 compaction 键 → 启动失败

窗口          → models.yaml 的 context_window（唯一事实源）
输出预留      → output_ratio × w，再被 max_output_tokens 与 w/4 钳制
选档          → 由窗口自动（<64K / <256K / ≥256K）
动态区/壳上限 → 档位比例 × w
历史预算 h    → w − r − 实测壳 − d − tools
keep_recent   → working_set_ratio × h（实测壳收口后重算）
压缩触发      → compact_trigger × h
所有固定值    → 只在 context_constants.py 定义一次

cache_control_format → 不存在（旧文档虚构，代码中无此字段）
```
