from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 依赖反转：compression 层禁止 runtime import execution 层。
    # 类型仅用于注解（from __future__ annotations 使其惰性求值）；
    # 运行时通过 type(state) 动态构造，不产生反向依赖。
    from prismclaw.engine.execution.checkpoint.models import SystemPromptSectionState


def retain_durable_static_sections(
    state: SystemPromptSectionState,
) -> SystemPromptSectionState:
    """保留静态段、丢弃全部动态段，把快照定格到 ``durable`` 阶段。

    段保留只有这一个语义。运行中的系统提示段由每轮重建决定
    （``execution/query/turn_preparation.py``），只有在运行终结、快照即将
    落盘时才需要按生命周期收敛一次——动态段属于本轮运行，重启后无法复原，
    留着只会让下一轮读到上一轮的残留。

    ``dropped_sections`` 一并带过去：它记的是静态壳里**被裁掉的那部分**，与
    ``static_sections`` 是同一份壳的两半。这里重建状态时漏掉它，落盘快照就会
    变成「静态段还在、被裁记录凭空消失」，事后审计再也分不清哪段是被裁的。
    """
    static_sections = [section.model_copy(deep=True) for section in state.static_sections]
    static_names = {section.name for section in static_sections if section.name}
    return type(state)(
        lifecycle_phase="durable",
        static_sections=static_sections,
        dynamic_sections=[],
        cache_break_sections=[name for name in state.cache_break_sections if name in static_names],
        dropped_sections=list(state.dropped_sections),
    )
