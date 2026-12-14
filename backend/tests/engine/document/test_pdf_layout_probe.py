"""Independent oracle tests for the synthetic PDF audit probe.

Expected coordinates below are hand-computed from the PDF box/canvas contract.
No production coordinate resolver is imported or called to build expectations.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]
PROBE_PATH = ROOT / "scripts/audit/pdf_layout_probe.py"
SPEC = importlib.util.spec_from_file_location("pdf_layout_probe", PROBE_PATH)
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = probe
SPEC.loader.exec_module(probe)


def codes(report: dict[str, Any]) -> set[str]:
    return {finding["code"] for finding in report["findings"]}


def test_normal_a4_has_no_geometry_findings_and_calibrated_raw_space() -> None:
    data = probe.base_pdf("TARGET", x=72, y=700)
    report = probe.scan_pdf(data, marker={"page": 0, "char_index": 0, "left": 72, "bottom": 700})

    assert report["status"] == "scanned"
    assert report["findings"] == []
    assert report["calibration"]["passed"] is True
    page = report["pages"][0]
    assert page["rotation"] == 0
    assert page["mediabox"] == pytest.approx([0, 0, 595.2756, 841.8898], abs=0.01)
    assert page["cropbox"] == page["mediabox"]


def test_out_of_crop_annotation_and_quad_are_detected_in_raw_user_space() -> None:
    source = probe.modified_pdf(probe.base_pdf(), crop=(0, 0, 500, 841.89))
    data = probe.add_annotation(
        source,
        rect=(510, 700, 540, 720),
        quad=[510, 720, 540, 720, 510, 700, 540, 700],
        nm="known-outside",
    )

    report = probe.scan_pdf(data)

    assert "annotation_outside_crop" in codes(report)
    outside = next(
        finding
        for finding in report["findings"]
        if finding["code"] == "annotation_outside_crop" and finding.get("nm") == "known-outside"
    )
    # Independently: 540 - 500 = 40 points beyond the right CropBox edge.
    assert outside["amounts"]["right"] == pytest.approx(40.0)
    assert "quad_outside_crop" in codes(report)


def test_quad_outside_rect_is_a_hard_error() -> None:
    data = probe.add_annotation(
        probe.base_pdf(),
        rect=(72, 700, 100, 714),
        quad=[72, 712, 180, 712, 72, 700, 180, 700],
        nm="bad-quad",
        corrupt_quad_rect=True,
    )

    report = probe.scan_pdf(data)

    assert "quad_outside_rect" in codes(report)


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_and_nonzero_crop_controls_are_not_false_positives(rotation: int) -> None:
    source = probe.base_pdf()
    data = probe.modified_pdf(source, rotation=rotation, crop=(50, 60, 545, 800))

    report = probe.scan_pdf(data, marker={"page": 0, "char_index": 0, "left": 72, "bottom": 700})

    assert report["findings"] == []
    assert report["calibration"]["passed"] is True
    assert report["pages"][0]["rotation"] == rotation
    assert report["pages"][0]["boxes_differ"] is True


def test_text_outside_crop_is_reported_as_review_risk_not_visual_verdict() -> None:
    source = probe.base_pdf("CLIPPED", x=510, y=700)
    data = probe.modified_pdf(source, crop=(0, 0, 500, 841.89))

    report = probe.scan_pdf(data)

    assert "text_outside_crop" in codes(report)
    assert "visual" not in report["status"]
    assert any("clipping/visibility" in item["message"] for item in report["findings"])


def test_missing_tounicode_is_distinct_from_visual_damage() -> None:
    data = probe.remove_tounicode(probe.embedded_font_pdf())

    report = probe.scan_pdf(data)

    assert "tounicode_missing" in codes(report)
    assert "text_outside_crop" not in codes(report)
    font = next(font for font in report["fonts"] if "Vera" in (font["base_font"] or ""))
    assert font["embedded"] is True
    assert font["has_tounicode"] is False


def test_existing_annotation_is_distinguished_from_added_and_removed() -> None:
    original = probe.add_annotation(probe.base_pdf(), nm="existing")
    augmented = probe.add_annotation(original, rect=(180, 700, 260, 714), nm="new")

    preserved = probe.diff_annotations(original, augmented)
    deleted = probe.diff_annotations(augmented, original)

    assert preserved["existing_preserved"] is True
    added_highlights = [item for item in preserved["added"] if item["subtype"] == "/Highlight"]
    assert [item["nm"] for item in added_highlights] == ["new"]
    assert sum(item["subtype"] == "/Popup" for item in preserved["added"]) == 1
    assert preserved["unchanged_existing"] == 2  # highlight + its popup
    assert deleted["existing_preserved"] is False
    assert any(item["nm"] == "new" for item in deleted["removed_or_unmatched_existing"])


def test_duplicate_nm_and_popup_parent_are_checked() -> None:
    data = probe.add_annotation(probe.base_pdf(), nm="same")
    data = probe.add_annotation(data, rect=(180, 700, 260, 714), nm="same")

    report = probe.scan_pdf(data)

    assert "nm_duplicate" in codes(report)


def test_hand_computed_visual_corner_oracle_all_rotations() -> None:
    # CropBox=(10,20,210,120): width=200, height=100.
    # Raw rect=(170,90,190,110) is the top-right 20x20 corner in unrotated view.
    crop = (10, 20, 210, 120)
    rect = (170, 90, 190, 110)
    expected = {
        0: (160, 10, 180, 30),
        90: (70, 160, 90, 180),
        180: (20, 70, 40, 90),
        270: (10, 20, 30, 40),
    }
    for rotation, gold in expected.items():
        assert probe.visual_rect(rect, crop, rotation) == pytest.approx(gold)
