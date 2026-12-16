# 上下文预算与窗口配置设计（v5.5 批判审查修订：撤回等价承诺，窗口=预备期模型，前置闸待设计）

> 状态：设计稿 v5。v4 由**四家竞品的逆向调研**驱动（`context-window-competitor-survey.md`）；  
> v5 由**第五家 pi-mono 的源码级调研**驱动（`context-window-pi-survey.md`，TS 源码、行号可复现）。  
> **v5.6 落地修订**：`context_constants.py` 集中常量表已删除（实测 51/77 单一消费方），
> 改为**常量归属主模块**。本文涉及该文件的段落已加作废标注，清单见
> `context-config-reference.md` §2.4。
> 范围：`agent.context.budget`、`agent.context.compaction` 的窗口相关字段，`models.yaml` 的  
> `context_window` / `max_output_tokens` / **`cache_control_format`** 的消费方式。
>
> **v4 的核心判断**（保留）：v3 把「配置变少」做对了，但把「几何」用错了地方。  
> 全局几何的正确用途是**给历史分配空间**；而**壳段超限不该升级成几何失效**。  
> 同行的做法是每段一个字符上限，超了截断本段并上报，模型照常跑。  
> 把这两件事拆开，配置面从 4 键降到 3 键，D16 从「接受的代价」变成「不存在的问题」。
>
> **v5 的核心判断**（增量）：pi 用「provider `usage` 当锚 + 尾部估算」拿到更准的数字，  
> 但同一个 `estimateContextTokens` 有两个口径、被不同调用点混用，导致阈值回退路径低估、  
> 压缩收益高估一个壳。结论是：**精度不能靠第二套计数换**。v5 保持 `count_text` 为唯一计量源，  
> provider 用量只进 `budget.estimate_drift` 指标；同时补两道闸、不变式断言与产物可信门禁。

---

## 0. 为什么「少」和「拆开」是同一件事

### 0.1 键数就是复杂度上界

v1/v2 的预算面约 **25 个数值键**（`system_zone_tokens`、`dynamic_zone_tokens`、`output_reserve_tokens`、  
`history_floor_min`、`history_floor_divisor`、`keep_recent_tokens`、`summary_output_token_cap`、  
`ptl_min_keep_tokens`、`chunk_ratio`、`predictive_threshold`、`aggregate_char_budget`、  
`per_result_char_cap`、`doc_inline_min/max_chars`、`reinject_file_tokens`、`l1_snapshot` …），  
彼此约束至少 7 条：

| 约束                                         | 现状                                           |
| ------------------------------------------ | -------------------------------------------- |
| `output_reserve ≥ max_output_tokens`       | 注释要求，无 validator，现值 24576 < 32768（D2）        |
| `system + dynamic + reserve ≤ window`      | 有 validator，但用配置窗口（D1）                       |
| `history_budget ≥ keep_recent × 1.5`       | 只有 warning，不阻断（`context_preparation.py:361`） |
| `summary_cap ≤ 0.4 × history_budget`       | 运行时 clamp，反推不出配置意图                           |
| `history_floor_min ≤ history_budget`       | 无校验                                          |
| `ptl_min_keep ≤ history_budget`            | 无校验                                          |
| `window_tokens` vs `models.context_window` | 无校验，两个都"能改"（D6）                              |

7 条约束 = 7 类可配错的组合。**这就是"来回交叉配置太乱"的机制。**

### 0.2 根因：把可推导量做成了配置项

v1 说根因是「预算挂在进程级配置上，而窗口是每请求的事实」；v2 说是「进程内有三个快照」。  
两者都对，但都只是**传播层**的根因。真正的根因在更上一层：

> **把「可以推导出来的量」做成了配置项。**

`history_budget` 是窗口减去其他分区后的**余量**，它不需要配置；  
`keep_recent` 是历史预算的固定比例，不需要配置；`summary_cap` 等于 `keep_recent`，更不需要配置。  
它们被做成 3 个独立键之后，就必须有 validator 去保证「余量 ≥ 1.5 × keep_recent」，于是配错才成为可能。

**能推导的绝不配置**——这一条同时消掉 10 个键和 5 条约束。

### 0.3 v4 新增的根因：一个几何管了两件事

v3 让 `s = min(shell_tokens × 1.15, system_cap_ratio × w)`，然后在 §3.4 说「如果壳超 cap 就降级整个模型」。  
这是把两个不同性质的问题塞进了同一个式子：

| 问题       | 性质                 | 正确处置                              |
| -------- | ------------------ | --------------------------------- |
| 历史还能放多少  | **全局分配**，必须有一个总和约束 | 全局几何（`h = w − r − s − d − tools`） |
| 某一段太长怎么办 | **局部失控**，与全局无关     | 段级字符上限 + 截断本段                     |

把它们混在一起，结果是「专家人格写长了 → 整个模型被判定不可用」。调研显示四家没有一家这么做：  
WorkBuddy 对工具结果、项目目录树、专家人格各设一个硬上限，超了就砍该段并上报 `truncated`，模型照常跑。

**拆开之后，`h` 永远算得出来**——壳段被截断后再计量，`h < 2048` 只剩「窗口真的太小」一个原因。

### 0.4 缺陷清单与处置

| 编号      | 缺陷                                                                                                   | 证据                                                                 | v4 处置                                       |
| ------- | ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ | ------------------------------------------- |
| D1      | zones 校验用配置窗口，不感知真实模型                                                                                | `config.py:532`                                                    | 窗口是推导输入，validator 消失                        |
| D2      | `reserve 24576 < max_output 32768`，注释要求「≥」但无 validator                                               | `agent.yaml:27`                                                    | reserve 由公式产出，键删除                           |
| D3      | 软预算分母口径                                                                                              | 已修（`loop/stream.py:351,366`）                                       | —                                           |
| D4      | 同请求内 persona 按模型窗口、其余按配置窗口                                                                           | `context_preparation.py:434` / `:343`                              | 统一 `ResolvedBudget.window`                  |
| D5      | zones 绝对值不随窗口缩放                                                                                      | `agent.yaml:24-29`                                                 | 比例派生                                        |
| D6      | 两处窗口可各自改                                                                                             | 无 validator                                                        | 零旋钮：`w ≡ model.context_window`（INV4/12）            |
| D7      | YAML 解析失败静默退 131072                                                                                  | `_helpers.py:168-172`                                              | 退 `unknown_window_tokens`(32768) + health 红 |
| D8      | 本文件缺失                                                                                                | —                                                                  | 已补                                          |
| D9      | example 与 live 漂移（0.65/0.75、12000/20000）                                                             | 配置对比                                                               | 档位表唯一，example 由表 codegen                    |
| D10     | `_SPEC_REGISTRY` 只增不清；`_sync_registry_from_settings` 是空实现                                            | `model_fallback.py:240,244-259,262-271`；`models_registry.py:73-79` | 幂等全量重建，写回即生效                                |
| D11     | `deps.config` 与 `load_settings()` 两份快照                                                               | `_helpers.py:150-155`；`runner_assembly.py:811-818`                 | 统一 `SettingsView`                           |
| D12     | `hydrate_spec_registry` 排除几何未声明模型，校验覆盖不到真问题                                                          | `model_fallback.py:250-251`                                        | 单列「几何未声明」集合                                 |
| D13     | `_result_budget` 回退 `deps.llm.default_model`                                                         | `_result_budget.py:52-58,75-76`                                    | 收 `effective_model`                         |
| D14     | `max_tokens` 为 0 时三条信号同时失效                                                                           | `client.py:621-636`；`pre_request_pipeline.py:405-408`              | §7 指标集                                      |
| D15     | 裁剪两处两预算 → 缩得下去涨不回来                                                                                   | `context_preparation.py:351`；`turn_preparation.py:352-369`         | INV5 裁剪单点                                   |
| D16     | 撤除序后三级同在 stable 大块，尾部一动整段失效                                                                          | `system_prompt.py:666,673,689`；`cache_block_packing.py:229-231`    | **§4.4：问题消失**（不再有整段降级）                      |
| D17     | **第二个断点是条件性的**：`semi_stable` 块只有 `catalogs`（157 tok）时不足 1024，该断点根本不发；只有 `bootstrap` ≥ 约 870 tok 才会出现 | 实测（§3.3 表）                                                         | §3.3 标注实际断点数                                |
| **D18** | **壳段超限 → 整模型降级**：爆炸半径被高估一个数量级，且与同行相反                                                                 | v3 §3.4；竞品 §6.1                                                    | **§3.4 改为段级截断**，`h` 不再因壳长失效                 |
| **D19** | **缓存断点能力被当成全局常量**：实际是模型能力字段                                                                          | 竞品 §2.10（`cacheControlFormat: "anthropic"`）                        | **§4.5 新增 `cache_control_format` 模型字段**     |
| **D20** | **压缩只有阈值，没有生命周期**：无产物形状、无续接语、无次数上限、期间请求不可识别                                                          | 竞品 §2.3 / §2.5 / §3.3                                              | **§5 整节新增**                                 |
| **D21** | **截断静默发生**：段被砍后没有任何 `truncated` 上报                                                                   | 竞品 §2.2（`truncated` / `exhausted` / `_meta.compacted`）             | **§6.2 截断三态**                               |
| **D22** | **壳 cap 只改 `s` 不改壳**：v3 写 `s = min(shell×1.15, cap)`，cap 绑定后 `s` 小于壳的实际长度，恒等式变成空转，真实占用会溢出窗口          | 本方案自查（§3.4 步骤 3）                                                   | **§3.4：cap 绑定时必须真剔壳段，`s` 取剔除后实测值**          |
| **D23**（v5） | **只在响应后判定压缩**：用户中断（`aborted`）时 usage 不可用、响应后检查被跳过，脏状态一路带到下一次请求                                  | pi `agent-session.ts:1109` 与 `:1216-1221` **两个**调用点，前置闸传 `skipAbortedCheck=false` | **§5.2b：双闸，且前置闸禁止续跑**                    |
| **D24**（v5） | **计量口径未显式单一化**：pi 的同名 `estimateContextTokens` 一带壳一不带壳，阈值回退路径低估、压缩收益被高估一个壳；v4 虽有单一 `s_budget`，但没把「不得引入第二套计数」写成约束 | pi 调研 §11.6（★★）                                                      | **INV9 + §3.1：计量单源；provider 用量只做漂移指标**       |
| **D25**（v5） | **`over_window` 只识别「上游报错」**：实际还有静默溢出（成功响应但 `input > window`）与填满型（`length`+`output=0`+输入填满）                  | pi `overflow.ts:134-163`：25 条正则 + 3 条排除 + 3 种形态                     | **§5.2：溢出三形态分类识别**                          |
| **D26**（v5） | **摘要完整性无门禁**：`stopReason=length` 的半截摘要若落盘，会成为不可信的压缩检查点，之后每轮都基于错误摘要续写                                  | pi `compaction.ts:541-553`："must not become a session checkpoint"；回归测试 `7048` | **§5.5：摘要拒绝规则 + 回退路径**                     |
| **D27**（v5） | **几何不变式靠推导保证但无断言**：pi 默认值 `reserve(16384)+keepRecent(20000)=36384 > 32768`，压完即超窗且静默空转                       | pi 调研 §11.1；v4 §3.1 恒等式                                               | **INV2 补显式断言 + P2 验收 9b**                      |
| **D28**（v5.1） | **`window_override` 可放大窗口越过模型上限**：原优先级 `override → 注册表` 使 `w` 可大于 `model.context_window`，请求必然被 provider 拒绝   | **用户评审**                                                                | **INV4：删除 override，`w ≡ model_w`**                  |
| **D29**（v5.2） | **三个旋钮都不该暴露**：上线后无人调档位，取值全可由模型配置与公式推导；暴露只增加误配面                                                    | **用户评审**                                                                | **INV12 + §2.1 零键 + 自动选档**                       |
| **D30**（v5.3） | **精简配置≠零配置**：compaction 有真正需要人工止血的开关，不能全删                                                                  | **用户评审**                                                                | **INV13 + §2.1b 保留 4 键**                          |
| **D31**（v5.3） | **`subcaps` 5 键无按部署调的价值**：每个仅 1 消费点，与段级 cap 同概念                                                               | **用户评审 + 消费点统计**                                                        | **并入 §3.2 段级 cap 表**                             |
| **D32**（v5.3） | **固定值三源并存**：配置默认值 / `compaction_defaults.py` / 内联魔数（0.90、4、0.6…）                                             | **用户评审 + 代码核对**                                                        | **INV13 + §12 单一常量表**                           |
| **D33**（v5.4） | **上下文域业务代码仍有裸魔数与幽灵配置读取**：`_result_budget.py:99-134` 读已删字段且满屏 `×4/×0.1/×0.3`；p75 分位、persona 4000、bootstrap 10240 等散落 | **用户评审 + 代码核对**                                                        | **INV14 + §12.1 三层归属 + Resolver 单一入口**        |
| **D34**（v5.5） | **P1 等价承诺是错的**：`working_set_ratio=0.0916` 按 `×w=12000` 校准，公式却用 `×h`，实得 7585–8043 | **批判审查 + 实算**                                                            | **撤回等价，改行为重基线 + 基准测试**                    |
| **D35**（v5.5） | **幽灵配置读取未闭环**：6 处读已删字段（subcaps 5 + window_tokens 1），删 schema 即崩                  | **批判审查 + grep**                                                           | **P1-19 原子提交 + 验收 1f**                        |
| **D36**（v5.5） | **"激活模型"时序不成立**：fallback 在 client 发送时发生，预算早已算完                                 | **批判审查 + 代码核对**                                                        | **INV4 改预备期模型 + INV15 fallback 重建**          |
| **D37**（v5.5） | **前置闸无落点**：stream.py 无 pi 式 prompt 循环                                                   | **批判审查 + grep**                                                           | **INV10 降级，P3-03 conditional**                   |
| **D38/D39**（v5.5） | soft_budget 与 emergency_ratio 分母不同不能合并；forbid 基线不一致                              | **批判审查 + 代码核对**                                                        | **独立常量 + P1-01b 补 forbid**                     |

---

## 1. 目标与不变量

**目标**：预算面零配置（自适应）；几何自洽是**算术恒等式**而非 validator；裁剪只发生在一处；任何异常一分钟内可定位。

- **INV1 快照唯一**：`Settings` 与 spec 注册表各只有一个版本，写回/`force_reload` 后所有持有者同值。预算分母 = 该模型在该版本中的 `window`。
- **INV2 几何是恒等式**：`system + dynamic + reserve + tools_wire + history ≡ window`，其中 `history` 是**余量**，不是独立配置；`system` 是**实测值**（壳被剔到预算内之后的长度），不是 `min()` 出来的名义值（D22）。
  **v5 补显式断言**（D27）：`keep_recent + reserve + s + d + tools_wire ≤ w`，配置期用 `budget_floor` 作 `h` 的下界先断言一次，请求期用实测 `s` 再断言一次。推导保证它成立，但**推导不是断言**——pi 的两个独立绝对值正是缺这一条才在小窗口静默空转。
- **INV3 预留与钳制同源**：`reserve` 由公式产出；`client.py` 的钳制读同一份 `ResolvedBudget`，不再回读 `get_model_spec()`；预算面零旋钮后两者天然同源。
- **INV4 预备期模型是窗口唯一来源**：`w ≡ prepared_model.context_window`（`context_preparation` 收到的 `effective_model`，预算计算时已确定），**无 override、无放大路径**。缺登记用 `unknown_window_tokens`(32768) + 计数。运行期不查网络。**不宣称"激活模型"**——client fallback 发生在预算之后（D36），换小窗口走 INV15 溢出回收重建。
- **INV12（v5.2）预算面零旋钮**：`profile`/`window_override`/`reserve_override` 全部删除；档位由 `w` 自动选、预留由公式推导，schema 用 `extra="forbid"` 禁止旧键。
- **INV13（v5.3，定位 v5.6 修订）精简配置 + 常量单源**：compaction 只留 4 个真开关（2 个熔断 kill switch + 摘要模型 + 超时）；`subcaps` 与所有固定值**只在其属主模块定义一次**（v5.6 起；原定收敛到单一 `context_constants.py`，该文件已删——实测 51/77 只有单一消费方，集中堆放不构成单一来源），禁止配置默认值 / 代码签名默认值 / 内联魔数三源并存。
- **INV14（v5.4）上下文域业务代码零硬编码**：预算/压缩/段级 cap/缓存断点的数值字面量只出现在常量表；业务代码只引用常量或读 `ResolvedBudget`；引擎签名禁预算相关默认；lint + CI 拦截。**范围严格限定上下文域**，不波及 memory/document/security 等。
- **INV15（v5.5）fallback 后预算重建**：client 层实际模型与预备期模型不同且窗口更小时，溢出回收先用新模型窗口重建 `ResolvedBudget` 再判压缩（D36）。
- **v5.5 撤回项**：INV4 从"激活模型"改为"预备期模型"（时序不可达）；INV10 `pre_send` 闸降级为 P4 待设计（落点未确认）。
- **INV5 裁剪单点**：只在每请求 `turn_preparation` 裁剪；建壳期不 persist、不丢段；裁剪整段丢尾部，结果仍是全壳的**字节前缀**。
- **INV6 失败不放大**：单模型/单分片问题不得让进程退出；只有无兜底能力缺失才 abort。
- **INV7（v4 新增）段级自限**：任何单个段的超限只影响该段自身，**不得**改变几何成立性、不得触发模型级降级。
- **INV8（v4 新增）截断可见**：任何被截断/省略的段必须带结构化标记向上传递，不允许静默截断。
- **INV9（v5 新增）计量单源**：`s`、`h`、压力比、压缩收益**只允许一个来源**——`count_text`。provider 的 `usage` 可以读，但**只能进漂移指标，不得进决策链**（D24）。同一恒等式里的量禁止出现两个口径。
- **INV10（v5 新增，v5.5 部分降级）**：`post_run` 闸保留；「发送前」前置闸**转 P4 待设计**——当前代码无 pi 式 prompt 循环入口（D37），落点未确认前不作为硬不变量。设计要求（aborted 参与、禁止续跑）保留，但验收 26 conditional。
- **INV11（v5 新增）产物可信门禁**：`length` 截断、含工具调用、缺 `firstKeptEntryId` 的摘要**不得成为检查点**；失败时保留原历史并回退到「纯截断」路径（D26）。

---

## 2. 配置面：精简（预算 0 键 + compaction 4 键）

### 2.1 全部可配项

```yaml
agent:
  context:
    budget: {}                        # 空。窗口/预留/档位自适应，来自预备期模型。
    compaction:                       # 只保留 4 个真开关（D30/INV13）
      model: null                     # 摘要模型选择（成本/延迟）
      timeout_seconds: 900            # 外部延迟约束
      safety:
        enable_soft_budget: true      # kill switch
        enable_autocompact_breaker: true  # kill switch
```

**这是精简配置，不是零配置。** 收敛路径：

- v3→v4：25 键 → 3 键（比例化 + 几何恒等式）。
- v4→v5：加 INV7–INV11（段级自限、截断可见、计量单源、双闸、产物门禁）。
- v5→v5.2：预算 3 键 → 0 键（D28/D29）。`window_override` 能配出必超窗的值；
  `profile`/`reserve_override` 上线后无人会调，取值可由预备期模型的 `w` 与 `max_output` 推导。
- v5.2→v5.3：compaction 20+ 键 → 4 键，subcaps 6 键 → 0 键（D30/D31/D32）。
  删的是"系统能自己算的键"，留的是"必须人工止血的开关"。

> 竞品依据同样支持零旋钮：WorkBuddy 只有 `preMessageCompactPct`，妙手只有服务端算好的 `threshold`，
> 四家 + pi **没有一个**暴露「压到什么程度」或「窗口多大」的预算旋钮。
> 真出现工作集太小，换更大窗口的模型即可自动选到更高档（`working_set_ratio` 0.06→0.15）。

### 2.2 档位表（代码常量，按 `w` 自动选，用户不可见）

| profile            | `output_ratio` | `dynamic_ratio` | `system_cap_ratio` | `working_set_ratio` | `compact_trigger` |
| ------------------ | -------------- | --------------- | ------------------ | ------------------- | ----------------- |
| `conservative`     | 0.25           | 0.06            | 0.20               | 0.06                | 0.60              |
| **`balanced`（默认）** | 0.1875         | 0.09375         | 0.25               | 0.0916              | 0.65              |
| `aggressive`       | 0.125          | 0.125           | 0.30               | 0.15                | 0.75              |

**自动选档规则**（`select_profile(w)`，无配置）：

```
w < 65536        → conservative    # 小窗：早压、多留输出空间
65536 ≤ w < 262144 → balanced      # 含 131072；r/d 相等但 keep_recent 重基线（D34）
w ≥ 262144       → aggressive      # 大窗：晚压、多留历史
```

六档映射：`8192/16384/32768 → conservative`、`65536/131072 → balanced`、`1048576 → aggressive`。

**v5.5 撤回等价承诺（D34）——行为重基线，不是行为等价。** 实算 @ `w=131072`：

| 档位字段 | v5 实得 | 现网旧值 | 结论 |
|---|---|---|---|
| `output_ratio` 0.1875 | `r=24576` | `output_reserve_tokens: 24576` | 相等 ✓ |
| `dynamic_ratio` 0.09375 | `d=12288` | `dynamic_zone_tokens: 12288` | 相等 ✓ |
| `compact_trigger` 0.65 | 0.65 | `predictive_threshold: 0.65` | 相等 ✓ |
| `working_set_ratio` 0.0916 | **`0.0916×h ≈ 7585–8043`** | `keep_recent_tokens: 12000`（绝对值） | **降 33–37% ← 重基线** |
| `system_cap_ratio` 0.25 | `s_budget=32768`（仅配置期下界，不进请求期 h） | `system_zone_tokens: 8192` | 口径不同，不比较 |

**根因**：`0.0916×w=12000`，但公式用 `×h`——口径错配（差 `h/w≈0.67` 因子）。

**决定（V10，用户已确认）**：采纳 A 方案——固定 `working_set_ratio=0.0916`，
`keep_recent=ratio×h` 随 `h` 浮动，接受重基线到 7585–8043。B 方案（反解 0.1395 锁绝对值 12000）
不采纳：ratio 会随 `tools_wire` 浮动，破坏常量单源。验收改为记录差异，不伪造等价。

> 命名区分：此处的"A 方案"指 working_set 口径（V10）；§12.1 的"A 方案"指 schema 默认值（D33），两者无关。

### 2.3 删除的键 → 归于何处

| 删除的键                                              | 归于                                              |
| ------------------------------------------------- | ----------------------------------------------- |
| `profile`（v5.2）                                  | `select_profile(w)` 自动选（§2.2）                       |
| `window_override`（v5.2）                         | `w ≡ model.context_window`（INV4）                   |
| `reserve_override`（v5.2）                        | `r` 公式 + 模型 `max_output_tokens`                    |
| `system_zone_tokens`                              | §3.3 由静态壳实测长度推导（并受段级 cap 约束）                    |
| `dynamic_zone_tokens`                             | `dynamic_ratio × window`                        |
| `output_reserve_tokens`                           | `reserve` 公式                                    |
| `history_floor_min` / `history_floor_divisor`     | `history` 是余量；地板退化为常量 2048                      |
| `keep_recent_tokens` / `summary_output_token_cap` | `working_set_ratio × history`（两者是同一概念，当前值也恰好相等） |
| `ptl_min_keep_tokens`                             | `keep_recent / 2`                               |
| `chunk_ratio` / `chunk_tokens`                    | `keep_recent × 2/3`                             |
| `predictive_threshold`                            | `compact_trigger`（档位内）                          |
| `compaction.tool_results.aggregate_char_budget`   | §3.4 段级 cap；`per_result_char_cap` 并入同一张表        |

**净减 14 个数值键，同时删掉 5 条对账约束。预算面从 25 键 → 0 键。**

---

## 3. 几何：一条公式 + 一张段级 cap 表

### 3.1 推导顺序（唯一实现，代码里只有一份）

**分两段执行，不要合成一个函数**——这一点必须在实现时守住，否则会把 `h` 算成配置期常量：

```
── 配置期（resolve()，只依赖 window + profile + 模型能力）──
w  = prepared_model.context_window                            # INV4：预备期模型唯一来源，无 override
profile = select_profile(w)                                   # INV12：自动选档
assert w == active_model.context_window or spec_miss          # 兜底除外（D28/D29）
# 模型切换时同步重算 r/profile/h 与 client 钳制上界（INV1/INV3）
r  = clamp(min(max_output, profile.output_ratio × w), 1024, w/4)          # INV12：公式推导
s_budget = profile.system_cap_ratio × w                      # 壳的上限，不是分配值
d  = profile.dynamic_ratio × w
budget_floor = w − r − s_budget − d − tools_wire             # h 的下界（壳按上限算）

── 请求期（壳已实测，与 §3.4 同一个裁剪点）──
s  = 实测壳长（段级 cap 后）；若超 s_budget，先按 §4.3 剔壳段再测（D22）
h  = w − r − s − d − tools_wire                               # 余量，不配置
if h < 2048: 窗口本身不可用 → §6 模型判定

── 由 h 派生的运行期参数（同样在请求期）──
keep_recent  = p.working_set_ratio × h
summary_cap  = keep_recent
ptl_min_keep = keep_recent / 2
chunk        = keep_recent × 2 / 3
compact_at   = p.compact_trigger × h
```

> **为什么必须两段**：壳长随部署变化（专家人格、`bootstrap`、工具数），所以 `h` **不是配置的派生值**，  
> 而是"这个部署 + 这个窗口"的派生值。`budget_floor` 是配置期能给出的唯一确定结论——  
> 它一旦 `< 2048`，说明**即使壳完全按上限算也不够**，可以提前把模型判死，不用等建壳。  
> 反过来，`budget_floor ≥ 2048` 也不保证 `h ≥ 2048`（壳可能比 `s_budget` 还大，但那种情况会被剔段处理）。

**v5：计量的唯一来源（INV9 / D24）。** pi 的 `usage.totalTokens` 锚点很准，但它同时有两个同名实现、
一个带壳一个不带壳，混用后「阈值回退低估、压缩收益高估一个壳」。我们不引入第二套计数：

- `s` 与 `h` 只由 `count_text` 决定；`estimate_tokens` 一类的字符估算**只用于段级 cap 的换算**，不进恒等式。
- 每次响应后记录 `drift = (usage.input + usage.cache_read) − count_text(本次请求实际发出的内容)`，
  打 `budget.estimate_drift{model}`。**它只是观测值**：用来发现 tokenizer 偏差或 provider 隐藏开销，
  不参与任何阈值判断、不修正 `h`、不触发压缩。
- 压缩收益的口径统一：`tokens_before` 与 `tokens_after` **都含壳**（或都不含），但必须与 §7 的
  `budget.pressure_ratio` 用同一口径。禁止出现「压前 provider 值、压后本地估算值」这种混算。

四条推论，全部是白送的：

1. **INV2 成为恒等式**：`s + d + r + h + tools ≡ w`。`_validate_zones` 整个删掉，`zones exceed window` 这类错误不再可能出现（D1/D5/D6 一起消失）。
2. **`history ≥ keep_recent × 1.5` 自动成立**：`keep_recent = 0.0916 × h < h`。`context_preparation.py:361` 那条 warning 的**存在前提**没了——不是"调大窗口去消警告"，是警告这一整类不再存在。
3. **D2 消失**：`reserve` 由公式产出、钳制读同一个值，"必须 ≥ max_output"这条注释级约束被 `min(...)` 取代。
4. **窗口变小，所有分区同比缩小**，不存在"某个分区忘了缩"。


### 3.2 段级字符上限表（v4 新增，全是常量）

这是 v4 最重要的新增。每个段有**自己的**字符上限，互不推导，且**不参与几何**——
截断后只是该段变短，`s` 重新计量，`h` 变大，一切照常。

| 段 / 产物 | 上限 | 超限处置 | 依据 |
|---|---|---|---|
| `workspace`（目录树快照） | **20000 字符** | 整块放不下 → 逐行压 → 打 `[... Result too long, omitted]` | 竞品 WorkBuddy `jl=2e4` |
| 同上，条目数 | **500 条** | `remainingEntries` 归零后 `exhausted=true` | `Ml=500` |
| 同上，顶层条目 | **500** | `remainingTopLevel` | `Nl=500` |
| 同上，子树扩展名摘要种类 | **5** | 只列前 5 种 + `, ...` | `Pl=5` |
| 同上，文件扫描上限 / 超时 | **10000 文件 / 3000ms** | 超时返回已收集部分 | `Fl=1e4` / `Il=3e3` |
| 专家人格（persona） | **20000 字符** | `slice(0, N)` + `truncated=true` | 竞品 `Jl=2e4` |
| 单个工具结果（序列化后） | **262144 字节（256 KB）** | 剥成 `{isError, content[{type,mimeType}], structuredContentKeys, _meta:{compacted:true}}` | 竞品 `262144` |
| 单个工具调用入参 | 同上，与结果**合并计入** 262144 | 同上 | `safeJsonByteLength({toolInput, toolResult})` |
| `reference_sources` | 沿用现有 `per_result_char_cap` | 单条截断 | 现有配置 |
| `catalogs` | 现有 | — | — |

**三条设计规则**：

1. **上限是常量，不是配置。** 竞品这四个数字全部硬编码，零配置暴露。我们照做。
2. **截断必须产生结构标记**（INV8）：`truncated: true` / `exhausted: true` / `_meta.compacted: true`。
   不允许"砍了就砍了"。
3. **段级 cap 与 `system_cap_ratio × w` 是两道独立的闸，处置方式不同**：
   段级 cap 防单段失控 → **砍短本段**（`truncated`）；`system_cap_ratio` 防壳总和挤死历史 → **整段剔除**（§3.4）。
   两者都是「设计内行为」，**都不降级模型**——这是 v4 与 v3 最根本的分歧（D18/D22）。

> 为什么不全用 token：竞品用字符是因为**不需要 tokenizer 就能在构建期算**。
> 我们已有 `count_text`，可以继续用 token 计量；但**上限值本身按字符口径给出并单点换算**
> （`chars_per_token = 4`），避免两套口径漂移。换算只发生在 `zone_budget.py` 一处。

### 3.3 静态壳预算：实测，不配置

`s`（= 剔除后的实测壳长）不配置。`system_cap_ratio × w` 是它的上限，超了按 §3.4 剔段。
`shell_tokens_after_cap` 是**段级 cap 生效之后**的实测值（分模型计数，`count_text`）：

| 变体 | 总壳 | stable 块 | semi_stable 块 | 实际断点数 |
|---|---|---|---|---|
| 最小面（无 bash / 无文稿 / 无专家） | 4559 | 4402 | 157 | **1** |
| 满配（bash + 文稿） | 5065 | 4908 | 157 | **1** |
| 满配 + 项目约定 900 tok | 5965 | 4908 | 1057 | 2 |
| 满配 + 项目约定 2700 tok | 7765 | 4908 | 2857 | 2 |
| 满配 + 专家人格 2710 tok | 7775 | 7618 | 157 | **1** |
| 满配 + 专家人格 5410 tok | 10475 | 10318 | 157 | **1** |
| 满配 + 专家 5410 + 约定 2700 | 13175 | 10318 | 2857 | 2 |

两条实测结论：
1. **`bootstrap`（项目约定）是第二个断点的唯一来源**（D17）。没有项目约定的部署只有 1 个断点；
   `bootstrap` 需 ≥ 约 870 tok 才让 `semi_stable` 块过 1024。
2. **专家人格不增断点、只把 stable 块变长**（2710 → 7618，5410 → 10318）。人格越长，stable 前缀越大，
   一旦重算越贵——但 **20000 字符的段级 cap 给了它一个硬顶**，最坏约 5000 token，不会无限增长。

`system_zone_tokens: 8192` 之所以能一直不管，是因为满配壳只有 5065；一旦装 5K 人格，8192 立刻不够。
实测让 system 预算自动跟随，不需要人去改这个数。
- 1.15 是增长余量：新增一段平均 200–400 token，够 2–3 段。
- `system_cap_ratio` 是**上限**，防止超大专家人格把历史挤死（`conservative` 更紧，`aggressive` 更松）。

### 3.4 壳段超限：截断本段，几何不失效（D18 的处置）

**v3 的处置是错的，v4 改掉。** v3 说「壳超 cap → 降级整个模型」，实际后果是：
专家人格写长了 4K，32K 窗口的模型就被判定不可用。

v4：

```
1. 按 §3.2 逐段应用字符上限 → 每段产出 (text, truncated_flag)
2. shell_tokens_after_cap = count_text(拼接后的壳)
3. s_budget = system_cap_ratio × w
   若 shell_tokens_after_cap × 1.15 > s_budget：
       按 §4.3 撤除序整段剔除壳段，直到实测 ≤ s_budget（与历史裁剪同一个裁剪点）
4. s = count_text(剔除后的壳)        ← 实测值，不是 min 出来的值（D22）
5. h = w − r − s − d − tools         ← 此时才恒成立
6. 若 h < 2048：唯一原因是「窗口本身太小」（壳已剔到最小仍放不下），走 §6 的模型判定
```

**这一步是 v3 埋的坑（D22）**：v3 直接 `s = min(壳长×1.15, cap)`，cap 绑定时 `s` 比壳实际长度小，
`h` 被算大，真实请求仍然溢出窗口——**恒等式成立但没意义**。v4 要求 cap 绑定时必须真长出"壳变短"这个事实。

也就是说：**壳长不再是 `h` 不成立的原因**。壳被真剔到 cap 以内，`h` 就有下界。
剩下唯一的 `h < 2048` 场景是「壳已剔到最小 + 窗口还是太小」——那本来就不该做主力模型（§6 门槛）。

**这同时让 D16 不再是"接受的代价"**：既然不存在"整模型降级"，就不存在"降级毁缓存"。
要区分两种变短，它们的位置和性质不同：

| | 发生在 | 结果是否确定 | 影响范围 |
|---|---|---|---|
| **段级字符 cap**（§3.2） | 建壳期 | 是（同输入同输出） | 只影响该段文本长度，stable 前缀**不变** |
| **壳段剔除**（本节步骤 3） | 请求期裁剪点 | 是（只依赖预算，不依赖运行期抖动） | 整个段退出，前缀在剔除点处截断——与历史裁剪同一类操作 |

第二种会改变前缀，但它只在**壳真的超 cap** 时发生，而 cap 由 `profile` 决定、不随请求变化。
换言之：**同一份配置下，壳的形态在整个进程生命周期内是稳定的**，缓存失效只在改配置时发生一次。

> 保留一条 SLO 说明：段级 cap 触发时会打 `zone.capped{zone}`，运维能看到"人格被砍到 20000 字符"这件事。
> 但它不是故障，是设计内的行为。

### 3.5 窗口可用性门槛（推导的副产物）

推导把「8K 窗口跑不出东西」从运行期空响应变成启动期可见的事实：

| 窗口 | reserve | system | dynamic | tools | **history** | 工作集 | 判定 |
|---|---|---|---|---|---|---|---|
| 8192 | 1536 | 4559（壳最小值，剔不下去） | 768 | 575 | **754** | 69 | ✗ `h < 2048`，主循环不可用 |
| 16384 | 3072 | 4559（同上） | 1536 | 575 | **6642** | 608 | △ 受限（仅单轮） |
| 32768 | 6144 | 5824 | 3072 | 575 | **17153** | 1571 | ✓ 可用 |
| 65536 | 12288 | 5824 | 6144 | 575 | **40705** | 3728 | ✓ |
| 131072 | 24576 | 5824 | 12288 | 575 | **87809** | 8043 | ✓ 现网默认 |
| 1048576 | 32768 | 5824 | 98304 | 575 | **911105** | 83457 | ✓ |

按 `balanced` 档、`max_output = 32768`、满配壳 5065（×1.15 = 5824）实算。两处要点：

- **小窗口下 `system` 不是 cap 值，是"壳剔到最小"的 4559**（§3.3 最小面）。cap 是 2048/4096，
  但壳已经无可再剔 —— 这正是 D22 要暴露的事实：cap 不产生"壳变短"，只有剔段才产生。
- 1M 窗口的 reserve 是 32768 而非 24576：`min(max_output = 32768, 0.1875 × 1M)` 取小者，上限由 `max_output` 决定。

**门槛用工作集划，不用窗口划。** 工作集 = 压缩后保留的最近消息；低于约 1000 token 就撑不住一轮真实问答：

- `< 16384`：`h < 2048` 直接不成立 → **不可作为主模型**（可作子任务/摘要）
- `16384 ≤ w < 32768`：工作集 ~610 → 受限，只够单轮
- `≥ 32768`：工作集 ≥ 1571 → 可用

所以 §6 采用两条线：`min_main_window = 32768`、`min_any_window = 16384`。8K 窗口有两种说法都成立：
`h = 754 < 2048` 是几何层面的不可用（启动期可判），「工作集 69 token，压缩一触发历史就空」
是行为层面的表现（"不报错但模型记不住上一轮"）。**前者是判据，后者是症状。**

---

## 4. 裁剪单点与缓存

### 4.1 现状（v6 已实施后的形态）

- 建壳期 `build_frozen_prefix(..., budget=system_zone_budget)`（`context_preparation.py:351`）仍可传预算，
  但超预算段**只整段丢弃，不 persist**：壳段是 `PromptInputs` 的纯函数，下个请求逐字节重建，
  落盘既不换来可恢复性，又会在段中间改写字节、让前缀缓存整体作废。
- 请求期 `turn_preparation.py:352-369` 又按当前预算重裁同一批 frozen 块。

两个阶段、两个预算 → **缩得下去、涨不回来**（D15）。

### 4.2 改造

1. 建壳期只做「14 项事实 → 段文本」的纯函数：不读预算、不 persist、不丢段。
   `build_frozen_prefix` 去掉 `budget` 参数。**段级 cap（§3.2）保留在建壳期**——它是常量，不是预算。
2. 裁剪只在 `turn_preparation` 发生一次，输入该请求的 `ResolvedBudget`。**同一个裁剪点管两个约束**：
   壳段超 `s_budget`（§3.4）→ 剔壳段；历史超 `h` → 剔历史段。
3. **整段丢尾部**，绝不截断/替换段内文本 → 裁剪结果仍是全壳的字节前缀。

> 关键区分（v4 明确）：**段级 cap 是常量，发生在建壳期，结果是确定的；预算裁剪是变量，发生在请求期。**
> 前者改的是"这一段多长"，后者改的是"哪些段参与"。壳段剔除属于后者——它由 `system_cap_ratio × w` 触发，
> 而那个值只随 `profile` 和窗口变，不随请求变。

### 4.3 撤除序（v6：由段序直接决定）

`bootstrap → catalogs → reference_sources → workspace → tools`，即段序的**倒序**：
可剔段一律排在段列表尾部（`role / expert / principles / rich_output / delegation / data_safety /
expert_discovery` 这些不可剔段全部在前），裁剪时从尾往前连续整段丢、遇到第一个不可剔段即停。

> **v6 撤掉了 `evict_rank` 元数据。** 名次与物理位置不一致时（tools/workspace 被夹在不可剔段之间），
> 代码只能靠"中间挖洞"兑现它——而挖洞让壳不再是最新全壳的前缀，前缀缓存从洞起全部作废（验收 13/14）。
> 现在"哪一段能撤"由位置决定，"多早撤"由位置决定，两者不可能再打架；段序约束由
> `test_frozen_prompt_contract.test_full_deployment_section_order_is_the_cache_prefix` 与
> `test_budget_orchestrator.test_truncatable_sections_form_contiguous_tail` 钉住。
>
> 撤除序的两端仍是：bootstrap 最先撤（semi_stable，只毁第二个断点）；tools 最后撤（唯一工具入口）。

> **待定（open-questions N7）**：`tools` 是否允许被剔。剔掉之后模型仍在主循环但失去工具能力
> ——"能说话不能干活"，是比降级更糟的静默故障。当前代码里它仍 `truncatable=True` 但排在可剔块最前
> （最后才轮到）；若最终判为不可剔，只需把它移进不可剔段、并接受"壳地板抬到 ~2.9K token"。
> 另一条更保守的路：剔到 `tools` 仍超 `s_budget` 就直接判 `h < 2048`，让模型在启动期被标记。

### 4.4 D16：问题消失，不再是"接受的代价"

v3 选 B（接受「降级即全失效」），理由是"触发面很小"。**v4 把这个选择题取消了**：
因为 §3.4 不再有整模型降级，壳超限只是「剔掉整段」或「砍短某段」，两者都是确定性的，
**不存在"这一次和上一次前缀不同"**——同配置下壳形态恒定。

保留的只有一种真实风险：`profile` 从 `balanced` 调到 `conservative` 会让 `system_cap_ratio` 变小，
可能触发出以前没触发过的壳段剔除与段级 cap。这是**配置变更**导致的，不是运行期抖动——写进变更说明即可。

> D17 仍然成立：没有项目约定的部署只有 1 个断点，`cache_control` 的实际个数是 1–2 个而非固定 2 个。
> 任何以「断点数 == 2」为前提的断言都必须改成区间。

### 4.5 缓存能力是模型字段，不是全局常量（D19）

调研发现 WorkBuddy 的模型目录里每个模型都声明：

```json
"compat": { "cacheControlFormat": "anthropic", "sendSessionAffinityHeaders": true }
"cost":   { "input": 5, "output": 25, "cacheRead": 0.125, "cacheWrite": 6.25 }
```

以及 `maxInputTokens` / `maxOutputTokens` / `supportsReasoning` 等能力位（1426 条模型条目，`cacheRead`/`cacheWrite`
各出现 1436 次）。**缓存不是"我们有这个功能"，是"这个模型支持这种缓存控制格式"。**

v4 相应改动：

| 项 | 现状 | v4 |
|---|---|---|
| `MIN_CACHE_TOKENS = 1024` | 全局常量 | 保留（是协议下限，不是模型能力） |
| `cache_control` 放不放置 | 全局按 `cacheable + stability` | 前置判据：`model.cache_control_format` 存在才放 |
| 断点数上限 | 无显式上限 | 按格式：`anthropic` ≤ 4，`none` = 0 |
| `models.yaml` 字段 | `context_window` / `max_output_tokens` | **新增 `cache_control_format`**（可空） |

```yaml
models:
  - name: claude-sonnet-5
    context_window: 200000
    max_output_tokens: 64000
    cache_control_format: anthropic     # 新增；缺省 = 不发 cache_control
```

**为什么这条重要**：现在的 `cache_block_packing.py` 对所有模型一视同仁地放 `cache_control`。
接一个不支持该字段的 provider 时，要么被拒、要么静默忽略但从没被观测到——这正是 D14 那类"三条信号同时失效"的温床。

---

## 5. 压缩：从阈值到完整生命周期（D20，v4 新增；v5 扩展双闸与门禁）

v3 只有一行 `compact_at = compact_trigger × h`，没有说压缩**是什么**。调研显示四家都有完整的生命周期，
且踩过的坑高度一致。本节补齐。

### 5.1 状态机

```
idle ──触发──> compacting ──> completed
                    ├──────> failed
                    ├──────> cancelled     (用户中断)
                    └──────> limit-reached (次数到顶)
```

对齐竞品：WorkBuddy 的 `Ln = new Set(['compacting','completed','cancelled','limit-reached'])`，
妙手是 `compact_start / compact_end / compact_failed` 三事件。

**`limit-reached` 是我们完全缺失的概念**：压缩必须有次数上限。没有它，一个反复压缩仍超限的会话会
无限循环烧钱（每次压缩本身就是一次 LLM 调用）。常量：`max_compactions_per_session = 8`。

### 5.2 触发条件（四种 `reason` × 两个 `gate`）

触发必须同时记录**为什么**（`reason`）与**在哪个检查点**（`gate`）。指标 `compaction.triggered{reason,gate}` 带上两维。

| reason | 条件 | 来源 |
|---|---|---|
| `predictive` | `used > compact_at = compact_trigger × h` | 请求前，主路径 |
| `working_set` | 工作集将小于 `ptl_min_keep` | 逐出后仍不够 |
| `manual` | 用户显式 `/compact` | 竞品 `compactType: 'user-command'` |
| `over_window` | 上游识别出上下文溢出（三形态，见下） | 兜底，见 §5.5 |

**v5 补充：`over_window` 不能只认错误文案。** pi 的 25 条正则只覆盖「报错型」，另外两种必须单独识别：

| 形态 | 判据 | 我方处置 |
|---|---|---|
| 报错型 | 响应 `error` 且文案命中 context-length 模式；**排除限流**（Bedrock 的 `"Too many tokens, please wait…"` 会误命中） | 强制 `over_window` 压缩，**只重试一次**（`max_overflow_retry = 1`） |
| 静默型 | 响应成功，但 `usage.input + usage.cache_read > window` | 压缩但**不重试**（成功响应无法续跑） |
| 填满型 | `stop_reason=length` 且 `usage.output == 0` 且 `input + cache_read ≥ 0.99 × window` | 按可恢复 length 处理，压缩后续跑一次 |

重试护栏是**一次性的布尔标志**（pi 的 `_overflowRecoveryAttempted`）：第二次仍失败就报「会话过长，请新开会话」，
不允许循环。换模型后，旧模型产生的溢出错误**不得**触发新模型的压缩（`same_model` 判定）。

### 5.2b 双闸：发送前也要查（D23 / INV10）

`predictive` 与 `over_window` 都在**两个**检查点执行：

| gate | 时机 | aborted 消息 | 压缩后续跑 |
|---|---|---|---|
| `post_run` | 一轮响应结束（v4 已有） | 跳过（usage 不完整） | 可以 |
| **`pre_send`** | 新一轮请求提交之前（v5 新增） | **不跳过** | **禁止** |

`pre_send` 是唯一能兜住「用户按 Esc 中断」的闸：中断时 `usage` 不可用、`post_run` 按规则跳过，
脏状态会一直留到下一次请求。实现有两条**必须成对**的约束：

1. 前置闸对 `aborted` 消息**不跳过判定**（对应 pi 的 `skipAbortedCheck = false`）；
2. 前置闸压缩完成后**不触发续跑**——马上就要发新 prompt，续跑会重复一轮。

另加一条时效性护栏：时间戳早于最近一次压缩检查点的 assistant 消息，其 usage 与错误一律不采信，
否则会出现「刚压完又立刻压一次」。

> 注意：压缩本身会改变检查点状态，因此两个闸之间需要一个「本轮已压缩」标志，
> 避免 `post_run` 刚压完、`pre_send` 又压一次。该标志与上面的 `max_overflow_retry` 是两个不同的计数。

### 5.3 压缩产物的形状

竞品的产物是可识别的固定外壳，不是一段裸文本：

```
<conversation_history_summary>
<summary>
...（结构化摘要）
</summary>
</conversation_history_summary>
```

v4 采用同一形状。**三条理由**（全部来自竞品实际踩坑）：

1. **可识别**：WorkBuddy 用正则 `/^\s*<conversation_history_summary\b/i` 在历史里认出它，
   从而知道"这是一次压缩的产物，不是用户说的话"。
2. **可幂等**：重复压缩时，旧的 summary 块能被找到并替换，而不是层层嵌套。
3. **可续接**：压缩后必须有一句明确的续接语，否则模型看到一堆摘要不知道要干什么。

**续接语与是否续跑绑定（v5 改动）**。v4 无条件追加指令式续接语；pi 用陈述式，不假设必须继续。
用户刚中断或切换话题时，指令式会把模型拉回旧任务。因此：

| 场景 | 前缀 |
|---|---|
| 自动压缩且会续跑（`will_retry=true`） | `Please continue with the conversation based on the summarized context above.` |
| 手动 `/compact` 或压缩后不续跑 | `The conversation history before this point was compacted into the following summary:`（陈述式） |

**文件清单跨压缩继承（v5 新增，pi §6.6 / WorkBuddy 同款）**：压缩后模型最容易丢的是「我改过哪些文件」。
摘要末尾追加逐代继承的 XML，且**只从自己生成的检查点继承**，不采信扩展写入的自由文本：

```xml
<read-files>src/a.ts</read-files>
<modified-files>src/b.ts</modified-files>
```

每代 = 上一代清单 ∪ 本段消息里的 `read`/`write`/`edit` 工具调用；`modified` 从 `read` 中剔除。
重复压缩时这两段要能被定位并合并，而不是层层嵌套。

### 5.4 压缩期请求必须可识别（妙手踩过的坑）

妙手 SDK 的注释原文：

> the CLI gives compaction frames no distinguishing marker: a compact-phase `model_chunk` is
> byte-identical in shape to a normal one. The surrounding `compact_start`/`compact_end` pair is
> the only reliable signal.

后果：摘要生成那次 LLM 调用的流式帧，与正常对话帧**逐字节同形**，下游会把摘要当助手回复塞进气泡。

v4 要求：**压缩请求在发起时就带 `purpose="compaction"`**，不要靠"包住区间"这种外部信号。
落点：`LLMRequest.metadata["purpose"]`，`stream.py` 按它路由，`compaction.triggered` 指标带同一标签。

同时注意耗时：妙手标注 **20–40 秒**。这意味着压缩不能阻塞在请求热路径上而不给用户反馈——
UI 侧要有 `compacting` 态（我们目前没有）。

### 5.5 压缩失败与超窗的梯度

| 情形 | 处置 |
|---|---|
| 摘要调用失败（网络/超时） | 保留原历史，`compact_failed{reason}`，本轮继续（不重试超过 2 次） |
| **摘要 `stop_reason=length`**（v5） | **拒绝落盘**：半截文本不是检查点；保留原历史，回退到「只做历史截断、不生成摘要」，`compaction.summary_rejected{reason="length"}` |
| **摘要含工具调用 / 缺 `firstKeptEntryId`**（v5） | 同样拒绝落盘，`compaction.summary_rejected{reason="tool_call"/"missing_anchor"}`（INV11） |
| 摘要后仍超窗 | `limit-reached`，放弃压缩，向用户报「会话过长，请新开会话」 |
| 上游返回 context-length 错误 | 按 §5.2 三形态分类；强制一次 `over_window` 压缩，成功后按形态决定是否续跑 |
| 摘要把关键信息丢了（用户抱怨） | 不做自动补救；提供 `/compact` 手动重压 |

**摘要请求的自身预算**（避免摘要自己把窗口撑爆）：

- 摘要 `max_tokens` 取 `min(0.8 × reserve_tokens, model.max_output_tokens)`；
- split-turn 的轮前缀摘要取 `min(0.5 × reserve_tokens, model.max_output_tokens)`；
- 序列化进摘要的工具结果每条截到 **2000 字符**并带 `[... N more characters truncated]`，
  与 §3.2 的 262144 字节 cap 是两道不同的闸（后者管入模，前者管摘要输入）。

摘要请求带 `cache_retention="none"` 与新 session id：**一次性请求不写缓存**（写缓存比读贵一个量级）。

### 5.6 旧工具调用的折叠

竞品历史里出现过 `<previous_tool_call>` 占位符（`/^\s*<previous_tool_call\b/i`），说明旧工具调用
会被替换成占位符而不是整条删除。这比我们现在的 `microcompact` 更温和：

- 整条删除 → 模型看到"工具调用凭空消失"，容易重复调用
- 占位符 → 模型知道"这里调过工具，结果已被省略"，不会重调

v4 要求 `microcompact.py` 从"删除"改为"替换为占位符"，并在占位符里保留 `tool_name` 与
首次结果的**极短摘要**（不超过 200 字符）。这条与 §3.2 的 262144 字节 cap 是互补的：
cap 管**单条**，折叠管**陈旧**。

---


## 6. 校验与降级：失败梯度

| 情形 | 处置 | 信号 |
|---|---|---|
| 无兜底能力缺失（token_counting 等） | abort | 启动失败（沿用 `deployment_checks.py:33`） |
| `h < 2048`（窗口本身太小） | 该模型标记「不适合主循环」，移出可选主模型；进程继续 | `budget.geometry_invalid{model}` + health 红 |
| 模型缺 `context_window` / `max_output_tokens` | 进「几何未声明」集合，用 32768 服务 | `spec_incomplete{model}` + health 黄 |
| 窗口 < 16384 | 标记「仅子任务/摘要」，**不可**设为主模型 | `model.small_window{model}` + health 黄 |
| 16384 ≤ 窗口 < 32768 | 标记「受限主模型」：允许但 health 黄，工作集仅 ~610 | `model.limited_context{model}` |
| **段级 cap 触发** | **截断该段 + `truncated` 上报，模型照常跑（不降级）** | `zone.capped{zone,original,after}` |
| 分片/锚点解析失败 | 保留上一份有效配置 + health 红 + **error 级日志**（现为 warning/静默） | 不退出 |
| `window_tokens` 与 `window_override` 并存且不等 | abort（配置冲突无安全默认） | 启动失败 |
| **预算面写了 `profile` / `window_override` / `reserve_override`（D29）** | **abort：零旋钮，schema `extra="forbid"`** | 启动失败 + `budget.forbidden_key{model,key}` |
| 运行期 spec miss | `unknown_window_tokens` + `spec_miss{model}` | 不查网络 |

启动期校验的集合 = **全部登记模型（含几何未声明者）**，结果以「剔除 / 降级 / 通过」三态呈现，
不以「进程生死」呈现。

> v3 这里曾有「壳超预算 → 降级整个模型」一行，v4 删除（D18）。壳长不再是降级理由。

### 6.2 截断三态（D21）

任何段被限制，必须以下面三者之一向上传递，**不允许返回一个"看起来正常但内容缺失"的字符串**：

| 标记 | 含义 | 落点 |
|---|---|---|
| `truncated: true` | 该段被硬截断（`slice(0, N)`） | 段对象的字段，传给渲染层/日志 |
| `exhausted: true` | 该段有预算但用尽了（逐行压到放不下） | 同上 |
| `_meta.compacted: true` | 该段被剥成骨架（工具结果超 262144） | 写进 tool result 的 `_meta` |

`zone.capped` 指标带三元组 `{zone, original_chars, after_chars}`，让"人格被砍了一半"这件事可查。

---

## 7. 可观测性最小集

`max_tokens` 夹到 0 时现有三条信号同时失效（D14：压力判定用钳制后值、`input_budget` 分母是配置窗口、日志不带 model）。

| # | 指标 | 落点 |
|---|---|---|
| 1 | `request.clamped_zero{model}` | `/api/health`（非 0 即 P1 告警） |
| 2 | `budget.resolved_window{model}` + `budget.history_budget{model}` | `/api/health` |
| 3 | `budget.pressure_ratio{model}` = `history / window` | metrics |
| 4 | `compaction.triggered{reason,gate}`（`predictive/working_set/manual/over_window` × `post_run/pre_send`）（v5 加 `gate`） | metrics |
| 5 | `compaction.terminal{state}`（`completed/failed/cancelled/limit-reached`） | metrics |
| 5b | `compaction.summary_rejected{reason}`（`length/tool_call/missing_anchor`）（v5 新增，D26） | metrics |
| 6 | `zone.capped{zone,original_chars,after_chars}` | metrics（v4 新增） |
| 6b | `zone.evicted{zone,rank}`（壳段因 `s_budget` 被整段剔除） | metrics（v4 新增，对应 §3.4 步骤 3） |
| 6c | `budget.estimate_drift{model}`（provider `usage` 与 `count_text` 之差，**只观测不修正**）（v5 新增，D24） | metrics |
| 7 | `spec_miss{model}` / `spec_incomplete{model}` | metrics + health 黄 |
| 8 | `context_window_pressure` 补 `model` 标签，**改按真实窗口比较** | 现有 warning 链 |

> 6 与 6b 的区别是运维最需要分清的一件事：**`capped` = 某段被砍短了（信息损失但结构完整）；
> `evicted` = 某段整块不在了（信息消失）**。前者正常，后者连续出现说明 `profile` 或窗口选错了。

> 6c 是 v5 新增的**诚实未知**通道（对齐 pi 的 `getContextUsage()`）：压缩后若还没有新响应，
> token 用量返回 `null` 而不是一个基于旧锚点的假百分比。`estimate_drift` 同理——它衡量偏差，不冒充真值。

`client.py:621-631` 的 clamp 日志在 `safe_max <= 0` 时提到 `warning` 并补 `model` / `session_id`。

---

## 8. 影响面

| 层 | 文件 | 改动 |
|---|---|---|
| schema | `schema/config/config.py` | **`ContextBudgetConfig` 预算面清零**；compaction 精简到 4 键；删 `subcaps`；`extra="forbid"` 禁止旧键；新增 `ProfileTable` + `select_profile(w)`；**删 `_validate_zones`**（D29/D30/D31 / INV12/13） |
| 窗口 | `engine/execution/request/model_fallback.py` | **窗口解析改为预备期模型唯一来源**：`w ≡ prepared_model.context_window`，删除所有 override 分支；client fallback 换模型走溢出回收重建预算（D28/D29/D36 / INV4,15） |
| 常量 | `engine/context/context_constants.py`（新建） / 删除 `schema/config/compaction_defaults.py` | **单一常量表**：段级 cap（含 subcaps）、档位、压缩治理、阈值、缓存、展示；消灭三源并存（D32 / INV13） |
| 零硬编码 | `_result_budget.py:99-134`、`history_compaction.py:734,787`、`system_prompt.py:34,310,311,394`、`bootstrap.py:13`、`budget_orchestrator.py:23`、`_autocompact_breaker.py:113`、`assembly_state.py:11-12`、`_static_context_types.py:222`、`microcompact.py:46` | **改吃 `ResolvedBudget` + 导入常量**，删所有上下文域裸魔数（D33 / INV14） |
| CI | lint 规则 | 上下文域禁裸数字字面量（≥3 且非 0/1），白名单仅常量表；防回潮（INV14） |
| schema | `schema/models.py`（或等价） | **新增 `cache_control_format`**（D19） |
| 快照 | `infra/settings/_helpers.py` | `SettingsView`；`force_reload` 与注册表重建同事务；分片失败提 error |
| 快照 | `engine/execution/request/model_fallback.py` | `hydrate_spec_registry` 幂等全量；删 `_sync_registry_from_settings`；运行期去 litellm 回退 |
| 快照 | `infra/config/models_registry.py` | 写回触发注册表重建 |
| 装配 | `assembly/workspace/runner_assembly.py` | `deps.config` 改 property；三态校验 |
| 分区 | `engine/compression/context_zones.py` | 改吃 `ResolvedBudget`；`zone_of` 只读派生值；**新增段级 cap 应用点**（§3.2） |
| 装配 | `engine/execution/query/context_preparation.py` | 快照持有 `resolved_budget`；**建壳去 budget 参数与 persist**（保留段级 cap）；**只记壳实测长度，不判预算**；`s`/`h`/派生参数在请求期裁剪点补全（§3.1 第二段）；persona 用同一 window |
| 编排 | `turn_preparation.py`、`pre_request_pipeline.py`、`loop/stream.py` | 读快照预算；`_input_budget` 分母改 `resolved.window`；裁剪收敛；**`purpose=compaction` 路由**（§5.4）；**提交前新增 `pre_send` 闸**（§5.2b，含 aborted 不跳过 + 禁止续跑 + 本轮已压缩标志） |
| 压缩 | `engine/compression/*` | **新增状态机 + `limit-reached` + summary 外壳 + 续接语**（§5）；**摘要完整性门禁**（§5.5）；**文件清单逐代继承**（§5.3）；**溢出三形态识别 + 一次性重试标志**（§5.2） |
| 计量 | `zone_budget.py` 及请求上下文 | **只有 `count_text` 一处计量**；provider `usage` 只读进 `budget.estimate_drift`，不进决策链（INV9） |
| 消费者 | `attachments.py`、`_result_budget.py`、`microcompact.py` | 参数改 `ResolvedBudget`；`_resolve_model_for_budget` 收 `effective_model`；**删 `batch_cleanup_threshold` 三个死参数**（`microcompact.py:436-452`）；**删除改占位符**（§5.6） |
| 请求层 | `client.py` | 钳制读 `prepared.budget.window`（INV3）；日志补 model |
| 缓存 | `cache_block_packing.py` | **先判 `model.cache_control_format`，再按 `cacheable+stability` 合并**（D19） |
| 缓存 | `_static_context_types.py` | **不加 digest**；`MAX_ENTRIES` 32 → 64 + 淘汰计数 |
| 配置 | `agent.yaml` / `agent.example.yaml` / `models.example.yaml` | 25 键 → **0 键**（budget 段清空）；`models` 加 `cache_control_format`；example 由档位表 codegen |
| 测试 | `test_zone_wiring`、`test_microcompact_batch`、`test_static_shell_purity`、`test_expert_prompt_context`、`test_budget_orchestrator`、`test_config_yaml_parity` | 改夹具 + 新增派生/快照一致/裁剪可逆/段级 cap/压缩状态机用例 |

---

## 9. 分期与验收

### P1 快照唯一 + 键收敛（行为重基线，非等价）

引入 `SettingsView`、`ResolvedBudget`、`ProfileTable`；删 11 个数值键；修 D10/D11/D12/D13；校验三态。
过渡：P1 保留 `system_zone_tokens`（读作 `system_override`），P2 转实测推导后删。

**验收**
1. 131072 模型：`r/d/档位` 相等；**`keep_recent` 从 12000 重基线到 ≈7585–8043**（D34），基准测试记录差异，不再断言逐字段相等。
2. `agent.yaml` 预算面只剩 3 键；`grep` 无残留旧键读取。
3. 写回 `models.yaml` 后同进程 `get_model_spec()` 立即返回新值（D10）。
4. `force_reload()` 后 `deps.config` 与 `load_settings()` 同值（D11）。
5. 未声明几何的模型进「几何未声明」集合，health 黄，用 32768，不退 131072（INV4）。
6. `h < 2048` 的模型被标记「不适合主循环」，进程不退出，health 红（INV6）。
7. 改模型的 `context_window` 后，预算与钳制上界同步改变（INV3/INV4；无 override 路径）。
7b. **预算面零旋钮（D29/INV12）**：yml 写 `profile`/`window_override`/`reserve_override` 任一 → 启动失败；六档 `w→profile` 映射正确；`budget.profile_selected` 可查。
7c. **compaction 精简到 4 键（D30/INV13）**：只接受 `model`/`timeout_seconds`/两个 `enable_*`；写 `subcaps`/`keep_recent_tokens` 等 → 启动失败。
7d. **常量单源（D32/INV13）**：`compaction_defaults.py` 删除；`emergency_ratio`/`ratio=0.6`/`max_constraints=4`/`MAX_ENTRIES=64` 从 `context_constants` 导入，无裸魔数。
7e. **上下文域零硬编码（D33/INV14）**：`_result_budget.py` 不读已删配置字段、改吃 `ResolvedBudget`；§12.1 全部落点无字面量；CI lint 能拦新增裸魔数；**memory/document/security 域不受影响**。
2b. **预备期模型口径（INV4/D36）**：预备期模型从 128K 换到 32K，`w` 变 32768、档位重选、clamp 同步；client fallback 换小窗口走溢出回收重建预算（INV15）。
8. 窗口 < 16384 的模型被判 `small_window`，不可设为主模型；`16384 ≤ w < 32768` 判 `limited_context`，health 黄但可设为主模型。

### P2 比例化 + 裁剪单点 + 段级 cap

`system_zone_tokens` 转实测推导并删除；裁剪收敛到 `turn_preparation`；**§3.2 段级 cap 表落地**（D18/D21）。

**验收**
9. 8192 / 16384 / 32768 / 65536 / 131072 / 1048576 六档下 INV2 恒等式成立（直接断言 `s+d+r+h+tools == w`）。
9b. **（v5 新增，D27）不变式断言**：六档均断言 `keep_recent + reserve + s + d + tools ≤ w`；
    配置期用 `budget_floor` 先断言一次。补一条反向用例：把档位改成 `reserve=16384, keep_recent=20000`
    且窗口 32768 时**必须启动失败并 health 红**（复现 pi §11.1 的「压完即超窗」）。
10. **`s` 是实测值不是 min 值（D22）**：给 32K 模型装 20K 字符专家人格（壳 ≈ 11.5K tok > cap 8192），
    断言壳段被真剔到 ≤ 8192、`s == count_text(剔除后壳)`、`s+d+r+h+tools == w`，且 `zone.evicted` 有记录。
11. **断点数是区间不是常数**（D17）：无 `bootstrap` 时期望 1 个 `cache_control`；`bootstrap ≥ 约 870 tok` 时期望 2 个。
12. **裁剪可逆**：同会话内换成更大窗口的模型（自动选到更高档），先前被丢弃的段回到块内（D15）。
13. **裁剪是字节前缀**：`trimmed` 是 `full` 的前缀。
14. 预算调大后 provider 前缀缓存对保留部分仍命中（mock adapter 断言 `cache_control` 位置只增不减）。
15. **budget 段完全空（不写任何键）能起且几何自洽——这是本次改动的核心承诺。**

### P3 段级 cap + 缓存能力字段

段级字符上限全部生效；`cache_control_format` 进模型目录（D19）；`zone.capped` 指标上线。

**验收**
16. **段级 cap 不改变几何成立性**（INV7）：给专家人格塞 100K 字符，`h` 仍 > 0，模型不被降级，`zone.capped{zone=persona}` 触发，`truncated=true`。
17. **工具结果超 262144 字节**被剥成骨架，`_meta.compacted=true`，`structuredContentKeys` 保留，`h` 不变。
18. **`workspace` 段**：10000 文件以上目录仍能在 3000ms 内产出一个 ≤ 20000 字符的 `project_layout`，且带 `exhausted` 标志。
19. **`cache_control_format=null` 的模型不发 `cache_control`**；`anthropic` 的断点数 ≤ 4。
20. **截断可见**（INV8）：任何 `truncated`/`exhausted`/`compacted` 段都能在日志与渲染层查到。

### P4 压缩生命周期

§5 整节：状态机、`limit-reached`、summary 外壳、续接语、`purpose=compaction`、占位符折叠；
v5 追加：双闸、溢出三形态、摘要完整性门禁、文件清单继承。

**验收**
21. 压缩产物形如 `<conversation_history_summary><summary>…</summary></conversation_history_summary>`，压缩后紧跟续接语。
22. 压缩期发给模型的请求带 `purpose=compaction`，其流式帧不进助手消息（仿妙手用例）。
23. 同一会话压缩 8 次后进入 `limit-reached`，不再尝试，向用户提示新开会话。
24. `compact_failed` 后原历史不变，本轮继续，重试次数 ≤ 2。
25. 陈旧工具调用被替换为 `<previous_tool_call>` 占位符并保留 `tool_name` + ≤ 200 字符摘要，**不整条删除**。
26. **（v5，D23；v5.5 conditional）前置闸**：构造 `aborted` assistant 消息使 usage 不可用，直接提交新 prompt——
    断言在**发送前**发生压缩、无额外续跑，`compaction.triggered{predictive,pre_send}` 有记录。
    **仅当 P3-03 确认落点后生效**（D37：stream.py 无 pi 式 prompt 循环）。
27. **（v5，D23；v5.5 conditional）双闸不重复**：同上，落点确认后断言只产生一次 `compaction_start`。
28. **（v5，D26）摘要完整性门禁**：让摘要响应以 `length` 结束，断言**没有** `CompactionEntry` 落盘、
    原历史不变、`compaction.summary_rejected{reason=length}` 有记录，且走纯截断回退。
29. **（v5，D25）溢出三形态**：分别注入报错型、静默型（`stop` 但 `input>window`）、填满型
    （`length`+`output=0`+`input≥0.99w`），断言三种都被识别；限流错误文案（`"Too many tokens, please wait"`）
    **不得**判为溢出；溢出后续跑恰好一次，第二次失败即停止。
30. **（v5，§5.3）文件清单继承**：连续两次压缩，第二次的 `<modified-files>` 含第一次的文件；
    `read` 过的文件若后来被修改，应从 `<read-files>` 移到 `<modified-files>`。
31. **（v5，§5.3）续接语绑定**：`will_retry=true` 用指令式；手动 `/compact` 用陈述式，两者不混用。
32. **（v5，INV9）计量单源**：注入一个故意返回偏大 `usage.input` 的 mock provider，
    断言 `h`、压力比、压缩判定**完全不变**，只有 `budget.estimate_drift{model}` 变化。

---

## 10. 风险与回滚

| 风险 | 说明 | 缓解 |
|---|---|---|
| 现场调参能力下降 | 删掉 14 个数值键后，「压缩太频繁想调 keep_recent」只能换更大窗口的模型 | 零旋钮是设计意图；§3.1 的推导保证「调 keep_recent」这个动作本身不再必要 |
| 段级 cap 砍掉有用内容 | 人格 20000 字符、工具结果 256KB 是硬顶，可能砍掉用户真正需要的东西 | `truncated` 上报 + `zone.capped` 指标可查；cap 是常量，确需放宽时改一行代码，**不加配置键** |
| 压缩摘要丢信息 | 摘要本身有损 | 手动 `/compact` 可重压；`limit-reached` 兜住无限循环 |
| 压缩阻塞 20–40s | 摘要是一次完整 LLM 调用 | UI 需 `compacting` 态；不放在请求热路径的同步段 |
| 档位粒度不够 | 三档可能盖不住某个上游的怪窗口 | 档位表是代码常量，加一档 1 行；**不加配置键** |
| 断点数被当成常数 | 无项目约定时只有 1 个断点（D17） | 所有断言改为区间；`/api/health` 暴露实际断点数 |
| 比例取整差 1 token | 浮点 × 窗口 | 解析统一取整并断言与旧值相等（验收 1） |
| 剔除/降级模型对用户可见 | 模型从列表消失或被标记 | UI 明示原因 + `geometry_invalid` 计数 |
| `cache_control_format` 缺省 | 老配置没有这个字段，可能全部变成"不发缓存" | 迁移期按 provider 白名单推断，并 `cache_format_inferred{model}` 上报；一个版本后转显式 |
| **（v5）不用 provider 用量当真值会"不够准"** | `count_text` 相对 tokenizer 有系统偏差；pi 的锚点法更准 | 用 `budget.estimate_drift{model}` 持续观测偏差；**偏差大时调 `chars_per_token`，不引入第二套计数**（INV9）。精度换单源是刻意取舍 |
| **（v5）前置闸增加一次判定开销** | 每次发送前都要重新估算上下文 | 复用请求上下文里已算好的 `s/h`，只做一次比较；不重复 `count_text` |

**回滚：三个必要条件**

1. **旧键双读一版**：14 个旧键仍能读（warning + 映射进自动档位），否则回滚后配置无键、旧码读默认 → 预算缩 2/3 且不报错。
2. **`w ≡ active_model.context_window` 在回滚版本仍成立**（INV4）：回滚不得恢复任何 override 放大路径；钳制与预算继续同源（INV3）。
2b. **常量表可单独回滚**：`context_constants.py` 与 schema 精简分两次提交——先合入常量表并全量替换魔数（验收 1d），再删配置键（验收 1c）。
3. **P1/P2/P3/P4 分离提交 + 基准测试断言**（v5.5 撤回"逐字段相等"，D34）。摘要门禁独立可回滚。`pre_send` 闸降级 conditional（D37），不作阻塞项。
4. **幽灵配置原子回滚（D35）**：删 schema 字段与改 6 个消费点同进同退；回滚单元 = P1-19 整体。

---

## 11. 与配置重组的关系（结论不变，顺序微调）

原计划把 24 个顶层键分进 5 个域。**v4 之后这个方案仍应缩小**：

- 预算面 25 → **0 键**，`agent.context.budget` 变成空块 → **不需要"域"来组织它**。
- 「按变更频率分域」的判据本身不自洽（`output_reserve` 必须与 `models.max_output` 对账；`compaction.model` 是模型名却在运行域）。
- 「域」这个词已被插件域占用（`schema/config/domains.py:9`、`routers/config.py:93-207`）。

**建议顺序**（`forbid` 最后，且不与本方案同批）：

1. 本方案 P1/P2 落地（`forbid` 需要一个"校验失败不炸进程"的容器）。
2. **P3 的 `cache_control_format` 必须先于任何顶层键改名**——它是新字段，改名时一起做比之后再补便宜。
3. 补登 `CONFIG_KEY_OWNERS` 缺失的 `database` / `scheduler` / `domains` / `shutdown_grace_seconds`；`test_config_yaml_parity.py:70` 口径改为「分片 ⊆ 归属表」。
4. 正式化 `ModelEntry` 的 `builtin` / `display_name` / `enabled`（`models.yaml:60,74,88` 都写 `builtin`，而 `ModelEntry` 无此字段且 `extra="ignore"` → 直接 `forbid` 冷启动 `raise`）。
5. **再**谈 `ignore` → `forbid`，单独一批。
6. 顶层键改名必须同步改 `models_registry.py:81-105` 的 `data["models"]` 硬编码，否则 `_default_model_of` 恒返回 `""`，"builtin 不可删 / 默认模型不可停用"两道保护静默失效。

---

## 12. 常量表（单一来源 `context_constants.py`，不属于配置面）——**v5.6 已推翻**

> ⚠️ **作废说明（v5.6）**：`context_constants.py` 已删除。实测 77 个常量里 51 个只有单一
> 消费方、4 个零消费方，`SEGMENT_CAPS` 每个键只被 1 个文件读取——集中文件没有带来单一来源，
> 只把散落魔数换成集中堆放。现行规则是**常量归属主模块**（唯一消费方定义一次），
> 现状见 `context-config-reference.md` §2.4。下文保留为历史记录。

**v5.3（D32/INV13）：所有固定值只在此文件定义一次。** 已删除的竞争定义：
`schema/config/compaction_defaults.py`（整文件）、`history_compaction.py:734 emergency_ratio=0.90`、
`_result_budget.py:128 ratio=0.6`、`system_prompt.py:760 max_constraints=4`。
压缩/预算模块禁止裸数字字面量（≥3 且非 0/1），防魔数回潮。

**§12.1 三层归属（v5.4/D33）**：① 配置=随部署变化且人工可干预（4 键 + 模型 3 字段）；
② 常量=策略固定不可推导（本节，一处命名）；③ 推导=由前两层算出（`ResolvedBudget`，只读）。
业务代码只走 Resolver 单一入口，不自己算、不读已删配置字段。
**边界**：常量不可能为零（`chars_per_token=4` 是设计本身），要求的是"业务代码零字面量"。
**范围**：仅上下文域；`_result_budget.py:99-134` 的 `×4/×0.1/×0.3` 等改吃 `ResolvedBudget`，
`history_compaction.py:787` 的 p75 分位、`system_prompt.py:34/394` 的 4000/100、
`bootstrap.py:13` 的 10240、`budget_orchestrator.py:23` 的 99 全部并入本节。
schema 4 键保留 `Field(default=...)`（D33 默认值方案，非 V10 的 working_set 方案）——一处定义的合法默认，不属散落。

| 常量 | 值 | 依据 |
|---|---|---|
| `shell_margin` | 1.15 | 壳增长余量，够 2–3 段 |
| `history_floor` | 2048 | 低于此值多轮对话无意义 |
| `reserve_floor` / `reserve_cap_divisor` | 1024 / `w/4` | 钳制下界与上界 |
| `min_cache_tokens` | 1024 | 协议下限（`cache_block_packing.py` 现有值） |
| `max_cache_breakpoints` | 4 | 按 `cache_control_format` 分：`anthropic`=4，`none`=0 |
| `unknown_window_tokens` | 32768 | 保守值；原默认 131072 方向错误 |
| `min_main_window` | 32768 | 低于此值不可设为主模型（工作集 ≥ 1571 才够一轮真实问答） |
| `min_any_window` | 16384 | 低于此值连受限主循环也不允许 |
| `chars_per_token` | 4 | 字符口径换算，单点定义（`zone_budget.py`） |
| `max_shell_entries` | 64 | 原 32，5 并发子代理会挤出父壳 |
| **`workspace_cap_chars`** | **20000** | 段级 cap（竞品 `jl=2e4`） |
| **`workspace_cap_entries`** | **500** | `Ml=500` |
| **`workspace_cap_top_level`** | **500** | `Nl=500` |
| **`workspace_ext_summary_max`** | **5** | `Pl=5` |
| **`workspace_scan_max_files` / `_timeout_ms`** | **10000 / 3000** | `Fl=1e4` / `Il=3e3` |
| **`persona_cap_chars`** | **20000** | 竞品 `Jl=2e4` |
| **`tool_result_cap_bytes`** | **262144** | 竞品 `262144`（工具入参+结果合并计入） |
| **`tool_stub_max_chars`** | **200** | §5.6 折叠占位符摘要上限 |
| **`max_compactions_per_session`** | **8** | §5.1 `limit-reached` 的边界 |
| **`compaction_timeout_s`** | **90** | 竞品实测摘要 20–40s，留 2 倍余量 |
| **`max_overflow_retry`**（v5） | **1** | §5.2：溢出后「压缩+续跑」只放行一次 |
| **`overflow_fill_ratio`**（v5） | **0.99** | §5.2 填满型溢出判据 |
| **`summary_max_tokens_ratio`**（v5） | **0.8 / 0.5** | §5.5 摘要 / 轮前缀摘要的 `max_tokens` 系数 |
| **`summary_tool_result_cap_chars`**（v5） | **2000** | §5.5 摘要序列化时单条工具结果上限 |

原"安全阀"（`keep_recent`、`ptl_min_keep`、`history_floor_*`）的**语义**保留，但改由档位 + 推导表达，
不再各自暴露成键。

---

## 13. 证据索引


### 本仓库

```
schema/config/config.py:511,515,521,532                     zones 默认值与 _validate_zones
infra/settings/_helpers.py:78-84,150-155,171-185,186-197    分片合并序 / 缓存 / 失败回退
engine/execution/request/model_fallback.py:240,244-259,262-271   注册表只增不清 + 空实现
infra/config/models_registry.py:73-79,81-105                写回不重建 + data["models"] 硬编码
engine/execution/query/context_preparation.py:344,351,361,380-386  壳构建期预算/快照/告警
engine/execution/query/turn_preparation.py:352-369          请求期重裁
engine/services/llm/client.py:597,621-636                   钳制读 spec / 日志 / 压力判定
engine/execution/query/pre_request_pipeline.py:405-408      input_budget 分母
engine/compression/_result_budget.py:52-58,75-76            默认模型 + 无参 history_budget
engine/context/microcompact.py:436-452                      三个死参数
engine/compression/cache_block_packing.py:71-78,229-231     断点条件 / stable 合并
engine/execution/request/system_prompt.py:666,673,689,708,711     撤除序 ranks
engine/execution/query/_static_context_types.py:87          MAX_ENTRIES=32
```

### 竞品（详见 `context-window-competitor-survey.md`）

```
WorkBuddy 5357.cjs          var jl=2e4,Ml=500,Nl=500,Pl=5,Fl=1e4,Il=3e3 / createOutputBudget
WorkBuddy 5357.cjs          var Jl=2e4 / truncated: c.length > Jl      → 段级 cap（§3.2）
WorkBuddy 5357.cjs          safeJsonByteLength(...) <= 262144 / compactToolResult  → 工具结果剥壳
WorkBuddy 5357.cjs          "cacheControlFormat":"anthropic" / cacheRead/cacheWrite  → D19
WorkBuddy codebuddy-lite    Ln = new Set(['compacting','completed','cancelled','limit-reached']) → §5.1
WorkBuddy codebuddy-lite    /^\s*<conversation_history_summary\b/i 等正则  → §5.3
WorkBuddy codebuddy-lite    compactType:'user-command' / /compact         → §5.2
WorkBuddy codebuddy-lite    /^\s*<previous_tool_call\b/i                  → §5.6
WorkBuddy codebuddy-lite    isSoftPromptConfigOption / contextWindowPendingApply → 软选项 + 挂起生效
WorkBuddy codebuddy-lite    usage_update {used,size} + usageByCategory     → §7 指标
妙手 uiSdkConversationService  compact_start {trigger,inputTokens,contextWindowTokens,threshold}
妙手 catpaw-sdk-adapter      "byte-identical in shape to a normal one"     → §5.4
妙手 catpaw-sdk-adapter      "~20-40s generating a summary"                → §5.4 / 常量表
智合AI src/clienthdr.js:97-99  「易变字段进 system prompt 会失效首轮 KV 前缀」 → §3.3 / §4.5
```

### pi-mono 源码（v5 新增，详见 `context-window-pi-survey.md`；行号有效、可复跑）

```
ai/src/utils/estimate.ts:114-143             锚点 + 尾部估算；传 Context 时计入 systemPrompt+tools  → D24/INV9
ai/src/utils/overflow.ts:37-78,134-173        25 条正则 + 3 排除 + 3 形态 + 可恢复 length        → §5.2 / D25
ai/src/api/simple-options.ts:12-19,54-77      CONTEXT_SAFETY_TOKENS=4096 / MIN_ANSWER_TOKENS=1024 → §3.1 注
ai/src/api/anthropic-messages.ts:1295-1318    滚动缓存断点（最后 user 块）                      → §4.5
ai/src/types.ts:615                           cacheControlFormat 模型能力字段                   → D19
coding-agent/src/core/agent-session.ts:1109   响应后闸                                        → §5.2b
coding-agent/src/core/agent-session.ts:1216-1221  前置闸，skipAbortedCheck=false，禁止续跑       → D23
coding-agent/src/core/agent-session.ts:2050-2154  溢出 vs 阈值三分类 + sameModel/stale 护栏       → §5.2
coding-agent/src/core/compaction/compaction.ts:235-238  阈值 = window − reserveTokens（减法）     → §5.2 对照
coding-agent/src/core/compaction/compaction.ts:403-461  切点：永不切 toolResult                   → §5.5
coding-agent/src/core/compaction/compaction.ts:541-553  length 摘要必须拒绝落盘                  → D26
coding-agent/src/core/compaction/utils.ts:83-100       工具结果摘要截 2000 字符                  → §5.5
coding-agent/src/core/compaction/compaction.ts:42-70    文件清单逐代继承                       → §5.3
coding-agent/src/core/cache-stats.ts:6,9,107-119   TTL 5min / 噪声地板 1024 / 压缩是合法基线重置  → §7
coding-agent/src/core/tools/truncate.ts:11-13       2000 行 / 50KB / 500 字符                  → §3.2 对照
coding-agent/src/core/settings-manager.ts:15-16     reserve 16384 + keepRecent 20000 = 36384      → D27
```

### 调研方法

四家 Electron 应用：逻辑在 `Contents/Resources/app.asar`。用 `/tmp/asar_scan.py`（按 asar 头 offset
不解包扫描）与 `/tmp/asar_extract.py`（`get <app> <path>`）取证。**行号对压缩 bundle 无意义，
一律给「检索标识符 + 上下文原文」，可原样复跑**（命令见 `context-window-competitor-survey.md` §7）。

pi-mono 是未压缩 TypeScript 源码目录 `/Users/json/Downloads/pi-main 2`，**行号有效、可直接 grep 与跑测试**，
取证命令见 `context-window-pi-survey.md` §13。

