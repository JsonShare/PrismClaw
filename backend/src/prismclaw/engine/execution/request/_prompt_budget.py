from __future__ import annotations

from prismclaw.schema.content.context import ContextBlock


def _block_from_text(
    *,
    name: str,
    text: str,
    zone: str,
    truncatable: bool,
    cacheable: bool,
    priority: str = "medium",
) -> ContextBlock:
    return ContextBlock(
        id=name,
        zone=zone,
        source=name,
        content=text,
        stability=("stable" if zone == "static" else "volatile"),
        priority=priority,
        cacheable=cacheable,
        truncatable=truncatable,
    )
