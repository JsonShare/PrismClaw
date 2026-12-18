"""附件渲染契约测试。

锁定 attachments.py 的架构不变量（不是实现细节）：

1. kind → (真实 path, 正确工具) 的引用映射，引用文本不得出现完整性断言
2. 存在降级 / 未提取附件时，任何通道都不得出现完整性断言
3. 通道隔离：display 只放附件块与中性占位；policy 只在有附件或消息提到上传文件时出现
4. 混合输入（2 图 + 1 文档 + 1 不支持格式 + 超预算）→ 只给引用清单
"""

from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest
from docx import Document

from prismclaw.engine.execution.request import attachments as attachments_mod
from prismclaw.engine.toolkit.file.workspace import attachment_tool_path
from prismclaw.schema.agent.data_types import AttachmentRef, FileBlock, ImageBlock, TextBlock

# 完整性断言词：任何通道都不得对附件内容使用这些表述。
_COMPLETENESS_MARKERS = ("完整", "全部", "所有", "complete", "all of", "everything")


def _flat(content: object) -> str:
    """把 display/llm content（字符串或块列表）摊平成文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(getattr(block, "text", "") or "" for block in content)  # type: ignore[union-attr]


def _assert_no_completeness_claim(text: str) -> None:
    lowered = text.lower()
    for marker in _COMPLETENESS_MARKERS:
        assert marker not in lowered, f"completeness claim {marker!r} in: {text}"


def _image(path: str, ocr: str | None = None) -> ImageBlock:
    block = ImageBlock(type="image", data="", mime_type="image/png", source_path=path)
    if ocr is not None:
        block.text = ocr
    return block


def _stub_ocr(monkeypatch: pytest.MonkeyPatch, results: dict[str, str]) -> None:
    monkeypatch.setattr(attachments_mod, "_batch_ocr_attachments", lambda **_: results)


def _route(
    workspace: Path,
    message: str,
    raw: list[object],
    session_id: str = "",
    referenced_files: list[str] | None = None,
) -> attachments_mod.AttachmentRoutingDecision:
    return attachments_mod.route_attachments_for_turn(
        user_message=message,
        raw_attachments=raw,
        workspace_path=workspace,
        session_id=session_id,
        referenced_files=referenced_files or (),
    )


# ---------------------------------------------------------------------------
# 1. kind → path + 工具
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unit", "must_contain"),
    [
        (
            attachments_mod.AttachmentUnit(path="u/a.png", kind="image", image_index=2),
            ("u/a.png", "read 工具"),
        ),
        (
            attachments_mod.AttachmentUnit(path="u/a.png", kind="image", image_index=2, chars=120),
            ("u/a.png", "read 工具", "120"),
        ),
        (
            attachments_mod.AttachmentUnit(
                path="u/spec.docx",
                kind="document",
                chars=900,
                content_blocks=[TextBlock(type="text", text="x" * 900)],
            ),
            ("u/spec.docx", "read"),
        ),
        (attachments_mod.AttachmentUnit(path="u/blob.bin", kind="file"), ("u/blob.bin", "read")),
    ],
)
def test_reference_carries_path_tool_and_no_completeness_claim(
    unit: attachments_mod.AttachmentUnit, must_contain: tuple[str, ...]
) -> None:
    notes = attachments_mod._reference_lines(
        unit, image_total=2, include_self=True, ocr_inlined=False
    )
    assert len(notes) == 1
    note = notes[0]
    for fragment in must_contain:
        assert fragment in note
    _assert_no_completeness_claim(note)


# ---------------------------------------------------------------------------
# 2. 降级 / 未提取附件 → 任何通道都无完整性断言
# ---------------------------------------------------------------------------


def test_no_completeness_claim_when_image_ocr_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_ocr(monkeypatch, {})
    decision = _route(
        tmp_path, "", [{"type": "image", "source_path": "uploads/a.png", "mime_type": "image/png"}]
    )

    llm = _flat(decision.llm_content)
    assert "uploads/a.png" in llm and "read 工具" in llm
    for channel in (decision.display_content, decision.llm_content, decision.attachment_guidance):
        _assert_no_completeness_claim(_flat(channel))


def test_no_completeness_claim_when_file_not_extracted(tmp_path: Path) -> None:
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "blob.xyz").write_bytes(b"binary")
    decision = _route(
        tmp_path, "看下这个文件", [{"type": "file", "path": "uploads/blob.xyz", "name": "blob.xyz"}]
    )

    llm = _flat(decision.llm_content)
    assert "uploads/blob.xyz" in llm
    for channel in (decision.display_content, decision.llm_content, decision.attachment_guidance):
        _assert_no_completeness_claim(_flat(channel))


# ---------------------------------------------------------------------------
# 3. 通道隔离
# ---------------------------------------------------------------------------


def test_policy_only_when_attachments_or_uploaded_paths(tmp_path: Path) -> None:
    plain = _route(tmp_path, "今天天气如何", [])
    assert plain.attachment_guidance is None
    # 无附件时消息原样透传，不附加任何附件叙述
    assert plain.display_content == "今天天气如何" and plain.llm_content == "今天天气如何"

    mentioned = _route(tmp_path, "看看 uploads/report.md 的内容", [])
    assert mentioned.attachment_guidance is not None


def test_display_channel_has_no_policy_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_ocr(monkeypatch, {"uploads/a.png": "红色警示框"})
    decision = _route(
        tmp_path, "", [{"type": "image", "source_path": "uploads/a.png", "mime_type": "image/png"}]
    )

    display = _flat(decision.display_content)
    assert "Attachment Handling" not in display
    # 无文字说明 → display 只含附件块本身，不再附加「已上传附件」冗余占位文字
    # （缩略图/文件卡即为可视指示）；占位文字本身也不得含任何指令。
    assert "已上传附件" not in display
    assert "read" not in display.lower()
    # 附件仍以块形式进入 display（缩略图渲染依赖该块，而非占位文字）
    assert isinstance(decision.display_content, list)
    assert any(getattr(b, "type", None) == "image" for b in decision.display_content)


def test_display_truncation_never_leaks_into_llm(tmp_path: Path) -> None:
    """display 与 llm 两通道解耦：文档正文只进 llm 通道（完整），display 仅源文件卡，
    绝不把解析出的长正文铺进气泡（亦无截断泄漏）。"""
    long_text = "y" * 100_000
    doc = FileBlock(type="file", path="uploads/big.md", name="big.md")
    projection = attachments_mod.project_blocks(
        [doc], {"uploads/big.md": [TextBlock(type="text", text=long_text)]}
    )

    display_blocks = [b for unit in projection.entries for b in unit.display_blocks]
    llm_text = _flat(attachments_mod._render_llm(projection, inlined=True, char_budget=10**9))
    # display 只含源文件卡（无解析正文，更无截断泄露）
    assert len(display_blocks) == 1
    assert display_blocks[0].type == "file"
    assert getattr(display_blocks[0], "is_source_document", False) is True
    assert display_blocks[0].path == "uploads/big.md"
    assert all(getattr(b, "text", None) != long_text for b in display_blocks)
    # llm 通道拿到完整正文
    assert long_text in llm_text


def test_repeated_file_path_keeps_image_indices_within_total() -> None:
    """同一文档被重复挂载时，引用序号不得越界。"""
    doc = FileBlock(type="file", path="uploads/spec.docx", name="spec.docx")
    projection = attachments_mod.project_blocks(
        [doc, doc],
        {"uploads/spec.docx": [_image("uploads/img/a.png"), _image("uploads/img/b.png")]},
    )
    notes = _flat(attachments_mod._render_llm(projection, inlined=True, char_budget=10**9))
    assert projection.image_total == 4
    assert "#4/4" in notes and "#3/4" in notes
    assert "#1/1" not in notes and "#5/" not in notes


def test_image_payload_without_path_is_not_announced_as_readable(tmp_path: Path) -> None:
    """无工作区路径的图片无法 read_image，不得出现在任何叙述里。"""
    decision = _route(tmp_path, "", [{"type": "image", "data": "BASE64", "mime_type": "image/png"}])
    assert decision.display_content == "" and decision.llm_content == ""
    assert decision.attachment_guidance is None
    assert decision.downgraded_image_count == 0


def test_inlined_ocr_images_need_no_tool_reference(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """有 OCR 文本且未超预算时，图片内容已在上下文，不应再要求调用工具。"""
    _stub_ocr(monkeypatch, {"u/a.png": "柱状图", "u/b.png": "折线图"})
    raw = [
        {"type": "image", "source_path": "u/a.png", "mime_type": "image/png"},
        {"type": "image", "source_path": "u/b.png", "mime_type": "image/png"},
    ]
    decision = _route(tmp_path, "对比两张图", raw)

    llm = _flat(decision.llm_content)
    assert "柱状图" in llm and "折线图" in llm
    assert decision.downgraded_image_count == 0


def test_document_without_text_falls_back_to_file_reference() -> None:
    """提取结果为空白文本（如纯图片 pptx）时按未提取处理，给 read 引用而非空内容。"""
    doc = FileBlock(type="file", path="uploads/deck.pptx", name="deck.pptx")
    projection = attachments_mod.project_blocks(
        [doc], {"uploads/deck.pptx": [TextBlock(type="text", text="  \n")]}
    )

    assert [unit.kind for unit in projection.entries] == ["file"]
    llm = _flat(attachments_mod._render_llm(projection, inlined=True, char_budget=10**9))
    assert "uploads/deck.pptx" in llm and "read 工具" in llm


def test_file_refs_include_ref_id_and_optional_refs_path(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    refs = workspace / "sessions" / "s1" / "inbox" / ".refs"
    refs.mkdir(parents=True)
    (refs / "合同.docx").write_bytes(b"docx")
    raw = [
        {
            "type": "file",
            "path": "sessions/s1/inbox/.refs/合同.docx",
            "name": "合同.docx",
        }
    ]

    decision = _route(workspace, "审查", raw, session_id="s1")

    assert len(decision.references) == 1
    ref = decision.references[0]
    assert ref.ref_id.startswith("att_")
    assert ref.path == "sessions/s1/inbox/.refs/合同.docx"
    session_root = workspace / "sessions" / "s1"
    assert attachment_tool_path(ref, workspace, session_root) == ("inbox/.refs/合同.docx")
    assert ref.name == "合同.docx"
    assert ref.ref_id in (decision.attachment_guidance or "")
    assert "不要主动 `ls inbox/.refs`" in (decision.attachment_guidance or "")


def test_cross_session_ref_keeps_physical_session_path(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    other = workspace / "sessions" / "s2" / "inbox"
    other.mkdir(parents=True)
    (other / "合同.docx").write_bytes(b"docx")
    raw = [
        {
            "type": "file",
            "path": "sessions/s2/inbox/合同.docx",
            "name": "合同.docx",
        }
    ]

    decision = _route(workspace, "审查", raw, session_id="s1")

    assert decision.references[0].path == "sessions/s2/inbox/合同.docx"
    assert (
        attachment_tool_path(decision.references[0], workspace, workspace / "sessions" / "s1")
        == "sessions/s2/inbox/合同.docx"
    )


def test_referenced_files_merge_with_uploads_by_canonical_path(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    inbox = workspace / "sessions" / "s1" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "a.md").write_text("a", encoding="utf-8")
    (workspace / "project.md").write_text("p", encoding="utf-8")
    docs = workspace / "docs"
    docs.mkdir()
    (docs / "guide.md").write_text("guide", encoding="utf-8")

    decision = _route(
        workspace,
        "审查",
        [{"type": "file", "path": "sessions/s1/inbox/a.md", "name": "a.md"}],
        session_id="s1",
        referenced_files=[
            "sessions/s1/inbox/a.md",
            "project.md",
            "docs/guide.md",
            "missing.md",
        ],
    )

    assert [ref.path for ref in decision.references] == [
        "sessions/s1/inbox/a.md",
        "project.md",
        "docs/guide.md",
    ]
    session_root = workspace / "sessions" / "s1"
    assert [attachment_tool_path(ref, workspace, session_root) for ref in decision.references] == [
        "inbox/a.md",
        "project/project.md",
        "project/docs/guide.md",
    ]
    assert len({ref.ref_id for ref in decision.references}) == 3


def test_attachment_paths_are_physical_not_model_virtual_prefixes(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    physical_project = workspace / "project"
    physical_project.mkdir(parents=True)
    (physical_project / "notes.md").write_text("physical", encoding="utf-8")
    (workspace / "notes.md").write_text("wrong", encoding="utf-8")

    decision = _route(
        workspace,
        "审查",
        [{"type": "file", "path": "project/notes.md", "name": "notes.md"}],
        session_id="s1",
        referenced_files=["inbox/a.md", "/tmp/outside.md", "../secret.md"],
    )

    assert [ref.path for ref in decision.references] == ["project/notes.md"]
    assert decision.references[0].name == "notes.md"
    guidance = decision.attachment_guidance or ""
    assert "project/project/notes.md" in guidance


def test_root_refs_remain_visible_after_session_creation(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    root_refs = workspace / ".refs"
    root_refs.mkdir(parents=True)
    (root_refs / "root.md").write_text("root", encoding="utf-8")
    decision = _route(workspace, "审查", [], session_id="s1", referenced_files=[".refs/root.md"])
    assert [ref.path for ref in decision.references] == [".refs/root.md"]
    assert decision.attachment_guidance is not None
    assert "att_" in decision.attachment_guidance


def test_cross_session_preview_does_not_write_source_session(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    other = workspace / "sessions" / "s2" / "inbox"
    other.mkdir(parents=True)
    document = Document()
    document.add_paragraph("跨会话合同正文")
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg"
        "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg=="
    )
    image_path = tmp_path / "pixel.png"
    image_path.write_bytes(image)
    document.add_picture(str(image_path))
    source = other / "合同.docx"
    output = io.BytesIO()
    document.save(output)
    source.write_bytes(output.getvalue())
    before = sorted(p.relative_to(other.parent).as_posix() for p in other.parent.rglob("*"))

    decision = _route(
        workspace,
        "预览",
        [{"type": "file", "path": source.relative_to(workspace).as_posix()}],
        session_id="s1",
    )

    assert "跨会话合同正文" in _flat(decision.llm_content)
    after = sorted(p.relative_to(other.parent).as_posix() for p in other.parent.rglob("*"))
    assert after == before
    assert decision.references[0].path == "sessions/s2/inbox/合同.docx"


def test_markdown_outside_image_does_not_fail_whole_attachment(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    docs = workspace / "docs"
    docs.mkdir(parents=True)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not-a-real-png")
    source = docs / "a.md"
    source.write_text("![外部图片](../../outside.png)\n\n正文仍应保留", encoding="utf-8")

    decision = _route(
        workspace,
        "预览",
        [{"type": "file", "path": "docs/a.md", "name": "a.md"}],
        session_id="s1",
    )

    llm = _flat(decision.llm_content)
    assert "正文仍应保留" in llm
    assert "outside.png" not in llm
    assert "图片 0 张" not in llm
    assert "图片 1 张" not in llm
    assert decision.downgraded_image_count == 0
    assert decision.references[0].path == "docs/a.md"


def test_project_docx_embedded_image_uses_readable_work_cache_path(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    project = workspace / "project"
    project.mkdir(parents=True)
    document = Document()
    document.add_paragraph("带图合同")
    image_path = tmp_path / "pixel.png"
    image_path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNg"
            "YGBgAAAABQABh6FO1AAAAABJRU5ErkJggg=="
        )
    )
    document.add_picture(str(image_path))
    source = project / "contract.docx"
    output = io.BytesIO()
    document.save(output)
    source.write_bytes(output.getvalue())

    decision = _route(
        workspace,
        "预览",
        [{"type": "file", "path": "project/contract.docx", "name": "contract.docx"}],
        session_id="s1",
    )

    llm = _flat(decision.llm_content)
    assert "project/.work/cache/extracted/" in llm
    assert "(.work/cache/extracted/" not in llm


def test_cross_session_unextracted_file_keeps_physical_tool_path(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    other = workspace / "sessions" / "s2" / "inbox"
    other.mkdir(parents=True)
    (other / "same.xyz").write_bytes(b"binary")

    decision = _route(
        workspace,
        "读取",
        [{"type": "file", "path": "sessions/s2/inbox/same.xyz", "name": "same.xyz"}],
        session_id="s1",
    )

    llm = _flat(decision.llm_content)
    assert "sessions/s2/inbox/same.xyz" in llm
    assert "File inbox/same.xyz" not in llm


def test_attachment_ref_rejects_parent_traversal() -> None:
    with pytest.raises(ValueError, match="规范的工作区相对 POSIX 路径"):
        AttachmentRef(ref_id="att-1", path="../outside.txt")


def test_attachment_manifest_round_trip_and_restore_failures(tmp_path: Path) -> None:
    from prismclaw.engine.execution.request.attachments import (
        AttachmentRestoreError,
        build_attachment_manifest,
        restore_attachment_refs,
    )

    source = tmp_path / "sessions" / "s1" / "inbox" / "合同.md"
    source.parent.mkdir(parents=True)
    source.write_text("原始内容", encoding="utf-8")
    refs = (AttachmentRef(ref_id="att_old", path="sessions/s1/inbox/合同.md"),)
    manifest = build_attachment_manifest(refs, tmp_path)
    session_root = tmp_path / "sessions" / "s1"

    restored = restore_attachment_refs(manifest, workspace_path=tmp_path, session_root=session_root)
    assert restored[0].ref_id != "att_old"
    assert restored[0].path == refs[0].path

    source.write_text("已变更", encoding="utf-8")
    with pytest.raises(AttachmentRestoreError) as changed:
        restore_attachment_refs(manifest, workspace_path=tmp_path, session_root=session_root)
    assert changed.value.code == "attachment_changed"

    source.unlink()
    with pytest.raises(AttachmentRestoreError) as missing:
        restore_attachment_refs(manifest, workspace_path=tmp_path, session_root=session_root)
    assert missing.value.code == "attachment_missing"


def test_restore_selects_spec_by_task_not_global_latest() -> None:
    from prismclaw.engine.execution.loop.ownership import _restore_task_spec_from_tree
    from prismclaw.schema.agent.task_types import TaskSpec
    from prismclaw.schema.session.types import CustomEntry, SessionHeader, SessionTree

    tree = SessionTree(header=SessionHeader(id="s1", workspace_id="w", agent_id="a"))
    for task_id, message in (("t1", "first"), ("t2", "second")):
        spec = TaskSpec(
            task_id=task_id,
            session_id="s1",
            goal=message,
            source_message=message,
            attachment_refs=[],
            designated_skills=[],
            review_contract=None,
        )
        entry = CustomEntry(
            id=f"e-{task_id}",
            parent_id=tree.leaf_id,
            timestamp="2026-01-01T00:00:00Z",
            custom_type="task_spec_snapshot",
            data=spec.model_dump(mode="json"),
        )
        tree.entries[entry.id] = entry
        tree.order.append(entry.id)
        tree.leaf_id = entry.id

    assert _restore_task_spec_from_tree(tree, "t1").source_message == "first"
    assert _restore_task_spec_from_tree(tree, "missing") is None


def test_restore_rejects_corrupt_task_spec_instead_of_falling_back() -> None:
    import pytest

    from prismclaw.engine.execution.loop.ownership import _restore_task_spec_from_tree
    from prismclaw.schema.agent.task_types import TaskSpec
    from prismclaw.schema.session.types import CustomEntry, SessionHeader, SessionTree

    tree = SessionTree(header=SessionHeader(id="s1", workspace_id="w", agent_id="a"))
    valid = TaskSpec(
        task_id="t1",
        session_id="s1",
        goal="review",
        attachment_refs=[],
        designated_skills=[],
        review_contract=None,
    )
    old_entry = CustomEntry(
        id="e-old",
        parent_id=tree.leaf_id,
        timestamp="2026-01-01T00:00:00Z",
        custom_type="task_spec_snapshot",
        data=valid.model_dump(mode="json"),
    )
    tree.entries[old_entry.id] = old_entry
    tree.order.append(old_entry.id)
    tree.leaf_id = old_entry.id
    corrupt_entry = CustomEntry(
        id="e-corrupt",
        parent_id=tree.leaf_id,
        timestamp="2026-01-02T00:00:00Z",
        custom_type="task_spec_snapshot",
        data={**valid.model_dump(mode="json"), "review_contract": "invalid"},
    )
    tree.entries[corrupt_entry.id] = corrupt_entry
    tree.order.append(corrupt_entry.id)
    tree.leaf_id = corrupt_entry.id

    with pytest.raises(ValueError, match="e-corrupt"):
        _restore_task_spec_from_tree(tree, "t1")
    assert tree.header.id == "s1"


def test_task_spec_display_projection_skips_corrupt_event() -> None:
    from prismclaw.schema.session.projection import SessionProjectionEngine
    from prismclaw.schema.session.types import CustomEntry, SessionHeader, SessionTree

    tree = SessionTree(header=SessionHeader(id="s1", workspace_id="w", agent_id="a"))
    corrupt = CustomEntry(
        id="e-corrupt",
        parent_id=None,
        timestamp="2026-01-02T00:00:00Z",
        custom_type="task_spec_snapshot",
        data={"task_id": "t1", "review_contract": "invalid"},
    )
    tree.entries[corrupt.id] = corrupt
    tree.leaf_id = corrupt.id

    projection = SessionProjectionEngine(tree).task
    assert projection.get_task_specs() == []
    assert projection.get_latest_task_spec() is None
    with pytest.raises(ValueError, match="e-corrupt"):
        projection.get_task_specs(strict=True)


def test_referenced_outbox_file_is_not_an_attachment_ref(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    outbox = workspace / "sessions" / "s1" / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "result.docx").write_bytes(b"x")
    decision = _route(
        workspace,
        "看下交付物",
        [],
        session_id="s1",
        referenced_files=["sessions/s1/outbox/result.docx"],
    )
    assert decision.references == ()


def test_workspace_escaping_paths_are_dropped(tmp_path: Path) -> None:
    """越界路径（``..`` / 绝对路径）不是附件：不得内联内容，也不得出现在任何通道。"""
    outside = tmp_path.parent / "outside_secret.md"
    outside.write_text("SECRET", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    decision = _route(
        workspace,
        "",
        [
            {"type": "file", "path": "../outside_secret.md", "name": "secret.md"},
            {"type": "file", "path": str(outside), "name": "secret.md"},
            {"type": "image", "source_path": "../outside_secret.md", "mime_type": "text/markdown"},
        ],
    )
    for channel in (decision.display_content, decision.llm_content, decision.attachment_guidance):
        assert "SECRET" not in _flat(channel) and "outside_secret" not in _flat(channel)
    assert decision.downgraded_image_count == 0


def test_image_only_document_keeps_document_kind_and_image_references() -> None:
    """只有内嵌图片的文档不是"无内容文件"：文档引用指向图像清单，图片走 read。"""
    doc = FileBlock(type="file", path="uploads/deck.docx", name="deck.docx")
    projection = attachments_mod.project_blocks(
        [doc], {"uploads/deck.docx": [_image("uploads/img/slide1.png")]}
    )

    assert [unit.kind for unit in projection.entries] == ["document"]
    llm = _flat(attachments_mod._render_llm(projection, inlined=True, char_budget=10**9))
    assert "uploads/deck.docx" in llm and "请见下方图片引用" in llm
    assert "uploads/img/slide1.png" in llm and "read 工具" in llm


# ---------------------------------------------------------------------------
# 4. 混合输入 + 超预算 → 仅引用清单
# ---------------------------------------------------------------------------


def test_mixed_input_over_budget_renders_reference_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "spec.md").write_text("x" * 12_000, encoding="utf-8")
    (tmp_path / "uploads" / "blob.xyz").write_bytes(b"binary")
    _stub_ocr(monkeypatch, {"uploads/a.png": "第一张图的文字"})

    raw = [
        {"type": "image", "source_path": "uploads/a.png", "mime_type": "image/png"},
        {"type": "image", "source_path": "uploads/b.png", "mime_type": "image/png"},
        {"type": "file", "path": "uploads/spec.md", "name": "spec.md"},
        {"type": "file", "path": "uploads/blob.xyz", "name": "blob.xyz"},
    ]
    # 模拟小预算：直接改属主模块的常量（无生产兼容分支）
    monkeypatch.setattr(attachments_mod, "ATTACHMENT_CHAR_BUDGET", 10_000)
    decision = _route(tmp_path, "", raw)

    llm = _flat(decision.llm_content)
    assert "超出内联预算" in llm
    for path in ("uploads/a.png", "uploads/b.png", "uploads/spec.md", "uploads/blob.xyz"):
        assert path in llm
    assert "OCR 文本已在上下文内" in llm and "其中 0 张" in llm
    assert decision.downgraded_image_count == 2
    assert decision.attachment_guidance is not None
    _assert_no_completeness_claim(llm)


def test_over_budget_document_still_references_embedded_images() -> None:
    """超预算时文档内嵌图片不会随 content_blocks 被丢弃——路径必须仍可见。"""
    doc = FileBlock(type="file", path="uploads/spec.docx", name="spec.docx")
    projection = attachments_mod.project_blocks(
        [doc],
        {
            "uploads/spec.docx": [
                TextBlock(type="text", text="x" * 20_000),
                _image("uploads/img/figure1.png"),
            ]
        },
    )

    manifest = attachments_mod._reference_manifest(projection, char_budget=10_000)
    assert "uploads/spec.docx" in manifest
    assert "uploads/img/figure1.png" in manifest and "read 工具" in manifest


def test_over_budget_document_references_embedded_image_with_ocr() -> None:
    """内嵌图带 OCR 时，超预算清单仍须给出其 path（否则该图彻底丢失）。"""
    doc = FileBlock(type="file", path="uploads/spec.docx", name="spec.docx")
    figure = _image("uploads/img/figure2.png", "图二：流程图")
    projection = attachments_mod.project_blocks(
        [doc], {"uploads/spec.docx": [TextBlock(type="text", text="x" * 20_000), figure]}
    )

    manifest = attachments_mod._reference_manifest(projection, char_budget=10_000)
    assert "uploads/img/figure2.png" in manifest
    assert "read 工具" in manifest
    # 内联模式下该图 OCR 已在正文，不应重复要求调用工具
    inline = _flat(attachments_mod._render_llm(projection, inlined=True, char_budget=10**9))
    assert "图二：流程图" in inline and "read 工具" not in inline
