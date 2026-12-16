"""OOXML 回读校验：正常样本通过，独立注入的内容缺失必须失败。"""

from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from prismclaw.engine.document.export.model import parse_document
from prismclaw.engine.document.export.ooxml import ExportError, to_docx
from prismclaw.engine.document.export.verify import VerificationError, verify_docx

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ET.register_namespace("w", W)


def p(text: str) -> dict:
    return {"type": "paragraph", "content": [{"type": "text", "text": text}]}


def source() -> dict:
    return {
        "type": "doc",
        "content": [
            p("第一段"),
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableCell", "content": [p("单元格一"), p("单元格二")]},
                        ],
                    }
                ],
            },
        ],
    }


def _write_docx_with_document_xml(original: bytes, target: Path, mutate: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(original)) as src:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                data = mutate if info.filename == "word/document.xml" else src.read(info.filename)
                dst.writestr(info, data)


def _transform_document(data: bytes, transform) -> bytes:
    root = ET.fromstring(data)
    body = root.find(f"{{{W}}}body")
    assert body is not None
    transform(body)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@pytest.fixture(scope="module")
def valid_docx() -> bytes:
    if not shutil.which("officecli"):
        pytest.fail("officecli is required for OOXML verification tests")
    payload, _ = to_docx(source())
    return payload


def test_valid_document_passes_ooxml_verification(valid_docx: bytes, tmp_path: Path):
    path = tmp_path / "valid.docx"
    path.write_bytes(valid_docx)
    verify_docx(path, parse_document(source()))


@pytest.mark.parametrize(
    "mutation,expected",
    [
        ("missing_paragraph", "body child[1]"),
        ("missing_run", "block 1"),
        ("missing_cell_paragraph", "tc[1]/p[2]"),
    ],
)
def test_injected_content_loss_is_rejected(
    valid_docx: bytes,
    tmp_path: Path,
    mutation: str,
    expected: str,
):
    def transform(body: ET.Element) -> None:
        paragraphs = body.findall(f"{{{W}}}p")
        table = body.find(f"{{{W}}}tbl")
        if mutation == "missing_paragraph":
            body.remove(paragraphs[0])
        elif mutation == "missing_run":
            first_run = paragraphs[0].find(f"{{{W}}}r")
            assert first_run is not None
            paragraphs[0].remove(first_run)
        else:
            assert table is not None
            cell_paragraphs = table.findall(f".//{{{W}}}tc/{{{W}}}p")
            assert len(cell_paragraphs) == 2
            # ElementTree 没有 parent 指针；通过父 cell 删除。
            tc = table.find(f".//{{{W}}}tc")
            assert tc is not None
            tc.remove(cell_paragraphs[1])

    with zipfile.ZipFile(io.BytesIO(valid_docx)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, transform)
    path = tmp_path / f"{mutation}.docx"
    _write_docx_with_document_xml(valid_docx, path, mutated)

    with pytest.raises(VerificationError) as exc:
        verify_docx(path, parse_document(source()))
    assert expected in str(exc.value)


def test_paragraph_table_order_is_verified(valid_docx: bytes, tmp_path: Path):
    ordered_source = {
        "type": "doc",
        "content": [
            p("段前"),
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableCell", "content": [p("单元格")]},
                        ],
                    }
                ],
            },
            p("段后"),
        ],
    }
    payload, _ = to_docx(ordered_source)

    def move_paragraph(body: ET.Element) -> None:
        top_paragraphs = body.findall(f"{{{W}}}p")
        assert len(top_paragraphs) == 2
        after = top_paragraphs[0]
        body.remove(after)
        body.append(after)

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, move_paragraph)
    path = tmp_path / "reordered.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="block order"):
        verify_docx(path, parse_document(ordered_source))


def test_list_level_is_verified(valid_docx: bytes, tmp_path: Path):
    list_source = {
        "type": "orderedList",
        "content": [
            {
                "type": "listItem",
                "content": [
                    p("父项"),
                    {
                        "type": "bulletList",
                        "content": [
                            {"type": "listItem", "content": [p("子项")]},
                        ],
                    },
                ],
            }
        ],
    }
    content = {"type": "doc", "content": [list_source]}
    payload, _ = to_docx(content)

    def change_level(body: ET.Element) -> None:
        levels = body.findall(f".//{{{W}}}numPr/{{{W}}}ilvl")
        assert len(levels) == 2
        levels[1].set(f"{{{W}}}val", "0")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, change_level)
    path = tmp_path / "wrong-level.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="list level expected 1"):
        verify_docx(path, parse_document(content))


def test_horizontal_rule_with_injected_text_is_rejected(tmp_path: Path):
    content = {"type": "doc", "content": [{"type": "horizontalRule"}]}
    payload, _ = to_docx(content)

    def inject_text(body: ET.Element) -> None:
        paragraph = body.find(f"{{{W}}}p")
        assert paragraph is not None
        run = ET.SubElement(paragraph, f"{{{W}}}r")
        text = ET.SubElement(run, f"{{{W}}}t")
        text.text = "多余内容"

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, inject_text)
    path = tmp_path / "hr-text.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="horizontal rule contains inline content"):
        verify_docx(path, parse_document(content))


def test_list_items_must_share_one_numbering_instance(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "orderedList",
                "content": [
                    {"type": "listItem", "content": [p("一")]},
                    {"type": "listItem", "content": [p("二")]},
                ],
            }
        ],
    }
    payload, _ = to_docx(content)

    def change_second_num_id(body: ET.Element) -> None:
        num_ids = body.findall(f".//{{{W}}}numPr/{{{W}}}numId")
        assert len(num_ids) == 2
        num_ids[1].set(f"{{{W}}}val", "1001")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, change_second_num_id)
    path = tmp_path / "split-num.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="!= list instance 1000"):
        verify_docx(path, parse_document(content))


@pytest.mark.parametrize(
    "mark,tag",
    [
        ("bold", "b"),
        ("underline", "u"),
        ("strike", "strike"),
    ],
)
def test_injected_format_loss_is_rejected(tmp_path: Path, mark: str, tag: str):
    content = {
        "type": "doc",
        "content": [
            p("格式"),
        ],
    }
    content["content"][0]["content"][0]["marks"] = [{"type": mark}]
    payload, _ = to_docx(content)

    def remove_format(body: ET.Element) -> None:
        prop = body.find(f".//{{{W}}}rPr")
        assert prop is not None
        node = prop.find(f"{{{W}}}{tag}")
        assert node is not None
        prop.remove(node)

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, remove_format)
    path = tmp_path / f"missing-{mark}.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="formats mismatch"):
        verify_docx(path, parse_document(content))


def merged_table_source() -> dict:
    return {
        "type": "doc",
        "content": [
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {
                                "type": "tableHeader",
                                "attrs": {"colspan": 2, "colwidth": [300, 180]},
                                "content": [p("合并表头")],
                            },
                            {"type": "tableHeader", "content": [p("第三列")]},
                        ],
                    },
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableCell", "attrs": {"rowspan": 2}, "content": [p("纵向")]},
                            {"type": "tableCell", "content": [p("甲")]},
                            {"type": "tableCell", "content": [p("乙")]},
                        ],
                    },
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableCell", "content": [p("丙")]},
                            {"type": "tableCell", "content": [p("丁")]},
                        ],
                    },
                ],
            }
        ],
    }


@pytest.fixture(scope="module")
def merged_docx() -> bytes:
    if not shutil.which("officecli"):
        pytest.fail("officecli is required for OOXML table geometry verification")
    payload, _ = to_docx(merged_table_source())
    return payload


def _document_xml(payload: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        return zf.read("word/document.xml")


@pytest.mark.parametrize("value", [None, "", "0", "-1", "1.5", "abc"])
def test_present_gridspan_requires_explicit_positive_integer(value: str | None, tmp_path: Path):
    payload, _ = to_docx(source())

    def inject_gridspan(body: ET.Element) -> None:
        cell = body.find(f".//{{{W}}}tc")
        assert cell is not None
        properties = cell.find(f"{{{W}}}tcPr")
        assert properties is not None
        span = ET.Element(f"{{{W}}}gridSpan")
        if value is not None:
            span.set(f"{{{W}}}val", value)
        properties.insert(0, span)

    mutated = _transform_document(_document_xml(payload), inject_gridspan)
    path = tmp_path / f"invalid-gridspan-{value or 'missing'}.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="gridSpan.*positive integer"):
        verify_docx(path, parse_document(source()))


@pytest.mark.parametrize(
    "mutation,expected",
    [
        ("remove_gridcol", "tblGrid: expected 3 columns"),
        ("change_gridcol_width", "tblGrid: expected widths"),
        ("remove_gridspan", "gridSpan expected 2"),
        ("remove_vmerge", "vMerge expected 'restart'"),
        ("remove_tcw", "tcW expected 7200/dxa"),
        ("tcw_wrong_type", "tcW expected 7200/dxa"),
        ("tcw_missing_width", "tcW expected 7200/dxa"),
        ("tcw_missing_type", "tcW expected 7200/dxa"),
        ("empty_vmerge_value", "vMerge: w:val must be restart or continue"),
        ("empty_continue_vmerge_value", "vMerge: w:val must be restart or continue"),
        ("remove_continue_vmerge", "vMerge expected 'continue'"),
    ],
)
def test_table_geometry_loss_is_rejected(
    merged_docx: bytes,
    tmp_path: Path,
    mutation: str,
    expected: str,
):
    def transform(body: ET.Element) -> None:
        table = body.find(f"{{{W}}}tbl")
        assert table is not None
        if mutation in {"remove_gridcol", "change_gridcol_width"}:
            grid = table.find(f"{{{W}}}tblGrid")
            assert grid is not None
            columns = grid.findall(f"{{{W}}}gridCol")
            if mutation == "remove_gridcol":
                grid.remove(columns[0])
            else:
                columns[0].set(f"{{{W}}}w", "1")
            return
        first_cell = table.find(f".//{{{W}}}tc")
        assert first_cell is not None
        properties = first_cell.find(f"{{{W}}}tcPr")
        assert properties is not None
        if mutation in {
            "remove_gridspan",
            "remove_tcw",
            "tcw_wrong_type",
            "tcw_missing_width",
            "tcw_missing_type",
        }:
            if mutation == "remove_gridspan":
                element = properties.find(f"{{{W}}}gridSpan")
            else:
                element = properties.find(f"{{{W}}}tcW")
            assert element is not None
            if mutation == "tcw_wrong_type":
                element.set(f"{{{W}}}type", "pct")
                return
            if mutation == "tcw_missing_width":
                del element.attrib[f"{{{W}}}w"]
                return
            if mutation == "tcw_missing_type":
                del element.attrib[f"{{{W}}}type"]
                return
            properties.remove(element)
            return

        row_index = (
            2 if mutation in {"remove_continue_vmerge", "empty_continue_vmerge_value"} else 1
        )
        row = table.findall(f"{{{W}}}tr")[row_index]
        first_cell = row.find(f"{{{W}}}tc")
        assert first_cell is not None
        properties = first_cell.find(f"{{{W}}}tcPr")
        assert properties is not None
        element = properties.find(f"{{{W}}}vMerge")
        assert element is not None
        if mutation in {"empty_vmerge_value", "empty_continue_vmerge_value"}:
            element.set(f"{{{W}}}val", "")
            return
        if mutation == "remove_continue_vmerge":
            assert element.get(f"{{{W}}}val") is None
        properties.remove(element)

    mutated = _transform_document(_document_xml(merged_docx), transform)
    path = tmp_path / f"{mutation}.docx"
    _write_docx_with_document_xml(merged_docx, path, mutated)
    with pytest.raises(VerificationError, match=expected):
        verify_docx(path, parse_document(merged_table_source()))


def test_valid_merged_table_geometry_passes_ooxml_verification(
    merged_docx: bytes,
    tmp_path: Path,
):
    path = tmp_path / "merged.docx"
    path.write_bytes(merged_docx)
    verify_docx(path, parse_document(merged_table_source()))


def test_table_header_bold_is_a_distinct_print_contract(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "table",
                "content": [
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableHeader", "content": [p("表头")]},
                        ],
                    },
                    {
                        "type": "tableRow",
                        "content": [
                            {"type": "tableCell", "content": [p("正文")]},
                        ],
                    },
                ],
            },
        ],
    }
    payload, _ = to_docx(content)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        assert zf.read("word/document.xml").count(b"<w:b") >= 1

    def remove_header_bold(body: ET.Element) -> None:
        header_cell = body.find(f".//{{{W}}}tr[1]/{{{W}}}tc")
        assert header_cell is not None
        run_props = header_cell.find(f".//{{{W}}}r/{{{W}}}rPr")
        assert run_props is not None
        bold = run_props.find(f"{{{W}}}b")
        assert bold is not None
        run_props.remove(bold)

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, remove_header_bold)
    path = tmp_path / "missing-header-bold.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="formats mismatch"):
        verify_docx(path, parse_document(content))


def test_injected_alignment_loss_is_rejected(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"textAlign": "center"},
                "content": [{"type": "text", "text": "居中"}],
            },
        ],
    }
    payload, _ = to_docx(content)

    def remove_alignment(body: ET.Element) -> None:
        jc = body.find(f".//{{{W}}}jc")
        assert jc is not None
        p_pr = body.find(f".//{{{W}}}pPr")
        assert p_pr is not None
        p_pr.remove(jc)

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, remove_alignment)
    path = tmp_path / "missing-align.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="align mismatch"):
        verify_docx(path, parse_document(content))


@pytest.mark.parametrize("text", ["a\tb", "a\vb"])
def test_tabs_and_soft_breaks_keep_their_position(text: str, tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": text}]},
        ],
    }
    payload, _ = to_docx(content)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    path = tmp_path / "inline.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))
    assert b"w:tab" in xml or b"w:br" in xml


@pytest.mark.parametrize(
    "marks",
    [
        [{"type": "link", "attrs": {"href": "https://e.test"}}, {"type": "code"}],
        [{"type": "link", "attrs": {"href": "https://e.test"}}, {"type": "highlight"}],
        [{"type": "link", "attrs": {"href": "https://e.test"}}, {"type": "strike"}],
    ],
)
def test_link_run_formatting_is_preserved(marks: list[dict], tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "链接", "marks": marks}]},
        ],
    }
    payload, _ = to_docx(content)
    path = tmp_path / "formatted-link.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_anchor_link_is_verified_without_external_relationship(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "内部",
                        "marks": [
                            {"type": "link", "attrs": {"href": "#section-1"}},
                        ],
                    },
                ],
            },
        ],
    }
    payload, _ = to_docx(content)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        document_xml = zf.read("word/document.xml")
        relationships = zf.read("word/_rels/document.xml.rels")
    assert b'w:anchor="section-1"' in document_xml
    assert b"section-1" not in relationships
    path = tmp_path / "anchor.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_adjacent_runs_of_one_link_do_not_create_false_mismatch(tmp_path: Path):
    mark = {"type": "link", "attrs": {"href": "https://e.test"}}
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "第一", "marks": [mark]},
                    {"type": "text", "text": "第二", "marks": [mark]},
                ],
            },
        ],
    }
    payload, _ = to_docx(content)
    path = tmp_path / "split-link.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_second_link_with_same_target_cannot_be_removed(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {
                        "type": "text",
                        "text": "一",
                        "marks": [
                            {"type": "link", "attrs": {"href": "https://e.test"}},
                        ],
                    },
                    {"type": "text", "text": "普通"},
                    {
                        "type": "text",
                        "text": "二",
                        "marks": [
                            {"type": "link", "attrs": {"href": "https://e.test"}},
                        ],
                    },
                ],
            },
        ],
    }
    payload, _ = to_docx(content)

    def unwrap_second_link(body: ET.Element) -> None:
        links = body.findall(f".//{{{W}}}hyperlink")
        assert len(links) == 2
        second = links[1]
        parent = body.find(f".//{{{W}}}p")
        assert parent is not None
        index = list(parent).index(second)
        for child in list(second):
            parent.insert(index, child)
            index += 1
        parent.remove(second)

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, unwrap_second_link)
    path = tmp_path / "missing-second-link.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="links mismatch"):
        verify_docx(path, parse_document(content))


def test_task_list_checkboxes_survive_real_export(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "taskList",
                "content": [
                    {"type": "taskItem", "attrs": {"checked": True}, "content": [p("完成")]},
                    {"type": "taskItem", "attrs": {"checked": False}, "content": [p("未完成")]},
                ],
            }
        ],
    }
    payload, _ = to_docx(content)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    assert xml.count(b"w14:checkbox") >= 2
    path = tmp_path / "tasks.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_nine_nested_list_levels_with_paragraphless_parent_items_export(tmp_path: Path):
    node: dict = p("最深层")
    for _ in range(9):
        node = {
            "type": "bulletList",
            "content": [{"type": "listItem", "content": [node]}],
        }
    content = {"type": "doc", "content": [node]}
    payload, _ = to_docx(content)
    path = tmp_path / "nine-levels.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_independent_lists_cannot_share_num_id(tmp_path: Path):
    def ordered(text: str) -> dict:
        return {
            "type": "orderedList",
            "content": [
                {"type": "listItem", "content": [p(text)]},
            ],
        }

    content = {"type": "doc", "content": [ordered("一"), ordered("二")]}
    payload, _ = to_docx(content)

    def reuse_first_num_id(body: ET.Element) -> None:
        num_ids = body.findall(f".//{{{W}}}numPr/{{{W}}}numId")
        assert len(num_ids) == 2
        num_ids[1].set(f"{{{W}}}val", num_ids[0].get(f"{{{W}}}val") or "1000")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, reuse_first_num_id)
    path = tmp_path / "shared-list.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="reused by another list instance"):
        verify_docx(path, parse_document(content))


@pytest.mark.parametrize("location", ["body", "table"])
@pytest.mark.parametrize("injection", ["numpr", "checkbox"])
def test_unexpected_numbering_or_checkbox_is_rejected(
    tmp_path: Path,
    location: str,
    injection: str,
):
    table = {
        "type": "table",
        "content": [
            {
                "type": "tableRow",
                "content": [
                    {"type": "tableCell", "content": [p("单元格")]},
                ],
            }
        ],
    }
    content = {"type": "doc", "content": [p("正文"), table] if location == "table" else [p("正文")]}
    payload, _ = to_docx(content)

    def inject(body: ET.Element) -> None:
        if location == "body":
            paragraph = body.find(f"{{{W}}}p")
        else:
            paragraph = body.find(f".//{{{W}}}tc/{{{W}}}p")
        assert paragraph is not None
        if injection == "numpr":
            p_pr = paragraph.find(f"{{{W}}}pPr")
            assert p_pr is not None
            num_pr = ET.SubElement(p_pr, f"{{{W}}}numPr")
            num_id = ET.SubElement(num_pr, f"{{{W}}}numId")
            num_id.set(f"{{{W}}}val", "1000")
        else:
            sdt = ET.SubElement(paragraph, f"{{{W}}}sdt")
            checkbox = ET.SubElement(
                sdt,
                "{http://schemas.microsoft.com/office/word/2010/wordml}checkbox",
            )
            checked = ET.SubElement(
                checkbox,
                "{http://schemas.microsoft.com/office/word/2010/wordml}checked",
            )
            checked.set("{http://schemas.microsoft.com/office/word/2010/wordml}val", "0")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, inject)
    path = tmp_path / f"{location}-{injection}.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="unexpected (numbering|checkbox)"):
        verify_docx(path, parse_document(content))


def test_heading_levels_four_to_six_export_as_distinct_styles(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "heading",
                "attrs": {"level": level},
                "content": [
                    {"type": "text", "text": f"标题{level}"},
                ],
            }
            for level in (4, 5, 6)
        ],
    }
    payload, _ = to_docx(content)
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        styles = zf.read("word/styles.xml").decode("utf-8")
    assert all(f'w:styleId="Heading{level}"' in styles for level in (4, 5, 6))
    path = tmp_path / "headings.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_blockquote_list_and_list_code_block_are_preserved(tmp_path: Path):
    content = {
        "type": "doc",
        "content": [
            {
                "type": "blockquote",
                "content": [
                    p("引用正文"),
                    {
                        "type": "bulletList",
                        "content": [
                            {"type": "listItem", "content": [p("引用列表")]},
                        ],
                    },
                ],
            },
            {
                "type": "bulletList",
                "content": [
                    {
                        "type": "listItem",
                        "content": [
                            p("列表正文"),
                            {
                                "type": "codeBlock",
                                "content": [{"type": "text", "text": "print(1)"}],
                            },
                        ],
                    },
                ],
            },
        ],
    }
    payload, _ = to_docx(content)
    path = tmp_path / "quote-list-code.docx"
    path.write_bytes(payload)
    verify_docx(path, parse_document(content))


def test_horizontal_rule_cannot_have_injected_numbering(tmp_path: Path):
    content = {"type": "doc", "content": [{"type": "horizontalRule"}]}
    payload, _ = to_docx(content)

    def inject_numpr(body: ET.Element) -> None:
        paragraph = body.find(f"{{{W}}}p")
        assert paragraph is not None
        p_pr = paragraph.find(f"{{{W}}}pPr")
        assert p_pr is not None
        num_pr = ET.SubElement(p_pr, f"{{{W}}}numPr")
        num_id = ET.SubElement(num_pr, f"{{{W}}}numId")
        num_id.set(f"{{{W}}}val", "1000")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, inject_numpr)
    path = tmp_path / "hr-numpr.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="unexpected numbering"):
        verify_docx(path, parse_document(content))


def test_numpr_without_num_id_is_not_treated_as_absent(tmp_path: Path):
    payload, _ = to_docx({"type": "doc", "content": [p("正文")]})

    def inject(body: ET.Element) -> None:
        p_pr = body.find(f".//{{{W}}}p/{{{W}}}pPr")
        assert p_pr is not None
        num_pr = ET.SubElement(p_pr, f"{{{W}}}numPr")
        ilvl = ET.SubElement(num_pr, f"{{{W}}}ilvl")
        ilvl.set(f"{{{W}}}val", "0")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, inject)
    path = tmp_path / "missing-numid.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="missing required numId"):
        verify_docx(path, parse_document({"type": "doc", "content": [p("正文")]}))


def test_whitespace_preserve_attribute_is_verified(tmp_path: Path):
    content = {"type": "doc", "content": [p("  前后  ")]}
    payload, _ = to_docx(content)

    def remove_preserve(body: ET.Element) -> None:
        text_node = body.find(f".//{{{W}}}t")
        assert text_node is not None
        xml_space = "{http://www.w3.org/XML/1998/namespace}space"
        assert text_node.get(xml_space) == "preserve"
        del text_node.attrib[xml_space]

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, remove_preserve)
    path = tmp_path / "no-preserve.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="xml:space=preserve"):
        verify_docx(path, parse_document(content))


def test_unknown_paragraph_style_is_rejected(tmp_path: Path):
    payload, _ = to_docx({"type": "doc", "content": [p("正文")]})

    def change_style(body: ET.Element) -> None:
        style = body.find(f".//{{{W}}}p/{{{W}}}pPr/{{{W}}}pStyle")
        assert style is not None
        style.set(f"{{{W}}}val", "NoSuchStyle")

    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        xml = zf.read("word/document.xml")
    mutated = _transform_document(xml, change_style)
    path = tmp_path / "unknown-style.docx"
    _write_docx_with_document_xml(payload, path, mutated)
    with pytest.raises(VerificationError, match="unknown paragraph style"):
        verify_docx(path, parse_document({"type": "doc", "content": [p("正文")]}))


def test_verification_error_is_export_error():
    assert issubclass(VerificationError, ExportError)


def test_to_docx_does_not_return_bytes_when_verification_fails():
    content = source()
    with pytest.MonkeyPatch.context() as mp:
        import prismclaw.engine.document.export.ooxml as module

        def reject(path: Path, document: object) -> None:
            raise VerificationError("/body/p[1]: injected missing paragraph")

        mp.setattr(module, "verify_docx", reject)
        with pytest.raises(VerificationError, match="/body/p\\[1\\]"):
            module.to_docx(content)
