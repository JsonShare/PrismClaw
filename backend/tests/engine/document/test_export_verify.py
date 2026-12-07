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
    return {"type": "doc", "content": [
        p("第一段"),
        {"type": "table", "content": [{"type": "tableRow", "content": [
            {"type": "tableCell", "content": [p("单元格一"), p("单元格二")]},
        ]}]},
    ]}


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
        pytest.skip("officecli not installed")
    payload, _ = to_docx(source())
    return payload


def test_valid_document_passes_ooxml_verification(valid_docx: bytes, tmp_path: Path):
    path = tmp_path / "valid.docx"
    path.write_bytes(valid_docx)
    verify_docx(path, parse_document(source()))


@pytest.mark.parametrize("mutation,expected", [
    ("missing_paragraph", "body child[1]"),
    ("missing_run", "block 1"),
    ("missing_cell_paragraph", "tc[1]/p[2]"),
])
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
    ordered_source = {"type": "doc", "content": [
        p("段前"),
        {"type": "table", "content": [{"type": "tableRow", "content": [
            {"type": "tableCell", "content": [p("单元格")]},
        ]}]},
        p("段后"),
    ]}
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
    list_source = {"type": "orderedList", "content": [{
        "type": "listItem", "content": [
            p("父项"),
            {"type": "bulletList", "content": [
                {"type": "listItem", "content": [p("子项")]},
            ]},
        ],
    }]}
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
    content = {"type": "doc", "content": [{"type": "orderedList", "content": [
        {"type": "listItem", "content": [p("一")]},
        {"type": "listItem", "content": [p("二")]},
    ]}]}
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
