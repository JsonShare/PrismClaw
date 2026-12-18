# spec1 · 专家推荐机制（内联 `<experts>` 目录 × 推荐卡片 `recommend_experts`）

> **实施现状（2026-12-18）**：目录通道最终形态为**内联 `<experts>`**（随 prompt 注入，查目录不再靠工具；`search_experts` 已随 PR-3 删除），推荐通道 `recommend_experts` 与委派通道 `sub_agent` 不变。下文按版本演进保留历史描述，凡涉及 `search_experts`/`search_plugins` 查目录工具的条款以本行为准。

> 配套文档：**`spec2_subagent机制.md`**（通道③「委派 `sub_agent`」的完整机制）。
> 本文覆盖通道①查目录、通道②推荐卡片，以及为此服务的 Prompt 改法（删技能 + 判据内联常量 + 工具描述）、工具 governance 注册、WS/前端卡片、测试与验收。

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-17（v5.3 拆分版 → v5.4 决策⑤：删除 `recommend-experts` 技能、判据内联、推荐依托 `recommend_experts` 工具 → **v5.5 审核修订**：修复 §10 所列 14 处问题）；**2026-12-18 增补 v5.6**：两段式推荐 UI（卡片 → 30s 降级弱推荐条）、弱条持久态、输入期 `suggest` 通道、共用 `ExpertHintBar`、已选专家即不推荐（§5.5、§10） |
| 状态 | 阶段 A/B 主体已落地；**前端推荐 UI / 状态 / 输入期推荐一律以 §5.5 与 §5.4⑤⑥⑦ 的现行描述为准**（v5.5 中「新轮清卡片、关闭仅隐藏、不倒计时」等条款已被 v5.6 取代） |
| 作用域 | spec1 = 通道①目录查询 + 通道②推荐卡片 + Prompt 改动（委派见 spec2） |
| 判定时机 | **不强制、不前置、不独立步骤**：主 Agent（默认模型）在主循环内对照内联 `<experts>` 目录**自主决定**是否调用 `recommend_experts`（查目录不再靠工具） |
| 推荐链路 | 模型挑 ≤3 个 → `recommend_experts` 提交 → 后端机械校验 → **WS 推荐卡片** → 用户点选（`isExpertAvailable` → `pruneSkillsForExpert` → `selectExpert(package)`）→ 会话激活专家 |
| 推荐 UI（v5.6 两段式） | WS 推荐卡片停留 30s 未操作 → 自动**降级**为输入框上方弱推荐条 `ExpertHintBar`（清卡片、归一候选写入 `ConvState.expertHint`）；弱条**不自动消失**，只有用户 ×、点选成功或下一次非空推荐更新才变化；卡片与弱条共用展示模型 `ExpertHintCandidate`（`lib/chat/expertHint.ts`） |
| 输入期推荐（v5.6 新通道） | 输入停顿 1s → `POST /api/experts/suggest`（独立链路：不读写会话状态、不推 WS、不进 agent 主循环）→ 非空结果**覆盖写**同一个 `expertHint` 槽 → 同一个 `ExpertHintBar`；空结果 / 失败 / 超时 / 发送后清空输入**不碰**弱条（见 §5.5） |
| 技能与判据 | **删除 `recommend-experts` 技能**（整目录）；触发判据内联为代码常量 `_EXPERT_DISCOVERY_CRITERIA`（判据主体逐字平移，动作句改「先查→推荐」；委派动作在条件渲染的 `_EXPERT_DISCOVERY_DELEGATION`）；`<expert_discovery>` 由「工具面 + 常量」生成，不再读技能文件；专家推荐依托 `recommend_experts` 工具，系统 prompt 相关处同步调整（见 §4） |
| 注册 | **目录/推荐工具独立注册**（`register_expert_discovery_tools`，不随 `settings.subagent.enabled` 开关，仅受 `capability_catalog.count_agent_entries() > 0` 门控）；`sub_agent` 仍由 `register_subagent_tools` 门控（见 §2 决策⑥、§5.3） |
| 红线 | ① 只有用户点选能激活会话专家（`_ACTIVATION_SOURCES == "user"` 不动）；② 目录（内联 `<experts>`）只读不推卡；③ `recommend_experts` 只推卡不激活；④ 卡片不进入 `runGate`/`clarifyRequest`，不阻塞输入、不挂起当前轮；⑤ **会话已选专家 → 不推荐**（推荐卡片与弱条都不显示、清槽、不再请求 suggest）；⑥ 推荐展示从不阻塞/挂起输入：卡片 30s 只是降级为弱条的展示计时（不是 v4 的「30s 放行」） |

---

## 1. 三入口全景（内联 `<experts>` 目录 + `recommend_experts` + `sub_agent`；spec1 负责目录/推荐，spec2 负责委派）

```
用户消息（未选专家，scope.kind == "none"）
  ▼
主 Agent 主循环（默认模型）
  ├─ 不需要专家 → 直接作答（零额外成本，无卡片）
  └─ 内联 `<experts>` 目录 ── 随 prompt 注入的专家包目录（只读，不推卡；查目录不再靠工具）
        │
        ├─ ① 请用户选用专家 → `recommend_experts(candidates=[{package, reason}] ≤3)`
        │        → 后端白名单校验（package ∈ 目录）/去重/截断 3
        │        → ToolCallEnd → 推 WS 事件 `expert.recommend`
        │        → 前端「推荐卡片」（照 ClarifyCard）
        │        → 用户点选 → selectExpert(candidate.package)
        │                 → POST /api/sessions/{id}/expert → header.expert_id 变更（会话激活）
        │        → 用户不点 → 30s 后卡片降级为输入框上方弱推荐条（不挂起/不阻塞/无计数）
        │                     弱条持久保留：仅 ×、点选成功或下一次非空推荐更新才变化
        │
        └─ ② 这一步子任务需要专家包来做 → `sub_agent(agent_name=<专家包名>, task=…)`
                 （完整设计见 spec2：后端按包名当次动态构建一次性专家执行体 → dispatch scope → SubAgentExecutor；
                  不写 header、不改父会话状态；交付提交/向用户提问/最终呈现由主代理收口）
```

| 通道 | 归属 | 入口 | 输入 | 是否推卡 | 是否改会话专家 |
|---|---|---|---|---|---|
| 查目录 | spec1 | 内联 `<experts>`（随 prompt 注入，无工具） | — | 否 | 否 |
| 推荐（会话内） | spec1 | `recommend_experts(candidates 1–3)` | `{package, reason?}` | **是**（唯一推卡路径；30s 后降级为弱条） | 仅用户点选后 |
| 推荐（输入期，v5.6） | spec1 | 输入停顿 1s → `POST /api/experts/suggest` | 当前草稿文本（≤800 字） | 否（只出弱推荐条 `ExpertHintBar`） | 仅用户点选后 |
| 委派（流程 B） | spec2 | `sub_agent(agent_name=<包名>, task)` | 包名 + 任务 | 否（走子代理进度） | 否（一次性） |

**不变量**：**推荐卡片**出现完全由模型是否调用 `recommend_experts` 决定；**输入期弱推荐条**由输入停顿 1s 独立触发（模型侧没调推荐工具也可能出现）。两者都受同一硬规则约束：**会话已选专家 → 不推荐**——专家会话（流程 A）里两个工具不在工具面（`EXPERT_MODE_TOOLS` 不含），前端对已选专家会话整体隐藏卡片/弱条、清推荐槽、也不再发 `suggest` 请求。

---

## 2. 已拍板决策（2026-12-17）

| # | 问题 | 结论 |
|---|---|---|
| ① | 卡片候选范围 | **最多 3 个最匹配**。服务端不打分（打分=关键词匹配，违背定调）→ 只能由**模型挑**并回传，后端只做白名单/去重/截断 |
| ② | 是否隐藏时间线原有「搜索」行 | **不隐藏**。时间线那行是独立步骤；`classifyOp` 自动命中 `search` 照旧，两者并存 |
| ③ | 流程 B（模型委派专家包） | **保留，但重新设计**：三入口解耦——内联 `<experts>` 目录（查目录不靠工具）+ `recommend_experts` + `sub_agent`（委派设计见 spec2） |
| ④ | 流程 B 实现形态 | **动态构建 + 子代理执行体**（详见 spec2） |
| ⑤ | `recommend-experts` 技能 | **删除**（整目录）。判据原文迁入 `_catalog_builder.py` 常量 `_EXPERT_DISCOVERY_CRITERIA`；`_build_expert_discovery` 改为只收 `tool_summaries`、零技能依赖；专家推荐只依托 `recommend_experts` 工具；系统 prompt（routes / packages / subagents / expert_discovery 注释）同步调整（§4） |
| ⑥ | 注册门控（v5.5 审核补） | **目录/推荐工具与 subagent 开关解耦**：现状 `search_plugins` 注册在 `register_subagent_tools` 内，被 `settings.subagent.enabled` 与 `count_agent_entries() <= 0` 双重门控，且两条装配路径都只在 `subagent_registry is not None` 时调用 → 用户关掉 subagent 时整条推荐链路静默消失。改为独立 `register_expert_discovery_tools(registry, capability_catalog=...)`，只受 `count_agent_entries() > 0` 门控；`sub_agent` 仍由 `register_subagent_tools` 门控。随之：发现段的「委派」那一条规则在 `sub_agent` 不在工具面时不渲染（§4.4 模板化） |
| — | 判定/推荐 Agent | v4（独立推荐 Agent）作废：无独立 LLM 调用、无 preparer gate 段、无 `EarlyExit`、无 30s 放行、无 `should_attempt`（注：v5.6 的 **30s 是推荐卡片降级为弱推荐条的展示计时**，不阻塞输入、不放行消息，与 v4 的 30s 放行无关） |

**v4 作废资产（别实现）**：`engine/experts/recommender.py`、`recommend_prompt.py`、`assess_experts`、preparer gate 段、`should_attempt`、`EarlyExit(EXPERT_GATE)`、`gate_release.py`、5s 超时、`skip_count`/`opt_out`/`pending_expert_gate`。
**仍成立的事实**：门控卡片曾实现（`be7a070`）后被 `82ab1aa` 整体删除（真因：卡片渲染链路被删）；旧 `recommendation.py` 是关键词打分不能照搬；恢复补丁对 HEAD `git apply --check` 失败 4 文件、只能当参考。

---

## 3. 现状锚点与全量命中（已核实）

### 3.1 关键事实（推荐/目录链路）

| 能力 | 位置 | 事实 |
|---|---|---|
| 现工具 | `engine/toolkit/registry/discovery.py:386` `class SearchPluginsTool` | `name="search_plugins"`；无参；`execute` → `_expert_candidates` → `{"results":[...]}`；`tool_class="read"`、`pure_read` |
| 候选投影 | 同文件 `_expert_candidates`（:336-383） | 按 owner 聚合 lead；当前返回 `{id(=owner:agent), name, description, scenarios, package(=owner), kind}`；不打分；按 id 排序 |
| 发现段（现状） | `_catalog_builder.py:51-104` | `_EXPERT_DISCOVERY_RULES`（:72-80）；`_build_expert_discovery(capability_catalog=, view=, tool_summaries=)`（:83-104）；:97 字符守卫 `"search_plugins" not in {...}`；:101 `view.surface.by_name.get("recommend-experts")`；:104 渲染 `` `recommend-experts`：{description}\n\n{rules} ``；顶部**未 import discovery** |
| 判据来源（现状） | `backend/.prismclaw/skills/recommend-experts/SKILL.md`（32 行） | frontmatter `description` = 原 L1 判据唯一真源（四类任务形态 + 领域锚点 + `包括但不限于`），被 `_build_expert_discovery` 逐字嵌入 `<expert_discovery>`；正文 = 工作流/规则（仅 `activate_skill` 后可见，含已作废的「跳过/超时/取消」门控条款 :31）；技能名 `recommend-experts` 还出现在 `<skills>` 项目技能索引（`skills_section`，来源 `view.surface.by_owner[None]`）；**本次删除整文件** |
| 发现段调用点 | `context_preparation.py:308-312`；`_prompt_types.py:63-64` | `expert_discovery=_build_expert_discovery(capability_catalog=, view=skill_view, tool_summaries=)`；删技能后签名只收 `tool_summaries` |
| 技能删除连带依赖 | `tests/fixtures/discovery_golden.json`、`test_discovery_golden.py`、`test_search_plugins.py:264-324`、2 个 benchmark `SKILL_MD` | golden：`authoring_catalog.base_skills` 9→8、`runtime_catalog_entries` 228→227、重算 `authoring_asset_sha256`、删 `base-recommend-expert` 用例（49→48 例、expected 45→44，仍满足 `>=30`）；`test_search_plugins.py` 删 `SKILL_PATH`/`_deployed_description` 两处技能文件断言；benchmark 不再读 `SKILL.md` |
| 注册（现状，被门控） | `runtime/capability_refresh.py:117/124/171`（`register_subagent_tools` 内） | `for name in ("sub_agent","search_plugins","subagent_control"): unregister` → `if not settings.subagent.enabled: return` → `if capability_catalog.count_agent_entries() <= 0: return` → 末尾才 `registry.register(SearchPluginsTool(...))`；**两条调用路径都带 `subagent_registry is not None` 前置**：启动 `assembly/workspace/runner_assembly.py:800`（registry 只在 `:701 if settings.subagent.enabled:` 构造）、刷新 `capability_refresh.py:316`（`subagent_registry` 只在 `:249` 且 `settings.subagent.enabled` 时构造）。→ 关 subagent 时目录/推荐工具不存在（v5.5 决策⑥要解耦） |
| `sub_agent` 门控（不影响解耦） | `engine/subagent/tool.py:2165`、`capability_refresh.py:123` | `sub_agent` 自身的 count/enabled 判断保持不动；目录/推荐工具不依赖它 |
| WS 帧约定 | `app/web/connection.py:159-200 send_event` + `frontend/src/hooks/chat/useChatSocket.ts:462-484` | 帧为 `{type, conversation_id, seq, ts, data}` —— **payload 嵌套在 `data` 下**；前端按 `msg.type` switch、读 `msg.data.*`；`tool.clarify_request` 的 payload 字段是 **snake_case**（`approval_id` / `tool_call_id` / `questions`），独立于 `document.committed` 的 camelCase（`conversationId` 等）。→ 新卡片事件照 `tool.clarify_request` 用 snake_case，且帧形状必须是 `send_event(...)` 的嵌套形式 |
| 前端澄清卡片的状态耦合（**不能照搬**） | `frontend/src/stores/chat.ts` `setClarifyRequest`、`useChatSocket.ts:462-484`、`ChatArea.tsx:1492` | `setClarifyRequest` 会把 `runGate` 置为 `awaiting_clarification`（阻塞输入、令 `ChatInputBox` 进入 `isClarifying` 占满输入区）——推荐卡片**不得**复用该状态/该 gate，必须独立 state（§5.4） |
| 点选先例（必须照抄的完整链路） | `ChatArea.tsx:700-728 handlePickSuggestion`、`useExpertSelection.ts:74` | 可用性检查 `isExpertAvailable(expertId)` → `await pruneSkillsForExpert(expertId, skills, skillsLoaded)` → 仅在返回 true 时 `await selectExpert(expertId)`；`selectExpert` 失败已内部 toast + `recoverExpertState` 并返回 `false`；技能目录未加载（`!skillsLoaded` 且有已选技能）时 `pruneSkillsForExpert` 会 toast 拒绝并返回 false |
| 头像 | `/api/experts`（`routers/experts.py:179`）响应带 `avatarUrl`；`GET /api/experts/{expert_id}/avatar`（`:202`）；`ExpertRegistry.get()` 认 `expert.name` / `expert.expert_id`；`package` == `expert.name`（= 专家包目录名） | `<img>` 不能带 `Authorization`，前端头像 URL 走 `authedUrl(path, token)`（`lib/system-adapter.ts:23`），或从 `useExpertsCatalog` 按 `package` 取 `avatarUrl` 再 `authedUrl` |
| 测试基线（**红，与本次无关但会挡住回归**） | `backend/tests/engine/toolkit/test_search_plugins.py`（11 个测试：9 passed / **2 failed**）；`backend/tests/engine/execution/capabilities/test_discovery_golden.py`（9 个测试 **全 ERROR**） | 2 failed 均因 `_expert_candidates` 按 `id` 排序，实际顺序 `contract-dispute-team:…` 在前而期望 `contract-review:…` 在前（`test_projections_use_canonical_ids_and_skip_unresolvable_packages`、`test_execute_returns_results_json_without_raising`）；9 ERROR 是仓库专家资产加载缺陷（`run_golden_evaluation` 遇 `result.errors` 即 `RuntimeError("Real expert asset loading failed: ...")`），**不是**本方案引入。基线红记录与处理见 §3.3 |
| 工具结果推送先例 | `chat_runner.py:1400` `elif isinstance(event, ToolCallEnd)` | `tool_name=="document.patch"` → `send_event(state, SERVER_DOCUMENT_COMMITTED, …)` |
| 卡片先例 | `ClarifyCard.tsx` + `useClarifyFlow.ts` + `ChatArea.tsx:1492` + `messages.py:111 SERVER_TOOL_CLARIFY_REQUEST` | 交互卡片全链路 |
| 手动切专家 | `useExpertSelection.ts:74 selectExpert(expertId)` | POST `{expert_id}`；后端 `ExpertRegistry.get()` 只认 `expert.name`/`expert.expert_id`（`expert_registry.py:42-45`）→ **卡片必须传 `package`，不能传 `id`**；头像 `/api/experts/{package}/avatar`（`experts.py:204`） |
| 专家包条目在目录 | `capabilities/assembly.py:244-286` | `RuntimeCatalog.agent_entries` = 3 个内置 core（`apply`/`explore`/`verify`）+ 已安装专家包的全部 agent（带 `expert_name`/`expert_root`，随包加载动态注册）；`_expert_packages` 正是从后者聚合 |
| 子代理进度 | `schema/content/streaming.py:129 SubagentProgressItem`（含 `subagent_name`） | 现有 UI（字幕/进度）已展示子代理项 |
| 专家会话工具面 | `expert_mode.py:3 EXPERT_MODE_TOOLS` | 不含 `search_plugins`（也不含将要新增的 `recommend_experts`）→ 流程 A 天然无推荐/无委派 |
| 治理集合 | `governance.py:45 _UNIVERSAL_TOOLS`、`:71 _CORE_VISIBLE_TOOLS` | 含 `search_plugins`；漏改 → 白名单/core_visible 会把工具隐藏 |
| tool_search 排除 | `discovery_runtime.py:25 _EXCLUDED_TOOL_NAMES` | 含 `search_plugins`；漏改 → `tool_search` 检索出它自己 |
| 流程 B 现有偏差 | `subagent/tool.py:1312-1318`、`scope.py:356`、`view.py:56-63` | `build_dispatch_scope` 调用未传 `allowlist` → lead 能看到整包技能（修复归 spec2） |

### 3.2 全量命中（`grep -rln "search_plugins"`，排除 .git/缓存/.pyc/.trae）

> **实施裁剪（2026-12-18）**：下表为 `search_plugins → search_experts` 改名期计划；`search_experts` 已再被**整工具删除**（PR-3）。测试最终落点为 `tests/engine/execution/test_experts_section.py` / `test_prompt_mode_routing.py`，断言对象是内联 `<experts>` 渲染与 PromptMode 门控，**不再断言查目录工具名**。

**源码 9 文件（全改）**：`discovery.py`、`_catalog_builder.py`（含 `_build_expert_discovery` 重写 + 注释 :51-70）、`system_prompt.py`（:254/255/329/333/374/375/376/453/467/469/693/695）、`discovery_runtime.py:25`、`governance.py`（:35/45/71）、`capability_refresh.py`（:117/124/171）、`subagent/tool.py`（:145/153/896）、`context_preparation.py`（:195/276 注释 + :308-312 调用）、`_prompt_types.py`（:28/45 注释 + :63 注释）。
**删除 1 目录**：`backend/.prismclaw/skills/recommend-experts/`（整目录，仅 `SKILL.md` 32 行）。
> 其中 `system_prompt.py:453/467/469` 与 `subagent/tool.py:145/153/896` 的措辞归属 spec2（subagents 段/`sub_agent` 参数描述），但工具名统一按本文改。

**测试 7 文件（逐点，不是笼统「7 个」）**：
| 文件 | 必须改的点 |
|---|---|
| `test_search_plugins.py`（历史计划改名 `test_search_experts.py`；**实施裁剪**：`search_experts` 已随 PR-3 删除，测试落点为 `tests/engine/execution/test_experts_section.py`） | ① 删 `SKILL_PATH`/`_deployed_description` 及依赖它们的 2 个测试；② 删 `_view` 辅助；③ 发现段 5 个测试全部重写：`test_expert_discovery_requires_search_plugins_in_turn_toolset`（→ `requires_search_experts_in_turn_toolset`，断言工具名 `search_experts`）、`test_expert_discovery_requires_catalog`（**删除**——新实现不再收 `catalog`，改为断言「无 `search_experts` → 空串」/「有 `search_experts` 无 `sub_agent` → 渲染但无委派条」/「两者都有 → 完整渲染」）、`test_expert_discovery_requires_skill_in_scope`（**删除**，改为「不依赖技能/`view`」）、`test_expert_discovery_renders_name_and_description`（旧断言 `text.startswith("`recommend-experts`：")` → 断言 `text == f"{_EXPERT_DISCOVERY_CRITERIA}\n\n{...}"` 或 `startswith(_EXPERT_DISCOVERY_CRITERIA)`）、`test_expert_discovery_segment_carries_action_and_prohibition`（旧断言 `` 先调用 `search_plugins` `` → `` 先调用 `search_experts` ``，其余硬约束短语保留）；④ 投影测试：`package` 排序 + 去 `id` + 修正基线 2 failed 的期望顺序（见 §3.3）；⑤ 新增 `RecommendExpertsTool` 单测（§6 A8） |
| `test_frozen_prompt_contract.py` | `:44` `_inputs()` 的 `("search_plugins","d")` → `("search_experts","d")`；`:154` 占位 **必须改**（`<expert_discovery>` 占位改用 `_EXPERT_DISCOVERY_CRITERIA`/新渲染形态，不能含 `recommend-experts`——否则 §7 grep 验收必红）；`:293-300` 治理断言加 `recommend_experts`（并改函数名/加断言两工具都在 `_UNIVERSAL_TOOLS` 与 `_CORE_VISIBLE_TOOLS`）；`:306-376` `_register` 与 `test_register_subagent_tools_installs_discovery` / `test_register_subagent_tools_clears_when_disabled` 随决策⑥改写（见 §5.3：新增 `register_expert_discovery_tools` 测试，`register_subagent_tools` 断言只留 `sub_agent`/`subagent_control`）；`:425`/`:501` 假目录/可见集含 `search_plugins`；`:511` 注释 |
| `test_source_evidence.py:152` | 本地工具排除元组 `search_plugins` → `search_experts`（`recommend_experts` 加不加都行，但建议同加） |
| `test_static_shell_purity.py:26` | `_VISIBLE` 集合 `search_plugins` → `search_experts`（可加 `recommend_experts`） |
| `test_skill_progressive_disclosure.py:60/:274` | 工具摘要 `("search_plugins","search for a subagent")` → `search_experts`；断言 `` "`search_plugins`" in result `` → `` "`search_experts`" in result ``（:6 注释同步） |
| `test_governance_core_visible.py:157` | `_CORE_VISIBLE_TOOLS` 精确集合断言：改名并加 `recommend_experts`（漏加即红） |
| `test_budget_orchestrator.py:303` | tools 表 `("search_plugins","d")` → `("search_experts","d")` |

**夹具 1 文件**：`tests/fixtures/discovery_golden.json`（删 `base-recommend-expert` 用例 → `cases` 49→48、`expected_refs` 合计 45→44，9 类 category 仍齐全；`authoring_catalog.base_skills` 9→8、`runtime_catalog_entries` 228→227、`expert_skills` 219 与 `cross_package_duplicate_bare_names` 53 不变；`authoring_asset_sha256` 按 `_asset_tree_hash` 口径重算——遍历 `BASE_SKILLS_ROOT.rglob("*")` 全部文件 + 各专家 `plugin.json`/`agents/*.md`/`skills/*/SKILL.md`；`asset_hash_contents` 说明串不改；`test_discovery_golden.py` 逻辑不改，但注意 `REPORT_PATH=/tmp/prismclaw-discovery-refactor/golden-report.json` 写盘副作用）。
**benchmark 2 脚本（仓库根，不是 `benchmarks/*.py`）**：`benchmarks/expert_recommendation/measure_real_toolset.py`、`benchmarks/expert_recommendation/measure_trigger_rate.py`（删 `SKILL_MD` 常量、`parse_skill_frontmatter`/`derive_skill_view`/`RuntimeCatalog`/`SkillCatalogEntry` 构造与 `SearchPluginsTool` 引用，改调 `_build_expert_discovery(tool_summaries=…)` 并传 `("search_experts", …)`；历史 `*.json` 12 个不改；脚本内 docstring 说的 `search_plugins` 同步改名，避免 §7 grep 命中）。
**流程 B 相关测试（归 spec2）**：`test_delivery_tool_surface.py`、`test_handoff_submission_tool.py`（引用 `build_dispatch_scope`）。
**历史文档不改**：`方案B_逐文件改动方案.md`、`专家推荐机制升级方案.md`、`专家推荐触发机制_测试报告.md`、`.trae/designs/*`。

### 3.3 工作区状态与基线红

工作区干净（`git status` 无改动，HEAD `e2139184`）；开工前直接建分支即可，无夹带未提交改动。

**动手前必须先记录的两处基线红（与本次改动无关，但不记录会误判回归）**：

1. `test_search_plugins.py` = 9 passed / **2 failed**（排序期望，见 §3.1 行「测试基线」）。去 `id` 后排序键定为 `package`（保跨文件系统确定性），结果仍是 `contract-dispute-team` 在前，与现有期望相反 → **改这两个测试的期望顺序**（不要为了凑绿恢复按 lead id 排序）；在 A2 同次修正。
2. `test_discovery_golden.py` = **9 errors**（`RuntimeError: Real expert asset loading failed: ...`，仓库专家资产加载缺陷）。A8 只按 §3.2 改 fixture 数值，**不修资产加载缺陷**；完成后这两类红仍存在，验收结论里单列「基线既有失败」而不是记为本次引入。

---

## 4. Prompt 逐处改法（删除技能 · 判据内联常量 · 推荐依托 `recommend_experts` 工具）

### 4.1 分工（技能删除后：判据一处 + 动作规则一处 + 工具描述）

| 层 | 位置 | 管什么 |
|---|---|---|
| 判据真源（唯一） | `_catalog_builder.py` 新常量 `_EXPERT_DISCOVERY_CRITERIA` | 触发判据（四类任务形态 + 领域锚点 + `包括但不限于`），**判据主体逐字平移自被删的 `recommend-experts/SKILL.md` frontmatter `description`**，只把动作句改成「先查 → 推荐给用户点选」；委派动作只在 `_EXPERT_DISCOVERY_DELEGATION`（`sub_agent` 可见时渲染），判据本体不含 `sub_agent`，保证「无 `sub_agent` 工具面」时整段不指路不存在的工具；渲染进 `<expert_discovery>`，全仓库只此一份 |
| 动作规则 | 同文件 `_EXPERT_DISCOVERY_BODY`（终态单常量：判据+规则+委派条） | 命中即先查 / 违反方式 / **查到之后按意图选（推荐 or 委派）**；委派条已并入单常量（mode=NONE 恒含），不再按 `sub_agent` 在面条件渲染 |
| 工具描述 | 新 `recommend_experts.description`（目录=内联 `<experts>`，**查目录不再靠工具**；`search_experts` 已删） | 每轮 `<tools>` 必读；不重复判据，只给骨架 + 动作 + 边界 |

- 原 SKILL.md 正文（旧称 L4）随技能删除消失；其中仍成立的条款全部已落在工具描述或动作规则里（逐条对账见 §4.5），**不新建替代技能文件**。
- 技能 description 原样进 `<skills>` 索引的用途一并消失（`recommend-experts` 不再作为可检索/可激活技能出现）。
- **测试硬约束（改动必须保留）**：`_EXPERT_DISCOVERY_CRITERIA` 含四类形态词（`专业判断`/`深入调研`/`专业角色`/`多角色协同`）、`包括但不限于`、≥5 个领域锚点顿号、不含旧后果型判据（`后果`/`规范`/`核验`）；`_EXPERT_DISCOVERY_RULES`（模板本体，不经 `.format`）含 `` 先调用 `search_experts` ``、`只查不派发`、`不算扩大范围`、`凭通用知识`、`未找到专家`，不含 `后果：`/`规范：`/`核验：`/`纯查询`；`_EXPERT_DISCOVERY_DELEGATION` 含 `sub_agent(agent_name=<专家包名>` 与「不代表用户已选用」；`_build_expert_discovery` 产物在 `sub_agent` 不在工具面时**不含** `sub_agent` 字样；工具描述含四形态词 + `凭通用知识`，不含 `后果型`/`按规范`/`需核验`。（**实施裁剪（2026-12-18）**：短语清单为 v5.5 期契约——`先调用 search_experts`/`只查不派发`/`不算扩大范围` 已随 `search_experts` 从文案删除；现行为「从 `<experts>` 挑」「逐字取自 `<experts>`」，`凭通用知识`/`未找到专家` 保留，详见 `system_prompt重构_实施清单.md` §3.3。）

### 4.2 工具描述 —（历史）`search_experts.description`

> **实施裁剪（2026-12-18）**：`search_experts` 工具已随 PR-3 删除，本节为历史设计记录。查目录现为**内联 `<experts>`**（随 prompt 注入，只读目录、不推卡、无需工具描述）；以下行为口径以「对照内联 `<experts>` 目录」为准。

```python
description = (
    "列出当前部署的专家包与专家团队目录（当前会话可用）。只读目录：不激活专家、不向用户展示任何内容。"
    "它用于两件事：挑最多 3 个候选用 `recommend_experts` 提交给用户点选，"
    "或挑一个包名交给 `sub_agent` 临时委派子任务（仅在工具面提供 `sub_agent` 时；委派不改变当前会话的专家状态）。"
    "任务需要专业判断、深入调研、特定专业角色或多角色协同时先调用它，不要凭通用知识直接作答。"
    "返回 {\"results\":[{package,name,description,scenarios,kind}]}，package 是唯一对外标识，name/description 仅供展示。"
)
```

> 约束核对：含四形态词 + `凭通用知识`；不含 `后果型`/`按规范`/`需核验`；`sub_agent` 的可用性用括号限定（决策⑥ 解耦后可能出现「有目录工具、无 `sub_agent`」的工具面）。

### 4.3 新增工具 — `recommend_experts.description` + schema

```python
class RecommendExpertsTool:
    name = "recommend_experts"
    description = (
        "把挑好的 1–3 个专家包提交为给用户的推荐卡片：系统会把候选渲染成可选卡片，"
        "由用户自行点选决定是否切换专家。`package` 必须逐字取自 `<experts>`，"
        "不要编造；本工具不激活专家、不派发。"
    )
    tool_class = "read"
    side_effect = False
    effect_class = "pure_read"
    parameters = {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "properties": {
                        "package": {"type": "string", "description": "专家包名，逐字取自 `<experts>`"},
                        "reason": {"type": "string", "description": "≤30 字推荐理由，展示在卡片上（可选）"},
                    },
                    "required": ["package"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["candidates"],
        "additionalProperties": False,
    }
```

`execute` 机械校验（不做任何内容判断；`__init__(self, *, capability_catalog: RuntimeCatalog)`，属性与 `SearchExpertsTool` 同形：`tool_class="read"`、`side_effect=False`、`effect_class="pure_read"`）：
1. `candidates` 不是 list / 为空 → **返回 `{"recommended": []}`，不抛异常**（schema `minItems: 1` 只是给模型的提示，运行时仍可能收到空数组）；元素不是 dict → **逐条跳过**（坏条目不连坐合法条目，混合入参不整批作废）；
2. 每个 `package` 必须命中目录白名单（`_expert_packages(catalog)` 的 `package` 集合），不命中 → 丢弃该条；
3. 按 `package` 去重、保序、截断 ≤3（顺序 = 模型提交顺序，不做任何重排/打分）；
4. `reason` 非字符串/缺省 → `""`；是字符串则 `strip()` 后按 30 字截断（`reason[:30]`），空串则省略该键（前端按可选渲染）；
5. 返回 `text_result(call_id, json.dumps({"recommended": [...]}, ensure_ascii=False))`，每项 **`{package, name, description, scenarios, kind, reason}`**——`name/description/scenarios/kind` 一律由后端从目录回填（**不采信模型给的任何元数据**），`reason` 取模型输入；
6. 全部非法 → `{"recommended": []}`（不推卡）。
7. **root-only**（2026-12-18 复查补）：`context.subagent_depth > 0` → `error_result`（`error_origin="policy"`，指路「交回主代理由主代理推荐」），与 `submit_*` 的 root-only 同规——子代理 headless 调用不出卡，静默成功会误导其把推荐写进文本交付。

> 说明：**同一轮多次调用**时后端不做跨调用去重/次数限制（单次工具调用内已去重/截断）；当前轮行为由发现段规则「一次响应最多调用一次 `recommend_experts`」约束，WS/前端按 §5.4「后到覆盖」处理，不在后端加状态机。

### 4.4 发现段常量全文 + `_build_expert_discovery` 新实现

**新增 `_EXPERT_DISCOVERY_CRITERIA`**（判据唯一真源；判据主体逐字取自被删的 `SKILL.md` frontmatter `description`，**只改写动作句**以覆盖三通道：查 → 推荐 / 委派）：

```python
_EXPERT_DISCOVERY_CRITERIA = (
    "当任务需要专业判断、深入调研、特定专业角色或多角色协同，且当前会话未选定专家时，"
    "对照内联 `<experts>` 目录挑能承担该任务的专家包或专家团队（查目录不再靠工具），"
    "再用 `recommend_experts` 把选中的候选推荐给用户点选。"
    "判断依据是任务的表面形态，不是对产出重要性的评估。这类任务包括但不限于："
    "投资与金融、法律与合规、医疗与诊断、财务与审计、市场与内容、数据分析、"
    "招聘与人事、教育、工程与架构。"
)
```

**`_EXPERT_DISCOVERY_RULES` 改后全文**（v5.4 草案里 `{delegation}` 是唯一占位符、按 `sub_agent` 在面填入；**终态**：委派条已并入 `_EXPERT_DISCOVERY_BODY` 单常量、mode=NONE 恒含，不再条件渲染；模板本身始终含硬约束短语）：

```python
_EXPERT_DISCOVERY_DELEGATION = (
    "- 这一步子任务本身需要专家包来做：调用 `sub_agent(agent_name=<专家包名>, task=…)` 临时委派该专家包执行——\n"
    "  它不改变当前会话的专家状态，也不代表用户已选用该专家；委派给谁与是否再推荐给用户，由你按任务自行判断。\n"
    "  临时委派适合让专家包做子任务分析、专业意见或草稿；最终交付提交（审阅/讨论稿）与给用户的呈现由你收口，\n"
    "  委派子代理不能直接向用户提问或提交交付物——需要这些时优先请用户点选激活专家。\n"
)

_EXPERT_DISCOVERY_RULES = (
    "命中上述任一类形态时，先对照内联 `<experts>` 目录选好专家包，再开始作答。\n"
    "目录只读：对照目录本身不推卡、不派发、不算扩大范围。\n"
    "不得以「我已经知道怎么做」「先把材料读完再说」为由跳过检索：凭通用知识直接交付专业判断，"
    "是本系统明确拒绝的做法。\n"
    "\n"
    "未命中（查一两个事实、改格式、调代码、按用户既有指令执行）时直接做，不检索。\n"
    "\n"
    "查到之后，按你的意图选择：\n"
    "- 请用户选用专家：挑最多 3 个最匹配的专家包，调用 `recommend_experts` 提交（package 逐字取自目录）；\n"
    "  系统会把候选以卡片呈现给用户点选切换，你不需要在回答里罗列候选名单，也不要复述每项描述；\n"
    "  如要交代，一句话说明建议方向即可（可选）。\n"
    "{delegation}"
    "一次响应最多调用一次 `recommend_experts`；同一候选只说一次；都不合适就静默继续，不要提「未找到专家」。\n"
    "未调用 `recommend_experts` 时不要在文字里推荐或列举专家：推荐候选只能经由卡片到达用户。"
)
```

**`_build_expert_discovery`（重写草案；委派条终态已并入单常量、不再条件渲染）**：

> **实施裁剪（2026-12-18）**：以下为 v5.4 期实现草案（按 `search_experts` 工具面门控）。最终实现为 `_catalog_builder._build_expert_discovery(*, mode, experts_present)`——门控 = `mode == PromptMode.NONE` 且 `<experts>` 目录非空，判据/规则/委派合并为单常量 `_EXPERT_DISCOVERY_BODY`，不再探测工具名。

```python
def _build_expert_discovery(*, tool_summaries: Sequence[tuple[str, str]]) -> str:
    """专家发现入口的常驻文本：判据常量（唯一真源）+ 动作规则。
    流程 A 工具面无 search_experts，返回空串，段不输出；
    sub_agent 不在工具面（subagent 关闭，或工具面被裁剪）时不渲染委派条，
    避免规则让模型调用一个不存在的工具。"""
    names = {name for name, _desc in tool_summaries}
    if "search_experts" not in names:
        return ""
    delegation = _EXPERT_DISCOVERY_DELEGATION if "sub_agent" in names else ""
    rules = _EXPERT_DISCOVERY_RULES.format(delegation=delegation)
    return f"{_EXPERT_DISCOVERY_CRITERIA}\n\n{rules}"
```

- 不再读 `view.surface.by_name["recommend-experts"]`、不再要求 `capability_catalog is not None`、不再有「技能未落地 → 段消失」分支；`<expert_discovery>` 渲染为 `<expert_discovery>\n{判据}\n\n{规则}\n</expert_discovery>`。
- `_catalog_builder.py:51-70` 顶部注释重写为两层分工（判据常量 + 动作规则），记录删除原因：**已删除的推荐技能与新工具 `recommend_experts` 撞名**；正文含已作废的「跳过/超时/取消」门控条款；判据放在数据文件却只有代码一处消费。**注释里不要出现旧技能名的字面串**（见 §7 验收 grep，写成「已删除的推荐技能」即可）。
- 调用点 `context_preparation.py` 传 `expert_discovery=_build_expert_discovery(mode=…, experts_present=…)`（终态口径：mode=NONE 且 `<experts>` 目录非空才非空）；`_prompt_types.py` 注释「专家发现入口的常驻文本（判据 + 动作规则，仅 mode=none 且目录非空时渲染）；只进 frozen 段」。
- 守卫改判 **mode 与目录非空**（不再探测工具名——`search_experts` 已删、目录=内联 `<experts>`；流程 A 的 EXPERT_MEMBER 无目录 → 段不输出）。委派条仅 `sub_agent` 在工具面时渲染，避免规则指路不存在的工具。
- **不要**在常量文本里另加 `{`/`}`（`.format` 会误解析）；`recommend_experts` 的 JSON 示例只出现在工具描述与返回值，不进本段。

### 4.5 技能删除 — `recommend-experts/SKILL.md` 整目录删除

删除：`backend/.prismclaw/skills/recommend-experts/`（整目录，仅 `SKILL.md` 32 行）。

原 SKILL.md 条款去向（删前逐条对账，不留孤儿规则、不留两处口径）：

| 原 SKILL.md 条款 | 删除后落点 |
|---|---|
| frontmatter `description` 判据 | §4.4 `_EXPERT_DISCOVERY_CRITERIA`（判据主体逐字平移，仅动作句改指三通道） |
| 工作流 2「调用 `search_plugins` 得到目录」（旧） | 对照内联 `<experts>` 目录（查目录不再靠工具）+ `_EXPERT_DISCOVERY_BODY` |
| 工作流 3「难分高下时最多留三项」 | `recommend_experts` schema `maxItems: 3` + `_EXPERT_DISCOVERY_BODY` |
| 工作流 4「名称与 `id` 逐字取自返回」 | `recommend_experts.description`「`package` 必须逐字取自 `<experts>`」+ 发现段规则 |
| 工作流 5「向用户说明推荐哪个、为何匹配」 | 由卡片取代：`recommend_experts.description` + 发现段规则「不要罗列候选名单；如要交代一句话说明建议方向」 |
| 规则「候选只来自 search；不得联网搜索/编造」 | 发现段规则「package 逐字取自目录」+ `recommend_experts.description`「不要编造」 |
| 规则「一次响应最多推荐一次；同一候选只推荐一次」 | 发现段规则「一次响应最多调用一次 `recommend_experts`；同一候选只说一次」 |
| 规则「不得静默启用 / 不得替用户替换当前专家」 | 结构性保证：`recommend_experts` 不激活，只有用户点选才 `selectExpert` |
| 规则「检索为空/都不匹配静默继续，不提没找到专家」 | 发现段规则「都不合适就静默继续，不要提「未找到专家」」 |
| 规则「未采用时按其原方式继续，不重复劝说」 | 结构性保证：不点选也能继续（卡片 30s 后降级为弱条，不阻塞、不放行、无计数） |
| 规则「用户跳过、超时或取消后不再推荐同一批」 | **废弃**（v3/v4 门控残留，当前设计不挂起；卡片 30s 仅降级弱条、不阻塞；同一候选重复出现由模型侧「同一候选只说一次」约束） |

连带效果：`<skills>` 项目技能索引（`skills_section`，来源 `view.surface.by_owner[None]`）不再出现 `recommend-experts`；`_skill_view_fingerprint` 变化 → shell 缓存自动重建。

### 4.6 `system_prompt.py` 改动（推荐/目录相关处）

> 行号基于 HEAD `e2139184`，改动后必然漂移：**以「函数名 + 原字符串」定位**（下方「定位锚点」列），不要机械按行号改。
>
> **实施裁剪（2026-12-18）**：本表为 `search_plugins → search_experts` 改名期细则。最终形态：`search_experts` **整工具已删**；`packages_section` 已由 `experts_section` 取代（`<experts>` 嵌 `<catalogs>`、全量列出、无 overflow 分支）；`routes` 只保留「推荐候选用 `recommend_experts`」，查目录不进 routes（内联 `<experts>`）。下表保留作历史记录。

| 函数 / 锚点 | 改为 |
|---|---|
| `routes` 段（原 `:254-255`，锚点 `if "search_plugins" in tool_name_set:`） | 条件改 `"search_experts"`；追加一条推荐路由（两工具都在时）`` routes.append("专家包用 `search_experts`，推荐候选用 `recommend_experts`") ``；若只想保留一条，至少改成 `` 专家包用 `search_experts` ``——但推荐工具必须出现在 routes，否则模型只知查不知推（**终态**：`search_experts` 已删，routes 只留 `` 推荐候选用 `recommend_experts` ``） |
| `packages_section` docstring（原 `:329`，锚点「可派发的包 lead 由 `search_plugins` 列出」） | 「可派发的专家包由 `search_experts` 列出；`sub_agent` 可按包名委派」 |
| `packages_section` 早退条件（原 `:333`，锚点 `{"skill_search", "search_plugins"} & tool_name_set`） | 集合改 `{"skill_search", "search_experts"}`（漏改 → 只有目录工具时 `<packages>` 整段消失，模型看不到包索引；注意 `packages_section` 另依赖 `marketplace_summaries`，而它由 `skill_search` 门控——**这条不动**，只改集合成员名） |
| `packages_section` overflow 分支（原 `:374-376`，锚点 `elif "search_plugins" in tool_name_set:`） | 条件改 `"search_experts"`；注释与文案同步为「…另有 {overflow} 个包，`search_experts` 可一次列全。」（f-string，注释保留「无参数、全量返回，不说检索」的理由） |
| `build_frozen_prompt_sections` 的 L4.1 注释（原 `:693-696`） | 「L4.1 专家发现入口：判据常量 + 动作规则常驻（不依赖技能文件）；内容为空（流程 A 工具面无 `search_experts`）时该段自动消失」；原注释里的旧技能名与旧工具名**都删掉**（不得留字面量） |

> `subagents_section` 的 docstring（原 `:453`）、委派句（原 `:467`）、「名称逐字复制自 …」（原 `:469`）归 spec2 §3.4 维护（统一改 `search_experts` + 包名口径）；`_prompt_types.py` 的 `MarketplaceSummary`/`AvailableSubagentEntry`/`expert_discovery` 三处注释（原 `:28/:45/:63`）随 §4.4 改名。

### 4.7 禁止

- 不加关键词表、正则、领域词→工具名 if/else、阈值；不写「当用户说 X 时调用」。
- 不新增 `recommend_prompt.py` / 独立推荐 Agent。
- 不改判据内容（四类形态 / 领域锚点 / `包括但不限于`）——只迁移载体；不改 `_EXPERT_DISCOVERY_RULES` 前两段语义（P5 的「只查不派发」语义现由内联 `<experts>` 只读目录承担；委派条已并入 `_EXPERT_DISCOVERY_BODY` 单常量、mode=NONE 恒含）。
- 不新建替代技能文件；判据只在 `_EXPERT_DISCOVERY_CRITERIA` 一处。
- **注释、docstring、benchmark 文案里不得出现旧技能名 `recommend-experts` 或旧工具名 `search_plugins` 的字面串**（记录历史原因时写「已删除的推荐技能」「原目录工具」），否则 §7 的 grep 验收必然红；改写历史只写在提交信息与本 spec 里。

---

## 5. 工具与接口改造（逐文件 + 漏改后果）

### 5.1 `search_experts`（`engine/toolkit/registry/discovery.py`）

> **实施裁剪（2026-12-18）**：`search_experts` 已随 PR-3 **整工具删除**——目录唯一真源=内联 `<experts>`（嵌 `<catalogs>`，查目录不再靠工具）。本节与 §5.3 中该工具的注册联动行保留作历史记录，勿按此重建工具。

| 项 | 现状 | 改为 |
|---|---|---|
| 类名 | `SearchPluginsTool` | `SearchExpertsTool`（不留别名；全仓 import 同步：`capability_refresh.py`、benchmark 两脚本、测试） |
| `name` | `search_plugins` | `search_experts` |
| `description` | §4.2 现状 | §4.2 改后 |
| `parameters` | 无参 | **保持无参** |
| 返回 | `{results:[{id,name,description,scenarios,package,kind}]}` | `{results:[{package,name,description,scenarios,kind}]}`（**去 `id`**） |
| 排序 | `results.sort(key=lambda item: item["id"])` | **`results.sort(key=lambda item: item["package"])`**（去 `id` 后必须有确定性排序键；不要靠 `by_owner` 插入顺序）。排序变更会连带修正基线 2 failed 的期望（§3.3） |
| 浅投影函数 | `_expert_candidates` | 改名 `_expert_packages`；不再输出 lead 名；内部复用 spec2 的 `resolve_package_lead_entry` 定位 lead（**只读一次 `plugin.json`**：`_expert_packages` 读 raw 后传给 `resolve_package_lead_entry(catalog, package, raw=raw)`，kind 由同一 manifest 判定，避免现状「读盘两次」；若 spec2 的实现不接 raw，则允许保留两次读盘但要注明） |
| 权限/分类 | `tool_class="read"` / `effect_class="pure_read"` / `side_effect=False` | **不动** |

**去 `id` 的理由**：`id` 是 lead canonical 名（`pkg:lead`），本就是为派发生成；模型看到的、卡片显示的、`selectExpert` 收的、`sub_agent` 填的对外统一用包名 `package`，lead 名退回内部实现。`_expert_packages(catalog)` 返回的 `package` 同时是 `recommend_experts` 的白名单真源（同一函数，禁止在两个工具里各算一份目录）。

### 5.2 `recommend_experts`（新增，放 `discovery.py` 或同包新文件）

- 类与 schema 见 §4.3；`execute` 见 §4.3 校验规则；类属 `engine/toolkit/registry/discovery.py`（与 `SearchExpertsTool` 同文件，共享 `_expert_packages` 白名单）。
- 注册：**不放进 `register_subagent_tools`**，新独立函数 `register_expert_discovery_tools(registry, *, capability_catalog)`（§5.3）；治理同步：`governance.py` `_UNIVERSAL_TOOLS` 与 `_CORE_VISIBLE_TOOLS` 加 `"recommend_experts"`；`discovery_runtime.py` `_EXCLUDED_TOOL_NAMES` 加 `"recommend_experts"`。
- **不加入** `EXPERT_MODE_TOOLS`（也不加入 `TEAM_LEAD_TOOLS` → 已选专家/团队 lead 都不推荐）。

### 5.3 注册与治理联动总表（漏改后果）

**最小新增函数**（`runtime/capability_refresh.py`，与 `register_subagent_tools` 并列；决策⑥）：

```python
def register_expert_discovery_tools(
    registry: ToolRegistry,
    *,
    capability_catalog: RuntimeCatalog,
) -> None:
    """目录 / 推荐工具的唯一注册点。

    不依赖 settings.subagent.enabled 与 subagent_registry：关闭子代理时
    「查目录 + 推荐卡片」仍可用。门控只剩「目录里有可派发条目」——
    没有专家包时工具不出现，发现段随工具面自然消失。
    启动装配与运行时刷新共用；幂等（先 unregister 两个新名）。
    """
    from prismclaw.engine.toolkit.registry.discovery import (
        RecommendExpertsTool,
        SearchExpertsTool,
    )

    for name in ("search_experts", "recommend_experts"):
        registry.unregister(name)
    if capability_catalog.count_agent_entries() <= 0:
        return
    registry.register(SearchExpertsTool(capability_catalog=capability_catalog))
    registry.register(RecommendExpertsTool(capability_catalog=capability_catalog))
```

> 幂等只需 unregister 新名：进程只加载一份代码，不存在新旧名共存；**不要把旧名 `search_plugins` 写进 unregister 元组**——源码里出现该字面量会命中 §7 的 grep 验收（同理 `register_subagent_tools` 直接删掉旧名那一项，而不是保留）。

配套删除：`register_subagent_tools` 里不再 import/注册 `SearchPluginsTool`（unregister 元组去掉 `"search_plugins"`，末尾 `registry.register(SearchPluginsTool(...))` 删除），避免旧名残留与新注册点重复。

**两处调用点（都在 `subagent_registry is not None` 之外）**：
- 启动装配 `assembly/workspace/runner_assembly.py`：`capability_catalog` 构造之后（原 `:800 if subagent_registry is not None:` 块**之外**）调用 `register_expert_discovery_tools(tools, capability_catalog=capability_catalog)`。
- 运行时刷新 `runtime/capability_refresh.py:refresh_runner_capabilities`：`deps.capability_catalog = capability_catalog` 之后、`if subagent_registry is not None:` 块**之外**调用同一函数。

| 文件 | 改什么 | 漏改后果 |
|---|---|---|
| `capability_refresh.py`（新增 `register_expert_discovery_tools`；调用点 `refresh_runner_capabilities`） | 决策⑥ 注册函数 + 刷新路径无条件调用（`subagent_registry is not None` 之外） | 工具在刷新后消失；或刷新后仍是旧名 |
| `runner_assembly.py`（`assemble_runner_deps`） | 启动路径无条件调用同一注册函数；import 同步 | 启动时工具不存在（**只改刷新路径不够**，两条路径都装配工具面） |
| `capability_refresh.py` `register_subagent_tools` | 移除 `SearchPluginsTool` import/注册/旧名 unregister | subagent 开启时又把旧名 `search_plugins` 注册回来 → grep 验收红、工具面双份目录工具 |
| `governance.py:45 _UNIVERSAL_TOOLS` | `search_plugins` → `search_experts`，加 `recommend_experts` | skill `allowed_tools` 白名单把工具隐藏 |
| `governance.py:71 _CORE_VISIBLE_TOOLS` | 同上 | `core_visible_only` 下主循环看不到工具 |
| `discovery_runtime.py:25 _EXCLUDED_TOOL_NAMES` | 改名 + 加 `recommend_experts` | `tool_search` 检索出目录/推荐工具自己（重复入口） |
| `expert_mode.py` | **不动**（两工具都不在 `EXPERT_MODE_TOOLS`/`TEAM_LEAD_TOOLS`） | 加了会破坏「已选专家不推荐」；`ExpertToolSurfaceReducer` 会把不在本面集合的内置工具置 `visible_to_llm/callable/searchable=False`（`governance.py:433-500`），所以流程 A 里两工具彻底不可见、不可被 `tool_search` 搜出 |
| `_catalog_builder.py` | 新增 `_EXPERT_DISCOVERY_CRITERIA` / `_EXPERT_DISCOVERY_DELEGATION`；`_EXPERT_DISCOVERY_RULES` 模板化（`{delegation}`）；`_build_expert_discovery` 重写为只收 `tool_summaries` 并条件渲染委派条；:51-70 注释重写（不含旧字面量） | 仍读 `view.by_name[已删技能]` → 段恒为空、判据整段丢失；或模板未填占位 → `KeyError`/输出 `{delegation}` 字面量 |
| `context_preparation.py`（`_build_expert_discovery` 调用） | 改为 `_build_expert_discovery(tool_summaries=tool_summaries)` | 签名不匹配 `TypeError` 或段为空 |
| `system_prompt.py`（§4.6 五处 + spec2 两处） | routes / `packages_section` docstring / 早退集合 / overflow / L4.1 注释 | 只改一处 → `packages_section` 整段消失（模型无包索引）或注释残留旧字面量 |
| `backend/.prismclaw/skills/recommend-experts/` | **删除整目录** | `<skills>` 仍列失效技能；判据两份漂移 |
| `tests/fixtures/discovery_golden.json` | 删 `base-recommend-expert` 用例；`base_skills` 9→8、`runtime_catalog_entries` 228→227；重算 `authoring_asset_sha256` | `test_frozen_asset_tree_has_not_drifted` / `test_every_expected_qid_exists…` 红（基线本已 ERROR，见 §3.3） |
| `benchmarks/expert_recommendation/*.py` | 删 `SKILL_MD`/技能解析，改调新签名 | 脚本 `ImportError`/读不到已删文件 |

### 5.4 卡片事件与前端（链路必须与 `send_event` 帧形状、`runGate` 解耦）

**① schema 模型（不加进 `AgentEvent` union）**
- 新增 `ExpertRecommendEvent`（`schema/content/streaming.py`）：`type: Literal["expert_recommend"] = "expert_recommend"`、`tool_call_id: str`、`candidates: list[dict]`（每项 `{package,name,description,scenarios,kind,reason}`；`model_config = {"extra": "forbid"}`，照 `SubagentProgressItem`）。
- **不加入 `AgentEvent` union**：该事件不是 agent loop 产出（loop 只产出 `ToolCallEnd`，卡片由 web 层 `chat_runner` 从工具结果派生推送）；塞进 union 会污染 loop 事件语义并要求 loop 侧认识一个永不 yield 的类型。它是「服务端 WS 事件模型」，只做独立 pydantic 模型 + 导出。
- `schema/content/__init__.py` 两处登记：`TYPE_CHECKING` 段 `from prismclaw.schema.content.streaming import ExpertRecommendEvent as ExpertRecommendEvent`，以及 `_lazy` 字典 `"ExpertRecommendEvent": ("prismclaw.schema.content.streaming", "ExpertRecommendEvent")`（`_lazy` 在 `__getattr__` 里按名字解析，漏登记 → `from prismclaw.schema.content import ExpertRecommendEvent` 报 `AttributeError`）。

**② WS 常量**：`app/web/protocol/messages.py` 新增 `SERVER_EXPERT_RECOMMEND = "expert.recommend"`（照 `SERVER_TOOL_CLARIFY_REQUEST`）。**只加服务端常量**：不进 `_CLIENT_MESSAGE_MAP`、不加客户端消息类（用户点选走既有 `POST /api/sessions/{id}/expert`，不新增 WS 上行消息）。

**③ 后端推送（`app/web/chat/chat_runner.py`，`ToolCallEnd` 分支）**
- 位置：在 `result_text = _extract_tool_result_text(event)` 与 `is_error = getattr(event.result, "is_error", False)` **求值之后**（现有 `document.patch` 分支在 `result_text` 之前，不能照它的位置插，否则要重复求值）；建议紧接 `is_error = ...` 之后。
- 条件：`tool_name == "recommend_experts" and not is_error and result_text`；`json.loads` 取 `recommended` 列表，非空才推；任何 `ValueError/TypeError` → `logger.warning("web.expert_recommend.parse_failed", exc_info=True)` 并**静默跳过**（主链路不受影响）。
- 载荷（**snake_case，嵌套在 `data` 下**；`send_event` 外层帧是 `{type, conversation_id, seq, ts, data}`，前端读 `msg.data.*`，与 `tool.clarify_request` 一致）：
  ```python
  await send_event(
      state,
      SERVER_EXPERT_RECOMMEND,
      msg.conversation_id,
      {"tool_call_id": event.tool_call_id, "candidates": candidates},
  )
  ```
  `candidates` 直接使用 `recommended` 里的六字段（不再二次投影，避免字段漂移）；前端只读 `package/name/description/kind/reason`（`scenarios` 预留不展示）。
- **不要**从 `web_runtime_proj.tool_calls[].result` 取（那里被截断到 2000 字）；用未截断的 `result_text`。
- 顺序无关性：同一轮若模型两次调用 `recommend_experts`，会推两帧；前端按「后到覆盖」（④），后端不缓存。

**④ 前端类型与 socket 分发**
- `frontend/src/types/chat.ts`：新增
  ```ts
  export interface WSServerExpertRecommend {
    type: 'expert.recommend'
    conversation_id: string
    data: {
      tool_call_id: string
      candidates: ExpertRecommendCandidate[]
    }
  }
  ```
  （`ExpertRecommendCandidate = { package: string; name: string; description?: string; kind?: string; reason?: string; scenarios?: string[] }`），并加入 `WSServerMessage` union（与既有 `WSExpertStateChanged`（`expert.state_changed`）不同事件，不要混用）。
- `frontend/src/hooks/chat/useChatSocket.ts` `dispatchServerMessage` 新增 `case 'expert.recommend':` → `if (convId) chat.setExpertRecommend(convId, { toolCallId: msg.data.tool_call_id, candidates: Array.isArray(msg.data.candidates) ? msg.data.candidates : [] })`。

**⑤ 前端状态（独立于 `clarifyRequest`/`runGate`；现行实现见 §5.5）**
- `stores/chat.ts` `ConvState` 有两块推荐状态：
  - `expertRecommend: { toolCallId: string; candidates: ExpertRecommendCandidate[]; downgradeAt: number } | null` —— 推荐卡片（两段式第一段），`setExpertRecommend` 写入 store 时打 `downgradeAt = Date.now() + EXPERT_CARD_DWELL_MS`（30_000）；
  - `expertHint: ExpertHintCandidate[] | null` —— 输入框上方弱推荐条槽位（两段式第二段 + 输入期推荐共用）：**最后一次非空推荐更新覆盖写入**。
- actions：`setExpertRecommend(convId, { toolCallId, candidates })`（写卡片、**清掉旧 `expertHint`**、起 30s 计时；不再接受 `null`）；`downgradeExpertRecommend(convId, toolCallId)`（带 `toolCallId` 守卫：只降级仍在卡片态且同 id 的卡 → 清卡片、`normalizeRecommendations` 写 `expertHint`）；`setExpertHint(convId, candidates)`（`ensureConv` + LRU，支持 `__draft__` 草稿键；空数组置 null）；`dismissExpertRecommend(convId)`（**唯一清除出口**：卡片与弱条一起清）。
- **不得复用 `clarifyRequest`/`clarifySession`**：`setClarifyRequest` 会把 `runGate` 置 `awaiting_clarification`（阻塞输入、令 `ChatInputBox` 进 `isClarifying` 占满输入区、驱动 `chat.done` 的 `markMsgClarified` 逻辑）。推荐相关 action **不触碰 `runGate`、不置 `isClarifying`、不写 message metadata**。
- 生命周期：**不持久化到存储/消息**（刷新不恢复）；per-conv 天然隔离（切走再切回仍在，跨会话不串台）；**不随新轮开始、轮次收尾、清空输入、发送消息清空**（`initStreaming` / `resetExecutionState` / `clearLive` 均保留两者）；只有三处会变：用户 ×、点选成功（`dismissExpertRecommend`），或下一次非空推荐更新（新 WS 推荐覆盖回卡片重计时；非空 `suggest` 覆写弱条）。关闭不做任何后端调用、不写会话专家态。
- **已选专家即隐藏**：`expertStateKey = conversationId || DRAFT_SESSION_KEY`；`selectedExpertId` 非空时 `mergeHintCandidates` 返回 `[]`（卡片/弱条都不渲染），`ChatArea` 的 effect 调 `dismissExpertRecommend` 清残留与后到的推荐，`useExpertSuggest` 的 `enabled` 加 `!hasSelectedExpert` 不再发起输入期请求。

**⑥ 卡片组件 `frontend/src/components/chat/ExpertRecommendCard.tsx`**
- 数据来源：`expertRecommend.candidates` → `normalizeRecommendations` → `withHintAvatars(…, expertAvatarUrls)`（渲染前按 `/api/experts` 目录回填缺失头像）→ `mergeHintCandidates(selectedExpertId, …)`（已选专家时为空 → 不渲染）；候选形状与弱推荐条共用 `ExpertHintCandidate`（`lib/chat/expertHint.ts`）。
- 每项展示：头像 + `name` + `description` + 可选 `reason`（`reason` 空串/缺失则不渲染该行）；按钮「选用」+ 卡片右上「关闭」。
- 头像：`<img>` 不能带 `Authorization` → 用 `authedUrl(path, token)`（`lib/system-adapter.ts:23`）；无图/坏图回退 `monogram(name)` 首字母块，不阻塞渲染。
- 点选（**必须照 `ChatArea.tsx:700-728 handlePickSuggestion` 的顺序**）：
  1. `if (!isExpertAvailable(package)) { toast(EXPERT_UNAVAILABLE_TEXT, 'error'); return }`；
  2. `const cleaned = await pruneSkillsForExpert(package, skills, skillsLoaded); if (!cleaned) return`（技能目录未加载且有已选技能时它自己 toast 并拒绝）；
  3. `const ok = await selectExpert(package); if (ok) dismiss`（`selectExpert` 失败已内部 toast + `recoverExpertState` 并返回 `false` → **保留卡片**让用户重试）；
  4. 进行中置 `picking` 禁用本卡所有按钮（防连点重复 POST）。
- 不自动选中任何项；**不自动关闭**，但卡片停留 30s 未操作会被 `useExpertRecommendDwell` 调 `downgradeExpertRecommend` **降级为弱推荐条**（不阻塞输入、不放行、不挂起）；用户 × 与点选成功都经 `dismissExpertRecommend` 清卡片与弱条；已选专家后一起消失。

**⑦ 挂载**：`ChatArea.tsx` 作为 `ChatInputBox` children 渲染，均在 `!clarifyFlow.isClarifying && !hasSelectedExpert` 前提下：
- `cardCandidates.length > 0` → `ExpertRecommendCard`（两段式第一段）；
- 否则 → `ExpertHintBar`（两段式第二段 / 输入期推荐共用的弱推荐条，候选来自 `expertHint` 经 `withHintAvatars` + `mergeHintCandidates`）；
- landing 态 `ChatInputBox` children 同样挂 `ExpertHintBar`；
- 同一时刻只渲染一个推荐面（卡片在场时弱条让位）；不得复用 `ClarifyCard` 的 `isClarifying` 占位分支。
**⑧ 时间线**：不隐藏（`classifyOp` 照旧命中 `search`）；卡片独立渲染，与时间线「搜索」行并存（已拍板②）。

---

### 5.5 两段式推荐 UI、持久弱推荐条与输入期推荐（v5.6，2026-12-18 现行实现）

> 本节是当前前端推荐展示 / 状态 / 输入期推荐通道的**唯一现行口径**；与 v5.5 旧条款冲突处（「卡片随新轮失效」「关闭仅隐藏」「不倒计时」「过滤已选那一个后继续展示其余」）**以本节为准**。

**A. 统一展示模型 `frontend/src/lib/chat/expertHint.ts`**
- `ExpertHintCandidate { id; name; description; reason; avatarUrl }`：两路来源（WS 卡片降级 / 输入期 suggest）归一后的唯一形状，`ExpertHintBar` 与 `ExpertRecommendCard` 共用。
- 常量：`EXPERT_CARD_DWELL_MS = 30_000`、`HINT_MAX_CANDIDATES = 3`。
- `normalizeRecommendations(wsCandidates)`：`package → id`、`name || id`、`description/reason` 兜底 `''`、`avatarUrl: ''`；非法/重复丢弃，截 3。
- `withHintAvatars(candidates, avatarUrls)`：渲染前用 `/api/experts` 目录投影（`expertAvatarUrls`）回填缺失头像；候选自带（输入期接口返回）则保留，不修改入参。
- `mergeHintCandidates(selectedExpertId, ...sources)`：**`selectedExpertId` 非空直接返回 `[]`**（已选专家 → 卡片与弱条整体消失；推荐的目的就是让用户选一个专家）；未选时按来源顺序去重、截 3。

**B. 两段式流程（会话内 WS 推荐）**
1. `useChatSocket` 收 `expert.recommend` → `chat.setExpertRecommend(convId, { toolCallId, candidates })`：写 `expertRecommend`（`downgradeAt = now + 30s`），并**清掉旧 `expertHint`**（新推荐覆盖旧弱条）。
2. `ChatArea` 渲染 `ExpertRecommendCard`（`cardCandidates = mergeHintCandidates(selectedExpertId, withHintAvatars(normalizeRecommendations(expertRecommend.candidates), expertAvatarUrls))`）；`useExpertRecommendDwell(expertStateKey)` 在 `downgradeAt` 到点调 `downgradeExpertRecommend(convId, toolCallId)`：清 `expertRecommend`、把归一候选写入 `expertHint`（计时以绝对时刻 `downgradeAt` 为准：切走会话再切回按剩余时间续上；旧 `toolCallId` 的计时信号不降级新卡）。
3. 卡片让位，`ExpertHintBar` 用同一个 `expertHint` 槽渲染弱条。
- **弱条持久语义**：不随发送消息、清空输入、轮次收尾（`clearLive`）、下一轮开始（`resetExecutionState` / `initStreaming`）消失；只有用户 ×、点选成功（`dismissExpertRecommend`）或下一次非空推荐更新覆盖。卡片与弱条同一时刻只显示一个（卡片在场弱条让位）。
- **关闭**：卡片 × 与弱条 × 都调 `dismissExpertHint = dismissExpertRecommend(expertStateKey)`（唯一清除出口，同时清两块状态）；不写会话专家态、不调后端。

**C. 输入期推荐通道（v5.6 新增，独立于会话内推荐）**
- 后端：
  - `engine/services/expert_suggest.py`：`SuggestCatalogEntry`、`build_system_prompt(entries)`（目录压成 `- id | 中文名 | 分类 | 专业定位 | 说明` 行，说明截 60 字）、`parse_expert_ids`（去围栏 + 正则取 JSON，不合法返回 `[]`）、`ExpertSuggestService.suggest(text, entries)`（单次 `LiteLLMClient.complete(temperature=0.0, max_output_tokens=160)` + `asyncio.wait_for(2.5s)`，白名单 + 去重 + 截 3；任何异常 fail-open 返回 `[]`）。
  - 判据：只看任务表面形态四形态（专业判断 / 深入调研 / 特定专业角色 / 多角色协同），**不列业务领域清单**、不写「以下方目录为准」；只输出 JSON `{"experts": [id...]}`，id 逐字取目录（含单专家包 vs 专家团提示）；未命中（查一两个事实 / 改格式 / 写简单文案 / 调代码 / 按既有指令执行 / 普通翻译 / 算术 / 闲聊）返回空数组；不硬凑。
  - `app/web/routers/experts.py` 新增 `POST /api/experts/suggest`：`SuggestExpertsRequest { text }`（`max_length=4000`）→ `SuggestExpertsResponse { experts: [{ id, displayName, profession, avatarUrl }] }`；空文本 / 无 `llm_client` / 目录为空 / 模型失败 → 空候选；**不读写会话状态、不推 WS、不进 agent 主循环**。
- 前端：
  - `lib/chat/expertSuggest.ts`：`SUGGEST_DEBOUNCE_MS = 1000`、`SUGGEST_MAX_TEXT_CHARS = 800`；`suggestTextOf(input)`（`splitMarkers` 只取 `type === 'text'` 段、折叠空白、trim、截 800；只有 chip 无正文 → 空）；`normalizeSuggestions(raw)` → `ExpertHintCandidate[]`（`name = localized(displayName) || id`、`description = localized(profession)`、`reason: ''`、`avatarUrl` 兜底 `''`，去重截 3，非数组安全）。
  - `hooks/chat/useExpertSuggest.ts`：签名 `{ input, enabled, token, hintKey }` 返回 `void`，**不持有本地候选**；1s 防抖 + `AbortController` + 请求序号 + `textRef` + `requestedTextRef`（同文本只请求一次，失败允许重试；`hintKey` 变化时重置）；成功且 seq/text 仍匹配时，仅 `rows.length > 0` 调用 `setExpertHint(hintKey, rows)` **覆盖写弱条**；空结果 / 失败 / 超时 / 文本已变化一律**不碰**弱条。
  - `ChatArea`：`expertStateKey = conversationId || DRAFT_SESSION_KEY`（landing 草稿态同走会话级槽）；`enabled = !clarifyFlow.isClarifying && !hasSelectedExpert`；`hintCandidates = mergeHintCandidates(selectedExpertId, withHintAvatars(expertHint ?? [], expertAvatarUrls))`。
- **共用 UI**：恢复 `components/chat/ExpertHintBar.tsx`（旧弱条形态：`Sparkles` + 「为你推荐」+ 1–3 个胶囊（`authedUrl` 头像 / `monogram` 兜底、`title = description || name`、点选中 `Loader2`）+ 右侧 ×（`aria-label="关闭推荐"`），本地 `picking` 防连点，`onPick` 成功才 `onDismiss`）；删除与它重复的 `ExpertSuggestBar.tsx`。两路来源（卡片降级 / 输入期 suggest）共用该组件与同一个 `expertHint` 槽。

**D. 已选专家 → 不推荐（硬规则）**
- 前端：`selectedExpertId` 非空时 `mergeHintCandidates` 返回空（卡片/弱条均不渲染）；`ChatArea` effect 在已选专家且 `expertRecommend | expertHint` 非空时调 `dismissExpertRecommend`（清残留 + 后到 WS 推荐 + 防 30s 后降级复现）；`useExpertSuggest` 禁用不再发请求。覆盖所有选择入口（点选推荐 / 插件面板 / 草稿带入 / 会话加载 `expert_state`）。
- 后端：`recommend_experts` 不在 `EXPERT_MODE_TOOLS`/`TEAM_LEAD_TOOLS`（`expert_mode.py`），且 `<experts>` 目录在专家会话不渲染（expert-member 省略）→ 专家会话看不到推荐工具与目录（`search_experts` 已删），不会推 `expert.recommend`。

**E. 测试与实测（2026-12-18）**
- 前端：`node --test tests/expert-suggest.test.mjs tests/expert-hint.test.mjs tests/expert-recommend-stage.test.mjs` → 14 passed（模型归一 / 头像回填 / 已选即空 / store 卡片态 30s 计时 / 降级写弱条幂等 / 旧 `toolCallId` 守卫 / 新推荐覆盖回卡片 / 轮次收尾与下一轮开始保留 / 输入期覆盖写与草稿键 / `dismissExpertRecommend` 清两者 / 未知会话安全）；`npx tsc --noEmit -p tsconfig.app.json` 0 错误。
- 后端：`tests/engine/experts/test_expert_suggest.py` 覆盖 parse/prompt 契约/白名单截断/超时异常 fail-open/空文本不调 LLM/接口字段/未知 id 丢弃/无 `llm_client`/坏包跳过/401。
- 端点评测 `benchmarks/expert_recommendation/measure_input_suggest.py`（真实路由 + 真实 `LiteLLMClient` + 真实 39 专家目录，TestClient 走 HTTP）：19 正例 + 7 对照 × 2 次 → trigger / top1 / top3 均 100%，对照误触发 0/7；延迟 avg≈0.31s（p50 0.3–0.5s）；system prompt ≈4.4k 字符。

---

## 6. 实施清单（可勾选）

> **实施裁剪（2026-12-18）**：阶段 A/B/C 中 `SearchExpertsTool`/`search_experts` 相关项（含 B6「`search_experts` 不推」断言、C1 观测信号）已被 PR-3 **反向删除**（最终无查目录工具，目录=内联 `<experts>`，测试落点 `tests/engine/execution/test_experts_section.py`；B6 语义由「非 `recommend_experts` 不推」覆盖，C1 只观测 `recommend_experts`）；`RecommendExpertsTool`、注册解耦（`register_expert_discovery_tools` 只注册 `recommend_experts`）、Prompt 常量与其余项已落地。

### 阶段 A · 目录工具 + 推荐工具 + 注册解耦 + Prompt

- [ ] A1 建分支；留基线：① `git rev-parse --short=8 HEAD`（应为 `e2139184`）；② 两条 grep 基线（命令见 §7，带 `--exclude-dir=__pycache__`）；③ 记录两处基线红（`test_search_plugins.py` 2 failed、`test_discovery_golden.py` 9 errors，§3.3）
- [ ] A2 `discovery.py`：`SearchExpertsTool`（`name="search_experts"`、§4.2 `description`）、`_expert_packages`（去 `id`、按 `package` 排序、复用 `resolve_package_lead_entry`、只读一次 `plugin.json`）；新增 `RecommendExpertsTool`（§4.3 类属性 + schema + 6 条校验含空数组容错/reason 截断/scenarios 回填）
- [ ] A3 **注册解耦**（决策⑥）：`capability_refresh.py` 新增 `register_expert_discovery_tools`（§5.3，unregister 只写两个新名）；`refresh_runner_capabilities` 与 `runner_assembly.assemble_runner_deps` 在 `subagent_registry is not None` **之外**调用；从 `register_subagent_tools` 删除 `SearchPluginsTool` import/unregister/register
- [ ] A4 `governance.py` `_UNIVERSAL_TOOLS`（:45）与 `_CORE_VISIBLE_TOOLS`（:71）加 `search_experts`（替换旧名）与 `recommend_experts`；`discovery_runtime.py:25 _EXCLUDED_TOOL_NAMES` 同名同步
- [ ] A5 `_catalog_builder.py`：新增 `_EXPERT_DISCOVERY_CRITERIA` + `_EXPERT_DISCOVERY_DELEGATION`；`_EXPERT_DISCOVERY_RULES` 改 §4.4 模板全文（`{delegation}`）；`_build_expert_discovery` 重写为只收 `tool_summaries` + 条件渲染委派条；:51-70 注释重写为两层分工（**不含旧技能名/旧工具名字面量**）；:93/:165 注释同步
- [ ] A6 `system_prompt.py` 按 §4.6 五处（routes、`packages_section` docstring/早退集合/overflow、L4.1 注释）；`context_preparation.py` 调用改 `_build_expert_discovery(tool_summaries=tool_summaries)`；`context_preparation.py`/`_prompt_types.py` 注释改名
- [ ] A7 **删除** `backend/.prismclaw/skills/recommend-experts/` 整目录（§4.5 条款去向已对账）；确认 `<skills>` 不再列旧技能名
- [ ] A8 测试与夹具同步（清单见 §3.2 表，**逐文件逐点**）：
  - `test_search_plugins.py`（建议改名 `test_search_experts.py`）：删 `SKILL_PATH`/`_deployed_description`/`_view` 及技能相关 2 测试；发现段 5 测试按 §3.2 重写（`requires_catalog`、`requires_skill_in_scope` 删除改为「无 `search_experts`→空 / 有 `search_experts` 无 `sub_agent`→无委派条 / 两者都有→完整」）；投影改 `package`/去 `id` 并修正基线 2 failed 期望；新增 `RecommendExpertsTool` 单测（白名单丢弃/去重保序/截断 3/全非法/空数组/`reason` 缺省与截断/元数据回填不采信模型）
  - `test_frozen_prompt_contract.py`：`:44`、`:154`（**必须改**，不能含旧字面量）、`:293-300`（两工具都在 `_UNIVERSAL_TOOLS`/`_CORE_VISIBLE_TOOLS`）、`:306-376`（按决策⑥改：`register_subagent_tools` 只断言 `sub_agent`/`subagent_control`，新增 `register_expert_discovery_tools` 测试：enabled=False 与 count=0 分支）、`:425`/`:501`/`:511`
  - 其余 5 文件（`test_source_evidence.py:152`、`test_static_shell_purity.py:26`、`test_skill_progressive_disclosure.py:60/:274`、`test_governance_core_visible.py:157`、`test_budget_orchestrator.py:303`）
  - `tests/fixtures/discovery_golden.json`：删 `base-recommend-expert`（`cases` 49→48、expected_refs 45→44）；`base_skills` 9→8、`runtime_catalog_entries` 228→227；按 `_asset_tree_hash` 口径重算 `authoring_asset_sha256`；**不修** golden 基线 ERROR（§3.3）
- [ ] A9 benchmarks 两脚本同步（仓库根 `benchmarks/expert_recommendation/`）：删 `SKILL_MD`/`parse_skill_frontmatter`/`derive_skill_view`/`RuntimeCatalog` 构造与 `SearchPluginsTool`，改调 `_build_expert_discovery(tool_summaries=(("search_experts", …), …))` 并把脚本文案/字段名里的旧名改掉；历史 `*.json` 不动
- [ ] A10 自检：§7 两条 grep 在排除 `__pycache__` 后为空；`grep -rn "search_experts\|recommend_experts" backend/src | wc -l` 覆盖表里所有文件

### 阶段 B · 卡片唤醒

- [ ] B1 `schema/content/streaming.py` 新增 `ExpertRecommendEvent`（**不进 `AgentEvent` union**）；`schema/content/__init__.py` `TYPE_CHECKING` + `_lazy` 两处登记（§5.4①）
- [ ] B2 `messages.py` 新增 `SERVER_EXPERT_RECOMMEND = "expert.recommend"`（只加服务端常量，不进 `_CLIENT_MESSAGE_MAP`）
- [ ] B3 `chat_runner.py` `ToolCallEnd` 分支：在 `result_text`/`is_error` 求值**之后**插入 `recommend_experts` 分支 → `json.loads` → `recommended` 非空才 `send_event(..., {"tool_call_id":…, "candidates":…})`；解析异常 warning + 静默；不读截断后的 `tool_calls[].result`
- [ ] B4 前端 types + socket + store：`WSServerExpertRecommend` + `WSServerMessage` union；`useChatSocket.ts` `case 'expert.recommend'`；`stores/chat.ts` 独立 `expertRecommend` + `expertHint` 状态（不碰 `runGate`/`clarifyRequest`/`isClarifying`）；生命周期按 **§5.4⑤ / §5.5B**：不持久化但**不随新轮/轮次收尾/切会话清空**；30s 降级弱条；×/点选/新推荐更新才变；已选专家隐藏并清槽
- [ ] B5 `ExpertRecommendCard.tsx` + 挂载 `ChatArea.tsx`（`!isClarifying && !hasSelectedExpert`）：头像走 `withHintAvatars` 目录回填 + `authedUrl`；点选照 `isExpertAvailable → pruneSkillsForExpert → selectExpert`，失败保留卡片、防连点、`toast` 走既有函数；卡片候选为空时挂共用 `ExpertHintBar`（§5.5B/C）
- [ ] B6 后端测试：`ToolCallEnd(recommend_experts)` 推事件、`search_experts` 不推、error 不推、空 `recommended` 不推、非法 JSON 不推、非 `recommend_experts` 不推；payload 断言 `msg.data.tool_call_id`/`candidates` 字段（不含 camelCase）；前端 `./node_modules/.bin/tsc --noEmit -p tsconfig.app.json`（根 `tsc --noEmit` 是 solution 式 tsconfig，空跑假通过）
- [ ] B7 全量回归：`cd backend && /Users/json/miniconda3/envs/pyclaw/bin/python -m pytest --basetemp=.pytest_tmp/phaseB`；**只剩 §3.3 两处基线红**即通过 + `tsc --noEmit` 绿

### 阶段 C · 真链路验收（见 §7）

- [ ] C1 正向标定观测信号（trajectory `pc_trajectory_cell.tool_name` / 日志能看到 `search_experts`、`recommend_experts`）
- [ ] C2 推荐链路走查：专业任务 → 模型自主查目录 → 提交 ≤3 → 卡片出（≤3 项、含 reason）→ 点选 → `header.expert_id` 变；忽略 → 作答不受影响
- [ ] C3 已选专家会话：两个工具均不可见 → 不推荐、不派发别的专家包
- [ ] C4 实测调用率 / 延迟 / token 写进验收记录

### 阶段 D · 两段式 UI + 持久弱条 + 输入期推荐 + 已选专家不推荐（v5.6，2026-12-18 已实施）

- [x] D1 `lib/chat/expertHint.ts`：`ExpertHintCandidate`、`EXPERT_CARD_DWELL_MS=30_000`、`HINT_MAX_CANDIDATES=3`、`normalizeRecommendations`、`withHintAvatars`、`mergeHintCandidates`（已选专家短路 `[]`）
- [x] D2 `stores/chat.ts`：`expertRecommend { toolCallId, candidates, downgradeAt }` + `expertHint`；`setExpertRecommend` / `downgradeExpertRecommend`（toolCallId 守卫）/ `setExpertHint`（ensureConv + LRU，支持 `__draft__`）/ `dismissExpertRecommend`（唯一清除出口）；`clearLive` / `resetExecutionState` / `initStreaming` 均保留推荐；`useExpertRecommendDwell.ts` 30s 绝对时刻计时
- [x] D3 输入期通道：后端 `engine/services/expert_suggest.py` + `routers/experts.py` `POST /api/experts/suggest`；前端 `lib/chat/expertSuggest.ts`（`suggestTextOf` / `normalizeSuggestions` / `SUGGEST_DEBOUNCE_MS=1000`）+ `hooks/chat/useExpertSuggest.ts`（非空覆盖写 `expertHint`，空/失败/超时不碰；`hintKey` 变化重置同文本去重）
- [x] D4 共用 UI：恢复 `ExpertHintBar.tsx`（删除重复的 `ExpertSuggestBar.tsx`）；`ExpertRecommendCard.tsx` 改用 `ExpertHintCandidate`；`ChatArea.tsx` 按 `expertStateKey = conversationId || DRAFT_SESSION_KEY` 接线，landing/normal 均挂弱条，卡片在场弱条让位；已选专家 → 隐藏 + effect 清槽 + 禁用 suggest
- [x] D5 测试与评测：前端 3 个 node 测试 14 passed + `tsc --noEmit -p tsconfig.app.json` 0 错；后端 `test_expert_suggest.py`；`measure_input_suggest.py` 19 正例 / 7 对照 ×2 → 100% / 100% / 100% 与 0% 误触发，avg≈0.31s
- [x] D6 文档：§5.4⑤⑥⑦ 与 §5.5、§7、§9、§10 同步（本节即记录）

---

## 7. 验收标准

| 项 | 通过标准 |
|---|---|
| 三入口各司其职 | 对照内联 `<experts>` 目录（无查目录工具）**不出现卡片**；`recommend_experts` 被调用**出现卡片** |
| 卡片 | 最多 3 项、按模型提交顺序、含名/描述/可选 reason；非折叠 JSON、非文字列表 |
| 卡片状态 | `runGate` 不因卡片改变（无 `awaiting_clarification`）、输入不被阻塞、`ChatInputBox` 不进 `isClarifying` 占位；**不持久化（刷新不恢复），但不随新轮开始 / 轮次收尾 / 清空输入 / 切会话消失**（per-conv 隔离）；卡片 30s 未操作 → 降级弱条；× 与点选成功走 `dismissExpertRecommend` 清卡片与弱条、不调用后端 |
| 点选 | 点击 → `isExpertAvailable` 通过 → `pruneSkillsForExpert` 返回 true → `POST /api/sessions/{id}/expert` 成功、`header.expert_id` 变更、`source=user`；下一轮 expert scope；失败（不可用/技能未加载/请求失败）保留卡片且不残留半应用状态；连点只发一次请求 |
| 忽略 | 当前轮正常完成，无阻塞/跳转；卡片 30s 后降级为弱条（不挂起、不放行、不计数） |
| 两段式推荐 UI | WS `expert.recommend` 到达显示卡片并起 30s 计时；到点未操作 → 卡片清空、归一候选写 `expertHint` 弱条；旧 `toolCallId` 计时信号不降级新卡；新 WS 推荐覆盖旧弱条回到卡片并重新计时 |
| 弱条持久 | 弱条不随发送消息 / 清空输入 / 轮次收尾 / 下一轮开始消失；只由 ×、点选成功或下一次非空推荐更新（卡片降级 / suggest）改变；切换会话隔离、刷新不恢复 |
| 输入期推荐 | 输入停顿 1s → `POST /api/experts/suggest`；非空结果覆盖写同一个 `expertHint` 并共用 `ExpertHintBar`；空结果/失败/超时/清空输入不碰弱条；已选专家时不请求；同文本只请求一次、切会话允许重新请求；后端 fail-open 返回空候选 |
| 不调用不弹 | 模型没调 `recommend_experts` → 无卡片（但输入期 suggest 仍可独立产生弱推荐条） |
| 已选专家 | 两工具不在 `EXPERT_MODE_TOOLS`/`TEAM_LEAD_TOOLS`，且被 `ExpertToolSurfaceReducer` 置不可见/不可调/不可搜 → 不推荐、不委派别的专家包；**前端同规则**：已选专家 → 卡片/弱条整体不显示、`dismissExpertRecommend` 清槽、`useExpertSuggest` 不再请求（覆盖点选/插件面板/草稿带入/会话加载 `expert_state` 全部入口） |
| 白名单 | 模型提交不存在的 `package` → 该条被丢弃；全非法/空数组 → `recommended: []` 不推卡；返回的 `name/description/scenarios/kind` 由后端回填（模型伪造无效）；`reason` 截断 30 字 |
| 失败隔离 | 卡事件解析/WS 异常 → 主链路照常完成（仅 warning 日志） |
| 注册解耦（决策⑥） | `settings.subagent.enabled=False` 时 `recommend_experts` **仍注册**（目录有条目时；`search_experts` 已删），`sub_agent` 不注册；`count_agent_entries()==0` 时 `recommend_experts` 不注册；启动与刷新两条路径都调用 `register_expert_discovery_tools`；`grep "search_plugins" backend/src` 为空 |
| 委派条条件 | `_EXPERT_DISCOVERY_BODY` **单常量恒含委派条**（`sub_agent(agent_name=<专家包名>, task=…)`），门控仅 mode=NONE 且目录非空——**不再按 `sub_agent` 是否在工具面条件渲染**（旧「无 `sub_agent` 则不含委派条」语义已删）；expert-member / expert-lead / subagent → 段不输出 |
| Prompt | `<expert_discovery>` 含判据（四形态词/`包括但不限于`/领域锚点）+ 现行动作句「从 `<experts>` 挑 ≤3 → `recommend_experts`（package 逐字取自 `<experts>`）」及 `凭通用知识`/`未找到专家`；旧短语 `先调用`/`只查不派发`/`不算扩大范围` **已删**（见 §4.1 裁剪注记）；无词表/正则判据；输出中不出现字面量 `{delegation}`（委派条已并入单常量） |
| 技能删除 | `backend/.prismclaw/skills/recommend-experts/` 不存在；`<skills>` 段不含旧技能名；`<expert_discovery>` 不再依赖技能部署即输出 |
| 推荐依托工具 | 推荐候选只经 `recommend_experts` 工具 → 卡片到达用户；未调用时文字里不列举专家（发现段规则）；发现段动作句指向内联 `<experts>` 目录 + `recommend_experts`；委派动作仅在 `sub_agent` 可见时出现 |
| 回归基线 | `test_search_plugins.py` 原 2 failed 已随 A2 修正为绿；`test_discovery_golden.py` 仍 9 errors（§3.3 基线资产缺陷，不算本次引入，验收记录单列） |

**两条结构 grep（必须有 `--exclude-dir=__pycache__`，否则 `.pyc` 恒命中；benchmark 只扫 `.py`，历史 `*.json` 明确不改）**：

```bash
# ① 旧技能名：src / .prismclaw / tests / benchmarks 全部清空（含 json 夹具与 golden）
grep -rln --exclude-dir=__pycache__ --exclude-dir=.git "recommend-experts" \
  backend/src backend/.prismclaw backend/tests benchmarks --include=*.py --include=*.md --include=*.json
# 期望：空输出

# ② 旧工具名：只扫源码/技能/测试/benchmark 脚本（历史 benchmark *.json 是既有测量结果，明确不改）
grep -rln --exclude-dir=__pycache__ --exclude-dir=.git "search_plugins" \
  backend/src backend/.prismclaw backend/tests benchmarks --include=*.py --include=*.md
# 期望：空输出
```

> 委派（流程 B）验收项、能力边界见 spec2 §8。

---

## 8. 风险（如实标注）

**核心风险：模型调用率低，本方案不解决。** 实测（真实 54 工具面 5 样本）模型 **0 次**调用 `search_plugins`。改名/改文案不保证提升调用率；推荐卡片只解决「调用了看不见」，流程 B 重设计只解决「语义混乱 + 口径不清」。真链路验收必须实测，不得用「手动触发工具卡片能出」冒充推荐已醒。若不可用，可选方向（均不许加关键词规则）：继续打磨判据/工具描述文案与工具面位置 / 接受「模型自主、低频生效」——需用户拍板。

| 风险 | 缓解 |
|---|---|
| 两工具 + 治理集合漏配（漏 → 白名单/core_visible 隐藏） | A4 + §7 结构 grep + 全量测试 |
| **注册解耦引入的漏调**：只改刷新路径没改启动路径（或反之）→ 工具在启动后存在、刷新后消失 | A3 明确两处调用点；§7 验收「注册解耦」行 + `test_frozen_prompt_contract.py` 新增 `register_expert_discovery_tools` 测试；启动/刷新各跑一次 |
| 发现段模板未填占位 / 模板内含其它 `{}` → 输出 `{delegation}` 字面量或 `KeyError` | `_EXPERT_DISCOVERY_RULES` 只允许一个占位符；A8 断言产物不含 `{delegation}`；`_build_expert_discovery` 单测覆盖三种工具面 |
| 模型对照 `<experts>` 挑好后不调 `recommend_experts`（挑了不提交） | 发现段规则按意图选择（推荐 or 委派）明确写「查到之后」；验收实测；不在后端加兜底推测 |
| 模型把「委派」当「推荐」或用错工具 | 两个工具描述各自写清边界 + 发现段规则按意图选择（§4.4）；`recommend_experts` 不激活、`sub_agent` 不推卡的结构性边界 |
| 判据从技能文件迁入代码常量：改判据需改代码发版（不再改 SKILL.md 即可生效） | 判据唯一真源 = `_EXPERT_DISCOVERY_CRITERIA`，测试锁四形态/领域锚点；接受此代价 |
| 模型提交编造的 `package` | 白名单丢弃 + 元数据后端回填 |
| `selectExpert` 传错 id | 统一只传 `package`（§3.1） |
| 卡片与时间线「搜索」行并存 | 已拍板②：不隐藏，独立步骤 |
| **卡片被误接进 `clarifyRequest`/`runGate`**（会把会话卡进 `awaiting_clarification`、阻塞输入） | §5.4⑤ 独立 state 与生命周期 + B4 验收项「`runGate` 不因卡片改变」 |
| 点选时旧技能清理/会话专家写入失败留下半状态 | 复用既有 `pruneSkillsForExpert` + `selectExpert`（内部 `recoverExpertState`）；失败保留卡片；点选期间禁用按钮 |
| WS payload 形状错配（camelCase / 未嵌套 `data`）→ 前端收不到卡片 | 照 `tool.clarify_request` 先例：snake_case 且经 `send_event` 嵌套；B6 断言 `msg.data.*` |
| 注释/docstring/benchmark 文案残留旧字面量 → §7 grep 永远红 | §4.7 禁止条款 + A10 自检；历史说明只写进提交信息与本 spec |
| **基线既有红被误判为本次引入**（2 failed + 9 errors） | §3.3 开工前记录、验收单列；A2 修 2 failed，golden 资产缺陷不在本次范围 |

回滚：阶段 A/B 在独立分支，验不过整分支回退。

---

## 9. 明确不做

- 不做独立推荐 Agent（会话内由主 Agent 自主决定是否调 `recommend_experts`）/ preparer gate 段 / `EarlyExit(EXPERT_GATE)` / 30s 放行 / `skip_count`/`opt_out`/`pending_expert_gate`。补充：输入期 `suggest` 是独立单次快判小调用（§5.5C），不属于会话内推荐 Agent；30s 降级弱条是展示计时，不阻塞、不放行。
- 不引入关键词/正则/token 打分/阈值/编辑距离。
- 不改 `_ACTIVATION_SOURCES`、不改 `EXPERT_MODE_TOOLS`、不新增 prompt 文件。
- 不保留/不新建 `recommend-experts` 类技能文件；判据只存 `_EXPERT_DISCOVERY_CRITERIA` 一处，不再进 `<skills>` 索引。
- 不隐藏时间线「搜索」行。
- 不新增 `dispatch_expert` 工具（委派见 spec2）。
- 不把 `ExpertRecommendEvent` 加进 `AgentEvent` union，不让 agent loop 认识/产出卡片事件（web 层派生推送）。
- 不复用 `clarifyRequest`/`clarifySession`/`runGate`/`isClarifying` 承载推荐卡片；推荐状态不写入消息 metadata、不落库、不持久化（但内存槽不随新轮/轮次收尾清空，见 §5.4⑤）。
- 不在已选专家的会话里显示或请求任何推荐（卡片与弱条一起隐藏并清槽）；**不自动关闭弱推荐条**（只由用户 ×、点选成功或下一次非空推荐更新改变）。
- 不在后端对候选排序/打分/补推荐（白名单 + 去重 + 截断 + 元数据回填之外不做任何决策）。
- 不修 `test_discovery_golden.py` 的资产加载缺陷（基线问题，另行处理）。

---

## 10. 审核修订记录（v5.5，2026-12-17；v5.6 现状同步，2026-12-18）

对 v5.4 逐行对照源码/测试/前端后的修订；每条都已在上文落位。

| # | 问题（v5.4 的缺口） | 修订落点 |
|---|---|---|
| P1 | 状态行 HEAD 写 `ca673171`，实际 `e2139184`；§3.3 同 | 头部表、§3.3 |
| P2 | 未写注册门控：两工具在 `register_subagent_tools` 内，被 `subagent.enabled` + `count_agent_entries()` 门控，且两条装配路径只在 `subagent_registry is not None` 时调用 → 关 subagent 推荐整体消失 | 决策⑥、§3.1「注册」行、§5.3（新增 `register_expert_discovery_tools` + 两处调用点） |
| P3 | 发现段规则/工具描述硬写 `sub_agent`，但解耦后可能出现「有目录工具、无 `sub_agent`」 | §4.2 描述括号限定；§4.4 `{delegation}` 模板 + 条件渲染 |
| P4 | 判据动作句只覆盖推荐、漏掉委派通道 | 委派动作收进条件渲染的 `_EXPERT_DISCOVERY_DELEGATION`（不进判据本体）：`sub_agent` 不可见时整段不出现委派字样，避免规则指向不存在的工具；§4.4、§7 |
| P5 | 规则「只查不派发」与下文允许 `sub_agent` 委派字面冲突 | 目录（内联 `<experts>`）只读不派发；委派单列（终态已并入发现段常量） |
| P6 | 注释要求记录旧技能名，与 §7「grep 为空」自相矛盾；且 grep 未排除 `__pycache__`、benchmark 路径写错 | §4.7 禁止条款；§3.2 benchmark 路径改正；§7 两条 grep 重写 |
| P7 | 去 `id` 后未定排序键；基线已有 2 个排序期望失败未说明 | §5.1 排序行；§3.1 测试基线行；§3.3 |
| P8 | 测试改动只笼统写「7 文件 / 2 个测试」，漏 4 个发现段测试、`_view`、`:306-376` 注册测试、`:154` 必须改 | §3.2 逐文件表；§6 A8 |
| P9 | golden 基线 9 errors、写盘副作用、哈希重算口径未写 | §3.1 测试基线行；§3.2 夹具段；§3.3 |
| P10 | `recommend_experts` 校验漏空数组容错、`reason` 截断、`scenarios` 是否进载荷、字段不一致 | §3.1；§4.3 六条校验；§5.4③ 载荷 |
| P11 | 卡片事件塞进 `AgentEvent` union；推送位置写成 `:1400`（在 `result_text`/`is_error` 求值前）；未写 `send_event` 嵌套 `data` 与 snake_case | §5.4①③；§6 B1/B3/B6 |
| P12 | 前端卡片状态未定义；照 `ClarifyCard` 会落进 `runGate`；点选链路漏 `isExpertAvailable`/`pruneSkillsForExpert`/防连点；头像未写 `authedUrl` | §3.1 前端两行；§5.4④⑤⑥⑦；§6 B4/B5 |
| P13 | 缺目录结构约定与 `recommend_experts` 描述硬约束 | `<experts>` 目录行格式（`` `包名` — 中文定位 ``）；§4.1 硬约束段 |
| P14 | `system_prompt.py` 改动表漏 `packages_section` 早退集合（漏改整段消失），且依赖易漂移行号 | §4.6 改「函数 + 定位锚点」表（5 处） |

### v5.6 现状同步（2026-12-18）

| # | 变化 | 落点 |
|---|---|---|
| R1 | 推荐卡片改**两段式**：30s 未操作自动降级为输入框上方弱推荐条（`ExpertHintBar`）；新增 `expertRecommend.downgradeAt`、`downgradeExpertRecommend`、`useExpertRecommendDwell` | 头部表、§1 图、§5.4⑤⑥⑦、§5.5B |
| R2 | 弱条改**持久态**：不随发送/清空输入/轮次收尾/下一轮开始消失；仅 ×、点选成功（`dismissExpertRecommend`）或下一次非空推荐更新覆盖（`setExpertHint` / 新 WS 推荐）；`initStreaming`/`resetExecutionState`/`clearLive` 均保留 | §5.4⑤、§5.5B、§7 卡片状态/忽略/弱条持久、§9 |
| R3 | 新增**输入期推荐通道** `POST /api/experts/suggest`（独立链路：输入停顿 1s 快判 1–3 个专家包、fail-open、不读写会话状态/不推 WS/不进主循环）及前端 `expertSuggest.ts` / `useExpertSuggest.ts`；与卡片降级**共用同一个 `ExpertHintBar` 和同一个 `expertHint` 槽**（删除重复的 `ExpertSuggestBar.tsx`） | 头部表、§1 表与不变量、§5.5C/E、§6 阶段 D |
| R4 | **已选专家即不推荐**：前端 `mergeHintCandidates` 短路空 + effect 清槽 + `useExpertSuggest` 禁用（覆盖点选/插件面板/草稿带入/会话加载）；后端 `EXPERT_MODE_TOOLS` 本就不含两推荐工具 | 头部红线⑤、§1 不变量、§5.4⑤⑥⑦、§5.5D、§7 已选专家 |
| R5 | 旧 v5.5 条款「新轮清卡片 / 卡片自然随下一轮失效 / 关闭仅隐藏 / 不倒计时 / 仅过滤已选那一个后继续展示其余」作废，统一以 §5.5 为准；v4「30s 放行」与现行 30s 展示计时区分 | 头部状态、§2 注、§5.4⑤⑥⑦、§9 |
