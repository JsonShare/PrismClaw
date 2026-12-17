# spec1 · 专家推荐机制（查目录 `search_experts` × 推荐卡片 `recommend_experts`）

> 配套文档：**`spec2_subagent机制.md`**（通道③「委派 `sub_agent`」的完整机制）。
> 本文覆盖通道①查目录、通道②推荐卡片，以及为此服务的 Prompt 四层改法、工具 governance 注册、WS/前端卡片、测试与验收。

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-17（v5.3 拆分版；前身 `专家推荐机制_最终方案与实施清单.md`） |
| 状态 | 方向与设计已定，待执行；**生产代码零改动**；工作区干净（HEAD `ca673171`） |
| 作用域 | spec1 = 通道①目录查询 + 通道②推荐卡片 + Prompt 改动（委派见 spec2） |
| 判定时机 | **不强制、不前置、不独立步骤**：主 Agent（默认模型）在主循环内**自主决定**是否调用 `search_experts` |
| 推荐链路 | 模型挑 ≤3 个 → `recommend_experts` 提交 → 后端机械校验 → **WS 推荐卡片** → 用户点选 `selectExpert(package)` → 会话激活专家 |
| 技能与判据 | **删除 `recommend-experts` 技能**（整目录）；触发判据内联为代码常量 `_EXPERT_DISCOVERY_CRITERIA`（原文逐字平移）；`<expert_discovery>` 由「工具面 + 常量」生成，不再读技能文件；专家推荐依托 `recommend_experts` 工具，系统 prompt 相关处同步调整（见 §4） |
| 红线 | ① 只有用户点选能激活会话专家（`_ACTIVATION_SOURCES == "user"` 不动）；② `search_experts` 只读目录不推卡；③ `recommend_experts` 只推卡不激活 |

---

## 1. 三通道全景（spec1 负责 ① ②，spec2 负责 ③）

```
用户消息（未选专家，scope.kind == "none"）
  ▼
主 Agent 主循环（默认模型）
  ├─ 不需要专家 → 直接作答（零额外成本，无卡片）
  └─ 自主调用 `search_experts()`  ── 查专家包目录（只读，不推卡；返回不含 lead 名）
        │
        ├─ ① 请用户选用专家 → `recommend_experts(candidates=[{package, reason}] ≤3)`
        │        → 后端白名单校验（package ∈ 目录）/去重/截断 3
        │        → ToolCallEnd → 推 WS 事件 `expert.recommend`
        │        → 前端「推荐卡片」（照 ClarifyCard）
        │        → 用户点选 → selectExpert(candidate.package)
        │                 → POST /api/sessions/{id}/expert → header.expert_id 变更（会话激活）
        │        → 用户不点 → 什么都不发生（不挂起/无倒计时/无计数）
        │
        └─ ② 这一步子任务需要专家包来做 → `sub_agent(agent_name=<专家包名>, task=…)`
                 （完整设计见 spec2：后端按包名当次动态构建一次性专家执行体 → dispatch scope → SubAgentExecutor；
                  不写 header、不改父会话状态；交付提交/向用户提问/最终呈现由主代理收口）
```

| 通道 | 归属 | 入口 | 输入 | 是否推卡 | 是否改会话专家 |
|---|---|---|---|---|---|
| 查目录 | spec1 | `search_experts()` 无参 | — | 否 | 否 |
| 推荐 | spec1 | `recommend_experts(candidates 1–3)` | `{package, reason?}` | **是**（唯一推卡路径） | 仅用户点选后 |
| 委派（流程 B） | spec2 | `sub_agent(agent_name=<包名>, task)` | 包名 + 任务 | 否（走子代理进度） | 否（一次性） |

**不变量**：卡片出现**完全由模型是否调用 `recommend_experts` 决定**；专家会话（流程 A）里两个工具都不在工具面（`EXPERT_MODE_TOOLS` 不含）→ 已选专家不推荐、不委派别的专家包。

---

## 2. 已拍板决策（2026-12-17）

| # | 问题 | 结论 |
|---|---|---|
| ① | 卡片候选范围 | **最多 3 个最匹配**。服务端不打分（打分=关键词匹配，违背定调）→ 只能由**模型挑**并回传，后端只做白名单/去重/截断 |
| ② | 是否隐藏时间线原有「搜索」行 | **不隐藏**。时间线那行是独立步骤；`classifyOp` 自动命中 `search` 照旧，两者并存 |
| ③ | 流程 B（模型委派专家包） | **保留，但重新设计**：三通道解耦（委派设计见 spec2） |
| ④ | 流程 B 实现形态 | **动态构建 + 子代理执行体**（详见 spec2） |
| ⑤ | `recommend-experts` 技能 | **删除**（整目录）。判据原文迁入 `_catalog_builder.py` 常量 `_EXPERT_DISCOVERY_CRITERIA`；`_build_expert_discovery` 改为只收 `tool_summaries`、零技能依赖；专家推荐只依托 `recommend_experts` 工具；系统 prompt（routes / packages / subagents / expert_discovery 注释）同步调整（§4） |
| — | 判定/推荐 Agent | v4（独立推荐 Agent）作废：无独立 LLM 调用、无 preparer gate 段、无 `EarlyExit`、无 30s 放行、无 `should_attempt` |

**v4 作废资产（别实现）**：`engine/experts/recommender.py`、`recommend_prompt.py`、`assess_experts`、preparer gate 段、`should_attempt`、`EarlyExit(EXPERT_GATE)`、`gate_release.py`、5s 超时、`skip_count`/`opt_out`/`pending_expert_gate`。
**仍成立的事实**：门控卡片曾实现（`be7a070`）后被 `82ab1aa` 整体删除（真因：卡片渲染链路被删）；旧 `recommendation.py` 是关键词打分不能照搬；恢复补丁对 HEAD `git apply --check` 失败 4 文件、只能当参考。

---

## 3. 现状锚点与全量命中（已核实）

### 3.1 关键事实（推荐/目录链路）

| 能力 | 位置 | 事实 |
|---|---|---|
| 现工具 | `engine/toolkit/registry/discovery.py:386` `class SearchPluginsTool` | `name="search_plugins"`；无参；`execute` → `_expert_candidates` → `{"results":[...]}`；`tool_class="read"`、`pure_read` |
| 候选投影 | 同文件 `_expert_candidates`（:336-383） | 按 owner 聚合 lead；当前返回 `{id(=owner:agent), name, description, scenarios, package(=owner), kind}`；不打分；按 id 排序 |
| 发现段 | `_catalog_builder.py` | `_EXPERT_DISCOVERY_RULES`（:72-80）；`_build_expert_discovery`（:83）；:97 字符串守卫 `"search_plugins" not in {...}`；:101 `by_name.get("recommend-experts")`；:104 `description+rules`；顶部**未 import discovery** |
| 注册 | `runtime/capability_refresh.py:117/124/171` | import + 名称串 + `registry.register(...)` |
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

**源码 9 文件（全改）**：`discovery.py`、`_catalog_builder.py`、`system_prompt.py`（:254/255/329/333/374/375/376/453/467/469/695）、`discovery_runtime.py:25`、`governance.py`（:35/45/71）、`capability_refresh.py`（:117/124/171）、`subagent/tool.py`（:145/153/896）、`context_preparation.py`（:195/276 注释）、`_prompt_types.py`（:28/45 注释）+ `backend/.prismclaw/skills/recommend-experts/SKILL.md`。
> 其中 `system_prompt.py:453/467/469` 与 `subagent/tool.py:145/153/896` 的措辞归属 spec2（subagents 段/`sub_agent` 参数描述），但工具名统一按本文改。

**测试 7 文件**：`test_search_plugins.py`、`test_frozen_prompt_contract.py`（:299-300 治理集合断言；:44/:362/:370/:425/:501）、`test_source_evidence.py:152`、`test_static_shell_purity.py:26`、`test_skill_progressive_disclosure.py`（:60/:274）、`test_governance_core_visible.py:157`、`test_budget_orchestrator.py:303`。
**benchmark 2 脚本**：`benchmarks/expert_recommendation/measure_real_toolset.py`、`measure_trigger_rate.py`（历史 json 不改）。
**流程 B 相关测试（归 spec2）**：`test_delivery_tool_surface.py`、`test_handoff_submission_tool.py`（引用 `build_dispatch_scope`）。
**历史文档不改**：`方案B_逐文件改动方案.md`、`专家推荐机制升级方案.md`、`专家推荐触发机制_测试报告.md`、`.trae/designs/*`。

### 3.3 工作区状态

工作区干净（`git status` 无改动，HEAD `ca673171`）；开工前直接建分支即可，无夹带未提交改动。

---

## 4. Prompt 逐处改法（4 层分工不变，判据不动）

### 4.1 四层分工（2026-12-14 定，别打乱）

| 层 | 位置 | 管什么 | 本次改法 |
|---|---|---|---|
| L1 判据真源 | `recommend-experts/SKILL.md` frontmatter `description` | 触发判据唯一来源（四类任务形态 + 领域锚点），逐字嵌入 `<expert_discovery>` | **不动** |
| L2 工具描述 | `search_experts.description` + 新 `recommend_experts.description` | 每轮 `<tools>` 必读 | **改 / 新增** |
| L3 发现段规则 | `_catalog_builder.py:72` `_EXPERT_DISCOVERY_RULES` | 命中即先查 / 禁令 / **查到之后怎么办** | **重写「查到之后」为二选一（推荐 or 委派）** |
| L4 激活后正文 | `SKILL.md` 正文工作流 | 激活后的步骤，不复述判据 | **改**：查目录 → 提交推荐；规则加两条 |

**测试硬约束（改动必须保留）**：`test_search_plugins.py` 断言 `_EXPERT_DISCOVERY_RULES` 含 `` 先调用 `search_experts` ``、`只查不派发`、`不算扩大范围`、`凭通用知识`、`未找到专家`；工具描述与技能描述同时含四类形态词（`专业判断`/`深入调研`/`特定专业角色`/`多角色协同`），工具描述含 `凭通用知识`；技能 description 不动。

### 4.2 L2 — `search_experts.description`（改后）

```python
description = (
    "列出当前部署的专家包与专家团队目录（当前会话可用）。只读目录：不激活专家、不向用户展示任何内容。"
    "它用于两件事：挑最多 3 个候选用 `recommend_experts` 提交给用户点选，"
    "或挑一个包名交给 `sub_agent` 临时委派子任务（委派不改变当前会话的专家状态）。"
    "任务需要专业判断、深入调研、特定专业角色或多角色协同时先调用它，不要凭通用知识直接作答。"
)
```

### 4.3 L2 新增 — `recommend_experts.description` + schema

```python
class RecommendExpertsTool:
    name = "recommend_experts"
    description = (
        "把挑好的 1–3 个专家包提交为给用户的推荐卡片：系统会把候选渲染成可选卡片，"
        "由用户自行点选决定是否切换专家。`package` 必须逐字取自 `search_experts` 的返回，"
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
                        "package": {"type": "string", "description": "专家包名，逐字取自 search_experts 返回的 package"},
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

`execute` 机械校验（不做任何内容判断）：
1. 每个 `package` 必须命中目录白名单（`_expert_packages` 的 `package` 集合），不命中 → 丢弃该条；
2. 按 `package` 去重、保序、截断 ≤3；
3. `reason` 缺省 → `""`；
4. 返回 `text_result(json.dumps({"recommended": [...]}, ensure_ascii=False))`，每项 `{package, name, description, scenarios, kind, reason}`（元数据一律由后端从目录回填，不采信模型给的 name/description）；
5. 全部非法 → `{"recommended": []}`（不推卡）。

### 4.4 L3 — `_EXPERT_DISCOVERY_RULES` 改后全文

```
命中上述任一类形态时，先调用 `search_experts` 比对专家包目录，再开始作答。
这是「理解」阶段的一部分——先判断这件事该由谁来做，再判断怎么做；只查不派发，不算扩大范围。
不得以「我已经知道怎么做」「先把材料读完再说」为由跳过检索：凭通用知识直接交付专业判断，
是本系统明确拒绝的做法。

未命中（查一两个事实、改格式、调代码、按用户既有指令执行）时直接做，不检索。

查到之后，按你的意图二选一：
- 请用户选用专家：挑最多 3 个最匹配的专家包，调用 `recommend_experts` 提交（package 逐字取自目录）；
  系统会把候选以卡片呈现给用户点选切换，你不需要在回答里罗列候选名单，也不要复述每项描述；
  如要交代，一句话说明建议方向即可（可选）。
- 这一步子任务本身需要专家包来做：调用 `sub_agent(agent_name=<专家包名>, task=…)` 临时委派该专家包执行——
  它不改变当前会话的专家状态，也不代表用户已选用该专家；委派给谁与是否再推荐给用户，由你按任务自行判断。
  临时委派适合让专家包做子任务分析、专业意见或草稿；最终交付提交（审阅/讨论稿）与给用户的呈现由你收口，
  委派子代理不能直接向用户提问或提交交付物——需要这些时优先请用户点选激活专家。
同一候选只说一次；都不合适就静默继续，不要提「未找到专家」。
未调用 `recommend_experts` 时不要在文字里推荐或列举专家：推荐候选只能经由卡片到达用户。
```

### 4.5 L4 — `SKILL.md` 正文（六处）

| 行 | 改为 |
|---|---|
| :19 工作流 2 | 调用 `search_experts`，得到当前部署的专家包目录（`package` / `name` / `description` / `scenarios`）。 |
| :22 工作流 4 | 调用 `recommend_experts` 提交 1–3 个候选：`package` 逐字取自本次 `search_experts` 的返回，不自行拼写、简称或推断；可附一句 `reason`。 |
| :23 工作流 5 | 系统会把候选以卡片呈现给用户供其点选切换；不在回答里罗列候选名单（最多一句话说明建议方向，可选）。 |
| :27 规则 1 | 候选只来自 `search_experts`；不得联网搜索，也不得凭印象编造专家。 |
| 新增规则 | 未调用 `recommend_experts` 时不得在文字里推荐或列举专家——推荐只能经由卡片到达用户。 |
| 新增规则 | 推荐与委派是两件事：推荐是请用户点选切换专家；委派子任务用 `sub_agent(agent_name=<专家包名>)`，不改变当前会话的专家状态。 |

### 4.6 `system_prompt.py` 改动（推荐/目录相关处）

| 行 | 改为 |
|---|---|
| :255 | `` routes.append("专家包用 `search_experts`") `` |
| :329/:333/:695 | 注释/docstring 改名；`:333` 集合 `{"skill_search", "search_experts"}` |
| :374-376 | `elif "search_experts" in tool_name_set:` + 注释保留 + `` …另有 {overflow} 个包，`search_experts` 可一次列全。 `` |

> `:453` 的 docstring、`:467` 的委派句、`:469` 的「名称逐字复制自 …」属 `subagents_section`，归 spec2 §3.4 维护。

### 4.7 禁止

- 不加关键词表、正则、领域词→工具名 if/else、阈值；不写「当用户说 X 时调用」。
- 不新增 `recommend_prompt.py` / 独立推荐 Agent。
- 不改 L1 判据、不改 `_EXPERT_DISCOVERY_RULES` 前两段。

---

## 5. 工具与接口改造（逐文件 + 漏改后果）

### 5.1 `search_experts`（`engine/toolkit/registry/discovery.py`）

| 项 | 现状 | 改为 |
|---|---|---|
| 类名 | `SearchPluginsTool` | `SearchExpertsTool`（不留别名） |
| `name` | `search_plugins` | `search_experts` |
| `description` | §4.2 现状 | §4.2 改后 |
| `parameters` | 无参 | **保持无参** |
| 返回 | `{results:[{id,name,description,scenarios,package,kind}]}` | `{results:[{package,name,description,scenarios,kind}]}`（**去 `id`**） |
| 浅投影函数 | `_expert_candidates` | 改名 `_expert_packages`；不再输出 lead 名；内部复用 spec2 的 `resolve_package_lead_entry` 定位 lead |
| 权限/分类 | `read`/`pure_read`/`side_effect=False` | **不动** |

**去 `id` 的理由**：`id` 是 lead canonical 名（`pkg:lead`），本就是为派发生成；模型看到的、卡片显示的、`selectExpert` 收的、`sub_agent` 填的对外统一用包名 `package`，lead 名退回内部实现。

### 5.2 `recommend_experts`（新增，放 `discovery.py` 或同包新文件）

- 类与 schema 见 §4.3；`execute` 见 §4.3 校验规则。
- 注册：`capability_refresh.py` import + `registry.register(RecommendExpertsTool(capability_catalog=…))`。
- 治理：`governance.py` `_UNIVERSAL_TOOLS` 与 `_CORE_VISIBLE_TOOLS` 同时加 `"recommend_experts"`；`discovery_runtime.py` `_EXCLUDED_TOOL_NAMES` 加 `"recommend_experts"`。
- **不加入** `EXPERT_MODE_TOOLS`。

### 5.3 注册与治理联动总表（漏改后果）

| 文件 | 改什么 | 漏改后果 |
|---|---|---|
| `capability_refresh.py:117/124/171` | import + 名称串 + `registry.register` | 工具不存在 |
| `governance.py:45 _UNIVERSAL_TOOLS` | 把 `search_plugins` 改 `search_experts`，加 `recommend_experts` | 白名单隐藏工具 |
| `governance.py:71 _CORE_VISIBLE_TOOLS` | 同上 | 主循环 core_visible 隐藏工具 |
| `discovery_runtime.py:25 _EXCLUDED_TOOL_NAMES` | 改名 + 加 `recommend_experts` | `tool_search` 检索出目录工具自己 |
| `expert_mode.py` | **不动**（两工具都不在 `EXPERT_MODE_TOOLS`） | 加了会破坏「已选专家不推荐」 |

### 5.4 卡片事件与前端

| 项 | 做法 |
|---|---|
| schema | `schema/content/streaming.py` 新增 `ExpertRecommendEvent`（建议字段 `candidates: list[{package,name,description,kind,reason}]`），加入 `AgentEvent` union；`schema/content/__init__.py` 两处登记（`TYPE_CHECKING` + `_lazy`） |
| WS 常量 | `app/web/protocol/messages.py` 新增 `SERVER_EXPERT_RECOMMEND = "expert.recommend"`（照 :111） |
| 推送 | `chat_runner.py:1400` `ToolCallEnd` 分支：`tool_name == "recommend_experts"` 且非 error → 解析 `_extract_tool_result_text(event)` 的 `{"recommended":[...]}` → 非空才 `send_event(...)`；解析失败/try-except 静默 + warning |
| 前端卡片 | `ExpertRecommendCard.tsx`（照 `ClarifyCard`）+ 状态 hook（照 `useClarifyFlow`）；每项：名/描述/reason（可选）/头像（按 `package` 调 `/api/experts/{package}/avatar`）；点选 `selectExpert(candidate.package)`；关闭仅隐藏卡片不写状态 |
| 挂载 | `ChatArea.tsx`（照 `ClarifyCard` 挂载点 :1492） |
| 时间线 | 不隐藏（`classifyOp` 照旧）；卡片独立渲染 |

---

## 6. 实施清单（可勾选）

### 阶段 A · 目录工具 + 推荐工具 + Prompt

- [ ] A1 建分支；`grep -rln "search_plugins" backend/src backend/.prismclaw backend/tests benchmarks/*.py` 留基线
- [ ] A2 `discovery.py`：`SearchExpertsTool`、`name="search_experts"`、`description`（§4.2）、`_expert_packages` 去 `id`（§5.1）；新增 `RecommendExpertsTool`（§4.3 文案与 schema/校验）
- [ ] A3 `capability_refresh.py`：改名 + 注册 `RecommendExpertsTool`
- [ ] A4 `governance.py:45/:71` 加 `search_experts`（改名）与 `recommend_experts`；`discovery_runtime.py:25` 同名同步
- [ ] A5 `_catalog_builder.py`：`_EXPERT_DISCOVERY_RULES` 换 §4.4 全文；:97 守卫改名；注释 :93/:165 同步
- [ ] A6 `system_prompt.py` 推荐/目录相关处（§4.6：:255、:329/:333/:695、:374-376）；`context_preparation.py`/`_prompt_types.py` 注释
- [ ] A7 `SKILL.md`：§4.5 六处
- [ ] A8 测试同步：`test_search_plugins.py`（import/断言词/投影去 id/`tool_summaries` 改名）、`test_frozen_prompt_contract.py:299-300` 与 :44/:362/:370/:425/:501、`test_skill_progressive_disclosure.py:274` 等 7 文件；补 `recommend_experts` 单测（白名单/去重/截断 3/全非法/元数据回填/`reason` 缺省）
- [ ] A9 benchmarks 2 脚本同步；历史 json 不动

### 阶段 B · 卡片唤醒

- [ ] B1 `schema/content/streaming.py` 新事件 + union + `schema/content/__init__.py` 两处登记（§5.4）
- [ ] B2 `messages.py` 新常量 `SERVER_EXPERT_RECOMMEND`
- [ ] B3 `chat_runner.py:1400` 分支：`recommend_experts` → 解析 `recommended` → 非空推送；失败静默
- [ ] B4 前端 `ExpertRecommendCard.tsx` + hook + 挂载 `ChatArea.tsx`；点选 `selectExpert(package)`
- [ ] B5 后端测试：`ToolCallEnd(recommend_experts)` 推事件、`search_experts` 不推、error 不推、空 `recommended` 不推、非法 JSON 不推；前端 `tsc --noEmit`
- [ ] B6 全量回归：`cd backend && /Users/json/miniconda3/envs/pyclaw/bin/python -m pytest --basetemp=.pytest_tmp/phaseB` 全绿 + `tsc --noEmit` 绿

### 阶段 C · 真链路验收（见 §7）

- [ ] C1 正向标定观测信号（trajectory `pc_trajectory_cell.tool_name` / 日志能看到 `search_experts`、`recommend_experts`）
- [ ] C2 推荐链路走查：专业任务 → 模型自主查目录 → 提交 ≤3 → 卡片出（≤3 项、含 reason）→ 点选 → `header.expert_id` 变；忽略 → 作答不受影响
- [ ] C3 已选专家会话：两个工具均不可见 → 不推荐、不派发别的专家包
- [ ] C4 实测调用率 / 延迟 / token 写进验收记录

---

## 7. 验收标准

| 项 | 通过标准 |
|---|---|
| 三通道各司其职 | `search_experts` 被调用**不出现卡片**；`recommend_experts` 被调用**出现卡片** |
| 卡片 | 最多 3 项、按模型提交顺序、含名/描述/可选 reason；非折叠 JSON、非文字列表 |
| 点选 | `POST /api/sessions/{id}/expert` 成功，`header.expert_id` 变更，`source=user`；下一轮 expert scope |
| 忽略 | 当前轮正常完成，无阻塞/倒计时/跳转 |
| 不调用不弹 | 模型没调 `recommend_experts` → 无卡片 |
| 已选专家 | `EXPERT_MODE_TOOLS` 不含两工具 → 不推荐、不委派别的专家包 |
| 白名单 | 模型提交不存在的 `package` → 该条被丢弃；全非法 → `recommended: []` 不推卡 |
| 失败隔离 | 卡事件解析/WS 异常 → 主链路照常完成 |
| Prompt | `<expert_discovery>` 含 `先调用`/`只查不派发`/`不算扩大范围`/`凭通用知识`/`未找到专家`；工具与技能描述四形态词仍在；无词表/正则判据 |
| 结构 | `grep -rln "search_plugins" backend/src backend/.prismclaw backend/tests benchmarks/*.py` 为空 |

> 委派（流程 B）验收项、能力边界见 spec2 §8。

---

## 8. 风险（如实标注）

**核心风险：模型调用率低，本方案不解决。** 实测（真实 54 工具面 5 样本）模型 **0 次**调用 `search_plugins`。改名/改文案不保证提升调用率；推荐卡片只解决「调用了看不见」，流程 B 重设计只解决「语义混乱 + 口径不清」。真链路验收必须实测，不得用「手动触发工具卡片能出」冒充推荐已醒。若不可用，可选方向（均不许加关键词规则）：继续打磨 L1/L2 文案与工具面位置 / 接受「模型自主、低频生效」——需用户拍板。

| 风险 | 缓解 |
|---|---|
| 两工具 + 治理集合漏配（漏 → 白名单/core_visible 隐藏） | A4 + §7 结构 grep + 全量测试 |
| 模型调 `search_experts` 后不调 `recommend_experts`（查了不提交） | L3 二选一明确写「查到之后」；验收实测；不在后端加兜底推测 |
| 模型把「委派」当「推荐」或用错工具 | L2 两个工具描述各自写清边界 + L3 二选一 + SKILL.md 新规则 |
| 模型提交编造的 `package` | 白名单丢弃 + 元数据后端回填 |
| `selectExpert` 传错 id | 统一只传 `package`（§3.1） |
| 卡片与时间线「搜索」行并存 | 已拍板②：不隐藏，独立步骤 |

回滚：阶段 A/B 在独立分支，验不过整分支回退。

---

## 9. 明确不做

- 不做独立推荐 Agent / 独立 LLM 调用 / preparer gate 段 / `EarlyExit(EXPERT_GATE)` / 30s 放行 / `skip_count`/`opt_out`/`pending_expert_gate`。
- 不引入关键词/正则/token 打分/阈值/编辑距离。
- 不改 `_ACTIVATION_SOURCES`、不改 `EXPERT_MODE_TOOLS`、不新增 prompt 文件。
- 不隐藏时间线「搜索」行。
- 不新增 `dispatch_expert` 工具（委派见 spec2）。
