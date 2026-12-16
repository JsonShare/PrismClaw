"""段保留收敛：terminal exit 时快照只能留住静态段。

这条路径此前没有任何用例覆盖，而它决定了落盘快照在下一轮被读到时
是否带着上一轮的动态段残留。``durable`` 收敛的语义只有一条：
静态段原样保留、动态段全部丢弃、cache 断点只留仍是活的段名、被裁段的
记录原样保留。
"""

from __future__ import annotations

from prismclaw.engine.compression.retention import retain_durable_static_sections
from prismclaw.engine.execution.checkpoint.models import (
    SystemPromptSectionRecord,
    SystemPromptSectionState,
)


def _record(name: str, phase: str) -> SystemPromptSectionRecord:
    return SystemPromptSectionRecord(name=name, content=f"<{name}/>", lifecycle_phase=phase)


def _active_state() -> SystemPromptSectionState:
    return SystemPromptSectionState(
        lifecycle_phase="active",
        static_sections=[_record("bootstrap", "durable"), _record("catalogs", "durable")],
        dynamic_sections=[_record("runtime_context", "active"), _record("memory_facts", "active")],
        cache_break_sections=["catalogs", "memory_facts"],
        dropped_sections=["workspace", "reference_sources"],
    )


def test_durable_static_keeps_static_and_drops_dynamic() -> None:
    state = _active_state()

    cleaned = retain_durable_static_sections(state)

    assert cleaned.lifecycle_phase == "durable"
    assert [section.name for section in cleaned.static_sections] == ["bootstrap", "catalogs"]
    assert cleaned.dynamic_sections == []


def test_durable_static_filters_cache_breaks_to_surviving_sections() -> None:
    """``memory_facts`` 是动态段，被丢之后它的 cache 断点也必须一起消失。

    否则下一次打包会为一个不存在的段名留断点，缓存前缀在错误的位置断开。
    """
    cleaned = retain_durable_static_sections(_active_state())

    assert cleaned.cache_break_sections == ["catalogs"]


def test_durable_static_does_not_alias_source_sections() -> None:
    """深拷贝：收敛后的快照不能与运行中状态共享段对象。"""
    state = _active_state()

    cleaned = retain_durable_static_sections(state)

    assert cleaned.static_sections[0] is not state.static_sections[0]
    assert cleaned.static_sections[0] == state.static_sections[0]


def test_durable_static_keeps_dropped_sections() -> None:
    """被裁段的记录要活到落盘：它是静态壳的另一半，不是本轮运行的临时状态。"""
    cleaned = retain_durable_static_sections(_active_state())

    assert cleaned.dropped_sections == ["workspace", "reference_sources"]
