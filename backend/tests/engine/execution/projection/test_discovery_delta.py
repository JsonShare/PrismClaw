from __future__ import annotations

from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
from prismclaw.engine.execution.capabilities.delta_projection import (
    build_capability_delta_blocks,
)
from prismclaw.engine.state import ToolDiscoveryLedger
from prismclaw.engine.toolkit.registry.registry import ToolRegistry


class _Tool:
    name = "server:lookup"
    description = "lookup"
    tool_class = "read"
    effect_class = "pure_read"
    deferred = True
    parameters = {"type": "object", "properties": {}}
    server_config = {}


def test_discovery_delta_escapes_query_and_replay_has_stable_digest() -> None:
    registry = ToolRegistry()
    registry.register(_Tool())  # type: ignore[arg-type]
    catalog = RuntimeCatalog(tool_registry=registry)
    ledger = ToolDiscoveryLedger.model_validate(
        {
            "records": [
                {
                    "canonical_name": "server:lookup",
                    "query": 'zh: <script>alert("x")</script> | en: lookup',
                    "discovered_via": "tool_search",
                }
            ]
        }
    )

    first = build_capability_delta_blocks(
        capability_catalog=catalog,
        discovered_tool_ledger=ledger,
        visible_tool_names={"server:lookup"},
    )
    second = build_capability_delta_blocks(
        capability_catalog=catalog,
        discovered_tool_ledger=ledger,
        visible_tool_names={"server:lookup"},
    )
    hidden = build_capability_delta_blocks(
        capability_catalog=catalog,
        discovered_tool_ledger=ledger,
        visible_tool_names=set(),
    )

    assert len(first) == len(second) == 1
    assert hidden == []
    assert "<script>" not in first[0].content
    assert "&lt;script&gt;" in first[0].content
    assert first[0].state_payload is not None
    assert second[0].state_payload is not None
    assert first[0].state_payload["digest"] == second[0].state_payload["digest"]
