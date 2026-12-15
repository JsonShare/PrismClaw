"""合同 findings 的唯一输入协议、条件校验与 canonical 编译。

模型只提交当前 action 需要的字段；编译器为归档 v2 补齐可选字符串，
避免 ``delete`` / ``comment`` 等动作被迫提交无意义的空字段。本模块不做
锚点定位、法律判断或文件 IO，也不根据文本猜测模型想使用的 action。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Any

SEVERITIES = frozenset({"high", "medium", "low"})
ACTIONS = ("replace", "delete", "insert", "comment")

TOP_FIELDS = frozenset({"schema_version", "source", "review", "findings", "summary"})
REQUIRED_FIELDS = (
    "id",
    "severity",
    "clause",
    "anchor",
    "issue",
    "basis",
    "action",
    "verified",
)
OPTIONAL_TEXT_FIELDS = (
    "original_text",
    "recommended_text",
    "comment",
    "verification_note",
)
FINDING_FIELDS = frozenset((*REQUIRED_FIELDS, *OPTIONAL_TEXT_FIELDS))
TEXT_FIELDS = (
    "id",
    "severity",
    "clause",
    "issue",
    "basis",
    *OPTIONAL_TEXT_FIELDS,
)
ANCHOR_FIELDS = frozenset({"quote", "quote_context"})

# required_nonempty：缺失、非字符串或空白均不合法。
# must_be_empty：允许省略或空字符串；出现非空字符串才报错。
ACTION_RULES: dict[str, dict[str, tuple[str, ...]]] = {
    "replace": {"required_nonempty": ("recommended_text",), "must_be_empty": ()},
    "insert": {
        "required_nonempty": ("original_text", "recommended_text"),
        "must_be_empty": (),
    },
    "delete": {"required_nonempty": (), "must_be_empty": ("recommended_text",)},
    "comment": {
        "required_nonempty": ("comment",),
        "must_be_empty": ("original_text", "recommended_text"),
    },
}

_ACTION_HINTS = {
    "replace": (
        "若要用新文本替换原文，填写非空 recommended_text；"
        "若本意是删除原文，改 `delete`（即 action=\"delete\"）并省略 recommended_text；"
        "若只披露风险而不修改正文，改 `comment`（即 action=\"comment\"），"
        "省略 original_text/recommended_text 并填写 comment。"
        "不要用重复原文、“无”、占位符或空白绕过校验。"
    ),
    "insert": (
        "insert 必须同时提供 original_text（quote 内唯一可映射的前插位置）"
        "与非空 recommended_text（插入内容，固定放在 original_text 之前）。"
    ),
    "delete": (
        "delete 只删除 original_text；省略 recommended_text，"
        "不要填写替换文本。若实际要替换内容，请改用 replace 并提供新文本。"
    ),
    "comment": (
        "comment 不修改正文：只填写非空 comment，"
        "省略 original_text 和 recommended_text。若要改原文，请改用 replace 或 delete。"
    ),
}


class FindingsError(ValueError):
    """findings 契约不满足，或原件无法用于落痕。"""


@dataclass(frozen=True)
class FindingIssue:
    """一个可定位、可统计的 findings 问题；不包含合同正文。"""

    index: int | None
    finding_id: str
    code: str
    path: str
    message: str
    hint: str = ""
    action: str | None = None
    field: str | None = None

    def render(self) -> str:
        return f"[{self.code}] {self.message}"


class FindingsValidationError(FindingsError):
    """调用方提交的 findings/source/review 入参不合法。"""

    def __init__(self, message: str, *, issues: tuple[FindingIssue, ...] = ()) -> None:
        super().__init__(message)
        self.issues = issues


def _raise_issues(issues: list[FindingIssue]) -> None:
    if not issues:
        return
    rendered = "\n- ".join(issue.render() for issue in issues)
    hints = tuple(dict.fromkeys(issue.hint for issue in issues if issue.hint))
    hint_block = ""
    if hints:
        hint_block = "\n\n修复建议（同类 action 只展开一次）：\n" + "\n".join(
            f"- {hint}" for hint in hints
        )
    raise FindingsValidationError(
        f"findings 校验失败，共 {len(issues)} 处问题；请一次性修正后重新提交，"
        f"不要逐条重试：\n- {rendered}{hint_block}",
        issues=tuple(issues),
    )


def _top_error(message: str) -> FindingsValidationError:
    return FindingsValidationError(message)


def _label(index: int, finding: object) -> tuple[str, str]:
    finding_id = finding.get("id", "<missing>") if isinstance(finding, dict) else "<missing>"
    shown = finding_id if isinstance(finding_id, str) and finding_id else "<missing>"
    return f"findings[{index}](id={shown!r})", shown


def _unknown_hint(field: str, allowed: frozenset[str] | set[str]) -> str:
    matches = difflib.get_close_matches(field, sorted(allowed), n=1, cutoff=0.55)
    if matches:
        return f"未知字段 {field!r}；是否想写 {matches[0]!r}？"
    return f"未知字段 {field!r}；请使用契约中声明的字段。"


def finding_json_schema() -> dict[str, Any]:
    """生成 provider 可直接接收的简单 object schema。

    条件必填不使用 ``oneOf/if-then``：它们在不同 provider 上支持不一致，
    最终权威始终是服务端的 :func:`compile_findings`。
    """

    return {
        "type": "object",
        "properties": {
            "id": {
                "type": "string",
                "description": "本轮唯一的 finding 编号，例如 f001；不得使用 __ 前缀。",
            },
            "severity": {"type": "string", "enum": ["high", "medium", "low"]},
            "clause": {"type": "string", "description": "条款编号或位置说明。"},
            "anchor": {
                "type": "object",
                "properties": {
                    "quote": {
                        "type": "string",
                        "description": "原件中逐字存在、用于唯一定位的原文片段。",
                    },
                    "quote_context": {
                        "type": "string",
                        "description": "可选的辅助上下文；不参与定位，定位只使用 quote。",
                    },
                },
                "required": ["quote"],
                "additionalProperties": False,
            },
            "issue": {"type": "string", "description": "风险或问题说明。"},
            "basis": {"type": "string", "description": "依据及待核验限制。"},
            "action": {"type": "string", "enum": list(ACTIONS)},
            "original_text": {
                "type": "string",
                "description": (
                    "要编辑的原文子串。replace/delete 可省略并默认等于 anchor.quote；"
                    "insert 必填；comment 不适用，应省略或传空字符串。"
                ),
            },
            "recommended_text": {
                "type": "string",
                "description": (
                    "替换或插入的新文本。replace/insert 必填非空；"
                    "delete/comment 不适用，应省略或传空字符串。"
                ),
            },
            "comment": {
                "type": "string",
                "description": (
                    "批注或修改理由；action=comment 时必填非空，其他动作可省略。"
                ),
            },
            "verified": {"type": "boolean"},
            "verification_note": {
                "type": "string",
                "description": "verified=false 时必须非空；verified=true 时可省略。",
            },
        },
        "required": list(REQUIRED_FIELDS),
        "additionalProperties": False,
    }


def compile_findings(raw_findings: object) -> list[dict[str, Any]]:
    """校验原始 finding 对象并返回完整、独立的 canonical 列表。

    校验失败聚合全部问题；成功时不修改任何输入对象。``original_text`` 的
    quote 派生也在这里完成，生成器与工具索引表共享同一份结果。
    """

    if not isinstance(raw_findings, list):
        raise _top_error("findings 必须是数组")

    issues: list[FindingIssue] = []
    seen: set[str] = set()
    compiled: list[dict[str, Any]] = []

    for index, finding in enumerate(raw_findings):
        label, shown_id = _label(index, finding)
        if not isinstance(finding, dict):
            issues.append(
                FindingIssue(
                    index,
                    shown_id,
                    "invalid_type",
                    f"findings[{index}]",
                    f"findings[{index}] 必须是对象",
                )
            )
            continue

        action: object = finding.get("action")

        def add(
            code: str,
            path: str,
            message: str,
            hint: str = "",
            *,
            issue_index: int = index,
            issue_finding_id: str = shown_id,
            issue_action: object = action,
        ) -> None:
            field = path.rsplit(".", 1)[-1] if "." in path else None
            issues.append(
                FindingIssue(
                    issue_index,
                    issue_finding_id,
                    code,
                    path,
                    message,
                    hint,
                    issue_action if isinstance(issue_action, str) else None,
                    field,
                )
            )

        unknown = sorted(set(finding) - FINDING_FIELDS)
        for field in unknown:
            add(
                "unknown_field",
                f"{label}.{field}",
                f"{label} {_unknown_hint(field, FINDING_FIELDS)}",
            )

        missing = [field for field in REQUIRED_FIELDS if field not in finding]
        if missing:
            add(
                "missing_field",
                label,
                f"{label} 缺少字段: {', '.join(missing)}",
            )

        for field in TEXT_FIELDS:
            if field not in finding:
                continue
            value = finding[field]
            if field == "original_text" and value is None:
                continue
            if not isinstance(value, str):
                add(
                    "invalid_type",
                    f"{label}.{field}",
                    f"{label}.{field} 必须是字符串",
                )

        finding_id = finding.get("id")
        if isinstance(finding_id, str):
            if not finding_id:
                add("invalid_id", f"{label}.id", f"{label}.id 不能为空")
            elif finding_id in seen:
                add(
                    "duplicate_id",
                    f"{label}.id",
                    f"{label}.id 重复: {finding_id!r}",
                )
            elif finding_id.startswith("__"):
                add(
                    "invalid_id",
                    f"{label}.id",
                    f"{label}.id 使用保留前缀 '__': {finding_id!r}",
                )
            if finding_id:
                seen.add(finding_id)

        severity = finding.get("severity")
        if "severity" in finding and isinstance(severity, str) and severity not in SEVERITIES:
            add(
                "invalid_enum",
                f"{label}.severity",
                f"{label}.severity 必须是 high|medium|low",
            )

        rules: dict[str, tuple[str, ...]] | None = None
        if "action" in finding:
            if not isinstance(action, str):
                add(
                    "invalid_type",
                    f"{label}.action",
                    f"{label}.action 必须是字符串",
                )
            else:
                rules = ACTION_RULES.get(action)
                if rules is None:
                    add(
                        "invalid_enum",
                        f"{label}.action",
                        f"{label}.action 必须是 replace|delete|insert|comment",
                    )

        verified = finding.get("verified")
        if "verified" in finding and not isinstance(verified, bool):
            add(
                "invalid_type",
                f"{label}.verified",
                f"{label}.verified 必须是布尔值",
            )

        anchor = finding.get("anchor")
        if "anchor" in finding:
            if not isinstance(anchor, dict) or not isinstance(anchor.get("quote"), str):
                add(
                    "anchor_invalid",
                    f"{label}.anchor",
                    f"{label}.anchor 必须是含字符串 quote 的对象",
                )
            else:
                if not anchor["quote"].strip():
                    add(
                        "anchor_invalid",
                        f"{label}.anchor.quote",
                        f"{label}.anchor.quote 不能为空",
                    )
                for field in sorted(set(anchor) - ANCHOR_FIELDS):
                    add(
                        "unknown_field",
                        f"{label}.anchor.{field}",
                        f"{label}.anchor {_unknown_hint(field, ANCHOR_FIELDS)}",
                    )
                if "quote_context" in anchor and not isinstance(anchor["quote_context"], str):
                    add(
                        "invalid_type",
                        f"{label}.anchor.quote_context",
                        f"{label}.anchor.quote_context 必须是字符串",
                    )

        if verified is False:
            note = finding.get("verification_note")
            note_missing_or_blank = (
                "verification_note" not in finding
                or (isinstance(note, str) and not note.strip())
            )
            if note_missing_or_blank:
                add(
                    "verification_note_required",
                    f"{label}.verification_note",
                    f"{label} 未核验时必须提供非空 verification_note",
                )

        if rules is not None and isinstance(action, str):
            for field in rules["required_nonempty"]:
                value = finding.get(field)
                missing_or_blank = (
                    field not in finding
                    or (field == "original_text" and value is None)
                    or (isinstance(value, str) and not value.strip())
                )
                if missing_or_blank:
                    add(
                        "required_nonempty",
                        f"{label}.{field}",
                        f"{label}.{action} 动作必须提供非空的 {field}",
                        _ACTION_HINTS[action],
                    )
            for field in rules["must_be_empty"]:
                value = finding.get(field)
                if isinstance(value, str) and value.strip():
                    if action == "comment" and field == "original_text":
                        hint = (
                            "comment 动作的 original_text 必须留空（省略或空字符串）；"
                            "comment 不修改原文，这里不是 anchor.quote 的子串要求；"
                            "只有 replace/insert/delete 才需要编辑子串。"
                        )
                        message = f"{label}：{hint}"
                        add("must_be_empty", f"{label}.{field}", message)
                    else:
                        add(
                            "must_be_empty",
                            f"{label}.{field}",
                            f"{label}：{action} 动作的 {field} 必须留空（省略或空字符串）",
                            _ACTION_HINTS[action],
                        )

        canonical = dict(finding)
        for field in OPTIONAL_TEXT_FIELDS:
            value = canonical.get(field)
            canonical[field] = "" if value is None and field == "original_text" else (
                value if isinstance(value, str) else ""
            )
        if isinstance(anchor, dict):
            canonical["anchor"] = dict(anchor)
        if (
            isinstance(action, str)
            and action in {"replace", "delete"}
            and isinstance(canonical.get("original_text"), str)
            and not canonical["original_text"].strip()
            and isinstance(anchor, dict)
            and isinstance(anchor.get("quote"), str)
        ):
            # 默认编辑范围是整个 quote，避免复制时多字、少字或改空白。
            canonical["original_text"] = anchor["quote"].strip()
        compiled.append(canonical)

    _raise_issues(issues)
    return compiled


def validate_findings_envelope(payload: object) -> dict[str, Any]:
    """校验 v2 envelope，并返回带 canonical findings 的新 envelope。"""

    if not isinstance(payload, dict):
        raise _top_error("findings 顶层必须是对象")
    if payload.get("schema_version") != "2":
        version = payload.get("schema_version")
        raise _top_error(
            f"不支持的 findings schema_version={version!r}；当前仅接受 '2'，不兼容 v1。"
        )
    missing = TOP_FIELDS - payload.keys()
    if missing:
        raise _top_error(f"findings 缺少顶层字段: {', '.join(sorted(missing))}")
    unknown = payload.keys() - TOP_FIELDS
    if unknown:
        raise _top_error(f"findings 含未知顶层字段: {', '.join(sorted(unknown))}")
    if not isinstance(payload["findings"], list):
        raise _top_error("findings 必须是数组")
    if not isinstance(payload["source"], dict):
        raise _top_error("source 必须是对象")
    if not isinstance(payload["review"], dict) or not isinstance(payload["summary"], dict):
        raise _top_error("review/summary 必须是对象")

    findings = compile_findings(payload["findings"])
    return {**payload, "findings": findings}


__all__ = [
    "ACTIONS",
    "ACTION_RULES",
    "FINDING_FIELDS",
    "FindingIssue",
    "FindingsError",
    "FindingsValidationError",
    "compile_findings",
    "finding_json_schema",
    "validate_findings_envelope",
]
