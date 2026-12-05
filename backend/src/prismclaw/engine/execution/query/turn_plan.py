"""本轮前置决策的唯一载体。

`TurnPlan` 是 `facts → plan → artifacts` 链条里的 `plan`：由 `TurnPlanner`
每轮构造一次，静态壳、工具面共同消费同一份决策，避免每个产物构造函数
各自重算（见 SDD-ARCH-001 §4.1/§4.2）。
"""

from __future__ import annotations

from dataclasses import dataclass

from prismclaw.engine.toolkit.registry.governance import ResolvedToolSet


@dataclass(frozen=True, slots=True)
class TurnPlan:
    """本轮前置决策。构造一次，多处共享，不参与任何输出字节的计算。

    字段取舍（SDD §4.2，R2 标准：只放无法从既有字段推导的信息）：

    - ``toolset``：governance 五道 reducer 的结果，壳 / 工具面 / 审计共用。
    - ``headless``：governance 输入，显式化以免日志口径与实参漂移。

    ``allowed_tool_owners`` 不在此处：它是 ``(tool_ctx.session_scope, 专家包激活状态)``
    的事实输入，不是决策输出，作为 ``TurnPlanner.plan()`` 的入参直传 governance。

    不设「本轮问题难度」类字段：压缩的依据是 token 预算（microcompact 自带阈值），
    记忆索引的依据是相关性，都与问题难易无关。防回流断言见
    ``test_plan_carries_no_turn_classification_switches``。
    """

    toolset: ResolvedToolSet
    headless: bool
