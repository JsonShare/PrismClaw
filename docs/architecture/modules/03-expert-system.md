# 03 — 专家体系 (Expert System)

> 源码目录：`backend/src/prismclaw/engine/experts/`
>
> **[查看交互式架构图](../diagrams/03-expert-system.html)**

## 职责概述

PrismClaw 的一级能力概念收敛为四个：**专家（Expert）**、**专家团（Team）**、**技能（Skill）**、**MCP 连接器（Connector）**。专家体系负责这四类能力从磁盘发现、校验、注册，到会话级作用域派生与运行期治理的完整链路。

核心约束：

- **专家是会话属性**，不是进程级开关。事实源是 `SessionHeader.expert_id`（`schema/agent/session.py`）；同一会话单专家互斥，选择与取消都只改写 header。
- **一次 run 只派生一份作用域**。`EnvironmentCatalog` 只组合当前已加载的 `expert_registry`，`build_session_scope()` 据此产出单一不可变 dataclass `Scope`，以 `kind = none | expert | rejected` 分派。人格、工具面、技能、子代理全部消费同一份，禁止各自重算；所有状态共用同一字段契约，被拒态工具面为空。
- **资产目录即启停事实**。专家/团队目录存在且成功加载即可用；删除对应专家/团队资产目录（或其中的包）即不可用，没有额外 YAML 启停名单。基础技能与专家包技能被删除后不再注册；不存在 `capability_policy` 的 `strict` / `defaults` / `bulk` / `overrides`，也没有策略热加载开关。部署裁剪必须作用于镜像内的部署源或每次启动全量同步之后，不能靠手工删一次持久 `assets/` 永久生效。
- **专家包不携带 hooks / MCP / LSP 声明，commands 可作为声明式能力加载**。进程内 hook 通道是独立的通用机制，专家只能通过包名参与作用域过滤。
- **新 run 的技能选择来自正文 chips**。`SessionHeader.selected_skill_ids` 只负责编辑器持久化与跨端同步；`RunRequest.designated_skills` 才是本轮 Scope 的技能快照，空列表同样覆盖旧 header。

## 架构总览

```
┌────────────────────────────────────────────────────────────────────┐
│                     Expert System 总览                              │
│                                                                    │
│  backend/.prismclaw/experts/<pkg>/                                │
│    .plugin/plugin.json  agents/*.md  skills/<name>/SKILL.md         │
│    PLUGIN.md                                                        │
│         │                                                          │
│         ▼                                                          │
│  ExpertDiscoveryEngine.discover()                                  │
│         │  ExpertID(name@experts)                                  │
│         ▼                                                          │
│  ExpertLoader + DeclarativeLoadStrategy                            │
│    _resolve_canonical_manifest → validate_expert_package           │
│    （禁止 hooks / MCP / LSP；commands 可选）                       │
│         │                                                          │
│         ├──────────────► ExpertRegistry（只读索引）                 │
│         └──────────────► ExtensionManager                          │
│                          └─ DescriptorRegistry                     │
│                             experts / skills / agents / commands   │
│                             （skills 以 owner:name 为注册键）       │
│         │                                                          │
│         ▼                                                          │
│  ExpertRegistry：资产目录即启停事实（无独立策略层）                │
│         │                                                          │
│         ▼                                                          │
│  EnvironmentCatalog.snapshot()（仅 expert_registry）               │
│         │                                                          │
│         ▼                                                          │
│  build_session_scope(header, catalog, selected_skill_ids)          │
│    → Scope(kind=none | expert | rejected)                          │
│    ├─ none（未选专家：全量工具面，非降级）                         │
│    ├─ expert（expert / persona_source / 受限工具面）               │
│    │    tool_surface（active / deferred / member）                 │
│    │    tool_owners（已选专家仅本包；未选专家为 chips 所属包）        │
│    └─ rejected（code + reason，空工具面）                          │
│         │                                                          │
│         ├─► ExpertPromptSlotCollector（agent md 剥 frontmatter → 人格）│
│         ├─► RuntimeCatalog / SkillRuntime（技能检索与激活）         │
│         ├─► TeamRegistry / TeamGuard（团队协作）                   │
│         └─► ConnectorRegistry / MCPClientManager（连接器）          │
└────────────────────────────────────────────────────────────────────┘
```

## 核心组件

### 1. 清单与身份

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/experts/paths.py` | 专家包清单路径常量（零依赖叶子模块） | `MANIFEST_REL_PATH = .plugin/plugin.json` |
| `engine/experts/manifest/expert_schema.py` | 专家包清单与 Agent MD 的加载期校验 | `ExpertPackageManifest`、`ExpertMember`、`ExpertTeamInfo`、`validate_expert_package` |
| `engine/experts/manifest/manifest.py` | 专家包 manifest 的不透明解析模型 | `ExpertManifest`、`parse_manifest` |
| `engine/experts/manifest/substitution.py` | 专家内容中的 `${VAR}` 变量替换 | `substitute_variables`、`build_expert_variables` |
| `engine/experts/registry/identity.py` | 专家包唯一标识 | `ExpertID`、`EXPERT_SOURCE`、`make_expert_id` |

`validate_expert_package()` 是包级唯一守门函数：校验名称 kebab-case、semver、`agentName` 命中 `agents/<agentName>.md` 且不为通用名 `team-lead`、团队 `teamInfo.leadAgent == agentName`、`displayDescription` 中文长度（40–50 仅为 warning）、`tags`/`quickPrompts` 恰好 3 项、团队 `teamInfo`/`members` 与 agent 文件一一对应，并在解析前显式拒绝 `hooks`、`mcp`、`mcpServers`、LSP 字段及 `hooks/`、`.plugin/mcp.json`、`.plugin/.lsp.json`、`.lsp.json` 路径。`commands` 与 `commands/` 允许声明和加载。`members[]` 只接受 `displayName`，未知字段直接拒绝；磁盘上实际存在的 `skills/` 与 `agents/*.md` 还必须被 manifest 声明完整覆盖，避免未登记能力被静默全量加载。

声明路径因部署裁剪而缺失时，容错按能力类型区分：`plugin.json` 的 `skills` 路径缺失只记录 warning 并跳过，包内其余专家与 agent 仍可加载；`agents` 声明路径缺失、lead / team member 的关键 Agent MD 缺失，以及团队 `leadAgent` / `memberAgents` / `members` 不一致仍属严格完整性错误，会导致包加载失败。

### 2. 发现、加载与注册

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/experts/loading/discovery_engine.py` | 只扫描专家包目录，产出可加载身份 | `ExpertDiscoveryEngine`、`ExpertLoader`、`ExpertDiscoveryResult` |
| `engine/experts/loading/load_strategy.py` | 加载策略接口与声明式实现 | `LoadStrategy`、`DeclarativeLoadStrategy`、`default_strategies` |
| `engine/experts/loading/_declarative_load.py` | 声明式包的结构化加载 | `_load_declarative_expert`、`_build_manifest_and_capability` |
| `engine/experts/loading/_manifest_parse.py` | 定位 `.plugin/plugin.json` 并触发包级校验 | `_resolve_canonical_manifest` |
| `engine/experts/loading/load_result.py` | 加载结果与结构化错误 | `ExpertPackage`、`PackageLoadResult`、`PackageError` |
| `engine/experts/loading/agent_loader.py` | Agent MD 读取接口 | `ExpertAgentLoader` |
| `engine/experts/registry/expert_registry.py` | 已加载专家包的只读索引，构造后不读盘 | `ExpertRegistry`、`ExpertRegistryIssue` |
| `engine/experts/registry/descriptors.py` | 四类描述符数据模型 | `ExpertDescriptor`、`SkillDescriptor`、`CommandDescriptor`、`AgentDescriptor` |
| `engine/experts/registry/registry.py` | 专家包能力注册表 | `DescriptorRegistry` |
| `engine/experts/lifecycle/state.py` | 生命周期状态机 | `ExpertLifecycleState`、`assert_transition` |
| `engine/experts/ingest/path_remap.py` | 路径重映射规则 | `DEFAULT_REMAP_RULES` |

`ExpertRegistry.get()` 支持 `expert.name` 与 `expert_id` 双键命中；跨来源命中同一 ID 视为歧义并抛 `EXPERT_ID_AMBIGUOUS`。`known_skill_ids()` 只从当前已加载的基础技能与专家包技能生成 qualified ID，供会话技能选择校验，不再为能力策略配置提供白名单。加载失败的包可通过 `issue_for()` 查询。

### 3. 能力注册与目录

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/execution/capabilities/extension_manager.py` | 专家包能力注册中心；manifest 保持裸名，注册键使用 `qualified_id(owner, name)` | `ExtensionManager`、`get_extension_manager` |
| `engine/execution/capabilities/catalog.py` | 运行期统一目录：技能、工具、子代理 | `RuntimeCatalog`、`SkillCatalogEntry`、`AgentCatalogEntry`、`SkillResolution` |
| `engine/execution/capabilities/assembly.py` | 从 provider / extension / 子代理注册表组装目录 | `assemble_capability_catalog` |
| `engine/execution/capabilities/discovery_runtime.py` | 按关键词检索工具 / 技能 / 子代理 | `ToolDiscoveryRuntime`、`SkillDiscoveryRuntime`、`SubagentDiscoveryRuntime` |
| `engine/execution/capabilities/delta_projection.py` | 每轮只投影「延迟工具解锁」增量 | `build_capability_delta_blocks` |

### 4. 会话作用域与选择

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/experts/scope.py` | 纯函数派生一次 run 的唯一作用域 | `build_session_scope`、`Scope`、`ToolSurface`、`tool_surface_for_expert` |
| `engine/experts/selection.py` | 会话级专家选择与取消 | `select_session_expert`、`get_session_expert_state`、`ExpertState` |
| `engine/experts/codes.py` | 统一错误码与异常 | `ExpertErrorCode`、`ExpertError` |

`build_session_scope()` 的判定顺序：激活来源合法性（仅接受 `user`）→ 注册表命中与加载状态（`EXPERT_NOT_FOUND` / `EXPERT_UNAVAILABLE`）→ 校验本轮技能快照，没有额外启停策略分支。历史会话引用已删除或加载失败的专家包时，由选择/作用域入口按实际情况返回 `EXPERT_NOT_FOUND` 或 `EXPERT_UNAVAILABLE`，不做旧 ID 别名或静默改选。已选专家时，快照出现其他已注册专家包的技能即返回 `EXTERNAL_SKILLS_CONFLICT`；本包已删除或未加载的 qualified skill 返回 `EXPERT_NOT_FOUND`，不静默丢弃，也不把外部包加入 `tool_owners`。会话技能选择的保存接口只拒绝“本次新增的未知技能”；资产裁剪前已持久化的失效或超过当前 20 项上限的 ID 允许原样保留或逐个删除，避免坏 ID / 历史超限阻塞清理。只要本次包含新增 ID，仍执行未知技能与 20 项上限校验，不能借历史数据绕过限制。失效 ID 不会因此变成可运行授权：下一轮若仍显式携带它，技能激活/Scope 校验仍会拒绝。无法识别来源的 MCP/全局命名空间不在此臆断为专家包，而由实际技能激活层解析。未选专家时才按 chips 组装当前仍存在且已加载的专家技能归属。最后落在单一 `Scope` 的三种 `kind` 之一：

- **`kind="none"`**：用户未选专家。工具面全量（`restricted=False`），但 `tool_owners` 仍只含本轮 chips 所属包——不是降级路径。
- **`kind="expert"`**：专家已激活且技能选择无外部冲突。`tool_owners` 只含当前专家包；`tool_surface` 受限，`persona_source` 指向 `agents/<agentName>.md`（缺失为 `None`），团队包额外暴露 `lead_agent`。
- **`kind="rejected"`**：选了但不可用。`reject` 携带 `code`、`expert_id`、`reason`，`tool_surface=EMPTY_SURFACE`，归属门控天然全拒。

新用户 run 由 `RunPreparer` 将 `request.designated_skills` 显式传入，空列表不会回退 header；恢复与确认续跑则从唯一持久输入 `TaskSpec.designated_skills` 重建，不把 `SessionHeader.selected_skill_ids` 的当前投影当作原任务授权。消费点直接读取 `scope.tool_surface`；只有 `session_scope is None` 才表示 headless / 未装配，不能与被拒态混用。

取消专家即把 `expert_id` 置空，并在 `last_user_prompt_expert_selection` 保留取消前的选择；没有 pending 标记，也不注入取消文案。

### 5. 人格注入

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/experts/prompt_slot.py` | 生成专家人格槽位文本（frontmatter 剥离） | `ExpertPromptSlotCollector`、`strip_expert_agent_frontmatter`、`emit_event` |
| `engine/execution/query/context_preparation.py` | 人格按不可剔核预算（`s_budget` 剩余空间）分层截断或清零占位，两遍实测收口 | `EXPERT_PROMPT_TRUNCATED`、`_EXPERT_PERSONA_DEGRADED`、`_truncate_persona_layered` |

注入内容 = 剥离 YAML frontmatter 的 `agents/<agentName>.md` 正文，经 `_wrap_xml("expert_persona", …)` 包裹进冻结 prompt 的 `expert` 段（位于 `data_safety` 之后、不可剔）。旧「Role 覆盖」英文前缀与人格拼接函数**已删除**——不再拼接任何前缀，`<expert_persona>` 覆盖 `<role>` 身份的规则由 principles 层级表承担。人格预算守卫（`context_preparation`）：`zone_resolve` 先解析几何（`s_budget` = 档位比例 × 窗口，0.20/0.25/0.30），两遍实测壳长；**不可剔核**（truncatable=False 段合计 `core_cost`，含 persona 包裹开销）超 `s_budget` 时 persona 只占剩余空间 `available = s_budget −（core_cost − persona 本体）`——可剔尾部（workspace_env/reference_sources/catalogs/bootstrap）不与人格竞争，由壳段尾裁撤除；≥200t 走 `_truncate_persona_layered` **分层截断**（按空行分块、示例/背景/附录类关键词块先撤，保角色头 + 交付/工具规则；仍超退化 `truncate_by_tokens` 保头兜底），<200t 清零并置 `_EXPERT_PERSONA_DEGRADED` 占位（`<expert_persona>` 段仍渲染），两分支均发 `EXPERT_PROMPT_TRUNCATED` 事件（**替代**旧「超窗即整段置空」事件）；`fixed_prompt_tokens` = 尾裁后实测壳长真值（`zone_complete` 不做 `min()` 封顶，核超限真值入账）。Agent 与技能、命令共用路径重映射和 `${PRISMCLAW_PLUGIN_ROOT}` / `${PRISMCLAW_PLUGIN_DATA}` 变量替换。加载期处理已注册 Agent；主专家人格槽每轮仍从 `Scope.persona_source` 指向的磁盘文件重读，使本地人格修订无需重启即可生效，并重跑默认规则与变量替换。人格源路径由 `Scope.persona_source` 指向；专家不可用时 `Scope.kind="rejected"`，人格槽返回空串并上报 `EXPERT_UNAVAILABLE`。

### 6. 技能

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/execution/skills/runtime.py` | 技能执行策略构建与调用 | `SkillRuntime.build_skill_execution`、`invoke`、`resolve_skill`、`_ensure_body_loaded` |
| `engine/execution/skills/selection.py` | 会话技能勾选（上限 20） | `replace_session_skill_selection`、`MAX_SELECTED_SKILLS` |
| `engine/execution/skills/expert_utils.py` | 从 `SkillSource.EXPERT` 清单反解专家包名 | `_resolve_expert_name` |
| `engine/execution/skills/agent_adapter.py` | 技能清单与子代理清单互转 | `derive_skill_agent_name`、`build_agent_manifest_from_skill` |
| `engine/execution/skills/skill_dispatch.py` | 工具结果后的技能上下文注入与策略执行 | `_apply_context_modifiers_from_results`、`ContextInjection` |
| `engine/execution/skills/doc_inline.py` | 内嵌技能 body 引用的文档 | `_inline_referenced_docs` |
| `engine/execution/skills/profile_loader.py` | 从当前 descriptor 的真实包根读 `PLUGIN.md`（回退 `README.md`） | `_load_expert_profile` |

技能 manifest 调用名为裸名，注册表键与 API id 为 `qualified_id(expert_name, name)`；`SkillSource` 取值为 `bundled` / `expert` / `mcp` / `project` / `personal` / `managed` / `workspace` / `builtin`（`schema/agent/domains.py`，存储字段与 Web 分组共用同一枚举）。技能归属按包计算：已选专家只允许本包，未选专家按本轮 chips 所属包计算。`derive_skill_view(scope, entries)` 只处理 Scope、已加载条目与同名冲突，不接收策略参数，产出单一 `surface`，检索面与激活面因此一致。三层披露与检索细节见 [02-skill-system.md](02-skill-system.md) 的「渐进披露与会话选择」。

技能可见性只有一个来源：本轮的专家 Scope（`tool_owners`）。`SkillView` 只暴露一份 `surface`，用户侧与模型侧读同一份候选集，不再有「用户可见 / 模型可见」两套过滤——同一技能要么整体在域内可见，要么整体不可见。跨端（选择器、斜杠菜单、模型检索）因此天然一致。资产删除决定技能是否还存在于当前 catalog；Scope 决定现存技能对本轮是否可见，两者不是同一层。`preload_skills` 对已不在当前资产/catalog 的声明 warning 并跳过；若技能仍存在但越出当前 Scope，则按 `skill_not_in_scope` 报错。

### 7. MCP 连接器

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/mcp/connectors.py` | `backend/configs/mcp.json` 的唯一只读视图与启用判定 | `ConnectorRegistry`、`DEFAULT_MCP_CONFIG_PATH` |
| `engine/mcp/client_manager.py` | 连接生命周期与工具注册 | `MCPClientManager` |
| `backend/configs/mcp.json` | 部署级连接器配置 | `connectors` 段 |

`ConnectorRegistry` 拒绝未知顶层键，要求每个连接器条目可被 `McpServerConfig` 校验；`servers` 只返回 `enabled` 项。连接器工具不进入专家工具白名单，而是按专家包作用域单独治理。

### 8. 团队与子代理

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/execution/tools/expert_mode.py` | 团队工具面常量事实源（scope.py 引用） | `TEAM_LEAD_TOOLS = {sub_agent, subagent_control}`、`DEFERRED_TEAM_TOOLS = {team_create, team_delete}`、`EXPERT_MODE_TOOLS` |
| `engine/experts/scope.py` | 按团队身份组装工具面（lead 含派发工具，成员不含） | `tool_surface_for_expert` |
| `engine/subagent/tool.py` | lead 派发成员的唯一入口（`sub_agent`，`agents[]` 每项 `{agent_name, task}`） | `SubAgentTool` |
| `engine/subagent/control_tool.py` | lead 管理已派发成员（`subagent_control`，按 `(agent_id, task_id)` 寻址） | `SubagentControlTool` |
| `engine/subagent/team_registry.py` | run 级团队注册（Redis）与团队清单读取 | `TeamRegistry`、`TeamRegistration`、`get_team_registry`、`load_team_manifest` |
| `engine/subagent/team_guard.py` | 派发前的团队边界校验 | `guard_dispatch`、`TeamGuardError` |
| `engine/subagent/team_tools.py` | 团队注册/删除工具（声明为延迟工具；lead 不手动调用，注册由 preparer 自动完成） | `TeamCreateTool`、`TeamDeleteTool` |
| `engine/subagent/tool_surface.py` | 子代理工具面裁决（无作用域取 `EXPERT_MODE_TOOLS`，成员取 `member` 面，lead 取 `active` + `deferred` 面） | `SUBAGENT_TOOL_SURFACE`、`resolve_subagent_surface` |
| `engine/subagent/definition/manifest.py` | 子代理定义；预加载技能与按成员灰度的受控交接开关 | `AgentManifest.preload_skills`（alias `skills`）、`handoff_submission_enabled`（alias `handoffSubmission`） |
| `engine/subagent/prompting.py` | 成员预加载技能解析与系统提示拼装 | `resolve_preloaded_skill_context`、`compose_subagent_system_prompt` |
| `engine/execution/loop/preparer.py` | 团队专家 run 准备期自动注册团队（lead 不手动创建） | `RunPreparer._prepare` |

团队约束：

- 成员之间不可互相连接。派发统一走 `sub_agent`；`SubAgentTool` 在派发前经 `guard_dispatch()` 校验，对 `is_member` 或调用者非 lead 一律抛 `TEAM_SPAWN_BY_MEMBER`。
- 团队由系统自动注册：`RunPreparer` 在 run 准备期读取 `teamInfo` 并调用 `TeamCreateTool.register()`，包内提示词不出现手动建团指令。团队注册与派发通过 `get_agent_entry(name, expert_name=team_name)` 按当前包解析 canonical 或裸 Agent ID；跨团重复的角色 ID 不会互相混淆。
- 成员工具面固定为 `EXPERT_MODE_TOOLS`，不派发、不控制其他子代理；`team_create`/`team_delete` 属 `DEFERRED_TEAM_TOOLS` 延迟面。
- 成员预加载技能：专家包加载期先按本包实际技能集合过滤 Agent MD 的 `preload_skills`，被裁掉的声明记录 warning 并移除。运行时有当前包 owner 时只解析本包 qualified id，不得回退到基础技能或其他包的同名裸技能；无 owner 的核心 Agent 才保留裸名解析。已加载声明若因 owner / Scope 不匹配而不可见，仍抛 `skill_not_in_scope`。
- 专家包 Agent 的 `AgentCatalogEntry.expert_root` 指向实际包根，供子代理结果聚合读取该包的 `references/handoff-schema.json`。这是运行时校验的数据定位，不意味着按专家 ID 写死业务分支；未配置该 schema 的包返回 `not_configured`。

### 9. 资产可用性、读侧快照与治理

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `infra/prismclaw_home.py` | 启动时把项目内 `backend/.prismclaw` 全量覆盖到 `~/.prismclaw/assets`，并校验同步结果 | `sync_prismclaw_home`、`SyncResult` |
| `infra/environment_catalog.py` | 只组合当前已加载专家注册表的读侧快照入口 | `EnvironmentCatalog`、`EnvironmentCatalogSnapshot` |
| `engine/execution/loop/deps.py` | 运行依赖上的作用域构建门面 | `ExpertBundle.build_session_scope` |
| `engine/execution/loop/tools.py` | 工具归属越权拦截 | `allowed_tool_owners_denied` |
| `engine/toolkit/registry/governance.py` | 工具治理与归属过滤 | `ToolOwnerReducer`、`owner_allowed()`、`allowed_tool_owners` 过滤 |

治理语义：`Scope.tool_owners` 在专家会话中只含当前专家包，在无专家会话中含显式勾选且仍存在的专家技能所属包；被拒态为空。未注册的工具名在治理规范化阶段被丢弃，不进入可见工具集；工具实际归属不在允许集合内时，调用以 `allowed_tool_owners_denied:<owner>` 阻断（fail-closed）。`select_session_expert()`（含幂等返回与切换成功返回）和 `get_session_expert_state()` 都经同一 Scope 构造 `unavailable_reason`，因此历史外部技能选择、本包失效或已删除技能会立即显示明确原因，不会静默清空专家或直到运行时才暴露。

启动同步的源目录解析为项目根下的 `backend/.prismclaw`；容器等布局没有 `backend/` 前缀时回退到项目根的 `.prismclaw`。同步先清空 `~/.prismclaw/assets`（保留目录 inode），再复制源树，排除 `.work/`、`.bash_state`、`__pycache__/`、`*.pyc` 等运行时产物，并逐文件校验一致性；源目录缺失、复制失败或漂移会阻止启动。它不是增量同步，也不保留手工放进 `assets/` 的额外文件。因此企业/私有化裁剪必须修改部署源或镜像内容，或在**每次全量同步之后**执行；只删除持久卷中的某个包，下次应用启动会被部署源重新覆盖。

### 10. 装配与热更新

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `assembly/experts/expert_lifecycle.py` | 构建 runner 级专家运行时 bundle | `ExpertLifecycleManager`、`ExpertRuntimeBundle`、`ExpertRuntimeCandidate` |
| `assembly/experts/runtime_assembly.py` | 冷启动组装运行时与目录快照 | `build_expert_runtime`、`ExpertRuntimeAssembly` |
| `assembly/experts/load_wiring.py` | 发现 + 加载流水线接线 | `assemble_expert_load_result` |
| `assembly/experts/agent_manifest_loader.py` | Agent MD 的默认加载实现 | `DefaultExpertAgentLoader` |
| `assembly/experts/reload_service.py` | 运行时重建与应用 | `reload_expert_runtime`、`reload_app_expert_runtime`、`sync_expert_lifecycle_settings` |
| `assembly/runtime_coordinator.py` | 订阅发布文档并重载运行时 | `ModuleRuntimeCoordinator`、`collect_local_package_roots` |
| `infra/config/module_release.py` | 版本化发布文档与 checksum | `ReleaseDocument`、`ModuleReleaseStore`、`create_release_document`、`build_local_release_document` |

`ReleaseDocument{version, packages, metadata, checksum}` 的 checksum 覆盖 `packages + metadata`（规范化 JSON），不含 `version`。文档与 package 对象均采用严格字段集合，未知字段（包括旧 `capability_policy`）直接以 `RELEASE_SCHEMA_INVALID` 拒绝；旧 checksum 算法也不兼容，因此旧发布文档不能被新消费端读取。发布端与消费端必须同批升级，并由升级后的发布端重新生成、发布文档，不能只提升 `version`。`fetch_current()` 遇到 schema 不兼容的当前文档时按“无当前发布”处理并告警；旧 checksum 导致的 `RELEASE_CHECKSUM_MISMATCH` 仍抛出并由协调器记录。两种情况都会使控制面保持未就绪直到重新发布。热更新链路：发布文档 → `ModuleRuntimeCoordinator`（pubsub + 30s 轮询）→ 校验本地 shipped 包集合与 hash → 重建 `ExpertRuntimeBundle` → 重建只指向新 `expert_registry` 的 `EnvironmentCatalog`，并通过 lifecycle generation 使 workspace 级缓存失效。本地资产集合发生增删时，发布清单与各 worker 的 `package_roots` 必须同批更新；不能沿用旧清单期望“删除包自动热生效”。

### 11. 通用进程内 Hook 通道

专家包**不声明** hooks，但引擎保留一条独立的进程内 hook 通道，供全局行为扩展与平台能力使用：

| 文件 | 职责 | 关键符号 |
|------|------|---------|
| `engine/hooks/__init__.py` | Hook 注册、事件枚举与分发 | `HookRegistry`、`HookDispatcher`、`HookEvent`、`AgentHook` |
| `engine/hooks/schema.py` | Hook 输入/输出契约 | `HookContext`、`HookResult`、`HookOutcome`、`PermissionDecision`、`HookDecision` |
| `engine/hooks/handlers.py` | Handler 统一接口 | `HookHandler` |

`HookDispatcher.dispatch(..., active_experts=...)` 支持按专家包名过滤：`active_experts` 为 `None` 时全部执行；否则归属包不在激活集的 handler 被静默跳过，全局 handler 恒执行。

## 专家包磁盘结构

```
backend/.prismclaw/experts/<pkg>/
├── .plugin/plugin.json     # 清单（固定路径）
├── PLUGIN.md               # 包级指令 / 执业档案（读取时回退 README.md）
├── agents/
│   └── <agentName>.md      # 成员定义：frontmatter + 人格正文
├── skills/
│   └── <name>/SKILL.md     # 技能定义
└── avatars/                # 头像等静态资源
```

清单固定位于 `.plugin/plugin.json`，其它路径与目录不参与识别。必填字段（节选）：`name`、`version`、`description`、`expertType`（`agent` / `team`）、`agentName`、`displayName`、`profession`、`displayDescription`、`avatar`、`categoryId`、`categoryName`；团队包另需 `teamInfo{leadAgent, memberAgents}` 与 `members[]`；成员展示名使用双语 `displayName`。

禁止项：`hooks` / `mcp` / `mcpServers` 字段，LSP 相关字段与 `.plugin/mcp.json`、`.plugin/.lsp.json`、`.lsp.json` 文件；`commands` 字段与 `commands/` 目录允许。Agent MD 禁止声明 `tools` / `allowed_tools` / `allowedTools`，且 `name` 必须等于文件名。成员可声明 `handoffSubmission: true` 以启用 `submit_handoff` 竖向切片；该开关只改变当前成员的提交协议与终态，不是全团 DAG 或全员必跑配置，未声明时使用通用结果 envelope。

`categoryId` / `categoryName` 必须使用封闭词表中的成对值，避免同一类别在前端出现多个名称。词表及其测试属于专家目录的内容治理配置，具体分类、专家包数量和包清单以 `backend/tests/engine/experts/test_category_vocabulary.py` 与 `backend/.prismclaw/experts/` 的实际资产为准，不在本架构文档中复制易过期的业务枚举。

### 医疗专家目录

医疗包按可独立交付的工作结果划分。当前运行目录为 16 个专家和 2 个专家团：

| 类别 | 专家 / 专家团 |
|---|---|
| 临床诊疗 | `record-med`（智能病历）、`case-analysis-med`（病例分析）、`medication-safety-med`（用药安全）、`patient-education-med`（患者告知）、`medical-evidence-med`（医学证据） |
| 医学翻译 | `translation-med` |
| 医学科研 | `literature-review-med`、`study-design-med`、`biostatistics-med`、`medical-writing-med`、`clinical-research-team`（临床研究方案专家团） |
| 健康与心理 | `wellness-med`、`psych-counseling`、`tcm-classics` |
| 医疗合规审计 | `compliance-med` |
| 医疗合同审查 | `contracts-med` |
| 医疗信息化 | `informatics-med` |
| 病历质控 | `record-quality-team`（病历质控专家团） |

`record-med` 负责全景病历、结构化字段和事实性病历草稿，不提供诊断、治疗或预后结论。`medical-evidence-med` 只分析用户提供且可核对的资料；全库检索和原文定位入口建成前，不得承诺知识库检索，但可分析用户已提供的资料。用药安全包不内置未经逐条来源审核的自动相互作用或过敏风险数据库。

16 个医疗专家和 2 个专家团与其他包遵循同一规则：对应目录存在、关键文件完整且成功加载，就会出现在专家目录中并可被核心对话、直接选择和 Agent 协作使用；**是否存在独立业务工作台不作为可用前提**。不存在通过 `strict`、`defaults`、`bulk` 或 `overrides` 为这些包单独维护启停名单的机制。

这里的“可用”只表示可被核心选择和调用，**不等于全部真实样例、临床有效性、外部系统、伦理/注册、统计复核或第三方许可已验收**。未接通的知识库、FHIR/EHR 等外部能力不得因专家包可加载而宣称可用，完整科研四阶段团队流程也不得承诺一键完成。若部署方确需停用某包，应从部署源或镜像中删除对应包目录，或在每次全量资产同步之后执行裁剪；完成运行时重载后该包不再出现在 `/api/experts`，直接选择按加载/删除事实返回 `EXPERT_NOT_FOUND` 或 `EXPERT_UNAVAILABLE`。只手工删除持久 `~/.prismclaw/assets/experts/<pkg>` 不能永久生效，下次应用启动的全量同步会恢复它。

医疗工作台的显式交接 ID 集中在 `frontend/subpackages/medical/src/data/expert.ts`：智能病历使用 `record-med` + `record-med:panoramic-record-html`，医学翻译使用 `translation-med` + `translation-med:medical-translation`；首页推荐问题只携带专家 ID。`frontend/tests/domain-handoff.test.mjs` 逐项核对这些常量、推荐项与真实 manifest、主 Agent 技能声明及 SKILL.md。病历页有附件时固定要求全景病历 HTML，纯粘贴时固定要求可核对文字稿；翻译页输入框内提供四个语言方向，缺省为“中文 → English”，交付形式固定为双语对照。两页均不显示任务设置表单，也不持久化任务选项；语言方向只写入交接 `text`，不新增为 handoff 字段。

### 包独立性审计

`backend/tests/engine/experts/audit_expert_independence.py` 对专家包执行物理路径、预加载、团队成员和文本引用审计；法律域逐项豁免清单位于同目录的 `legal_expert_independence_allowlist.json`：

```bash
conda run -n pyclaw python backend/tests/engine/experts/audit_expert_independence.py --domain medical
conda run -n pyclaw python backend/tests/engine/experts/audit_expert_independence.py --domain legal
```

专家自有资产遵循**包内完整**边界：Agent、技能、脚本、模板、schema 和测试夹具由本包携带，不得把其他专家包目录作为运行时依赖；Python、PrismClaw 核心、MCP、沙箱与系统命令属于平台依赖。不同包允许重复脚本和独立演进，不要求哈希一致或自动同步；修复安全、证据绑定或字段协议缺陷时，应排查 `source_ledger.py` 等全部副本并记录移植结论。运行指令使用本包 `${PRISMCLAW_PLUGIN_ROOT}`，不得通过 `../other-expert` 或 experts 根拼接外包路径。技能正文加载时展开该变量；bash 执行统一使用运行时注入的 `$PRISMCLAW_PYTHON`，不要依赖部署镜像中不存在的 conda。不会经过内容管线展开的 README 示例使用 `$PRISMCLAW_SKILL_DIR`，多技能同时激活时必须传 `skill_ref` 消歧；conda/pytest 只属于开发环境自测。

审计按操作子句判断语境：正向执行外部脚本、读取外部资产或跨包转交必须失败；“不得读取/调用外部路径”等针对具体操作的否定说明允许；无法判定的真实外部路径按 error finding 输出，不静默放行。`${PRISMCLAW_PLUGIN_ROOT}` 下的 `scripts/` 运行引用还会检查目标文件存在且解析后仍在本包内。测试中的 `assertNotIn` / `not in` 边界断言不作为执行依赖。真实 legal 资产由 CI 直接执行上述审计；`0 error` 只代表静态规则未发现问题，不替代单包 CLI、实际加载文本和真实运行验收。台账 CLI 是按需离线校验，不是通用生产 completion gate；Task23 执行器位于 `benchmarks/legal/evaluation/`，其自动收据导出与后验收只覆盖显式设置 `requires_claim_ledger` 的案例，当前评分器固定加载 `legal-document` 副本，不能据此声称其他案例或 `contract-dispute-team` 已自动接入。

医疗审计不允许通过 allowlist 豁免已知包 ID、跨包 `owner:skill`、越界路径或执行性转交；已退出运行目录的旧包 ID 也不能作为外部引用重新进入运行包。

### 病历 HTML 的可重复构建

`record-med:panoramic-record-html` 提供 `scripts/build_record_page.py`：模型先把已核实的患者、来源、风险、指标、冲突、缺失项和时间轴写入 `tool_results/record-facts.json`，再由构建器从无演示病例的 `panoramic-record-blank.html` 一次性生成自包含页面并调用 `check_output.py`。构建器在写 HTML 前集中报告年龄、风险等级、趋势点与参考区间错误，再校验来源引用、未知字段、时间轴类型和病灶模式，避免逐段读取/替换约 1500 行母版耗尽工具预算。`risks[].level` 仅接受 `d/w/o`；趋势点数值必须是数字，缺失数值的点直接删除且不得转 `0`，有效点不足两个时不生成趋势序列。

页面模式与校验一致：`lesion-map` 必须有性别和有效针点；`no-lesion` 删除整个 `.figure-card`，在实际 `.split` 元素上添加 `split--single`，且模板必须提供对应单列 CSS。空图卡、只在无关元素出现类名或缺少 CSS 都会 FAIL。时间轴只记录有日期依据的实际事件，资料缺口进入 `missing_items`，不得套用报告日期生成“病理待确认/用药待确认”事件。该工具只负责呈现与结构校验，不推断诊断、冲突或参考范围；医学事实忠实度仍需独立评分。

### 临床研究团队的编排边界

`clinical-research-team` 区分两种深度：只有研究设想、缺少版本化方案和数据字典时，默认由证据、临床、统计、伦理四名成员**一次并行**给出关键缺口、冲突和最小下一步，主理人随即汇总；只有用户提供可定位的方案版本并明确要求完整方案/SAP/伦理核对时，才进入 P1–P5 四阶段。完整四阶段仍存在主理人重复补读和预算耗尽风险，不作为已验证的一键流程，也不把“形成完整方案草稿”作为无条件快捷承诺。多成员内联结果受整次调用字符预算约束，完整 handoff 保留在 `metadata.results` 与持久化会话，成员产物通过 `child_artifact_locator` 只读定位；裁剪不删除成员状态、失败信号、未决项和证据 ID。

### 第三方许可状态

`nature-*` 五个技能未进入运行包，随附材料不足以证明复制、修改、再分发或商用条件。中医包中的倪海厦讲义/蒸馏语料及 `jangviktor/nihaixia`、`MulanPSL-2.0` 线索仍待核对原始上游与衍生文本授权；顶层 Apache-2.0 文本不等于覆盖全部第三方语料。`medical-writing-med` 的第三方声明同样保留写作资产逐项核验要求。未解除前，相关资产不得声明可商用或可对外再分发；专家包运行时启用不等于第三方资产已获商用或再分发授权，发布前仍须按实际使用方式完成合规处理。

## 关键数据流

### 冷启动装配

```
build_expert_runtime()
  → ExpertLifecycleManager.get_bundle()
  → assemble_expert_load_result(directories)
      → ExpertDiscoveryEngine.discover() → ExpertID 列表
      → ExpertLoader + DeclarativeLoadStrategy
      → _resolve_canonical_manifest() → validate_expert_package()
  → ExpertRegistry(load_result.all_experts, issues)
  → ExtensionManager.load_from_load_result()
  → EnvironmentCatalog(expert_registry=ExpertRegistry)
```

### 会话选择与取消

```
select_session_expert(session_id, expert_id)
  ├─ expert_id 非空：registry.get / issue_for 判定加载可用性 → header.expert_id = name
  │                   → 发布 ExpertStateChanged(active)
  └─ expert_id 为空：header.expert_id = None, suppressed = True
                      → 发布 ExpertStateChanged(suppressed) + ExpertCancelled
```

### 一次 run 的作用域派生

```
chat_runner 从正文 chips 提取 RunRequest.designated_skills
  → RunPreparer（新 run 传本轮快照；确认/恢复传 None）
  → EnvironmentCatalog.snapshot()
  → build_session_scope(SessionHeader, catalog, selected_skill_ids=snapshot)
      → _activation_rejection()      # 仅允许 user 来源
      → ExpertRegistry.get()         # EXPERT_NOT_FOUND / EXPERT_UNAVAILABLE
      → 本轮技能快照归属/缺失校验   # EXTERNAL_SKILLS_CONFLICT / EXPERT_NOT_FOUND
      → Scope.kind：
          ├─ rejected(code, expert_id, reason)
          ├─ none(全量工具面, tool_owners)
          └─ expert(tool_surface_for_expert(), tool_owners, expert, persona_source)
  → ToolContext.session_scope = Scope（消费点直接读 scope.tool_surface）
  → ToolContext.skill_view() 按需派生，不缓存 lead 视图给 member
  → 团队专家：TeamCreateTool.register(...)
```

### 人格注入

```
SessionHeader.expert_id
  → ExpertPromptSlotCollector.collect(session)
  → resolve_expert_prompt(expert_id, expert_name_hint)
  → strip_expert_agent_frontmatter(agent_md)     # 唯一人格正文来源，无前缀拼接
  → context_preparation 预算守卫（两遍实测，阈值=s_budget 剩余空间）
      available ≥ 200t → _truncate_persona_layered 分层截断 + EXPERT_PROMPT_TRUNCATED
      available < 200t → 清零置 _EXPERT_PERSONA_DEGRADED 占位 + EXPERT_PROMPT_TRUNCATED
```

### 技能检索与激活

```
skills_section      → 项目技能逐个列名（EXPERT_MEMBER 整段省略）
experts_section     → marketplace_summaries（`<experts>` 包名 + 中文定位，嵌于 `<catalogs>` 内）
skill_search        → view.surface.by_qualified_id → owner:name / 裸名
activate_skill      → resolve_designated_in_scope(view, 完整引用)
auto activation     → resolve_in_scope(view, 唯一裸名)（仅首轮内部单查路径）
designated chips    → resolve_designated_in_scope(view, qualified id / 裸名)
                    → SkillRuntime.build_skill_execution() → RuntimeControlArtifact
```

### 团队协作

```
团队专家会话启动
  → load_team_manifest() → teamInfo(leadAgent, memberAgents)
  → preparer 自动注册：TeamCreateTool.register() → TeamRegistry(Redis, session+run 作用域)
  → lead 经 sub_agent 派发成员（agents[] = {agent_name, task}）→ guard_dispatch()
      ├─ 成员/非 lead 调用 → TEAM_SPAWN_BY_MEMBER
      ├─ 未注册团队 → TEAM_NOT_CREATED
      └─ 成员不属于当前包 → TEAM_MEMBER_NOT_IN_PACKAGE
```

### 热更新

```
ReleaseDocument(version, packages, metadata, checksum)  # checksum = SHA-256(packages + metadata)
  → ModuleReleaseStore.publish() / publish_and_wait()
  → ModuleRuntimeCoordinator（pubsub 订阅 + 30s 轮询）
  → validate_local_packages(document, package_roots)
  → 重建 ExpertRuntimeBundle（ExtensionManager / ExpertRegistry / SkillProvider）
  → 重建 EnvironmentCatalog（读侧快照必须指向新注册表）
  → refresh_runner_capabilities()
```

## 对外接口

| 接口 | 函数 / 类 | 说明 |
|------|----------|------|
| 会话选择 | `select_session_expert()` | 设置或取消会话专家 |
| 会话状态 | `get_session_expert_state()` | 读取 `expert_id` / 来源 / 抑制标记 / 勾选技能 |
| 作用域 | `build_session_scope()`、`ExpertBundle.build_session_scope()` | 一次 run 的单一 Scope；本轮 chips 显式交接 |
| 人格 | `ExpertPromptSlotCollector.collect()` | 生成 `<expert_persona>` 正文（agent md 剥 frontmatter，无前缀） |
| 专家目录 | `ExpertRegistry.get/list_experts/known_skill_ids/issue_for` | 只读索引、已加载技能 ID 与加载问题查询 |
| 运行时构建 | `ExpertLifecycleManager.get_bundle/rebuild/build_candidate/commit` | bundle 生命周期 |
| 能力注册 | `ExtensionManager.iter_skill_descriptors/iter_agent_descriptors` | 技能与子代理描述符 |
| 技能解析 | `derive_skill_view()`、`resolve_in_scope()`、`resolve_designated_in_scope()` | 当前 Scope 内的统一 surface 与精确解析 |
| 技能执行 | `SkillRuntime.build_skill_execution()`、`invoke()` | 构建并执行技能策略 |
| 技能勾选 | `replace_session_skill_selection()` | 上限 20，按当前目录与包归属校验 |
| 团队 | `TeamCreateTool.register()`、`TeamDeleteTool` | 注册 / 删除 run 级团队（注册由 preparer 自动完成） |
| 团队派发 | `SubAgentTool`（`sub_agent`） | lead 派发成员，`agents[]` 每项 `{agent_name, task}` |
| 成员管理 | `SubagentControlTool`（`subagent_control`） | lead 按 `(agent_id, task_id)` 管理已派发成员 |
| 团队校验 | `guard_dispatch()` | 派发边界校验 |
| 连接器 | `ConnectorRegistry.settings()` | 读取部署级 MCP 配置 |
| 资产同步 | `sync_prismclaw_home()` | 每次启动全量覆盖 `backend/.prismclaw` → `~/.prismclaw/assets` |
| 读侧快照 | `EnvironmentCatalog.snapshot()` | 仅返回当前 `expert_registry` |
| 热更新 | `reload_expert_runtime()`、`ModuleReleaseStore.publish()` | 重建运行时与发布文档 |
| 包校验 | `validate_expert_package()` | 专家包结构守门 |

## 依赖关系

```
engine/experts/
  ├── paths.py                → (零依赖)
  ├── codes.py                → (零依赖)
  ├── registry/identity.py    → (零依赖)
  ├── manifest/expert_schema.py → registry/identity.py, schema/shared, subagent/definition/manifest.py
  ├── manifest/manifest.py    → registry/identity.py
  ├── loading/discovery_engine.py → load_strategy.py, load_result.py, paths.py, identity.py
  ├── loading/load_strategy.py → _declarative_load.py, agent_loader.py, load_result.py
  ├── loading/_manifest_parse.py → manifest/*, expert_schema.py, paths.py
  ├── registry/expert_registry.py → load_result.py, codes.py
  ├── registry/registry.py    → descriptors.py
  ├── selection.py            → codes.py, load_result.py, expert_registry.py, scope.py,
  │                             trajectory/bus, environment_catalog.py, session.py
  ├── scope.py                → codes.py, load_result.py, expert_registry.py,
  │                             environment_catalog.py, session.py
  ├── prompt_slot.py          → codes.py, session.py, trajectory/bus
  └── ingest/path_remap.py    → (路径规则)
```

跨包依赖：

- `engine/execution/capabilities/` — 目录组装、技能/工具/子代理检索与增量投影。
- `engine/execution/skills/` — `SkillRuntime`、技能激活与遵从度。
- `engine/execution/loop/` — `engine/execution/loop/preparer.py` 派生作用域并注册团队工具；`engine/execution/loop/tools.py` 做归属拦截。
- `engine/subagent/` — 团队注册、派发校验、成员工具面、预加载技能。
- `engine/hooks/` — 独立通用 hook 通道，按专家包名过滤。
- `engine/mcp/` — 连接器注册表与客户端管理。
- `infra/prismclaw_home.py`、`infra/environment_catalog.py`、`infra/config/module_release.py` — 启动资产全量同步、读侧快照、发布协议。
- `assembly/experts/` — 冷启动装配、运行时重建与热更新接线。
- `schema/agent/session.py` — `SessionHeader` 的专家字段事实源。

## 配置项

| 配置项 | 位置 | 默认值 / 取值 | 说明 |
|--------|------|---------------|------|
| 能力可用性 | 部署资产目录（运行时为 `~/.prismclaw/assets/{experts,skills,agents}`） | 目录存在且加载成功即可用 | 无 `capability_policy.yaml`，无 `strict` / `defaults` / `bulk` / `overrides`，无策略热加载开关；删除资产即从当前目录消失 |
| 启动资产同步 | `infra/prismclaw_home.py` | 每次启动先清空再全量复制 | 源为 `backend/.prismclaw`（无此前缀时回退 `.prismclaw`）→ `~/.prismclaw/assets`；手工裁剪持久 assets 会在下次启动被覆盖 |
| MCP 连接器 | `backend/configs/mcp.json` | `connectors` 对象 | 唯一连接器来源，未知顶层键报错 |
| 专家包根目录 | `settings.experts.asset_experts_dir` | `~/.prismclaw/assets/experts` | 专家包扫描根 |
| 项目技能目录 | `settings.skills.workspace_skills_dir` | — | 三层披露第一层的项目技能来源 |
| 子代理资产目录 | `settings.subagent.asset_subagents_dir` | — | 核心子代理扫描根 |
| 清单相对路径 | `MANIFEST_REL_PATH` | `.plugin/plugin.json` | 声明式加载识别条件 |
| Agent MD 目标 / 上限 token | `engine/experts/manifest/expert_schema.py` | 2000 / 4000 | 超出上限拒绝加载，超目标仅告警 |
| 中文简介长度 | `engine/experts/manifest/expert_schema.py` | 建议 40–50 字 | 超出仅 `warning` |
| 技能勾选上限 | `engine/execution/skills/selection.py` | 20 | `MAX_SELECTED_SKILLS` |
| `<experts>` 目录常态上限 | `engine/execution/request/system_prompt.py` | 12 | `_EXPERTS_DIRECTORY_WARN_LIMIT`；超限仅 `logger.warning` 观测（非事件），全量列出、不截断列名 |
| Hook 分发超时 | `engine/hooks/__init__.py` | 30.0s | `DEFAULT_DISPATCH_TIMEOUT` |
| 发布轮询间隔 | `ModuleRuntimeCoordinator` | 30.0s | 同时订阅 Redis 失效频道 |
