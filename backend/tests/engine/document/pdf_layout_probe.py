#!/usr/bin/env python3
"""Independent, synthetic-only PDF geometry and annotation probe.

The oracle deliberately uses PDF default user space (bottom-left origin, raw
MediaBox/CropBox coordinates) for /Rect, /QuadPoints and PDFium character
boxes.  It never converts PDFium coordinates to top-left UI coordinates and
then compares them with pypdf values.  Page /Rotate is applied only by the
separate visual-transform helper.

This tool reports structural/geometry risks.  It does not render or review
pixels, and a missing ToUnicode entry is treated as copy/search risk only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import math
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Highlight, Popup
from pypdf.generic import (
    ArrayObject,
    FloatObject,
    NameObject,
    NumberObject,
    RectangleObject,
    TextStringObject,
)

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUTPUT = ROOT / ".trae/specs/document-layout-audit/evidence/pdf-probe.json"
PT_PER_MM = 72.0 / 25.4
A4 = (210.0 * PT_PER_MM, 297.0 * PT_PER_MM)
GEOMETRY_TOLERANCE = 0.75


def _numbers(value: Any, length: int | None = None) -> list[float] | None:
    try:
        if value is None or (length is not None and len(value) != length):
            return None
        result = [float(item) for item in value]
    except (TypeError, ValueError, OverflowError):
        return None
    return result if all(math.isfinite(item) for item in result) else None


def _box(value: Any) -> tuple[float, float, float, float] | None:
    numbers = _numbers(value, 4)
    if numbers is None:
        return None
    x0, y0, x1, y1 = numbers
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _overflows(
    rect: tuple[float, float, float, float],
    container: tuple[float, float, float, float],
    tolerance: float = GEOMETRY_TOLERANCE,
) -> dict[str, float] | None:
    left, bottom, right, top = rect
    cl, cb, cr, ct = container
    amounts = {
        "left": max(0.0, cl - left),
        "bottom": max(0.0, cb - bottom),
        "right": max(0.0, right - cr),
        "top": max(0.0, top - ct),
    }
    amounts = {
        side: round(value, 4) for side, value in amounts.items() if value > tolerance
    }
    return amounts or None


def _ref_key(value: Any) -> str | None:
    ref = (
        value if hasattr(value, "idnum") else getattr(value, "indirect_reference", None)
    )
    if ref is None or not hasattr(ref, "idnum"):
        return None
    return f"{ref.idnum}:{ref.generation}"


def _text(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(value)
    except Exception:  # pragma: no cover - malformed PDF objects
        return "<unprintable>"


def _canonical(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _canonical(item) for key, item in sorted(value.items(), key=str)
        }
    if isinstance(value, (list, tuple, ArrayObject)):
        return [_canonical(item) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 4)
    return _text(value)


def _write(writer: PdfWriter) -> bytes:
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def base_pdf(text: str = "TARGET", x: float = 72.0, y: float = 700.0) -> bytes:
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4, invariant=1)
    pdf.setTitle("Synthetic layout probe")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(x, y, text)
    pdf.save()
    return output.getvalue()


def modified_pdf(
    source: bytes,
    *,
    rotation: int = 0,
    crop: tuple[float, float, float, float] | None = None,
    media: tuple[float, float, float, float] | None = None,
) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    page = writer.pages[0]
    if media is not None:
        page.mediabox = RectangleObject(media)
    if crop is not None:
        page.cropbox = RectangleObject(crop)
    if rotation:
        page.rotate(rotation)
    return _write(writer)


def add_annotation(
    source: bytes,
    *,
    rect: tuple[float, float, float, float] = (72.0, 700.0, 125.0, 714.0),
    quad: list[float] | None = None,
    nm: str = "probe-annot",
    subtype: str = "/Highlight",
    flags: int | None = 4,
    popup: bool = True,
    corrupt_quad_rect: bool = False,
) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    quad_points = quad
    if quad_points is None:
        x0, y0, x1, y1 = rect
        quad_points = [x0, y1, x1, y1, x0, y0, x1, y0]
    annot = Highlight(
        rect=rect,
        quad_points=ArrayObject([FloatObject(value) for value in quad_points]),
        printing=bool(flags is not None and flags & 4),
    )
    annot[NameObject("/Type")] = NameObject("/Annot")
    annot[NameObject("/NM")] = TextStringObject(nm)
    annot[NameObject("/Contents")] = TextStringObject(f"synthetic {nm}")
    if flags is not None:
        annot[NameObject("/F")] = NumberObject(flags)
    if subtype != "/Highlight":
        annot[NameObject("/Subtype")] = NameObject(subtype)
    reference = writer.add_annotation(page_number=0, annotation=annot)
    if popup:
        px0, py0, px1, py1 = rect
        popup_rect = (px0, max(0.0, py0 - 30), min(px0 + 80.0, A4[0]), py0)
        if popup_rect[3] <= popup_rect[1]:
            popup_rect = (px0, py1, px0 + 80.0, py1 + 30)
        popup_ref = writer.add_annotation(
            page_number=0,
            annotation=Popup(rect=popup_rect, parent=reference, open=False),
        )
        popup_obj = popup_ref.get_object()
        popup_obj[NameObject("/F")] = NumberObject(4)
        popup_obj[NameObject("/Contents")] = TextStringObject(f"popup {nm}")
    if corrupt_quad_rect:
        # Keep /QuadPoints untouched while making /Rect inconsistent with it.
        annot[NameObject("/Rect")] = RectangleObject(
            (rect[0], rect[1], rect[0] + 2, rect[1] + 2)
        )
    return _write(writer)


def alter_annotation(
    source: bytes,
    nm: str,
    *,
    remove: tuple[str, ...] = (),
    values: dict[str, Any] | None = None,
) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    changed = 0
    for page in writer.pages:
        for entry in page.get("/Annots", []):
            annot = entry.get_object()
            if _text(annot.get("/NM")) != nm:
                continue
            changed += 1
            for key in remove:
                if key in annot:
                    del annot[NameObject(key)]
            for key, value in (values or {}).items():
                if isinstance(value, str):
                    value = TextStringObject(value)
                elif isinstance(value, (int, float)):
                    value = NumberObject(value)
                elif isinstance(value, (list, tuple)):
                    value = ArrayObject([FloatObject(item) for item in value])
                annot[NameObject(key)] = value
    if not changed:
        raise RuntimeError(f"annotation /NM not found: {nm}")
    return _write(writer)


def corrupt_popup_parent(source: bytes, nm: str, wrong_parent_nm: str) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    target_ref = None
    popup = None
    for page in writer.pages:
        for entry in page.get("/Annots", []):
            annot = entry.get_object()
            if _text(annot.get("/NM")) == wrong_parent_nm:
                target_ref = entry
            if _text(annot.get("/NM")) == nm:
                popup = annot.get("/Popup")
    if target_ref is None or popup is None:
        raise RuntimeError("annotation or popup parent mutation target not found")
    popup.get_object()[NameObject("/Parent")] = target_ref
    return _write(writer)


def remove_annotation(source: bytes, nm: str) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    for page in writer.pages:
        entries = page.get("/Annots", [])
        kept = []
        for entry in entries:
            annot = entry.get_object()
            if _text(annot.get("/NM")) != nm:
                kept.append(entry)
        if kept:
            page[NameObject("/Annots")] = ArrayObject(kept)
        elif "/Annots" in page:
            del page[NameObject("/Annots")]
    return _write(writer)


def remove_tounicode(source: bytes) -> bytes:
    reader = PdfReader(io.BytesIO(source))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    removed = 0
    for page in writer.pages:
        resources = page.get("/Resources")
        resources = resources.get_object() if resources is not None else {}
        fonts = resources.get("/Font")
        fonts = fonts.get_object() if fonts is not None else {}
        for reference in fonts.values():
            font = reference.get_object()
            if "/ToUnicode" in font:
                del font[NameObject("/ToUnicode")]
                removed += 1
    if not removed:
        raise RuntimeError("synthetic embedded font had no removable /ToUnicode")
    return _write(writer)


def embedded_font_pdf() -> bytes:
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    font_path = Path(
        importlib.metadata.distribution("reportlab").locate_file(
            "reportlab/fonts/Vera.ttf"
        )
    )
    if not font_path.is_file():
        raise RuntimeError(f"Vera.ttf unavailable: {font_path}")
    font_name = "ProbeVera"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    output = io.BytesIO()
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(output, pagesize=A4, invariant=1)
    pdf.setFont(font_name, 12)
    pdf.drawString(72, 700, "FONT COPY RISK")
    pdf.save()
    return output.getvalue()


def _annotation_record(entry: Any, page_index: int, order: int) -> dict[str, Any]:
    obj = entry.get_object()
    rect = _box(obj.get("/Rect"))
    quad = _numbers(obj.get("/QuadPoints"))
    flags = obj.get("/F")
    try:
        flags_value = int(flags) if flags is not None else None
    except (TypeError, ValueError):
        flags_value = None
    popup = obj.get("/Popup")
    parent = obj.get("/Parent")
    record = {
        "page": page_index,
        "order": order,
        "ref": _ref_key(entry) or _ref_key(obj),
        "subtype": _text(obj.get("/Subtype")),
        "nm": _text(obj.get("/NM")),
        "type": _text(obj.get("/Type")),
        "rect": list(rect) if rect else _numbers(obj.get("/Rect"), 4),
        "rect_valid": rect is not None,
        "quad_points": quad,
        "flags": flags_value,
        "flags_raw": _text(flags),
        "printable": bool(flags_value is not None and flags_value & 4),
        "has_contents": obj.get("/Contents") is not None,
        "popup_ref": _ref_key(popup),
        "parent_ref": _ref_key(parent),
        "fingerprint": "",
    }
    core = {
        key: _canonical(obj.get(key))
        for key in (
            "/Subtype",
            "/NM",
            "/Rect",
            "/QuadPoints",
            "/Contents",
            "/F",
            "/T",
            "/Subj",
            "/CA",
        )
    }
    core["page"] = page_index
    core["has_popup"] = popup is not None
    core["parent_nm"] = None
    if parent is not None:
        try:
            core["parent_nm"] = _text(parent.get_object().get("/NM"))
        except Exception:
            core["parent_nm"] = "<unreadable>"
    record["fingerprint"] = hashlib.sha256(
        json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:20]
    return record


def annotation_snapshot(data: bytes) -> list[dict[str, Any]]:
    reader = PdfReader(io.BytesIO(data), strict=False)
    records: list[dict[str, Any]] = []
    for page_index, page in enumerate(reader.pages):
        for order, entry in enumerate(page.get("/Annots", [])):
            records.append(_annotation_record(entry, page_index, order))
    return records


def document_preservation_facts(data: bytes) -> dict[str, Any]:
    reader = PdfReader(io.BytesIO(data), strict=False)
    pages = []
    for page in reader.pages:
        contents = page.get_contents()
        content = contents.get_data() if contents is not None else b""
        pages.append(
            {
                "mediabox": _numbers(page.mediabox, 4),
                "cropbox": _numbers(page.cropbox, 4),
                "rotation": int(page.rotation or 0),
                "content_sha256": hashlib.sha256(content).hexdigest(),
            }
        )
    root = reader.trailer["/Root"].get_object()
    catalog = {
        "lang": _text(root.get("/Lang")),
        "has_acroform": "/AcroForm" in root,
        "has_metadata": "/Metadata" in root,
        "has_struct_tree": "/StructTreeRoot" in root,
        "has_outlines": "/Outlines" in root,
    }
    return {"page_count": len(pages), "pages": pages, "catalog": catalog}


def diff_annotations(before: bytes, after: bytes) -> dict[str, Any]:
    """Match by /NM first, then stable semantic fingerprint and occurrence.

    Object numbers are not identity: pypdf may renumber cloned objects.  This
    is an annotation-level diff, not a proof that every PDF object is intact.
    """
    old = annotation_snapshot(before)
    new = annotation_snapshot(after)

    def key(record: dict[str, Any]) -> tuple[Any, ...]:
        if record["nm"]:
            return record["page"], "nm", record["nm"]
        return record["page"], "fingerprint", record["fingerprint"]

    remaining: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for record in new:
        remaining.setdefault(key(record), []).append(record)
    matched_new: set[int] = set()
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    unchanged = 0
    for old_record in old:
        candidates = remaining.get(key(old_record), [])
        match = candidates.pop(0) if candidates else None
        if match is None:
            removed.append(
                {k: old_record[k] for k in ("page", "nm", "subtype", "rect")}
            )
        elif match["fingerprint"] != old_record["fingerprint"]:
            modified.append(
                {
                    "page": old_record["page"],
                    "nm": old_record["nm"],
                    "before_rect": old_record["rect"],
                    "after_rect": match["rect"],
                }
            )
        else:
            unchanged += 1
        if match is not None:
            matched_new.add(id(match))
    added = [
        {"page": record["page"], "nm": record["nm"], "subtype": record["subtype"]}
        for record in new
        if id(record) not in matched_new
    ]
    return {
        "before_count": len(old),
        "after_count": len(new),
        "unchanged_existing": unchanged,
        "added": added,
        "removed_or_unmatched_existing": removed,
        "modified_existing": modified,
        "existing_preserved": not removed and not modified,
        "identity_scope": "page + /NM, else semantic fingerprint; not all PDF objects",
    }


def _font_facts(page: Any) -> list[dict[str, Any]]:
    resources = page.get("/Resources")
    resources = resources.get_object() if resources is not None else {}
    fonts = resources.get("/Font")
    fonts = fonts.get_object() if fonts is not None else {}
    facts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name, reference in fonts.items():
        font = reference.get_object()
        ref_key = _ref_key(reference) or _ref_key(font) or str(name)
        if ref_key in seen:
            continue
        seen.add(ref_key)
        descendants = font.get("/DescendantFonts", [])
        descriptors = []
        if font.get("/FontDescriptor") is not None:
            descriptors.append(font["/FontDescriptor"].get_object())
        for descendant_ref in descendants:
            descendant = descendant_ref.get_object()
            if descendant.get("/FontDescriptor") is not None:
                descriptors.append(descendant["/FontDescriptor"].get_object())
        embedded = any(
            descriptor.get(key) is not None
            for descriptor in descriptors
            for key in ("/FontFile", "/FontFile2", "/FontFile3")
        )
        facts.append(
            {
                "resource": _text(name),
                "subtype": _text(font.get("/Subtype")),
                "base_font": _text(font.get("/BaseFont")),
                "embedded": embedded,
                "has_tounicode": "/ToUnicode" in font,
            }
        )
    return facts


def _add_finding(
    findings: list[dict[str, Any]],
    code: str,
    severity: str,
    page: int | None,
    message: str,
    **details: Any,
) -> None:
    finding = {"code": code, "severity": severity, "page": page, "message": message}
    finding.update(details)
    findings.append(finding)


def visual_rect(
    rect: tuple[float, float, float, float],
    crop: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float, float, float]:
    """Map raw user-space corners to a top-left-origin visual box.

    The returned coordinates have a top-left origin and y grows downward.
    This helper is used only for rotation/corner oracles, never for comparing
    annotation /Rect with PDFium boxes.
    """
    left, bottom, right, top = crop
    width = right - left
    height = top - bottom
    points = []
    angle = rotation % 360
    for x, y in (
        (rect[0], rect[1]),
        (rect[2], rect[1]),
        (rect[2], rect[3]),
        (rect[0], rect[3]),
    ):
        u, v = x - left, y - bottom
        if angle == 0:
            screen_x, screen_y = u, height - v
        elif angle == 90:
            # PDF /Rotate=90 is clockwise: raw bottom-left becomes visual top-left.
            screen_x, screen_y = v, u
        elif angle == 180:
            screen_x, screen_y = width - u, v
        elif angle == 270:
            screen_x, screen_y = height - v, width - u
        else:
            raise ValueError("rotation must be a multiple of 90")
        points.append((screen_x, screen_y))
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def scan_pdf(
    data: bytes,
    *,
    marker: dict[str, Any] | None = None,
    max_text_chars: int = 20_000,
) -> dict[str, Any]:
    """Return page/annotation/font facts and deterministic findings."""
    result: dict[str, Any] = {
        "status": "scanned",
        "page_count": 0,
        "pages": [],
        "annotations": [],
        "fonts": [],
        "findings": [],
        "calibration": None,
        "unsupported": [],
    }
    findings = result["findings"]
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            _add_finding(
                findings,
                "pdf_encrypted",
                "unsupported",
                None,
                "encrypted PDF not probed",
            )
            result["status"] = "unsupported"
            return result
    except Exception as exc:
        result["status"] = "error"
        _add_finding(findings, "pdf_unreadable", "error", None, type(exc).__name__)
        return result

    try:
        import pypdfium2 as pdfium

        document = pdfium.PdfDocument(data)
    except Exception as exc:
        document = None
        result["unsupported"].append(f"PDFium unavailable: {type(exc).__name__}")

    nm_locations: dict[str, list[tuple[int, int]]] = {}
    try:
        result["page_count"] = len(reader.pages)
        for page_index, page in enumerate(reader.pages):
            media = _box(page.mediabox)
            crop = _box(page.cropbox)
            raw_rotation = page.get("/Rotate", 0)
            try:
                rotation = int(raw_rotation or 0)
            except (TypeError, ValueError):
                rotation = 0
                _add_finding(
                    findings,
                    "rotation_invalid",
                    "error",
                    page_index,
                    "non-integer /Rotate",
                )
            if rotation % 90:
                _add_finding(
                    findings,
                    "rotation_unsupported",
                    "warning",
                    page_index,
                    "rotation is not a multiple of 90",
                    rotation=rotation,
                )
            rotation_raw = rotation
            rotation %= 360
            if media is None:
                _add_finding(
                    findings,
                    "mediabox_invalid",
                    "error",
                    page_index,
                    "invalid MediaBox",
                )
            if crop is None:
                _add_finding(
                    findings, "cropbox_invalid", "error", page_index, "invalid CropBox"
                )
            if media and crop and _overflows(crop, media):
                _add_finding(
                    findings,
                    "crop_outside_media",
                    "warning",
                    page_index,
                    "CropBox extends beyond MediaBox",
                    amounts=_overflows(crop, media),
                )
            page_facts: dict[str, Any] = {
                "page": page_index,
                "mediabox": list(media) if media else None,
                "cropbox": list(crop) if crop else None,
                "has_explicit_cropbox": "/CropBox" in page,
                "boxes_differ": bool(
                    media
                    and crop
                    and any(
                        abs(a - b) > GEOMETRY_TOLERANCE
                        for a, b in zip(media, crop, strict=True)
                    )
                ),
                "rotation": rotation,
                "rotation_raw": rotation_raw,
                "text_chars": 0,
                "text_outside_crop": None,
                "text_outside_media": None,
                "pdfium": None,
            }

            fonts = _font_facts(page)
            result["fonts"].extend(fonts)
            for font in fonts:
                if font["embedded"] and not font["has_tounicode"]:
                    _add_finding(
                        findings,
                        "tounicode_missing",
                        "warning",
                        page_index,
                        "embedded font lacks ToUnicode; copy/search risk, not visual garbling",
                        resource=font["resource"],
                        base_font=font["base_font"],
                    )

            entries = list(page.get("/Annots", []))
            for order, entry in enumerate(entries):
                record = _annotation_record(entry, page_index, order)
                result["annotations"].append(record)
                nm = record["nm"]
                if nm:
                    nm_locations.setdefault(nm, []).append((page_index, order))
                rect_values = record["rect"]
                rect = _box(rect_values)
                if not record["rect_valid"] or rect is None:
                    _add_finding(
                        findings,
                        "annotation_rect_invalid",
                        "error",
                        page_index,
                        "invalid or non-positive /Rect",
                        nm=nm,
                        order=order,
                    )
                elif crop and (outside := _overflows(rect, crop)):
                    _add_finding(
                        findings,
                        "annotation_outside_crop",
                        "error",
                        page_index,
                        "annotation /Rect exceeds raw CropBox",
                        nm=nm,
                        amounts=outside,
                    )
                if rect and media and (outside := _overflows(rect, media)):
                    _add_finding(
                        findings,
                        "annotation_outside_media",
                        "error",
                        page_index,
                        "annotation /Rect exceeds raw MediaBox",
                        nm=nm,
                        amounts=outside,
                    )
                quads = record["quad_points"]
                if quads is not None:
                    if len(quads) % 8:
                        _add_finding(
                            findings,
                            "quadpoints_invalid_length",
                            "error",
                            page_index,
                            "/QuadPoints length is not a multiple of 8",
                            nm=nm,
                            length=len(quads),
                        )
                    elif rect:
                        for quad_index in range(0, len(quads), 8):
                            points = quads[quad_index : quad_index + 8]
                            for px, py in zip(points[0::2], points[1::2], strict=True):
                                if not (
                                    rect[0] - 1.0 <= px <= rect[2] + 1.0
                                    and rect[1] - 1.0 <= py <= rect[3] + 1.0
                                ):
                                    _add_finding(
                                        findings,
                                        "quad_outside_rect",
                                        "error",
                                        page_index,
                                        "QuadPoints point lies outside /Rect",
                                        nm=nm,
                                        quad_index=quad_index // 8,
                                    )
                                    break
                            if crop:
                                quad_rect = (
                                    min(points[0::2]),
                                    min(points[1::2]),
                                    max(points[0::2]),
                                    max(points[1::2]),
                                )
                                if _overflows(quad_rect, crop):
                                    _add_finding(
                                        findings,
                                        "quad_outside_crop",
                                        "warning",
                                        page_index,
                                        "QuadPoints exceeds raw CropBox",
                                        nm=nm,
                                        quad_index=quad_index // 8,
                                    )
                if record["flags_raw"] is not None and record["flags"] is None:
                    _add_finding(
                        findings,
                        "annotation_flags_invalid",
                        "error",
                        page_index,
                        "/F is not an integer",
                        nm=nm,
                        raw=record["flags_raw"],
                    )
                obj = entry.get_object()
                popup_ref = record["popup_ref"]
                if popup_ref:
                    try:
                        popup = obj["/Popup"].get_object()
                        parent_ref = _ref_key(popup.get("/Parent")) or _ref_key(
                            popup.get("/Parent").get_object()
                        )
                        own_ref = record["ref"]
                        if parent_ref != own_ref:
                            _add_finding(
                                findings,
                                "popup_parent_mismatch",
                                "error",
                                page_index,
                                "/Popup /Parent does not point to this annotation",
                                nm=nm,
                                expected=own_ref,
                                actual=parent_ref,
                            )
                    except Exception:
                        _add_finding(
                            findings,
                            "popup_invalid",
                            "error",
                            page_index,
                            "/Popup cannot be resolved",
                            nm=nm,
                        )
                if record["subtype"] == "/Popup" and not record["parent_ref"]:
                    _add_finding(
                        findings,
                        "popup_parent_missing",
                        "warning",
                        page_index,
                        "popup has no /Parent link",
                        nm=nm,
                    )

            if document is not None and page_index < len(document):
                pdfium_page = document[page_index]
                try:
                    pdfium_crop = tuple(float(v) for v in pdfium_page.get_cropbox())
                    pdfium_media = tuple(float(v) for v in pdfium_page.get_mediabox())
                    pdfium_rotation = int(pdfium_page.get_rotation()) % 360
                    page_facts["pdfium"] = {
                        "cropbox": list(pdfium_crop),
                        "mediabox": list(pdfium_media),
                        "rotation": pdfium_rotation,
                        "size": [float(v) for v in pdfium_page.get_size()],
                    }
                    if crop and any(
                        abs(a - b) > 1.0 for a, b in zip(crop, pdfium_crop, strict=True)
                    ):
                        _add_finding(
                            findings,
                            "pdfium_pypdf_box_disagree",
                            "warning",
                            page_index,
                            "PDFium and pypdf CropBox values differ by >1pt",
                            pypdf=list(crop),
                            pdfium=list(pdfium_crop),
                        )
                    if pdfium_rotation != rotation % 360:
                        _add_finding(
                            findings,
                            "pdfium_pypdf_rotation_disagree",
                            "warning",
                            page_index,
                            "PDFium and pypdf /Rotate differ",
                            pypdf=rotation,
                            pdfium=pdfium_rotation,
                        )
                    textpage = pdfium_page.get_textpage()
                    count = min(textpage.count_chars(), max_text_chars)
                    page_facts["text_chars"] = textpage.count_chars()
                    if textpage.count_chars() > max_text_chars:
                        result["unsupported"].append(
                            f"page {page_index}: text scan truncated at {max_text_chars} chars"
                        )
                    outside_crop: list[tuple[float, float, float, float]] = []
                    outside_media: list[tuple[float, float, float, float]] = []
                    for char_index in range(count):
                        char_box = _box(textpage.get_charbox(char_index))
                        if char_box is None or char_box[2] - char_box[0] < 0.05:
                            continue
                        if crop and _overflows(char_box, crop):
                            outside_crop.append(char_box)
                        if media and _overflows(char_box, media):
                            outside_media.append(char_box)
                    for target, boxes, code, severity, label in (
                        (
                            outside_crop,
                            outside_crop,
                            "text_outside_crop",
                            "warning",
                            "CropBox",
                        ),
                        (
                            outside_media,
                            outside_media,
                            "text_outside_media",
                            "error",
                            "MediaBox",
                        ),
                    ):
                        if not boxes:
                            continue
                        union = (
                            min(box[0] for box in boxes),
                            min(box[1] for box in boxes),
                            max(box[2] for box in boxes),
                            max(box[3] for box in boxes),
                        )
                        page_facts[
                            "text_outside_crop"
                            if target is outside_crop
                            else "text_outside_media"
                        ] = {
                            "count": len(boxes),
                            "union": list(union),
                        }
                        _add_finding(
                            findings,
                            code,
                            severity,
                            page_index,
                            f"text glyph boxes exceed raw {label}; review clipping/visibility",
                            count=len(boxes),
                            union=list(union),
                        )
                    if marker and page_index == int(marker.get("page", 0)):
                        char_index = int(marker.get("char_index", 0))
                        actual = _numbers(textpage.get_charbox(char_index), 4)
                        if actual is None:
                            raise ValueError("marker char box unavailable")
                        errors = {
                            "left": round(actual[0] - float(marker["left"]), 4),
                            "bottom": round(actual[1] - float(marker["bottom"]), 4),
                        }
                        passed = abs(errors["left"]) <= float(
                            marker.get("left_tolerance", 1.0)
                        ) and abs(errors["bottom"]) <= float(
                            marker.get("bottom_tolerance", 0.35)
                        )
                        calibration = {
                            "space": "PDFium raw page user space; no rotation/top-left conversion",
                            "expected_left": marker["left"],
                            "expected_bottom": marker["bottom"],
                            "actual_box": actual,
                            "errors": errors,
                            "passed": passed,
                        }
                        result["calibration"] = calibration
                        if not passed:
                            _add_finding(
                                findings,
                                "coordinate_calibration_failed",
                                "error",
                                page_index,
                                "known canvas marker did not match PDFium char origin",
                                **errors,
                            )
                    textpage.close()
                finally:
                    pdfium_page.close()
            page_facts["annotation_count"] = len(entries)
            result["pages"].append(page_facts)
    except Exception as exc:
        result["status"] = "partial"
        _add_finding(
            findings,
            "pdf_scan_interrupted",
            "error",
            len(result["pages"]),
            "page/object scan stopped after an exception",
            exception_type=type(exc).__name__,
        )
    finally:
        if document is not None:
            document.close()

    for nm, locations in nm_locations.items():
        if len(locations) > 1:
            _add_finding(
                findings,
                "nm_duplicate",
                "error",
                locations[0][0],
                "duplicate /NM across document",
                nm=nm,
                locations=locations,
            )
    result["counts"] = dict(Counter(finding["code"] for finding in findings))
    result["error_count"] = sum(finding["severity"] == "error" for finding in findings)
    result["warning_count"] = sum(
        finding["severity"] == "warning" for finding in findings
    )
    return result


def _finding(finding_id: str = "probe-new") -> dict[str, Any]:
    return {
        "id": finding_id,
        "severity": "high",
        "clause": "synthetic clause",
        "anchor": {"quote": "TARGET"},
        "issue": "synthetic issue",
        "action": "comment",
        "comment": "synthetic comment",
    }


def independent_text_oracle(text: str, x: float, y: float) -> dict[str, float]:
    """Compute Helvetica string bounds from AFM widths, not production geometry."""
    from reportlab.pdfbase.pdfmetrics import stringWidth

    return {
        "left": x,
        "bottom": y - 2.0,
        "right": x + stringWidth(text, "Helvetica", 12) + 1.0,
        "top": y + 10.0,
    }


def probe_current_delivery(
    source: bytes,
    *,
    quote: str = "TARGET",
    text_origin: tuple[str, float, float] = ("TARGET", 72.0, 700.0),
) -> dict[str, Any]:
    """Run the unmodified production builder, then independently scan output."""
    sys.path.insert(0, str(ROOT / "backend/src"))
    from prismclaw.engine.toolkit.office.review_delivery import (
        _resolve_pdf,
        build_pdf_deliverable,
    )

    finding = _finding()
    finding["anchor"]["quote"] = quote
    located = _resolve_pdf(source, [finding])[0]
    skipped = {"id": "probe-skipped", "status": "not_found"}
    artifact = None
    if located["status"] == "located" and located.get("quad_points"):
        artifact = build_pdf_deliverable(source, [located, skipped])
    result: dict[str, Any] = {
        "resolve_status": located["status"],
        "resolved_page": located["page"],
        "resolved_quadpoints": located.get("quad_points", []),
        "text_oracle": independent_text_oracle(*text_origin),
        "quad_within_independent_oracle": None,
        "artifact_generated": artifact is not None,
        "diff": None,
        "document_preservation": None,
        "checked_page_content_preserved": None,
        "scan": None,
        "new_annotations_valid": None,
        "new_annotation_checks": [],
        "summary_visual_center": None,
        "summary_expected_visual_quadrant": "top-right",
        "summary_visual_quadrant_ok": None,
    }
    if artifact is None:
        return result
    oracle = result["text_oracle"]
    points = located["quad_points"]
    result["quad_within_independent_oracle"] = bool(points) and all(
        oracle["left"] - 1.0 <= x <= oracle["right"] + 1.0
        and oracle["bottom"] - 1.0 <= y <= oracle["top"] + 1.0
        for x, y in zip(points[0::2], points[1::2], strict=True)
    )
    result["artifact_sha256"] = hashlib.sha256(artifact).hexdigest()
    result["diff"] = diff_annotations(source, artifact)
    before_facts = document_preservation_facts(source)
    after_facts = document_preservation_facts(artifact)
    result["document_preservation"] = {"before": before_facts, "after": after_facts}
    result["checked_page_content_preserved"] = (
        before_facts["page_count"] == after_facts["page_count"]
        and all(
            old["content_sha256"] == new["content_sha256"]
            and old["mediabox"] == new["mediabox"]
            and old["cropbox"] == new["cropbox"]
            and old["rotation"] == new["rotation"]
            for old, new in zip(
                before_facts["pages"], after_facts["pages"], strict=True
            )
        )
        and all(
            after_facts["catalog"][key] == value
            for key, value in before_facts["catalog"].items()
        )
    )
    result["scan"] = scan_pdf(artifact)
    new_records = [
        record
        for record in result["scan"]["annotations"]
        if record["nm"] in {"probe-new", "__skipped_summary__"}
    ]
    for record in new_records:
        checks = {
            "type_annot": record["type"] == "/Annot",
            "printable": record["printable"],
            "has_contents": record["has_contents"],
            "rect_valid": record["rect_valid"],
        }
        if record["subtype"] == "/Highlight":
            checks["nm_present"] = record["nm"] == "probe-new"
            checks["quadpoints_present"] = (
                bool(record["quad_points"]) and len(record["quad_points"]) % 8 == 0
            )
            checks["popup_present"] = bool(record["popup_ref"])
        result["new_annotation_checks"].append(
            {"nm": record["nm"], "subtype": record["subtype"], "checks": checks}
        )
    expected_new = {"probe-new", "__skipped_summary__"}
    result["new_annotations_valid"] = {
        record["nm"] for record in new_records
    } == expected_new and all(
        all(item["checks"].values()) for item in result["new_annotation_checks"]
    )
    reader = PdfReader(io.BytesIO(artifact))
    page = reader.pages[0]
    crop = _box(page.cropbox)
    rotation = int(page.rotation or 0)
    for annot_ref in page.get("/Annots", []):
        annot = annot_ref.get_object()
        if _text(annot.get("/NM")) != "__skipped_summary__":
            continue
        rect = _box(annot.get("/Rect"))
        if rect and crop:
            visual = visual_rect(rect, crop, rotation)
            page_visual = visual_rect(crop, crop, rotation)
            center = ((visual[0] + visual[2]) / 2, (visual[1] + visual[3]) / 2)
            quadrant = (
                "right"
                if center[0] > (page_visual[2] - page_visual[0]) / 2
                else "left",
                "top"
                if center[1] < (page_visual[3] - page_visual[1]) / 2
                else "bottom",
            )
            result["summary_visual_center"] = [round(value, 3) for value in center]
            result["summary_visual_quadrant"] = "-".join(quadrant)
            result["summary_visual_quadrant_ok"] = quadrant == ("right", "top")
        break
    return result


def generate_samples() -> dict[str, bytes]:
    normal = base_pdf()
    samples = {"normal_a4": normal}
    for rotation in (90, 180, 270):
        samples[f"rotation_{rotation}"] = modified_pdf(normal, rotation=rotation)
    samples["nonzero_crop"] = modified_pdf(normal, crop=(40, 50, 555, 805))
    samples["media_crop_mismatch"] = modified_pdf(normal, crop=(50, 60, 545, 800))
    for rotation in (0, 90, 180, 270):
        samples[f"crop_rotation_{rotation}"] = modified_pdf(
            normal, rotation=rotation, crop=(50, 60, 545, 800)
        )

    cropped = modified_pdf(normal, crop=(0, 0, 500, A4[1]))
    samples["annotation_outside_crop"] = add_annotation(
        cropped, rect=(510, 700, 540, 720), nm="outside-crop"
    )
    samples["annotation_outside_media"] = add_annotation(
        normal, rect=(575, 700, 625, 720), nm="outside-media"
    )
    samples["annotation_rect_invalid"] = alter_annotation(
        add_annotation(normal, nm="invalid-rect"),
        "invalid-rect",
        values={"/Rect": [100, 100, 80, 120]},
    )
    samples["crop_outside_media"] = modified_pdf(normal, crop=(-40, -30, 650, 900))
    samples["quad_outside_rect"] = add_annotation(
        normal,
        rect=(72, 700, 160, 714),
        quad=[72, 712, 210, 712, 72, 700, 210, 700],
        nm="quad-rect-mismatch",
        corrupt_quad_rect=True,
    )
    samples["existing_annotation"] = add_annotation(normal, nm="existing-1")
    legacy = alter_annotation(
        samples["existing_annotation"], "existing-1", remove=("/F", "/NM", "/Popup")
    )
    samples["legacy_annotation_metadata_missing"] = legacy
    samples["existing_plus_new"] = add_annotation(
        samples["existing_annotation"], rect=(180, 700, 260, 714), nm="probe-new"
    )
    samples["existing_removed"] = remove_annotation(
        samples["existing_plus_new"], "existing-1"
    )
    samples["nm_duplicate"] = add_annotation(
        samples["existing_annotation"], rect=(180, 700, 260, 714), nm="existing-1"
    )
    samples["flags_invalid"] = alter_annotation(
        add_annotation(normal, nm="bad-flags"),
        "bad-flags",
        values={"/F": "not-an-integer"},
    )
    two_named = add_annotation(normal, nm="parent-a")
    two_named = add_annotation(two_named, rect=(180, 700, 260, 714), nm="parent-b")
    samples["popup_parent_mismatch"] = corrupt_popup_parent(
        two_named, "parent-a", "parent-b"
    )
    samples["tounicode_missing"] = remove_tounicode(embedded_font_pdf())

    clipped_text = base_pdf("CLIPPED", x=510, y=700)
    samples["text_outside_crop"] = modified_pdf(clipped_text, crop=(0, 0, 500, A4[1]))
    samples["text_outside_media"] = base_pdf("OUTSIDE", x=570, y=700)
    return samples


def _expectation(name: str) -> dict[str, Any]:
    if name in {
        "normal_a4",
        "rotation_90",
        "rotation_180",
        "rotation_270",
        "nonzero_crop",
        "media_crop_mismatch",
        "crop_rotation_0",
        "crop_rotation_90",
        "crop_rotation_180",
        "crop_rotation_270",
    }:
        return {"required_codes": [], "forbidden_error_codes": [], "clean": True}
    expected = {
        "annotation_outside_crop": ["annotation_outside_crop"],
        "annotation_outside_media": ["annotation_outside_media"],
        "annotation_rect_invalid": ["annotation_rect_invalid"],
        "crop_outside_media": ["crop_outside_media"],
        "quad_outside_rect": ["quad_outside_rect"],
        "existing_annotation": [],
        "legacy_annotation_metadata_missing": [],
        "existing_plus_new": [],
        "existing_removed": [],
        "nm_duplicate": ["nm_duplicate"],
        "flags_invalid": ["annotation_flags_invalid"],
        "popup_parent_mismatch": ["popup_parent_mismatch"],
        "tounicode_missing": ["tounicode_missing"],
        "text_outside_crop": ["text_outside_crop"],
        "text_outside_media": ["text_outside_media"],
    }
    required = expected.get(name, [])
    return {"required_codes": required, "clean": not required}


def run_suite() -> dict[str, Any]:
    samples = generate_samples()
    reports: dict[str, Any] = {}
    checks: list[dict[str, Any]] = []
    for name, data in samples.items():
        marker = None
        if name not in {"tounicode_missing", "text_outside_crop", "text_outside_media"}:
            marker = {"char_index": 0, "left": 72.0, "bottom": 700.0}
        scan = scan_pdf(data, marker=marker)
        expectation = _expectation(name)
        codes = set(scan["counts"])
        missing = sorted(set(expectation["required_codes"]) - codes)
        clean_ok = not expectation.get("clean") or not scan["findings"]
        calibration_ok = scan["calibration"] is None or scan["calibration"]["passed"]
        passed = (
            not missing and clean_ok and calibration_ok and scan["status"] == "scanned"
        )
        if name == "existing_plus_new":
            diff = diff_annotations(samples["existing_annotation"], data)
            added_highlights = sum(
                item["subtype"] == "/Highlight" for item in diff["added"]
            )
            added_popups = sum(item["subtype"] == "/Popup" for item in diff["added"])
            passed = (
                passed
                and diff["existing_preserved"]
                and added_highlights == 1
                and added_popups == 1
            )
        elif name == "existing_removed":
            diff = diff_annotations(samples["existing_annotation"], data)
            passed = (
                passed
                and not diff["existing_preserved"]
                and bool(diff["removed_or_unmatched_existing"])
            )
        else:
            diff = None
        reports[name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "expectation": expectation,
            "passed": passed,
            "missing_expected_codes": missing,
            "scan": scan,
            "diff": diff,
        }
        checks.append({"sample": name, "passed": passed})

    production: dict[str, Any] = {}
    for name in (
        "normal_a4",
        "rotation_90",
        "rotation_180",
        "rotation_270",
        "nonzero_crop",
        "media_crop_mismatch",
        "text_outside_crop",
        "existing_annotation",
        "legacy_annotation_metadata_missing",
        "crop_rotation_90",
        "crop_rotation_180",
        "crop_rotation_270",
    ):
        expect_overflow = name == "text_outside_crop"
        quote = "CLIPPED" if expect_overflow else "TARGET"
        try:
            origin = (
                ("CLIPPED", 510.0, 700.0)
                if expect_overflow
                else ("TARGET", 72.0, 700.0)
            )
            probe = probe_current_delivery(
                samples[name], quote=quote, text_origin=origin
            )
            scan = probe.get("scan")
            findings = scan["findings"] if scan else []
            codes = {item["code"] for item in findings}
            probe["independent_finding_codes"] = sorted(codes)
            required = (
                {"annotation_outside_crop", "quad_outside_crop"}
                if expect_overflow
                else set()
            )
            forbidden = {
                "coordinate_calibration_failed",
                "pdfium_pypdf_box_disagree",
                "pdfium_pypdf_rotation_disagree",
                "popup_parent_mismatch",
                "quad_outside_rect",
                "nm_duplicate",
            }
            if not expect_overflow:
                forbidden.update({"annotation_outside_crop", "quad_outside_crop"})
            probe["passed"] = bool(
                probe["artifact_generated"]
                and probe["diff"]
                and probe["diff"]["existing_preserved"]
                and probe["checked_page_content_preserved"]
                and probe["quad_within_independent_oracle"]
                and probe["new_annotations_valid"]
                and probe["summary_visual_quadrant_ok"]
                and required <= codes
                and not (forbidden & codes)
            )
        except Exception as exc:
            probe = {"passed": False, "error": f"{type(exc).__name__}: {exc}"}
        production[name] = probe
        checks.append({"sample": f"production:{name}", "passed": probe["passed"]})

    all_findings = Counter()
    confusion = Counter()
    for name, report in reports.items():
        all_findings.update(report["scan"]["counts"])
        expected_positive = bool(report["expectation"]["required_codes"])
        detected = not any(
            code in {"pdf_unreadable", "mediabox_invalid", "cropbox_invalid"}
            for code in report["scan"]["counts"]
        ) and set(report["expectation"]["required_codes"]).issubset(
            report["scan"]["counts"]
        )
        clean = not report["scan"]["findings"]
        if expected_positive:
            confusion["tp" if detected else "fn"] += 1
        else:
            confusion["tn" if clean else "fp"] += 1
    return {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "synthetic_only": True,
        "real_user_files_examined": False,
        "visual_verification": "not-run: no rendering review, screenshot inspection or viewer interaction",
        "coordinate_contract": {
            "annotation_space": "PDF default user space; raw MediaBox/CropBox; bottom-left origin",
            "pdfium_comparison": "raw PDFium char boxes only; no top-left conversion",
            "rotation": "not applied to raw containment; separate visual_rect oracle for summary corner",
            "tolerance_pt": GEOMETRY_TOLERANCE,
            "text_outside_crop_meaning": "glyph geometry outside crop; clipping/visibility review, not proof of visual loss",
            "tounicode_meaning": "copy/search risk only; not proof of visual garbling",
        },
        "environment": {
            "python": sys.version.split()[0],
            "pypdf": importlib.metadata.version("pypdf"),
            "pypdfium2": importlib.metadata.version("pypdfium2"),
            "reportlab": importlib.metadata.version("reportlab"),
        },
        "reproduce": "conda run --no-capture-output -n pyclaw python backend/tests/engine/document/pdf_layout_probe.py",
        "summary": {
            "synthetic_samples": len(reports),
            "sample_checks_passed": sum(
                item["passed"]
                for item in checks
                if not item["sample"].startswith("production:")
            ),
            "production_cases": len(production),
            "production_checks_passed": sum(
                item.get("passed", False) for item in production.values()
            ),
            "all_probe_expectations_passed": all(item["passed"] for item in checks),
            "finding_counts": dict(all_findings),
            "production_finding_counts": dict(
                Counter(
                    code
                    for probe in production.values()
                    for code in probe.get("independent_finding_codes", [])
                )
            ),
        },
        "checks": checks,
        "scanner_confusion": {
            **dict(confusion),
            "denominator": len(reports),
            "rate_reported": False,
            "note": "raw injected-sample counts only; not real-world detection or false-positive rates",
        },
        "samples": reports,
        "production_delivery": production,
        "limitations": [
            "Synthetic mechanism coverage is not a real-world incidence estimate.",
            "No pixels, OCR visibility, occlusion, popup interaction or cross-viewer behavior was reviewed.",
            "Text boxes are glyph AABBs; rotated/skewed text and Form XObjects may produce false overflow reports.",
            "Annotation diff covers page annotations, not preservation of every PDF object, signature or form field.",
            "Missing /NM or /Popup on pre-existing annotations is recorded but not universally treated as invalid.",
            "Encrypted, damaged, signed and unsupported documents are not solved by this probe.",
            "The production call exercises current private functions for diagnosis; expected marker coordinates come from the canvas constructor, not production coordinate helpers.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    evidence = run_suite()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(evidence["summary"], ensure_ascii=False, indent=2))
    print(f"evidence: {args.output}")
    return 0 if evidence["summary"]["all_probe_expectations_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
