"""缓存断点、壳裁剪与前缀稳定性上最容易回归的几处行为。

这些用例全部打在真实产物上：

- 静态壳用生产同一入口 ``build_frozen_prefix`` 构建（``context_preparation``
  在第 375–380 行就是这么调的），预算用生产同一实现 ``zone_budget.resolve``
  的 ``s_budget``（``context_preparation`` 第 353–365 行）；
- 断点用生产同一打包器 ``CacheBlockPacker.pack``，数的是真实
  ``cache_control`` 键，不看任何 mock 调用记录；
- 持久化路径不 mock：``_PersistToDiskPorts`` 直接委托真实的
  ``persist_context_block``，断言落在磁盘文件与引用文本上。
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

import pytest

from prismclaw.engine.compression.cache_block_packing import (
    MIN_CACHE_TOKENS,
    CacheBlockPacker,
)
from prismclaw.engine.compression.zone_budget import resolve
from prismclaw.engine.execution.request._prompt_types import build_system_prompt_section_state
from prismclaw.engine.execution.request.system_prompt import (
    PromptInputs,
    build_frozen_prefix,
    workspace_section,
)
from prismclaw.engine.execution.staging.context_block_persistence import (
    persist_context_block,
)
from prismclaw.schema.content.context import ContextBlock, ContextPackLayout
from prismclaw.schema.shared.utils import estimate_tokens

_ANTHROPIC_MODEL = "anthropic/claude-sonnet-4.5"
_SMALL_WINDOW = 8_192
_LARGE_WINDOW = 131_072
_CJK_LINE = "项目约定：提交前必须跑 pytest；不得改生产代码来让测试通过。\n"


class _PersistToDiskPorts:
    """最小 ContextRuntimePorts：把持久化转给真实实现（不是 mock）。"""

    def persist_context_block(
        self,
        *,
        block_id: str,
        source: str,
        content: str,
        reason: str,
        working_dir: str | Path | None,
    ) -> str | None:
        return persist_context_block(
            block_id=block_id,
            source=source,
            content=content,
            reason=reason,
            working_dir=working_dir,
        )


def _inputs(*, workspace_path: str = "/tmp/ws-acc", tools: int = 8) -> PromptInputs:
    return PromptInputs(
        session_id="sess-acc",
        workspace_id="ws-acc",
        agent_id="agent-acc",
        tools=[(f"tool_{i}", "读取文件内容并返回文本。") for i in range(tools)],
        workspace_path=workspace_path,
        now_iso="2026-12-15T00:00:00Z",
    )


def _cjk_text(chars: int) -> str:
    return (_CJK_LINE * (chars // len(_CJK_LINE) + 1))[:chars]


def _ascii_text_with_tokens(tokens: int) -> str:
    """造一段估算恰好等于 ``tokens`` 的 ASCII 文本，用于钉住断点阈值。"""
    length = max(1, int(tokens * 3))
    while estimate_tokens("a" * length) < tokens:
        length += 8
    while estimate_tokens("a" * length) > tokens:
        length -= 1
    assert estimate_tokens("a" * length) == tokens
    return "a" * length


def _system_budget(window: int) -> int:
    """生产路径同款预算：``resolve(...).s_budget`` 就是 ``build_frozen_prefix`` 的 budget。"""
    return resolve(window=window, max_output=4_096).s_budget


def _pack(blocks: Iterable[ContextBlock]) -> list[dict]:
    packed = CacheBlockPacker().pack(
        plan=ContextPackLayout(static_blocks=list(blocks)),
        model=_ANTHROPIC_MODEL,
    )
    assert isinstance(packed, list), "anthropic 模型必须走 cache_blocks 而不是扁平字符串"
    return packed


def _cache_control_count(packed: list[dict]) -> int:
    return sum(1 for block in packed if "cache_control" in block)


def _break_offsets(packed: list[dict]) -> list[int]:
    """每个 cache_control 断点在拼接文本中的**结束字符偏移**。"""
    offsets: list[int] = []
    cursor = 0
    for block in packed:
        cursor += len(block["text"])
        if "cache_control" in block:
            offsets.append(cursor)
    return offsets


def _flatten(packed: list[dict]) -> str:
    return "".join(block["text"] for block in packed)


def _first_diff(left: str, right: str) -> int:
    limit = min(len(left), len(right))
    for index in range(limit):
        if left[index] != right[index]:
            return index
    return limit


# 断点数是区间不是常数


def test_cache_breakpoint_count_is_an_interval_not_a_constant() -> None:
    """无 bootstrap → 1 个 cache_control；有足够大的 bootstrap → 2 个。

    这是「区间」的直接反证：如果断点数被写死成某个常数（历史上是 4），
    两个形态不可能分别是 1 和 2。
    """
    inputs = _inputs()
    packer = CacheBlockPacker()

    without_bootstrap = build_frozen_prefix(inputs)
    sources_without = [block.source for block in without_bootstrap.blocks]
    assert "bootstrap" not in sources_without
    assert "catalogs" not in sources_without, "本用例要求 semi_stable 只剩 bootstrap 一段"
    packed_without = _pack(without_bootstrap.blocks)
    assert _cache_control_count(packed_without) == 1

    with_bootstrap = build_frozen_prefix(
        inputs,
        bootstrap=_ascii_text_with_tokens(MIN_CACHE_TOKENS),
    )
    packed_with = _pack(with_bootstrap.blocks)
    assert _cache_control_count(packed_with) == 2

    plan_without = ContextPackLayout(static_blocks=list(without_bootstrap.blocks))
    plan_with = ContextPackLayout(static_blocks=list(with_bootstrap.blocks))
    strategy_without = packer.describe_strategy(plan=plan_without, model=_ANTHROPIC_MODEL)
    strategy_with = packer.describe_strategy(plan=plan_with, model=_ANTHROPIC_MODEL)
    assert strategy_without["cacheable_segment_count"] == 1
    assert strategy_with["cacheable_segment_count"] == 2


def test_bootstrap_breakpoint_threshold_is_min_cache_tokens_not_870() -> None:
    """第二个断点的真实门槛是 ``MIN_CACHE_TOKENS``（1024），不是文档里写的 ~870。"""
    inputs = _inputs()
    below = build_frozen_prefix(
        inputs,
        bootstrap=_ascii_text_with_tokens(MIN_CACHE_TOKENS - 1),
    )
    at = build_frozen_prefix(
        inputs,
        bootstrap=_ascii_text_with_tokens(MIN_CACHE_TOKENS),
    )
    assert _cache_control_count(_pack(below.blocks)) == 1
    assert _cache_control_count(_pack(at.blocks)) == 2
    # 锁定实测门槛：1023 tok 不缓存、1024 tok 缓存，与 870 相差 154 tok。
    assert MIN_CACHE_TOKENS == 1_024


# 裁剪是字节前缀


def test_suffix_only_trim_is_byte_prefix() -> None:
    """只撤尾部段（bootstrap）时，裁剪结果确实是全壳的字节前缀。

    这条先证明「理论上能做到」，好让下一条的失败归因到中间剔段，而不是
    测试口径本身有问题。
    """
    inputs = _inputs()
    bootstrap = _cjk_text(9_000)
    full = build_frozen_prefix(inputs, bootstrap=bootstrap)
    trimmed = build_frozen_prefix(inputs, budget=_system_budget(32_768), bootstrap=bootstrap)

    full_sources = [block.source for block in full.blocks]
    trimmed_sources = [block.source for block in trimmed.blocks]
    assert trimmed_sources == full_sources[: len(trimmed_sources)], "只允许整段丢尾部"
    assert len(trimmed_sources) < len(full_sources)
    assert len(trimmed.text.encode()) < len(full.text.encode())
    assert full.text.encode().startswith(trimmed.text.encode())


def test_trimmed_shell_is_byte_prefix_of_full_shell() -> None:
    """裁剪结果必须是全壳的字节前缀（逐字节）。

    用中文 bootstrap 保证多字节 UTF-8 参与比较：按字节比，能抓出「字符边界
    对但字节断在字符中间」的实现。
    """
    inputs = _inputs()
    bootstrap = _cjk_text(9_000)
    full = build_frozen_prefix(inputs, bootstrap=bootstrap)
    trimmed = build_frozen_prefix(inputs, budget=_system_budget(_SMALL_WINDOW), bootstrap=bootstrap)

    full_sources = [block.source for block in full.blocks]
    trimmed_sources = [block.source for block in trimmed.blocks]
    dropped = [source for source in full_sources if source not in trimmed_sources]
    assert dropped, "预算不足时必须真的裁掉段"
    assert len(trimmed.text.encode()) < len(full.text.encode())

    assert full.text.encode("utf-8").startswith(trimmed.text.encode("utf-8")), (
        f"裁剪结果不是字节前缀；被剔的段={dropped}，首个不同字节偏移="
        f"{_first_diff(full.text, trimmed.text)}"
    )


def test_persisted_middle_section_breaks_byte_prefix_in_production_path(
    tmp_path: Path,
) -> None:
    """生产路径（ports 可用）下再验一次：壳段不许落盘改写，前缀必须完整。

    ``ports`` 在场时旧实现会把可剔段替换成 ``<context-block-ref>`` 引用文本
    ——原位改写，前缀从替换点起整段分叉。现在静态壳裁剪只整段丢尾部，
    ports 对静态池不再有任何影响（壳段是 ``PromptInputs`` 的纯函数，不需要落盘）。
    """
    inputs = _inputs(workspace_path=str(tmp_path))
    bootstrap = _cjk_text(9_000)
    full = build_frozen_prefix(inputs, bootstrap=bootstrap)
    trimmed = build_frozen_prefix(
        inputs,
        budget=_system_budget(_SMALL_WINDOW),
        bootstrap=bootstrap,
        ports=_PersistToDiskPorts(),
    )
    assert full.text.encode("utf-8").startswith(trimmed.text.encode("utf-8"))
    # 静态池不走持久化：没有段被标记 persisted，也没有归档文件落盘。
    assert not any(block.metadata.get("persisted") for block in trimmed.blocks)
    assert not list((tmp_path / "sessions" / "sess-acc" / "context_blocks").glob("cb_*.txt"))


# 裁剪可逆


def test_trim_is_reversible_when_window_grows() -> None:
    """小窗口被丢掉的段，换大窗口后**逐字节**回到壳内。

    可逆性的实质是被裁内容没有被就地改写或删除：换窗口重建时内容与无预算
    基线完全一致。
    """
    inputs = _inputs()
    bootstrap = _cjk_text(9_000)
    pristine = build_frozen_prefix(inputs, bootstrap=bootstrap)
    pristine_content = {block.source: block.content for block in pristine.blocks}

    small = build_frozen_prefix(inputs, budget=_system_budget(_SMALL_WINDOW), bootstrap=bootstrap)
    dropped = [block.source for block in pristine.blocks]
    dropped = [source for source in dropped if source not in {b.source for b in small.blocks}]
    assert dropped, "小窗口下应当有段被裁掉"
    assert len(small.text.encode()) < len(pristine.text.encode())

    # 同会话换成更大窗口的模型：档位自动重选，预算随之变大。
    small_budget = resolve(window=_SMALL_WINDOW, max_output=4_096)
    large_budget = resolve(window=_LARGE_WINDOW, max_output=4_096)
    assert small_budget.profile == "conservative"
    assert large_budget.profile == "balanced"
    assert large_budget.s_budget > small_budget.s_budget

    large = build_frozen_prefix(inputs, budget=large_budget.s_budget, bootstrap=bootstrap)
    large_content = {block.source: block.content for block in large.blocks}
    for source in dropped:
        assert source in large_content, f"段 {source} 没有回到块内"
        assert large_content[source] == pristine_content[source], f"段 {source} 内容不完整"
    assert large.text == pristine.text


def test_trim_does_not_mutate_source_sections() -> None:
    """裁剪必须是纯函数视角：裁一次不改变下一次无预算构建的结果。"""
    inputs = _inputs()
    bootstrap = _cjk_text(6_000)
    before = build_frozen_prefix(inputs, bootstrap=bootstrap).text
    build_frozen_prefix(inputs, budget=_system_budget(_SMALL_WINDOW), bootstrap=bootstrap)
    after = build_frozen_prefix(inputs, bootstrap=bootstrap).text
    assert after == before


# 预算调大后保留部分仍命中


def test_cache_break_offsets_do_not_regress_when_budget_grows() -> None:
    """预算从小改大：断点数量不减，每个断点的偏移不后退。"""
    inputs = _inputs()
    bootstrap = _cjk_text(9_000)
    small_packed = _pack(
        build_frozen_prefix(
            inputs, budget=_system_budget(_SMALL_WINDOW), bootstrap=bootstrap
        ).blocks
    )
    large_packed = _pack(
        build_frozen_prefix(
            inputs, budget=_system_budget(_LARGE_WINDOW), bootstrap=bootstrap
        ).blocks
    )

    assert len(small_packed) < len(large_packed), "小预算必须真的裁过段，否则本用例空转"
    assert _flatten(small_packed) != _flatten(large_packed)

    small_offsets = _break_offsets(small_packed)
    large_offsets = _break_offsets(large_packed)
    assert len(small_offsets) >= 1
    assert len(large_offsets) >= len(small_offsets)
    for index, small_offset in enumerate(small_offsets):
        assert large_offsets[index] >= small_offset, (
            f"第 {index} 个 cache_control 位置从 {small_offset} 退到 {large_offsets[index]}"
        )


def test_cached_prefix_survives_budget_growth() -> None:
    """小预算时命中的那段前缀，在大预算请求里必须原样保留。"""
    inputs = _inputs()
    bootstrap = _cjk_text(9_000)
    small_packed = _pack(
        build_frozen_prefix(
            inputs, budget=_system_budget(_SMALL_WINDOW), bootstrap=bootstrap
        ).blocks
    )
    large_packed = _pack(
        build_frozen_prefix(
            inputs, budget=_system_budget(_LARGE_WINDOW), bootstrap=bootstrap
        ).blocks
    )
    small_text = _flatten(small_packed)
    large_text = _flatten(large_packed)
    cached_prefix_len = _break_offsets(small_packed)[-1]

    assert large_text[:cached_prefix_len] == small_text[:cached_prefix_len], (
        f"已缓存前缀在第 {_first_diff(large_text, small_text)} 字节处改变"
    )


# workspace 段不预扫描目录 —— 设计守卫（验收 18 已划出范围，理由见 SDD §11.5.14）。
#
# 预扫描产出（≤20000 字符 ≈ 5882 tok）在 w≤32768 三档占静态壳预算 359% / 180% / 90%，
# 而静态壳裁剪是尾部整段丢 —— 大目录下这段会被整段丢弃。布局改由 glob / file.read /
# grep 按需发现。将来谁实现预扫描，这条会先红，提醒重过预算器与前缀缓存（验收 13/14）。


def test_workspace_section_does_not_scan_directory_yet(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    big_dir = tmp_path / "big"
    big_dir.mkdir()
    for index in range(300):
        (big_dir / f"module_{index}.py").touch()

    empty_section = workspace_section(_inputs(workspace_path=str(empty_dir)))
    big_section = workspace_section(_inputs(workspace_path=str(big_dir)))

    assert empty_section == big_section, "workspace 段内容不应随目录规模变化"
    assert "project_layout" not in (big_section or "")
    assert "exhausted" not in (big_section or "")


# 截断可见


def test_dropped_section_emits_budget_overflow_log(caplog: pytest.LogCaptureFixture) -> None:
    """发生剔段时日志层能查到，且记的是段名。"""
    inputs = _inputs()
    with caplog.at_level(
        logging.INFO,
        logger="prismclaw.engine.compression.budget_orchestrator",
    ):
        build_frozen_prefix(
            inputs,
            budget=_system_budget(_SMALL_WINDOW),
            bootstrap=_cjk_text(9_000),
        )
    messages = [record.getMessage() for record in caplog.records]
    assert any("budget_overflow" in message and "bootstrap" in message for message in messages), (
        f"日志里没有剔段记录，实际={messages}"
    )


def test_dropped_section_is_recorded_in_section_state() -> None:
    """被预算裁掉的段要在段记录里留名，否则与「本来没有这一段」再也分不开。"""
    inputs = _inputs()
    pristine = build_frozen_prefix(inputs, bootstrap=_cjk_text(9_000))
    trimmed = build_frozen_prefix(
        inputs,
        budget=_system_budget(_SMALL_WINDOW),
        bootstrap=_cjk_text(9_000),
    )
    kept = {block.source for block in trimmed.blocks}
    dropped = [block.source for block in pristine.blocks if block.source not in kept]
    assert dropped, "预算没有裁掉任何段，这条用例失去意义"

    state = build_system_prompt_section_state(
        ContextPackLayout(static_blocks=trimmed.blocks),
        dropped_sections=trimmed.dropped_sections,
    )
    assert sorted(state.dropped_sections) == sorted(dropped)
    # 被丢的段整段消失（静态壳不挖洞），所以两边不能有交集。
    assert not kept & set(state.dropped_sections)


def test_absent_section_is_not_recorded_as_dropped() -> None:
    """没超预算时列表为空：「本来就没有的段」不靠这个字段表达。"""
    inputs = _inputs()
    pristine = build_frozen_prefix(inputs, bootstrap=_cjk_text(9_000))
    state = build_system_prompt_section_state(
        ContextPackLayout(static_blocks=pristine.blocks),
        dropped_sections=pristine.dropped_sections,
    )
    assert pristine.dropped_sections == []
    assert state.dropped_sections == []

    # 同样没有 bootstrap 输入时，bootstrap 段根本不产生 —— 那不是「被丢」。
    bare = build_frozen_prefix(_inputs())
    bare_state = build_system_prompt_section_state(ContextPackLayout(static_blocks=bare.blocks))
    assert "bootstrap" not in {record.name for record in bare_state.static_sections}
    assert bare_state.dropped_sections == []
