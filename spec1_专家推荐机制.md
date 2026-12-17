# spec1 · 专家推荐机制（查目录 `search_experts` × 推荐卡片 `recommend_experts`）

> 配套文档：**`spec2_subagent机制.md`**（通道③「委派 `sub_agent`」的完整机制）。
> 本文覆盖通道①查目录、通道②推荐卡片，以及为此服务的 Prompt 改法（删技能 + 判据内联常量 + 工具描述）、工具 governance 注册、WS/前端卡片、测试与验收。

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-17（v5.3 拆分版 → v5.4 决策⑤：删除 `recommend-experts` 技能、判据内联、推荐依托 `recommend_experts` 工具） |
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
| 发现段（现状） | `_catalog_builder.py:51-104` | `_EXPERT_DISCOVERY_RULES`（:72-80）；`_build_expert_discovery(capability_catalog=, view=, tool_summaries=)`（:83-104）；:97 字符守卫 `"search_plugins" not in {...}`；:101 `view.surface.by_name.get("recommend-experts")`；:104 渲染 `` `recommend-experts`：{description}\n\n{rules} ``；顶部**未 import discovery** |
| 判据来源（现状） | `backend/.prismclaw/skills/recommend-experts/SKILL.md`（32 行） | frontmatter `description` = 原 L1 判据唯一真源（四类任务形态 + 领域锚点 + `包括但不限于`），被 `_build_expert_discovery` 逐字嵌入 `<expert_discovery>`；正文 = 工作流/规则（仅 `activate_skill` 后可见，含已作废的「跳过/超时/取消」门控条款 :31）；技能名 `recommend-experts` 还出现在 `<skills>` 项目技能索引（`skills_section`，来源 `view.surface.by_owner[None]`）；**本次删除整文件** |
| 发现段调用点 | `context_preparation.py:308-312`；`_prompt_types.py:63-64` | `expert_discovery=_build_expert_discovery(capability_catalog=, view=skill_view, tool_summaries=)`；删技能后签名只收 `tool_summaries` |
| 技能删除连带依赖 | `tests/fixtures/discovery_golden.json`、`test_discovery_golden.py`、`test_search_plugins.py:264-324`、2 个 benchmark `SKILL_MD` | golden：`authoring_catalog.base_skills` 9→8、`runtime_catalog_entries` 228→227、重算 `authoring_asset_sha256`、删 `base-recommend-expert` 用例（49→48 例、expected 45→44，仍满足 `>=30`）；`test_search_plugins.py` 删 `SKILL_PATH`/`_deployed_description` 两处技能文件断言；benchmark 不再读 `SKILL.md` |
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

**源码 9 文件（全改）**：`discovery.py`、`_catalog_builder.py`（含 `_build_expert_discovery` 重写 + 注释 :51-70）、`system_prompt.py`（:254/255/329/333/374/375/376/453/467/469/693/695）、`discovery_runtime.py:25`、`governance.py`（:35/45/71）、`capability_refresh.py`（:117/124/171）、`subagent/tool.py`（:145/153/896）、`context_preparation.py`（:195/276 注释 + :308-312 调用）、`_prompt_types.py`（:28/45 注释 + :63 注释）。
**删除 1 目录**：`backend/.prismclaw/skills/recommend-experts/`（整目录，仅 `SKILL.md` 32 行）。
> 其中 `system_prompt.py:453/467/469` 与 `subagent/tool.py:145/153/896` 的措辞归属 spec2（subagents 段/`sub_agent` 参数描述），但工具名统一按本文改。

**测试 7 文件**：`test_search_plugins.py`（删 `SKILL_PATH`/`_deployed_description` 与依赖它们的两个测试；发现段测试改新签名 + 断言 `_EXPERT_DISCOVERY_CRITERIA`）、`test_frozen_prompt_contract.py`（:299-300 治理集合断言；:44/:362/:370/:425/:501；:154 占位 `<recommend-experts>…</recommend-experts>` 可顺手改）、`test_source_evidence.py:152`、`test_static_shell_purity.py:26`、`test_skill_progressive_disclosure.py`（:60/:274）、`test_governance_core_visible.py:157`、`test_budget_orchestrator.py:303`。
**夹具 1 文件**：`tests/fixtures/discovery_golden.json`（删 `base-recommend-expert` 用例；`authoring_catalog.base_skills` 9→8、`runtime_catalog_entries` 228→227；重算 `authoring_asset_sha256`；`test_discovery_golden.py` 无需改逻辑）。
**benchmark 2 脚本**：`benchmarks/expert_recommendation/measure_real_toolset.py`、`measure_trigger_rate.py`（删 `SKILL_MD` 与 `parse_skill_frontmatter`/`derive_skill_view`/`RuntimeCatalog` 构造，直接调 `_build_expert_discovery(tool_summaries=…)`；历史 json 不改）。
**流程 B 相关测试（归 spec2）**：`test_delivery_tool_surface.py`、`test_handoff_submission_tool.py`（引用 `build_dispatch_scope`）。
**历史文档不改**：`方案B_逐文件改动方案.md`、`专家推荐机制升级方案.md`、`专家推荐触发机制_测试报告.md`、`.trae/designs/*`。

### 3.3 工作区状态

工作区干净（`git status` 无改动，HEAD `ca673171`）；开工前直接建分支即可，无夹带未提交改动。

---

## 4. Prompt 逐处改法（删除技能 · 判据内联常量 · 推荐依托 `recommend_experts` 工具）

### 4.1 分工（技能删除后：判据一处 + 动作规则一处 + 工具描述）

| 层 | 位置 | 管什么 |
|---|---|---|
| 判据真源（唯一） | `_catalog_builder.py` 新常量 `_EXPERT_DISCOVERY_CRITERIA` | 触发判据（四类任务形态 + 领域锚点 + `包括但不限于`），**原文逐字平移自被删的 `recommend-experts/SKILL.md` frontmatter `description`**，只把动作句挂到两个工具上（先用 `search_experts` 查找、再用 `recommend_experts` 推荐给用户点选）；渲染进 `<expert_discovery>`，全仓库只此一份 |
| 动作规则 | 同文件 `_EXPERT_DISCOVERY_RULES` | 命中即先查 / 违反方式 / **查到之后二选一（推荐 or 委派）** |
| 工具描述 | `search_experts.description` + 新 `recommend_experts.description` | 每轮 `<tools>` 必读；不重复判据，只给骨架 + 动作 + 边界 |

- 原 SKILL.md 正文（旧称 L4）随技能删除消失；其中仍成立的条款全部已落在工具描述或动作规则里（逐条对账见 §4.5），**不新建替代技能文件**。
- 技能 description 原样进 `<skills>` 索引的用途一并消失（`recommend-experts` 不再作为可检索/可激活技能出现）。
- **测试硬约束（改动必须保留）**：`_EXPERT_DISCOVERY_CRITERIA` 含四类形态词（`专业判断`/`深入调研`/`专业角色`/`多角色协同`）、`包括但不限于`、≥5 个领域锚点顿号、不含旧后果型判据（`后果`/`规范`/`核验`）；`_EXPERT_DISCOVERY_RULES` 含 `` 先调用 `search_experts` ``、`只查不派发`、`不算扩大范围`、`凭通用知识`、`未找到专家`，不含 `后果：`/`规范：`/`核验：`/`纯查询`；工具描述含四形态词 + `凭通用知识`，不含 `后果型`/`按规范`/`需核验`。

### 4.2 工具描述 — `search_experts.description`（改后）

```python
description = (
    "列出当前部署的专家包与专家团队目录（当前会话可用）。只读目录：不激活专家、不向用户展示任何内容。"
    "它用于两件事：挑最多 3 个候选用 `recommend_experts` 提交给用户点选，"
    "或挑一个包名交给 `sub_agent` 临时委派子任务（委派不改变当前会话的专家状态）。"
    "任务需要专业判断、深入调研、特定专业角色或多角色协同时先调用它，不要凭通用知识直接作答。"
)
```

### 4.3 新增工具 — `recommend_experts.description` + schema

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

### 4.4 发现段常量全文 + `_build_expert_discovery` 新实现

**新增 `_EXPERT_DISCOVERY_CRITERIA`**（判据唯一真源；原文取自被删的 `SKILL.md` frontmatter `description`，仅动作句挂上两个工具）：

```python
_EXPERT_DISCOVERY_CRITERIA = (
    "当任务需要专业判断、深入调研、特定专业角色或多角色协同，且当前会话未选定专家时，"
    "先用 `search_experts` 查找能承担该任务的专家包或专家团队，"
    "再用 `recommend_experts` 把选中的候选推荐给用户点选。"
    "判断依据是任务的表面形态，不是对产出重要性的评估。这类任务包括但不限于："
    "投资与金融、法律与合规、医疗与诊断、财务与审计、市场与内容、数据分析、"
    "招聘与人事、教育、工程与架构。"
)
```

**`_EXPERT_DISCOVERY_RULES` 改后全文**：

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

**`_build_expert_discovery`（重写，去掉技能/目录依赖）**：

```python
def _build_expert_discovery(*, tool_summaries: Sequence[tuple[str, str]]) -> str:
    """专家发现入口的常驻文本：判据常量（唯一真源）+ 动作规则。
    流程 A 工具面无 search_experts，返回空串，段不输出。"""
    if "search_experts" not in {name for name, _desc in tool_summaries}:
        return ""
    return f"{_EXPERT_DISCOVERY_CRITERIA}\n\n{_EXPERT_DISCOVERY_RULES}"
```

- 不再读 `view.surface.by_name["recommend-experts"]`、不再要求 `capability_catalog is not None`、不再有「技能未落地 → 段消失」分支；`<expert_discovery>` 渲染为 `<expert_discovery>\n{判据}\n\n{规则}\n</expert_discovery>`。
- `_catalog_builder.py:51-70` 顶部注释重写为两层分工（判据常量 + 动作规则），记录删除技能的原因：技能名 `recommend-experts` 与新工具 `recommend_experts` 撞名；正文含已作废的「跳过/超时/取消」门控条款；判据放在数据文件却只有代码一处消费。
- 调用点 `context_preparation.py:308-312` 改为 `expert_discovery=_build_expert_discovery(tool_summaries=tool_summaries)`；`_prompt_types.py:63` 注释改「专家发现入口的常驻文本（判据常量 + 动作规则，依赖 `search_experts` 工具面）；只进 frozen 段」。
- 守卫只判 `search_experts` 是否在工具面（`search_experts` 与 `recommend_experts` 同属治理集合同增同删，§5.3；流程 A 的 `EXPERT_MODE_TOOLS` 两者都不含 → 段不输出）。

### 4.5 技能删除 — `recommend-experts/SKILL.md` 整目录删除

删除：`backend/.prismclaw/skills/recommend-experts/`（整目录，仅 `SKILL.md` 32 行）。

原 SKILL.md 条款去向（删前逐条对账，不留孤儿规则、不留两处口径）：

| 原 SKILL.md 条款 | 删除后落点 |
|---|---|
| frontmatter `description` 判据 | §4.4 `_EXPERT_DISCOVERY_CRITERIA`（原文逐字平移，仅动作句挂两个工具） |
| 工作流 2「调用 `search_plugins` 得到目录」 | `search_experts.description`（§4.2）+ `_EXPERT_DISCOVERY_RULES` |
| 工作流 3「难分高下时最多留三项」 | `recommend_experts` schema `maxItems: 3` + `_EXPERT_DISCOVERY_RULES` |
| 工作流 4「名称与 `id` 逐字取自返回」 | `recommend_experts.description`「`package` 必须逐字取自 `search_experts` 的返回」+ 发现段规则 |
| 工作流 5「向用户说明推荐哪个、为何匹配」 | 由卡片取代：`recommend_experts.description` + 发现段规则「不要罗列候选名单；如要交代一句话说明建议方向」 |
| 规则「候选只来自 search；不得联网搜索/编造」 | 发现段规则「package 逐字取自目录」+ `recommend_experts.description`「不要编造」 |
| 规则「一次响应最多推荐一次；同一候选只推荐一次」 | 发现段规则「同一候选只说一次」 |
| 规则「不得静默启用 / 不得替用户替换当前专家」 | 结构性保证：`recommend_experts` 不激活，只有用户点选才 `selectExpert` |
| 规则「检索为空/都不匹配静默继续，不提没找到专家」 | 发现段规则「都不合适就静默继续，不要提「未找到专家」」 |
| 规则「未采用时按其原方式继续，不重复劝说」 | 结构性保证：不点选什么都不发生（无倒计时/无计数） |
| 规则「用户跳过、超时或取消后不再推荐同一批」 | **废弃**（v3/v4 门控残留，当前设计不挂起、无倒计时） |

连带效果：`<skills>` 项目技能索引（`skills_section`，来源 `view.surface.by_owner[None]`）不再出现 `recommend-experts`；`_skill_view_fingerprint` 变化 → shell 缓存自动重建。

### 4.6 `system_prompt.py` 改动（推荐/目录相关处）

| 行 | 改为 |
|---|---|
| :254-255 | `` routes.append("专家包用 `search_experts`，推荐候选用 `recommend_experts`") ``（推荐依托工具的路由提示） |
| :329-333 | docstring 改「专家包由 `search_experts` 列出」；`:333` 集合 `{"skill_search", "search_experts"}` |
| :374-376 | `elif "search_experts" in tool_name_set:` + 注释保留 + `` …另有 {overflow} 个包，`search_experts` 可一次列全。 `` |
| :693-696 | 注释改「L4.1 专家发现入口：判据常量 + 动作规则常驻（不依赖技能文件）；内容为空（流程 A 工具面无 `search_experts`）时该段自动消失」 |
| :695 | 注释里的 `search_plugins` 改名 |

> `:453` 的 docstring、`:467` 的委派句、`:469` 的「名称逐字复制自 …」属 `subagents_section`，归 spec2 §3.4 维护；`_prompt_types.py:63` 注释见 §4.4。

### 4.7 禁止

- 不加关键词表、正则、领域词→工具名 if/else、阈值；不写「当用户说 X 时调用」。
- 不新增 `recommend_prompt.py` / 独立推荐 Agent。
- 不改判据内容（四类形态 / 领域锚点 / `包括但不限于`）——只迁移载体；不改 `_EXPERT_DISCOVERY_RULES` 前两段。
- 不新建替代技能文件；判据只在 `_EXPERT_DISCOVERY_CRITERIA` 一处。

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
| `_catalog_builder.py` | 新增 `_EXPERT_DISCOVERY_CRITERIA`；`_build_expert_discovery` 重写为只收 `tool_summaries`；:51-70 注释重写 | 仍读 `view.by_name["recommend-experts"]` → 技能已删 → `<expert_discovery>` 恒为空，判据整段丢失 |
| `context_preparation.py:308-312` | 调用改 `_build_expert_discovery(tool_summaries=tool_summaries)` | 签名不匹配 `TypeError` 或段为空 |
| `backend/.prismclaw/skills/recommend-experts/` | **删除整目录** | `<skills>` 仍列失效技能；判据两份漂移 |
| `tests/fixtures/discovery_golden.json` | 删 `base-recommend-expert` 用例；`base_skills` 9→8、`runtime_catalog_entries` 228→227；重算 `authoring_asset_sha256` | `test_frozen_asset_tree_has_not_drifted` / `test_every_expected_qid_exists…` 红 |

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
- [ ] A5 `_catalog_builder.py`：新增 `_EXPERT_DISCOVERY_CRITERIA`；`_EXPERT_DISCOVERY_RULES` 换 §4.4 全文；`_build_expert_discovery` 重写为只收 `tool_summaries`；:97 守卫改 `search_experts`；:51-70 注释重写为两层分工；:93/:165 注释同步
- [ ] A6 `system_prompt.py` 推荐/目录相关处（§4.6：:254-255、:329-333、:374-376、:693-696）；`context_preparation.py:308-312` 调用改新签名；`context_preparation.py`/`_prompt_types.py` 注释
- [ ] A7 **删除** `backend/.prismclaw/skills/recommend-experts/` 整目录（§4.5 条款去向已对账）；确认 `<skills>` 不再列 `recommend-experts`
- [ ] A8 测试与夹具同步：`test_search_plugins.py`（import/断言词/投影去 id/删 `SKILL_PATH`+`_deployed_description`+依赖它们的 2 个测试/发现段测试改新签名并断言 `_EXPERT_DISCOVERY_CRITERIA`）、`test_frozen_prompt_contract.py:299-300` 与 :44/:362/:370/:425/:501、`test_skill_progressive_disclosure.py:274` 等 7 文件；`tests/fixtures/discovery_golden.json`（删 `base-recommend-expert`；`base_skills` 9→8、`runtime_catalog_entries` 228→227；重算 `authoring_asset_sha256`）；补 `recommend_experts` 单测（白名单/去重/截断 3/全非法/元数据回填/`reason` 缺省）
- [ ] A9 benchmarks 2 脚本同步（删 `SKILL_MD`/`parse_skill_frontmatter`，直接调 `_build_expert_discovery(tool_summaries=…)`）；历史 json 不动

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
| Prompt | `<expert_discovery>` 含判据（四形态词/`包括但不限于`/领域锚点）+ `先调用`/`只查不派发`/`不算扩大范围`/`凭通用知识`/`未找到专家`；工具描述四形态词 + `凭通用知识` 仍在；无词表/正则判据 |
| 技能删除 | `backend/.prismclaw/skills/recommend-experts/` 不存在；`<skills>` 段不含 `recommend-experts`；`<expert_discovery>` 不再依赖技能部署即输出；`grep -rln "recommend-experts" backend/src backend/.prismclaw backend/tests benchmarks` 为空（历史 `.trae/` 设计稿不改） |
| 推荐依托工具 | 推荐候选只经 `recommend_experts` 工具 → 卡片到达用户；未调用时文字里不列举专家（发现段规则）；`_EXPERT_DISCOVERY_CRITERIA` 动作句指向 `search_experts` + `recommend_experts` |
| 结构 | `grep -rln "search_plugins" backend/src backend/.prismclaw backend/tests benchmarks/*.py` 为空 |

> 委派（流程 B）验收项、能力边界见 spec2 §8。

---

## 8. 风险（如实标注）

**核心风险：模型调用率低，本方案不解决。** 实测（真实 54 工具面 5 样本）模型 **0 次**调用 `search_plugins`。改名/改文案不保证提升调用率；推荐卡片只解决「调用了看不见」，流程 B 重设计只解决「语义混乱 + 口径不清」。真链路验收必须实测，不得用「手动触发工具卡片能出」冒充推荐已醒。若不可用，可选方向（均不许加关键词规则）：继续打磨判据/工具描述文案与工具面位置 / 接受「模型自主、低频生效」——需用户拍板。

| 风险 | 缓解 |
|---|---|
| 两工具 + 治理集合漏配（漏 → 白名单/core_visible 隐藏） | A4 + §7 结构 grep + 全量测试 |
| 模型调 `search_experts` 后不调 `recommend_experts`（查了不提交） | 发现段规则二选一明确写「查到之后」；验收实测；不在后端加兜底推测 |
| 模型把「委派」当「推荐」或用错工具 | 两个工具描述各自写清边界 + 发现段规则二选一（§4.4） |
| 判据从技能文件迁入代码常量：改判据需改代码发版（不再改 SKILL.md 即可生效） | 判据唯一真源 = `_EXPERT_DISCOVERY_CRITERIA`，测试锁四形态/领域锚点；接受此代价 |
| 模型提交编造的 `package` | 白名单丢弃 + 元数据后端回填 |
| `selectExpert` 传错 id | 统一只传 `package`（§3.1） |
| 卡片与时间线「搜索」行并存 | 已拍板②：不隐藏，独立步骤 |

回滚：阶段 A/B 在独立分支，验不过整分支回退。

---

## 9. 明确不做

- 不做独立推荐 Agent / 独立 LLM 调用 / preparer gate 段 / `EarlyExit(EXPERT_GATE)` / 30s 放行 / `skip_count`/`opt_out`/`pending_expert_gate`。
- 不引入关键词/正则/token 打分/阈值/编辑距离。
- 不改 `_ACTIVATION_SOURCES`、不改 `EXPERT_MODE_TOOLS`、不新增 prompt 文件。
- 不保留/不新建 `recommend-experts` 类技能文件；判据只存 `_EXPERT_DISCOVERY_CRITERIA` 一处，不再进 `<skills>` 索引。
- 不隐藏时间线「搜索」行。
- 不新增 `dispatch_expert` 工具（委派见 spec2）。
