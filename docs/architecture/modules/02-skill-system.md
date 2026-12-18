# 02 — 技能系统 (Skill System)

> 源码目录：`backend/src/prismclaw/engine/execution/skills/`

## 职责概述

技能系统为 Agent 提供可组合的、声明式的能力扩展机制。每个 Skill 由 `SkillManifest` 声明，通过 `SkillRuntime` 构建执行策略，支持 inline（内联执行）、fork（分支执行）和 subagent（子代理执行）三种模式。技能调用名保持裸名，注册表与 API 身份使用 `qualified_id(owner, name)`（`owner:name`，基础技能为裸名），跨包同名不会互相覆盖。发现面采用渐进式披露（索引 → 按需加载 → `skill_search` 检索），检索与激活共同消费当前 `Scope` 派生的 `SkillView`，避免把全部技能正文塞进系统提示。系统通过 `RuntimeControlArtifact` 从工具结果中提取技能上下文修改。技能遵从度以真实调用、handoff 和产物证据判断，不从正文正则推断调用序列。

## 架构总览

**[查看交互式架构图](../diagrams/02-skill-system.html)**

```
┌─────────────────────────────────────────────────────────────────┐
│                      Skill System 总览                           │
│                                                                 │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │              SkillDispatch (工具结果后处理)                 │  │
│  │  RuntimeControlArtifact → 三阶段：上下文修改/策略执行/记录  │  │
│  └─────────────────────────┬─────────────────────────────────┘  │
│                            │ 触发                                │
│  ┌─────────────────────────▼─────────────────────────────────┐  │
│  │              SkillRuntime (技能运行时核心)                  │  │
│  │  build_skill_execution() → SkillExecutionStrategy           │  │
│  │  invoke() → execute_skill_execution() → 执行                │  │
│  └──┬──────────┬──────────┬──────────┬──────────┬────────────┘  │
│     │          │          │          │          │                │
│     ▼          ▼          ▼          ▼          ▼                │
│  ┌──────┐  ┌──────┐  ┌──────┐  ┌──────┐  ┌──────┐             │
│  │Profil│  │DocIn │  │Agent │                                │
│  │eLoad │  │line  │  │Adapt │                                │
│  │er    │  │引用  │  │er    │                                │
│  │档案  │  │内嵌  │  │Sk→Ag │                                │
│  └──────┘  └──────┘  └──────┘  └──────┘  └──────┘              │
│                                                                 │
│  激活流程: SkillDispatch → SkillRuntime.build()                  │
│           → resolve instructions (fs/expert/MCP)                 │
│           → ProfileLoader + DocInline                            │
│           → execute (inline / fork / subagent)                   │
└─────────────────────────────────────────────────────────────────┘
```

## 技能命名规范、目录结构与自有测试

**命名契约**（owner / name 一律英文 kebab-case，中文只做展示）：

| 项 | 规则 | 权威来源 |
|---|---|---|
| 专家 / 专家团 name | 英文 kebab，等于包目录名；中文展示在 `displayName.zh` / `profession.zh` | `agents/*.md` frontmatter `name` |
| 技能 name | **英文 kebab，必须等于所在技能目录名** | `SKILL.md` frontmatter `name` |
| 技能 name_zh | 中文展示名，仅供 UI / 提示词展示，**不参与目录键、查找、匹配** | `SKILL.md` frontmatter `name_zh` |
| qualified id | `owner:name`（基础技能为裸名），`/api/skills`、正文 marker、前端交接一律用此形态 | `qualified_id(expert.name, skill.name)` |

`/api/skills` 的 id 由 `parser.py` 取 frontmatter `name`（有则优先，不是目录名兜底）再套
`qualified_id` 生成。因此把中文写进 `name` 会让 id 变成中文、破坏所有按英文 id 的前端路由与白名单。
中文名一律放 `name_zh`，不要写进 `name`；正文里也不需要再写「技术标识」行——frontmatter 的 `name`
已是唯一 id 源。

技能目录结构（括号内为可选）：

```
<skill-name>/
├── SKILL.md        必需：YAML frontmatter + Markdown 说明
├── scripts/        （可选）确定性/重复性任务脚本，可直接执行，不必读入上下文
├── references/     （可选）按需读入上下文的文档（单文件超 300 行要加目录）
├── assets/         （可选）产出用模板、图标、字体等素材
├── evals/          （可选）evals.json 效果评估用例集
└── tests/          （可选）代码层面的回归/变异测试脚本
```

**测试分层**（避免资产增删改就导致测试失效）：

| 测试类型 | 位置 | 特征 |
|---------|------|------|
| 通用机制契约 | `backend/tests/` | 不绑定具体专家/技能名、数量、措辞；从资产动态发现 |
| 资产自有测试 | `<expert>/tests/` 或 `<skill>/tests/` | 跟某个专家/技能的具体行为强绑定，随资产走 |

**自有测试的接入**：`backend/pyproject.toml` 的 `testpaths` 含 `.prismclaw/experts`，
pytest 默认收集器会遍历所有 `<expert>/tests/test_*.py` 与 `<skill>/tests/test_*.py`
（不写死任何业务名，参数化用例正常展开）。因此新增技能测试无需改任何配置，默认 `pytest` 即会收集执行。

**不要用 `pytest_collect_file` hook 重复收集**：曾加过自定义 hook 用 `Module.from_parent`
再收一遍，导致每个用例跑两次（34 个参数化用例被收成 68）。pytest 默认收集器已足够，
不要叠加自定义收集 hook。

## 核心组件

### 1. SkillRuntime (`runtime.py`)

技能运行时核心，提供两个关键方法：

**`build_skill_execution()`** — 构建完整执行策略：

```
resolve skill（当前 SkillView 内按裸调用名或 qualified id 精确解析）
    → ensure body loaded (渐进式披露：frontmatter-only → full body)
    → resolve instructions (区分 filesystem/expert vs MCP)
    → expert profile (从当前包根合并)
    → SkillExecutionStrategy
```

**`invoke()`** — 构建并执行 inline 技能策略；`InvokedSkillState` 由工具结果后处理阶段记录。生产 `activate_skill` 走 `build_skill_execution()` 与 `RuntimeControlArtifact`，不经过 `invoke()` 的审计分支。

**`_resolve_instructions()`** — 指令解析策略：

| 来源 | 解析方式 |
|------|---------|
| filesystem / expert | inline refs（`references/*.md` 路径内嵌） |
| MCP | `prompts/get` 协议获取 |

### 2. Skill Dispatch (`skill_dispatch.py`)

工具结果后处理的三阶段：

| 函数 | 作用 |
|------|------|
| `_apply_context_modifiers_from_results()` | 从工具结果的 `RuntimeControlArtifact` 中提取技能上下文修改 |
| `_execute_skill_execution_strategys_from_results()` | 执行非 inline 技能策略（fork / subagent） |
| `_record_invoked_skill_from_runtime_control()` | 记录已调用技能到 `InvokedSkillState` |

**`ContextInjection`** 数据类：封装技能上下文注入信息。

### 3. Profile Loader (`profile_loader.py`)

**`_load_expert_profile()`** — 读取专家包级别的运行配置文档：

路径：当前技能所属已注册专家包根目录下的 `PLUGIN.md`（回退 `plugin.md` / `README.md`）。运行时使用 descriptor 的真实 `root_path`，不会按专家名去全局 assets 或仓库中猜测第二个包根。

### 4. Doc Inline (`doc_inline.py`)

**`_inline_referenced_docs()`** — 扫描技能 body 中的引用路径并内嵌内容：

| 配置项 | 默认值 | 作用 |
|--------|--------|------|
| `doc_inline_min_chars` | 2500 | 单个引用文档内联预算（token 估算） |
| `doc_inline_max_chars` | 7500 | 内联总预算（token 估算） |

支持 Markdown 链接和反引号中的 `references/*.md`，也支持 `../../references/*.md` 这类先回到包根的相对路径。裸 `references/...` 先相对技能目录解析；技能本地不存在时，可回退到当前专家包根的同名路径（本地文件优先，全局技能不做此回退）。解析后必须仍位于本包内。缺失、超预算或越界路径会明确列出，不会把 `../../` 错误截断成技能目录下的 `references/`。通配符路径不自动展开，应由模型按具体主题选择实际文件后读取。

### 5. Agent Adapter (`agent_adapter.py`)

将 SkillManifest 适配为 AgentManifest：

- **`build_agent_manifest_from_skill()`** — 从 SkillManifest 构建 AgentManifest
- **`derive_skill_agent_name()`** — 规范化技能 agent 名称

### 6. Schema 合约 (`schema/services/skills.py`)

核心合约类型：

| 类型 | 关键字段 |
|------|---------|
| `SkillManifest` | `execution_mode`、`agent_config`、`pipeline_context` |
| `SkillInvocation` | 单次技能调用记录 |
| `SkillInvocationState` | `identities[]`（每项含 `name` / `expert_name` / `origin`）、`invocation_context` |
| `SkillExecutionStrategy` | 执行策略（inline / fork / subagent） |
| `SkillSource` | `bundled` / `expert` / `mcp` / `project` / `personal` |

## 渐进披露与会话选择

技能正文不随系统提示全量下发，而是三层披露：

| 层 | 内容 | 上限 |
|----|------|------|
| 1 | 项目技能逐个列名（`skills_section`），专家包技能不进此段 | 项目技能数量本身有界 |
| 2 | 专家包索引（`packages_section`）：只给包名 + 描述 + 能力计数，不列技能名 | `_PACKAGE_LIST_LIMIT = 5`，描述截断 30 token |
| 3 | `skill_search` 使用 `query_zh` / `query_en` 双检索式发现技能，再用完整引用 `activate_skill` 激活正文 | 每路全量评分、RRF 融合后 Top 5；零结果列出当前作用域完整 qid 索引（不含长描述） |

`ToolContext.skill_view()` 以当前 `Scope` 和当前已加载目录条目（`entries`）派生**单一** `surface`，`derive_skill_view(scope, entries)` 不接收策略参数。派生过程为 `tool_owners` / 专家 allowlist 过滤，再进行 base 与跨包同名冲突裁决。只有一份 surface 是有意为之：用户侧（选择器、斜杠命令、chips）与模型侧（`skill_search`、自主激活）读同一份候选集，两侧不可能出现「一个能看见、一个看不见」的分叉。

Agent 的 `skill_search` 从 `surface.by_qualified_id` 构建完整候选，以 `owner:name`（基础技能为裸名）作为融合、展示和激活引用；跨包同名技能不会因裸名歧义从搜索中消失。`activate_skill` 通过 `resolve_designated_in_scope()` 解析完整引用，解析成功后仍使用 manifest 裸名与 `SkillIdentity` 执行。首轮自动 hints 与唯一候选自动激活是独立的内部单查询路径，继续使用 `by_name` 与 `resolve_in_scope()`，不生成英文查询，也不把裸名自动激活扩大为跨包选择。MCP canonical 名按原始字符串优先精确解析，避免点号 prompt 名称被点号别名规则改写；MCP 与专家 qualified id 的真实冲突仍由 `ambiguous_qualified_ids` 拒绝。

会话内勾选走 `replace_session_skill_selection()`，上限 `MAX_SELECTED_SKILLS = 20`，结果写入 `SessionHeader.selected_skill_ids`，该字段只负责编辑器持久化与跨端同步。新用户 run 的唯一技能选择来源是正文 chips：`chat_runner` 提取为 `RunRequest.designated_skills`，`RunPreparer` 显式交给 `build_session_scope()`，空列表也覆盖 header 旧选择；随后与交付合同一起写入 `TaskSpec`。确认与恢复续跑从持久 `TaskSpec.designated_skills` 重建，而不是读取 header 的当前值。授权仍是**包级**——本轮技能所属包进入 `tool_owners`，不引入逐技能白名单，也不在 run 启动前二次 PUT。

PC 端可见技能在 `ChatInputBox` 里只计算一次（`visibleSkills`），`SkillSelector` 与 `/` 斜杠菜单（`AbilityMenu`）共用这一份结果：内置技能恒可见，专家技能仅在该专家被选中时可见。`SkillSelector` 内部不再保留「专家技能该不该显示」的判断，只做关键词过滤与分组——可见性规则只有一处，避免两个入口各写一套而出现分叉。这与 `tool_owners` 的可选范围一致：未被授权专家包的技能展示出来也只能选中后被拒，因此不提供全局浏览入口。

技能 frontmatter 没有「调用策略」字段：不存在 `user_only` / `model_only` 这类区分用户可见与模型可见的开关。可见性只由本轮专家作用域决定，同一技能对用户与模型同时可见或同时不可见。技能是否存在于运行目录则由部署资产决定：基础技能或专家包技能被删除且未加载时，不再出现在目录与 `SkillView` 中；不存在独立的 YAML 能力启停层或热加载开关。部署裁剪与启动全量同步的注意事项见 [DEPLOY.md](../../../deploy/DEPLOY.md) 的附录 B。

子代理 `preload_skills` 的裁剪发生在专家包加载期：加载器以**本包实际加载的技能名**过滤 Agent MD 中的预加载声明，缺失项记录 warning 并移除；不会回退到基础技能或其他包的同名技能。运行时 `resolve_preloaded_skill_context()` 只解析已加载声明；若某项仍在 catalog 却因 owner / Scope 不可见，继续按 `skill_not_in_scope` 失配报错。

## 关键数据流

### 技能构建流程

```
SkillManifest 查找
    ↓
ensure body loaded (frontmatter → full body)
    ↓
resolve instructions:
    ├── filesystem/expert → inline refs (doc_inline.py)
    └── MCP → prompts/get
    ↓
expert profile (profile_loader.py)
    ↓
SkillExecutionStrategy 构建
```

### 技能执行与状态记录流程

```
SkillRuntime.invoke()
    ↓
执行 SkillExecutionStrategy (inline / fork / subagent)
    ↓
工具结果后处理:
    ├── _apply_context_modifiers_from_results() → RuntimeControlArtifact 提取
    ├── _execute_skill_execution_strategys_from_results() → fork/subagent 执行
    └── _record_invoked_skill_from_runtime_control() → InvokedSkillState 记录
```

团队工作流以真实 `sub_agent` 调用、handoff 和最终产物作为验收证据，不从正则字段推定阶段执行或生成合规评分。

## 对外接口

| 接口 | 函数/类 | 说明 |
|------|---------|------|
| 技能构建 | `SkillRuntime.build_skill_execution()` | 构建技能执行策略 |
| 技能执行 | `SkillRuntime.invoke()` | 执行技能 |
| 上下文修改 | `_apply_context_modifiers_from_results()` | 从工具结果提取技能上下文 |
| 非内联执行 | `_execute_skill_execution_strategys_from_results()` | fork/subagent 模式执行 |
| Agent 适配 | `build_agent_manifest_from_skill()` | Skill → Agent manifest 转换 |
| 文档内嵌 | `_inline_referenced_docs()` | 引用文件内嵌到 body |
| 技能检索 | `SkillDiscoveryRuntime.search_bilingual()` / `search()` | Agent 双路检索 `by_qualified_id`；内部单查供首轮自动路由使用 |
| 视图派生 | `derive_skill_view(scope, entries)` / `ToolContext.skill_view()` | 由当前 Scope 与已加载目录条目派生唯一 `surface`，无 policy 参数 |
| 作用域激活 | `resolve_in_scope()` / `resolve_designated_in_scope()` | 模型与用户显式入口的精确解析 |
| 会话勾选 | `replace_session_skill_selection()` | 持久化编辑器选择，上限 20；不作为新 run 的第二事实源 |

## 依赖关系

```
skills/
  ├── runtime.py → profile_loader.py, doc_inline.py, agent_adapter.py
  ├── skill_dispatch.py → runtime.py (RuntimeControlArtifact 提取)
  ├── profile_loader.py → (resolved package root)
  ├── doc_inline.py → (filesystem read, 2500/7500 token 预算)
  ├── agent_adapter.py → (schema types)
```

**外部依赖：**
- `engine/execution/loop/` — Agent Loop 调用 SkillRuntime
- `engine/execution/dispatch/` — 工具结果中提取 RuntimeControlArtifact
- `engine/experts/` — 专家包加载与 `PLUGIN.md` 运行配置读取
- `schema/services/skills.py` — SkillManifest 合约
- MCP SDK — `prompts/get` 协议

## 配置项

| 配置项 | 位置 | 默认值 | 说明 |
|--------|------|--------|------|
| `doc_inline_min_chars` | `doc_inline.py`（`subcaps`） | 2500 | 单个引用文档内联预算（token 估算） |
| `doc_inline_max_chars` | `doc_inline.py`（`subcaps`） | 7500 | 内联总预算（token 估算） |
