"""write 工具的 content 类型守卫：JSON 对象不得直接作为字符串内容写入。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from prismclaw.engine.toolkit.builtin.file_tools import WriteTool
from prismclaw.engine.toolkit.file.workspace import WorkspaceResolver
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.schema.agent.data_types import TextBlock


def _ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace_id="ws-test", workspace_path=tmp_path)


@pytest.mark.parametrize(
    ("content", "type_name", "secret"),
    [
        ({"sources": [{"source_id": "S1"}]}, "dict", "S1"),
        (["患者姓名是李文上"], "list", "李文上"),
    ],
)
def test_write_rejects_non_string_content_with_actionable_message(
    tmp_path: Path, content: object, type_name: str, secret: str
) -> None:
    tool = WriteTool(WorkspaceResolver(None))
    result = asyncio.run(
        tool.execute(
            {
                "file_path": "tool_results/record-facts.json",
                "content": content,
                "_call_id": "c1",
            },
            _ctx(tmp_path),
        )
    )
    assert result.is_error
    text = "".join(b.text for b in result.content if isinstance(b, TextBlock))
    assert f"实际收到 {type_name}" in text
    assert "json.dumps(content, ensure_ascii=False)" in text
    assert secret not in text, "错误信息不得回显 content 值（病历 PII）"
    assert not (tmp_path / "tool_results" / "record-facts.json").exists()


def test_write_schema_description_requires_serialized_string() -> None:
    content = WriteTool.parameters["properties"]["content"]
    assert content["type"] == "string"
    assert "json.dumps" in content["description"]
    assert "ensure_ascii=False" in content["description"]
