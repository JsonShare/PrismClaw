# spec2 · subagent 机制（核心子代理 × 流程 B：专家包委派 · 动态构建专家执行体）

> 配套文档：**`spec1_专家推荐机制.md`**（内联 `<experts>` 目录——查目录不再靠工具、推荐卡片 `recommend_experts`）。
> 本文覆盖委派入口「`sub_agent`」：内置核心子代理现状、专家包委派（流程 B）的**动态构建**方案、一次性 dispatch scope、能力边界、Prompt 文案、测试与验收。
>
> **实施现状（2026-12-18）**：三入口 = 内联 `<experts>` 目录 + `recommend_experts` + `sub_agent`；`search_experts` 已删除。下文涉及 `search_experts`/`search_plugins` 查目录工具的历史条款以本行为准。

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-17（v5.3 拆分版；前身 `专家推荐机制_最终方案与实施清单.md`） |
| 状态 | 设计已定（用户拍板 **A 方案：动态构建 + 子代理执行体**），待执行；**生产代码零改动**；工作区干净（HEAD `e2139184`）。与 spec1 v5.5 同步：目录/推荐工具已与 subagent 开关解耦（spec1 决策⑥）——`sub_agent` 仍由 `register_subagent_tools` 注册，`recommend_experts` 由独立 `register_expert_discovery_tools` 注册（**`search_experts` 已删除**，目录=内联 `<experts>`，查目录不再靠工具）；发现段的委派条已并入 `_EXPERT_DISCOVERY_BODY` 单常量（mode=NONE 恒含），不再按 `sub_agent` 在工具面条件渲染 |
| 作用域 | spec2 = 通道③委派：`sub_agent` 解析/构造/作用域/边界/文案 + 可选可见性增强 |
| 定位 | 流程 B = 「专家能力的临时调用」，不是「临时激活专家」；**主代理是唯一对用户交付负责的执行体** |
| 实现形态 | 按专家包名当次解析包并构造一次性专家执行体，交现有 `SubAgentExecutor`；**不新增工具、不给 `sub_agent` 加 schema 字段、不缓存、不落盘** |
| 红线 | ① 不写 `header.expert_id`、不产生 `activation_source`、`_ACTIVATION_SOURCES == {"user"}` 不动；② 不放宽子代理执行体语义（不加白名单豁免 `submit_*`、不放开 `ask_user_question`、不起子会话程序化激活专家） |

---

## 1. 现状与问题

### 1.1 现状锚点（已核实到源码）

| 能力 | 位置 | 事实 |
|---|---|---|
| 内置核心子代理 | `.prismclaw/agents/{apply,explore,verify}.md` | 全系统仅 3 个 core 子代理；`RuntimeCatalog.agent_entries` 里的 core 条目 `expert_name=None` |
| 专家包条目在目录 | `capabilities/assembly.py:244-286 _build_agent_entries` | `RuntimeCatalog.agent_entries` = `subagent_registry.list_all()`（core）+ `extension_manager.iter_agent_descriptors()`（已安装专家包全部 agent，带 `expert_name`/`expert_root`/`expert_description`）；`name=descriptor.canonical_id` |
| 条目查询 | `capabilities/catalog.py:167-204 RuntimeCatalog.get_agent_entry` / `:162 list_agent_entries`；`AgentCatalogEntry(name, description, manifest, expert_name, origin, expert_description, expert_root)` | 按 `(agent_name, expert_name=…)` 查；团队名/成员走这里 |
| `sub_agent` 工具 | `subagent/tool.py:930 execute(args, context, *, skill_invocation=None, agent_manifest=None)`；`_AGENT_ITEM_SCHEMA` :147-193 | `name="sub_agent"`；`agent_name` 目前只认 core / 团队成员 / canonical `pkg:lead` |
| 解析 | `subagent/tool.py:1052-1060` | `_DirectAgentEntry`（技能直配）→ `catalog.get_agent_entry(agent_name, expert_name=team_name or None)`；`entry is None` → 报错 + `_closest_match` |
| 专家归属闸门 | `subagent/tool.py:1084-1100` | 非团队唯一归属闸门**只锁流程 A**（`scope.kind != "none"` 且 `entry.expert_name not in scope.tool_owners` → `agent_scope_denied`）；流程 B（`kind=="none"`）不拦 |
| 深度预算 | `subagent/tool.py:~1000+` | `depth_budget = self._settings.max_depth + (1 if is_team_lead else 0)`；`max_subagent_depth=3`（主 0 → lead 1 → 成员 2） |
| 流程 B 现有派发 | `subagent/tool.py:1289-1318 _run_single_agent`；`scope.py:334-368 build_dispatch_scope` | `elif entry.expert_name is not None:` → 团队包先 `_register_dispatch_team` → `build_dispatch_scope(owner=entry.expert_name, expert_type=…, lead_agent=lead, member=False, disabled_member_tools=…)`；**未传 `allowlist`** |
| dispatch scope 定义 | `scope.py:334-368` | docstring：「流程 B 的派发级作用域：由被派专家包一次性构造，不读会话 header…调用级临时授权，不写持久化状态，人格仍走子代理自身 manifest.system_prompt，故 persona_source 恒为 None」 |
| 团队注册 | `subagent/team_tools.py:122-186 ensure_team_registered`；`subagent/tool.py:1190-1225 _register_dispatch_team` | 幂等；校验 `manifest.name==team_name and team_info.lead_agent==lead`、成员 md 存在、catalog entries 都属于本包；`registry.register(TeamRegistration(team_name, lead, members=(…), expert_package=team_name))` |
| 流程 A 团队注册（对比） | `execution/loop/preparer.py:1225-1245` | 流程 A 在主循环准备阶段 `TeamCreateTool(...).register(...)`；流程 B 无该步，靠 `_register_dispatch_team` 补 |
| 动态构建先例 | `skills/skill_dispatch.py:243-265` + `subagent/tool.py:1052-1058` | 技能执行策略把 frontmatter `subagent_manifest` 校验为 `AgentManifest` → `sub_agent.execute(…, agent_manifest=manifest)` → `_DirectAgentEntry`（:1052-1058）→ 同一个 `SubAgentExecutor`；证明执行器原生支持「现构造执行体再派」。但该路径 `expert_name=None`，不继承专家包作用域 → 派专家包必须走 dispatch scope |
| 子代理执行器 | `SubAgentExecutor`；`core/_lifecycle_mixin.py:135,186-203,260-285`；`core/_context_mixin.py` `_build_sub_context`；`core/_loop_mixin.py:73-118`；`subagent/prompting.py:67-85,111`；`tool_surface.py` | `_build_sub_context` 复制父 ctx，`subagent_depth=+1`、`session_scope` 继承；`_settle_tool_surface` 用 `resolve_subagent_surface(session_scope)` + `resolve_registry_tool_governance(..., headless=True, allowed_tool_owners=scope.tool_owners)`；system prompt = `[manifest.system_prompt] + 预加载技能目录 + 预加载技能正文 + 记忆` |
| `allowlist` 偏差 | `view.py:56-63`；`scope.py:210-215 _lead_allowlist` | `view._candidates`：`scope.kind=="expert" and not scope.member and owner==scope.owner and scope.allowlist and entry.name not in scope.allowlist` 才过滤；流程 B 传空集 → 条件为假 → lead 能看到**整包技能**；流程 A 只放行 `lead.preload_skills`。本次修复 |
| 专家包加载 | `experts/loading/_declarative_load.py:280-380` | agents 仅扫 `install_path/"agents"`；预加载技能缺失裁剪（:316-329）；`apply_content_pipeline` 处理 `agent.system_prompt`（:333-347） |
| 模板样例 | `.prismclaw/experts/clinical-research-team/.plugin/plugin.json` + `agents/clinical-research-lead.md`；`.prismclaw/experts/contract-review/agents/contract-review.md` | 团队包：`expertType:"team"`、`agentName`、`teamInfo:{leadAgent, memberAgents}`；单专家包同类（`expertType:"agent"`） |
| 流程 B 相关测试 | `test_delivery_tool_surface.py`、`test_handoff_submission_tool.py` | 引用 `build_dispatch_scope` |
| `_closest_match` | `subagent/tool.py` 报错分支 | 未知名给最近邻提示（可选增强：把包名纳入建议集合，见 §5） |

### 1.2 现状的三个毛病（v5.3 之前的流程 B）

1. **一物两用**：`search_plugins` 既是「给用户看的推荐目录」又是「给 `sub_agent` 用的派发名册」；返回的 `id` 是 lead canonical 名（`pkg:lead`）——它本就是为派发生成，推荐卡片其实只需要 `package`。导致 prompt 必须两头写（「先查这里推荐」+「lead 名从这里抄」），语义混乱。（目录/推荐侧的重设计归 spec1）
2. **口径矛盾**：红线是「激活只能由用户来」（模型隐式激活通道已删），但流程 B 允许模型**自己**派发专家包（一次性作用域、用户看不见）→ 实质是模型未经用户同意使用专家能力。**保留流程 B 是产品决定，那就必须在设计上把它的边界、可见性和「不等于激活」说清楚，而不是让它寄生在推荐工具上。**
3. **名字靠抄**：模型从返回里抄 `pkg:lead` 精确名填 `sub_agent`；抄错只有 `_closest_match` 兜底。

### 1.3 为什么不新造 `dispatch_expert` 工具

委派的全套状态机（幂等键、生命周期、并行、`subagent_control`、进度事件）已在 `sub_agent` 里，再造一个是复制整套机器。`sub_agent` 本来就是「委派」的入口，只是过去把「包内 lead 名」当成了它的寻址方式——现在改成**包名寻址 + 后端动态构建执行体**，是对齐而不是包装。

---

## 2. 重设计原则

- **一个工具只干一件事**：目录查询（只读）、推荐提交（推卡）、委派执行（`sub_agent`）三者分开。
- **对外只说「专家包」**：模型看到的、`selectExpert` 收的、`sub_agent` 填的**统一用包名 `package`**；包内 lead 名退回内部实现，不再要求模型抄写。
- **委派 ≠ 激活**：委派是一次性调用级作用域，不写 `header.expert_id`、不改会话人格/工具面；只有用户点选卡片才激活会话专家。
- **动态构建**：每次 `sub_agent(agent_name=<包名>)` 当次解析该包 lead 条目并构造一次性执行体；模型只填包名，条目/lead/作用域全部由后端解析。
- **不新增规则/打分**：一切校验都是机械的（白名单、去重、截断、包名精确匹配）。

---

## 3. 改动细则

### 3.1 公共定位函数 `resolve_package_lead_entry`（单一真源）

放在 `engine/toolkit/registry/discovery.py`，与 `_expert_packages` 共用：

```python
def resolve_package_lead_entry(catalog, package_name) -> AgentCatalogEntry | None:
    entries = [e for e in catalog.list_agent_entries()
               if e.expert_name == package_name and e.expert_root is not None]
    if not entries:
        return None
    # 读 <root>/.plugin/plugin.json（不可读/非法 → None），取 agentName
    raw = _read_plugin_json(Path(entries[0].expert_root))  # 实现按现有 _expert_packages 读取方式复用
    if not raw:
        return None
    agent_name = raw.get("agentName")
    if not agent_name:
        return None
    for e in entries:
        if e.name.rsplit(":", 1)[-1] == agent_name:
            return e
    return None
```

- 返回的 `AgentCatalogEntry` 自带 `name` / `manifest` / `expert_name` / `expert_root` / `expert_description`；`manifest` 即该包 `agents/<lead>.md` 经 content pipeline 处理后的结果，与流程 A 同一份源。
- `_expert_packages` 改为调用它投影（`package`/`name`/`description`/`scenarios`/`kind`），**两处不再各写一份 lead 定位**。
- 不依赖裸名唯一、不让模型抄 `pkg:lead`。

### 3.2 `sub_agent.execute` 解析顺序（约 :1052-1060）

| 序 | 分支 | 行为 |
|---|---|---|
| ① | 现有 `_DirectAgentEntry`（技能直配 `agent_manifest`）与 `catalog.get_agent_entry(agent_name, expert_name=team_name or None)` | **不变**：核心子代理 / 团队成员 / canonical `pkg:lead` 照旧 |
| ② | `entry is None` 且 `team_name is None` | `entry = resolve_package_lead_entry(catalog, agent_name)` → 命中即**当次构造的一次性专家执行体**（不改 catalog、不加 schema 字段、不缓存、不落盘） |
| ③ | 命中后 | 走现有代码：流程 A 归属闸门只锁 `scope.kind != "none"`（流程 B 是 `"none"`，不拦）；`elif entry.expert_name is not None:` 团队包先 `_register_dispatch_team` → `_run_single_agent` 走 `build_dispatch_scope` 分支 |
| ④ | 未命中 | 返回 `None` → 现有报错 + `_closest_match`；**不降级到别的包** |

```mermaid
flowchart TD
    A["sub_agent(agent_name, task)"] --> B{skill agent_manifest?}
    B -- 是 --> Z["_DirectAgentEntry（不变）"]
    B -- 否 --> C["catalog.get_agent_entry(agent_name, expert_name=team_name or None)"]
    C -- 命中 --> H{"expert_name is not None?"}
    C -- 未命中 --> D{team_name is None?}
    D -- 否 --> ERR["报错 + _closest_match"]
    D -- 是 --> E["resolve_package_lead_entry(catalog, agent_name)"]
    E -- 未命中 --> ERR
    E -- 命中 --> H
    H -- 否 --> CORE["核心子代理：SUBAGENT_TOOL_SURFACE（不变）"]
    H -- 是 --> G{scope.kind != 'none' 且 非本包?}
    G -- 是 --> DENY["agent_scope_denied（流程 A 闸门，不变）"]
    G -- 否 --> T{"expert_type == team?"}
    T -- 是 --> REG["_register_dispatch_team → ensure_team_registered"]
    T -- 否 --> SCOPE
    REG --> SCOPE["build_dispatch_scope(owner, expert_type, lead, allowlist=lead.preload_skills, member=False, disabled_member_tools)"]
    SCOPE --> EXE["SubAgentExecutor（人格=lead md、包技能、EXPERT_MODE_TOOLS ∪ 团队 lead 面）"]
    EXE --> DONE["跑完即弃：不写 header、不改父会话状态；产物在子会话 outbox"]
```

### 3.3 `build_dispatch_scope` 补 `allowlist`（修复现有偏差）

`subagent/tool.py:1312-1318` 调用处改为：

```python
dispatch_scope = build_dispatch_scope(
    owner=entry.expert_name,
    expert_type="team" if kind == "team" else "agent",
    lead_agent=lead,
    allowlist=frozenset(entry.manifest.preload_skills),   # 新增：对齐流程 A 的 _lead_allowlist
    member=False,
    disabled_member_tools=disabled_member_tools,
)
```

- 效果：lead 技能可见面 = 流程 A 的 `_lead_allowlist`（`scope.py:210-215`）同口径；不再看到整包技能。
- 其余不动：`persona_source=None`、不写 header、`scope.py` 签名已有 `allowlist` 参数（默认 `frozenset()`），仅补传参。
- `allowlist` 机制的既有过滤在 `view.py:56-63`（`scope.allowlist` 非空且 lead 非 member 且 owner==scope.owner 时过滤）——修复后该条件对流程 B 生效。

### 3.4 委派文案改动

**发现段二选一**（`_catalog_builder.py` `_EXPERT_DISCOVERY_RULES` 全文）归 spec1 §4.4；本文只负责「委派」的那半边措辞来源与 `subagents` 段。

> 委派条在 spec1 v5.5 里是模板占位符 `{delegation}`（常量 `_EXPERT_DISCOVERY_DELEGATION`），仅当 `sub_agent` 在当前工具面时渲染——因为目录/推荐工具已与 `subagent.enabled` 解耦（spec1 决策⑥），关闭子代理时 `recommend_experts` 仍在（`search_experts` 已删，目录由内联 `<experts>` 承担）。本条文案改动只改 `_EXPERT_DISCOVERY_DELEGATION`，不要把它写回规则正文。

| 位置 | 改为 |
|---|---|
| `system_prompt.py:453` docstring | 「专家包 lead 由 `search_experts` 披露」语义改为「专家包由内联 `<experts>` 列出（查目录不再靠工具），`sub_agent` 按包名动态构建执行体」 |
| `system_prompt.py:467` | `` 专家包名取自 `<experts>`；`sub_agent` 的 `agent_name` 填专家包名即可临时委派该专家包（系统按包动态构建专家执行体，不改变当前会话的专家状态；最终交付提交与呈现由你收口）。 `` |
| `system_prompt.py:469` | `` 名称逐字复制自 `<subagents>` 段或 `<experts>`；不要构造名称。 `` |
| `subagent/tool.py:153` `agent_name.description` | `"子代理角色名：核心子代理名（见 \`<subagents>\`）、专家包名（见 \`<experts>\` 目录；填包名时系统按该专家包动态构建执行体，不改变当前会话专家状态），或当前专家团队成员 id；须逐字一致（区分大小写）。"` |
| `subagent/tool.py:145`、`:896` 注释 | 「专家包子代理名由 `search_plugins` 逐级披露」改为按内联 `<experts>` 包名动态构建 |
| `subagent/tool.py:153` 附近其余字段 | 不动（`task`/`lifecycle`/`purpose`/`model`/`context_snapshot`） |

**Prompt 必须写明的边界**（发现段二选一规则 + `:467` 已含）：临时委派适合做子任务分析、专业意见、草稿；需要审阅/讨论稿结构化提交、或需用户直接选定专家完成最终交付时，走「推荐卡片 → 用户点选激活（流程 A）」。

### 3.5 不变量（实现时必须守住）

- 不写 `header.expert_id`；不产生 `activation_source` 记录；`_ACTIVATION_SOURCES == {"user"}` 不改。
- 子代理作用域仍是 `build_dispatch_scope(owner=包名, …)`，**不持久化**；父会话 `scope.kind` 仍是 `"none"`。
- 已选专家的会话（流程 A）内，`recommend_experts` 不在工具面、`<experts>` 目录不渲染（expert-member 整块省略）→ 不能再推荐/委派别的专家包；团队 lead 的 `sub_agent` 只派本团队成员（`guard_dispatch` 校验，现有）。
- 委派不推推荐卡片；推荐不触发委派。
- 动态构建只换「执行体怎么来」，不改执行器语义（见 §4）。

---

## 4. 流程 B 能力边界（动态构建能带到什么 / 带不到什么）

**定位**：流程 B =「专家能力的临时调用」，不是「临时激活专家」。**主代理是唯一对用户交付负责的执行体**。

| 维度 | 能否带进子代理执行体 | 依据 |
|---|---|---|
| 角色人格 + 工作流 SOP | ✅ 同一份 `agents/<lead>.md`（流程 A 用 `persona_source` → `_read_expert_agent_markdown`；流程 B 用 `manifest.system_prompt`；同一 content pipeline） | `_declarative_load.py:333-347`、`context_preparation.py:382-411`、`_lifecycle_mixin.py:186-203` |
| 包技能 / 预加载技能 | ✅ 包级 `tool_owners={owner}` 限本包；`preload_skills` 全文直接注入子代理 system prompt（流程 A 只放行白名单、靠 `activate_skill`） | `scope.py:363`、`prompting.py:67-85,111`、`view.py:56-63` |
| 工具面 / 团队派发 | ✅ 与流程 A 一致：`EXPERT_MODE_TOOLS` ∪ `TEAM_LEAD_TOOLS`、`memberDisabledTools`、lead 可派团队成员（depth 预算 3：主 0 → lead 1 → 成员 2） | `scope.py:349-362`、`tool_surface.py`、`team_tools.py:122-186` |
| 结构化交付提交 | ❌ `submit_document_review` 拒绝 `subagent_depth or parent_session_id`；`submit_discussion_sheet` 拒绝 `subagent_depth`（`visibility_scope="main_only"`）→ 只能交回主代理统一提交 | `submit_tool.py:91-100`、`submit_discussion_sheet.py:165-179` |
| 与用户直接交互 | ❌ 子代理恒 `headless=True` → `ask_user_question`（`requires_interactive_user=True`）被 `HeadlessModeReducer` 隐藏；问题写 envelope `open_questions` 由主代理代问 | `subagent/core/_loop_mixin.py:73-118`、`governance.py:288-316`、`task_tools.py:72-150` |
| 输出形态 / 交付物归属 | ❌ 必须返回 JSON envelope（`summary` 短摘要；长文写 outbox；超 8500 字裁剪；finalization 指令）；产物在子会话 outbox（`[child_artifact_locator] child_session_id=…; outbox=sessions/<dir>/outbox/<文件>`），不进用户主会话交付面板，需主代理转述/`present_files`/提交 | `contract.py:187-204`、`_subagent_loop_runner.py:185-275`、`subagent/tool.py:604-615`、`present_files.py` |
| 主循环固定提示段 | ❌ 子代理 system prompt 只有「人格 + 预加载技能 + 记忆」（`compose_subagent_system_prompt`），无 `<tools>`/`<delegation>`/安全/workspace 段 | `prompting.py:67-85` |

- **动态构建不改变后 4 行**：它们判的是 `subagent_depth / headless / 子会话`，与执行体怎么构造无关。
- **明确不做的两条路线**：① 不给专家委派子代理开白名单豁免 `submit_*` / 放开 `ask_user_question`（破坏 root-only 不变量）；② 不起子会话程序化临时激活专家（碰 `_ACTIVATION_SOURCES=="user"` 红线，牵连会话/导出/交付链路）。
- **Prompt 边界**：见 §3.4。

---

## 5. 委派可见性（可选增强，排在验收之后）

现状：`subagent_trace` 的 `SubagentProgressItem`（`schema/content/streaming.py:129`，含 `subagent_name`）已会把该子代理显示出来，用户能看到「派了个子代理」，但看不出它是「专家包」。
- **默认（不做）**：不加 wire 字段，按现状可查；
- **增强**：`SubagentProgressItem` 加可选 `expert_package: str | None = None`（非专家包委派不填），前端子代理项显示「专家包：{name}」标签。⚠ 该模型 `extra="forbid"`，加可选字段是纯增量；但属于 wire 变更，等主线验收后再定。
- 另一可选：把专家包名纳入 `_closest_match` 建议集合（未知名报错时给出最接近的包名）。

---

## 6. 测试清单（必须覆盖）

1. `scope.kind=="none"` 下 `sub_agent(agent_name="<包名>")` → 子代理以 `owner=包名` 的 dispatch scope 运行；`header.expert_id` 不变；父 `scope.kind` 仍 `"none"`；
2. 团队包：自动 `ensure_team_registered`；lead 可派成员；成员再派被 `TEAM_SPAWN_BY_MEMBER` 拒；
3. 技能面：lead 的 SkillView 只含 `lead.preload_skills`（修复后不再看到整包技能）；
4. 团队流程 A 下 `sub_agent(agent_name=<包名>)` 仍被 `guard_dispatch` 以非本团成员拒绝；
5. 未命中 / 包缺 `plugin.json` / 缺 lead md → 返回 `None` → 现有报错 + `_closest_match`，不降级到别的包；
6. 回归：核心子代理（`apply`/`explore`/`verify`）与 canonical `pkg:lead` 解析行为不变；
7. `resolve_package_lead_entry` 单测：按 `expert_name` 聚合、`agentName` 匹配 lead、非法/缺字段 `plugin.json` 返回 `None`；`_expert_packages` 与 `sub_agent` 共用同一函数（不出现两份 lead 定位逻辑）。

---

## 7. 实施清单（可勾选）

### 阶段 S · 动态构建 + allowlist 修复 + 文案

- [ ] S1 `discovery.py` 抽 `resolve_package_lead_entry(catalog, package)`；`_expert_packages` 改为调用它投影（与 spec1 A2 同次改动）
- [ ] S2 `subagent/tool.py:1052-1060` 接入动态构建分支（`entry is None and team_name is None` → `resolve_package_lead_entry`；命中走现有 `elif entry.expert_name is not None:`）
- [ ] S3 `subagent/tool.py:1312-1318` 调用 `build_dispatch_scope` 补 `allowlist=frozenset(entry.manifest.preload_skills)`（§3.3；`scope.py` 本身已支持，无需改签名）
- [ ] S4 `system_prompt.py:453/:467/:469` + `subagent/tool.py:153/:145/:896` 文案（§3.4）
- [ ] S5 测试：新增/更新 §6 的 1–7（含 `test_delivery_tool_surface.py`、`test_handoff_submission_tool.py` 适配）
- [ ] S6 复核：`grep` 无残留 `由 search_plugins 披露` / `search_plugins 返回的名称` 等旧措辞；核心子代理与 canonical 路径 diff 审查
- [ ] S7 回归：`cd backend && /Users/json/miniconda3/envs/pyclaw/bin/python -m pytest --basetemp=.pytest_tmp/phaseS` 全绿

### 阶段 V · 真链路验收（见 §8）

- [ ] V1 未选专家会话让模型「自己派个专家包做子任务」→ `sub_agent(agent_name=<包名>)` 成功（后端动态构建执行体）、子代理进度可见、`header.expert_id` 仍为空、父会话人格未变、子代理技能面仅 `lead.preload_skills`
- [ ] V2 团队包委派：lead 可派成员、成员不可再派；产物在子会话 outbox 可由主代理转述/`present_files`
- [ ] V3 已选专家会话：不推荐、不派发别的专家包（与 spec1 C3 同一轮走查）

### 阶段 O · 可选（验收通过后再定）

- [ ] O1 `SubagentProgressItem` 加可选 `expert_package` 标签（§5）
- [ ] O2 评估包名纳入 `_closest_match` 建议集合

---

## 8. 验收标准（委派）

| 项 | 通过标准 |
|---|---|
| 动态构建 | `sub_agent(包名)` 由后端**当次动态构建**专家执行体，带该包 dispatch scope 跑完即弃；不写 header、不改父会话人格/工具面 |
| 作用域 | 子代理 `tool_owners={包名}`；技能可见面 = `lead.preload_skills`（与流程 A 一致）；`persona_source=None` |
| 团队 | 团队包自动 `ensure_team_registered`；lead 可派成员；成员再派被拒 |
| 边界 | `submit_*` / `ask_user_question` 仍不可用（边界见 §4）；最终输出为 JSON envelope，产物在子会话 outbox |
| 不串卡 | 委派**不出现推荐卡片**；`header.expert_id` 不变 |
| 失败路径 | 未命中 / 缺 `plugin.json` / 缺 lead md → 现有报错 + `_closest_match`，不降级 |
| 回归 | 核心子代理、canonical `pkg:lead`、流程 A 团队派发行为不变 |

---

## 9. 风险与明确不做

| 风险 | 缓解 |
|---|---|
| 委派被滥用（反复派专家包耗 token） | 保留现有子代理幂等键/生命周期控制；验收看实际频率；不在本方案加新限制 |
| 模型把「委派」当「推荐」或用错工具 | 两个工具描述各自写清边界（spec1 §4.2/§4.3）+ 发现段二选一规则（spec1 §4.4） |
| 动态构建每调用多一次目录扫描 | 目录在内存（catalog），仅按 `expert_name` 过滤 + 读一份 `plugin.json`；不缓存不落盘，验收关注延迟 |
| 流程 B 让人误以为已激活专家 | Prompt 三处写明（内联 `<experts>` 目录行/发现段、`sub_agent` 描述；`search_experts.description` 已随工具删除）；验收检查 `header.expert_id` 不变 |

**明确不做**：
- 不新增 `dispatch_expert` 工具（委派复用 `sub_agent`）；不给 `sub_agent` 加 schema 字段；不缓存、不落盘动态执行体。
- 不改流程 B 的一次性作用域机制（`build_dispatch_scope` 仅补传 `allowlist` 入参）。
- 不放宽子代理执行体语义：不改 `submit_document_review`/`submit_discussion_sheet` 的 root-only 守卫、不给子代理放开 `ask_user_question`、不起子会话程序化临时激活专家（边界见 §4）。
- 不修改 `_ACTIVATION_SOURCES`（红线）。
- 不新增独立推荐 Agent / 关键词规则（归 spec1）。
