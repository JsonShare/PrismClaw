"""跨测试模块复用的最小合法审阅契约夹具。"""

from __future__ import annotations

import json
from typing import Any


def review_contract_profile(*, suffix: str = "_review.md") -> dict[str, Any]:
    return {
        "schema": "document-review-profile-v1",
        "version": "1.0.0",
        "finding_schema": {
            "properties": {"severity": {"type": "string", "enum": ["high"]}},
            "required": ["severity"],
        },
        "hints": {},
        "report": {
            "title": "审阅报告",
            "filename_suffix": suffix,
            "source_note": "来源说明",
            "disclaimer": "免责声明",
            "fields": [],
        },
        "annotation": {
            "badge_field": "severity",
            "labels": {"high": "高"},
            "colors": {"high": "ff0000"},
            "context_fields": [],
            "footer": "AI 辅助审阅",
        },
    }


def review_contract_json(*, suffix: str = "_review.md") -> str:
    return json.dumps(review_contract_profile(suffix=suffix), ensure_ascii=False)
