#!/usr/bin/env python3
"""Check the twelve-section consultation report contract (structure only)."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from _common import emit

SECTION_TITLES = (
    "咨询摘要",
    "当事人诉求",
    "已确认事实与假设",
    "事件时间线",
    "现有证据、待补证据和取证提醒",
    "法律依据与参考案例",
    "法律定性、权利义务和举证责任",
    "风险、时效和管辖",
    "路径比较",
    "可执行行动清单",
    "待补信息、待核验事项与成员分歧",
    "声明及律师复核",
)
METADATA_FIELDS = (
    "report_status",
    "domain",
    "incomplete_stages",
    "unresolved_blocking_review_items",
    "source_ids_used",
    "attachments",
)
HEADING_RE = re.compile(r"^#{2,4}\s+(?:\d+[.、]?\s*|[一二三四五六七八九十]+[、.]\s*)?(.+?)\s*$", re.MULTILINE)


def validate_report(text: str) -> list[str]:
    errors: list[str] = []
    if not re.search(r"^#\s+法律咨询报告（辅助草稿）\s*$", text, re.MULTILINE):
        errors.append("missing exact top-level title: # 法律咨询报告（辅助草稿）")

    headings = [(match.start(), match.group(1).strip()) for match in HEADING_RE.finditer(text)]
    positions: list[int] = []
    for expected in SECTION_TITLES:
        index = next((i for i, (_, title) in enumerate(headings) if title == expected), None)
        if index is None:
            errors.append(f"missing section heading: {expected}")
            positions.append(-1)
        else:
            positions.append(headings[index][0])
    found = [position for position in positions if position >= 0]
    if found != sorted(found):
        errors.append("sections are out of the required order")

    for field in METADATA_FIELDS:
        if not re.search(rf"^\s*{field}\s*:", text, re.MULTILINE):
            errors.append(f"missing report metadata field: {field}")
    status = re.search(r"^\s*report_status\s*:\s*([A-Za-z_]+)", text, re.MULTILINE)
    if status and status.group(1) not in {"complete", "limited", "draft_only"}:
        errors.append("report_status must be complete, limited or draft_only")
    if status and status.group(1) == "limited" and "有限信息" not in text:
        errors.append("limited report must visibly disclose 有限信息")
    if "非正式法律意见" not in text:
        errors.append("section 12 must state 非正式法律意见")
    if "律师" not in text or "复核" not in text:
        errors.append("report must include attorney review items")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    try:
        text = args.path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        emit({"ok": False, "errors": [str(exc)], "warnings": []}, as_json=args.as_json)
        return 2
    errors = validate_report(text)
    emit(
        {
            "ok": not errors,
            "path": str(args.path),
            "errors": errors,
            "warnings": ["section presence does not prove factual completeness, source validity or independent review"],
        },
        as_json=args.as_json,
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
