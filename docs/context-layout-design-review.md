# 方案对抗性评审：窗口预算（方案 B）+ 配置重组

> **历史文档**：本文是 v4 阶段的对抗性评审，其中"逐字段相等""`window_override` 必须覆盖钳制"
> 等结论在 v5.5 已被推翻（D34/D29：等价承诺撤回、override 键删除）。
> **现行方案以 `context-window-sdd.md` v5.5 为准**，本文仅留作评审过程记录。

> 评审对象
> - `docs/context-layout-design.md`（窗口预算方案 B，INV1–INV5）
> - 配置重组方案（未落文档：24 顶层键 → 5 域 / 删 6 死键 / 60–70 键下沉常量 / `ignore`→`forbid` / 保留 7 分片）
>
> 评审方式：四个独立视角并行做**对抗性**审查（并发与多模型、配置 schema 演进、LLM 缓存与热路径、SRE 与可观测性），每人只读代码、必须给 `文件:行号`。
> 标注：**✔** = 本文作者逐行复核过；**△** = 专家给出、抽检一致但未逐条复核。

---

## 0. 结论摘要

四份评审收敛到一个判断：**方案 B 的六条主张里，有两条的前提不成立，一条会在实施后立刻制造新的单点故障，而真正的漏洞（两处）方案完全没写。**

| 主张 | 结论 |
|---|---|
| INV1 分母唯一 | **方向对，但「单源」只在纸面上成立**——现网有第 5 个窗口来源和一个不会重建的进程级注册表（F1），且配置本身就有两份快照（F2） |
| INV2 几何自洽 | 成立，但**只覆盖主路径**；子代理与结果预算旁路在外（M1/M3） |
| INV3 预留与钳制同源 | **实施后仍不成立**：`window_override` 改不到钳制读取点（F3 附） |
| INV4 不猜窗口 | 方向对，`litellm` 回退是网络依赖的第 6 来源（M2） |
| **INV5 预算几何进 cache key** | **前提不成立，代价被算反。建议删除** |
| 启动期逐模型校验 + fail-fast | **会让一个模型的笔误打穿全租户，且校验的集合已被过滤过（自欺）**（F5） |

配置重组侧：**`forbid` 与「下沉常量」两项都有硬阻塞**，`forbid` 会在冷启动直接崩（F3）；「5 域 + 7 分片」与现有归属表/断言互相矛盾（F4）。

真正的两个大洞是方案没写的：

- **F6 单向棘轮**：预算缩得下去、涨不回来。裁剪发生在建壳期和请求期两处、用两个预算，被 persist 成磁盘引用的段在预算调大后回不到块内。这不是缓存问题，是**裁剪时机**问题。
- **F7 降级本身毁缓存**：撤除序后三级（tools=4 / workspace=3 / reference_sources=2）合并进同一个 stable 块，尾部一动整段前缀作废。方案把降级当"免费的正确性"。

---

## 1. 致命缺口

### F1 第 5 个窗口事实源：`_SPEC_REGISTRY` 只增不清，写回后从不重建 ✔

**证据**
- `engine/execution/request/model_fallback.py:240` — 进程级 `_SPEC_REGISTRY: dict[str, ModelSpec]`。
- `:244-259` `hydrate_spec_registry()` **只在启动期**由 `runner_assembly.build_kernel_runtime()` 调用；`:250-251` 任一字段为 `None` 整条 `continue`（模型被静默排除）。
- `:262-271` `_sync_registry_from_settings()` —— docstring 声称"Called lazily on first spec lookup"，**函数体只有 `if _provider_specs is None: return`，是空实现**。
- `infra/config/models_registry.py:73-79` `_write_models_file()` 只做 `load_settings(force_reload=True)`，**从不调用 `hydrate_spec_registry`**。

**后果**
运行时改 `context_window` / 新增模型 → `deps.config` 与 `get_model_spec()` 给出两套几何；注册表"只增不清"，删掉的模型仍在册。集群里只有处理写请求的那个 worker 重建，其余全旧 —— **INV1 在跨实例层面根本不成立**，而这是本方案唯一的立身之本。

**修法**
`hydrate_spec_registry` 改幂等全量替换（先 `clear()`），写回后立即调用；`_sync_registry_from_settings` 要么实现要么删掉（当前是骗人的空壳，比没有更坏）。

### F2 `deps.config` 与 `load_settings()` 是两份快照，方案只统一了其中一份 ✔

**证据**
- `infra/settings/_helpers.py:150-155` 全局 `_cached_settings`；`force_reload` 只换它。
- `runner_assembly.py:811-818` 装配时把当时的 config 绑进 `deps`，**之后不再更新**。
- 读取面分裂：`deps.config.` 约 37 处 vs `load_settings()` 16 处，其中四处属请求热路径 —— `compression/file_reinjection.py:38`、`query/_turn_helpers.py:188`、`request/system_prompt.py:758`、`skills/doc_inline.py:28`。△

**后果**
任意一次运行时写回（模型管理 / experts trust）之后，37 处看旧值、16 处看新值 → **同一次请求内预算算两遍、口径不同**。方案 §9 的 lint 规则只禁 `deps.config.context.budget`，恰好把这四处跳过 —— 我把守卫写在了没有伤口的那一侧。

**修法**
`ResolvedBudget` 必须从**一次**快照解析并随请求传递；上述四处改为从 deps/请求上下文取；lint 规则同时禁 `load_settings()` 的裸调用。

### F3 `extra="forbid"` 会直接打死冷启动，且现网已有一批「schema 装不下」的字段 ✔

**证据**
- `schema/llm/provider_types.py:15-45` `ModelEntry` 只有 modalities / context_window / max_output_tokens / enable_thinking，`:45` `extra="ignore"`。
- `configs/models.yaml:60, 74, 88` 每条模型都写 `builtin: true`（顶层无此字段）。
- `infra/config/models_registry.py:143-144` 写回时还注入 `enabled` / `builtin`；同文件 `:64-70` docstring 明说"刻意不走 pydantic……经它们往返会静默丢掉这些仅供 UI 使用的元数据"。
- `_helpers.py:186-197` —— `Settings.model_validate` 失败时：`_cached_settings is not None` → **保留旧配置并 warning**；否则 `raise`。

**后果（两种故障形态，后者更坏）**
1. 冷启动：`Extra inputs are not permitted` → `raise` → 进程起不来（`app/_lifespan.py:322` 无捕获 → healthcheck 连续失败 → 重启循环）。
2. 热写回：静默沿用旧配置 → UI 显示"保存成功但不生效"。

**修法顺序**
先把 `builtin` / `display_name` / `enabled` 正式化进 `ModelEntry`（或 `extra="allow"` + 显式白名单校验），**再**谈 forbid；且 forbid 必须与 F5 的失败梯度绑定，不能裸上。

### F4 顶层键改名会静默打断模型管理写回链路；「5 域 + 7 分片」自相矛盾 ✔

**证据**
- `infra/config/models_registry.py:81-93` `_providers_container()` 硬编码 `data.get("models")`；`:105` `_default_model_of()` 同样；`:356` `data["models"]["default_model"] = ...`。
- `infra/settings/_helpers.py:43-63` `CONFIG_KEY_OWNERS` 实测 **20 个键**（不是 24），且**缺 `database` / `scheduler` / `domains` / `shutdown_grace_seconds`**。
- `tests/infra/config/test_config_yaml_parity.py:70` 断言 yaml 顶层键集合 == `CONFIG_KEY_OWNERS`；`:76` 断言每个归属文件真含该键。△

**后果**
1. 改成"模型域"键名后 `_providers_container` 会另建一个 `models:` 与 `model:` 并存，`_default_model_of()` 恒返回 `""` → `:374` "builtin 不可删" 与 `:392` "默认模型不可停用" 两道保护**静默失效**。
2. 压成 5 域后 7 个分片里至少 2 个不再承载顶层键 → `:70` 立刻红，"保留 7 分片"只剩形式。

**修法**
`CONFIG_KEY_OWNERS` 按新顶层键整表重建（并补登 `database`/`scheduler`/`domains`），同步改 `_providers_container` / `_default_model_of` / `:356` 三处硬编码，parity 测试改成断言"分片 ⊆ 归属表"而非"文件必须含顶层键"。

### F5 启动期逐模型 fail-fast：一个模型的笔误打成全租户不可用，而且校验的集合已被过滤 ✔

**证据**
- `_helpers.py:187-199` + `app/_lifespan.py:322`（无捕获）+ `deploy/app/compose.yaml:110-115`（healthcheck 重启）。
- `model_fallback.py:250-251` —— `hydrate_spec_registry` 已经把"缺 `context_window` 或 `max_output_tokens`"的模型全部 `continue` 掉。

**后果**
"对每个注册模型 `resolve()`"**校验的是已被过滤过的集合**：真正会出事的模型（几何字段没填）根本不在集合里，校验通过；而任何一条几何不成立就 abort → 全租户不可用。两头都错。

**修法：失败梯度（替代二元 fail-fast）**
| 情形 | 处置 |
|---|---|
| 无任何兜底的项（如 token_counting 不可用） | abort（现网已是此哲学，`deployment_checks.py:33`） |
| 单模型几何不成立 | **剔除该模型** + health 降级红 + counter，不 abort |
| 分片/锚点解析失败 | 保留上一份有效配置 + health 红（`_helpers.py:189-198` 已实现，补 error 级日志） |
| 运行期 spec miss | 用保守窗口 + `spec_miss{model}` 计数 |

### F6 单向棘轮：预算缩得下去、涨不回来 △（本人复核结论一致，最强一击）

**证据**
- 建壳期：`query/context_preparation.py:351` 把超预算段 persist 成磁盘引用并固化进 `StaticTurnShellSnapshot`（`budget_orchestrator.py:774-800` 恒传 `overflow_tokens=0` 走 persist）。✔（`context_preparation.py:344` 的 `history_budget` 计算已复核）
- 请求期：`turn_preparation.py:352-369` 又按**当前**预算对同一批 frozen 块重裁一次。

**后果**
裁剪发生在两个阶段、用两个预算。预算调大时，已被 persist 的段回不到块内，只剩磁盘引用 —— **降配可逆、升级不可逆**。这解释了为什么"保守一点总没错"的直觉在这是错的。

**修法**
裁剪收敛到**唯一一处**（请求期），建壳期只做"14 项事实的纯函数"。这一步顺带让 INV5 失去存在理由：key 里不需要几何。

### F7 降级路径本身摧毁前缀缓存 △

**证据**
- 撤除序（`request/system_prompt.py`）：`tools=4`（:666）、`workspace=3`（:673）、`reference_sources=2`（:689）、`catalogs=1`（:708）、`bootstrap=0`（:711）。✔
- `compression/cache_block_packing.py:229-231` `_can_merge_segments` 只按 `cacheable` + `stability` 合并 → **全部 stable 段合并成一个块**；`:71-78` 断点按 `segment.cacheable and segment.estimated_tokens >= MIN_CACHE_TOKENS` 打。✔

**后果**
rank 0/1 属 semi_stable，只毁第二个断点；rank 2/3/4 全落在同一个合并后的 stable 大块里，**尾部一动，整段 stable 前缀作废**。方案把降级当"保守正确"，没算这笔账。

---

## 2. 中等风险

| # | 问题 | 证据 | 影响 |
|---|---|---|---|
| M1 | `_resolve_model_for_budget` 回退 `deps.llm.default_model`；`compute_history_budget()` 不传模型 | `engine/compression/_result_budget.py:52-58`、`:75-76` ✔ | 同进程 8K 会话与 1M 会话共用**默认模型**的结果预算。这是 D 系列漏掉的一处 |
| M2 | 未注册模型回退 `litellm.get_model_info`（网络/版本相关） | `model_fallback.py:390-397` △ | 两实例 reserve 不同，破 INV3；且是第 6 个窗口来源。每请求路径需 memo |
| M3 | 子代理不走静态壳，`ResolvedBudget` 到不了 | `subagent/core/_lifecycle_mixin.py:189-210` △ | INV2 只覆盖主路径 |
| M4 | 进程级预算写进请求上下文 | `query/context_helpers.py:170` △ | 又一处旁路，与 F2 同源 |
| M5 | 模块配置在锚点**之后**合并 | `_helpers.py:171-185` ✔ | "把键搬回 server.yaml"会被旧模块文件反向覆盖 → 僵尸配置，以为改了其实没改 |
| M6 | 模块解析失败静默跳过 | `_helpers.py:78-84` △ | 5 个胖域把单文件 typo 的爆炸半径从 1/20 升到 1/5，且无 error 级日志 |
| M7 | "按变更频率分域"不自洽 | `agent.example.yaml:30-31`（`output_reserve_tokens` 必须 ≥ `models` 的 `max_output_tokens`）；`compaction.model` 是模型名却在运行域 | 分类法的判据本身不成立，5 域会反复返工 |
| M8 | `max_tokens=0` 不可观测 | `client.py:621-631` clamp 日志是 `logger.info` 且不带 model/session；`:633-636` 压力判定用**钳制后**的值（注释自证）→ 夹到 0 后 `over_window` 恒假；`pre_request_pipeline.py:405-408` 的 `_input_budget` 分母是配置的 `window_tokens` → 8K 模型永不触发 | 三条信号同时失效，值班无法在 1 分钟内区分"窗口配错"与"模型抽风" |
| M9 | `MAX_ENTRIES=32` | `query/_static_context_types.py:87` ✔ | INV5 把 digest 入键扩大键空间，5 并发子代理就能把父壳挤出 LRU → **付了失效代价却没拿到命中率** |
| M10 | `batch_cleanup_threshold` 的 `window` / `model_max_output` / `tools_wire` 是死参数 | `engine/context/microcompact.py:436-452` ✔ | 我方案 §6"删显式值让模型感知分支可达"在此路**不成立**（只在 `_result_budget` 那条成立） |
| M11 | 「域」这个词已被占用 | `schema/config/domains.py:9`（插件域）、`routers/config.py:93-207` | 再引入一套"域"必撞 |
| M12 | 键下沉后 `/config/domains` 表单仍暴露 | `routers/config.py:150` | 运维以为还能热改，实际改了不生效 |

---

## 3. 被证伪的主张（含我自己先前的判断）

这一节的目的是防止把错误结论写进实施计划。

1. **INV5「预算几何必须进 cache key」——前提不成立。**
   `agent.yaml` 不热生效（`_helpers.py:150-155` 全局缓存；全仓仅 `models_registry.py:78` 一处 `force_reload`）；断点位置在 `cache_block_packing.py:71-78` 打包时现算、不落盘。旧壳不会造成"文本/断点不一致"。
   **修正专家的一处措辞**：断点的**资格判定**读的是 `segment.estimated_tokens`，这是建壳期的冻结值，不是"按段文本现算"；但结论方向不变 —— 冻结值与其冻结文本同源，复用不会自相矛盾。真正会陈旧的只有 `history_budget` 这一个标量，而它每轮已被当前预算重裁。
   → **INV5 应降级为"可选"，理由是它只值 1 个 int，而代价是"改一次预算让所有会话的静态壳重建"。**

2. **「`compute_history_budget` 完全模型无关」——错。**
   `query/context_preparation.py:344` 已传 `model_max_output=resolve_model_max_output(effective_model)` ✔。真正错位的是 `_result_budget.py:75` 那处与 `_input_budget` 的分母，不是这个函数。

3. **「`forbid` 与 45 处 alias 冲突」——不成立。**
   settings 树 0 处 `validation_alias` / `AliasChoices`（全仓 0 处），我先前那个 45 是别的语义的计数，属我自己的统计口径错误。

4. **「模型热切换靠 INV5 防陈旧」——误判。**
   现状已由 shell key 里的 `effective_model`（`query/_static_context_types.py:202-217`）+ 每轮读 `static_result.history_budget` 保证；方案把它归功于 INV5 是抢功。真正会残留旧值的是 `compression_runtime` 的 counter/probe 不重置（`pre_request_pipeline.py:320-328`）△。

5. **`extra="ignore"` 计数** — settings 包内实测 23 处（我先前数 19）。

6. **可安全下沉的键比我预计的少得多**（见 §5）。

---

## 4. 专家一致要求补写的三件事

### 4.1 失败梯度（见 F5 表）—— 替换"二元 fail-fast"

### 4.2 最小指标集（6 个，按优先级）

| # | 指标 | 落点 |
|---|---|---|
| 1 | `request.clamped_zero{model}` | `/api/health` 必须暴露 |
| 2 | `budget.resolved_window{model}` + `budget.history_budget{model}` | `/api/health` 必须暴露 |
| 3 | `budget.history_budget / budget.resolved_window` 比值 | 比值 > 0.9 即"必然频繁压缩" |
| 4 | `compaction.triggered{reason}` | 区分 window / tools_wire / keep_recent |
| 5 | `model.spec_miss{model}` | 注册表 miss 即告警（当前静默回退 litellm） |
| 6 | `context_window_pressure` 补 `model` 标签 + **改按真实窗口比较** | 现按配置窗口比较，8K 模型永不报 |

前两项必须进 `/api/health`，否则"1 分钟定位"做不到。

### 4.3 无损回滚的三个必要条件

1. 新键**双读一版**（旧键仍在，读到只 warning）。
2. `window_override` **必须同时覆盖钳制读取点**：`client.py:597` 的 `_context_window` 来自 `get_model_spec()`，override 改不到。否则 override 只改预算不改钳制，把"预算按 131072 / 钳制按 8K"固化成更坏的状态 —— **INV3 在实施后会破**。
3. P1/P2 分离 + 逐字段相等断言（131072 模型上新旧实现结果必须逐字段相同）。

现网事故推演：P2 后 zones 变 ratio，旧码读缺省 `4096`（`config.py:515`）→ 预算缩 2/3 且**不报错**；若同批上了 `forbid`，则直接起不来。

---

## 5. 配置重组：动作清单的修正

### 绝不可下沉（出事必须现场调）
`history_floor_min` / `history_floor_divisor`、`output_reserve_tokens`(+override)、`keep_recent_tokens`（`context_preparation.py:361` 有专门告警）、`ptl_min_keep_tokens`（`_ptl_retry.py:79`）、`microcompact_keep_recent`（`microcompact.py:68`，`agent.example.yaml:104` 明确"留空用内置分档"）、`system_zone_tokens`（`context_preparation.py:434` 的 persona `0.5 × window` 判定）、`dynamic_zone_ratio` 与 soft_budget 两个 ratio。

### 可下沉（真无读者或仅内部）
`per_result_summary.target_chars`（全仓无读者）、`scheduler.jitter_*`、`agent.control.*`、`subcaps` 字符上限、`doc_inline_*`、`per_result_char_cap`。

→ **下沉规模从 60–70 键收缩到约 15–25 键。** 我先前那个"最大一刀"是错的：它不是减量最大的一刀，而是运维代价最大的一刀。

### 删死键：5 个干净 + 1 个要连带删文档
`channels.web.auth_token`、`channels.web.trust_proxy_headers`、`memory.archive_min_results`、`scheduler.missed_policy_default`、`workspaces.untrusted_workspaces`（settings 外零引用）；`agent.context.compaction.tool_results.per_result_summary.target_chars` 在 `agent.example.yaml:81` 有文档，删时同步删注释。

### 顺序（改了会让 CI 先红的，必须前置）
1. 补登 `CONFIG_KEY_OWNERS` 的 `database`/`scheduler`/`domains`/`shutdown_grace_seconds`。
2. 正式化 `ModelEntry` 的 `builtin`/`display_name`/`enabled`。
3. 改 parity 测试口径（分片 ⊆ 归属表）。
4. **再**谈 5 域与 forbid。

---

## 6. 对方案 B 的修改建议（最小集）

1. **删 INV5**，换成"**裁剪收敛到唯一时机**"作为新不变量。这是本次评审唯一真正改变设计骨架的结论。
2. 事实源从"models.yaml 一份"改成"**一份快照 + 一次解析 + 写回后幂等重建**"——必须同时修 F1（注册表）与 F2（`deps.config` vs `load_settings()`），否则"单源"只是纸面。
3. `window_override` 的作用域必须覆盖 `client.py:597` 的钳制读取，否则 INV3 不成立。
4. 启动校验改梯度（F5），且校验集合必须包含"几何未声明的模型"。
5. 新增 F7：撤销序对缓存的影响要进设计 —— 降级不是免费的正确性；`tools`/`workspace`/`reference_sources` 三级要么分块隔离，要么接受"降级即全失效"并写进 SLO。
6. 新增 F6 的验收用例：同一会话上 `system_zone` 调大 → 原先被 persist 的段必须能回到块内。
7. 配置侧按 §5 顺序走，forbid 最后上且不在同一发布单元里与 fail-fast 叠加。

---

## 7. 证据索引（本文逐行复核过的）

```
infra/settings/_helpers.py:43-63            20 个顶层键，缺 database/scheduler/domains/shutdown_grace_seconds
infra/settings/_helpers.py:78-84            模块解析失败静默跳过
infra/settings/_helpers.py:150-155          全局 _cached_settings，仅 force_reload 可换
infra/settings/_helpers.py:171-185          模块文件在锚点之后合并（覆盖）
infra/settings/_helpers.py:186-197          校验失败：有旧配置则保留，冷启动 raise
infra/config/models_registry.py:73-79       写回只 force_reload，不重建注册表
infra/config/models_registry.py:81-105      硬编码 data["models"]
schema/llm/provider_types.py:15-45,67-82    ModelEntry/ProviderConfig 字段与 extra="ignore"
configs/models.yaml:60,74,88                每条模型都写 builtin: true
engine/execution/request/model_fallback.py:240,244-259,262-271   注册表只增不清 + 空实现
engine/execution/query/context_preparation.py:344,351,361,386   壳构建期预算与快照
engine/execution/request/system_prompt.py:666,673,689,708,711   撤除序 ranks
engine/compression/cache_block_packing.py:71-78,229-231         断点条件 + stable 合并
engine/compression/_result_budget.py:52-58,75-76                默认模型 + 无参 history_budget
engine/services/llm/client.py:597,621-636                       钳制读 spec、日志无 model、压力用钳制后值
engine/execution/query/pre_request_pipeline.py:405-408          input_budget 分母 = 配置窗口
engine/context/microcompact.py:436-452                          三个死参数
engine/execution/query/_static_context_types.py:87              MAX_ENTRIES=32
```
