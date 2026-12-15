"""dream prompt 单一真源的守卫测试。

重构背景（2026-12-14）：5 处 prompt 曾散落内联、累积补丁墙，导致 L3/procedure
被压缩成 L2/constraint 禁令。本模块把保真语义收敛为单一事实源后，
这里钉住「契约存在、5 个模板都注入契约、模板可安全 format」三条不变量。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.dream.prompts import (
    ARCHIVE_SUMMARY_PROMPT,
    EXTRACT_CANDIDATE_MEMORIES_PROMPT,
    LIGHT_SLEEP_CONSOLIDATION_PROMPT,
    MEMORY_FIDELITY_CONTRACT,
    MEMORY_FIDELITY_SUBSET_ARCHIVE,
    MERGE_JUDGE_PROMPT,
    PAIR_MERGE_PROMPT,
    TYPE_TAXONOMY,
    TYPE_VOCAB,
    contract_subset,
)


def test_fidelity_contract_covers_five_clauses() -> None:
    """保真契约五条齐备，且语义关键词稳定可断言。"""
    for clause in (
        "无损保真",
        "做法不压成禁令",
        "矛盾保留演化",
        "可溯源且不臆造",
        "层级只升不降",
    ):
        assert clause in MEMORY_FIDELITY_CONTRACT
    assert "禁止把「应该做什么/操作步骤/应做事项」" in MEMORY_FIDELITY_CONTRACT
    assert "不得静默替换" in MEMORY_FIDELITY_CONTRACT


def test_type_taxonomy_teaches_semantic_discrimination() -> None:
    """类型判别必须按语义而非措辞，防含「不得」字样就降为 constraint。"""
    assert "procedure → L3" in TYPE_TAXONOMY
    assert "判别按语义而非字面措辞" in TYPE_TAXONOMY
    assert "有 steps/prerequisites" in TYPE_TAXONOMY
    assert "绝不能因出现「不得/必须」字样就降为 constraint" in TYPE_TAXONOMY


def test_contract_constants_have_no_braces() -> None:
    """契约常量不得含花括号，否则注入模板后 format 会炸。"""
    for name, text in (
        ("MEMORY_FIDELITY_CONTRACT", MEMORY_FIDELITY_CONTRACT),
        ("TYPE_TAXONOMY", TYPE_TAXONOMY),
        ("TYPE_VOCAB", TYPE_VOCAB),
        ("MEMORY_FIDELITY_SUBSET_ARCHIVE", MEMORY_FIDELITY_SUBSET_ARCHIVE),
    ):
        assert "{" not in text and "}" not in text, f"{name} 含花括号"


def test_contract_subset_selects_requested_clauses() -> None:
    """切片按编号取条款，丢弃前言，不含未请求的条款。"""
    subset = contract_subset(MEMORY_FIDELITY_CONTRACT, (1, 3))
    assert "无损保真" in subset
    assert "矛盾保留演化" in subset
    assert "做法不压成禁令" not in subset
    assert "层级只升不降" not in subset
    assert "凡涉及记忆的抽取" not in subset  # 前言被丢弃


def test_archive_subset_includes_forbidden_rewrite_clause() -> None:
    """归档摘要必须含条款 2（做法不压成禁令），不能用手工改写副本绕开。"""
    assert "做法不压成禁令" in MEMORY_FIDELITY_SUBSET_ARCHIVE
    assert "层级只升不降" not in MEMORY_FIDELITY_SUBSET_ARCHIVE  # 无 type 输出，条款 5 不适用


@pytest.mark.parametrize(
    ("template", "kwargs"),
    [
        (
            EXTRACT_CANDIDATE_MEMORIES_PROMPT,
            {
                "memory_fidelity_contract": MEMORY_FIDELITY_CONTRACT,
                "type_taxonomy": TYPE_TAXONOMY,
                "type_vocab": TYPE_VOCAB,
                "session_key": "web:test",
                "candidate_kind": "fact",
                "candidate_content": "片段",
            },
        ),
        (
            MERGE_JUDGE_PROMPT,
            {
                "memory_fidelity_contract": MEMORY_FIDELITY_CONTRACT,
                "session_key": "web:test",
                "candidate_id": "c1",
                "candidate": "{}",
                "existing_memories": "- id=x",
            },
        ),
        (
            LIGHT_SLEEP_CONSOLIDATION_PROMPT,
            {
                "memory_fidelity_contract": MEMORY_FIDELITY_CONTRACT,
                "type_taxonomy": TYPE_TAXONOMY,
                "type_vocab": TYPE_VOCAB,
                "contents": "ID: a\nContent: b",
            },
        ),
        (
            ARCHIVE_SUMMARY_PROMPT,
            {
                "memory_fidelity_subset": MEMORY_FIDELITY_SUBSET_ARCHIVE,
                "session_key": "web:test",
                "memory_items": "- [fact|abc12345] x",
                "archive_items": "- none",
            },
        ),
        (
            PAIR_MERGE_PROMPT,
            {
                "memory_fidelity_contract": MEMORY_FIDELITY_CONTRACT,
                "a": "记忆A",
                "b": "记忆B",
            },
        ),
    ],
)
def test_all_templates_render_with_contract(template: str, kwargs: dict[str, str]) -> None:
    """5 个模板都能安全 format，且渲染后都含保真契约。"""
    rendered = template.format(**kwargs)
    # 归档模板的标题带「（摘要相关条款）」后缀，故只断言标题核心词
    assert "记忆保真契约" in rendered
    assert "禁止把「应该做什么" in rendered
    assert "facts/procedures" not in rendered  # 受控词表断言


def test_light_sleep_template_keeps_context_and_json_escape() -> None:
    """浅睡模板保留 <context> 机制说明，且 JSON 示例转义正确。"""
    rendered = LIGHT_SLEEP_CONSOLIDATION_PROMPT.format(
        memory_fidelity_contract=MEMORY_FIDELITY_CONTRACT,
        type_taxonomy=TYPE_TAXONOMY,
        type_vocab=TYPE_VOCAB,
        contents="ID: a\nContent: b",
    )
    assert "<context>...</context>" in rendered
    assert '"original_ids": ["id1", "id2"]' in rendered  # {{ }} 已正确转义
    assert "original_ids" in rendered and "consolidated_fact" in rendered
