"""动态审阅 Schema 不修改全局工具，并随 profile 指纹进入请求工具池。"""

from __future__ import annotations

import copy
import json

from prismclaw.engine.compression.digest import build_tool_pool_id
from prismclaw.engine.toolkit.document_review.schema_projection import (
    project_review_tool_schema,
)
from prismclaw.schema.agent.review_profile import SUBMIT_TOOL
from prismclaw.schema.agent.task_types import DeliveryContract
from tests.support import review_contract_profile


def _contract(severities: list[str]) -> DeliveryContract:
    profile = review_contract_profile()
    profile["finding_schema"]["properties"]["severity"]["enum"] = severities
    profile["annotation"]["labels"] = {value: value for value in severities}
    profile["annotation"]["colors"] = {value: "ff0000" for value in severities}
    return DeliveryContract(name="expert:review", profile_json=json.dumps(profile))


def _tools() -> list[dict]:
    return [
        {"type": "function", "function": {"name": "read", "parameters": {}}},
        {
            "type": "function",
            "function": {"name": SUBMIT_TOOL, "parameters": {"properties": {}}},
        },
    ]


def test_projection_is_per_request_and_changes_tool_pool_fingerprint() -> None:
    original = _tools()
    before = copy.deepcopy(original)
    alpha = _contract(["high"])
    beta = _contract(["low"])

    projected_alpha = project_review_tool_schema(original, alpha)
    projected_beta = project_review_tool_schema(original, beta)

    assert original == before
    assert projected_alpha is not original
    alpha_item = next(item for item in projected_alpha if item["function"]["name"] == SUBMIT_TOOL)
    beta_item = next(item for item in projected_beta if item["function"]["name"] == SUBMIT_TOOL)
    assert alpha_item["function"]["parameters"]["properties"]["findings"]["items"]["properties"][
        "severity"
    ]["enum"] == ["high"]
    assert beta_item["function"]["parameters"]["properties"]["findings"]["items"]["properties"][
        "severity"
    ]["enum"] == ["low"]
    assert build_tool_pool_id(projected_alpha) != build_tool_pool_id(projected_beta)


def test_no_contract_leaves_static_schema_untouched() -> None:
    tools = _tools()
    assert project_review_tool_schema(tools, None) is tools
