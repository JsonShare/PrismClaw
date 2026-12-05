"""批 7 收尾闭环测试：G1 附件预算 / G3 l1 截断 / G4 埋点 / G5 T5 不落库。"""

from __future__ import annotations

import json

from prismclaw.engine.execution.query._static_context_types import (
    format_l1_snapshot,
)
from prismclaw.engine.execution.request.attachments import (
    _compute_attachment_char_budget,
)
from prismclaw.schema.config.config import ContextBudgetConfig
from prismclaw.schema.memory.memory_types import MemoryEntry
from prismclaw.token_counting import count_text

# ---------------------------------------------------------------------------
# G1：附件预算（absolute）
# ---------------------------------------------------------------------------


def test_g1_absolute_zero_drift():
    budget = ContextBudgetConfig()
    # 老公式：history=106496 → 106496*0.6=63897 → *1.5=95845
    assert _compute_attachment_char_budget(budget) == 95_845


# ---------------------------------------------------------------------------
# G3：l1_snapshot token 截断（单点裁决：省略条数 = 总数 − 实际展示数）
# ---------------------------------------------------------------------------


def _l1_entries(count: int, *, repeats: int = 30) -> list[MemoryEntry]:
    return [
        MemoryEntry(
            id=f"entry-{i:04d}",
            layer="L1",
            type="fact",
            content="记忆片段内容" * repeats,
            created_at=1.0,
            updated_at=1.0,
            status="active",
        )
        for i in range(count)
    ]


def test_g3_l1_snapshot_truncation():
    entries = _l1_entries(20)
    out = format_l1_snapshot(entries, token_cap=650)
    assert count_text(out) <= 650
    body = out.splitlines()[1:-1]
    shown = [line for line in body if not line.startswith("- …另有")]
    trailer = body[-1]
    assert trailer.startswith("- …另有")
    # 回归：两级截断各自计数曾让「另有 N 条」与实际未显示数不一致。
    assert f"{len(entries) - len(shown)} 条未显示" in trailer


def test_g3_l1_snapshot_short_untouched():
    out = format_l1_snapshot(_l1_entries(2, repeats=1), token_cap=650)
    assert out.splitlines()[0] == "<memory_index>"
    assert out.splitlines()[-1] == "</memory_index>"
    assert "…另有" not in out


# ---------------------------------------------------------------------------
# G4：埋点（caplog 验证超窗计数 1 处）
# ---------------------------------------------------------------------------


def test_g4_context_window_pressure_warning(caplog):
    import logging

    from prismclaw.engine.services.llm.client import _report_context_window_pressure

    caplog.set_level(logging.WARNING)
    # 估算输入 100 > input_budget 50 → over_budget
    assert (
        _report_context_window_pressure(
            est_input=100,
            input_budget=50,
            context_window=1000,
            model_max_tokens=100,
        )
        is True
    )
    assert "context_window_pressure" in caplog.text
    assert "over_budget=yes" in caplog.text


def test_g4_compute_max_tokens_clamp_smoke():
    from prismclaw.engine.services.llm.client import compute_max_tokens_clamp

    # 不变量：max_tokens ≤ window − 估算输入 − headroom；仅向下钳制。
    clamped, est = compute_max_tokens_clamp(
        model_max_tokens=32768,
        context_window=131072,
        estimated_input_tokens=100_000,
    )
    assert clamped == 131072 - 100_000 - 1024
    assert est == 100_000
    # 输入远低于窗口时不钳制（常规情形零漂移）。
    clamped2, _ = compute_max_tokens_clamp(
        model_max_tokens=32768,
        context_window=131072,
        estimated_input_tokens=20_000,
    )
    assert clamped2 == 32768


# ---------------------------------------------------------------------------
# G5：T5（context_payload）不落库
# ---------------------------------------------------------------------------


def test_g5_context_payload_stays_out_of_message_tree():
    from prismclaw.engine.services.llm.client import _PROVIDER_REQUEST_ADAPTER
    from prismclaw.schema.agent.session import MessageEntry
    from prismclaw.schema.llm.request import PackedLLMRequest
    from prismclaw.schema.llm.request_format import render_context_payload_text

    payload = {
        "type": "prism_context_payload",
        "schema_version": "prism_context_payload.v2",
        "blocks": [{"id": "b1", "source": "runtime_context", "content": "SENTINEL_T5_PAYLOAD"}],
    }
    req = PackedLLMRequest(
        messages=[{"role": "user", "content": "用户真实消息"}],
        system="sys",
        context_payload=payload,
        cache_strategy={},
    )

    # 1) payload 是独立字段，不进 messages（树投影的唯一来源）。
    assert req.context_payload is payload
    assert "SENTINEL_T5_PAYLOAD" not in json.dumps(req.messages, ensure_ascii=False)

    # 2) wire 适配注入 reminder 是独立副本，不改写 req.messages。
    prepared = _PROVIDER_REQUEST_ADAPTER.adapt(
        request=req, llm_provider="vllm", prompt_cache_runtime=None
    )
    assert req.messages == [{"role": "user", "content": "用户真实消息"}]
    # wire 层确实带上了 payload（证明分离设计），但被告知不可落树。
    assert "SENTINEL_T5_PAYLOAD" in json.dumps(prepared.messages, ensure_ascii=False)

    # 3) 树持久化节点无 context_payload 槽位——结构上不可能落库。
    assert "context_payload" not in MessageEntry.model_fields
    assert "SENTINEL_T5_PAYLOAD" in render_context_payload_text(payload)
