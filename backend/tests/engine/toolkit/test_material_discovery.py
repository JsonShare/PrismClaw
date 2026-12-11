from __future__ import annotations

import json
from pathlib import Path

import pytest

from prismclaw.engine.runtime.agent.executor import RuntimeExecutor
from prismclaw.engine.runtime.in_process_client import InProcessRuntimeClient
from prismclaw.engine.toolkit.builtin import file_tools
from prismclaw.engine.toolkit.file.glob import GlobTool
from prismclaw.engine.toolkit.file.grep import GrepTool
from prismclaw.engine.toolkit.file.workspace import WorkspaceResolver
from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext
from prismclaw.infra import workspace_paths
from prismclaw.schema.config.config import WorkspaceConfig


@pytest.fixture
def resolver(tmp_path: Path) -> WorkspaceResolver:
    return WorkspaceResolver(WorkspaceConfig(workspaces={"default": str(tmp_path)}))


@pytest.fixture(autouse=True)
def _session_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _resolve_session_dir(_user_id: str, _workspace_id: str, session_id: str) -> Path:
        return tmp_path / "sessions" / session_id

    monkeypatch.setattr(workspace_paths, "resolve_session_dir", _resolve_session_dir)
    for name in ("current", "old-session"):
        (tmp_path / "sessions" / name / "inbox").mkdir(parents=True)


def _context(tmp_path: Path) -> ToolContext:
    return ToolContext(
        workspace_id="default",
        workspace_path=tmp_path,
        session_id="current",
        user_id="tester",
        runtime=InProcessRuntimeClient(),
    )


def _payload(result: object) -> dict[str, object]:
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_glob_history_path_can_be_read_directly(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    target = tmp_path / "sessions" / "old-session" / "inbox" / "生效判决书.txt"
    target.write_text("判决内容", encoding="utf-8")

    result = await GlobTool(resolver).execute(
        {"pattern": "**/*判决*", "path": "sessions", "_call_id": "g1"},
        _context(tmp_path),
    )

    assert result.is_error is False
    payload = _payload(result)
    assert payload["found"] is True
    assert payload["paths"] == ["sessions/old-session/inbox/生效判决书.txt"]
    read = await file_tools.ReadTool(resolver).execute(
        {"file_path": payload["paths"][0], "_call_id": "r1"},
        _context(tmp_path),
    )
    assert read.is_error is False
    assert "判决内容" in read.content[0].text


@pytest.mark.asyncio
async def test_glob_current_inbox_uses_short_virtual_prefix(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    (tmp_path / "sessions" / "current" / "inbox" / "材料.txt").write_text("x")

    result = await GlobTool(resolver).execute(
        {"pattern": "**/*", "path": "inbox", "_call_id": "g-current"},
        _context(tmp_path),
    )

    assert _payload(result)["paths"] == ["inbox/材料.txt"]


@pytest.mark.asyncio
async def test_glob_project_path_can_be_read_directly(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    (tmp_path / "材料.txt").write_text("x")

    result = await GlobTool(resolver).execute(
        {"pattern": "**/*.txt", "path": "project", "_call_id": "g2"},
        _context(tmp_path),
    )

    assert _payload(result)["paths"] == ["project/材料.txt"]


@pytest.mark.asyncio
async def test_glob_excludes_current_session_system_files(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    work = tmp_path / "sessions" / "current" / ".work" / "cache"
    work.mkdir(parents=True)
    (work / "job.json").write_text("{}")
    (tmp_path / "sessions" / "current" / "inbox" / "材料.txt").write_text("x")

    result = await GlobTool(resolver).execute(
        {"pattern": "**/*", "path": "sessions/current", "_call_id": "g-system"},
        _context(tmp_path),
    )

    paths = _payload(result)["paths"]
    assert paths == ["inbox/材料.txt"]


@pytest.mark.asyncio
async def test_glob_zero_matches_is_successful_not_found(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    result = await GlobTool(resolver).execute(
        {"pattern": "**/*不存在*", "path": "sessions", "_call_id": "g3"},
        _context(tmp_path),
    )

    assert result.is_error is False
    assert _payload(result) == {
        "found": False,
        "paths": [],
        "count": 0,
        "truncated": False,
    }


@pytest.mark.asyncio
async def test_glob_missing_search_root_is_an_error(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    result = await GlobTool(resolver).execute(
        {"pattern": "**/*", "path": "project/missing", "_call_id": "g4"},
        _context(tmp_path),
    )

    assert result.is_error is True
    assert "directory not found" in result.content[0].text


@pytest.mark.asyncio
async def test_runtime_fs_glob_reports_missing_search_root(tmp_path: Path) -> None:
    executor = RuntimeExecutor(workspace_root=str(tmp_path))
    response = await executor.fs_glob("**/*", str(tmp_path / "missing"))

    assert response["entries"] == []
    assert "directory not found" in response["error"]


@pytest.mark.asyncio
async def test_grep_history_match_path_can_be_read_directly(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    target = tmp_path / "sessions" / "old-session" / "inbox" / "裁判.txt"
    target.write_text("案号：（2026）测试\n", encoding="utf-8")

    result = await GrepTool(resolver).execute(
        {"pattern": "案号", "path": "sessions", "_call_id": "gr1"},
        _context(tmp_path),
    )

    assert result.is_error is False
    payload = _payload(result)
    assert payload["found"] is True
    assert payload["matches"][0]["path"] == "sessions/old-session/inbox/裁判.txt"
    read = await file_tools.ReadTool(resolver).execute(
        {"file_path": payload["matches"][0]["path"], "_call_id": "r-grep"},
        _context(tmp_path),
    )
    assert read.is_error is False
    assert "测试" in read.content[0].text


@pytest.mark.asyncio
async def test_grep_zero_matches_and_missing_root_are_distinct(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    ctx = _context(tmp_path)
    empty = await GrepTool(resolver).execute(
        {"pattern": "不存在的关键词", "path": "sessions", "_call_id": "gr2"},
        ctx,
    )
    assert empty.is_error is False
    assert _payload(empty)["found"] is False

    missing = await GrepTool(resolver).execute(
        {"pattern": "x", "path": "project/missing", "_call_id": "gr3"},
        ctx,
    )
    assert missing.is_error is True
    assert "directory not found" in missing.content[0].text


@pytest.mark.asyncio
async def test_read_missing_file_is_normal_not_found(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": "inbox/不存在.pdf", "_call_id": "r1"},
        _context(tmp_path),
    )

    assert result.is_error is False
    payload = _payload(result)
    assert payload["found"] is False
    assert payload["path"] == "inbox/不存在.pdf"


@pytest.mark.asyncio
async def test_read_unique_whitespace_variant_docx_is_corrected(tmp_path, resolver):
    from docx import Document

    actual = (
        tmp_path
        / "sessions"
        / "current"
        / "inbox"
        / "2025年10月22日 黄女士（袁）.docx"
    )
    doc = Document()
    doc.add_paragraph("病历事实：患者已完成检查。")
    doc.save(actual)

    result = await file_tools.ReadTool(resolver).execute(
        {
            "file_path": "inbox/2025 年 10 月 22 日 黄女士（袁）.docx",
            "_call_id": "r-whitespace-docx",
        },
        _context(tmp_path),
    )

    assert result.is_error is False
    text = "".join(
        block.text for block in result.content if isinstance(block, file_tools.TextBlock)
    )
    assert "病历事实：患者已完成检查。" in text
    assert "路径已自动纠正" in text
    assert "inbox/2025年10月22日 黄女士（袁）.docx" in text


@pytest.mark.asyncio
async def test_read_multiple_whitespace_variants_only_returns_candidates(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    inbox = tmp_path / "sessions" / "current" / "inbox"
    (inbox / "2025年病历.txt").write_text("one", encoding="utf-8")
    (inbox / "2025  年病历.txt").write_text("two", encoding="utf-8")

    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": "inbox/2025 年病历.txt", "_call_id": "r-ambiguous"},
        _context(tmp_path),
    )

    assert result.is_error is False
    payload = _payload(result)
    assert payload["found"] is False
    assert len(payload["suggested_paths"]) == 2
    assert "多个" in payload["message"]


@pytest.mark.asyncio
async def test_read_whitespace_variant_does_not_match_other_session_directory(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    other = tmp_path / "sessions" / "old-session" / "inbox" / "材料.txt"
    other.write_text("other session", encoding="utf-8")

    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": "inbox/材 料.txt", "_call_id": "r-same-dir-only"},
        _context(tmp_path),
    )

    payload = _payload(result)
    assert payload["found"] is False
    assert "suggested_paths" not in payload
    assert "suggested_path" not in payload


@pytest.mark.asyncio
async def test_read_bare_project_path_miss_suggests_project_prefix(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "case.md").write_text("案卷", encoding="utf-8")

    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": "fixtures/case.md", "_call_id": "r-project-hint"},
        _context(tmp_path),
    )

    assert result.is_error is False
    payload = _payload(result)
    assert payload["found"] is False
    assert payload["suggested_path"] == "project/fixtures/case.md"
    assert "project/fixtures/case.md" in payload["message"]

    corrected = await file_tools.ReadTool(resolver).execute(
        {"file_path": payload["suggested_path"], "_call_id": "r-project-corrected"},
        _context(tmp_path),
    )
    assert corrected.is_error is False
    assert "案卷" in corrected.content[0].text


@pytest.mark.asyncio
async def test_read_missing_project_path_does_not_invent_suggestion(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": "fixtures/missing.md", "_call_id": "r-no-hint"},
        _context(tmp_path),
    )

    payload = _payload(result)
    assert payload["found"] is False
    assert "suggested_path" not in payload


@pytest.mark.asyncio
async def test_read_outside_workspace_remains_an_error(
    tmp_path: Path, resolver: WorkspaceResolver
) -> None:
    outside = tmp_path.parent / "outside-secret.txt"
    result = await file_tools.ReadTool(resolver).execute(
        {"file_path": str(outside), "_call_id": "r2"},
        _context(tmp_path),
    )

    assert result.is_error is True
    assert "越出工作区边界" in result.content[0].text
