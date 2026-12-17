# 专家推荐机制落地方案（三阶段）

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-17 |
| 目标 | ① 触发率从 ≈0 修到可用；② 工具名副其实(`search_plugins` → `search_experts`)；③ 去掉空转的技能壳 |
| 状态 | 待评审；**未改任何生产代码** |
| 关键顺序 | 阶段 1 必须先验证成功,才能做阶段 2/3——否则判据会在触发率修好前失去宿主 |

---

## 0. 为什么是三阶段、为什么这个顺序

| 阶段 | 做什么 | 为什么这个顺序 |
|---|---|---|
| 1 | 方案 B:用户消息侧一次性提示,修触发率 | 隔离变量,只改"判据投放位置"一件事,用真实链路验证 |
| 2 | 判据搬家:从 SKILL.md description 移到工具自身 | 先有阶段 1 成功证据,否则搬家中途出问题分不清是哪步的锅 |
| 3 | 改名 `search_plugins` → `search_experts` + 删技能壳 | 纯整洁性重构,不影响功能;放最后,出问题可单独回滚 |

**不可颠倒的理由**:`_catalog_builder.py:101` 靠 `view.surface.by_name.get("recommend-experts")` 读判据。若先删技能壳,`<expert_discovery>` 段立即消失,触发率从 ≈0 变成确定性 0。判据必须先有稳定新宿主(阶段 2),技能才能删(阶段 3)。

**边界要说清**:改名和删壳**不提升触发率**。它们解决命名与实际职责不符、技能壳空转的整洁问题。只做阶段 3,推荐率不会有任何变化。

---

## 1. 阶段 1:方案 B(修触发率)

### 1.1 改动全貌

| # | 文件 | 职责 | 改动 |
|---|---|---|---|
| 1 | `schema/agent/types.py` | 新增 `expert_route_hint` 字段 | 加 1 字段 |
| 2 | `execution/state/streaming.py` | 首轮 + 未选专家 → 写入提示 | 加 1 函数 + 1 调用 |
| 3 | `execution/query/turn_preparation.py` | 消费字段 → 注入 user 消息 | 加 1 分支(与 skills 合并) |
| 4 | tests | 断言注入/清空/条件/不落树 | 加测试 |

阶段 1 无条件注入(见 1.3),判据仍靠 `<expert_discovery>` 常驻段提供给模型判断。

### 1.2 `backend/src/prismclaw/schema/agent/types.py`

位置:`RunRequest` 内 `skill_route_hints` 字段(第 62 行)之后。

```diff
     skill_route_hints: tuple[str, ...] = ()
+    # 任务级专家发现提示（一次性，仅提示不激活）。
+    # 与 skill_route_hints 同生命周期：仅首轮、未选专家时由
+    # _apply_fresh_governance_fields 写入，turn_preparation 首次消费后清空。
+    expert_route_hint: str = ""
```

### 1.3 `backend/src/prismclaw/engine/execution/state/streaming.py`

**(a)** `_apply_fresh_governance_fields` 的 `if task_spec.turn_index == 1:` 块(第 57-66 行):

```diff
     if task_spec.turn_index == 1:
         capability_catalog = getattr(deps, "capability_catalog", None)
         request.skill_route_hints = ()
+        request.expert_route_hint = ""
+        scope = session_scope or Scope(kind="none")
+        # 阶段一无条件注入：只验证"提示位置"效果，不做任务形态判定。
+        # 用会漏判的判定去测会得到假阴性，收窄留到验证有效后再加。
+        if scope.kind == "none" and capability_catalog is not None:
+            request.expert_route_hint = _build_expert_route_hint()
         if capability_catalog is not None:
             view = derive_skill_view(
-                session_scope or Scope(kind="none"),
+                scope,
                 capability_catalog.list_skill_entries(),
             )
```

**(b)** 新增函数(放在 `_route_skill_hints` 之后):

```diff
+_EXPERT_ROUTE_HINT = (
+    "[专家路由] 当前任务可能适合专家协助。"
+    "先用 search_plugins 比对候选再作答；不匹配可忽略。"
+)
+
+
+def _build_expert_route_hint() -> str:
+    """首轮未选专家时的一次性提示（阶段一：无条件）。
+
+    阶段一目标是隔离验证"提示放到用户消息侧能否触发 search_plugins"。
+    任务形态判定会漏判（12-14 实测 BM25 在短任务上分不出），
+    用它测会得到假阴性；故阶段一不判定，收窄留到验证有效之后。
+    提示自带"不匹配可忽略"，由模型判断是否采用。
+    """
+    return _EXPERT_ROUTE_HINT
```

### 1.4 `backend/src/prismclaw/engine/execution/query/turn_preparation.py`

位置:第 294-319 行 hints 消费块。消费专家提示并与技能提示**合并为一条 user 消息**。

```diff
         skill_route_hints = request.skill_route_hints
         request.skill_route_hints = ()
+        expert_route_hint = request.expert_route_hint
+        request.expert_route_hint = ""
         appended_messages_override: list[Any] | None = None
+
+        _hint_blocks: list[str] = []
+        if skill_route_hints:
+            _hint_lines = "\n".join(f"- {h}" for h in skill_route_hints)
+            _hint_blocks.append(
+                "[技能路由] 与当前任务可能相关的技能：\n"
+                f"{_hint_lines}\n"
+                "如匹配，用 activate_skill 按精确名称激活；不匹配则忽略。"
+            )
+        if expert_route_hint:
+            _hint_blocks.append(expert_route_hint)
+
         if auto_activation is not None and auto_activation.skill_invocation is not None:
             inv = auto_activation.skill_invocation
             reminder_text = f"[已自动激活技能“{inv.skill_name}”，该技能现已对当前任务生效。]"
             appended_messages_override = [
                 *message_set.appended_messages,
                 {"role": "user", "content": reminder_text},
             ]
-        elif skill_route_hints:
+        elif _hint_blocks:
             appended_messages_override = [
                 *message_set.appended_messages,
                 {
                     "role": "user",
-                    "content": (
-                        "[技能路由] 与当前任务可能相关的技能：\n"
-                        f"{hint_lines}\n"
-                        "如与当前任务匹配，用 activate_skill 按精确名称激活；不匹配则忽略。"
-                    ),
+                    "content": "\n\n".join(_hint_blocks),
                 },
             ]
```

走既有 `appended_messages_override` 通道(第 404-415 行消费):**不落树、不进 frozen prompt、缓存前缀不变**。

### 1.5 测试(阶段 1)

在 `backend/tests/engine/execution/test_expert_prompt_context.py`、`test_system_prompt_rules.py` 加断言:

| 测试 | 断言 |
|---|---|
| `test_expert_hint_injected_on_first_turn_when_no_expert` | 首轮 `scope=none` → 字段非空 |
| `test_expert_hint_absent_when_expert_selected` | `scope.kind=="expert"` → 空 |
| `test_expert_hint_absent_on_continuation_turn` | `turn_index != 1` → 空 |
| `test_expert_hint_consumed_once` | 消费后清空,第二次不注入 |
| `test_expert_hint_merged_with_skill_hints` | 两者命中 → 一条 user 消息含两段 |
| `test_expert_hint_not_in_frozen_prompt` | frozen prompt 不含该提示 |

### 1.6 阶段 1 验收(**不用隔离探针**)

隔离探针单轮 6 用例波动 17%–100%,不可靠。改用真实链路:

1. **主**:重启后端,用失败 case(劳动争议)发干净新会话,查 `pc_trajectory_cell.tool_name` 与日志 `tool_call_start`,确认 `search_plugins` 出现。
2. **辅**:同 case 连发 ≥5 次统计;专业任务触发率 ≥80%,**普通任务误触发 0%**(后者验证"不匹配可忽略"被遵守)。

**阶段 1 不达标 → 停,不进入阶段 2/3。** 先分析提示为何无效,避免在不生效的机制上继续加改动。

---

## 2. 阶段 2:判据搬家(为删技能壳做准备)

**前提**:阶段 1 验收通过。

**目标**:让判据不再依赖 `recommend-experts` 技能对象。

### 2.1 判据新宿主:`SearchPluginsTool.description`

现有工具描述(`discovery.py:425`)已含判据骨架:

```python
description = (
    "检索专家与专家团队，找出适配当前任务的候选。"
    "任务需要专业判断、深入调研、特定专业角色或多角色协同时先查这里，不要凭通用知识直接作答。"
)
```

它是"模型每轮必读的面",且测试 `test_tool_and_skill_descriptions_share_one_criteria_set` 已钉死它与技能描述判据同源。**把它升级为完整判据唯一真源**(补上领域锚点),技能 description 随之退场。

### 2.2 改动

| 文件 | 改动 |
|---|---|
| `engine/toolkit/registry/discovery.py` | `SearchPluginsTool.description` 补领域锚点,成完整判据真源 |
| `engine/execution/query/_catalog_builder.py:101` | `_build_expert_discovery` 不再查 `by_name.get("recommend-experts")`,改读 `SearchPluginsTool.description` |
| `tests/engine/toolkit/test_search_plugins.py` | `_deployed_description()` 改读工具 description;删掉对 SKILL.md 文件的依赖 |
| `tests/engine/execution/test_frozen_prompt_contract.py` | 金名单里 `<expert_discovery>` 的构造改由工具描述驱动 |

### 2.3 验收

重跑阶段 1 的真实链路 case,触发率不回退;测试套件通过;`<expert_discovery>` 段内容与搬家前逐字一致(除工具名外)。

---

## 3. 阶段 3:改名 + 删技能壳

**前提**:阶段 2 完成,判据已有稳定新宿主。

### 3.1 改名 `search_plugins` → `search_experts`(16 个文件,前端零引用)

**后端源码(8 个)**:

| 文件 | 改动点 |
|---|---|
| `engine/toolkit/registry/discovery.py` | `SearchPluginsTool.name = "search_experts"`;类名可保留,提示文案同步 |
| `engine/toolkit/registry/governance.py` | `_UNIVERSAL_TOOLS`、`_CORE_VISIBLE_TOOLS` 字符串 |
| `runtime/capability_refresh.py` | 注册/注销名、`_register` 列表 |
| `engine/execution/capabilities/discovery_runtime.py` | 工具名常量 |
| `engine/execution/request/system_prompt.py` | prompt 文案(路由提示、`packages_section` 溢出提示) |
| `engine/execution/request/_prompt_types.py` | 注释与类型 |
| `engine/execution/query/_catalog_builder.py` | `_build_expert_discovery` 工具名、守卫条件 |
| `engine/execution/query/context_preparation.py` | tool_summaries 名字 |
| `engine/subagent/tool.py` | 子代理提示中的工具名 |

**测试(8 个)**:`test_search_plugins.py`(可改名 `test_search_experts.py`)、`test_frozen_prompt_contract.py`、`test_source_evidence.py`、`test_static_shell_purity.py`、`test_skill_progressive_disclosure.py`、`test_governance_core_visible.py`、`test_budget_orchestrator.py`、`test_search_plugins` 相关。

**注意**:阶段 1 注入的提示文案写了 `search_plugins`,此处同步改为 `search_experts`。

### 3.2 删技能壳

| 操作 | 说明 |
|---|---|
| `git rm backend/.prismclaw/skills/recommend-experts/` | 受 git 跟踪,可恢复 |
| 启动同步自动清 `~/.prismclaw/assets/skills/recommend-experts/` | 全量覆盖,下次启动生效 |
| `<skills>` 段不再列 `recommend-experts` | 项目技能数 9 → 8 |
| `test_search_plugins.py` 的 SKILL.md 路径依赖 | 阶段 2 已移除,无需再动 |

### 3.3 验收

- 全仓 grep `search_plugins` 零残留(代码/测试/文档/注释)
- 测试套件通过、前端 tsc 通过
- 真实链路 case 再跑,触发率与阶段 1 一致(证明改名删壳无副作用)

---

## 4. 全局红线

1. 只推荐不派发;一次 run 一份 Scope;磁盘权威源;法律 21 专家不动。
2. 不恢复已废弃的服务端门控弹卡(WS 重连丢帧)。
3. 每阶段独立开关、独立可回滚,不一次性全上。
4. 判据始终单一真源:阶段 1/2 在 SKILL.md,阶段 2 后转移到工具描述,任何时刻只有一处。

---

## 5. 待确认

1. 是否批准**阶段 1**先执行(只改 4 个文件 + 测试)?
2. 阶段 1 验收 case 用哪几条(建议劳动争议 + 合同审查 + 病历整理 + 2 条普通任务)?
3. 阶段 1 验证有效后,是否授权继续阶段 2/3(判据搬家 + 改名 + 删壳)?

确认前不改生产代码。
