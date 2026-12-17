"""把当前持久绑定的 profile 投影到本轮 provider 工具 Schema。"""

from __future__ import annotations

import copy
from typing import Any

from prismclaw.schema.agent.review_profile import SUBMIT_TOOL
from prismclaw.schema.agent.task_types import DeliveryContract


def project_review_tool_schema(
    tools_for_llm: list[dict[str, Any]],
    contract: DeliveryContract | None,
) -> list[dict[str, Any]]:
    if contract is None:
        return tools_for_llm
    from .submit_tool import SubmitDocumentReviewTool

    parameters = SubmitDocumentReviewTool().schema_for(contract)
    projected: list[dict[str, Any]] = []
    found = False
    for item in tools_for_llm:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or function.get("name") != SUBMIT_TOOL:
            projected.append(item)
            continue
        found = True
        copied = copy.deepcopy(item)
        copied["function"]["parameters"] = parameters
        projected.append(copied)
    if not found:
        return tools_for_llm
    return projected


__all__ = ["project_review_tool_schema"]
