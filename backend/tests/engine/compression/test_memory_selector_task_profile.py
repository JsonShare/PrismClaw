"""记忆选择器的任务画像信号（R14 / B4②）。

背景：提示词里曾有一行 ``task_profile: {name} / {priority}``，取自
``getattr(task_profile, "name"/"priority", 默认值)``。``TaskProfile`` 只有
material_types / prefers_tooling / requires_grounding / notes，两个属性都不存在，
所以那行恒为 "general / balanced"：既没携带信息，又让人误以为选择器知道任务类型。

现在改成：有真信号才写、写的就是字段本身；没有信号整块不出现。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from prismclaw.engine.compression.memory_selector import (
    select_relevant_memories,
)
from prismclaw.schema.content.context import TaskProfile
from prismclaw.schema.memory.memory_types import MemoryEntry

_SELECTED = '{"selected_memory_ids": ["m1"], "selected_archive_ids": []}'


class _CapturingLLM:
    """记录选择器提示词，供断言信号是否真的进了提示。"""

    def __init__(self) -> None:
        self.prompt: str | None = None

    async def complete(self, *, request: Any, temperature: Any = None) -> Any:
        self.prompt = "\n".join(message["content"] for message in request.messages)
        return _Response(_SELECTED)


class _Response:
    def __init__(self, text: str) -> None:
        self.text = text
        self.usage = None


def _candidates() -> list[MemoryEntry]:
    now = time.time()
    return [
        MemoryEntry(
            id="m1",
            layer="L2",
            type="fact",
            content="候选事实一",
            created_at=now,
            updated_at=now,
            confidence=0.8,
        ),
        MemoryEntry(
            id="m2",
            layer="L3",
            type="procedure",
            content="候选流程二",
            created_at=now,
            updated_at=now,
            confidence=0.7,
        ),
    ]


async def _prompt_for(task_profile: TaskProfile | None) -> str:
    llm = _CapturingLLM()
    await select_relevant_memories(
        llm_client=llm,
        retrieval_query="把这份 PDF 的结论整理成一页纸",
        memory_candidates=_candidates(),
        archive_candidates=[],
        max_memory=5,
        max_archives=2,
        task_profile=task_profile,
        selector_metrics={},
    )
    assert llm.prompt is not None
    return llm.prompt


@pytest.mark.asyncio
async def test_profile_block_absent_without_signals() -> None:
    """没有画像 / 画像全默认：提示词里不出现 ``task_profile`` —— 不写占位。"""
    for profile in (None, TaskProfile()):
        prompt = await _prompt_for(profile)
        assert "task_profile" not in prompt, f"出现了空的 task_profile 块：{prompt[:400]}"


@pytest.mark.asyncio
async def test_no_phantom_general_balanced_line() -> None:
    """回归钉子：旧的假值行 ``general / balanced`` 不能再出现。"""
    prompt = await _prompt_for(TaskProfile(prefers_tooling=True))
    assert "general / balanced" not in prompt


@pytest.mark.asyncio
async def test_real_signals_reach_the_prompt() -> None:
    """四个真实字段逐一对上提示词：一个字段一行，方向与 tune_block 同源。"""
    prompt = await _prompt_for(
        TaskProfile(
            material_types=["code", "table"],
            prefers_tooling=True,
            requires_grounding=True,
            notes=["只改前端，别动 API"],
        )
    )
    assert "task_profile:" in prompt
    assert "prefers_tooling=true" in prompt and "流程" in prompt
    assert "requires_grounding=true" in prompt and "事实" in prompt
    assert "material_types=code, table" in prompt
    assert "note: 只改前端，别动 API" in prompt


@pytest.mark.asyncio
async def test_false_flags_emit_nothing() -> None:
    """``False`` 是默认值不是信号：不写 ``prefers_tooling=false`` 这类噪声行。"""
    prompt = await _prompt_for(TaskProfile(material_types=["image"]))
    assert "prefers_tooling" not in prompt
    assert "requires_grounding" not in prompt
    assert "material_types=image" in prompt


@pytest.mark.asyncio
async def test_long_note_is_clipped() -> None:
    """单条备注有上限，否则一条长备注能把候选清单挤出预算。"""
    from prismclaw.engine.compression.memory_selector import MEMORY_TASK_NOTE_MAX_CHARS

    long_note = "约束" * (MEMORY_TASK_NOTE_MAX_CHARS * 2)
    prompt = await _prompt_for(TaskProfile(notes=[long_note]))
    note_line = next(line for line in prompt.splitlines() if line.startswith("- note: "))
    assert len(note_line) <= MEMORY_TASK_NOTE_MAX_CHARS + len("- note: ") + 8
