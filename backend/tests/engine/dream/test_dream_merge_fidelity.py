"""dream 记忆保真：抽取/深睡 judge/深睡 refine 三处不变量。

回归背景（2026-12-14）：一条 L3/procedure 的"空模板应交付意见书并列出缺失项"
被 dream 压缩成 L2/constraint 的"不得生成空意见书"，正面做法丢失，
模型据此拒绝交付，触发验收 fail-closed。

本文件钉住三处保真契约：
1. 抽取 prompt 教 procedure/constraint 判别（含步骤=procedure）
2. 深睡 judge prompt 禁把"应做什么"改写成"不得做什么"
3. refine 落盘 procedure 不被 constraint 静默降层，且 type/layer 一致
"""

from __future__ import annotations

from typing import Any

import pytest

from prismclaw.engine.dream.compiler import DreamCompiler
from prismclaw.schema.dream.dream_types import DreamMemoryCandidate
from prismclaw.schema.memory.memory_types import MemoryEntry


class _FakeLLM:
    def __init__(self, text: str) -> None:
        self.text = text
        self.prompts: list[str] = []

    async def complete(self, *, request: Any, temperature: Any = None) -> Any:
        for message in request.messages:
            content = (
                message.get("content")
                if isinstance(message, dict)
                else getattr(message, "content", "")
            )
            if content:
                self.prompts.append(str(content))

        class _Resp:
            pass

        resp = _Resp()
        resp.text = self.text
        resp.usage = None
        return resp


class _FakeMemory:
    def __init__(self, existing: list[MemoryEntry] | None = None) -> None:
        self.existing = existing or []
        self.stored: list[MemoryEntry] = []

    async def search(self, session_key: str, content: str, **kwargs: Any) -> list[MemoryEntry]:
        return self.existing

    async def store(self, session_key: str, entry: MemoryEntry) -> None:
        self.stored.append(entry)


def _candidate() -> DreamMemoryCandidate:
    return DreamMemoryCandidate(
        candidate_id="cand1",
        session_key="web:test",
        session_id="web:test:s1",
        kind="fact",  # type: ignore[arg-type]
        content="空模板不得生成空意见书",
    )


def _build_compiler(llm: _FakeLLM, memory: _FakeMemory) -> DreamCompiler:
    async def _publish(*args: Any, **kwargs: Any) -> Any:
        class _R:
            memory_id = "m1"
            memory_kind = "fact"

        return _R()

    return DreamCompiler(
        memory_store=memory,  # type: ignore[arg-type]
        llm_client=llm,  # type: ignore[arg-type]
        candidate_store=None,
        publish_memory=_publish,  # type: ignore[arg-type]
        stability_score_fn=lambda _entry, _n: 0.8,
    )


@pytest.mark.asyncio
async def test_extract_prompt_teaches_procedure_vs_constraint() -> None:
    """抽取 prompt 必须教 procedure/constraint 判别，防含步骤规则被压成禁令。"""
    llm = _FakeLLM("[]")
    compiler = _build_compiler(llm, _FakeMemory())
    await compiler._extract_candidate_memories("web:test", _candidate())
    prompt = "\n".join(llm.prompts)
    assert "判 procedure" in prompt
    assert "有 steps/prerequisites" in prompt
    assert "绝不能因出现「不得/必须」字样就降为 constraint" in prompt


@pytest.mark.asyncio
async def test_judge_prompt_preserves_original_meaning() -> None:
    """深睡 judge prompt 必须禁把应做改写成不得，且要求矛盾保留演化。"""
    llm = _FakeLLM('{"action": "new", "merged_content": "x", "confidence": 0.8}')
    compiler = _build_compiler(llm, _FakeMemory())
    extracted = {
        "type": "constraint",
        "content": "空模板不得生成空意见书",
        "confidence": 0.8,
        "layer": "L2",
    }
    await compiler._judge_candidate_merge("web:test", _candidate(), extracted, [])
    prompt = "\n".join(llm.prompts)
    assert "禁止把「应该做什么/步骤」" in prompt
    assert "标注演化" in prompt
    assert "不得把 procedure 目标降为任何非 procedure 类型" in prompt


@pytest.mark.asyncio
async def test_refine_keeps_procedure_and_layer_consistent() -> None:
    """refine 时既有 procedure 不被新 constraint 降层，且 type/layer 一致。"""
    target = MemoryEntry(
        id="old-proc",
        layer="L3",
        type="procedure",
        content="空模板应交付意见书并列出缺失项",
        created_at=1730000000.0,
        updated_at=1730000000.0,
    )
    llm = _FakeLLM(
        '{"action": "refine", "target_id": "old-proc",'
        ' "merged_content": "空模板不得生成空意见书", "confidence": 0.9}'
    )
    memory = _FakeMemory([target])
    compiler = _build_compiler(llm, memory)
    extracted = {
        "type": "constraint",
        "content": "空模板不得生成空意见书",
        "confidence": 0.9,
        "layer": "L2",
    }
    await compiler._merge_candidate_memory("web:test", _candidate(), extracted)
    assert len(memory.stored) == 1
    stored = memory.stored[0]
    assert stored.type == "procedure"  # 保留原类型，不降为 constraint
    assert stored.layer == "L3"  # layer 与 type 一致


@pytest.mark.parametrize("candidate_type", ["fact", "observation", "preference", "decision"])
@pytest.mark.asyncio
async def test_refine_keeps_procedure_against_any_non_procedure(candidate_type: str) -> None:
    """既有 procedure 不被任何非 procedure 候选降层（不只 constraint）。

    回归 2026-12-14 漏洞：旧兜底只挡 constraint，候选为 fact/observation 时
    procedure 会被静默降为 L2；judge 输出无 type 字段，模型无力阻止。
    """
    target = MemoryEntry(
        id="old-proc",
        layer="L3",
        type="procedure",
        content="空模板应交付意见书并列出缺失项",
        created_at=1730000000.0,
        updated_at=1730000000.0,
    )
    llm = _FakeLLM(
        '{"action": "refine", "target_id": "old-proc",'
        ' "merged_content": "空模板相关说明", "confidence": 0.9}'
    )
    memory = _FakeMemory([target])
    compiler = _build_compiler(llm, memory)
    extracted = {
        "type": candidate_type,
        "content": "空模板相关说明",
        "confidence": 0.9,
        "layer": "L2",
    }
    await compiler._merge_candidate_memory("web:test", _candidate(), extracted)
    stored = memory.stored[0]
    assert stored.type == "procedure", f"{candidate_type} 候选不应降级 procedure"
    assert stored.layer == "L3"


@pytest.mark.asyncio
async def test_memory_kind_always_derived_from_type() -> None:
    """memory_kind 一律由 type 派生，不采信模型显式值（防 steps 门禁被绕过）。"""
    from prismclaw.engine.dream.publishing import infer_memory_kind

    # 模型谎报 memory_kind=fact 时，procedure 的 steps 门禁仍须生效
    assert infer_memory_kind(layer="L3", type_="procedure") == "procedure"
    assert infer_memory_kind(layer="L2", type_="procedure") == "procedure"
    assert infer_memory_kind(layer="L2", type_="constraint") == "constraint"
    assert infer_memory_kind(layer="L2", type_="preference") == "preference"
    assert infer_memory_kind(layer="L2", type_="fact") == "fact"
    assert infer_memory_kind(layer="L2", type_="未知词") == "fact"
