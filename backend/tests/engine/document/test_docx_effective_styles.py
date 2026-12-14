"""Focused independent expectations for DOCX effective-style audit facts."""

from __future__ import annotations

import importlib.util
import io
import sys
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

ROOT = Path(__file__).resolve().parents[4]
MODULE_PATH = ROOT / "scripts/audit/docx_effective_styles.py"
SPEC = importlib.util.spec_from_file_location("docx_effective_styles", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
styles_audit = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = styles_audit
SPEC.loader.exec_module(styles_audit)

W = styles_audit.W
NS = styles_audit.NS


def w(tag: str, **attrs: str) -> etree._Element:
    node = etree.Element(f"{{{W}}}{tag}")
    for key, value in attrs.items():
        node.set(f"{{{W}}}{key}", value)
    return node


def rpr(
    *,
    east_asia: str | None = None,
    east_asia_theme: str | None = None,
    ascii_font: str | None = None,
    ascii_theme: str | None = None,
    sz: str | None = None,
    sz_cs: str | None = None,
) -> etree._Element:
    node = w("rPr")
    fonts = w("rFonts")
    for name, value in (
        ("eastAsia", east_asia),
        ("eastAsiaTheme", east_asia_theme),
        ("ascii", ascii_font),
        ("asciiTheme", ascii_theme),
    ):
        if value is not None:
            fonts.set(f"{{{W}}}{name}", value)
    if len(fonts.attrib):
        node.append(fonts)
    if sz is not None:
        node.append(w("sz", val=sz))
    if sz_cs is not None:
        node.append(w("szCs", val=sz_cs))
    return node


def ppr(
    *,
    style: str | None = None,
    before: str | None = None,
    after: str | None = None,
    line: str | None = None,
    line_rule: str | None = None,
    left: str | None = None,
    first_line: str | None = None,
    first_line_chars: str | None = None,
) -> etree._Element:
    node = w("pPr")
    if style:
        node.append(w("pStyle", val=style))
    spacing_attrs = {
        key: value
        for key, value in (
            ("before", before),
            ("after", after),
            ("line", line),
            ("lineRule", line_rule),
        )
        if value is not None
    }
    if spacing_attrs or line is not None:
        spacing = w("spacing", **spacing_attrs)
        node.append(spacing)
    indent_attrs = {
        key: value
        for key, value in (
            ("left", left),
            ("firstLine", first_line),
            ("firstLineChars", first_line_chars),
        )
        if value is not None
    }
    if indent_attrs:
        node.append(w("ind", **indent_attrs))
    return node


def style(
    style_id: str,
    style_type: str = "paragraph",
    *,
    based_on: str | None = None,
    default: bool = False,
    run_properties: etree._Element | None = None,
    paragraph_properties: etree._Element | None = None,
) -> etree._Element:
    node = w("style", styleId=style_id, type=style_type)
    if default:
        node.append(w("default", val="1"))
    if based_on:
        node.append(w("basedOn", val=based_on))
    if run_properties is not None:
        node.append(run_properties)
    if paragraph_properties is not None:
        node.append(paragraph_properties)
    return node


def styles_xml(
    *styles: etree._Element,
    defaults_rpr: etree._Element | None = None,
    defaults_ppr: etree._Element | None = None,
) -> etree._Element:
    root = w("styles")
    doc_defaults = w("docDefaults")
    rpr_default = w("rPrDefault")
    rpr_default.append(defaults_rpr if defaults_rpr is not None else rpr())
    ppr_default = w("pPrDefault")
    ppr_default.append(defaults_ppr if defaults_ppr is not None else w("pPr"))
    doc_defaults.extend([rpr_default, ppr_default])
    root.append(doc_defaults)
    root.extend(styles)
    return root


def theme_xml() -> etree._Element:
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    root = etree.Element(f"{{{a}}}theme")
    elements = etree.SubElement(root, f"{{{a}}}themeElements")
    scheme = etree.SubElement(elements, f"{{{a}}}fontScheme")
    for kind, ea_name in (("minor", "等线"), ("major", "黑体")):
        fonts = etree.SubElement(scheme, f"{{{a}}}{kind}Font")
        etree.SubElement(fonts, f"{{{a}}}latin", typeface=f"{kind}-latin")
        etree.SubElement(fonts, f"{{{a}}}ea", typeface=ea_name)
    return root


def document_xml(*paragraphs: etree._Element) -> etree._Element:
    root = w("document")
    body = w("body")
    body.extend(paragraphs)
    root.append(body)
    return root


def paragraph(
    text: str,
    properties: etree._Element | None = None,
    run_properties: etree._Element | None = None,
) -> etree._Element:
    node = w("p")
    if properties is not None:
        node.append(properties)
    run = w("r")
    if run_properties is not None:
        run.append(run_properties)
    text_node = w("t")
    text_node.text = text
    run.append(text_node)
    node.append(run)
    return node


def value(resolved: dict[str, Any], group: str, name: str) -> str | None:
    state = resolved[group].get(name)
    return state["value"] if state else None


def test_run_without_direct_rfonts_inherits_based_on_doc_defaults_and_theme() -> None:
    base = style(
        "Base",
        run_properties=rpr(east_asia="宋体", sz="24", sz_cs="24"),
        paragraph_properties=ppr(before="120", after="80", line="360", line_rule="auto"),
    )
    body = style("Body", based_on="Base", default=True)
    theme_only = style("ThemeOnly")
    styles = styles_xml(
        base,
        body,
        theme_only,
        defaults_rpr=rpr(east_asia_theme="minorEastAsia", ascii_theme="minorHAnsi", sz="21"),
        defaults_ppr=ppr(after="40", line="300", line_rule="atLeast"),
    )
    resolver = styles_audit.EffectiveStyles(styles, styles_audit.parse_theme(theme_xml()))

    inherited = resolver.resolve_run(None, p_style_id="Body")
    from_theme = resolver.resolve_run(None, p_style_id="ThemeOnly")

    assert inherited["fonts"]["eastAsia"]["resolved"] == "宋体"
    assert inherited["fonts"]["eastAsia"]["source"] == "pStyle:Base/rPr/rFonts"
    assert inherited["fonts"]["ascii"]["resolved"] == "minor-latin"
    assert inherited["sizes"]["sz"]["value"] == "24"
    assert inherited["sizes"]["sz"]["points"] == 12.0
    assert from_theme["fonts"]["eastAsia"]["theme"] == "minorEastAsia"
    assert from_theme["fonts"]["eastAsia"]["resolved"] == "等线"
    para = resolver.resolve_paragraph(None, "Body")
    assert value(para, "spacing", "after") == "80"
    assert value(para, "spacing", "before") == "120"
    implicit_default = resolver.resolve_paragraph(None)
    assert value(implicit_default, "spacing", "after") == "80"
    assert value(implicit_default, "spacing", "lineRule") == "auto"
    without_default_style = styles_audit.EffectiveStyles(
        styles_xml(defaults_ppr=ppr(after="40", line="300", line_rule="atLeast")),
        {},
    )
    defaults_only = without_default_style.resolve_paragraph(None, "MissingStyle")
    assert value(defaults_only, "spacing", "after") == "40"
    assert value(defaults_only, "spacing", "lineRule") == "atLeast"


def test_direct_and_character_style_formatting_override_inheritance() -> None:
    char_base = style("CharBase", "character", run_properties=rpr(east_asia="楷体", sz="26"))
    emphasis = style("Emphasis", "character", based_on="CharBase")
    base = style(
        "Base",
        run_properties=rpr(east_asia="宋体", ascii_font="Times New Roman", sz="24"),
        paragraph_properties=ppr(
            before="120", after="80", line="360", line_rule="auto", left="420"
        ),
    )
    body = style("Body", based_on="Base")
    styles = styles_xml(base, body, char_base, emphasis)
    resolver = styles_audit.EffectiveStyles(styles, {"majorEastAsia": "主题黑体"})
    direct_rpr = rpr(
        east_asia="黑体",
        east_asia_theme="majorEastAsia",
        ascii_font="Arial",
        sz="30",
        sz_cs="32",
    )
    direct_rpr.insert(0, w("rStyle", val="Emphasis"))
    direct_ppr = ppr(line="240", first_line="640")

    char_only = resolver.resolve_run(None, p_style_id="Body", r_style_id="Emphasis")
    assert char_only["fonts"]["eastAsia"]["value"] == "楷体"
    assert char_only["sizes"]["sz"]["value"] == "26"

    run = resolver.resolve_run(direct_rpr, direct_ppr, p_style_id="Body")
    para = resolver.resolve_paragraph(direct_ppr, "Body")

    # Same-node theme wins over explicit eastAsia per OOXML rFonts rules.
    assert run["fonts"]["eastAsia"]["value"] == "黑体"
    assert run["fonts"]["eastAsia"]["theme"] == "majorEastAsia"
    assert run["fonts"]["eastAsia"]["resolved"] == "主题黑体"
    assert run["fonts"]["eastAsia"]["source"] == "direct/rPr/rFonts"
    assert run["fonts"]["ascii"]["value"] == "Arial"
    assert run["sizes"]["sz"]["value"] == "30"
    assert run["sizes"]["szCs"]["value"] == "32"
    document = document_xml(paragraph("Direct", direct_ppr, direct_rpr))
    aggregated = styles_audit.analyze_document(document, styles)
    assert aggregated["distributions"]["sizes"]["effective_sz_points"]["15.0"] == 1
    assert aggregated["distributions"]["sizes"]["effective_szCs_points"]["16.0"] == 1
    assert value(para, "spacing", "before") == "120"
    assert value(para, "spacing", "after") == "80"
    assert value(para, "spacing", "line") == "240"
    assert para["spacing"]["line"]["multiple"] == 1.0
    assert "points" not in para["spacing"]["line"]
    # OOXML: omitted lineRule defaults to auto when line is present.
    assert value(para, "spacing", "lineRule") == "auto"
    assert value(para, "ind", "left") == "420"
    assert value(para, "ind", "firstLine") == "640"


def test_first_line_and_first_line_chars_are_both_preserved_without_conversion() -> None:
    styles = styles_xml()
    resolver = styles_audit.EffectiveStyles(styles, {})
    properties = ppr(first_line="480", first_line_chars="200")

    para = resolver.resolve_paragraph(properties)

    assert value(para, "ind", "firstLine") == "480"
    assert para["ind"]["firstLine"]["twips"] == 480
    assert para["ind"]["firstLine"]["points"] == 24.0
    assert value(para, "ind", "firstLineChars") == "200"
    assert "twips" not in para["ind"]["firstLineChars"]
    assert para["ind"]["firstLine"]["source"] == "direct/pPr/ind"

    document = document_xml(paragraph("首行", properties))
    report = styles_audit.analyze_document(document, styles, theme_xml())
    pairs = report["distributions"]["indent_pairs"]
    assert pairs[("480", "200")] == 1
    finalized = styles_audit._finalize_stats(report["distributions"])
    assert finalized["firstLine_firstLineChars_pairs"] == [
        {"firstLine": "480", "firstLineChars": "200", "count": 1}
    ]


def test_document_pstyle_val_selects_non_default_style_end_to_end() -> None:
    normal = style(
        "Normal",
        default=True,
        run_properties=rpr(east_asia="宋体", sz="24"),
    )
    custom = style(
        "Custom",
        based_on="Normal",
        run_properties=rpr(east_asia="黑体", sz="30"),
        paragraph_properties=ppr(before="240", first_line="640"),
    )
    styles = styles_xml(normal, custom)
    document = document_xml(paragraph("自定义段落", ppr(style="Custom")))

    report = styles_audit.analyze_document(document, styles)

    assert report["unknowns"] == []
    assert report["distributions"]["cjk_eastAsia"] == {"黑体": 1}
    assert report["distributions"]["sizes"]["effective_sz_points"] == {"15.0": 1}
    assert report["distributions"]["spacing"]["before"] == {"240": 1}
    assert report["distributions"]["indent"]["firstLine"] == {"640": 1}


def test_audit_bytes_reads_theme1_and_resolves_run_without_direct_fonts() -> None:
    styles = styles_xml(defaults_rpr=rpr(east_asia_theme="minorEastAsia", sz="22"))
    document = document_xml(paragraph("主题继承", ppr(style="Body")))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", etree.tostring(document))
        archive.writestr("word/styles.xml", etree.tostring(styles))
        archive.writestr("word/theme/theme1.xml", etree.tostring(theme_xml()))

    report = styles_audit.audit_bytes(buffer.getvalue())

    assert report["theme_fonts"]["minorEastAsia"] == "等线"
    assert report["distributions"]["cjk_eastAsia"] == {"等线": 1}
    assert report["distributions"]["sizes"]["effective_sz_points"]["11.0"] == 1


def test_normal_central_civil_complaint_has_no_p0_and_resolved_cjk_font() -> None:
    path = ROOT / "backend/.prismclaw/legal-templates/民事诉讼/民事起诉状.docx"
    assert path.is_file()
    record = styles_audit.audit_path(path, ROOT)

    assert record["status"] == "scanned"
    assert record["paragraphs"] > 0
    assert record["text_runs"] > 0
    assert all(finding["p0"] is False for finding in record["findings"])
    assert record["distributions"]["cjk_eastAsia"].get("<unspecified>", 0) == 0
    assert sum(record["distributions"]["cjk_eastAsia"].values()) == record["cjk_text_runs"]


def test_missing_theme_and_numbering_are_unknown_or_unsupported_not_p0() -> None:
    styles = styles_xml(defaults_rpr=rpr(east_asia_theme="minorEastAsia"))
    properties = ppr(style="Body")
    num_pr = w("numPr")
    num_pr.append(w("numId", val="7"))
    properties.append(num_pr)
    document = document_xml(paragraph("编号正文", properties))

    report = styles_audit.analyze_document(document, styles, None)

    assert report["findings"] == []
    assert report["unsupported"]["numbering"] == 1
    assert report["distributions"]["cjk_eastAsia"] == {"<unresolved-theme:minorEastAsia>": 1}


def test_normal_fallback_without_default_flag_is_inferred_and_labelled() -> None:
    normal = style(
        "Normal",
        run_properties=rpr(east_asia="宋体", sz="24"),
        paragraph_properties=ppr(after="120"),
    )
    styles = styles_xml(normal)
    document = document_xml(paragraph("普通段落"))

    report = styles_audit.analyze_document(document, styles)

    assert report["inferred_default_styles"]["paragraph"] == "Normal"
    assert report["distributions"]["cjk_eastAsia"] == {"宋体": 1}
    assert report["distributions"]["spacing"]["after"] == {"120": 1}


def test_based_on_cycle_is_a_rule_finding_not_a_crash() -> None:
    first = style("A", based_on="B", run_properties=rpr(sz="22"))
    second = style("B", based_on="A", run_properties=rpr(sz="24"))
    resolver = styles_audit.EffectiveStyles(styles_xml(first, second), {})

    resolved = resolver.resolve_run(None, p_style_id="A")

    assert resolved["sizes"]["sz"]["value"] == "22"
    assert any(item["code"] == "style_basedOn_cycle" for item in resolver.findings)
    assert all(item["p0"] is False for item in resolver.findings)


def test_table_base_style_is_used_but_conditional_overrides_are_declared() -> None:
    table_style = style(
        "LegalTable",
        "table",
        run_properties=rpr(east_asia="仿宋", sz="21"),
        paragraph_properties=ppr(after="0"),
    )
    conditional = w("tblStylePr", type="firstRow")
    conditional.append(rpr(east_asia="黑体"))
    table_style.append(conditional)
    styles = styles_xml(table_style)
    resolver = styles_audit.EffectiveStyles(styles, {})

    run = resolver.resolve_run(None, table_style_id="LegalTable")
    para = resolver.resolve_paragraph(None, table_style_id="LegalTable")

    assert run["fonts"]["eastAsia"]["value"] == "仿宋"
    assert value(para, "spacing", "after") == "0"
    document = document_xml(paragraph("表格"))
    report = styles_audit.analyze_document(document, styles)
    assert report["unsupported"]["conditional_table_styles"] == 1
