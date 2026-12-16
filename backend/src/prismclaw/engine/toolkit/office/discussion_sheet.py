"""病例讨论单 v1：窄输入校验与受限 PrismDoc IR 映射。

本模块不注册工具、不写文件，也不接受任意 OOXML。调用方可以先捕获
:class:`DiscussionSheetValidationError`，再把 :class:`ExportDocument` 交给
既有导出编译器。所有长度均按 Python 字符数计算，超限不截断。
"""

from __future__ import annotations

import secrets
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic import (
    ValidationError as PydanticValidationError,
)

from prismclaw.engine.document.export.model import (
    Cell,
    ExportDocument,
    Paragraph,
    ParagraphStyle,
    Row,
    Run,
    Table,
)

__all__ = [
    "CASE_TOPICS",
    "CaseFact",
    "Candidate",
    "DEFAULT_MAX_CANDIDATES",
    "DiscussionSheetInput",
    "DiscussionSheetValidationError",
    "build_export_document",
    "parse_discussion_sheet",
]

DEFAULT_MAX_CANDIDATES = 6
MAX_FACT_TEXT = 120
MAX_SUMMARY_TEXT = 500
MAX_CANDIDATE_NAME = 40
MAX_CANDIDATE_TEXT = 120
MAX_DISCUSSION_NOTES = 500
MAX_SOURCE_REFS = 3

CaseTopic = Literal[
    "chief_complaint",
    "course",
    "temperature",
    "associated_symptoms",
    "epidemiology",
    "prior_tests",
    "treatment_response",
    "negative_findings",
    "unknowns",
]
CaseStatus = Literal["reported", "negative", "not_provided", "unknown"]

CASE_TOPICS: tuple[tuple[CaseTopic, str], ...] = (
    ("chief_complaint", "主诉"),
    ("course", "病程"),
    ("temperature", "体温与热型"),
    ("associated_symptoms", "伴随症状"),
    ("epidemiology", "流行病学"),
    ("prior_tests", "既往检查"),
    ("treatment_response", "治疗反应"),
    ("negative_findings", "阴性发现"),
    ("unknowns", "未知项"),
)
_STATUS_LABELS = {
    "reported": "已报告",
    "negative": "阴性",
    "not_provided": "未提供",
    "unknown": "未知，待核实",
}
CANDIDATE_HEADERS = ("候选病因", "支持线索", "证据缺口", "下一步检查")
NOTES_END_LABEL = "讨论意见区结束"
CANDIDATES_ANCHOR_LABEL = "候选病因"
NOTES_ANCHOR_LABEL = "讨论意见"
_FOOTER_TEXT = "病例分析草稿，待执业医师结合原始资料复核"


def new_anchor() -> str:
    """本次生成的结构锚点；不接受模型输入，避免正文伪造同名标题。"""
    return secrets.token_hex(4).upper()


def paragraph_plain_text(paragraph: Paragraph) -> str:
    return "".join(part.text for part in paragraph.parts if isinstance(part, Run))


def delivery_anchors(document: ExportDocument) -> tuple[str, str, str]:
    """从固定 IR 槽位读取候选、意见和结束锚点。"""
    headings = [
        paragraph_plain_text(block)
        for block in document.blocks
        if isinstance(block, Paragraph) and block.style == "heading2"
    ]
    candidates = next(text for text in headings if text.startswith(CANDIDATES_ANCHOR_LABEL))
    notes = next(text for text in headings if text.startswith(NOTES_ANCHOR_LABEL))
    end_block = document.blocks[-1]
    if not isinstance(end_block, Paragraph):
        raise ValueError("discussion end anchor must be the final paragraph")
    end = paragraph_plain_text(end_block)
    if not end.startswith(NOTES_END_LABEL):
        raise ValueError("discussion end anchor is missing")
    return candidates, notes, end


class DiscussionSheetValidationError(ValueError):
    """带输入字段路径的讨论单校验错误，工具层可直接捕获。"""

    def __init__(self, issues: Sequence[dict[str, Any]]) -> None:
        self.issues = tuple(dict(issue) for issue in issues)
        self.field_paths = tuple(str(issue["path"]) for issue in self.issues)
        details = "; ".join(f"{issue['path']}: {issue['message']}" for issue in self.issues)
        super().__init__(details or "讨论单输入校验失败")

    @classmethod
    def from_pydantic(cls, exc: PydanticValidationError) -> DiscussionSheetValidationError:
        issues: list[dict[str, Any]] = []
        for error in exc.errors(include_url=False):
            loc = tuple(error.get("loc", ()))
            original = error.get("ctx", {}).get("error")
            if isinstance(original, DiscussionSheetValidationError):
                prefix_path = _json_path(loc)
                prefix_dotted = ".".join(str(part) for part in loc)
                for nested in original.issues:
                    nested_path = str(nested["path"])
                    issues.append(
                        {
                            **nested,
                            "path": (
                                prefix_path if nested_path == "$" else prefix_path + nested_path[1:]
                            ),
                            "dotted_path": ".".join(
                                filter(
                                    None,
                                    (
                                        prefix_dotted,
                                        str(nested.get("dotted_path", "")),
                                    ),
                                )
                            ),
                        }
                    )
                continue
            issues.append(
                {
                    "path": _json_path(loc),
                    "dotted_path": ".".join(str(part) for part in loc),
                    "message": error.get("msg", "invalid value"),
                    "type": error.get("type", "validation_error"),
                }
            )
        return cls(issues)


def _json_path(loc: Sequence[Any]) -> str:
    path = "$"
    for part in loc:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}"
    return path


def _single_line(value: str | None) -> str | None:
    if value is not None and any(
        unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in value
    ):
        raise ValueError("必须是不含换行或控制字符的单行文本")
    return value


def _require_nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("必须为非空字符串")
    _single_line(value)
    return value


NonBlank40 = Annotated[
    str,
    Field(min_length=1, max_length=MAX_CANDIDATE_NAME),
    AfterValidator(_require_nonblank),
]
NonBlank120 = Annotated[
    str,
    Field(min_length=1, max_length=MAX_CANDIDATE_TEXT),
    AfterValidator(_require_nonblank),
]
SourceRef = Annotated[
    str,
    Field(min_length=1, max_length=MAX_CANDIDATE_TEXT),
    AfterValidator(_require_nonblank),
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")


def _validate_model[T: _StrictModel](model_type: type[T], value: object) -> T:
    try:
        return model_type.model_validate(value)
    except PydanticValidationError as exc:
        raise DiscussionSheetValidationError.from_pydantic(exc) from exc


class CaseFact(_StrictModel):
    topic: CaseTopic
    status: CaseStatus = Field(
        description=(
            "reported=已报告；negative=阴性/否认；not_provided=材料未提供且 text 必须为 null；"
            "unknown=未知待核实。不得把未提供写成阴性或正常。"
        )
    )
    text: str | None = Field(
        default=None,
        max_length=MAX_FACT_TEXT,
        validate_default=True,
        description="reported/negative/unknown 必填单行文本；not_provided 必须省略或为 null。",
    )

    @field_validator("text")
    @classmethod
    def _text_required_for_explicit_status(
        cls,
        value: str | None,
        info: ValidationInfo,
    ) -> str | None:
        value = _single_line(value)
        status = info.data.get("status")
        if status in ("reported", "negative", "unknown") and (value is None or not value.strip()):
            raise ValueError("reported/negative/unknown 必须提供非空 text")
        if value is not None and not isinstance(value, str):
            raise ValueError("text 必须为字符串或 null")
        if status == "not_provided":
            if value is not None and value.strip():
                raise ValueError(
                    "not_provided 不得携带事实文本；阴性/否认用 negative，未知用 unknown"
                )
            return None
        return value


class Candidate(_StrictModel):
    name: NonBlank40
    supporting_clues: NonBlank120
    evidence_gaps: NonBlank120
    next_tests: NonBlank120
    source_refs: tuple[SourceRef, ...] = Field(
        default_factory=tuple,
        max_length=MAX_SOURCE_REFS,
    )


class DiscussionSheetInput(_StrictModel):
    schema_version: Literal[1] = 1
    case_summary: tuple[CaseFact, ...] = Field(
        max_length=len(CASE_TOPICS),
        description="九类摘要事实；同一 topic 最多一次，总 text 不超过 500 字。",
    )
    candidates: tuple[Candidate, ...] = Field(
        min_length=1,
        max_length=DEFAULT_MAX_CANDIDATES,
        description="一页讨论单固定最多 6 个候选；超限会返回字段错误，不静默截断。",
    )
    discussion_notes: str | None = Field(
        default=None,
        max_length=MAX_DISCUSSION_NOTES,
        description="可选预置讨论意见；独立空白意见区始终生成。",
    )

    @field_validator("schema_version", mode="before")
    @classmethod
    def _strict_schema_version(cls, value: object) -> object:
        if type(value) is not int or value != 1:
            raise ValueError("schema_version 只接受整数 1")
        return value

    @field_validator("discussion_notes")
    @classmethod
    def _blank_notes_are_absent(cls, value: str | None) -> str | None:
        value = _single_line(value)
        if value is not None and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_summary_total_length(self) -> DiscussionSheetInput:
        topics = [fact.topic for fact in self.case_summary]
        if len(topics) != len(set(topics)):
            raise DiscussionSheetValidationError(
                [
                    {
                        "path": "$.case_summary",
                        "dotted_path": "case_summary",
                        "message": "同一 topic 只能出现一次；请合并事实并保持状态一致",
                        "type": "duplicate_topic",
                    }
                ]
            )
        _validate_summary_total(self.case_summary)
        return self


def _validate_summary_total(facts: Sequence[CaseFact]) -> None:
    issues: list[dict[str, Any]] = []
    total = sum(len(fact.text or "") for fact in facts)
    if total > MAX_SUMMARY_TEXT:
        issues.append(
            {
                "path": "$.case_summary",
                "dotted_path": "case_summary",
                "message": (
                    f"摘要 text 总长度 {total} 超过 {MAX_SUMMARY_TEXT}；请缩减或改用分页模板"
                ),
                "type": "summary_too_long",
            }
        )
    if issues:
        raise DiscussionSheetValidationError(issues)


def parse_discussion_sheet(
    payload: Mapping[str, Any] | DiscussionSheetInput,
) -> DiscussionSheetInput:
    """校验并返回输入；所有已知输入错误均包装为带路径的自定义异常。"""
    if isinstance(payload, DiscussionSheetInput):
        for field in ("case_summary", "candidates"):
            if not isinstance(getattr(payload, field), tuple):
                raise DiscussionSheetValidationError(
                    [
                        {
                            "path": f"$.{field}",
                            "dotted_path": field,
                            "message": "必须是有序数组",
                            "type": "list_type",
                        }
                    ]
                )
        return _validate_model(DiscussionSheetInput, payload)
    if not isinstance(payload, Mapping):
        raise DiscussionSheetValidationError(
            [
                {
                    "path": "$",
                    "dotted_path": "",
                    "message": "输入必须是对象",
                    "type": "model_type",
                }
            ]
        )
    for field in ("case_summary", "candidates"):
        if field in payload and not isinstance(payload[field], list):
            raise DiscussionSheetValidationError(
                [
                    {
                        "path": f"$.{field}",
                        "dotted_path": field,
                        "message": "必须是 JSON 数组",
                        "type": "list_type",
                    }
                ]
            )
    return _validate_model(DiscussionSheetInput, dict(payload))


def _paragraph(
    text: str = "",
    *,
    bold: bool = False,
    style: ParagraphStyle = "body",
) -> Paragraph:
    marks = frozenset({"bold"}) if bold else frozenset()
    return Paragraph(
        parts=((Run(text, marks),) if text else ()),
        style=style,
    )


def _summary_paragraph(facts: Sequence[CaseFact]) -> Paragraph:
    by_topic = {fact.topic: fact for fact in facts}
    parts: list[Run] = []
    for index, (topic, label) in enumerate(CASE_TOPICS):
        if index:
            parts.append(Run(" ｜ "))
        fact = by_topic.get(topic)
        status = fact.status if fact is not None else "not_provided"
        text = fact.text if fact is not None else None
        parts.append(Run(f"{label}（{_STATUS_LABELS[status]}）：", frozenset({"bold"})))
        if text:
            parts.append(Run(text))
        elif status == "not_provided":
            # 只声明“未提供”，绝不补“无”“否认”或“正常”。
            parts.append(Run("未提供具体内容"))
    return Paragraph(parts=tuple(parts), style="discussion_compact")


def _candidate_table(candidates: Sequence[Candidate]) -> Table:
    rows = [
        Row(
            tuple(
                Cell((_paragraph(header, bold=True),), header=True) for header in CANDIDATE_HEADERS
            )
        )
    ]
    for index, candidate in enumerate(candidates, start=1):
        name_paragraphs = [_paragraph(f"{index}. {candidate.name}")]
        if candidate.source_refs:
            name_paragraphs.append(_paragraph("来源：" + "；".join(candidate.source_refs)))
        rows.append(
            Row(
                (
                    Cell(tuple(name_paragraphs)),
                    Cell((_paragraph(candidate.supporting_clues),)),
                    Cell((_paragraph(candidate.evidence_gaps),)),
                    Cell((_paragraph(candidate.next_tests),)),
                )
            )
        )
    return Table(tuple(rows), layout="discussion_candidates")


def _notes_table() -> Table:
    # 三行各约 40pt，合计约 120pt；保留真实单元格和空段落供书写。
    return Table(
        tuple(Row((Cell((_paragraph(),)),)) for _ in range(3)),
        layout="discussion_notes",
    )


def build_export_document(
    data: DiscussionSheetInput | Mapping[str, Any],
) -> ExportDocument:
    data = parse_discussion_sheet(data)
    anchor = new_anchor()
    blocks: list[Paragraph | Table] = [
        _paragraph("病例讨论单", bold=True, style="heading1"),
        _summary_paragraph(data.case_summary),
        _paragraph(f"候选病因 · {anchor}", bold=True, style="heading2"),
        _candidate_table(data.candidates),
        _paragraph(f"讨论意见 · {anchor}", bold=True, style="heading2"),
    ]
    if data.discussion_notes:
        blocks.append(_paragraph(data.discussion_notes, style="discussion_compact"))
    blocks.extend(
        (
            _notes_table(),
            _paragraph(f"{NOTES_END_LABEL} · {anchor}", style="discussion_compact"),
        )
    )
    return ExportDocument(tuple(blocks), footer=_FOOTER_TEXT)
