#!/usr/bin/env python3
"""Resolve the subset of DOCX styles needed for layout-fact audits.

This is deliberately not a Word renderer.  It implements per-attribute
docDefaults -> unconditional table style -> paragraph style -> character style
-> direct formatting inheritance for a small set of font, size, spacing and
indentation properties.  Unsupported inputs are counted, not silently treated
as absence of formatting.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any, Iterable

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"w": W, "a": A}

FONT_FAMILIES = ("ascii", "hAnsi", "eastAsia", "cs")
SIZE_FIELDS = ("sz", "szCs")
SPACING_FIELDS = ("before", "after", "line", "lineRule")
INDENT_FIELDS = ("left", "firstLine", "firstLineChars", "hanging")
NUMERIC_FIELDS = {"before", "after", "left", "firstLine", "hanging"}

UNSUPPORTED_FEATURES: tuple[dict[str, str], ...] = (
    {
        "code": "numbering",
        "boundary": "numPr, numId->abstractNum and numbering indentation are not resolved",
    },
    {
        "code": "doc_grid",
        "boundary": "docGrid, snapToGrid and charSpace interactions are not applied",
    },
    {
        "code": "conditional_table_styles",
        "boundary": "w:tblStylePr conditional/banded overrides are not applied; base table styles are",
    },
    {
        "code": "font_selection_and_fallback",
        "boundary": "Unicode-range selection, w:hint, glyph fallback and application default fonts are not modelled",
    },
    {
        "code": "extended_spacing_indent_units",
        "boundary": "beforeLines/afterLines, leftChars/rightChars, hangingChars and start/end are not resolved",
    },
    {
        "code": "firstLine_chars_precedence",
        "boundary": "firstLineChars and firstLine raw values are both retained; their mutual precedence and character-to-twips conversion are not calculated",
    },
    {
        "code": "firstLine_hanging_cascade",
        "boundary": "firstLine and hanging are merged per attribute across levels; cross-level mutual-exclusion resolution and resulting geometry are not inferred",
    },
    {
        "code": "other_story_parts",
        "boundary": "headers, footers, footnotes, endnotes, comments and textbox geometry are not included",
    },
    {
        "code": "linked_styles",
        "boundary": "w:link between paragraph and character styles is not expanded; explicitly referenced rStyle is resolved",
    },
    {
        "code": "revision_views",
        "boundary": "deleted and moveFrom paragraphs/runs are excluded; original/all-markup views are not emitted",
    },
    {
        "code": "themes",
        "boundary": "only word/theme/theme1.xml minor/major East Asian, HAnsi and Bidi fonts are mapped; other theme parts are counted unsupported",
    },
    {
        "code": "fields",
        "boundary": "PAGE/NUMPAGES/TOC and other field caches are treated as current w:t text; field recomputation is not performed",
    },
)


def qn(name: str) -> str:
    return f"{{{W}}}{name}"


def _value(node: etree._Element | None, attr: str = "val") -> str | None:
    if node is None:
        return None
    return node.get(qn(attr))


def _style_id(node: etree._Element | None) -> str | None:
    return _value(node, "styleId")


def _flag_is_on(value: str | None) -> bool:
    return value is None or value.lower() not in {"0", "false", "off", "none"}


def _on_off(node: etree._Element | None) -> bool:
    if node is None:
        return False
    return _flag_is_on(node.get(qn("val")))


def parse_theme(theme_root: etree._Element | None) -> dict[str, str]:
    """Map theme tokens to typefaces, using Hans/Hant only when a:ea is empty."""
    if theme_root is None:
        return {}
    fonts: dict[str, str] = {}
    for scheme in ("minor", "major"):
        node = theme_root.find(
            f"a:themeElements/a:fontScheme/a:{scheme}Font", namespaces=NS
        )
        if node is None:
            continue
        latin = node.find("a:latin", namespaces=NS)
        ea = node.find("a:ea", namespaces=NS)
        cs = node.find("a:cs", namespaces=NS)
        latin_name = (latin.get("typeface") if latin is not None else None) or ""
        ea_name = (ea.get("typeface") if ea is not None else None) or ""
        cs_name = (cs.get("typeface") if cs is not None else None) or ""
        if not ea_name:
            for script in ("Hans", "Hant"):
                supplemental = node.find(f"a:font[@script='{script}']", namespaces=NS)
                ea_name = (
                    supplemental.get("typeface") if supplemental is not None else None
                ) or ""
                if ea_name:
                    break
        fonts[f"{scheme}EastAsia"] = ea_name
        fonts[f"{scheme}HAnsi"] = latin_name
        fonts[f"{scheme}Ascii"] = latin_name
        fonts[f"{scheme}Bidi"] = cs_name
    return fonts


class EffectiveStyles:
    """Per-attribute style cascade with source labels and explicit unknowns."""

    def __init__(
        self,
        styles_root: etree._Element | None = None,
        theme_fonts: dict[str, str] | None = None,
    ) -> None:
        self.styles_root = styles_root
        self.theme_fonts = theme_fonts or {}
        self.styles: dict[str, etree._Element] = {}
        self.default_styles: dict[str, str | None] = {
            "paragraph": None,
            "character": None,
            "table": None,
        }
        self.inferred_default_styles: dict[str, str] = {}
        self.findings: list[dict[str, Any]] = []
        self.unknowns: list[dict[str, Any]] = []
        self._finding_keys: set[tuple[str, str]] = set()
        self._unknown_keys: set[tuple[str, str]] = set()
        if styles_root is not None:
            for style in styles_root.xpath("//w:style", namespaces=NS):
                style_id = _style_id(style)
                if style_id:
                    self.styles[style_id] = style
                style_type = style.get(qn("type"))
                if style_type in self.default_styles and _on_off(
                    style.find("w:default", NS)
                ):
                    self.default_styles[style_type] = style_id
            for style_type, fallback in (
                ("paragraph", "Normal"),
                ("table", "TableNormal"),
            ):
                if self.default_styles[style_type] is None and fallback in self.styles:
                    self.default_styles[style_type] = fallback
                    self.inferred_default_styles[style_type] = fallback

    def _finding(self, code: str, source: str, **details: Any) -> None:
        key = (code, source)
        if key in self._finding_keys:
            return
        self._finding_keys.add(key)
        self.findings.append(
            {
                "code": code,
                "source": source,
                "severity": "warning",
                "p0": False,
                "details": details,
            }
        )

    def _unknown(self, code: str, source: str, **details: Any) -> None:
        key = (code, source)
        if key in self._unknown_keys:
            return
        self._unknown_keys.add(key)
        self.unknowns.append({"code": code, "source": source, **details})

    def _style_chain(
        self, style_id: str | None, source: str
    ) -> list[tuple[str, etree._Element]]:
        chain: list[tuple[str, etree._Element]] = []
        seen: set[str] = set()
        current = style_id
        while current:
            if current in seen:
                self._finding("style_basedOn_cycle", source, style_id=current)
                break
            seen.add(current)
            style = self.styles.get(current)
            if style is None:
                self._unknown("style_reference_unresolved", source, style_id=current)
                break
            chain.append((current, style))
            current = _value(style.find("w:basedOn", NS))
        chain.reverse()
        return chain

    def _paragraph_chain(
        self, p_style_id: str | None, table_style_id: str | None
    ) -> list[tuple[str, etree._Element, str]]:
        levels: list[tuple[str, etree._Element, str]] = []
        if table_style_id:
            for style_id, style in self._style_chain(
                table_style_id, f"tableStyle:{table_style_id}/basedOn"
            ):
                levels.append((style_id, style, "tableStyle"))
        effective_p_style = p_style_id or self.default_styles["paragraph"]
        if p_style_id and p_style_id not in self.styles:
            self._unknown("style_reference_unresolved", f"pStyle:{p_style_id}")
            effective_p_style = self.default_styles["paragraph"]
        if effective_p_style:
            for style_id, style in self._style_chain(
                effective_p_style, f"pStyle:{effective_p_style}/basedOn"
            ):
                levels.append((style_id, style, "pStyle"))
        return levels

    @staticmethod
    def _set(
        target: dict[str, dict[str, Any]],
        field: str,
        value: str,
        source: str,
        numeric: bool = False,
    ) -> None:
        item: dict[str, Any] = {"value": value, "source": source}
        if numeric:
            try:
                number = int(value)
            except ValueError:
                number = None
            item["twips"] = number
            item["points"] = number / 20 if number is not None else None
        target[field] = item

    def _merge_rpr(
        self,
        rpr: etree._Element | None,
        source: str,
        fonts: dict[str, dict[str, Any]],
        sizes: dict[str, dict[str, Any]],
        unsupported: collections.Counter[str],
    ) -> None:
        if rpr is None:
            return
        rfonts = rpr.find("w:rFonts", NS)
        if rfonts is not None:
            if rfonts.get(qn("hint")) is not None:
                unsupported["font_hint"] += 1
            for family in FONT_FAMILIES:
                explicit = rfonts.get(qn(family))
                theme_attribute = "cstheme" if family == "cs" else f"{family}Theme"
                theme = rfonts.get(qn(theme_attribute))
                if explicit is None and theme is None:
                    continue
                if theme is not None:
                    if explicit is not None:
                        unsupported["rfonts_explicit_and_theme_same_node"] += 1
                    fonts[family] = {
                        "value": explicit,
                        "theme": theme,
                        "resolved": self.theme_fonts.get(theme),
                        "source": f"{source}/rFonts",
                    }
                else:
                    fonts[family] = {
                        "value": explicit,
                        "theme": None,
                        "resolved": explicit,
                        "source": f"{source}/rFonts",
                    }
                if theme is not None and not self.theme_fonts.get(theme):
                    self._unknown(
                        "theme_font_unresolved",
                        f"{source}/rFonts",
                        theme=theme,
                        family=family,
                    )
        for tag in SIZE_FIELDS:
            node = rpr.find(f"w:{tag}", NS)
            value = _value(node)
            if value is None:
                continue
            item: dict[str, Any] = {"value": value, "source": f"{source}/{tag}"}
            try:
                half_points = int(value)
            except ValueError:
                half_points = None
            item["half_points"] = half_points
            item["points"] = half_points / 2 if half_points is not None else None
            sizes[tag] = item

    def _merge_ppr(
        self,
        ppr: etree._Element | None,
        source: str,
        spacing: dict[str, dict[str, Any]],
        ind: dict[str, dict[str, Any]],
        unsupported: collections.Counter[str],
    ) -> None:
        if ppr is None:
            return
        if ppr.find("w:numPr", NS) is not None:
            unsupported["numbering"] += 1

        spacing_node = ppr.find("w:spacing", NS)
        if spacing_node is not None:
            for attr in ("before", "after", "line"):
                value = spacing_node.get(qn(attr))
                if value is not None:
                    self._set(
                        spacing,
                        attr,
                        value,
                        f"{source}/spacing",
                        numeric=attr != "line",
                    )
            line = spacing_node.get(qn("line"))
            line_rule = spacing_node.get(qn("lineRule"))
            if line_rule is not None:
                self._set(spacing, "lineRule", line_rule, f"{source}/spacing")
            elif line is not None:
                # OOXML default when @line is present on this spacing element.
                self._set(
                    spacing,
                    "lineRule",
                    "auto",
                    f"{source}/spacing/@lineRule-default-auto",
                )
            for attr in ("beforeLines", "afterLines"):
                if spacing_node.get(qn(attr)) is not None:
                    unsupported["spacing_character_units"] += 1
            for attr in ("beforeAutospacing", "afterAutospacing"):
                attribute_value = spacing_node.get(qn(attr))
                if (
                    attribute_value is not None and _flag_is_on(attribute_value)
                ) or _on_off(spacing_node.find(f"w:{attr}", NS)):
                    unsupported["autospacing"] += 1

        ind_node = ppr.find("w:ind", NS)
        if ind_node is not None:
            for attr in INDENT_FIELDS:
                value = ind_node.get(qn(attr))
                if value is not None:
                    self._set(
                        ind,
                        attr,
                        value,
                        f"{source}/ind",
                        numeric=attr in NUMERIC_FIELDS,
                    )
            if (
                ind_node.get(qn("firstLine")) is not None
                and ind_node.get(qn("hanging")) is not None
            ):
                unsupported["firstLine_and_hanging_same_node"] += 1
            if (
                ind_node.get(qn("firstLine")) is not None
                and ind_node.get(qn("firstLineChars")) is not None
            ):
                unsupported["firstLine_and_firstLineChars_coexist"] += 1
            for attr in ("leftChars", "rightChars", "hangingChars", "start", "end"):
                if ind_node.get(qn(attr)) is not None:
                    unsupported["extended_indent_units"] += 1

    def resolve_paragraph(
        self,
        ppr: etree._Element | None,
        p_style_id: str | None = None,
        table_style_id: str | None = None,
    ) -> dict[str, Any]:
        spacing: dict[str, dict[str, Any]] = {}
        ind: dict[str, dict[str, Any]] = {}
        unsupported: collections.Counter[str] = collections.Counter()
        if p_style_id is None and ppr is not None:
            p_style_id = _value(ppr.find("w:pStyle", NS))

        defaults = (
            self.styles_root.find("w:docDefaults/w:pPrDefault/w:pPr", NS)
            if self.styles_root is not None
            else None
        )
        self._merge_ppr(defaults, "docDefaults/pPrDefault", spacing, ind, unsupported)
        for style_id, style, kind in self._paragraph_chain(p_style_id, table_style_id):
            self._merge_ppr(
                style.find("w:pPr", NS),
                f"{kind}:{style_id}/pPr",
                spacing,
                ind,
                unsupported,
            )
        if p_style_id and p_style_id not in self.styles:
            self._unknown("style_reference_unresolved", f"pStyle:{p_style_id}")
        if table_style_id and table_style_id not in self.styles:
            self._unknown("style_reference_unresolved", f"tblStyle:{table_style_id}")
        self._merge_ppr(ppr, "direct/pPr", spacing, ind, unsupported)
        if "line" in spacing and "lineRule" in spacing:
            line_state = spacing["line"]
            rule = spacing["lineRule"]["value"]
            try:
                line_number = int(line_state["value"])
            except (KeyError, TypeError, ValueError):
                line_number = None
            if line_number is not None:
                line_state["lineRule"] = rule
                if rule == "auto":
                    line_state["multiple"] = line_number / 240
                    line_state["unit"] = "240ths_of_a_line"
                else:
                    line_state["twips"] = line_number
                    line_state["points"] = line_number / 20
                    line_state["unit"] = "twips"
        return {
            "spacing": spacing,
            "ind": ind,
            "unsupported": dict(unsupported),
        }

    def resolve_run(
        self,
        rpr: etree._Element | None,
        ppr: etree._Element | None = None,
        p_style_id: str | None = None,
        r_style_id: str | None = None,
        table_style_id: str | None = None,
    ) -> dict[str, Any]:
        fonts: dict[str, dict[str, Any]] = {}
        sizes: dict[str, dict[str, Any]] = {}
        unsupported: collections.Counter[str] = collections.Counter()
        if p_style_id is None and ppr is not None:
            p_style_id = _value(ppr.find("w:pStyle", NS))
        defaults = (
            self.styles_root.find("w:docDefaults/w:rPrDefault/w:rPr", NS)
            if self.styles_root is not None
            else None
        )
        self._merge_rpr(defaults, "docDefaults/rPrDefault", fonts, sizes, unsupported)

        effective_p_style = p_style_id or self.default_styles["paragraph"]
        if table_style_id:
            for style_id, style in self._style_chain(
                table_style_id, f"tableStyle:{table_style_id}/basedOn"
            ):
                self._merge_rpr(
                    style.find("w:rPr", NS),
                    f"tableStyle:{style_id}/rPr",
                    fonts,
                    sizes,
                    unsupported,
                )
        if p_style_id and p_style_id not in self.styles:
            self._unknown("style_reference_unresolved", f"pStyle:{p_style_id}")
            effective_p_style = self.default_styles["paragraph"]
        if effective_p_style:
            for style_id, style in self._style_chain(
                effective_p_style, f"pStyle:{effective_p_style}/basedOn"
            ):
                self._merge_rpr(
                    style.find("w:rPr", NS),
                    f"pStyle:{style_id}/rPr",
                    fonts,
                    sizes,
                    unsupported,
                )

        actual_r_style = r_style_id or (
            _value(rpr.find("w:rStyle", NS)) if rpr is not None else None
        )
        if actual_r_style:
            for style_id, style in self._style_chain(
                actual_r_style, f"rStyle:{actual_r_style}/basedOn"
            ):
                self._merge_rpr(
                    style.find("w:rPr", NS),
                    f"rStyle:{style_id}/rPr",
                    fonts,
                    sizes,
                    unsupported,
                )
        self._merge_rpr(rpr, "direct/rPr", fonts, sizes, unsupported)
        return {
            "fonts": fonts,
            "sizes": sizes,
            "unsupported": dict(unsupported),
        }


def _new_stats() -> dict[str, Any]:
    return {
        "fonts": {family: collections.Counter() for family in FONT_FAMILIES},
        "font_themes": {family: collections.Counter() for family in FONT_FAMILIES},
        "font_sources": {family: collections.Counter() for family in FONT_FAMILIES},
        "sizes": {
            **{
                f"effective_{field}_{unit}": collections.Counter()
                for field in SIZE_FIELDS
                for unit in ("half_points", "points")
            },
            "effective_half_points": collections.Counter(),
            "effective_points": collections.Counter(),
        },
        "spacing": {field: collections.Counter() for field in SPACING_FIELDS},
        "indent": {field: collections.Counter() for field in INDENT_FIELDS},
        "cjk_eastAsia": collections.Counter(),
        "cjk_eastAsia_sources": collections.Counter(),
        "cjk_sizes": collections.Counter(),
        "indent_pairs": collections.Counter(),
        "firstLine_hanging_coexist": collections.Counter(),
    }


def _font_key(state: dict[str, Any] | None) -> str:
    if state is None:
        return "<unspecified>"
    resolved = state.get("resolved")
    if resolved:
        return str(resolved)
    theme = state.get("theme")
    if theme:
        return f"<unresolved-theme:{theme}>"
    return "<empty>"


def _source_kind(state: dict[str, Any] | None) -> str:
    if state is None:
        return "<unspecified>"
    return str(state.get("source", "<unknown>")).split(":", 1)[0]


def _has_cjk(text: str) -> bool:
    for char in text:
        code = ord(char)
        if (
            0x2E80 <= code <= 0x9FFF
            or 0xF900 <= code <= 0xFAFF
            or 0xFE30 <= code <= 0xFE4F
            or 0xFF00 <= code <= 0xFFEF
            or 0x20000 <= code <= 0x323AF
        ):
            return True
    return False


def _observe_fonts(stats: dict[str, Any], run: dict[str, Any], is_cjk: bool) -> None:
    for family in FONT_FAMILIES:
        state = run["fonts"].get(family)
        stats["fonts"][family][_font_key(state)] += 1
        stats["font_themes"][family][
            str(state.get("theme")) if state and state.get("theme") else "<none>"
        ] += 1
        stats["font_sources"][family][_source_kind(state)] += 1
        if is_cjk and family == "eastAsia":
            stats["cjk_eastAsia"][_font_key(state)] += 1
            stats["cjk_eastAsia_sources"][_source_kind(state)] += 1
    for field in SIZE_FIELDS:
        size = run["sizes"].get(field)
        size_value = size["value"] if size else "<unspecified>"
        stats["sizes"][f"effective_{field}_half_points"][size_value] += 1
        points = (
            str(size["points"])
            if size and size.get("points") is not None
            else "<unspecified>"
        )
        stats["sizes"][f"effective_{field}_points"][points] += 1
        if field == "sz":
            stats["sizes"]["effective_half_points"][size_value] += 1
            stats["sizes"]["effective_points"][points] += 1
            if is_cjk:
                stats["cjk_sizes"][size_value] += 1


def _observe_paragraph(stats: dict[str, Any], paragraph: dict[str, Any]) -> None:
    for group, stats_group, fields in (
        ("spacing", "spacing", SPACING_FIELDS),
        ("ind", "indent", INDENT_FIELDS),
    ):
        for field in fields:
            state = paragraph[group].get(field)
            stats[stats_group][field][state["value"] if state else "<unspecified>"] += 1
    first_line = paragraph["ind"].get("firstLine")
    first_line_chars = paragraph["ind"].get("firstLineChars")
    hanging = paragraph["ind"].get("hanging")
    if first_line and hanging:
        stats["firstLine_hanging_coexist"] += 1
    if first_line and first_line_chars:
        stats["indent_pairs"][(first_line["value"], first_line_chars["value"])] += 1


def analyze_document(
    document: etree._Element,
    styles_root: etree._Element | None = None,
    theme_root: etree._Element | None = None,
    package_parts: Iterable[str] = (),
) -> dict[str, Any]:
    """Aggregate effective values without retaining document text."""
    resolver = EffectiveStyles(styles_root, parse_theme(theme_root))
    stats = _new_stats()
    unsupported: collections.Counter[str] = collections.Counter()
    parts = set(package_parts)
    paragraphs = document.xpath(
        "//w:p[not(ancestor::w:del or ancestor::w:moveFrom)]", namespaces=NS
    )
    runs = document.xpath(
        "//w:r[not(ancestor::w:del or ancestor::w:moveFrom)]", namespaces=NS
    )
    runs_by_paragraph: dict[etree._Element, list[etree._Element]] = {}
    for run in runs:
        parents = run.xpath("ancestor::w:p[1]", namespaces=NS)
        if parents:
            runs_by_paragraph.setdefault(parents[0], []).append(run)

    text_runs = 0
    cjk_runs = 0
    for paragraph_node in paragraphs:
        ppr = paragraph_node.find("w:pPr", NS)
        p_style = _value(ppr.find("w:pStyle", NS)) if ppr is not None else None
        tables = paragraph_node.xpath("ancestor::w:tbl[1]", namespaces=NS)
        table_style = None
        if tables:
            table_style_node = tables[0].find("w:tblPr/w:tblStyle", NS)
            table_style = _value(table_style_node) or resolver.default_styles["table"]
        paragraph = resolver.resolve_paragraph(ppr, p_style, table_style)
        _observe_paragraph(stats, paragraph)
        unsupported.update(paragraph["unsupported"])

        for run_node in runs_by_paragraph.get(paragraph_node, []):
            text = "".join(run_node.xpath("./w:t/text()", namespaces=NS))
            if not text:
                continue
            text_runs += 1
            is_cjk = _has_cjk(text)
            cjk_runs += int(is_cjk)
            rpr = run_node.find("w:rPr", NS)
            run = resolver.resolve_run(
                rpr,
                ppr=ppr,
                p_style_id=p_style,
                table_style_id=table_style,
            )
            _observe_fonts(stats, run, is_cjk)
            unsupported.update(run["unsupported"])

    doc_grids = document.xpath("//w:sectPr/w:docGrid", namespaces=NS)
    if doc_grids:
        unsupported["doc_grid"] += len(doc_grids)
    if styles_root is not None:
        numbering_in_styles = styles_root.xpath("//w:pPr/w:numPr", namespaces=NS)
        if numbering_in_styles:
            unsupported["numbering_in_styles"] += len(numbering_in_styles)
        grid_flags = styles_root.xpath("//w:snapToGrid", namespaces=NS)
        enabled_grid_flags = [node for node in grid_flags if _on_off(node)]
        if enabled_grid_flags:
            unsupported["snap_to_grid_in_styles"] += len(enabled_grid_flags)
        conditional = styles_root.xpath("//w:tblStylePr", namespaces=NS)
        if conditional:
            unsupported["conditional_table_styles"] += len(conditional)
        linked = styles_root.xpath("//w:link", namespaces=NS)
        if linked:
            unsupported["linked_paragraph_character_styles"] += len(linked)
    if document.xpath("//w:txbxContent", namespaces=NS):
        unsupported["textboxes"] += len(
            document.xpath("//w:txbxContent", namespaces=NS)
        )
    fields = document.xpath("//w:instrText", namespaces=NS)
    if fields:
        unsupported["field_caches"] += len(fields)
    header_footer_parts = [
        name
        for name in parts
        if name.startswith(("word/header", "word/footer")) and name.endswith(".xml")
    ]
    if header_footer_parts:
        unsupported["header_footer_parts"] += len(header_footer_parts)
    other_themes = [
        name
        for name in parts
        if name.startswith("word/theme/")
        and name.endswith(".xml")
        and name != "word/theme/theme1.xml"
    ]
    if other_themes:
        unsupported["non_theme1_parts"] += len(other_themes)
    for prefix, code in (
        ("word/footnotes", "footnotes"),
        ("word/endnotes", "endnotes"),
        ("word/comments", "comments"),
    ):
        if any(name.startswith(prefix) and name.endswith(".xml") for name in parts):
            unsupported[code] += 1
    deleted = len(document.xpath("//w:del//w:r|//w:moveFrom//w:r", namespaces=NS))
    if deleted:
        unsupported["excluded_deleted_or_moveFrom_runs"] += deleted

    return {
        "status": "scanned",
        "paragraphs": len(paragraphs),
        "text_runs": text_runs,
        "cjk_text_runs": cjk_runs,
        "theme_fonts": parse_theme(theme_root),
        "distributions": stats,
        "inferred_default_styles": resolver.inferred_default_styles,
        "findings": resolver.findings,
        "unknowns": resolver.unknowns,
        "unsupported": dict(sorted(unsupported.items())),
    }


def _finalize_stats(stats: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for section in (
        "fonts",
        "font_themes",
        "font_sources",
        "sizes",
        "spacing",
        "indent",
    ):
        result[section] = {
            field: dict(sorted(counter.items()))
            for field, counter in stats[section].items()
        }
    result["cjk_eastAsia"] = dict(sorted(stats["cjk_eastAsia"].items()))
    result["cjk_eastAsia_sources"] = dict(sorted(stats["cjk_eastAsia_sources"].items()))
    result["cjk_sizes"] = dict(sorted(stats["cjk_sizes"].items()))
    pairs = [
        {"firstLine": first, "firstLineChars": chars, "count": count}
        for (first, chars), count in stats["indent_pairs"].items()
    ]
    result["firstLine_hanging_coexist_paragraphs"] = sum(
        stats["firstLine_hanging_coexist"].values()
    )
    result["firstLine_firstLineChars_pairs"] = sorted(
        pairs,
        key=lambda item: (-item["count"], item["firstLine"], item["firstLineChars"]),
    )
    return result


def _merge_stats(target: dict[str, Any], source: dict[str, Any]) -> None:
    for section in (
        "fonts",
        "font_themes",
        "font_sources",
        "sizes",
        "spacing",
        "indent",
    ):
        for field, counter in source[section].items():
            target[section][field].update(counter)
    target["cjk_eastAsia"].update(source["cjk_eastAsia"])
    target["cjk_eastAsia_sources"].update(source["cjk_eastAsia_sources"])
    target["cjk_sizes"].update(source["cjk_sizes"])
    target["indent_pairs"].update(source["indent_pairs"])
    target["firstLine_hanging_coexist"].update(source["firstLine_hanging_coexist"])


def audit_bytes(data: bytes) -> dict[str, Any]:
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        bad = archive.testzip()
        if bad:
            raise ValueError(f"corrupt zip member: {bad}")
        names = set(archive.namelist())
        document = etree.fromstring(archive.read("word/document.xml"), parser)
        styles = (
            etree.fromstring(archive.read("word/styles.xml"), parser)
            if "word/styles.xml" in names
            else None
        )
        theme_name = "word/theme/theme1.xml"
        theme = (
            etree.fromstring(archive.read(theme_name), parser)
            if theme_name in names
            else None
        )
        return analyze_document(document, styles, theme, names)


def _audit_path_with_stats(
    path: Path, root: Path
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    data = path.read_bytes()
    record: dict[str, Any] = {
        "path": path.relative_to(root).as_posix(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
    }
    try:
        result = audit_bytes(data)
        stats = result.pop("distributions")
        record.update(result)
        record["distributions"] = _finalize_stats(stats)
        return record, stats
    except Exception as exc:
        record.update(
            {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "inferred_default_styles": {},
                "findings": [],
                "unknowns": [],
                "unsupported": {},
            }
        )
        return record, None


def audit_path(path: Path, root: Path) -> dict[str, Any]:
    record, _ = _audit_path_with_stats(path, root)
    return record


def _production_docx_files(root: Path) -> list[Path]:
    """Match audit_document_assets.py production discovery and class=other."""
    files = sorted(
        path
        for path in root.rglob("*.docx")
        if ".venv" not in path.parts
        and "node_modules" not in path.parts
        and ".git" not in path.parts
        and not path.relative_to(root).parts[0].startswith(".tmp-")
    )
    selected: list[Path] = []
    for path in files:
        parts = path.relative_to(root).parts
        in_prismclaw = parts[:2] == ("backend", ".prismclaw")
        is_central = in_prismclaw and len(parts) >= 3 and parts[2] == "legal-templates"
        is_expert = in_prismclaw and len(parts) >= 4 and parts[2] == "experts"
        is_other_prismclaw = in_prismclaw and not (is_central or is_expert)
        is_test = "tests" in parts or "test-data" in parts
        is_temporary = parts[0].startswith(".tmp-") or parts[0] == "tmp"
        if not (
            is_central or is_expert or is_other_prismclaw or is_test or is_temporary
        ):
            selected.append(path)
    return selected


def _cohort_from_manifest(
    root: Path, manifest: Path, asset_class: str
) -> tuple[list[Path], dict[str, str], dict[str, Any]]:
    manifest_bytes = manifest.read_bytes()
    payload = json.loads(manifest_bytes)
    listed = {
        item["path"]: item.get("sha256")
        for item in payload.get("files", [])
        if item.get("asset_class") == asset_class
    }
    missing = [path for path in listed if not (root / path).is_file()]
    if missing:
        raise FileNotFoundError(f"{asset_class} files missing: {missing[:5]}")
    metadata = {
        "selection": f"asset_class={asset_class} from prior production structure manifest",
        "manifest": manifest.resolve().relative_to(root).as_posix(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "listed_files": len(listed),
        "missing_files": missing,
    }
    return [root / path for path in sorted(listed)], listed, metadata


def build_report(
    root: Path,
    cohorts: Iterable[str],
    baseline_manifest: Path | None = None,
) -> dict[str, Any]:
    selected_cohorts = list(cohorts)
    baselines: dict[str, dict[str, str]] = {"central": {}, "other": {}}
    metadata_by_cohort: dict[str, dict[str, Any]] = {
        "central": {
            "selection": "current backend/.prismclaw/legal-templates/**/*.docx"
        },
        "other": {
            "selection": "current filesystem discovery excluding test/expert/central/temporary assets"
        },
    }
    other_paths = _production_docx_files(root)
    central_paths = sorted(
        (root / "backend/.prismclaw/legal-templates").rglob("*.docx")
    )
    if baseline_manifest is not None:
        for cohort, asset_class in (
            ("central", "central-legal-template"),
            ("other", "other"),
        ):
            paths, hashes, metadata = _cohort_from_manifest(
                root, baseline_manifest, asset_class
            )
            if cohort == "central":
                central_paths = paths
            else:
                other_paths = paths
            baselines[cohort] = hashes
            metadata_by_cohort[cohort] = metadata
    cohort_paths: dict[str, list[Path]] = {
        "central": central_paths,
        "other": other_paths,
    }
    output_cohorts: dict[str, Any] = {}
    for name in selected_cohorts:
        paths = cohort_paths[name]
        audited = [_audit_path_with_stats(path, root) for path in paths]
        records = [record for record, _ in audited]
        aggregate = _new_stats()
        unsupported: collections.Counter[str] = collections.Counter()
        finding_counts: collections.Counter[str] = collections.Counter()
        unknown_counts: collections.Counter[str] = collections.Counter()
        statuses: collections.Counter[str] = collections.Counter()
        files_with_findings = 0
        files_with_unknowns = 0
        inferred_default_counts: collections.Counter[str] = collections.Counter()
        hash_changed: int | None = 0 if baselines[name] else None
        paragraphs = text_runs = cjk_runs = 0
        for record, stats in audited:
            statuses[record["status"]] += 1
            baseline_hash = baselines[name].get(record["path"])
            if baseline_hash:
                matches = baseline_hash == record["sha256"]
                record["sha256_matches_prior_scan"] = matches
                if hash_changed is not None:
                    hash_changed += int(not matches)
            if stats is None:
                continue
            _merge_stats(aggregate, stats)
            unsupported.update(record["unsupported"])
            for style_type in record["inferred_default_styles"]:
                inferred_default_counts[style_type] += 1
            paragraphs += record["paragraphs"]
            text_runs += record["text_runs"]
            cjk_runs += record["cjk_text_runs"]
            if record["findings"]:
                files_with_findings += 1
            if record["unknowns"]:
                files_with_unknowns += 1
            for finding in record["findings"]:
                finding_counts[finding["code"]] += 1
            for unknown in record["unknowns"]:
                unknown_counts[unknown["code"]] += 1
        output_cohorts[name] = {
            "selection": metadata_by_cohort[name],
            "files_total": len(paths),
            "statuses": dict(statuses),
            "unique_sha256": len({r["sha256"] for r in records}),
            "sha256_changed_since_prior_scan": hash_changed,
            "paragraphs": paragraphs,
            "text_runs": text_runs,
            "cjk_text_runs": cjk_runs,
            "files_with_findings": files_with_findings,
            "finding_counts": dict(sorted(finding_counts.items())),
            "files_with_unknowns": files_with_unknowns,
            "unknown_counts": dict(sorted(unknown_counts.items())),
            "files_with_inferred_default_style": dict(
                sorted(inferred_default_counts.items())
            ),
            "p0_findings": sum(
                finding.get("p0") is True
                for record in records
                for finding in record["findings"]
            ),
            "unsupported_counts": dict(sorted(unsupported.items())),
            "distributions": _finalize_stats(aggregate),
            "files": records,
        }
    total_files = sum(item["files_total"] for item in output_cohorts.values())
    total_findings = sum(
        sum(item["finding_counts"].values()) for item in output_cohorts.values()
    )
    total_p0 = sum(item["p0_findings"] for item in output_cohorts.values())
    return {
        "schema": "docx-effective-styles/v1",
        "scope": {
            "cohorts": selected_cohorts,
            "paragraph_denominator": "current w:p elements, including textbox paragraphs, excluding del/moveFrom ancestors",
            "run_denominator": "runs with direct w:t text; CJK subset uses Unicode ranges including CJK punctuation/fullwidth forms",
            "other_cohort_note": "The other cohort includes research/archive/discussion material; it is not proof of active production use. Later synthetic audit samples are excluded when the prior production manifest is supplied.",
            "value_semantics": "Raw OOXML values are retained; firstLineChars and firstLine are both preserved without conversion. Missing or unresolved fonts are unknowns, not defects. Differences are distributions, not violations.",
            "finding_semantics": "Only basedOn cycles are rule conflicts. firstLine/hanging coexistence is an unsupported geometry observation because OOXML supplies precedence/ignore behavior. Unresolved style/theme references are unknowns, not proven defects. No visual P0/P1 severity is inferred from structure.",
            "count_semantics": "unknown_counts are deduplicated per file/code/source; unsupported_counts mix per-paragraph/run cascade encounters with style-definition/part counts and are not defect counts. inferred Normal/TableNormal fallbacks are used only when no w:default flag exists and are labelled per file.",
            "unsupported_features": UNSUPPORTED_FEATURES,
        },
        "summary": {
            "files_total": total_files,
            "rule_conflict_findings": total_findings,
            "p0_findings": total_p0,
            "cohorts": {
                name: {
                    "files_total": item["files_total"],
                    "statuses": item["statuses"],
                    "text_runs": item["text_runs"],
                    "cjk_text_runs": item["cjk_text_runs"],
                    "finding_counts": item["finding_counts"],
                    "unknown_counts": item["unknown_counts"],
                    "sha256_changed_since_prior_scan": item[
                        "sha256_changed_since_prior_scan"
                    ],
                }
                for name, item in output_cohorts.items()
            },
        },
        "cohorts": output_cohorts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--baseline-manifest",
        type=Path,
        help="Prior production structure JSON; select central/other paths and compare hashes.",
    )
    parser.add_argument(
        "--cohort",
        action="append",
        choices=("central", "other"),
        dest="cohorts",
        help="Repeat to include both; defaults to central and other.",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    cohorts = args.cohorts or ["central", "other"]
    baseline_manifest = args.baseline_manifest
    if baseline_manifest is not None and not baseline_manifest.is_absolute():
        baseline_manifest = (Path.cwd() / baseline_manifest).resolve()
    report = build_report(root, cohorts, baseline_manifest)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2, sort_keys=True))
    return 1 if any("error" in c["statuses"] for c in report["cohorts"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
