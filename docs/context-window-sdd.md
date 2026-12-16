# 上下文窗口与预算系统 — 最终方案与实施规格（SDD v5.5：批判审查修订版）

> **状态**：最终设计，v5.5 定稿。可直接据本文实施与验收。  
> **v5.3**：澄清「精简配置 ≠ 零配置」，预算 0 键 + compaction 4 键，`subcaps` 与魔数收敛（D30–D32）。  
> **v5.4**：上下文域业务代码**零硬编码**——三层归属、Resolver 单一入口、签名禁默认、lint 拦截（D33/INV14）。  
> **v5.5（批判审查修订）**：撤回虚假的 P1 等价承诺；修正 working_set 口径错配；
> 闭环幽灵配置读取；降级"激活模型"为"请求预备期模型"；前置闸转为待设计；
> 拆分 forbid 与阈值分母（D34–D39）。**这是行为重基线，不是行为等价。**  
> **v5.6（落地修订）**：`context_constants.py` 集中常量表**已删除**——实测 77 个常量里
> 51 个只有一个消费方、4 个零消费方，集中文件未实现单一来源，只把散落魔数换成集中堆放。
> 现行规则为**常量归属唯一消费它的模块**。§3.5 整节作废、INV13/INV14 定位已修订；
> 当前常量清单见 `context-config-reference.md` §2.2 / §2.4。  
> **上游依据**：`context-layout-design.md`（设计推理）、`context-window-competitor-survey.md`（四家竞品逆向）、
> `context-window-pi-survey.md`（pi-mono 源码级调研）、`context-open-questions.md`（决策台账）。  
> **代码基线**：本文所有文件路径与符号已在本机 `backend/src/prismclaw/` 核对存在；行号为核对时的位置，
> 实现时以符号名为准（行号会漂移，符号名不会）。  
> **术语**：`w` 窗口、`r` 输出预留、`s` 静态壳实测长度、`s_budget` 壳上限、`d` 动态区、
> `tools` 工具 wire 成本、`h` 历史预算（余量）、`keep_recent` 工作集。

---

## 0. 本方案一句话

**精简配置，不是零配置：预算面 0 键（窗口来自请求预备期选定的模型），compaction 只留 4 个真开关；
几何是一条算术恒等式；裁剪只有一个发生点；计量只有一个来源；固定值单一定义、业务代码零字面量。
这是一次行为重基线（working_set 从 12000 绝对值改为 `ratio×h` ≈ 7600–8000），不是行为等价。** 
压缩前置闸待重新设计（P4 依赖）。任何异常都能在 `/api/health` 与指标里一分钟内定位。

---

## 1. 范围

### 1.1 纳入

1. 窗口真实值解析：**恒等于请求预备期模型的 `context_window`** → 缺登记用 32768 兜底，运行期不查网络。
2. 配置 schema：**预算面 0 键**（自适应）+ **compaction 精简到 4 键**（真开关）；删除 14+ 个数值键。
3. 预算几何：配置期/请求期两段式推导，产出唯一的 `ResolvedBudget`。
4. 段级字符上限：建壳期对每段独立 cap；**原 `subcaps` 5 键并入同一张 cap 表**。
5. 裁剪单点：只在每请求 `turn_preparation` 裁剪，结果保持全壳的字节前缀。
6. 缓存：按模型能力 `cache_control_format` 决定是否发 `cache_control`。
7. 压缩生命周期：状态机 + 产物外壳 + 双闸 + 溢出三形态 + 摘要门禁 + 次数上限。
8. **常量收敛**：所有固定值只在其**属主模块**定义一次（v5.6 起；集中文件 `context_constants.py` 已删除），消灭「配置 vs 代码默认」双源与散落魔数。
9. 可观测性：压力比、截断上报、压缩状态、估算漂移。

### 1.2 明确不做

- **不做运行期窗口回查**：不引入 `litellm.get_model_info` 或任何网络兜底（INV4）。
- **不在预算层暴露窗口旋钮**：窗口恒等于**请求预备期模型**的 `context_window`，预留与档位由公式推导（D29/D36）。要改窗口改该模型的 `models.yaml` 条目，要改预留改其 `max_output_tokens`。
- **不做零配置**：compaction 保留 4 个真开关（熔断 kill switch、摘要模型、超时）；删的是"系统能自己算的键"，不是删所有键（D30–D32）。
- **不做逐段自动降级**：段超限不换模型（D18）。
- **不做第二套 token 计量**：provider `usage` 只做观测，不做决策（INV9）。
- **不改缓存断点形态（已决）**：维持稳定段固定 1–2 个断点，不跟随 pi 的尾部滚动（V3 已确认；历史非 append-only）。

---

## 2. 不变量（实现时必须逐条断言）

| ID | 不变量 | 断言位置 |
|---|---|---|
| INV1 | 快照唯一：`Settings` 与 spec 注册表各只有一个版本，写回/`force_reload` 后所有持有者同值；预算分母 = 该模型在该版本中的 `window` | 装配期 + 每请求 |
| INV2 | 几何恒等式：`s + d + r + tools + h ≡ w`；`s` 是**实测值**不是 `min()` 名义值；`keep_recent + r + s + d + tools ≤ w`。**v5.5 口径修正**：`keep_recent = ratio × h`（不是 `× w`）；`ratio=0.0916` 是按旧 `×w=12000` 校准的，**新值约 7600–8000，属行为重基线** | 配置期（`budget_floor`）+ 请求期（实测 `s`） |
| INV3 | 预留与钳制同源：`client` 的 `max_tokens` 钳制读同一份 `ResolvedBudget`，不回读 `get_model_spec()`；预算面零旋钮后两者天然同源。**v5.5**：fallback 改变模型时钳制必须重算（见 INV4） | 请求层 |
| **INV4** | **请求预备期模型是窗口来源**：`w ≡ prepared_model.context_window`——`context_preparation` 拿到的 `effective_model` 参数（该阶段已确定，是真实决策点）。无 override、无放大路径。缺登记 → 32768 + 计数。运行期不查网络。**v5.5 修正**：不宣称"激活模型"——client 层 fallback 发生在预算算完之后，时序上来不及重算；fallback 换模型走 `over_window` 溢出回收路径重建预算（INV15） | 窗口解析（配置期断言 + 每请求复断） |
| **INV15** | **fallback 后预算重建（v5.5）**：client 层实际模型与 `prepared_model` 不同且窗口更小时，溢出回收必须先用新模型窗口重建 `ResolvedBudget`，再决定是否压缩；不得沿用旧预算判断 | 溢出回收路径 |
| **INV12** | **预算面零旋钮（v5.2）**：`profile`/`window_override`/`reserve_override` 全部删除；档位由 `w` 自动选、`r` 由公式推导，用户不配任何窗口数值 | schema 层禁止这些键（`extra="forbid"`） |
| **INV13** | **精简配置 + 常量单源（v5.3，定位 v5.6 修订）**：compaction 只保留 4 个真开关（`enable_soft_budget`/`enable_autocompact_breaker`/`model`/`timeout_seconds`）；其余键删除或推导；**每个固定值只有一个定义处**——v5.6 起改指「其唯一消费方的属主模块」，不再是集中文件 `context_constants.py`（已删除，见 §3.5 作废说明）；禁止「配置默认值 vs 代码签名默认值 vs 内联魔数」三源并存 | schema 白名单 + lint（禁裸魔数） |
| **INV14** | **上下文域业务代码零硬编码（v5.4，定位 v5.6 修订）**：预算/压缩/段级 cap/缓存断点相关的**所有数值字面量**只能出现在其**属主模块的模块级常量**中（v5.6 前为 `context_constants.py`）；业务代码只引用常量或从 `ResolvedBudget` 读推导值。引擎函数签名不得有字面默认，只可引用命名常量；**范围严格限定上下文域**，不波及 memory/document/security 等域 | lint（预算/压缩模块禁裸数字 ≥3 且非 0/1）+ CI |
| INV5 | 裁剪单点：只在每请求 `turn_preparation` 裁剪；建壳期不 persist、不丢段；整段丢尾部，结果仍是全壳的字节前缀 | 裁剪处 |
| INV6 | 失败不放大：单模型/单分片问题不得让进程退出；只有无兜底的能力缺失才 abort | 所有装配点 |
| INV7 | 段级自限：单段超限只影响本段，不改变几何成立性、不触发模型降级 | 段级 cap 应用点 |
| INV8 | 截断可见：任何被截断/省略的段必须带结构化标记向上传递 | 段对象 + 工具结果 |
| **INV9** | **计量单源**：`s`/`h`/压力比/压缩收益只由 `count_text` 决定；provider `usage` 只进 `budget.estimate_drift`，不进决策链 | 计量入口 |
| **INV10** | ~~双闸成对~~ **v5.5 降级**：`post_run` 闸保留；`pre_send` 前置闸**转为 P4 待设计**——当前代码 `stream.py` 无 pi 式 prompt 循环入口（`grep` 无 `prompt`/`_checkCompaction`），落点未确认前不写成硬不变量。设计要求仍在 §5.4.1，但标注为"需先确认落点" | 压缩编排（前置闸待设计） |
| **INV11** | **产物可信门禁**：`length`/含工具调用/缺锚点的摘要不得成为检查点，失败回退到纯截断 | 摘要落盘前 |

---

## 3. 配置契约

### 3.1 预算面：零个键（自适应）

```yaml
agent:
  context:
    budget: {}        # 空。用户不配窗口、不配预留、不配档位。
```

**用户侧没有任何窗口预算旋钮。** 三个量全部自适应：

| 量 | 来源 | 用户能否干预 |
|---|---|---|
| 窗口 `w` | **预备期模型**的 `context_window`（INV4） | 不能；改该模型的 `models.yaml` 条目 |
| 输出预留 `r` | 公式 `clamp(min(max_output, output_ratio×w), 1024, w/4)` | 不能；改该模型的 `max_output_tokens` |
| 档位 `profile` | 由 `w` 自动选（§3.2） | 不能；纯代码逻辑 |

> **「预备期模型」的精确含义**：`context_preparation` 收到的 `effective_model` 参数——预算计算时已确定，
> 与 `client.py:527` 发送时才算的 `effective_model` 区分（D36）。预备期换模型时用新窗口重算
> `w/r/profile/h` 并同步钳制；client 层 fallback 换模型走溢出回收重建预算（INV15），不假装能预防。
>
> 理由（D29）：上线后没人会去改档位旋钮，三个值的合理取值都能从预备期模型配置与公式推导。
> 暴露旋钮只增加误配面——`window_override` 上一轮已证明能配出必超窗的值。
> schema 层对这些键用 `extra="forbid"`，写了就启动失败，不静默忽略。

### 3.1b compaction：精简到 4 个真开关（不是零配置）

```yaml
agent:
  context:
    compaction:
      model: null                       # 摘要用哪个模型（null=沿用会话模型）
      timeout_seconds: 900              # 摘要调用安全超时（外部延迟约束）
      safety:
        enable_soft_budget: true        # kill switch：软降级熔断
        enable_autocompact_breaker: true # kill switch：连续失败熔断
```

**只保留这 4 个**，因为它们是"系统算不出来、且必须能人工止血"的：
- `model`：资源选择（成本/延迟），非预算推导可得；
- `timeout_seconds`：外部依赖延迟，随部署变化；
- 两个 `enable_*`：熔断机制的 kill switch——熔断关不掉是运维风险。

**其余全部删除**（详见 §3.3）：可由 `h` 推导的、纯常量的、安全不变量不该有开关的。
这是**精简配置**，不是零配置——删的是"系统能自己算的键"，保留的是"必须人工可干预的开关"（D30）。

### 3.2 档位自动选择（代码常量，用户不可见）

先按 `w` 自动选档，再用该档比例推导：

```
select_profile(w):
    if w < 65536:       return conservative    # 小窗：早压 + 多留输出空间
    if w < 262144:      return balanced        # 含 131072；r/d 相等但 keep_recent 重基线（D34）
    return aggressive                          # 大窗：晚压 + 多留历史
```

| profile | `output_ratio` | `dynamic_ratio` | `system_cap_ratio` | `working_set_ratio` | `compact_trigger` | 适用窗口 |
|---|---|---|---|---|---|---|
| `conservative` | 0.25 | 0.06 | 0.20 | 0.06 | 0.60 | `w < 64K` |
| **`balanced`** | 0.1875 | 0.09375 | 0.25 | 0.0916 | 0.65 | `64K ≤ w < 256K` |
| `aggressive` | 0.125 | 0.125 | 0.30 | 0.15 | 0.75 | `w ≥ 256K` |

**v5.5 撤回等价承诺（D34）——这是行为重基线，不是行为等价。** 实算对比 @ `w=131072`：

| 量 | 现网 | v5 balanced | 说明 |
|---|---|---|---|
| `r` | 24576 | 24576 | 相等（`min(max_output=32768, 0.1875w)`） |
| `d` | 12288 | 12288 | 相等（`0.09375w`） |
| `s` | 配置 8192（实测约 6400） | 实测约 6400 | 相近；`s_budget=32768` 只是配置期下界，**不参与请求期 h** |
| `h` | ≈86016（tools=0） | ≈87808（tools=0） | 相近 |
| **`keep_recent`** | **12000（绝对值）** | **≈7585–8043（`0.0916×h`）** | **降 33–37%** ← 行为改变 |

**根因**：`working_set_ratio=0.0916` 是按 `0.0916×w=12000` 校准的，但 v5 公式写的是 `×h`
（见 §5.2）。两个口径差一个 `h/w≈0.67` 的因子。

**决定（用户已确认，采纳 A 方案；V10 关闭）**：保留固定 `working_set_ratio=0.0916`，
`keep_recent = ratio × h` 随历史预算浮动。理由：比例化在窗口缩小时行为更可预测——
`h` 变小则工作集同比缩小，不会让小窗口模型背一个 12000 的固定绝对值（那才是真正的超窗风险）。
**接受 `keep_recent` 从 12000 重基线到 7585–8043，定性为行为重基线而非缺陷**；
实施时加参数基准测试记录新旧差异，不伪造"等价"。
验收 1 从"逐字段相等"改为"r/d/档位相等 + keep_recent 重基线记录在案"。

> B 方案（反解 `ratio = 12000/h ≈ 0.1395` 以锁住绝对值 12000）**不采纳**：那样 ratio 不再是固定常量，
> 会随 `tools_wire` 与实测壳长浮动，反而破坏"单一常量表 + 零硬编码"的一致性。

**六档映射（验收 9 直接覆盖）**：

| w | 8192 | 16384 | 32768 | 65536 | 131072 | 1048576 |
|---|---|---|---|---|---|---|
| 自动档 | conservative | conservative | conservative | balanced | balanced | aggressive |

### 3.3 删除的键及归属

| 删除 | 归属 |
|---|---|
| `profile`（v5.2 删） | `select_profile(w)` 自动选（§3.2） |
| `window_override`（v5.2 删） | `w ≡ model.context_window`（INV4） |
| `reserve_override`（v5.2 删） | `r` 公式 + 模型 `max_output_tokens` |
| `system_zone_tokens` | 静态壳实测长度 + 段级 cap（§5.3） |
| `dynamic_zone_tokens` | `d = dynamic_ratio × w` |
| `output_reserve_tokens` | `r` 公式 |
| `history_floor_min` / `history_floor_divisor` | `h` 为余量；地板退化为常量 2048 |
| `keep_recent_tokens` / `summary_output_token_cap` | `keep_recent = working_set_ratio × h`（两者同一概念） |
| `ptl_min_keep_tokens` | `keep_recent / 2` |
| `chunk_ratio` / `chunk_tokens` | `keep_recent × 2/3` |
| `predictive_threshold` | `compact_trigger`（档位内） |
| `compaction.tool_results.aggregate_char_budget` / `per_result_char_cap` | 段级 cap 表（§5.3） |

**compaction 面删除（v5.3，D30–D32）**：

| 删除 | 归属 |
|---|---|
| `history.keep_recent_tokens` / `summary_output_token_cap` | `keep_recent = working_set_ratio × h` |
| `ptl_min_keep_tokens` / `chunk_token_budget` | `keep_recent / 2`、`keep_recent × 2/3` |
| `predictive_threshold` / `predictive_horizon` / `predictive_min_samples` | 档位 `compact_trigger` + 常量表（horizon=3、min_samples=4） |
| `history.min_interval_entries`(25) / `safety.max_consecutive_failures`(3) | 常量表（消费点 ≤ 12，无人调） |
| `history.preamble_no_tools` | **不变量**：摘要永不许调工具，不留开关 |
| `tool_results.per_result_summary.*` | 常量表（阈值/target/排除清单） |
| `context_blocks.chars` / `ratio` | 由动态区推导 + 常量 0.6 |
| `reinject_max_files` / `budget.subcaps.reinject_file_tokens` | 合并为常量表一项（全局 16000 @ 128K） |
| `microcompact_mode` / `microcompact_keep_recent` | 常量表 |
| `safety.soft_budget.warning_ratio`/`terminate_ratio` | 常量表，**分母不同不得合并**（D38）：`emergency_ratio` 分母是 `h`，soft 分母是 `effective_window` |

**subcaps 删除（v5.3，D31）**：5 键全部并入段级 cap 表（§5.3）——`runtime_status`(500)、`l1_snapshot`(650)、
`doc_inline_min/max_chars`(2500/7500)、`max_constraints`(4)、`reinject_file_tokens`(3200)。
理由：每个只有 1 个消费点，与 v4 段级 cap 是同一概念，没有按部署调的价值。

**净效果**：预算面 25 → 0 键；compaction 20+ → 4 键；subcaps 6 → 0 键；删掉 5 条对账约束。
**用户可见配置从 40+ 键降到 4 键 + 模型条目的 3 个字段。**

### 3.4 新增模型能力字段

`ProviderModelSpecEntry`（`schema/config/config.py:741`）新增：

```python
cache_control_format: Literal["anthropic"] | None = None
```

`None` → 完全不发 `cache_control`（不推断、不猜测）；迁移期例外见 §9.3。

> **本节已被否决，不再是规范**（见 §11.5.9 "本轮否决"表 P1-04/P2-10）：实测
> `cache_block_packing` 已是 `"anthropic" if is_anthropic_model(model) else "flat"`，非 Anthropic
> 走 `FlatStringCacheAdapter` 本就不发 `cache_control`。再加一个配置字段等于**第三套**表达
> 同一件事。`ProviderModelSpecEntry` 实测字段只有 `context_window` / `max_output_tokens`。

### 3.5 单一常量表 `context_constants.py`（v5.3，D32）——**v5.6 已推翻，本节作废**

> ⚠️ **作废说明（v5.6）**：`engine/context/context_constants.py` 已删除。
> 实测该文件 77 个常量中 **51 个只有单一消费方、4 个零消费方**，`SEGMENT_CAPS` 12 个键
> 每个只被 1 个文件读取——它没有实现"单一来源"，只是把散落的魔数换了个集中堆放处。
> 现行规则改为**常量归属主模块**：每个固定值只在唯一消费它的模块里定义一次，
> 跨模块共享时才提升位置。现状清单见 `context-config-reference.md` §2.2 / §2.4，
> 架构说明见 `architecture/modules/07-context-compression.md`。
> 下文保留为 v5.3 的历史决策记录，**不要照它实施**。

**所有固定值只有这一个定义处。** 现存三源并存必须消灭：
- `schema/config/compaction_defaults.py` 的 `DEFAULT_KEEP_RECENT=20000` / `DEFAULT_THRESHOLD=0.75` /
  `DEFAULT_SAFETY_TIMEOUT=900`（**该文件直接删除**——v5.2 已删对应配置键，它成了无主默认值）；
- 引擎函数签名的内联默认：`emergency_ratio=0.90`(`history_compaction.py:734`)、`ratio=0.6`
  (`_result_budget.py:128`)、`max_constraints = 4`(`system_prompt.py:760`)；
- 各类 preview/窗口魔数（280、500、220、260、200、512…）。

| 分组 | 常量 | 值 |
|---|---|---|
| 窗口 | `unknown_window_tokens` / `history_floor` | 32768 / 2048 |
| 档位 | `PROFILE_TABLE` + `select_profile(w)` | §3.2 三档 + 阈值 64K/256K |
| 段级 cap | `SEGMENT_CAPS`（含原 subcaps 5 项） | §5.3 表 |
| 压缩治理 | `max_compactions_per_session` / `max_overflow_retry` / `min_interval_entries` / `max_consecutive_failures` | 8 / 1 / 25 / 3 |
| 压缩阈值（**分母不同，独立常量**） | `predictive_horizon` / `predictive_min_samples` / `emergency_ratio`(×`h`) / `soft_warning`(×`effective_window`) / `soft_terminate`(同) | 3 / 4 / 0.90 / 0.90 / 0.95 |
| 摘要 | `summary_max_tokens_ratio` / `summary_tool_result_cap_chars` / `summarizer_timeout_s` | 0.8,0.5 / 2000 / 90 |
| 溢出 | `overflow_fill_ratio` | 0.99 |
| 缓存 | `cache_breakpoint_max` / `cache_ttl_ms` / `cache_noise_floor` / `max_static_entries` | 4 / 300000 / 1024 / 64 |
| 计量 | `chars_per_token` | 4（**仅段级 cap 换算**） |
| 展示 | `preview_chars` / `fact_sheet_max_tokens` | 280,500 / 512 |

**强制约束（INV13）**：
1. 引擎函数签名**不得**再有这些值的字面默认——一律从 `context_constants` 导入；
2. 配置 schema **不得**再定义这些值——配置的 4 个键见 §3.1b；
3. lint 规则：压缩与预算模块禁止裸数字字面量（≥3 且非 0/1），防止回潮；
4. `MAX_ENTRIES` 由 32 改为 64（SDD 已定，代码未同步）——在常量表里一次改到位。

### 3.6 三层归属与零硬编码（v5.4，D33/INV14）

**先厘清边界**：常量不可能为零（`chars_per_token=4`、`compact_trigger=0.65` 是设计本身）。
可执行的要求是：**业务代码里不出现任何上下文域的数值字面量；每个值只有一个定义处**。

| 层 | 判定标准 | 落点 | 数量 |
|---|---|---|---|
| ① 配置 | 随部署变化、人工可干预 | yaml 4 键 + 模型条目 3 字段 | 7 |
| ② 常量 | 策略固定、不可推导 | 属主模块的模块级常量（v5.6；原 `context_constants.py` 已删） | ~40 |
| ③ 推导 | 由前两层可算出 | `ResolvedBudget`，业务代码只读 | 全部 `h` 派生量 |

**三条硬规则**：

1. **Resolver 单一入口**：所有预算值从 `zone_budget.resolve()/complete()` 出，业务代码只拿
   `ResolvedBudget`，不自己算、不读已删配置字段。
2. **签名禁默认**：引擎函数签名不再写 `=0.90`、`=3`、`=4`，一律 `from <属主模块> import <常量>`（v5.6；原为 `from context_constants import ...`）。
3. **lint 拦截**：预算/压缩模块禁止裸数字字面量（≥3 且非 0/1），CI 卡死防回潮。

**范围严格限定上下文域**：只处理 `engine/compression/*`（预算/压缩/段级 cap/缓存断点相关）、
`engine/execution/query/*`、`engine/execution/request/system_prompt.py`、`engine/context/microcompact.py`
中的**上下文相关数值**。`memory/*`、`document/*`、`security/*`、`hooks/*` 等域的常量**本次不动**——
它们是另一量级的重构，与本方案无关。

**已核对的具体落点**（v5.4 必须清理）：

| 文件:符号 | 现状 | 处置 |
|---|---|---|
| `_result_budget.py:99,103,108,109,121,134` | `max(2000, ·×4)`、`max_context×0.1`、`remaining×0.3`、`max(4000,·)`、`max(1200, ·×0.6)` | **改吃 `ResolvedBudget`**，删 `dynamic_zone_tokens`/`system_zone_tokens`/`output_reserve_tokens`/`context_blocks.*` 幽灵字段读取 |
| `_result_budget.py:101` | `... or 4096` | 改从常量表读 |
| `history_compaction.py:787` | `deltas[int(len·0.75)]`（p75 分位） | 常量 `GROWTH_P75_QUANTILE` |
| `history_compaction.py:734` | `emergency_ratio: float = 0.90`（签名默认） | 改导入常量 |
| `system_prompt.py:34` | `_PROFILE_MAX_CHARS = 4000` | 并入 `SEGMENT_CAPS.persona` |
| `system_prompt.py:394` | `_SUBAGENT_DESC_TRUNCATE = 100` | 并入段级 cap |
| `system_prompt.py:310-311` | `_PACKAGE_LIST_LIMIT=5` / `_PACKAGE_DESC_TOKENS=30` | 并入常量表 |
| `bootstrap.py:13` | `BOOTSTRAP_FILE_WARN_BYTES = 10_240` | 并入常量表 |
| `budget_orchestrator.py:23` | `_EVICT_RANK_FALLBACK = 99` | 并入常量表 |
| `_autocompact_breaker.py:113` | `_MAX_PTL_RETRIES = 3` | 并入常量表 |
| `assembly_state.py:11-12` | `_MAX_SECTION_ITEMS=4` / `_MAX_RECENT_MESSAGES=3` | 并入常量表 |
| `_static_context_types.py:222` | `MAX_L1_SNAPSHOT_LINES = 15` | 并入 `SEGMENT_CAPS.l1_snapshot` |
| `microcompact.py:46` | `_DEFAULT_KEEP_RECENT = 3` | 并入常量表 |

> **A 方案（默认采纳）**：schema 4 个真开关保留 `Field(default=...)`——它们是"一处定义"的合法默认，
> 不属于散落。B 方案（无默认、所有键必须显式写）与"精简配置"矛盾，不采纳。

---

## 4. 数据契约

### 4.1 `ResolvedBudget`（唯一预算对象）

```
# 配置期产出
window: int
reserve: int
s_budget: int
dynamic: int
budget_floor: int          # = w − r − s_budget − d − tools，h 的下界

# 请求期补全（同一对象，不新建第二份）
shell: int                 # 实测 s
history: int               # = w − r − s − d − tools（余量）
tools_wire: int
keep_recent: int
summary_cap: int
ptl_min_keep: int
chunk: int
compact_at: int
```

所有下游（裁剪、压缩、client 钳制、指标）只读这一个实例。禁止任何模块自行调用
`get_model_spec()` 或读 `window_tokens` 计算预算（INV3）。

### 4.2 压缩检查点

```
<conversation_history_summary>
<summary>
## Goal / ## Constraints & Preferences / ## Progress
## Key Decisions / ## Next Steps / ## Critical Context
<read-files>…</read-files>
<modified-files>…</modified-files>
</summary>
</conversation_history_summary>
```

- 续接语按 `will_retry` 二选一（见 §5.4.1）。
- `tokens_before` / `tokens_after` 必须同口径（都含壳或都不含），与 `budget.pressure_ratio` 一致。

### 4.3 压缩状态

`idle → compacting → completed | failed | cancelled | limit-reached`

事件：`compaction_start{reason,gate}` / `compaction_end{reason,gate,result,aborted,will_retry,error}`。

---

## 5. 关键算法规格

### 5.1 窗口解析（INV1/INV4/INV12）

**模型配置的 `context_window` 是窗口的唯一来源，没有 override、没有旋钮。**

```
prepared_model = context_preparation 收到的 effective_model 参数   # 请求预备期已确定
w = prepared_model.context_window                 # 唯一权威来源，无覆盖路径
if w is None: w = unknown_window_tokens(32768) + spec_miss{model} + health 黄

profile = select_profile(w)                      # §3.2 自动选档，用户不可配
max_output = prepared_model.max_output_tokens
r = clamp(min(max_output, profile.output_ratio × w), 1024, w // 4)

assert w == prepared_model.context_window or spec_miss   # INV4：每请求复断
```

**v5.5 时序修正（D36）**：不写"激活模型"，因为 client 层 `effective_model = model or self.default_model`
（`client.py:527`）与 fallback 发生在**预算算完之后**——`context_preparation.py:344` 用
`resolve_model_max_output(effective_model)` 算预算，`:434` 用 `get_model_spec(effective_model)` 算 persona，
两者拿的都是预备期 `effective_model` 参数。真正的决策点是这里，不是发送时。
**fallback 若换到窗口更小的模型**：走 §5.4.2 `over_window` 溢出回收，先用新模型窗口重建
`ResolvedBudget`（INV15），不沿用旧预算判断；不假装能预防。

**为什么零旋钮**：窗口是 provider 硬限制，`w` 只能来自模型登记（`w > model_w` 必然超窗）；
`r` 的合理值由 `max_output` 与档位比例完全确定；档位由 `w` 自动选。三者都不存在"需要人工判断"的成分。
上一轮的 `window_override` 已证明：一旦暴露旋钮，就能配出 `w > model_w` 这种必错值。

**运行期没有任何网络回查**。`hydrate_spec_registry` 必须是幂等**全量替换**，
删除 `_sync_registry_from_settings` 的增量同步路径。

### 5.2 两段式几何（INV2，代码里只有一份实现）

```
── 配置期 resolve()：只依赖模型配置（w / max_output）──
w = model.context_window                          # INV4，无 override
profile = select_profile(w)                       # INV12，自动选档
r = clamp(min(max_output, profile.output_ratio × w), 1024, w/4)
s_budget = profile.system_cap_ratio × w
d = profile.dynamic_ratio × w
budget_floor = w − r − s_budget − d − tools_wire
assert keep_recent + r + s_budget + d + tools_wire ≤ w    # INV2 配置期断言

── 请求期（与裁剪同一个点）：壳已实测 ──
s = 实测壳长（段级 cap 后）；若超 s_budget 先剔壳段再测（§5.3）
h = w − r − s − d − tools_wire
assert keep_recent + r + s + d + tools_wire ≤ w           # INV2 请求期断言
if h < 2048: 模型判定不可用（§6）

keep_recent  = profile.working_set_ratio × h
summary_cap  = keep_recent
ptl_min_keep = keep_recent / 2
chunk        = keep_recent × 2 / 3
compact_at   = profile.compact_trigger × h
```

**必须保持两个函数**；合并会让 `h` 退化为配置期常量。

### 5.3 段级 cap 与剔段（INV7/INV8）

建壳期对每段独立施加字符 cap，互不推导、不参与几何。超限处置两类：
- `capped`：段被砍短，结构完整，打 `truncated` 标记；
- `evicted`：整段被剔除（仅当 `s > s_budget`），打 `exhausted` 标记，按
  `bootstrap → catalogs → reference_sources → workspace → tools` 顺序剔；`tools` 不可剔。

cap 绑定时**必须真的让壳变短**并重新实测 `s`，否则 `s = min(shell×1.15, cap)` 会让恒等式空转（D22）。

### 5.4 裁剪单点（INV5）

只在每请求 `turn_preparation` 裁剪；建壳期不 persist、不丢段。
裁剪 = 整段丢尾部，结果必须是全壳字符串的**字节前缀**（保证缓存断点前缀稳定）。

### 5.4.1 压缩判定：双闸（INV10）

**v5.5 降级说明（D37）**：设计目标不变，但 `pre_send` 闸**不是已确认可落地的硬不变量**。
核实发现 `engine/execution/loop/stream.py` 里没有 pi 式 `prompt()` / `_checkCompaction()` /
`agent.state.messages` 入口（grep 无匹配）——pi 的前置闸依赖它自己的 Agent 循环，
我方架构不同。**落点未确认前不得计入验收阻塞项。**

| gate | 时机 | aborted 消息 | 压缩后续跑 | 状态 |
|---|---|---|---|---|
| `post_run` | 响应结束 | 跳过（usage 不完整） | 可以 | **P4 实施** |
| `pre_send` | 请求提交前 | **不跳过** | **禁止** | **P4 待设计**：先确认有无完整 message 序列可做估算 |

若最终确认前置闸落点，仍须满足三点：允许 aborted 参与判定、压缩后不续跑、用「本轮已压缩」
标志防止 `post_run` 压完 `pre_send` 又压一次。该标志与 `max_overflow_retry` 是两个不同计数。
前置闸验收 26/27 相应标记为 **conditional**（落点确认后才生效）。

`reason` 四选一：`predictive`（`used > compact_at`）、`working_set`、`manual`、`over_window`。

### 5.4.2 溢出三形态（D25）

| 形态 | 判据 | 处置 |
|---|---|---|
| 报错型 | `error` + 文案命中 context-length 模式，**排除限流** | 压缩后续跑一次 |
| 静默型 | `stop` 但 `usage.input + cache_read > w` | 压缩，**不重试** |
| 填满型 | `length` + `output == 0` + `input + cache_read ≥ 0.99w` | 按可恢复 length，续跑一次 |

限流排除必须包含 `"Too many tokens, please wait"` 一类文案（Bedrock）。
`same_model` 判定：换模型后旧模型的溢出错误不得触发新模型压缩。

### 5.4.3 摘要生命周期（INV11）

- 摘要 `max_tokens = min(0.8 × reserve, model.max_output_tokens)`；轮前缀摘要 0.5。
- 序列化进摘要的工具结果每条截到 2000 字符，带 `[... N more characters truncated]`。
- 摘要请求 `cache_retention="none"` + 新 session id，不污染缓存。
- 落盘前门禁：`length` / 含工具调用 / 缺 `firstKeptEntryId` → 拒绝落盘，回退纯截断，
  打 `compaction.summary_rejected{reason}`。
- 同一会话压缩 8 次 → `limit-reached`，不再尝试。
- 文件清单逐代继承：`<read-files>`/`<modified-files>`，只从自有检查点继承；
  `read` 过的文件被修改后从 `read` 移到 `modified`。

### 5.5 计量口径（INV9）

- `s`/`h`/压力比/压缩收益**唯一来源** `count_text`。
- 响应后记录 `drift = (usage.input + usage.cache_read) − count_text(实际发出的内容)` →
  `budget.estimate_drift{model}`。**只读指标**：不修正 `h`、不触发压缩。
- 压缩后若还没有新响应，token 用量返回 `null`（诚实未知），不给基于旧锚点的假百分比。

### 5.6 缓存（D19）

`cache_block_packing` 先判 `model.cache_control_format`：`None` 一律不发；`anthropic` 才按
`cacheable + stability` 合并，断点 ≤ 4。压缩请求单独设 `cache_retention="none"`。

### 5.7 校验与失败梯度（INV6）

| 情形 | 处置 |
|---|---|
| 单模型 spec 缺失窗口 | 用 32768 + 计数，不退出 |
| 单配置分片失败 | 保持旧快照 + error，不退出 |
| `budget_floor < 2048` | 配置期判模型不可用，`geometry_invalid` 计数 |
| 实测 `h < 2048` | 请求期判模型不可用 |
| 摘要调用失败 | 保留原历史，`compact_failed`，重试 ≤ 2 |
| 摘要门禁拒绝 | 保留原历史，回退纯截断 |
| 摘要后仍超窗 | `limit-reached`，提示新开会话 |
| 溢出重试第二次失败 | 停止，提示新开会话 |

---

## 6. 可观测性契约

| 指标 | 标签 | 用途 |
|---|---|---|
| `request.clamped_zero{model}` | model | 非 0 → P1 告警 |
| `budget.resolved_window{model}` / `budget.history_budget{model}` | model | /api/health |
| `budget.pressure_ratio{model}` | model | 压力 = `history / w` |
| `budget.estimate_drift{model}` | model | **v5**： tokenizer 偏差观测，不进决策 |
| `compaction.triggered{reason,gate}` | reason, gate | **v5**：加 gate 维度 |
| `compaction.terminal{state}` | state | `completed/failed/cancelled/limit-reached` |
| `compaction.summary_rejected{reason}` | reason | **v5**：`length/tool_call/missing_anchor` |
| `zone.capped{zone,original_chars,after_chars}` | zone | 段被砍短 |
| `zone.evicted{zone,rank}` | zone, rank | 整段消失（连续出现说明档位/窗口选错） |
| `spec_miss{model}` / `spec_incomplete{model}` | model | health 黄 |
| **`budget.profile_selected{model,profile}`** | model, profile | **v5.2**：自动选档结果（可观测但不可配；验证 `w→profile` 映射） |
| **`budget.forbidden_key{model,key}`** | model, key | **v5.2**：yml 里仍写了 `profile`/`*_override` → 启动失败 + 计数 |
| `context_window_pressure` | model | 改按真实窗口比较 |

`capped` 与 `evicted` 必须分列：前者信息损失但结构完整，后者信息消失。

---

## 7. 分期与依赖

```
P1 窗口真值 + 配置 schema + 钳制同源
   ↓（ResolvedBudget 契约冻结）
P2 几何两段式 + 段级 cap + 裁剪单点 + 缓存能力字段
   ↓（s/h 实测稳定）
P3 计量单源 + 漂移指标 + 前置闸基础设施
   ↓（双闸可用）
P4 压缩生命周期完整化（状态机/门禁/溢出三形态/清单继承）
```

**P1–P4 必须分离提交、各自可独立回滚**（§9.4）。

---

## 8. 实施清单（逐文件）

> 路径相对于 `backend/`；符号名以核对时为准，"新建"表示当前不存在。

### P1 — 窗口真值与配置契约

| # | 文件:符号 | 动作 | 规格 | 验收 |
|---|---|---|---|---|
| P1-01 | `src/prismclaw/schema/config/config.py:498 ContextBudgetConfig` | 改：**预算面清零**（含 `subcaps` 字段(526)一并删）；删 `window_tokens`(507)、`system_zone_tokens`(511)、`dynamic_zone_tokens`(515)、`output_reserve_tokens`(521)、`history_floor_min`(528)、`history_floor_divisor`(529)、`_validate_zones`(532)、`compute_history_budget`(553) | §3.1 / INV12 | 1, 15 |
| P1-01b | `src/prismclaw/schema/config/config.py:498 ContextBudgetConfig` | 改：`model_config` 设 `extra="forbid"`（**基线：当前为普通 `populate_by_name`，无 forbid**）；写 `profile`/`window_override`/`reserve_override` 等旧键 → 启动失败 + `budget.forbidden_key` | §3.1 / INV12 / D39 | 1b |
| P1-01c | `src/prismclaw/engine/compression/zone_budget.py`（同 P2-01） | 新增 `select_profile(w)`：`<64K→conservative / <256K→balanced / ≥256K→aggressive`；不读任何配置 | §3.2 / INV12 | 1b |
| P1-02 | `config.py:532 _validate_zones` | **删**整个 validator；几何改由 INV2 断言 | §5.2 | 1, 15 |
| P1-03 | `config.py:553 compute_history_budget` / `:597 _resolve_output_reserve` | **删**（逻辑迁入 `zone_budget.resolve()`）；保留兼容别名一版 | §5.2 | 1, 9 |
| P1-04 | `config.py:741 ProviderModelSpecEntry` | 加 `cache_control_format: Literal["anthropic"] \| None = None` | §3.4 | 19 |
| P1-05 | `config.py:212 HistoryCompactionConfig` / `:347 CompactionConfig` / `:267 ToolResultCompactionConfig` | 删 `keep_recent_tokens`(217)、`summary_output_token_cap`(232)、`ptl_min_keep_tokens`(385)、`predictive_threshold`(395)、`aggregate_char_budget`(278) 等 11 键 | §3.3 | 1 |
| P1-05b | `config.py:347 CompactionConfig` / `:294 SubcapsSettings` / `:498 ContextBudgetConfig` | **精简到 4 键**：只留 `model`/`timeout_seconds`/`safety.enable_soft_budget`/`safety.enable_autocompact_breaker`；`extra="forbid"`；删整个 `subcaps` 字段(526) | §3.1b/§3.3 / INV13 | 1c |
| P1-15 | `src/prismclaw/schema/config/compaction_defaults.py` | **删整个文件**：`DEFAULT_KEEP_RECENT=20000`/`DEFAULT_THRESHOLD=0.75`/`DEFAULT_SAFETY_TIMEOUT=900` 与配置/常量三源并存（D32） | §3.5 / INV13 | 1d |
| P1-16 | `src/prismclaw/engine/context/context_constants.py` | **新建**：单一常量表——档位/段级 cap（含 subcaps 5 项）/压缩治理/阈值/摘要/缓存/计量/展示常量（§3.5 全表） | §3.5 / INV13 | 1d |
| P1-17 | `history_compaction.py:734 emergency_ratio=0.90`、`_result_budget.py:128 ratio=0.6`、`system_prompt.py:760 max_constraints=4`、`_static_context_types.py:87 MAX_ENTRIES=32` | 改：全部删除字面量，改从 `context_constants` 导入；`MAX_ENTRIES` 32→64 | §3.5 / INV13 | 1d |
| P1-18 | `engine/compression/*` + `engine/execution/query/*` | 加 lint 规则：预算/压缩模块禁裸数字字面量（≥3 且非 0/1），防魔数回潮 | §3.5 / INV13 | 1d |
| P1-19 | **`原子提交`**：`schema/config/config.py`（删字段）+ 6 个消费点：`_result_budget.py:76,99-134`（`window_tokens` 及 4 个幽灵字段）、`system_prompt.py:758`、`doc_inline.py:28`、`turn_preparation.py:243`、`_turn_helpers.py:188`、`file_reinjection.py:38` | **同一提交**：删 schema 字段与改消费点必须原子完成；6 处幽灵读取全部改吃 `ResolvedBudget`/常量表；`max(2000,·×4)`/`×0.1`/`×0.3` 等改系数 | §3.6 / INV13,14 / D35 | 1e, 1f |
| P1-19b | `tests/` + CI grep 门禁 | 加门禁：`grep -r "budget\.subcaps\|budget\.window_tokens\|config\.context\.budget\.dynamic_zone" backend/src` 必须零命中，否则阻断合并 | §3.6 / D35 | 1f |
| P1-20 | `history_compaction.py:734,787`、`system_prompt.py:34,310,311,394`、`bootstrap.py:13`、`budget_orchestrator.py:23`、`_autocompact_breaker.py:113`、`assembly_state.py:11-12`、`_static_context_types.py:222`、`microcompact.py:46` | 改：全部删除字面量，改从 `context_constants` 导入；签名 `emergency_ratio=0.90` 等改导入 | §3.6 / INV14 | 1e |
| P1-21 | CI 配置 + lint 规则 | 上下文域裸魔数检查接入 CI：`engine/compression`/`engine/execution/query`/`engine/execution/request/system_prompt.py`/`engine/context/microcompact.py` 禁裸数字（≥3 且非 0/1），白名单仅常量表文件 | §3.6 / INV14 | 1e |
| P1-06 | `src/prismclaw/engine/execution/request/model_fallback.py:244 hydrate_spec_registry` / `:338 get_effective_context_window` | 改：幂等全量重建；删 `:262 _sync_registry_from_settings` 及其调用；删 `:381-393` 的 `litellm.get_model_info` 回退；**窗口解析改 `w ≡ prepared_model.context_window`（预备期 effective_model），无 override 分支（D28/D29/D36）** | §5.1 / INV1,3,4,12 | 2, 2b, 3, 4 |
| P1-07 | `src/prismclaw/assembly/workspace/runner_assembly.py:346,371` | 改：`deps.config` 改 property；三态校验；写回触发注册表重建 | INV1 | 3, 5 |
| P1-08 | `src/prismclaw/infra/config/models_registry.py` | 改：写回触发注册表重建（与 P1-06 同事务） | INV1 | 2, 3 |
| P1-09 | `src/prismclaw/infra/settings/_helpers.py:153 load_settings` | 改：`force_reload` 与注册表重建同事务；分片失败提 error | INV1,6 | 3, 6 |
| P1-10 | `src/prismclaw/engine/services/llm/client.py:414 compute_max_tokens_clamp` / `:592-624` | 改：钳制读 `prepared.budget.window`，**不再回读 `get_model_spec()`**；日志补 model；`safe_max<=0` 走 warning + `request.clamped_zero` | INV3 | 7 |
| P1-11 | `src/prismclaw/engine/execution/query/pre_request_pipeline.py:406-409` | 改：`_input_budget` 分母从 `window_tokens` 改为 `resolved.window` | INV3 | 7 |
| P1-12 | `agent.yaml` / `agent.example.yaml` / `models.example.yaml` | 改：**budget 段清空为 `{}`**；compaction 段精简到 4 键（删 subcaps 与所有推导键）；`models` 加 `cache_control_format`；example 由常量表 codegen | §3 / INV12,13 | 1, 1b, 1c, 2, 15 |
| P1-13 | `tests/infra/config/test_config_yaml_parity.py` + 基准测试 | 改夹具；**断言改为 r/d/档位相等 + keep_recent 重基线记录在案**（撤回逐字段相等，D34） | — | 1, 3, 15 |
| P1-14 | `src/prismclaw/engine/compression/zone_budget.py`（同 P2-01 新建文件） | **新增**：窗口分类 `small_window`（`w<16384`，不可设主模型）/ `limited_context`（`16384≤w<32768`，health 黄）；复用 INV4 解析结果，不另读配置 | §5.1/§5.7 | 4, 8 |

### P2 — 几何、段级 cap、裁剪、缓存

| # | 文件:符号 | 动作 | 规格 | 验收 |
|---|---|---|---|---|
| P2-01 | `src/prismclaw/engine/compression/zone_budget.py` | **新建**：`resolve()`（配置期四项 + `budget_floor`）、`complete()`（请求期 `s/h` + 派生参数）、两个 INV2 断言 | §5.2 | 9, 9b, 15 |
| P2-02 | `src/prismclaw/engine/compression/context_zones.py:18 ContextZones` / `:31 resolve_runtime_zones` / `:45 zone_of` | 改：吃 `ResolvedBudget`；`zone_of` 只读派生值，不再自行算预算 | §5.2 | 1, 9 |
| P2-03 | `context_zones.py:55 clamp_keep_recent` / `:60 clamp_summary_cap` | 改：从 `h` 派生，不再用 `0.5×history_budget` 独立钳制 | §5.2 | 1, 9 |
| P2-04 | `src/prismclaw/engine/compression/context_zones.py`（段级 cap 应用点） | **新增**：段级 cap 表应用；`capped`/`evicted` 上报；剔段顺序；`tools` 不可剔 | §5.3 | 10, 16, 20 |
| P2-05 | `src/prismclaw/engine/execution/query/context_preparation.py:249 _build_shell_snapshot` | 改：去 budget 参数与 persist（保留段级 cap）；只记壳实测长度，**不判预算** | INV5 | 10, 12, 13 |
| P2-06 | `context_preparation.py:343 compute_history_budget` 调用点 | 改：改调 `zone_budget.complete()`；删 `:361` 的 `history < keep_recent×1.5` warning（存在前提消失） | §5.2 | 10, 15 |
| P2-07 | `context_preparation.py:424 _apply_expert_persona_budget` / `:434` | 改：persona 预算用**同一** `resolved.window`，不再单独 `get_model_spec().context_window` | INV1 | 1, 9 |
| P2-08 | `src/prismclaw/engine/execution/query/turn_preparation.py` | 改：**唯一裁剪点**；整段丢尾部，保证字节前缀 | INV5 | 12, 13 |
| P2-09 | `src/prismclaw/engine/execution/query/_static_context_types.py:87 MAX_ENTRIES` | 改：32 → 64；加淘汰计数 | §5.6 | 14 |
| P2-10 | `src/prismclaw/engine/compression/cache_block_packing.py:130,178-235` | 改：先判 `model.cache_control_format`，`None` 不发；`anthropic` 才按 `cacheable+stability` 合并 | §5.6 | 11, 14, 19 |
| P2-11 | `tests/engine/compression/test_zone_wiring.py` | 改夹具 + 恒等式/剔除可逆/段级 cap 用例 | — | 1, 9, 10, 16, 18 |
| P2-12 | `tests/engine/execution/test_static_shell_purity.py` | 加字节前缀断言 | — | 12, 13 |

### P3 — 计量单源与前置闸基础设施

| # | 文件:符号 | 动作 | 规格 | 验收 |
|---|---|---|---|---|
| P3-01 | `src/prismclaw/engine/compression/budget_telemetry.py` | **新建**：`record_drift(...)`、用量快照（压缩后无新响应返回 `null`）；只写指标，无副作用 | §5.5 / INV9 | 32 |
| P3-02 | `src/prismclaw/engine/execution/loop/stream.py` | 改：响应完成处调 `record_drift`；不改任何预算/阈值 | §5.5 | 32 |
| P3-03 | `src/prismclaw/engine/execution/query/pre_request_pipeline.py:390-436` | **conditional（D37）**：先确认此处有无完整 message 序列可做 `count_text` 估算；确认后才新增 `pre_send` 检查点（aborted 不跳过、压缩后不续跑、「本轮已压缩」标志）。**落点未确认则本项不实施，验收 26/27 不生效** | §5.4.1 / INV10 | 26, 27 |
| P3-04 | `src/prismclaw/engine/context/microcompact.py:436 batch_cleanup_threshold` | **删**该死参数及调用（`pre_request_pipeline.py:18` 导入、`:306` 调用） | §3.3 | 1 |
| P3-05 | `src/prismclaw/engine/compression/_result_budget.py:52-58,75-76` | 改：默认模型 + 无参 `history_budget` → 收 `effective_model` 与 `ResolvedBudget` | §4.1 | 9 |
| P3-06 | `tests/engine/compression/test_budget_orchestrator.py` | 新增单源计量用例（注入偏大 usage，断言预算不变） | — | 32 |
| P3-07 | `src/prismclaw/engine/compression/result_compaction.py`（配合 `_result_metadata.py`） | 改：工具结果 > 262144 字节剥成骨架，`_meta.compacted=true`，保留 `structuredContentKeys`；`h` 保持不变（INV7） | §5.3/§5.7 | 17 |

### P4 — 压缩生命周期完整化

| # | 文件:符号 | 动作 | 规格 | 验收 |
|---|---|---|---|---|
| P4-01 | `src/prismclaw/engine/compression/history_compaction.py:141 try_compaction` | 改：接双闸 `gate` 参数；落盘前跑 INV11 门禁；8 次 `limit-reached` | §5.4.1/5.4.3 | 23, 24, 28 |
| P4-02 | `history_compaction.py:589 recover_from_context_overflow` | 改：三形态分类 + 限流排除 + `same_model` + `max_overflow_retry=1` | §5.4.2 | 29 |
| P4-03 | `history_compaction.py:726 predict_compaction_trigger` | 改：阈值读 `compact_at`（由 `h` 派生），不读配置常量 | §5.2 | 21, 26 |
| P4-04 | `history_compaction.py:380 _compaction_entry_details` / `:616 _find_prior_compaction_summary` | 改：文件清单逐代继承；只从自有检查点继承 | §5.4.3 | 30 |
| P4-05 | `src/prismclaw/engine/compression/_compact_prompt.py` | 改：摘要 prompt 加 `<read-files>`/`<modified-files>`；续接语按 `will_retry` 二选一；工具结果 2000 字符截断 | §5.4.3, §4.2 | 21, 30, 31 |
| P4-06 | `src/prismclaw/engine/compression/summary_engine.py` | 改：摘要 `max_tokens` 系数 0.8/0.5；`stop_reason=length`/工具调用拒绝；`cache_retention="none"` | §5.4.3 / INV11 | 28 |
| P4-07 | `src/prismclaw/engine/compression/state_store.py:150 CompactionCheckpoint` | 改：状态字段补 `gate`/`will_retry`/`reason`；快照/恢复覆盖新字段 | §4.3 | 22, 27 |
| P4-08 | `src/prismclaw/engine/compression/_autocompact_breaker.py` | 改：加 `max_overflow_retry` 一次性标志；与 8 次上限分开计数 | §5.4.2 | 23, 29 |
| P4-09 | `src/prismclaw/engine/execution/loop/stream.py` | 改：`purpose="compaction"` 路由；摘要帧不进助手消息；UI `compacting` 态 | §6 | 22 |
| P4-10 | `tests/engine/compression/test_history_compaction_contract.py` | 新增强度门禁、清单继承、续接语、溢出三形态、限流排除用例 | — | 23, 28-31 |
| P4-11 | `tests/engine/execution/test_expert_prompt_context.py` | 改：persona 用同一 window 的断言 | — | 1, 9 |
| P4-12 | `src/prismclaw/engine/context/microcompact.py:98 _build_cleared_reference` / `:179 _archive_and_reference` | 改：陈旧工具调用**替换为 `<previous_tool_call>` 占位符**（保留 `tool_name` + ≤200 字符摘要），不整条删除 | §5.7 | 25 |

---

## 9. 验收矩阵

> 编号与设计稿 §9 保持一致（1–32 + 9b），v5.3 追加 1c/1d/2b，便于交叉引用。

**P1 — 配置与窗口真值**

| # | 验收项 | 主要测试 |
|---|---|---|
| 1 | **v5.5 改为重基线断言（撤回等价）**：131072 模型 `resolve()` 的 `r=24576`/`d=12288`/档位=balanced 相等；**`keep_recent` 从 12000 降到 ≈7585–8043 属预期重基线**，用基准测试记录新旧差异（D34）；`agent.yaml` budget 段为 `{}` | `test_config_yaml_parity.py` / `test_zone_wiring.py` + 基准测试 |
| **1b** | **预算面零旋钮（INV12）**：yml 里写 `profile`/`window_override`/`reserve_override` 任一 → 启动失败 + `budget.forbidden_key`；六档 `w→profile` 映射正确（8192/16384/32768→conservative，65536/131072→balanced，1048576→aggressive）；`budget.profile_selected` 可查 | `test_config_yaml_parity.py` / `test_zone_wiring.py` |
| **1c** | **compaction 精简到 4 键（INV13）**：只接受 `model`/`timeout_seconds`/`safety.enable_soft_budget`/`safety.enable_autocompact_breaker`；写 `keep_recent_tokens`/`subcaps`/`preamble_no_tools` 等任一 → 启动失败；4 个 kill switch/选择项仍可正常生效 | `test_config_yaml_parity.py` |
| **1d** | **常量单源（INV13/D32）**：`compaction_defaults.py` 已删除；`emergency_ratio`/`ratio=0.6`/`max_constraints=4`/`MAX_ENTRIES=64` 全部从**属主模块**导入且无字面量（v5.6：原判据写"从 `context_constants` 导入"，该文件已删，判据改为"各常量在其属主模块定义一次、消费方只 import"）；grep 确认预算/压缩模块无裸魔数；改常量一处即全链生效 | `test_budget_orchestrator.py` + lint |
| **1e** | **上下文域零硬编码（INV14/D33）**：§3.6 全部落点（p75 分位/persona 4000/描述 100/包列表 5/30/bootstrap 10240/evict 99/ptl 3 等）无字面量；CI lint 能拦截新增裸魔数；**memory/document/security 域不受影响** | `test_budget_orchestrator.py` + lint + grep |
| **1f** | **幽灵配置零引用（D35）**：`grep -r "budget\.subcaps\|budget\.window_tokens\|budget\.dynamic_zone_tokens\|budget\.system_zone_tokens\|budget\.output_reserve_tokens\|context_blocks\." backend/src` **零命中**；删 schema 字段与改 6 个消费点在同一提交（P1-19）；删字段后所有测试仍通过（无 AttributeError） | CI grep 门禁 + `test_zone_wiring.py` |
| 2 | 写回 `models.yaml` 后同进程 `get_model_spec()` 立即返回新值（D10） | `test_zone_wiring.py` |
| **2b** | **预备期模型口径（INV4/D36）**：预备期 `effective_model` 从 128K 换到 32K，`w` 随之变 32768、档位重选、clamp 同步；**client 层 fallback 换小窗口模型时走溢出回收并用新窗口重建预算**（INV15），不沿用旧预算 | `test_zone_wiring.py` + fallback 集成测试 |
| 3 | `force_reload()` 后 `deps.config` 与 `load_settings()` 同值（D11） | `test_config_yaml_parity.py` |
| 4 | 未声明几何的模型进「几何未声明」集合，health 黄，用 **32768**，不退 131072（INV4） | `test_zone_wiring.py` |
| ~~5~~ | ~~`h < 2048` 的模型标记「不适合主循环」，进程不退出，health 红（INV6）~~ → **已划出范围（用户 2026-12-15 决定）**。理由：它依赖「模型能力健康」载体，而全仓 `health` 只有 FastAPI `/api/health` 端点与 redis 心跳，不存在该概念；`HISTORY_FLOOR`/`is_model_unusable()` 已作为死代码删除。硬做等于为一个验收项新建子系统。小窗口模型在 provider 侧本就会被拒，pydantic 校验已兜住「进程不退出」 | — |
| 6 | 单配置分片失败 / 单模型 spec 缺失不退出 | `test_config_yaml_parity.py` |
| 7 | 改模型的 `context_window` 后，预算与钳制上界**同步改变**（INV3/INV4；无 override 路径） | `test_zone_wiring.py` |
| 8 | `w<16384` 判 `small_window` 不可设主模型；`16384≤w<32768` 判 `limited_context`，health 黄但可设主模型 | `test_zone_wiring.py` |

**P2 — 几何、段级 cap、裁剪、缓存**

| # | 验收项 | 主要测试 |
|---|---|---|
| 9 | 8192/16384/32768/65536/131072/1048576 六档 INV2 恒等式 `s+d+r+h+tools==w` | `test_zone_wiring.py` |
| **9b** | **不变式断言**：六档均断言 `keep_recent+r+s+d+tools ≤ w`；反向用例 `reserve=16384, keep_recent=20000, w=32768` **必须启动失败**（复现 pi §11.1） | `test_zone_wiring.py` |
| 10 | `s` 是**实测值**不是 min 值（D22）：32K 模型装 20K 字符人格（壳≈11.5K tok > cap 8192），断言 `s` 为剔除后实测值，`h` 正确 | `test_zone_wiring.py` |
| 11 | 断点数是**区间**不是常数（D17）：无 `bootstrap` 时 1 个 `cache_control`；`bootstrap ≥ MIN_CACHE_TOKENS(1024) tok` 时 2 个。**门槛是 1024——本文档原写 ~870，实测偏 154 tok，已更正**；且 `_can_merge_segments` 会把同为 semi_stable+cacheable 的 catalogs 与 bootstrap 合并，门槛作用于合并后总和，"每段一个断点"不成立 | 单测 |
| 12 | **裁剪可逆**：同会话内换成更大窗口的模型（自动选到更高档），先前被丢弃的段回到块内（D15） | `test_zone_wiring.py` |
| 13 | **裁剪是字节前缀**：`trimmed` 是 `full` 的前缀。**✅ v7 已修（R7 关闭）**：壳段裁剪改为只从尾部连续整段丢，`xfail(strict)` 已摘除 | `test_acceptance_gaps.py` |
| 14 | 预算调大后 provider 前缀缓存对保留部分仍命中（mock 断言 `cache_control` 位置只增不减）。**✅ v7 已修（R7 关闭）**：小预算壳是大预算壳的字节前缀，`test_cached_prefix_survives_budget_growth` 转为常规断言 | `test_acceptance_gaps.py` |
| 15 | **budget 段完全空（不写任何键）能起且几何自洽——本次改动的核心承诺** | `test_config_yaml_parity.py` |
| 16 | 段级 cap 不改变几何成立性（INV7）：人格塞 100K 字符，`h` 仍 >0、模型不降级、`zone.capped{zone=persona}` 触发、`truncated=true` | `test_zone_wiring.py` |

**P3 — 计量、工具结果、缓存能力**

| # | 验收项 | 主要测试 |
|---|---|---|
| 17 | 工具结果超 `ResolvedBudget.result_skeleton_bytes`（= 窗口 × 2 UTF-8 字节/token，`w=131072` 时 262144）剥成骨架，`_meta.compacted=true`、`structuredContentKeys` 保留、`h` 不变 | `test_microcompact_batch.py` |
| ~~18~~ | ~~`workspace` 段：10000 文件目录 3000ms 内产出 ≤20000 字符 `project_layout` 且带 `exhausted`~~ → **已划出范围（用户 2026-12-16 决定）**：改为设计裁定「布局按需发现，不预扫描」。实测 20000 字符 ≈ 5882 tok，占 w=32768 静态壳预算的 90%、w=16384 的 180%；而静态壳是**尾部整段丢**，`workspace` 排第 4 位——大目录下产出会被整段丢弃。能力已由 `glob` / `file.read` / `grep` 覆盖。论证见 §11.5.14 | `test_workspace_section_does_not_scan_directory_yet`（反向守卫） |
| 19 | `cache_control_format=null` 不发 `cache_control`；`anthropic` 断点 ≤4 | 单测 |
| 20 | 截断可见（INV8）：任何 `truncated`/`exhausted`/`compacted` 段都能在日志与渲染层查到。**v8 已通过**：日志侧（剔段 WARNING + persist 段 `metadata{persisted:True}`）+ 渲染层侧 `SystemPromptSectionState.dropped_sections`（被裁段名按丢弃顺序留档，跨 `durable` 收敛存活）。本仓无段内截断，故不设 `truncated`/`exhausted` 标记——一张丢弃名单已能区分「被裁」与「本来没有」（R8 / §11.5.15） | `test_acceptance_gaps.py`（`test_dropped_section_is_recorded_in_section_state` + 反证用例） |

**P4 — 压缩生命周期（v4 21–25，v5 26–32）**

| # | 验收项 | 主要测试 |
|---|---|---|
| 21 | 产物形如 `<conversation_history_summary><summary>…</summary></conversation_history_summary>`，压缩后紧跟续接语 | `test_history_compaction_contract.py` |
| 22 | 压缩期请求带 `purpose=compaction`，其流式帧不进助手消息 | 同上 |
| 23 | 同一会话压缩 8 次后进入 `limit-reached`，不再尝试，提示新开会话 | 同上 |
| 24 | `compact_failed` 后原历史不变，本轮继续，重试 ≤2 | 同上 |
| 25 | 陈旧工具调用替换为 `<previous_tool_call>` 占位符，保留 `tool_name` + ≤200 字符摘要，**不整条删除** | `test_microcompact_batch.py` |
| **26** | **conditional（D37）**：前置闸——aborted 场景在发送前压缩且无额外续跑。**仅当 P3-03 确认落点后生效**；落点未确认则本项不验收 | `test_history_compaction_contract.py` |
| **27** | **conditional（D37）**：双闸不重复——`post_run` 压完 `pre_send` 只产生一次 `compaction_start`。同上，落点确认后生效 | 同上 |
| **28** | **摘要门禁**：`length` 摘要不落盘，原历史不变，`compaction.summary_rejected{reason=length}` 有记录，走纯截断回退 | 同上 |
| **29** | **溢出三形态**：三类均识别；限流文案（`"Too many tokens, please wait"`）不判溢出；续跑恰好一次，第二次失败即停止 | 同上 |
| **30** | **清单继承**：二次压缩的 `<modified-files>` 含首次文件；`read` 过的文件被修改后移到 `<modified-files>` | 同上 |
| **31** | **续接语绑定**：`will_retry=true` 用指令式；手动 `/compact` 用陈述式，不混用 | 同上 |
| **32** | **计量单源**：注入故意偏大的 `usage.input`，`h`/压力比/压缩判定**完全不变**，只有 `budget.estimate_drift{model}` 变化 | `test_budget_orchestrator.py` |

---

## 10. 风险与回滚

| 风险 | 缓解 |
|---|---|
| 现场调参能力下降 | **设计意图**：预算面零旋钮，compaction 保留 4 个真开关。要改窗口/预留/档位改预备期模型的 `models.yaml`，这是唯一事实源 |
| 常量表迁移漏改一处 | lint 规则禁裸魔数 + 验收 1d/1e grep 双保险；`compaction_defaults.py` 直接删，杜绝残留 |
| 删配置后读到幽灵字段 | `_result_budget.py` 等函数改吃 `ResolvedBudget`（P1-19）；验收 1e 断言无已删字段读取 |
| 零硬编码范围蔓延到其它域 | INV14 明确只限上下文域；验收 1e 断言 memory/document/security 不受影响 |
| **行为重基线冲击压缩频率** | `keep_recent` 降 33–37% 会让压缩更频繁；基准测试记录差异，灰度观察 `compaction.triggered` 后可调档位常量（1 行） |
| **前置闸落点不存在** | 已降级为 conditional；若确认无落点则永久不实施，不阻塞 P4 |
| 档位自动选不符预期 | `budget.profile_selected{model,profile}` 可观测；真需要人为介入时改模型登记窗口，不改预算旋钮 |
| 段级 cap 砍掉有用内容 | 截断标记 + `zone.capped` 可查；cap 是常量，放宽改一行，不加键 |
| 摘要丢信息 | 手动 `/compact` 重压；8 次上限兜底 |
| 摘要阻塞 20–40s | UI `compacting` 态；不放同步热路径 |
| 不用 provider 锚点「不够准」 | 用 `estimate_drift` 观测；偏差大调 `chars_per_token`，不引入第二套计数 |
| 前置闸增加开销 | 复用请求上下文已算好的 `s/h`，只做比较，不重复 `count_text` |
| 缓存断点不滚动 | 已决定接受（历史非 append-only）；仅当压缩改为日志指针式才重评 |

**回滚三条件**：

1. **旧键双读一版**：14 个预算键 + compaction 的 16 个删除键 + subcaps 6 键仍能读（warning + 映射进常量表），否则回滚后配置无键、旧码读默认 → 预算缩 2/3 且不报错。
2. **`w ≡ active_model.context_window` 在回滚版本仍成立**（INV4）：回滚不得恢复 `window_override` 放大路径；钳制与预算继续同源（INV3）。
2b. **常量表可单独回滚**：`context_constants.py` 与 schema 精简分两次提交；先合入常量表并全量替换魔数（验收 1d），再删配置键（验收 1c），中间态允许两源并存但必须有对照测试。
3. **P1–P4 分离提交 + 基准测试断言**（v5.5 撤回"逐字段相等"——等价承诺是错的，D34）；
   摘要门禁独立可回滚（改控制流）；`pre_send` 闸转 conditional（D37），不得作为阻塞项。
4. **幽灵配置原子回滚（D35）**：删 schema 字段与改 6 个消费点必须同进同退；单独回滚任一侧都会产生
   `AttributeError` 或幽灵读取。回滚单元 = P1-19 整体。

---

## 11. 追溯矩阵（证据 → 决策 → 实施 → 验收）

| 来源 | 缺陷/结论 | SDD 条款 | 实施项 | 验收 |
|---|---|---|---|---|
| 竞品调研 | D1/D5/D6 配置窗口 vs 真实窗口 | §5.1 | P1-06/07/08 | 2 |
| 竞品调研 | D2 reserve 与 max_output 冲突 | §5.2 | P1-01/03 | 1 |
| 竞品调研 | D14 max_tokens 夹到 0，信号失效 | §5.7, §6 | P1-10 | 8 |
| 竞品调研 | D17 断点被当常数 | §5.6 | P2-10 | 19 |
| 竞品调研 | D18 壳超限整模型降级 | §5.3 | P2-04 | 18 |
| 竞品调研 | D19 缓存能力是模型字段 | §3.4, §5.6 | P1-04, P2-10 | 19 |
| 竞品调研 | D20 压缩无生命周期 | §4.3, §5.4 | P4-01..09 | 21-25 |
| 竞品调研 | D21 截断静默 | §5.3, §6 | P2-04, P3-01 | 20 |
| 自查 | D22 cap 只改 s 不改壳 | §5.3 | P2-04/05 | 3, 9 |
| 用户评审 | D28 override 可放大窗口越过模型上限 | §5.1 / INV4 | P1-06 | 4 |
| **用户评审** | **D29 三个旋钮都不该暴露，应自适应** | **§3.1/3.2, §5.1 / INV12** | **P1-01/01b/01c, P1-06, P1-12** | **1b, 15** |
| **用户评审** | **D30 精简配置≠零配置，compaction 留 4 真开关** | **§3.1b, §3.3 / INV13** | **P1-05b, P1-12** | **1c** |
| **用户评审** | **D31 subcaps 无按部署调的价值，并入段级 cap** | **§3.3, §5.3 / INV13** | **P1-05b, P2-04** | **1c, 16** |
| **用户评审** | **D32 固定值三源并存（配置/代码默认/魔数）** | **§3.5 / INV13** | **P1-15/16/17/18** | **1d** |
| **用户评审** | **D33 上下文域业务代码仍有裸魔数与幽灵配置读取** | **§3.6 / INV14** | **P1-19/20/21** | **1e** |
| **批判审查** | **D34 P1 等价承诺错误**：`working_set_ratio` 按 `×w` 校准但公式用 `×h`，keep_recent 实降 33–37% | **§3.2 / INV2** | **P1-13, 基准测试** | **1** |
| **批判审查** | **D35 幽灵配置读取未闭环**：6 处读已删字段，删 schema 即崩 | **§3.6 / INV14** | **P1-19/19b（原子提交）** | **1f** |
| **批判审查** | **D36 "激活模型"时序不成立**：fallback 在预算算完后发生 | **§5.1 / INV4,15** | **P1-06, P4-02** | **2b** |
| **批判审查** | **D37 前置闸无落点**：stream.py 无 pi 式 prompt 循环 | **§5.4.1 / INV10** | **P3-03（conditional）** | **26, 27** |
| **批判审查** | **D38 soft_budget 与 emergency_ratio 分母不同**，不能合并 | **§3.5** | **P1-16** | **1d** |
| **批判审查** | **D39 forbid 基线不一致**：`SubcapsSettings` 已 forbid，`ContextBudgetConfig` 无 | **§3.1 / INV12** | **P1-01b** | **1b** |
| pi 调研 | D23 缺前置闸 | §5.4.1 | P3-03 | 26, 27 |
| pi 调研 | D24 同名计量双口径 | §5.5 / INV9 | P3-01/02/06 | 32 |
| pi 调研 | D25 溢出只认报错 | §5.4.2 | P4-02 | 29 |
| pi 调研 | D26 摘要半截落盘 | §5.4.3 / INV11 | P4-01/06 | 28 |
| pi 调研 | D27 不变式无断言 | §5.2 / INV2 | P2-01 | 9b |
| pi 调研 | 文件清单逐代继承 | §5.4.3 | P4-04/05 | 30 |
| pi 调研 | 续接语陈述式 vs 指令式 | §4.2 | P4-05 | 31 |
| WorkBuddy | 摘要消息对形状 | §4.2 | P4-05 | 21 |

---

## 11.5 实施状态（三轮实测记录，2026-12-15）

> 本节只写**代码实测状态**，不写计划。第一版本节有两条自嗨结论，已在第二轮
> 复查中推翻，原文保留在 §11.5.2 作为教训，不删。第三轮（§11.5.7）清兼容层与
> 终清断链。

### 11.5.1 第二轮复查抓到的断链（均为可复现证据，非推测）

| # | 断链 | 证据 | 处理 |
|---|---|---|---|
| 1 | `zone_budget.complete()` **生产零调用** | 全仓只有 `test_zone_wiring` 调它；`ResolvedBudget.keep_recent` 生产中恒 0；`PROFILE_TABLE` 的 `working_set_ratio`/`compact_trigger` 除该死函数外无读者 | `context_preparation` 用冻结段实测壳长（`fixed_prompt_tokens`，被 `s_budget` 封顶）调用 `complete()`，快照内即为已收口预算 |
| 2 | `threshold_override` **被静默丢弃** | `history_compactor.compact()` 签名收参，函数体零使用，`effective_threshold` 恒取 `self._threshold`（来自配置 `predictive_threshold`）。今日因 `agent.yaml` 值 0.65 与 balanced 档位 0.65 巧合相等而测试全绿 | 改为 override 优先（无 override 退 `DEFAULT_THRESHOLD`）；删 `threshold` 构造参数与 `predictive_threshold` 配置键；新增 `test_threshold_override_drives_cut_decision` 强制证明 override 生效 |
| 3 | 幽灵配置读取 | `pre_request_pipeline.py` `getattr(_budget_cfg,"window_tokens",0)` 恒 0 → `packed_request.input_budget` 恒 0 | 改从 `resolved_budget.window` |
| 4 | 常量表大量零引用 | 逐名 grep：49 个导出中 27 个在 `backend/src` 内除本文件外零引用 | 删 25 项；`MAX_STATIC_ENTRIES` 接入 `StaticTurnShellCache`；`MAX_PTL_RETRIES`/`GROWTH_P75_QUANTILE`/`EMERGENCY_RATIO` 接到真实消费者（消除 `_MAX_PTL_RETRIES=3` 与 `emergency_ratio=0.90` 两处重复）。最终 **22 导出、零死项** |
| 5 | 死配置键 | `per_result_char_cap`、`aggregate_char_budget`、`ContextBlockBudgetConfig`、`summary_output_token_cap`、`predictive_threshold` 生产零读取（值早已改走常量表/档位） | schema + 两个 yaml 一并删除 |
| 6 | 死代码/死协议 | `compact_with_safety_timeout`、`assert_geometry`、`chars_from_tokens`、`is_model_unusable`、`HasCompactionSettings` + `ContextEngine` 两个属性、`deps.context_compaction_settings` 全部零调用 | 全删；`HISTORY_FLOOR` 随之删除（唯一消费者是 `is_model_unusable`） |
| 7 | `doc_inline` 运行时 `NameError` | 本轮修复 4 时删除 `_inline_caps()` 却漏改 `_max_single` 引用，doc 内联路径必崩 | 修引用，并纠正名不副实的常量：`doc_inline_min_chars`/`doc_inline_max_chars` → `doc_inline_per_doc_tokens`/`doc_inline_total_tokens`（值一直是 token，且 "min" 被当上限用） |

### 11.5.2 已更正的第一版错误结论

| 第一版写的 | 实测真相 |
|---|---|
| "D34 重基线实测 8043" | **只在测试里成立**。生产路径从未调用 `complete()`，`keep_recent` 一直是配置值 12000。修完断链 1 后才真的是 8207 |
| "六档恒等式单测通过" | 恒等式只在测试内被断言，生产侧无调用者，等于没有约束力 |
| "常量单源（3 模块 import 已切）" | 表里 27/49 项零引用，是规格草案而非单一来源 |
| 风险表"`keep_recent` 降 33–37% 会让压缩更频繁" | **方向相反**。历史预算 `h` 同时从 63232 升到 89600（旧几何按壳**上限**代入，为不存在的内容常年预留 26K），触发点整体上移 |

### 11.5.3 落地后的真实几何（`w=131072`、`max_output=16384`、`tools_wire=6400`、`shell=6400` 实测）

| 量 | 改前 | 改后 | 说明 |
|---|---|---|---|
| 输出预留 `r` | 16384 | 16384 | 未变 |
| 壳上限 `s_budget` | 32768 | 32768 | 未变（是 cap，不是实测值） |
| 动态区 `d` | 12288 | 12288 | 未变 |
| 历史预算 `h` | 63232 | **89600** | 改前把壳按 cap 代入；改后按实测壳收敛。壳打满 cap 时回落到 63232，为有界自适应 |
| `keep_recent` | 12000（配置） | **8207**（`0.0916×h`） | 随壳长在 5792–8207 间浮动 |
| 压缩触发 | 47424（`0.75×63232`） | **58240**（`0.65×89600`） | 档位比例如实到切口 |
| `compact_ratio` | 无此概念 | 0.60 / 0.65 / 0.75 | conservative / balanced / aggressive |

> ⚠️ 上表是**正常路径**（`task_profile` 存在 → 产生 `keep_recent_tokens_override`）的取值。
> **v5.6 更正**：`task_profile` 缺失时的"回落到配置 `history.keep_recent_tokens`(12000)"这条
> 路径**已不存在**——该配置键在 v7 精简中已删（`CompactionConfig.model_fields` 只剩
> `model`/`timeout_seconds`/`safety`），`HistoryCompactor._keep_recent_tokens` 属性也已移除。
> 现在 `keep_recent_tokens` 只作为 `task_profile` / `compaction_policy` 的**派生字段**存在。

### 11.5.4 配置面最终规模

- `CompactionConfig`：**第三轮当时是 9 键**，现为 **4 键**（v7 / B1② 落地）：
  `model` + `timeout_seconds` + `safety.{enable_autocompact_breaker, enable_soft_budget}`。
  当时的判断是「后 4 项均有活消费者且未经标定不删」，问题出在把「有消费者」等同于
  「必须是配置」：`ptl_min_keep_tokens`(6400) / `chunk_token_budget`(8000) 作为**固定值**
  在小窗口上会退化成「保留全部」，真正的修法不是保留配置键，而是按 `keep_recent` 派生
  （§11.5.12）。
- `ContextConfig`：`extra="forbid"`，`agent.context` 下只允许 `compaction`。写入任何
  其他键（含旧 `budget`）启动即失败（信号明确）。原 `ContextBudgetConfig` 空壳已删，
  guard 上移到父类。
  **作用域边界（v5.6 实测更正）**：`extra="forbid"` 覆盖 `agent.context` 的**每一层**——
  `ContextConfig` / `CompactionConfig` / `CompactionSafetyConfig` 三者的 `model_config`
  均为 `{'populate_by_name': True, 'extra': 'forbid', ...}`。逐键实测：
  `budget`（父层）、`unknown_key`（compaction 层）、`history` / `subcaps`（compaction 层旧键）、
  `soft_budget`（safety 层）写入均抛 `ValidationError`，`type == "extra_forbidden"`，
  **不存在"静默丢弃"那一层**。
  > 本节旧文曾写"嵌套的 `compaction` 自身仍是宽松模式、未知键被静默丢弃"，与代码不符，
  > 已按实测更正；同一错误结论在 `context-config-reference.md` §1.1 中已按代码写对。
- 常量：`context_constants.py` 已删除（v5.6），86 个常量分散在 22 个属主模块，
  其中仅 6 个跨模块共享、80 个为模块私有；`PROFILE_TABLE` 3 档仍在 `zone_budget.py`。
  现状清单见 `context-config-reference.md` §2.4。

### 11.5.5 本轮（第三轮）末仍未实现（诚实清单，不算完成）

> **状态更新**：以下前三项已在**第四轮**补齐，见 §11.5.9。本表保留为历史记录，
> 不再是当前状态。第 2、4 项至今仍未实现，裁决理由见 §11.5.9「本轮否决」。

- P4 六项新增功能：状态机 `gate`/`will_retry`/`reason`、摘要完整性门禁（`stop_reason=length` 拒收）、
  溢出三形态、清单继承、续接语按 `will_retry` 分派、陈旧工具调用 `<previous_tool_call>` 占位符。
  → **第四轮已全部落地（§11.5.9）**。
- **验收 5 仍未实现**：设计意图是"`h` 低于地板判模型不适合主循环"，但 `HISTORY_FLOOR` 与
  `is_model_unusable()` 全仓零调用点，已作为死代码删除。**该验收项当前状态是"没有实现"，不是"通过"**。
  要落地需在模型选型处新增守卫（属新功能）。→ **仍未做**：与 P1-14 同因（无"模型能力健康"
  载体，需新建守卫子系统，见 §11.5.9 裁决）。
- ~~`CompactionConfig` 9 键 vs 目标 4 键~~ → **v7 已做到 4 键**（§11.5.12）。第四轮曾否决该目标，理由是「9 键均有活消费点」——v7 证明消费者可以改吃常量表。
- `budget_telemetry` drift 指标（P3，代码中不存在）。→ **第四轮已落地（§11.5.9）**。

### 11.5.6 验证

```
pytest tests/engine/compression tests/engine/execution tests/infra/config
→ 684 passed, 4 skipped, 2 failed
```

两个 failed 为**沙箱缺第三方依赖**（`test_skill_view` 缺 `pathspec`、`test_source_evidence`
缺 `mcp`）。已在 HEAD 干净 worktree（`git worktree add ... HEAD --detach`）上复现同样两条
失败，证明属先天环境缺失，与本轮改动无关。全量 `pytest tests` 无法收集，同样因缺
`python-multipart` 等可选依赖。

```
ruff check --select E,F,I,W --ignore-noqa \
  src/prismclaw/engine/{compression,context,execution/query}/ src/prismclaw/schema/config/
→ All checks passed
ruff check --select F401 --ignore-noqa src/prismclaw/engine/compression/
→ All checks passed   （noqa 蒙住的 F401 已清零，见 §11.5.7）
```

`git diff --stat`：46 文件，+439 / −809（净删除 370 行）。

> 用户要求"不要为测试保留生产兼容"：已删的兼容分支对应测试均改为断言新契约；
> 测试夹具缺字段时改夹具而非给生产代码加 `getattr` 兜底。

### 11.5.7 第三轮：兼容层与断链终清（2026-12-15）

前两轮之后仍留有"看起来在跑、实则空转"的结构。本轮以 `ruff --select F401 --ignore-noqa`
为主线定位，逐条处置：

| # | 残留结构 | 证据 | 处置 |
|---|---|---|---|
| 1 | `history_compaction.py`/`result_compaction.py` 的**死兼容转发层** | 10 个 `# noqa: F401` 块 + 10 条 `import X as X` 自别名；`--ignore-noqa` 后暴露 **35 条 F401**。核对全仓外部导入者，两模块真实被外部消费的名字只有 11 个 | 转发层整段删除；`summary_engine` 的 7 个名字改指真实来源 `_compact_prompt`（并顺手把函数内的惰性 import 提到顶部）；`test_archive_strip` 改指 `_compact_prompt`。F401 归零 |
| 2 | 常量二传手 | `_autocompact_breaker` 把 `context_constants.MAX_PTL_RETRIES` 别名成 `_MAX_PTL_RETRIES` 只为 `_ptl_retry` 转手，自身零使用；附两条描述该别名的注释 | `_ptl_retry` 直连 `context_constants`；删别名与过时注释 |
| 3 | `QueryRuntimeContext.budget_policy` | 1 写（`context_helpers`）0 读；`ContextBudgetConfig` 文档自述"保留为空壳**只为兼容** `agent.context.budget` 路径"；两个 yaml 各有一条 `budget: {}` | 字段、类、yaml 键同删。INV12 guard 由 `ContextConfig.extra="forbid"` 承担——不是弱化：`agent.context` 下任何未知键（含旧 `budget`）仍在启动期失败（作用域边界见 §11.5.4） |
| 4 | `SEGMENT_CAPS` 旧分区残骸 | 21 项中 9 项零查找点：`bootstrap`/`persona`/`catalogs`/`reference_sources`/`workspace`/`tools`/`tool_result_bytes`/`summary_tool_result_chars`/`l1_snapshot_lines`。同名字符串在 `system_prompt.py` 里只是 **section 名**，不是配额读取；无任何遍历式消费（无 `.items()/.values()`/`for ... in SEGMENT_CAPS`） | 21 → 12 项 |
| 5 | **真断链：可空声明诱发的幽灵兜底** | `StaticContextResult.shell_snapshot` 与 `StaticTurnShellSnapshot.resolved_budget` 均声明可空，但生产唯一构造点（`context_preparation.py:234/368`）恒传实值。可空性滋生出 4 处防御分支 + 2 处 `getattr(..., None)`；其中 `pre_request_pipeline` 的 `_window = 0` 兜底，正是 §11.5.1 #3 那个"input_budget 恒 0"bug 的**复现入口** | 两字段改必填；删全部分支与 `getattr`；`_build_compaction_policy` 的 `budget` 参数同步去 Optional。链路上再无"缺失即静默 0"的路径 |
| 6 | 测试夹具里的已删配置假体 | `test_microcompact_batch` 用 `_Budget(mode="absolute", window_tokens=131_072)` 伪造已删除的 `window_tokens` 键，并传 `shell_snapshot=None` | 改用 `resolve()` 产出的真实 `ResolvedBudget`；`test_subcaps_externalized` 的 `context.budget.model_dump()=={}` 改为断言 `set(context.model_dump())=={"compaction"}`（更强） |
| 7 | **`h` 在链路上有三份副本** | `resolved.history` → `StaticTurnShellSnapshot.history_budget` → `StaticContextResult.history_budget`，三层各存一个裸 `int`；`tools_wire_tokens` 同样重复 `resolved.tools_wire`。任一层写入不同值即静默漂移，且 `pre_request_pipeline` 曾有 `_window=0` 兜底正是这类漂移的产物 | 两个 carrier 上的 `history_budget` / `tools_wire_tokens` 改为**派生 `@property`**，直读 `resolved_budget`。构造点删 3 个实参；调用方零改动（属性同名）。`h` 现在只有一处存储 |
| ~~8~~ | ~~用户参考文档整篇失真~~ → **v7 已重写** | `docs/context-config-reference.md` 已按代码实测重写：compaction 现为 4 键（与 `CompactionConfig.model_fields` 逐字对齐）、`agent.context.budget` 整块标注为已删、`SEGMENT_CAPS` 与实际 12 项一致、`ptl_min_keep`/`chunk` 已由 `keep_recent` 派生、常量表改为按域分组并给出 `len(__all__)` 的核验命令（实测 68 项） |

### 11.5.8 本轮复查发现的残留（仍在，不粉饰）

| # | 残留 | 精确可达性 | 为何本轮不动 |
|---|---|---|---|
| R1 | `compaction.history.keep_recent_tokens`（yaml 12000）仍是活配置键 | 仅在 `task_profile` 缺失时生效：`_build_compaction_policy` 返回 `None` → 不产生 `keep_recent_tokens_override` → `HistoryCompactor._keep_recent_tokens`（构造自配置）胜出。当前唯一装配路径 `assemble_coordinator:190` 无条件调用 `infer()`（返回非 Optional），故**不可达**；但 `task_profile` 在 5 个层级上仍声明为 `Optional` | 删它要连带删 `DefaultContextEngine`/`HistoryCompactor` 的配置回退链，行为变更范围大于本轮；它也是"配置面零预算"未彻底的最后一块 |
| R2 | `history.safety.*`、`tool_results.*` 等嵌套块无 `extra` 校验 | 写错键名静默丢弃，无启动期信号 | 收紧需逐块 `forbid`，属跨配置兼容变更 |
| R3 | `ResolvedBudget.shell`、`resolve(profile=...)` 生产零读者 | — | 见下方"有意保留" |

> **状态更新（v5.6 实测，逐条核对代码）**：本节三项**均已不成立**，保留为决策记录。
>
> - **R1 失效**：`compaction.history.keep_recent_tokens` 这个键已不存在——
>   `CompactionConfig.model_fields == ['model', 'timeout_seconds', 'safety']`，`history` 整块已删。
> - **R2 失效**：`history.safety.*` / `tool_results.*` 同样已不存在；且 `extra="forbid"` 现覆盖
>   `ContextConfig` / `CompactionConfig` / `CompactionSafetyConfig` **每一层**，实测写未知键
>   一律 `extra_forbidden`（§11.5.4）。"嵌套层静默丢弃"的结论本身有误。
> - **R3 失效**：`shell` 现有生产读者——`execution/loop/stream.py:509`
>   用 `_history_tokens + _budget.shell + _budget.tools_wire` 反推压力比。

**有意保留、非疏漏**（避免下一轮被当成债）：

- `ResolvedBudget.shell` **有生产读者**（不是零读者）：`execution/loop/stream.py:509` 用它
  加 `tools_wire` 反推历史压力比；同时它是恒等式 `s+d+r+tools+h ≡ w` 唯一可校验的实测记录
  （`test_zone_wiring:77` 正是靠它验恒等式）。删掉后预算对象不可审计。
- `compaction.py` 内联 `load_settings()` 读 `vision.tokens_per_image`（**非几何域**，且
  `load_settings` 有全局缓存）；改成 deps 注入只会给调用链加参数、不减耦合，违反减法原则。
- `_ptl_retry.py` 已不再内联 `load_settings()`（v6 起改为直接用
  `keep_recent // PTL_MIN_KEEP_DIVISOR` 派生，不再读固定的 6400）。

### 11.5.9 第四轮：P3/P4 补全（2026-12-15，实测记录）

前三轮只完成了 P1/P2（配置与几何）。P3 的计量、P4 的压缩生命周期当时**零实现**，
本轮补齐。以下全部为实测，非计划。

| 项 | 落地位置 | 验收 |
|---|---|---|
| P3-01/02 漂移遥测 | 新建 `compression/budget_telemetry.py`；`loop/stream.py` 成功分支挂点 | 32 ✅ |
| P3-04 死参数 | `batch_cleanup_threshold` 定义+import+调用点全删，阈值改读 `ResolvedBudget.dynamic` | — ✅ |
| P3-07 结果骨架 | ~~`TOOL_RESULT_SKELETON_BYTES=262_144`~~ → 第五轮改为 `TOOL_RESULT_SKELETON_BYTES_PER_TOKEN=2`（`ResolvedBudget.result_skeleton_bytes` 派生）；`result_compaction` 在披露阶梯**之前**判定，sync/async 双入口可达 | 17 ✅ |
| P4-06 摘要门禁 | `summary_engine._enforce_summary_gate` 抛 `SummaryRejectedError`；`SummaryResponse(text,stop_reason,tool_calls)` 三字段**无默认值** | 28 ✅ |
| P4-12 工具占位符 | `microcompact._build_cleared_reference` / `_archive_and_reference` 输出 `<previous_tool_call>` + `tool_name` + ≤200 字 | 25 ✅ |
| P4-07 状态字段 | `CompactionCheckpointState(gate, will_retry, reason)`，`from_dict` 缺键抛 KeyError（不拿默认值掩盖） | 22/27 ✅ |
| P4-01 双闸+配额 | `try_compaction(*, gate, reason, will_retry)`；8 次 `limit-reached`；失败重试 ≤2 | 23/24 ✅ |
| P4-02/08 溢出三形态 | `classify_overflow`（限流先排除）；`silent`/`filled` 从**成功响应**接入 `_compact_silent_overflow`（压但不重发）；`overflow_retries` 与失败计数分离 | 29 ✅ |
| P4-04 清单继承 | `inherit_compaction_prompt_inputs` 只读本分支祖先链，逐代并集，read→modified 迁移 | 30 ✅ |
| P4-05 续接语 | `CompactionPromptInputs` + `build_continuation_phrase(will_retry=)`，指令式/陈述式互斥；落盘写 `details["continuation"]`，`projection` 读出追加（`schema` 层零反向 import） | 31 ✅ |
| P1-01b 嵌套 forbid | 7 个嵌套 model 全部 `extra="forbid"`；R2 已消除 | 1b ✅ |
| P1-19b 门禁 | CI 新增 `backend-context-budget` job：幽灵配置 grep 门禁 + 压缩域 277 测试 | 1f ✅ |

**顺带修掉的真缺陷（不在原清单，实测发现）：**

- **续接语曾是死代码**：`build_continuation_phrase` 由 team lead 写入后被两个实现 worker 遗漏，
  全仓零调用点，验收 31 一度只有函数定义而无产出。已接通：落盘写 `details["continuation"]`、
  渲染侧读取追加。**教训：接口存在 ≠ 功能落地，验收必须查调用点而非符号存在。**
- 摘要被拒后仍在重试 3 次同一份输入（拿回同一份半截摘要，指标记 3 次）→ 拒绝即停。
- 纯截断回退条目会被 `build_runtime_meta_messages` 渲染出**空摘要提醒**，模型误以为
  拿到了压缩上下文 → 跳过无文本条目，继续往前找真正有摘要的一代。
- 摘要被拒互斥地不走熔断 `increment`：否则每被拒一次欠一笔失败，三次后熔断器打开，
  恰好把回退本身挡在门外。
- `PreparedTurn` 把 `ResolvedBudget` 拆成 `history_budget`/`tools_wire_tokens` 两个散值，
  window 丢失，下游只能回 registry 二次查询（第二真值温床）→ 改为携带
  `resolved_budget`，两者降为派生 `@property`（`dataclasses.fields()` 已不含）。

**本轮否决（附实测依据，非跳过）：**

| 方案项 | 裁决 | 依据 |
|---|---|---|
| P1-04/P2-10 `cache_control_format` | 否决 | `cache_block_packing:_170` 已是 `"anthropic" if is_anthropic_model(model) else "flat"`，非 Anthropic 走 `FlatStringCacheAdapter` 本就不发 `cache_control`。再加配置字段是**第三套**表达同一件事 |
| ~~P1-05b compaction 精简到 4 键~~ | **v7 已执行（本条否决被推翻）** | 当时的否决理由是"9 个顶层键全部有活消费点"，那是**把"有消费者"错当成"必须是配置"**。v7 重做：消费者改吃常量表（`MIN_INTERVAL_ENTRIES` / `PREDICTIVE_*` / `MAX_CONSECUTIVE_FAILURES` / `SOFT_BUDGET_*`）或由 `keep_recent` 派生（`ptl_min_keep` / `chunk`），`preamble_no_tools` 升为不变量，提示词随包发布。结果 `CompactionConfig` 只剩 `model` / `timeout_seconds` / `safety`（`safety` 下两键），`extra="forbid"`，6 个子模型与 `compaction_defaults.py` 全删。判据只有一条：**换一个小窗口模型时需不需要跟着改 yaml** |
| P1-18/21 魔数门禁 | 否决 | 实测全量口径 **215 处/39 文件**；收窄到预算语义仍 28 处，大半是 `= 0` 计数初始化与 `_MAX_ENTRY_PREVIEW_CHARS=220` 这类模块级命名常量。真正的几何魔数已在 P1-17/20 清完，该规则捕获的是伪问题 |
| P1-14 `small_window`/`limited_context` | 否决 | 全仓 `health` 只有 FastAPI `/api/health` 与 redis 心跳，**不存在"模型能力健康"概念**。做它等于凭空造一套没人消费的枚举；window 已有 `profile`/`s_budget`/`reserve` 三个派生量 |
| 验收 21 的 `<conversation_history_summary>` 标签 | 否决（仅标签） | 全链路现用 `<analysis>`/`<summary>`，改标签只是换壳，要连带改 prompt 模板与 strip 正则，风险大于收益。该验收项的后半句「压缩后紧跟续接语」是**真功能，已落地**（见上表 P4-05） |

**本轮残留（仍未解决，不粉饰）：**

| # | 残留 | 可达性 | 为何不做 |
|---|---|---|---|
| ~~R4~~ | ~~纯截断回退条目在首次压缩即被拒时 `build_runtime_meta_messages()` 返回 `[]`~~ → **第五轮已解决（A4）**：`fallback=="truncate"` 且 `summary` 为空时渲染 `[上下文截断]` 提示，明说「被丢弃的是完整消息而非摘要、细节不可恢复、请用户复述、禁止编造」 | — | 已闭环 |
| ~~R5~~ | ~~`truncate_head_for_ptl_retry` 的 `ptl_min_keep_tokens=6400` 优先于 `history_budget`~~ → **v7 已消除（B1②）**：`ptl_min_keep_tokens` 不再是固定配置，改为 `keep_recent // PTL_MIN_KEEP_DIVISOR`（`_ptl_retry:97`）；而 `keep_recent = working_set_ratio × h ≤ h`，故 `min_keep ≤ h/2 < h` 恒成立，不存在「保留量超过历史预算」的分支 | — | 已闭环 |
| R6 | `stream.py` 3 处新增 `ANN401`（`outcome: Any` / `error: Any` / `response: Any`） | — | 与文件既有同型违规一致（基线已有 2 处）；具体化需引入 `LLMResponse` 等类型，有循环导入风险 |
| R1/R2/R3 | 见 §11.5.8 | R2 本轮已由 P1-01b 消除；R1/R3 不变 | — |

---

### 11.5.10 第五轮：用户裁决 A/B/C/D 的落地与批判式复核（2026-12-15，实测记录）

本轮按用户对五项待确认问题的裁决执行：A1（验收 5 划出范围）、A2（P1-14 同步划出）、
A3（删除 `history.keep_recent_tokens` 双源）、A4（补"历史被丢弃"提示）、
A5（骨架阈值不得写死，随配置窗口动态）、B（减少歧义、单一语义）、C（全面测试）、D（批判式检查）。

**A/B 落地：**

| 项 | 落地 | 实测证据 |
|---|---|---|
| A3 双源删除 | `HistoryCompactionConfig.keep_recent_tokens` 从 schema、`agent.yaml`、`agent.example.yaml`、`runner_assembly` 全删；`HistoryCompactor.__init__` 只剩 `summary_engine`；`compact()` 的 `keep_recent_tokens` 改**必填 int**（无默认），内部只留 `clamp_keep_recent` 上钳制；`DEFAULT_KEEP_RECENT_TOKENS` 一并删除 | `grep keep_recent_tokens config/config.py configs/*.yaml` 零命中（exit 1）；`load_settings()` 正常（`forbid` 未炸，说明 yaml 无残留键） |
| A5 骨架阈值 | 删 `TOOL_RESULT_SKELETON_BYTES=262_144`，改 `TOOL_RESULT_SKELETON_BYTES_PER_TOKEN=2`（UTF-8 字节/窗口 token）；`ResolvedBudget.result_skeleton_bytes` 派生 **property**（非字段，避免与 `window` 漂移） | `w=8192→16384`、`32768→65536`、`131072→262144`（**与旧值等价，零行为回归**）、`1048576→2097152` |
| A4 丢弃提示 | `projection._TRUNCATION_FALLBACK_NOTICE` + `_render_truncation_fallback_notice`；判据 `summary.strip()` 为空 **且** `details["fallback"]=="truncate"`（不靠空摘要猜）；`tokens_after` 非真整数则整段省掉范围（不编数字） | 端到端通电：`projection_engine._render_reminder_body` 对 `kind="text"` 走 `reminder.text`，包进 `<system-reminder>`；`history_compaction:1269` 的 `kind != "history_compaction_summary": continue` 保证它不会被误当"须逐字结转的摘要" |
| B 消除多义 | `_result_budget._resolve_aggregate_budget_chars(resolved_budget)` 只吃 `ResolvedBudget.dynamic`；删掉"按 `context.compaction.model` 回 registry 求窗口"那条第二几何 | 测试 `test_swapping_summarizer_model_leaves_result_zone_budget_unchanged` 通过：换摘要器模型，结果区预算不变 |

**批判式复核抓到的断链（本轮最严重，已修）——soft budget 是空开关：**

`history_compaction:564` 曾写：

```python
model_id = getattr(deps.config, "effective_model", None) or ""
spec = deps.ports.get_model_window(model_id)
if spec is None:
    raise ValueError(f"no model spec for soft budget: {model_id!r}")
```

实测 `AgentRunConfig()`：`hasattr(c, "effective_model")` → **False**，
`[n for n in c.model_fields if "model" in n]` → **`[]`**。该属性根本不存在 →
`model_id` 恒为 `""` → `get_model_window("")` 抛 `UnknownModelError` 返回 `None` →
**必定** `raise ValueError` → 被 `except Exception: logger.debug("soft_budget.post_check_skipped")`
吞成 debug。结论：`maybe_raise_soft_budget_exhausted` **在生产从未执行过**，
而两个 yaml 都写着 `enable_soft_budget: true`。一道看起来在岗的安全阀，实际是死的。

根因与 `PreparedTurn` 同型：**散值丢了父对象，下游只能回源头再查一次。**

修法：`try_compaction` / `_truncate_history_fallback` / `maybe_pretrim_history` /
`recover_from_context_overflow` 的 `history_budget: int` 全部换成
`resolved_budget: ResolvedBudget`；soft budget 分母直接取
`resolved_budget.effective_window`（= `max(0, window - reserve)`，`reserve` 早已算好）；
溢出形态判定取 `resolved_budget.window`。`Ports.get_model_window` 与
`AgentRunnerDeps.get_model_window` 因此**零消费者**，一并删除。
新增 `test_soft_budget_terminate_fires_after_compaction`（含 `tokens_after=60` 反向对照，
证明抛出由比例决定）与 `test_soft_budget_kill_switch_off_does_not_raise`。

**C 全面测试：6 项验收的实测结论（不粉饰）**

| 验收 | 结论 | 硬证据 |
|---|---|---|
| 11 缓存断点数 | **通过**，但**门槛写错** | bootstrap 1023 tok → 1 断点，1024 → 2；门槛是 `MIN_CACHE_TOKENS=1024`，本文档原写 ~870，**偏 154 tok**。另：`_can_merge_segments` 会把同为 semi_stable+cacheable 的 catalogs 与 bootstrap 合并，"每段一个断点"的表述不成立 |
| 12 扩窗可逆 | **通过** | 8192→131072，tools/workspace/reference_sources/bootstrap 四段全部回归，每段 content 与无预算基线**逐字节相同** |
| 13 裁剪是字节前缀 | **实现有缺陷** | 仅撤尾部成立；撤到中间段即分叉，首个不同字节偏移 **2459** |
| 14 断点不后退 | **实现有缺陷** | 断点数量与偏移不后退（3516 → [5419,12924]），但小预算已缓存的前缀在大预算壳里 **2459 字节处分叉** |
| 18 目录不扫描 | **未实现** | `grep project_layout backend/src` **零命中**；300 文件目录与空目录产出的 `workspace_section` 完全相同 |
| 20 裁剪可见 | **实现有缺陷** | 剔段有 WARNING 日志、persist 段带 `metadata{persisted:True}` 且磁盘真有 `cb_*.txt`；但被 drop 的段在渲染层**没有任何** truncated/exhausted 标记，`SystemPromptSectionRecord` 也无此字段 |

13/14 同根因：`budget_orchestrator:812-819` 按 `evict_rank` 剔段
（bootstrap0→catalogs1→reference2→workspace3→tools4），存活块保持原顺序 →
**中间挖洞** → 不是字节前缀 → 缓存前缀作废。生产路径 `:80-89` 更糟，会把中间段
换成 `<context-block-ref>` 引用文本。

失败断言全部用 `xfail(strict=True)` 固化在 `tests/engine/compression/test_acceptance_gaps.py`：
规格写在断言里、当前失败，实现落地即 XPASS 报错提醒复核。`--runxfail` 可看真实红灯。

**本轮减法（删掉的，不是加的）：**

| 删除项 | 依据 |
|---|---|
| `budget_orchestrator.log_budget_decisions` + 其专用 `_format_counts` | 全仓（含 .md）**零调用方**；审计数据已由 `turn_preparation` 展平消费，该日志包装无消费者 |
| `Ports.get_model_window` / `AgentRunnerDeps.get_model_window` | soft budget 改造后零消费者 |
| `_resolve_default_max_chars(deps)` 的 `deps` 形参 | 函数体只 `return SEGMENT_CAPS[...]`，形参从未使用 |
| `DEFAULT_KEEP_RECENT_TOKENS`、`find_cut_point`/`build_compaction` 的该默认值 | 随 A3 双源一并消失 |

**验证（本轮真实输出）：**

- `pytest tests/engine/compression tests/infra/config tests/persistence` → **329 passed, 4 skipped, 4 xfailed**；
  清理 `log_budget_decisions` 后 `tests/engine/compression tests/persistence` → **279 passed, 1 skipped, 4 xfailed**。
- `pytest tests/engine/execution` → **452 passed**。
- 3 条失败全部为环境缺包（`litellm` / `pathspec` / `mcp`），已逐条看 traceback 坐实。
- `ruff check`（E,F,I,UP,B）对改动文件 All checks passed。

**本轮遗留（不粉饰）：**

| # | 遗留 | 建议 |
|---|---|---|
| R7 | 验收 13/14：剔段挖洞破坏字节前缀 → 缓存前缀在预算变化时作废 | 修：只从**尾部连续**剔 + 段对象带 `truncated/exhausted` 一等字段；需重新实测断点位置 |
| R8 | 验收 20：被 drop 的段在渲染层与"本来没有这段"不可区分 | 修：与 A4 同族，否则模型会凭印象补全 |
| R9 | 验收 18：`project_layout` / 3000ms / 20000 字符 / `exhausted` 全未实现 | 建议像验收 5 一样**划出范围**：该需求目前只存在于竞品调研文档 |
| R10 | 小模型绝对下界：`RESULT_MIN_CHARS=2000` 字符（≈500 tok）在 `w=2048` 下吃掉 h 的 50%；`SEGMENT_CAPS["result_per_result_chars"]=8000` 在 `w=2048` 下等于整窗 | 待拍板。与 A5 同类（绝对字符数在小窗口失去意义），但牵动全部 `SEGMENT_CAPS` 消费者 |
| R11 | CI 无 `ruff`/`mypy` 步骤 | 建议补；当前静态检查靠人工跑 |

### 11.5.11 第六轮：写死变量、配置漂移与残留断链的收尾（2026-12-15，实测记录）

用户第五轮后的反馈是"落地还不完善…还是存在大量写死变量、配置错误"。本轮不再加功能，
只做三类事：**修配置漂移、拆一符两义、清残留断链**。

**一、配置漂移（最严重，它让整个测试套件在收集阶段就死）**

`backend/configs/models.yaml` 与 `models.example.yaml` 的 `vision:` 段仍写着
`llm_provider: "openai"`，而 `VisionSettings` 早已没有该字段且 `BaseSettings` 默认
`extra="forbid"`。后果不是某个用例失败，而是 `tests/conftest.py:43` 的 `load_settings()`
在 fixture setup 阶段抛 `extra_forbidden`：

| 状态 | `pytest tests/engine/execution` 实测 |
|---|---|
| 修前 | `103 passed, 4 xfailed, **594 errors**` |
| 修后 | `744 passed, 4 skipped, 4 xfailed`（compression + execution + infra/config） |

两个 yaml 的 `vision.llm_provider` 已删。同批清理的还有三处**零读取**配置：
`EvolutionConfig.curator_enabled` / `dream_enabled`（只被 `runner_assembly` 手写映射写入，
真源是嵌套的 `curator.enabled` / `dream.enabled`）、`SubAgentSettings.model_routing`
（零读取）。后者还牵出一个**幽灵读取**：`_context_mixin._resolve_model` 里
`getattr(self._settings, "model_routing", None)` —— `self._settings` 是 `SubAgentConfig`，
而该 schema 从来没有 `model_routing` 字段，这个分支永远取到 `None`，子代理模型路由
从未生效过。字段与分支一并删除。

**二、一符两义：`priority_rank` 两张反向表**

`budget_orchestrator` 里有同一组档位映射的两份字面表，且方向相反：

```python
# 选段（:594 原）
priority_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
# 剔除（:744 原）
priority_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3}
```

同一个 `critical` 在一处是最小值、在另一处是最大值——改档位要同时改两处并各自取反。
统一为单一 `_PRIORITY_IMPORTANCE = {"low":0,"medium":1,"high":2,"critical":3}`
（**越大越重要**），选段取负、剔除取正。等价性可证：旧选段 rank 与新重要度满足
`old_rank = 3 - importance`（严格递减），旧剔除 rank 与新重要度**逐项相同**，未知档
两处都落 `medium`（旧默认 2 与 1 各自对应）。实测五个档位全部满足该关系。

**三、断链：`section_retention` 算了就扔**

`CompressionPreparation.section_retention` 在 `orchestrator` 有 **6 处写入**
（`active_from_preflight()` ×5、`durable_static()` ×1），全仓**零读取**。
唯一本该消费它的 `preservation.apply_section_retention_outcome` 也是零调用，
效果被"每轮重建段"掩盖。这是典型的第二真值：决策在 orchestrator 算一次，
然后在 `turn_preparation` 与 `cleanup_preservation_runtime_on_terminal_exit` 各重推一次。

清理（全部可证无行为变化）：

| 删除 | 证据 |
|---|---|
| `CompressionPreparation.section_retention` 字段 + 6 处写入 | `grep section_retention src tests` 只剩定义与死函数 |
| `preservation.apply_section_retention_outcome` / `_apply_active_sections_from_preflight` / `_apply_durable_static_sections` | 三者零调用，唯一调用者是彼此 |
| `retention.SectionRetention`（4 字段 + 4 校验器 + 4 构造器）、`apply_section_retention` | 收敛后只剩一种语义，折叠为 `retain_durable_static_sections(state)` |
| `orchestrator` 的 `field` / `SectionRetention` import | 变死 |

等价性实测：同一 `SystemPromptSectionState`（2 静态段 + 2 动态段 + 2 断点），
旧 `apply_section_retention(state, SectionRetention.durable_static())` 与新函数
`model_dump()` **完全相同**（`lifecycle_phase="durable"`、动态段清空、
`cache_break_sections` 只剩静态名 `["catalogs"]`）。新增
`tests/engine/compression/test_preservation_retention.py` 三条用例固化该语义
（此前该路径零覆盖）。

**四、写死变量：两处策略表与摘要器形状**

| 域 | 原状 | 现状 |
|---|---|---|
| 结果区材料策略 | `_material_policy.py` 两张内联表全是裸数字（`(None,3,None)`、`(1_000,1,5,700,1,2)` 等） | `RESULT_MATERIAL_CAPS` / `RESULT_MATERIAL_SQUEEZE_CAPS` 常量表；嗅探阈值 3/3/5/4、裁剪几何 0.7/120/40 一并入表 |
| microcompact 保留窗口 | `ToolResultLifecycle` 内联分档 | `TOOL_RESULT_KEEP_RECENT` + `TOOL_RESULT_KEEP_RECENT_DEFAULT` |
| 摘要器输出形状 | `[-5:]`、`len(...)-4`、`>5`、`-5` 四处各自写 5 | 全部由 `FALLBACK_SUMMARY_RECENT_USER_MESSAGES` 派生；`SEMANTIC_SUMMARY_*` 收 20 项行长/行数上限 |
| 软预算分母 | `stream._context_advisory` 用**历史段 / h**，`history_compaction` 用**整窗 / effective_window**，共用同一组 0.9/0.95 阈值 | 统一为 `history_tokens + shell + tools_wire` / `effective_window` |

结果区与摘要器两组的等价性由改动前后 dump JSON 逐字节 diff 证明（54+336+28+9 组与
12+12 组，`diff` 无输出）。软预算修的是**语义**：旧代码同一组阈值下
"整窗 92% 告警、历史段 103% 终止"两句话指的是不同的量，文案里的百分比会骗人。

**五、零引用符号清除（9 个）**

`PromptCacheRuntimeContract`、`DefaultPromptCacheRuntimeContract`、`NoopContextIngestor`、
`context_graph_metadata`、`extract_facts_from_message`、`build_memory_query_plan`、
`classify_compaction_reason`（+ 同文件 `ALL_REASON_CODES`）、`apply_section_retention_outcome`、
`inject_budget_warning`（+ 只被它引用的 `soft_budget.ratio_at_warning` /
`warning_injected` 两个**从未发出过**的指标）。逐个 grep 确认零引用后才删，
`fact_sheet.py` 随 `extract_facts_from_message` 一并删掉整段"LLM 提取事实"实现
（217 → 147 行）。

**六、吞异常的"防御性"兜底（与 soft budget 同型）**

软预算死链的成因不只是读错属性，还有 `except Exception: logger.debug(...)` 把它吞成静默。
本轮按同一形状清了三处：

| 位置 | 原写法 | 为何是坑 |
|---|---|---|
| `history_compaction._resolve_min_interval_entries` | `try: getattr(history_cfg, "min_interval_entries", 0) except Exception: return 0` | 字段在 `HistoryCompactionConfig` 上必存在（默认 25）；键名漂移时静默变成"无冷却"，冷却失效无人知 |
| `_result_llm_summary._per_result_should_skip` | `getattr(prs, "threshold_chars", 0)` / `getattr(prs, "excluded_tools", ()) or ()` | `prs` 是必填 `PerResultSummaryConfig`，默认值 0 意味着"阈值消失→全部结果都送 LLM 摘要"，反向失效 |
| `stream._context_advisory` | 整段配置读取 + 判定 + 渲染都包在 `except Exception: logger.debug` | 只有渲染（运维可自定义 `warning_template`）会真失败；配置读取与判定被同一个宽 except 盖住，与死链同型 |

前者改直接属性访问；后者把 `try` **收窄到 `render_budget_warning` 一处**，其余失败直接抛。
理由：安全阀/告警的静默降级比崩溃更贵——崩溃一次就被修，静默降级永远没人发现。

同一形状的 `getattr(obj, "f", 默认值)` 兜底在压缩/上下文/query/loop 四域又清了 9 处
（`pre_request_pipeline` 的 `tool_mutation_policy`/`session_id`/两个计数/两个 vision 字段、
`turn_planner` 的 `headless`/`subagent_depth`、`turn_preparation` 的 `unattended`/
`skill_route_hints`/`session_id`、`orchestrator` 与 `history_compaction` 的 `len(tree.entries)`、
`trajectory_scope` 的 `tree.entries/order`）——每处都用 `model_fields` / `dataclasses.fields()`
实测过字段存在且形参非 Optional 才改。`pre_request_pipeline` 那处原本还有
`except Exception: _image_tokens = 0`，会把"配置读失败"变成"0 张图可内联"，预算面静默失真。

顺带抓到两个**真幽灵读取**（这次不是兜底噪音，是读一个从来不存在的属性）：

| 位置 | 实情 | 处理 |
|---|---|---|
| `memory_selector._build_selection_prompt` | `getattr(task_profile, "name"/"priority", ...)`，而 `TaskProfile` 只有 `material_types`/`prefers_tooling`/`requires_grounding`/`notes` → LLM 选择器提示词里 `task_profile: …` 那行**恒为 "general / balanced"**，从未携带信息 | 删掉那行与 `task_profile` 形参（它唯一用途就是喂这行假值），连调用链与测试桩一并清；要接真实信号得先定义语义，不能靠 getattr 猜 |
| `trajectory_scope` | `getattr(tree, "turn_counter", None)`，`SessionTree` 无此字段（只有 `state.turn_counter`/`ns.turn_counter`）→ "快路径"从未执行，每轮都掉进数 user 条目的兜底（结果恰好等价，所以没暴露） | 删幽灵分支，只留真正在跑的那条 |

**七、验证（本轮真实输出）**

- 全量 `pytest tests`：`52 failed, 2465 passed, 5 skipped, 4 xfailed, 23 errors`（连跑两次结果一致）。
  其中一次运行曾报 `53 failed`，重跑两次均回落到 52 且失败集合与基线逐条相同，未复现——
  那一次的完整失败清单没有保留，不排除是缺包/时序抖动，**不计入结论也不掩盖**。
- **52 条失败逐条在 HEAD（`bc01f6e`）worktree 上复跑，结果同为 `52 failed`，集合完全一致** ——
  即本轮零回归；失败根因全是解释器缺包（`reportlab` / `pathspec` / `bs4` / `litellm` /
  `aiohttp` / `mcp` / `regex` / `python-multipart`），23 个 error 同因。
- `ruff check --select E,F,I,UP,B` 对全部改动文件（含 4 个新增文件）：`All checks passed!`
- 文档同步：`docs/architecture/modules/07-context-compression.md` 的符号表与**配置项表**
  都改到与 schema 逐字对齐。后者原表列着 6 个**不存在**的配置键
  （`threshold` / `system_budget` / `dynamic_budget` / `result_budget` / `history_budget` /
  `compaction_timeout_s` / `circuit_breaker_threshold` / `emergency_ratio` /
  `bootstrap_file_warn_bytes` / `archive_cache_max_entries`）。`agent.context` 是
  `extra="forbid"`，照着原表写 yaml 会在启动时炸；现区分"真实配置键"与"模块常量"两张表。

### 11.5.12 第七轮：配置面 4 键、剔段改尾部连续、绝对下界删除、任务画像接真信号（2026-12-16，实测记录）

四项改动来自用户批复「A / conda pyclaw / B1 ② / B2 ① / B3 ① / B4 ②」。

**一、B1② 压缩配置面 9 键 → 4 键**

实测（`PYTHONPATH=src python -c "..."`）：

```
CompactionConfig.model_fields          == ['model', 'timeout_seconds', 'safety']
CompactionSafetyConfig.model_fields    == ['enable_autocompact_breaker', 'enable_soft_budget']
CompactionConfig.model_config['extra'] == 'forbid'
```

`HistoryCompactionConfig` / `SoftBudgetConfig` / `ToolResultCompactionConfig` /
`PerResultSummaryConfig` 四个类与 `schema/config/compaction_defaults.py` 整文件已删除
（全仓 grep 零定义）。消费者改吃常量表：`MIN_INTERVAL_ENTRIES`、`MAX_CONSECUTIVE_FAILURES`、
`PREDICTIVE_HORIZON/MIN_SAMPLES`、`SOFT_BUDGET_WARNING/TERMINATE_RATIO`、`PTL_MIN_KEEP_DIVISOR`、
`CHUNK_BUDGET_NUMERATOR/DENOMINATOR`、`TOOL_RESULT_KEEP_RECENT`。

`preamble_no_tools` 不再有开关——摘要器不许调工具是**不变量**，留开关等于允许错配置。

**二、B2① 剔段从"按名次挖洞"改为"从尾部连续整段丢"**

同时删掉整套名次机制：`system_prompt._section(evict_rank=)` 形参、5 处实参、
`budget_orchestrator._EVICT_RANK_FALLBACK`、`_apply_budget_blocks(use_block_priority=)`
布尔形参（一符两义）。拆成两个函数：`_apply_static_shell_budget()`（尾部连续 drop、
不落盘、保字节前缀）与 `_apply_priority_budget()`（结果区/动态区，按信息价值 persist 或丢）。

段序重排为 12 段，**不可剔 7 段前置、可剔 5 段尾部连续**：
`role → expert → principles → rich_output → delegation → data_safety → expert_discovery`
（止于此）`→ tools → workspace → reference_sources → catalogs → bootstrap`。

修正前实测暴露的真问题：旧段序下 `expert_discovery` 卡在 index 8、`data_safety` 卡在 index 4，
尾部扫描一进门就 `break`，**可剔集合实际只有 `{catalogs, bootstrap}`**——`tools` /
`workspace` / `reference_sources` 是"永远撤不动的死段"，而 `evict_rank` 却声称它们可撤。
重排后实测：

```
full shell = 13213 tok，可剔容量 10575，壳地板 2638（旧 4828）
w=8192   s_budget=1638  超预算   ← 唯一超预算档，8K 窗口本就不够
w=16384  s_budget=3276  OK
w=32768  s_budget=6553  OK
w=131072 / 200000 / 262144  OK
```

静态池**不再 persist**（`_ExplodingPorts` 守卫钉死：调 `persist_context_block` 即断言失败）。
理由：壳段是 `PromptInputs` 的纯函数，下轮逐字节重建，落盘换不来可恢复性，反而制造挖洞（D15）。

验收 13/14 因此关闭：`xfail(strict)` 摘除，
`test_persisted_middle_section_breaks_byte_prefix_in_production_path` 改为正向断言
`full.text.encode().startswith(trimmed.text.encode())`，并另加 `assert not any(persisted)`。
新增形态守卫 `test_truncatable_sections_form_contiguous_tail()`——可剔段必须构成尾部连续块，
否则用例本身就是空转。

**三、B3① 结果区字符预算去掉绝对下界**

删 `RESULT_MIN_CHARS=2000` / `RESULT_MIN_BLOCK_CHARS=1200`。实测旧值缺陷：

```
w=   2048 d=  122 agg_chars=2000 (16.4x d) 占 effective_window 130.208%  ← 预算比整窗还大
w=   4096 d=  245 agg_chars=2000 ( 8.2x d) 占  65.104%
w=   8192 d=  491 agg_chars=2000 ( 4.1x d) 占  32.552%
w=  16384 d=  983 agg_chars=3932 ( 4.0x d) 占  31.999%                  ← 下界在此失效
w= 131072 d=12288 agg_chars=49152 (4.0x d)                              ← 与旧值逐字相同
```

现在 `aggregate = dynamic × RESULT_DYNAMIC_CHARS_FACTOR`，无 `max()`、无平台期；
`context block` 聚合 `= int(token_budget × CHARS_PER_TOKEN × CONTEXT_BLOCK_RATIO)`。

`SEGMENT_CAPS["result_per_result_chars"]=8000` **实测判定不是缺陷**：10 万字符的 bash 结果
在 w=2048/8192/32768 下都被聚合闸压到 124 字符，w=131072 压到 8196 ≤ `d×4=49152`。
单条上限始终被"骨架闸 + 聚合闸"两道夹住，保留为产品可读上限。

新增 `test_result_zone_char_budget_has_no_absolute_floor`（断言 `agg // CHARS_PER_TOKEN <=
effective_window`）与 `..._is_monotonic_in_window`（断言无重复值 = 无平台期）。

**四、B4② 记忆选择器接 `TaskProfile` 真信号**

删掉幽灵读取 `getattr(task_profile, "name"/"priority", 默认值)`——`TaskProfile` 只有
`material_types` / `prefers_tooling` / `requires_grounding` / `notes`，原代码恒取默认值，
提示词里永远是一行假的 `task_profile: general / balanced`。

新 `_task_profile_hints()` 把四个真实字段翻成**偏置**判据（不是硬过滤），方向与
`TaskProfile.tune_block` 同源，避免"选择器挑的"与"块优先级排的"互相打架；无信号时
`profile_block` 为空串，不输出占位行。`notes` 单条按 `MEMORY_TASK_NOTE_MAX_CHARS=160` 截断。

`select_relevant_memories(task_profile=...)` 设为**必填** keyword（强制生产调用点显式传值），
`memory_retriever.retrieve_evidence` 已真实接入。新增 5 条用例覆盖：无信号不出块、
无 `general / balanced` 假值、四字段逐一进提示词、`False` 不产生噪声、长 note 被截断。

**五、验证（本轮真实输出）**

- 全量 `pytest tests`：**`2972 passed, 4 skipped, 1 xfailed`（337s，零失败）**。
  此前唯一失败项 `test_pdf_has_selectable_text_layer` 本轮通过；实测
  `/Applications/LibreOffice.app/Contents/MacOS/soffice` 存在（2026-11-28），判定此前为
  间歇性环境抖动，不计入本轮结论也不掩盖。
- `ruff check --select E,F,I,UP,B` 对 95 个改动/新增文件（分 5 批全量跑）：`All checks passed`。
  全仓基线仍有 126 处存量违规（R11，CI 未接 ruff），本轮未动。
- 文档同步：`context-window-sdd.md`（验收 13/14、R5/R7/R10/R14、P1-05b 否决推翻、§3.4 标注否决）、
  `context-config-reference.md`（§1.1 `extra="forbid"` 覆盖两层、§1.3 4 键、§2.3/§2.4 派生链与
  68 项常量、§3.2 迁移对照、§4 速查）、`architecture/modules/07-context-compression.md`
  （失效符号 3 处、配置项表 19 行 → 4 键）、`architecture/modules/01-execution-engine.md`、
  `context-layout-design.md`。

**本轮遗留（不粉饰，含前几轮项的现状）**

| # | 遗留 | 现状 |
|---|---|---|
| R7 | 验收 13/14 剔段挖洞破坏字节前缀 | **v7 已修**：剔段改为尾部连续整段丢，`evict_rank` 元数据删除、静态池不再 persist；实测 w=32768 起壳地板 2638 tok 可容纳 |
| R8 | 验收 20 被 drop 的段在渲染层不可区分 | **v8 已修**：`SystemPromptSectionState.dropped_sections` 记下被静态壳整段丢弃的段名（丢弃顺序），一路从 `build_frozen_prefix` 的 audit（`reason="trim_shell_tail"`）带到 `turn_preparation` 的快照，并**跨 `durable` 收敛存活**（`retain_durable_static_sections` 此前会把它重置为空，同本轮修复）。不新增 `truncated`/`exhausted` 字段：本仓静态壳只做整段丢、不挖洞，「被裁」与「本来没有」用一张丢弃名单就能区分，加两套布尔标记是重复表述。见 §11.5.15 |
| R9 | 验收 18 目录不预扫描：`project_layout` / 3000ms / 20000 字符 / `exhausted` 全未实现 | **v8 已划出范围**（用户 2026-12-16 决定）：改为设计裁定「布局按需发现」，不是"待实现"。实测 20000 字符在三档小窗口下占静态壳 90%–359%，且静态壳尾部整段丢会把它整段扔掉；能力已由 `glob`/`file.read`/`grep` 覆盖。论证与实测数据见 §11.5.14 |
| R10 | 小模型绝对下界 `RESULT_MIN_CHARS=2000` / `RESULT_MIN_BLOCK_CHARS=1200` | **v7 已修**：两个绝对下界删除，字符预算只留系数（`dynamic × 4` / `token_budget × 4 × 0.6`）。实测 w=2048 旧值 2000 字符 = `d×16.4` = effective_window 的 130%；`SEGMENT_CAPS.result_per_result_chars=8000` **经实测不是缺陷**（单条结果始终被聚合预算与骨架两闸夹住：w=2048/8192/32768 下 100k 字符结果压到 124 字符，w=131072 压到 8196 字符 ≤ d×4），故保留为产品可读上限 |
| R11 | CI 无 `ruff`/`mypy` | **v8 已修**：`tests.yml` 新增 `backend-lint` job（`ruff check src --select E,F,I,UP,B` + `ruff format --check src tests`，均零容忍），`ruff==0.15.14` 精确 pin 冻结规则集与重排结果，src 的 check 存量 20 处已清零；tests 侧 check 仍不跑（格式化后实测存量 **78 处**：E501 63 / I001 8 / E402 6 / UP035 1），格式则全仓覆盖（1126 文件零差异） |
| R12 | `foundation/telemetry.CacheBreakDetector` 在删掉 `DefaultPromptCacheRuntimeContract` 后零运行时消费者（仅剩定义 + `telemetry/__init__` 导出） | **已闭环**：全仓 `grep -rn CacheBreakDetector --include=*.py` 零命中，符号与导出都已删除，只剩本文这一行记录 |
| R13 | 软预算可观测性缺口：`ratio_at_warning` / `warning_injected` 两个指标随死函数一起删除，活路径 `_context_advisory` 目前**不发**任何软预算指标 | **v8 已修**：`_inject_directives` 在警告**真正写进 system 之后**补发 histogram + counter，`last_turn` 压制与 system 形态异常两种"未注入"情形都不记账；见 §11.5.13 三 |
| R14 | 记忆选择器提示词现在**不含任何任务信号**（原来的 `task_profile: name/priority` 是 read 不存在属性的产物，恒为 "general / balanced"） | **v7 已修**：`_task_profile_hints()` 把 `prefers_tooling` / `requires_grounding` / `material_types` / `notes` 四个真实字段翻成偏置判据（方向与 `TaskProfile.tune_block` 同源），无信号时整块不出现；`memory_retriever.retrieve_evidence` 把 `task_profile` 真实传入 |

### 11.5.13 第八轮：类型收紧、lint 闸门与软预算指标（2026-12-16，实测记录）

**一、`LoopRuntime.deps: Any` 收紧暴露的 10 处断链（commit `51cb3c2`）**

`Any` 是断链的放大镜，不是风格问题：把它收紧成 `AgentRunnerDeps` 之后，mypy 一次性
报出 10 处"被 Any 掩盖的真实不一致"，全部按"改契约而不是加 cast"处理。

| 位置 | 性质 | 处置 |
|---|---|---|
| `hooks.__init__.refresh_heavyweight` | Protocol 漏声明实参 `file_paths` | 补进 Protocol |
| `loop/terminal.py:wait_for_clarification` | 3 处各自判 `session_queue is None` | 入口一次收窄，把 `check_hitl` 的不变量固化成前置条件 |
| `loop/terminal.py:get_steering_messages` | Protocol 缺引擎实际消费的面 | 补 `drain_steering` + 新增 `SteeringMessageRef` 最小视图（只声明 `content`，避免 schema 反向依赖 app.web） |
| `loop/terminal.py:persist_snapshot_fn` | `session_store` 可空传入非空 | fail fast：静默跳过会让 checkpoint 永久缺失，恢复时表现为"这次 run 从未存在" |
| `dispatch/tools.py:71` | `HookDispatcher \| None` | 局部变量收窄 |
| `compression/history_compaction.py` `_CompactionDeps` | 协议成员与实际访问方式不一致 | 删 `autocompact_breaker` / `on_compaction_node` 两个假成员，`context_compactor` 改只读 `@property`，`session_store` 改可空（调用点 fail fast） |

**超出 mypy 提示范围的实测缺陷**：`_resolve_breaker` 曾把 `AutocompactBreaker` 挂到
`deps.autocompact_breaker` 当缓存。`deps` 是长期容器（应用级 `web_deps.runner_deps`，或按
`user+workspace` 缓存的那一份），**每个 run 不复制**——挂上去之后被该作用域下所有会话共享：
A 会话连续失败 3 次，B 会话的压缩就会被判熔断。熔断计数的唯一所有者是
`CompressionRuntimeState`（随 run snapshot 落盘），`AutocompactBreaker` 只是单次压缩流程内的
可变投影，每次重建即可，缓存已删除。

**二、ruff 闸门接线（commit `3135e78`）**

- `tests.yml` 新增 `backend-lint` job：`python -m ruff check src --select E,F,I,UP,B`，零容忍。
- `ruff==0.15.14` 精确 pin：ruff 每个 minor 都会往既有规则组里加新规则，浮动版本会让闸门
  在零代码改动下变红。
- 不跑全量 `select`：`N815`（56 处，HTTP/JSON camelCase 外部契约）与 `ANN401`（19 处，
  插件协议/JSON payload 边界有意为之）**不能靠改代码解决**；`tests` 存量实测 98 处（E501 83 /
  I001 8 / E402 6 / UP035 1）要接得先单独清一轮。先钉死今天就能强制的部分，理由与清单见
  `docs/backend-static-gates.md` §5。
- 清存量过程中修掉 4 处**测试侧真缺陷**（非风格）：`test_projection_audit.py` 的 `main()`
  调用 4 个已改名函数（脚本执行必 `NameError`）+ `sys.exit(1)` 会中断整个 pytest 会话；
  `test_subagent_tool_collaboration.py` 缺 import（符号只存在于注解）；`test_review_delivery.py`
  死变量；`pdf_layout_probe.py` 解包了不用的 key。

**三、R13：软预算指标在注入点补发**

`ratio_at_warning` / `warning_injected` 两个名字此前只有声明、没有活路径（随死函数
`inject_budget_warning` 一起删）。本轮在活路径补回，但**不在判定处发**：

- `_context_advisory` 返回 `_ContextAdvisory(text, ratio)`（frozen dataclass）——占用率必须
  跟着正文走到写入点，写入时已拿不到 verdict。
- 新增 `_inject_directives(state, decision, advisory)` 承担"压制 → 写入 → 记账"：只有
  `_append_system_directive` 返回 True **且** `directive.scope == CONTEXT_ADVISORY_SCOPE`
  才调 `emit_soft_budget_warning(ratio)`。
- 为什么不能在判定处发：`last_turn` 会把上下文 advisory 整条压掉（`render` 只返回
  `final_turn`）；system 形态既非 `str` 也非 `list` 时写入返回 False。这两种都不算"已注入"，
  在判定处发会让计数与模型实际看到的字节对不上。
- 对下游而言这是**新增数据**而非恢复旧数据：那两个名字从未被发出过。

新增 3 条用例（注入成功 → counter +1 / histogram count+1 且 sum 等于 occupancy；`last_turn`
压制 → 两个指标都不动而 `final_turn` 照旧注入；system 形态异常 → 同样不记账）。

**四、验证（本轮真实输出）**

- `mypy`（strict，`pyclaw` 环境）：`Success: no issues found in 825 source files`。
- `ruff check src --select E,F,I,UP,B`：`All checks passed`（存量 20 → 0）。
- 全量 `pytest tests`：**`2979 passed, 4 skipped, 1 xfailed`（664.87s，零失败）**，
  与清理前逐项一致，新增 3 条即 2976 → 2979。

### 11.5.14 第九轮：验收 18 划出范围（2026-12-16，用户决定）

**裁定**：`workspace` 段**不预扫描目录**，布局按需发现。这是设计结论，不是"待实现项"。

**复核实测（本轮重跑，不引用第五轮结论）**

| 检查 | 结果 |
|---|---|
| `grep -rn "project_layout" backend/src` | **0 命中**（唯一出现处是守护测试的注释与断言） |
| `grep -rn "exhausted" backend/src` | 只有 `SoftBudgetExhaustedError` / `maybe_raise_soft_budget_exhausted`（软预算终止）；**不存在**段级 `exhausted` 字段 |
| `SystemPromptSectionRecord` 字段 | `name`/`block_id`/`zone`/`stability`/`priority`/`cacheable`/`truncatable`/`replaceable`/`estimated_tokens`/`content_digest`/`metadata`——无 `truncated`/`exhausted`。R8 已改在**状态层**解决（`SystemPromptSectionState.dropped_sections`），不往段记录上加布尔标记：静态壳只做整段丢，被丢的段连记录都不存在，标记无处可挂 |
| `workspace_section(inputs)` | 纯 `PromptInputs` 的静态函数，不读文件系统 |
| 段位置 | static 区、`truncatable=True`、可剔尾部第 4 位（撤除序 bootstrap → catalogs → reference_sources → **workspace** → tools） |
| 裁剪语义 | `_apply_static_shell_budget`：只从尾往前**整段丢**，遇第一个不可剔段即停，不做段内截断 |

**为什么不做（按可验证性排序）**

1. **预算装不下**。20000 字符 ÷ `OTHER_CHARS_PER_TOKEN`(3.4) ≈ **5882 tok**；`resolve()` 实测
   `s_budget`：w=8192 → 1638、16384 → 3276、32768 → 6553、65536 → 16384、131072 → 32768。
   即 20000 字符在 ≤32768 三档分别占静态壳 **359% / 180% / 90%**，而静态壳还要装
   role / principles / data_safety / tools，不可能容下。
2. **它会被整段丢弃**。静态壳是尾部整段丢，`workspace` 排在 `tools` 之前：预算不足时先丢
   bootstrap / catalogs / reference_sources，再丢 workspace 本身。**扫 10000 个文件付掉 3000ms，
   产出却被整段扔掉**，模型看到的字节与"本来没有这段"完全一样（R8 补的可观测性
   正是为此：`dropped_sections` 至少让「被裁」在快照里留名，而模型看到的字节无法区分）。
3. **能力已覆盖且更准**。`engine/toolkit/file/glob.py` + `file.read` + `grep` 就是按需发现，看到的是
   **当下**目录而不是某次快照；预扫描还会让冻结前缀随目录内容变化——每写一个文件就改缓存前缀，
   直接打掉验收 14 刚修好的前缀复用。

**考虑过但否决的替代方案**：做「限深一层的窄清单」（≤400 字符、只列顶层目录名 + 条目数）。
否决理由：它要自带 cap 常量、失效时机与孤儿段处理，等于在静态壳里塞一个会变的长生命周期段；
而它想解决的问题（模型不知道从哪儿找起）`glob` 一条命令就能解决。

**附带发现：这条验收项是竞品语义的直译，两处口径与本仓不兼容**（依据
`context-window-competitor-survey.md` §2.1 的源码摘录，常量 `jl=2e4` / `Fl=1e4` / `Il=3e3`
就是 20000 字符 / 10000 文件 / 3000ms 的出处）：

| 维度 | 竞品 | 本仓 |
|---|---|---|
| 预算单位 | **字符**，整套代码无 tokenizer | **token**（几何 `s+d+r+h+tools==w` 全按 token） |
| 预算归属 | **段内局部**：`project_layout` 那 20000 字符独立成账，不影响别的段 | **共享静态壳** `s_budget`，段间争用同一个池 |
| 超限降级 | 三级：整块放 → 逐行压 → 打 `[Result too long, omitted]` + `exhausted` | 只能**整段丢**（段内截断会让壳不再是上次全壳的字节前缀，验收 13/14 直接破） |

也就是说：照字面实现这条，等于在 token 几何之外再引入一套字符制、段内独立、允许段内截断的
预算模型——那不是在补一个功能，是在系统里开第二个预算体系。

**落地**：保留 `test_workspace_section_does_not_scan_directory_yet`，注释改为记录该裁定——
它现在是**设计守卫**而非 TODO 探针，将来谁去实现预扫描，这条会先红。

### 11.5.15 第九轮（续）：验收 20 可观测性闭环（R8，2026-12-16）

**缺口**：静态壳裁剪发生在 `build_frozen_prefix` 内部，被丢的段**整段消失**——`static_sections`
里没有它，`metadata` 里也没有任何标记。于是「这段被预算裁了」与「本来就没有这一段」
（未部署技能、无 bootstrap、空人格）在快照里完全同形。日志里有 WARNING，但日志不是快照，
重启后审计拿不到。

**为什么改状态层而不是段记录**：被丢的段连 `SystemPromptSectionRecord` 都不会生成，
往记录上加 `truncated`/`exhausted` 等于给一个不存在的对象挂标记。丢弃是**壳级事实**，
所以记在 `SystemPromptSectionState`：`dropped_sections: list[str]`（按丢弃顺序）。

**链路（逐段可查）**

| 步 | 位置 | 事实 |
|---|---|---|
| 1 | `compression/budget_orchestrator._apply_static_shell_budget` | 每丢一段追加 `BudgetDecision(action="drop", reason="trim_shell_tail", source=<段名>)` |
| 2 | `execution/request/system_prompt.build_frozen_prefix` | 从 `budget.audit_trail.decisions` 筛 `reason == "trim_shell_tail"` 的 `source`，交给 `SystemPromptResult.dropped_sections`；无预算分支给 `[]` |
| 3 | `execution/query/turn_preparation`（第 432 行） | `build_system_prompt_section_state(layout, dropped_sections=frozen_result.dropped_sections)` |
| 4 | `execution/checkpoint/persistence` | `AgentCheckpoint.system_prompt_sections` 落盘，`model_dump(mode="json")` 带上该字段 |
| 5 | `compression/retention.retain_durable_static_sections` | **本轮同修的断链**：它用 `type(state)(...)` 重建状态，原先没传 `dropped_sections`——运行终结收敛到 `durable` 时会被重置成空，落盘快照变成「静态段还在、被裁记录消失」。已补 `dropped_sections=list(state.dropped_sections)` |

生产调用点各只有一处（`grep build_frozen_prefix` → `context_preparation:373`；
`grep build_system_prompt_section_state` → `turn_preparation:432`；`SystemPromptSectionState(...)`
构造点 → `_prompt_types:155` 与 `retention:24`），所以不存在第二条半接线的路径。

**实测**

```
全预算壳段：principles / rich_output / data_safety / tools / workspace / reference_sources / bootstrap
w=8192（s_budget=1638）裁剪后：principles / rich_output / data_safety
dropped_sections = ['bootstrap', 'reference_sources', 'workspace', 'tools']
```

序列化与旧快照兼容（实测）：

```
dump keys  = ['cache_break_sections','dropped_sections','dynamic_sections','lifecycle_phase','static_sections']
roundtrip  = ['workspace','tools']
旧快照（无该键）解析 → dropped_sections = []
```

**用例改造**：`test_acceptance_gaps.py` 的 `xfail(strict=True)` 用例摘掉标记，改名为
`test_dropped_section_is_recorded_in_section_state`（断言 `dropped_sections` 与
「全预算 vs 裁剪后」的差集一致，且与 `static_sections` 无交集），并补反证
`test_absent_section_is_not_recorded_as_dropped`（未超预算时列表为空；无 bootstrap 输入时
bootstrap 段根本不产生、也不能出现在丢弃名单里）。`test_preservation_retention.py` 补
`test_durable_static_keeps_dropped_sections`。实测 `tests/engine/compression`：**246 passed**。

### 11.5.16 附：格式闸门（`ruff format --check src tests`）

与上下文域无关，但 R11 的收尾顺带把第三道静态闸门接上了，记在这里便于追溯。

| 项 | 实测 |
|---|---|
| 格式化前存量 | `ruff format --check src` 重排 143 文件、`tests` 114 文件 |
| 一次对齐后 | 全仓 **1126 文件零差异**（用 pin 的 0.15.14；0.15.22 会漏掉 2 个 `_manifest_generated.py`） |
| 零语义变更 | 257 个改动文件逐对比 `ast.dump`：256 全等，1 个只差 docstring 内空行的行尾空格 |
| tests 侧 check 存量 | 98 → **78**（E501 83→63、I001 8、E402 6、UP035 1） |

**格式化撞出的真冲突**：`documents` 域的生成物门禁（`document_style.py --check` 逐字节比对
`theme.py` / `numbering.py`）与格式化天然矛盾——模板手写的空行数不满足 formatter。
处置是让模板产出格式化后的形状（补两处空行），不是把生成物排除出格式化：排除只是把冲突
藏起来，下次重新生成又会写出不合规的文件。详见 `docs/backend-static-gates.md §5.1`。

---


## 12. 决定台账（V3–V12 用户已确认；其余按推荐执行，无待拍板项）

| 项 | 决定 | 依据 / 重评条件 |
|---|---|---|
| **V3 缓存断点是否改尾部滚动式** | **不改（用户已确认）**：维持稳定段固定 1–2 个断点 | pi 能滚动的前提是历史 append-only；我方用「摘要消息对」形状，历史被改写，滚动会打碎前缀。**仅当将来把压缩改成日志指针式（pi 形状）才重评** |
| 三档是否够（B3） | 先用三档上线 | 现网出现 200K 类怪窗口时加档（1 行常量） |
| **窗口与旋钮（用户评审）** | **窗口恒等于预备期模型的 `context_window`**；预算面零旋钮，`r` 由公式推导，档位由 `w` 自动选 | 预备期模型是窗口唯一事实源；暴露旋钮能配出必超窗的值（D28/D29/D36 / INV4/INV12/INV15 / 验收 1b/2b） |
| **配置策略（用户评审）** | **精简配置，不是零配置**：compaction 留 4 个真开关，subcaps 删除，硬编码收敛到单一常量表 | 删的是系统能自己算的键，留的是必须人工止血的开关（D30/D31/D32 / INV13 / 验收 1c/1d） |
| **硬编码范围（用户评审）** | **只处理上下文域**，不动 memory/document/security 等域；schema 4 键保留默认值（A 方案） | "零硬编码"是业务代码零字面量，不是常量为零；B 方案（无默认）与精简配置矛盾（D33/INV14 / 验收 1e） |
| **等价承诺（批判审查）** | **撤回 P1 行为等价**，改为**行为重基线**：`keep_recent` 从 12000 降为 ≈7585–8043。**用户已确认采纳 A 方案**：固定 `ratio=0.0916`、`keep_recent=ratio×h` 浮动（V10 关闭） | `working_set_ratio` 按 `×w` 校准但公式 `×h`，口径错配；B 方案（反解 0.1395 锁绝对值）会让 ratio 随 tools_wire 浮动，破坏常量单源（D34 / 验收 1） |
| **模型口径（批判审查）** | **预备期 `effective_model`**，不是"激活模型"；fallback 走溢出回收重建预算 | client fallback 在预算算完后，无法预防（D36/INV15 / 验收 2b） |
| **前置闸（批判审查）** | **P4 待设计**，不作为硬不变量/阻塞验收 | 我方无 pi 式 prompt 循环，落点未确认（D37 / 验收 26/27 conditional） |

**用户已明确关闭的项**：V3（断点不滚动）、V4（精简配置）、V5（删预算旋钮）、V6（subcaps 删除）、
V7（硬编码收敛）、V8（只处理上下文域）、V9（范围与 A 方案默认值）、V10（撤回等价 + 采纳 A 方案固定 ratio）、
V11（预备期模型口径）、V12（前置闸降级 P4）。共 10 项，全部纳入本文。

**第七轮批复（2026-12-16，用户逐项编号）：**

| 项 | 决定 | 落地位置 |
|---|---|---|
| A | 批准 A1（`python-multipart` 转生产依赖）/ A2（提交按域拆分）/ A3（统一在 conda `pyclaw` 环境执行） | A1 已进 `pyproject.toml` 的 `dependencies`；A3 本轮全部命令在 `pyclaw`（3.12.0）下跑 |
| B1 ② | compaction 配置面压回 4 键 | §11.5.12 一 |
| B2 ① | 壳段剔除只从尾部连续整段丢，恢复字节前缀 | §11.5.12 二（验收 13/14 关闭） |
| B3 ① | 结果区绝对下界改为随窗口派生 | §11.5.12 三 |
| B4 ② | 记忆选择器接入 `TaskProfile` 真实信号 | §11.5.12 四 |

其余条目（A2/A3/A4/A6/B3/N2/N7/C1 等）已有推荐值且不阻塞开工——**按推荐执行**，
与本文行文一致；详见 `context-open-questions.md` v5.5 同步版。它们不是"待拍板"，
而是"已按推荐落地、仅在用户明确否决时才重评"。
