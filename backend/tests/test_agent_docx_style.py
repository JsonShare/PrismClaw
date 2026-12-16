from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path
from typing import NoReturn

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.shared import RGBColor
from lxml import etree

from prismclaw.engine.document.agent_docx_style import (
    _CHILD_ORDER,
    normalize_agent_docx,
    should_style_new_outbox_docx,
)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _xml(path: Path, member: str = "word/document.xml") -> etree._Element:
    with zipfile.ZipFile(path) as package:
        return etree.fromstring(package.read(member))


def _attr(node: etree._Element | None, name: str) -> str | None:
    return node.get(f"{{{W}}}{name}") if node is not None else None


def _make_report(path: Path) -> None:
    doc = Document()
    normal = doc.styles["Normal"].font
    normal.name = "Arial"
    normal.size = None
    doc.add_heading("季度工作报告", level=1)
    paragraph = doc.add_paragraph("这是第一段中文正文，包含普通文字与")
    run = paragraph.add_run("加粗重点")
    run.bold = True
    run.italic = True
    run.underline = True
    run.font.color.rgb = None
    paragraph.add_run("以及后续内容。")
    doc.add_heading("一、进展", level=2)
    doc.add_paragraph("完成文档生成与交付链路。")
    doc.add_heading("细节", level=3)
    doc.add_paragraph("保留三级标题与正文层级。")
    doc.add_paragraph("右对齐落款", style=None).alignment = WD_ALIGN_PARAGRAPH.RIGHT
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "结果"
    table.cell(1, 0).text = "交付"
    table.cell(1, 1).text = "完成"
    section = doc.sections[0]
    section.header.paragraphs[0].text = "页眉文本"
    section.footer.paragraphs[0].text = "第 1 页"
    doc.save(path)


def _revision_doc(path: Path) -> None:
    doc = Document()
    p = doc.add_paragraph("原文")
    ins = OxmlElement("w:ins")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "新增"
    run.append(text)
    ins.append(run)
    p._p.append(ins)
    doc.save(path)


def test_new_docx_gets_unified_font_spacing_heading_and_table(tmp_path: Path) -> None:
    target = tmp_path / "report.docx"
    _make_report(target)
    result = normalize_agent_docx(target)
    assert result.changed

    document = _xml(target)
    styles = _xml(target, "word/styles.xml")
    normal = next(
        style
        for style in styles.findall(f"{{{W}}}style")
        if style.get(f"{{{W}}}styleId") == "Normal"
    )
    normal_rpr = normal.find(f"{{{W}}}rPr")
    fonts = normal_rpr.find(f"{{{W}}}rFonts")
    assert _attr(fonts, "eastAsia") == "仿宋_GB2312"
    assert _attr(fonts, "ascii") == "Times New Roman"
    assert _attr(normal_rpr.find(f"{{{W}}}sz"), "val") == "28"
    spacing = normal.find(f"{{{W}}}pPr").find(f"{{{W}}}spacing")
    assert _attr(spacing, "line") == "360"
    assert _attr(spacing, "lineRule") == "auto"

    paragraphs = document.findall(f".//{{{W}}}body/{{{W}}}p")
    heading = paragraphs[0]
    heading_rpr = heading.find(f"{{{W}}}r/{{{W}}}rPr")
    assert _attr(heading_rpr.find(f"{{{W}}}sz"), "val") == "32"
    assert _attr(heading_rpr.find(f"{{{W}}}rFonts"), "eastAsia") == "方正小标宋简体"
    assert _attr(heading.find(f"{{{W}}}pPr/{{{W}}}jc"), "val") == "center"
    body = paragraphs[1]
    assert _attr(body.find(f"{{{W}}}pPr/{{{W}}}spacing"), "line") == "360"
    assert _attr(body.find(f"{{{W}}}pPr/{{{W}}}ind"), "firstLine") == "560"
    right = next(p for p in paragraphs if "右对齐落款" in "".join(p.itertext()))
    right_ind = right.find(f"{{{W}}}pPr/{{{W}}}ind")
    assert _attr(right_ind, "firstLine") == "0"
    assert _attr(right_ind, "firstLineChars") == "0"

    borders = document.find(f".//{{{W}}}tbl/{{{W}}}tblPr/{{{W}}}tblBorders")
    assert _attr(borders.find(f"{{{W}}}top"), "val") == "single"
    assert _attr(borders.find(f"{{{W}}}top"), "color") == "E7E7E7"
    header_shd = document.find(f".//{{{W}}}tbl/{{{W}}}tr/{{{W}}}tc/{{{W}}}tcPr/{{{W}}}shd")
    assert _attr(header_shd, "fill") == "F9F9F9"
    page = document.find(f".//{{{W}}}sectPr/{{{W}}}pgSz")
    assert _attr(page, "w") == "11906"
    assert _attr(page, "h") == "16838"

    for part_root in (document, styles):
        for jc in part_root.iter(f"{{{W}}}jc"):
            assert _attr(jc, "val") in {
                "both",
                "left",
                "center",
                "right",
                "distribute",
                "start",
                "end",
                "highKashida",
                "lowKashida",
                "thaiDistribute",
            }
        for container_name, order in _CHILD_ORDER.items():
            rank = {name: index for index, name in enumerate(order)}
            for container in part_root.iter(f"{{{W}}}{container_name}"):
                positions = [
                    rank[etree.QName(child).localname]
                    for child in container
                    if etree.QName(child).localname in rank
                ]
                assert positions == sorted(positions), container_name


def test_content_character_semantics_and_idempotence(tmp_path: Path) -> None:
    target = tmp_path / "mixed.docx"
    _make_report(target)
    before = Document(target)
    before_text = [p.text for p in before.paragraphs]
    before_tables = [
        [[cell.text for cell in row.cells] for row in table.rows] for table in before.tables
    ]

    normalize_agent_docx(target)
    after = Document(target)
    assert [p.text for p in after.paragraphs] == before_text
    assert [
        [[cell.text for cell in row.cells] for row in table.rows] for table in after.tables
    ] == before_tables
    mixed = after.paragraphs[1].runs[1]
    assert mixed.bold is True
    assert mixed.italic is True
    assert mixed.underline is True
    assert after.sections[0].header.paragraphs[0].text == "页眉文本"
    assert after.sections[0].footer.paragraphs[0].text == "第 1 页"

    edited = Document(target)
    edited.paragraphs[0].runs[0].bold = False
    edited.save(target)
    normalize_agent_docx(target)
    assert Document(target).paragraphs[0].runs[0].bold is False

    first_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    normalize_agent_docx(target)
    second_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    assert second_hash == first_hash


def test_fingerprint_detects_numbering_and_merge_semantics(tmp_path: Path) -> None:
    import prismclaw.engine.document.agent_docx_style as module

    target = tmp_path / "semantics.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        members = {name: source.read(name) for name in source.namelist()}
    root = etree.fromstring(members["word/document.xml"])
    ppr = root.find(f".//{{{W}}}body/{{{W}}}p/{{{W}}}pPr")
    num_pr = etree.SubElement(ppr, f"{{{W}}}numPr")
    etree.SubElement(num_pr, f"{{{W}}}numId").set(f"{{{W}}}val", "7")
    members["word/document.xml"] = etree.tostring(root)
    changed = tmp_path / "semantics-changed.docx"
    with zipfile.ZipFile(changed, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)

    with zipfile.ZipFile(target) as before, zipfile.ZipFile(changed) as after:
        before_fp = module._package_content_fingerprint(before)
        after_fp = module._package_content_fingerprint(after)
        assert before_fp != after_fp


def test_revisions_and_inbox_copies_are_not_restyled(tmp_path: Path) -> None:
    target = tmp_path / "revised.docx"
    _revision_doc(target)
    original = target.read_bytes()
    result = normalize_agent_docx(target)
    assert result.changed is False
    assert result.reason == "revisions"
    assert target.read_bytes() == original

    session_root = tmp_path / "sessions" / "s1"
    outbox = session_root / "outbox"
    inbox = session_root / "inbox"
    outbox.mkdir(parents=True)
    inbox.mkdir(parents=True)
    copied = outbox / "copy.docx"
    copied.write_bytes(original)
    (inbox / "source.docx").write_bytes(original)
    eligible, reason = should_style_new_outbox_docx(
        copied,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/copy.docx",
        inbox_root=inbox,
    )
    assert not eligible
    assert reason == "inbox_copy"


def test_selector_excludes_existing_prismdoc_and_escape(tmp_path: Path) -> None:
    session_root = tmp_path / "sessions" / "s1"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "a.docx"
    target.write_bytes(b"docx")
    existing, reason = should_style_new_outbox_docx(
        target,
        session_root=session_root,
        baseline={"outbox/a.docx": (1, 2)},
        outbox_key="outbox/a.docx",
    )
    assert (existing, reason) == (False, "existing_path")
    prism, reason = should_style_new_outbox_docx(
        target,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/a.docx",
        excluded_keys={"outbox/a.docx"},
    )
    assert (prism, reason) == (False, "verified_business_delivery")
    escape = tmp_path / "outside.docx"
    escape.write_bytes(b"x")
    allowed, reason = should_style_new_outbox_docx(
        escape,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/../../outside.docx",
    )
    assert (allowed, reason) == (False, "outside_outbox")


def test_merged_cells_and_hyperlink_runs_survive(tmp_path: Path) -> None:
    target = tmp_path / "merged.docx"
    doc = Document()
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(0, 0).text = "合并标题"
    table.cell(1, 0).text = "左侧"
    table.cell(1, 1).text = "右侧"
    paragraph = doc.add_paragraph("参考：")
    hyperlink = OxmlElement("w:hyperlink")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "外部链接"
    run.append(text)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)
    doc.save(target)

    normalize_agent_docx(target)
    after = Document(target)
    assert after.tables[0].cell(0, 0).text == "合并标题"
    assert after.tables[0].cell(1, 0).text == "左侧"
    assert after.tables[0].cell(1, 1).text == "右侧"
    assert "外部链接" in after.paragraphs[-1].text
    root = _xml(target)
    assert root.find(f".//{{{W}}}hyperlink") is not None
    grid_spans = root.findall(f".//{{{W}}}tcPr/{{{W}}}gridSpan")
    assert [_attr(node, "val") for node in grid_spans] == ["2"]


def test_table_header_enabled_without_changing_run_bold_semantics(
    tmp_path: Path,
) -> None:
    target = tmp_path / "header-bold.docx"
    doc = Document()
    table = doc.add_table(rows=1, cols=1)
    run = table.cell(0, 0).paragraphs[0].add_run("表头")
    run.bold = False
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(f"{{{W}}}val", "0")
    tr_pr.append(header)
    doc.save(target)

    normalize_agent_docx(target)
    root = _xml(target)
    header_node = root.find(f".//{{{W}}}tr/{{{W}}}trPr/{{{W}}}tblHeader")
    assert header_node is not None
    assert _attr(header_node, "val") is None
    run_rpr = root.find(f".//{{{W}}}tc//{{{W}}}r/{{{W}}}rPr")
    assert _attr(run_rpr.find(f"{{{W}}}b"), "val") in {"0", "false"}

    inherited = tmp_path / "header-character-style.docx"
    doc = Document()
    no_bold = doc.styles.add_style("NoBoldInherited", WD_STYLE_TYPE.CHARACTER)
    no_bold.font.bold = False
    table = doc.add_table(rows=1, cols=1)
    styled_run = table.cell(0, 0).paragraphs[0].add_run("继承字符样式")
    styled_run.style = no_bold
    doc.save(inherited)
    normalize_agent_docx(inherited)
    inherited_root = _xml(inherited)
    inherited_rpr = inherited_root.find(f".//{{{W}}}tc//{{{W}}}r/{{{W}}}rPr")
    assert inherited_rpr.find(f"{{{W}}}b") is None
    assert inherited_rpr.find(f"{{{W}}}bCs") is None


def test_outbox_root_symlink_cannot_authorize_external_docx(tmp_path: Path) -> None:
    session_root = tmp_path / "session"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    external = tmp_path / "external"
    external.mkdir()
    target = external / "escape.docx"
    _make_report(target)
    outbox.rmdir()
    outbox.symlink_to(external, target_is_directory=True)
    eligible, reason = should_style_new_outbox_docx(
        outbox / "escape.docx",
        session_root=session_root,
        baseline={},
        outbox_key="outbox/escape.docx",
    )
    assert (eligible, reason) == (False, "symlink")


def test_session_ancestor_symlink_is_outside_trusted_root(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    external_session = tmp_path / "external-session"
    external_outbox = external_session / "outbox"
    external_outbox.mkdir(parents=True)
    target = external_outbox / "escape.docx"
    _make_report(target)
    (sessions / "s1").symlink_to(external_session, target_is_directory=True)
    eligible, reason = should_style_new_outbox_docx(
        sessions / "s1" / "outbox" / "escape.docx",
        session_root=sessions / "s1",
        baseline={},
        outbox_key="outbox/escape.docx",
        trusted_root=tmp_path,
        expected_root=((tmp_path.stat().st_dev, tmp_path.stat().st_ino)),
        expected_session=(1, 2),
        expected_outbox=(3, 4),
    )
    assert (eligible, reason) == (False, "symlink")


def test_existing_path_is_silently_excluded_before_root_authorization(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    outbox = workspace / "sessions" / "s1" / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "old.docx"
    _make_report(target)
    eligible, reason = should_style_new_outbox_docx(
        target,
        session_root=workspace / "sessions" / "s1",
        baseline={"outbox/old.docx": (1, 2)},
        outbox_key="outbox/old.docx",
        trusted_root=workspace,
        expected_root=None,
    )
    assert (eligible, reason) == (False, "existing_path")


def test_missing_trusted_root_identity_fails_closed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outbox = workspace / "sessions" / "s1" / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "no-root-identity.docx"
    _make_report(target)
    eligible, reason = should_style_new_outbox_docx(
        target,
        session_root=workspace / "sessions" / "s1",
        baseline={},
        outbox_key="outbox/no-root-identity.docx",
        trusted_root=workspace,
        expected_root=None,
    )
    assert (eligible, reason) == (False, "trusted_root_unavailable")
    with pytest.raises(ValueError, match="trusted_root_unavailable"):
        normalize_agent_docx(target, trusted_root=workspace, expected_root=None)


def test_trusted_workspace_root_swap_is_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    session_root = workspace / "sessions" / "s1"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "root-swap.docx"
    _make_report(target)
    root_stat = workspace.stat()
    expected_root = (root_stat.st_dev, root_stat.st_ino)
    session_stat = session_root.stat()
    outbox_stat = outbox.stat()
    expected_session = (session_stat.st_dev, session_stat.st_ino)
    expected_outbox = (outbox_stat.st_dev, outbox_stat.st_ino)
    identities: list[tuple[int, int]] = []
    ancestors: list[tuple[str, int, int]] = []
    eligible, _ = should_style_new_outbox_docx(
        target,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/root-swap.docx",
        trusted_root=workspace,
        expected_root=expected_root,
        expected_session=expected_session,
        expected_outbox=expected_outbox,
        parent_identity=identities,
        ancestor_identities=ancestors,
    )
    assert eligible
    external = tmp_path / "external-workspace"
    (external / "sessions" / "s1" / "outbox").mkdir(parents=True)
    external_docx = external / "sessions" / "s1" / "outbox" / "root-swap.docx"
    external_docx.write_bytes(target.read_bytes())
    before = external_docx.read_bytes()
    workspace.rename(tmp_path / "moved-workspace")
    workspace.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="trusted_root_changed"):
        normalize_agent_docx(
            target,
            expected_parent=identities[0],
            trusted_root=workspace,
            expected_ancestors=ancestors,
            expected_root=expected_root,
            expected_session=expected_session,
            expected_outbox=expected_outbox,
            session_name=session_root.name,
        )
    assert external_docx.read_bytes() == before


def test_outbox_directory_swap_is_rejected_even_with_real_directory(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    session_root = workspace / "sessions" / "s1"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "good.docx"
    _make_report(target)
    root_stat = workspace.stat()
    session_stat = session_root.stat()
    outbox_stat = outbox.stat()
    expected = {
        "expected_root": (root_stat.st_dev, root_stat.st_ino),
        "expected_session": (session_stat.st_dev, session_stat.st_ino),
        "expected_outbox": (outbox_stat.st_dev, outbox_stat.st_ino),
    }
    identities: list[tuple[int, int]] = []
    ancestors: list[tuple[str, int, int]] = []
    eligible, _ = should_style_new_outbox_docx(
        target,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/good.docx",
        trusted_root=workspace,
        parent_identity=identities,
        ancestor_identities=ancestors,
        **expected,
    )
    assert eligible
    original_bytes = target.read_bytes()
    outbox.rename(session_root / "original-outbox")
    outbox.mkdir()
    replacement = outbox / "good.docx"
    replacement.write_bytes(original_bytes)
    before = replacement.read_bytes()
    with pytest.raises(ValueError, match="trusted_outbox_changed"):
        normalize_agent_docx(
            replacement,
            expected_parent=identities[0],
            trusted_root=workspace,
            expected_ancestors=ancestors,
            session_name=session_root.name,
            **expected,
        )
    assert replacement.read_bytes() == before


def test_parent_swap_after_authorization_cannot_write_external_docx(
    tmp_path: Path,
) -> None:
    session_root = tmp_path / "session"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    target = outbox / "race.docx"
    _make_report(target)
    identities: list[tuple[int, int]] = []
    eligible, _ = should_style_new_outbox_docx(
        target,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/race.docx",
        parent_identity=identities,
    )
    assert eligible
    external = tmp_path / "external"
    external.mkdir()
    external_docx = external / "race.docx"
    external_docx.write_bytes(target.read_bytes())
    before = external_docx.read_bytes()
    moved = tmp_path / "old-outbox"
    outbox.rename(moved)
    outbox.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="parent_changed"):
        normalize_agent_docx(target, expected_parent=identities[0])
    assert external_docx.read_bytes() == before


def test_duplicate_zip_members_are_rejected_without_replace(tmp_path: Path) -> None:
    target = tmp_path / "duplicate.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        items = [(item, source.read(item.filename)) for item in source.infolist()]
    duplicate = tmp_path / "duplicate-built.docx"
    with zipfile.ZipFile(duplicate, "w") as output:
        for item, data in items:
            output.writestr(item, data)
            if item.filename == "word/document.xml":
                output.writestr(item, data)
    before = duplicate.read_bytes()
    with pytest.raises(ValueError, match="duplicate_members"):
        normalize_agent_docx(duplicate)
    assert duplicate.read_bytes() == before


def test_inherited_indent_and_heading_chars_are_explicit(tmp_path: Path) -> None:
    target = tmp_path / "indents.docx"
    doc = Document()
    heading = doc.add_heading("标题", level=1)
    heading.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph("右对齐").alignment = WD_ALIGN_PARAGRAPH.RIGHT
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "表格"
    doc.save(target)
    normalize_agent_docx(target)
    root = _xml(target)
    for paragraph in root.findall(f".//{{{W}}}p"):
        text = "".join(paragraph.itertext())
        if text not in {"标题", "右对齐", "表格"}:
            continue
        ind = paragraph.find(f"{{{W}}}pPr/{{{W}}}ind")
        assert ind is not None, text
        assert _attr(ind, "firstLine") == "0", text
        assert _attr(ind, "firstLineChars") == "0", text


def test_all_text_colors_become_black_without_theme_color(tmp_path: Path) -> None:
    target = tmp_path / "black-text.docx"
    doc = Document()
    heading = doc.add_heading("蓝色标题", level=2)
    heading.runs[0].font.color.rgb = RGBColor(0x2F, 0x54, 0x96)
    body = doc.add_paragraph("红色正文与强调")
    body.runs[0].font.color.rgb = RGBColor(0xC0, 0x00, 0x00)
    body.runs[0].bold = True
    body.runs[0].underline = True
    doc.save(target)

    with zipfile.ZipFile(target) as package:
        members = {name: package.read(name) for name in package.namelist()}
    root = etree.fromstring(members["word/document.xml"])
    run_props = root.findall(f".//{{{W}}}r/{{{W}}}rPr")
    theme_color = run_props[0].find(f"{{{W}}}color")
    if theme_color is None:
        theme_color = etree.SubElement(run_props[0], f"{{{W}}}color")
    theme_color.set(f"{{{W}}}val", "2F5496")
    theme_color.set(f"{{{W}}}themeColor", "accent1")
    members["word/document.xml"] = etree.tostring(root)
    with zipfile.ZipFile(target, "w") as package:
        for name, data in members.items():
            package.writestr(name, data)

    normalize_agent_docx(target)
    document = _xml(target)
    colors = document.findall(f".//{{{W}}}r/{{{W}}}rPr/{{{W}}}color")
    assert colors
    for color in colors:
        assert _attr(color, "val") == "000000"
        assert color.get(f"{{{W}}}themeColor") is None
        assert color.get(f"{{{W}}}themeShade") is None
        assert color.get(f"{{{W}}}themeTint") is None
    styles = _xml(target, "word/styles.xml")
    style_colors = styles.findall(f".//{{{W}}}rPr/{{{W}}}color")
    assert style_colors
    assert all(_attr(color, "val") == "000000" for color in style_colors)
    assert all(color.get(f"{{{W}}}themeColor") is None for color in style_colors)
    assert document.find(f".//{{{W}}}r/{{{W}}}rPr/{{{W}}}b") is not None
    assert document.find(f".//{{{W}}}r/{{{W}}}rPr/{{{W}}}u") is not None


def test_explicit_normal_style_alignment_is_preserved(tmp_path: Path) -> None:
    target = tmp_path / "normal-right.docx"
    doc = Document()
    doc.styles["Normal"].paragraph_format.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph("继承右对齐")
    doc.save(target)
    normalize_agent_docx(target)
    styles = _xml(target, "word/styles.xml")
    normal = styles.find(f".//{{{W}}}style[@{{{W}}}styleId='Normal']")
    assert normal is not None
    jc = normal.find(f"{{{W}}}pPr/{{{W}}}jc")
    assert jc is not None
    assert _attr(jc, "val") == "right"


def test_landscape_page_and_h2_have_no_first_line_indent(tmp_path: Path) -> None:
    target = tmp_path / "landscape-h2.docx"
    doc = Document()
    section = doc.sections[0]
    section.orientation = 1
    section.page_width, section.page_height = section.page_height, section.page_width
    doc.add_heading("二级标题", level=2)
    doc.save(target)
    normalize_agent_docx(target)
    root = _xml(target)
    pg_sz = root.find(f".//{{{W}}}sectPr/{{{W}}}pgSz")
    assert _attr(pg_sz, "orient") == "landscape"
    assert _attr(pg_sz, "w") == "16838"
    assert _attr(pg_sz, "h") == "11906"
    with zipfile.ZipFile(target) as package:
        styles = etree.fromstring(package.read("word/styles.xml"))
    h2 = next(
        style
        for style in styles.findall(f"{{{W}}}style")
        if style.get(f"{{{W}}}styleId") == "Heading2"
    )
    ind = h2.find(f"{{{W}}}pPr/{{{W}}}ind")
    assert _attr(ind, "firstLine") == "0"
    assert _attr(ind, "firstLineChars") == "0"


def test_all_headings_drop_left_and_hanging_indent_but_body_keeps_first_line(
    tmp_path: Path,
) -> None:
    target = tmp_path / "heading-indents.docx"
    doc = Document()
    for level in range(1, 4):
        heading = doc.add_heading(f"标题 {level}", level=level)
        ppr = heading._p.get_or_add_pPr()
        ind = ppr.get_or_add_ind()
        ind.set(f"{{{W}}}left", "840")
        ind.set(f"{{{W}}}leftChars", "300")
        ind.set(f"{{{W}}}hanging", "280")
        ind.set(f"{{{W}}}hangingChars", "100")
    doc.add_paragraph("正文应保留两字符首行缩进")
    doc.save(target)

    normalize_agent_docx(target)
    root = _xml(target)
    for level in range(1, 4):
        paragraph = next(
            p
            for p in root.findall(f".//{{{W}}}body/{{{W}}}p")
            if f"标题 {level}" in "".join(p.itertext())
        )
        ind = paragraph.find(f"{{{W}}}pPr/{{{W}}}ind")
        assert _attr(ind, "firstLine") == "0"
        assert _attr(ind, "firstLineChars") == "0"
        for attr in ("left", "leftChars", "hanging", "hangingChars"):
            assert ind.get(f"{{{W}}}{attr}") is None, (level, attr)
    body_ind = next(
        p for p in root.findall(f".//{{{W}}}body/{{{W}}}p") if "正文应保留" in "".join(p.itertext())
    ).find(f"{{{W}}}pPr/{{{W}}}ind")
    assert _attr(body_ind, "firstLine") == "560"
    assert _attr(body_ind, "firstLineChars") == "200"


def test_based_on_heading_custom_style_inherits_title_role(tmp_path: Path) -> None:
    target = tmp_path / "based-on-heading.docx"
    doc = Document()
    style = doc.styles.add_style("CustomBasedOnHeading", WD_STYLE_TYPE.PARAGRAPH)
    style.base_style = doc.styles["Heading 1"]
    doc.add_paragraph("继承标题", style=style)
    doc.save(target)
    normalize_agent_docx(target)
    paragraph = _xml(target).find(f".//{{{W}}}body/{{{W}}}p")
    rpr = paragraph.find(f"{{{W}}}r/{{{W}}}rPr")
    assert _attr(rpr.find(f"{{{W}}}sz"), "val") == "32"
    assert _attr(rpr.find(f"{{{W}}}rFonts"), "eastAsia") == "方正小标宋简体"


def test_format_revision_is_skipped_before_xml_rewrite(tmp_path: Path) -> None:
    target = tmp_path / "format-revision.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        members = {name: source.read(name) for name in source.namelist()}
    root = etree.fromstring(members["word/document.xml"])
    rpr = root.find(f".//{{{W}}}body/{{{W}}}p/{{{W}}}r/{{{W}}}rPr")
    change = etree.SubElement(rpr, f"{{{W}}}rPrChange")
    change.set(f"{{{W}}}id", "1")
    change.set(f"{{{W}}}author", "reviewer")
    change.set(f"{{{W}}}date", "2026-12-13T00:00:00Z")
    old_rpr = etree.SubElement(change, f"{{{W}}}rPr")
    old_fonts = etree.SubElement(old_rpr, f"{{{W}}}rFonts")
    old_fonts.set(f"{{{W}}}ascii", "Arial")
    members["word/document.xml"] = etree.tostring(root)
    with zipfile.ZipFile(target, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)
    before = target.read_bytes()

    result = normalize_agent_docx(target)
    assert (result.changed, result.reason) == (False, "revisions")
    assert target.read_bytes() == before


def test_limits_run_before_full_zip_crc_decompression(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import prismclaw.engine.document.agent_docx_style as module

    target = tmp_path / "zip-bomb.docx"
    _make_report(target)
    original = target.read_bytes()
    monkeypatch.setattr(module, "_MAX_UNCOMPRESSED_BYTES", 1)
    testzip_calls = 0
    original_testzip = zipfile.ZipFile.testzip

    def guarded_testzip(package: zipfile.ZipFile) -> str | None:
        nonlocal testzip_calls
        testzip_calls += 1
        return original_testzip(package)

    monkeypatch.setattr(zipfile.ZipFile, "testzip", guarded_testzip)
    with pytest.raises(ValueError, match="uncompressed_too_large"):
        normalize_agent_docx(target)
    assert testzip_calls == 0
    assert target.read_bytes() == original


@pytest.mark.parametrize("change_tag", ["tblPrExChange", "tblGridChange"])
def test_table_change_revisions_are_skipped(tmp_path: Path, change_tag: str) -> None:
    target = tmp_path / f"{change_tag}.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        members = {name: source.read(name) for name in source.namelist()}
    root = etree.fromstring(members["word/document.xml"])
    parent = root.find(f".//{{{W}}}tblPr")
    if change_tag == "tblGridChange":
        parent = root.find(f".//{{{W}}}tblGrid")
    change = etree.SubElement(parent, f"{{{W}}}{change_tag}")
    change.set(f"{{{W}}}id", "1")
    members["word/document.xml"] = etree.tostring(root)
    with zipfile.ZipFile(target, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)
    before = target.read_bytes()
    result = normalize_agent_docx(target)
    assert (result.changed, result.reason) == (False, "revisions")
    assert target.read_bytes() == before


def test_write_protection_is_skipped(tmp_path: Path) -> None:
    target = tmp_path / "write-protected.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        members = {name: source.read(name) for name in source.namelist()}
    settings = etree.fromstring(members["word/settings.xml"])
    protection = etree.SubElement(settings, f"{{{W}}}writeProtection")
    protection.set(f"{{{W}}}recommended", "1")
    members["word/settings.xml"] = etree.tostring(settings)
    with zipfile.ZipFile(target, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)
    before = target.read_bytes()
    result = normalize_agent_docx(target)
    assert result.reason == "protected"
    assert target.read_bytes() == before


def test_explicit_zero_first_line_indent_is_preserved(tmp_path: Path) -> None:
    target = tmp_path / "zero-indent.docx"
    doc = Document()
    paragraph = doc.add_paragraph("此致")
    paragraph.paragraph_format.first_line_indent = 0
    doc.save(target)
    normalize_agent_docx(target)
    ind = _xml(target).find(f".//{{{W}}}body/{{{W}}}p/{{{W}}}pPr/{{{W}}}ind")
    assert _attr(ind, "firstLine") == "0"
    assert _attr(ind, "firstLineChars") != "200"


def test_comments_signature_and_protection_are_skipped(tmp_path: Path) -> None:
    for kind in ("comments", "protected", "signature"):
        target = tmp_path / f"{kind}.docx"
        _make_report(target)
        with zipfile.ZipFile(target) as source:
            members = {name: source.read(name) for name in source.namelist()}
        if kind == "comments":
            members["word/comments.xml"] = (
                b'<?xml version="1.0"?><w:comments xmlns:w="' + W.encode() + b'"/>'
            )
        elif kind == "protected":
            settings = etree.fromstring(members["word/settings.xml"])
            protection = etree.SubElement(settings, f"{{{W}}}documentProtection")
            protection.set(f"{{{W}}}edit", "readOnly")
            members["word/settings.xml"] = etree.tostring(settings)
        else:
            members["_xmlsignatures/sig1.xml"] = b"<signature/>"
        with zipfile.ZipFile(target, "w") as output:
            for name, data in members.items():
                output.writestr(name, data)
        before = target.read_bytes()
        result = normalize_agent_docx(target)
        assert result.reason == kind
        assert target.read_bytes() == before


def test_content_mismatch_keeps_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "mismatch.docx"
    _make_report(target)
    before = target.read_bytes()

    import prismclaw.engine.document.agent_docx_style as module

    calls = 0
    original = module._package_content_fingerprint

    def first_then_different(package: zipfile.ZipFile) -> tuple[bytes, ...]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return original(package)
        return original(package) + (b"injected",)

    monkeypatch.setattr(module, "_package_content_fingerprint", first_then_different)
    with pytest.raises(ValueError, match="content_mismatch"):
        normalize_agent_docx(target)
    assert target.read_bytes() == before
    assert list(tmp_path.glob(".*.docx")) == []


def test_size_limit_and_replace_failure_preserve_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import prismclaw.engine.document.agent_docx_style as module

    target = tmp_path / "large.docx"
    _make_report(target)
    original = target.read_bytes()
    monkeypatch.setattr(module, "_MAX_FILE_BYTES", 1)
    with pytest.raises(ValueError, match="docx_too_large"):
        normalize_agent_docx(target)
    assert target.read_bytes() == original

    monkeypatch.setattr(module, "_MAX_FILE_BYTES", 20 * 1024 * 1024)

    def fail_replace(_source: str | Path, _target: str | Path) -> NoReturn:
        raise OSError("injected replace failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="injected"):
        normalize_agent_docx(target)
    assert target.read_bytes() == original
    assert list(tmp_path.glob(".*.docx")) == []


def test_xml_size_and_node_limits_preserve_original(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import prismclaw.engine.document.agent_docx_style as module

    target = tmp_path / "limits.docx"
    _make_report(target)
    original = target.read_bytes()
    monkeypatch.setattr(module, "_MAX_DOCUMENT_XML_BYTES", 1)
    with pytest.raises(ValueError, match="docx_xml_too_large"):
        normalize_agent_docx(target)
    assert target.read_bytes() == original

    monkeypatch.setattr(module, "_MAX_DOCUMENT_XML_BYTES", 32 * 1024 * 1024)
    monkeypatch.setattr(module, "_MAX_XML_NODES", 1)
    with pytest.raises(ValueError, match="docx_structure_limit"):
        normalize_agent_docx(target)
    assert target.read_bytes() == original


def test_chinese_style_name_and_outline_heading_are_normalized(tmp_path: Path) -> None:
    target = tmp_path / "cn-heading.docx"
    _make_report(target)
    with zipfile.ZipFile(target) as source:
        members = {name: source.read(name) for name in source.namelist()}
    styles = etree.fromstring(members["word/styles.xml"])
    for style in styles.findall(f"{{{W}}}style"):
        name = style.find(f"{{{W}}}name")
        if _attr(name, "val") == "heading 1":
            style.set(f"{{{W}}}styleId", "a1")
            name.set(f"{{{W}}}val", "标题 1")
    members["word/styles.xml"] = etree.tostring(styles)
    document = etree.fromstring(members["word/document.xml"])
    first_ppr = document.find(f".//{{{W}}}body/{{{W}}}p/{{{W}}}pPr")
    pstyle = first_ppr.find(f"{{{W}}}pStyle")
    pstyle.set(f"{{{W}}}val", "a1")
    members["word/document.xml"] = etree.tostring(document)
    with zipfile.ZipFile(target, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)

    normalize_agent_docx(target)
    root = _xml(target)
    run_rpr = root.find(f".//{{{W}}}body/{{{W}}}p/{{{W}}}r/{{{W}}}rPr")
    assert _attr(run_rpr.find(f"{{{W}}}sz"), "val") == "32"
    assert _attr(run_rpr.find(f"{{{W}}}rFonts"), "eastAsia") == "方正小标宋简体"


def test_symlink_and_uppercase_inbox_copy_are_excluded(tmp_path: Path) -> None:
    session_root = tmp_path / "sessions" / "s1"
    outbox = session_root / "outbox"
    inbox = session_root / "inbox"
    outbox.mkdir(parents=True)
    inbox.mkdir(parents=True)
    old = outbox / "old.docx"
    _make_report(old)
    link = outbox / "new-link.docx"
    link.symlink_to(old)
    eligible, reason = should_style_new_outbox_docx(
        link,
        session_root=session_root,
        baseline={"outbox/old.docx": (1, 1)},
        outbox_key="outbox/new-link.docx",
    )
    assert (eligible, reason) == (False, "symlink")

    copied = outbox / "copy.docx"
    copied.write_bytes(old.read_bytes())
    (inbox / "SOURCE.DOCX").write_bytes(old.read_bytes())
    eligible, reason = should_style_new_outbox_docx(
        copied,
        session_root=session_root,
        baseline={},
        outbox_key="outbox/copy.docx",
        inbox_root=inbox,
    )
    assert (eligible, reason) == (False, "inbox_copy")


def test_cell_revision_and_header_table_are_protected(tmp_path: Path) -> None:
    revised = tmp_path / "cell.docx"
    _make_report(revised)
    with zipfile.ZipFile(revised) as source:
        members = {name: source.read(name) for name in source.namelist()}
    document = etree.fromstring(members["word/document.xml"])
    tc_pr = document.find(f".//{{{W}}}tcPr")
    cell_ins = etree.SubElement(tc_pr, f"{{{W}}}cellIns")
    cell_ins.set(f"{{{W}}}id", "1")
    members["word/document.xml"] = etree.tostring(document)
    with zipfile.ZipFile(revised, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)
    before = revised.read_bytes()
    assert normalize_agent_docx(revised).reason == "revisions"
    assert revised.read_bytes() == before

    header = tmp_path / "header-table.docx"
    doc = Document()
    doc.add_paragraph("正文")
    table = doc.sections[0].header.add_table(rows=1, cols=1, width=1000)
    table.cell(0, 0).text = "页眉表格秘密"
    doc.save(header)
    import prismclaw.engine.document.agent_docx_style as module

    with zipfile.ZipFile(header) as package:
        before_fingerprint = module._package_content_fingerprint(package)
    with zipfile.ZipFile(header) as source:
        members = {name: source.read(name) for name in source.namelist()}
    header_name = next(
        name for name in members if name.startswith("word/header") and name.endswith(".xml")
    )
    root = etree.fromstring(members[header_name])
    text_node = root.find(f".//{{{W}}}t")
    text_node.text = "页眉表格被篡改"
    members[header_name] = etree.tostring(root)
    tampered = tmp_path / "header-tampered.docx"
    with zipfile.ZipFile(tampered, "w") as output:
        for name, data in members.items():
            output.writestr(name, data)
    with zipfile.ZipFile(tampered) as package:
        assert module._package_content_fingerprint(package) != before_fingerprint

    normalize_agent_docx(header)
    with zipfile.ZipFile(header) as package:
        header_xml = b"".join(
            package.read(name)
            for name in package.namelist()
            if name.startswith("word/header") and name.endswith(".xml")
        )
    assert "页眉表格秘密".encode() in header_xml


def test_corrupt_docx_is_left_byte_identical(tmp_path: Path) -> None:
    target = tmp_path / "broken.docx"
    target.write_bytes(b"not a zip")
    original = target.read_bytes()
    with pytest.raises(zipfile.BadZipFile):
        normalize_agent_docx(target)
    assert target.read_bytes() == original
    assert list(tmp_path.glob(".*.docx")) == []
