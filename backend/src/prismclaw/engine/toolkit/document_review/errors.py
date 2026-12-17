"""文档审阅的稳定错误类型与聚合问题。"""

from __future__ import annotations

from dataclasses import dataclass


class FindingsError(ValueError):
    """findings 或原件不能用于安全交付。"""


@dataclass(frozen=True)
class FindingIssue:
    code: str
    path: str
    message: str
    hint: str = ""

    def render(self) -> str:
        return f"[{self.code}] {self.message}"


class FindingsValidationError(FindingsError):
    def __init__(self, message: str, *, issues: tuple[FindingIssue, ...] = ()) -> None:
        super().__init__(message)
        self.issues = issues


def raise_issues(issues: list[FindingIssue]) -> None:
    if not issues:
        return
    rendered = "\n- ".join(issue.render() for issue in issues)
    hints = tuple(dict.fromkeys(issue.hint for issue in issues if issue.hint))
    hint_block = ""
    if hints:
        hint_block = "\n\n修复建议（同类问题只展开一次）：\n" + "\n".join(
            f"- {hint}" for hint in hints
        )
    raise FindingsValidationError(
        f"findings 校验失败，共 {len(issues)} 处问题；请一次性修正后重新提交，"
        f"不要逐条重试：\n- {rendered}{hint_block}",
        issues=tuple(issues),
    )
