"""Deterministic Chinese citation parsing and provision-path resolution.

The vendored global-law server finds acts but does not map Chinese numerals to
the zero-padded Arabic article filenames used by china-law.  This module keeps
that conversion outside ``vendor/`` and never invents a path unless an actual
file under a uniquely identified act matches the article.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Protocol

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1_000, "万": 10_000}
_ARTICLE_RE = re.compile(r"第([0-9〇零一二两三四五六七八九十百千]+)条")
_TRAILING_DIGITS_RE = re.compile(r"^(?P<act>.+?)\s*(?P<number>[0-9]{1,5})$")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_BRANCH_RE = re.compile(r"之[一二三四五六七八九十]+")
_PSEUDO_PATH_RE = re.compile(
    r"^(?:china/)?(?:national/acts/)?(?P<act>.+?)/第?"
    r"(?P<number>[0-9〇零一二两三四五六七八九十百千]+)条?(?P<branch>之[一二三四五六七八九十]+)?/?$"
)


class CitationError(ValueError):
    """A citation cannot be parsed or uniquely resolved."""


@dataclass(frozen=True, slots=True)
class Citation:
    raw: str
    act: str | None
    article: int | None
    branch: str = ""
    is_path_like: bool = False


@dataclass(frozen=True, slots=True)
class CitationResolution:
    status: str
    query: str
    path: str | None = None
    act: str | None = None
    article: int | None = None
    candidates: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        data["candidates"] = list(self.candidates)
        return data


class ProvisionBackend(Protocol):
    def resolve_act(self, act: str) -> tuple[str, ...]: ...

    def resolve_article(self, act_folder: str, article: int, branch: str) -> tuple[str, ...]: ...


def chinese_number(value: str) -> int:
    """Convert a Chinese/Arabic article number to int; reject malformed input.

    Supports the forms used by Chinese legislation through the thousands and
    ``万`` (for example 一千二百六十 and 一万零一).  It deliberately does not
    treat bare 零 as a valid article.
    """
    if value.isdigit():
        number = int(value)
        if number <= 0:
            raise CitationError("条号必须大于 0")
        return number
    if not value or any(ch not in _CN_DIGITS and ch not in _CN_UNITS for ch in value):
        raise CitationError(f"无法识别中文数字：{value!r}")

    if re.search(r"[零〇](?![一二三四五六七八九])", value) or value[0] in "零〇":
        raise CitationError(f"零的位置不符合中文条号写法：{value!r}")
    total = 0
    section = 0
    digit = 0
    seen_unit = False
    for ch in value:
        if ch in _CN_DIGITS:
            digit = _CN_DIGITS[ch]
            continue
        unit = _CN_UNITS[ch]
        if unit == 10_000:
            if not seen_unit and digit == 0 and section == 0:
                raise CitationError(f"不完整的中文数字：{value!r}")
            total += (section + digit) * unit
            section = 0
            digit = 0
            seen_unit = False
        else:
            if digit == 0 and unit == 10 and section == 0:
                digit = 1  # 十 = 一十
            section += digit * unit
            digit = 0
            seen_unit = True
    result = total + section + digit
    if result <= 0:
        raise CitationError(f"条号必须大于 0：{value!r}")
    return result


def _clean_act(value: str) -> str:
    act = value.strip().strip("《》").strip()
    # 伪路径里的分类目录不是法律名；取最后一个有语义的目录段。
    for prefix in ("china/national/acts/", "china/", "national/acts/"):
        if act.startswith(prefix):
            act = act[len(prefix) :]
            break
    parts = [p for p in act.split("/") if p and p not in {"法律", "行政法规", "司法解释"}]
    return parts[-1] if parts else act


def parse_citation(text: str) -> Citation | None:
    """Parse a Chinese law citation; return None for unrelated queries.

    Bare article numbers without an act are intentionally not accepted:
    guessing which law owns 第585条 would violate the uniqueness rule.
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or len(raw) > 500:
        return None
    normalized = re.sub(r"\s+", " ", raw.strip("《》 "))

    pseudo = _PSEUDO_PATH_RE.match(normalized)
    if pseudo and "/" in normalized:
        return Citation(
            raw=raw,
            act=_clean_act(pseudo.group("act")),
            article=chinese_number(pseudo.group("number")),
            branch=pseudo.group("branch") or "",
            is_path_like=True,
        )

    # 只处理含中文法律名的引用。美国/欧洲法的 “Title 11/1182” 即使末尾是
    # 数字，也不能被误当成中国法的“法律名 + 条号”。
    if not _CJK_RE.search(normalized):
        return None

    match = _ARTICLE_RE.search(normalized)
    if match:
        act_text = normalized[: match.start()].strip(" 《》，,：:")
        act = _clean_act(act_text) if act_text else None
        branch_match = _BRANCH_RE.match(normalized[match.end() :])
        branch = branch_match.group(1) if branch_match else ""
        return Citation(
            raw=raw,
            act=act,
            article=chinese_number(match.group(1)),
            branch=branch,
            is_path_like="/" in normalized,
        )

    trailing = _TRAILING_DIGITS_RE.match(normalized)
    if trailing and "/" not in normalized:
        return Citation(
            raw=raw,
            act=_clean_act(trailing.group("act")),
            article=chinese_number(trailing.group("number")),
        )
    return None


def resolve_citation(text: str, backend: ProvisionBackend) -> CitationResolution:
    citation = parse_citation(text)
    if citation is None:
        return CitationResolution(
            status="not_a_citation",
            query=text,
            reason="不是可确定的法律名称 + 条号引用；请使用 find_provision 检索。",
        )
    if not citation.act:
        return CitationResolution(
            status="act_required",
            query=text,
            article=citation.article,
            reason="只有条号而没有法律名称，不能猜测所属法律。",
        )
    try:
        acts = backend.resolve_act(citation.act)
    except Exception as exc:  # noqa: BLE001 - boundary returns an actionable tool result
        return CitationResolution(
            status="act_lookup_failed",
            query=text,
            act=citation.act,
            article=citation.article,
            reason=str(exc)[:500],
        )
    if not acts:
        return CitationResolution(
            status="act_not_found",
            query=text,
            act=citation.act,
            article=citation.article,
            reason=f"语料中未唯一识别法律：{citation.act}",
        )
    if len(acts) > 1:
        return CitationResolution(
            status="ambiguous_act",
            query=text,
            act=citation.act,
            article=citation.article,
            candidates=acts,
            reason="多个法律目录同名或无法唯一确定，请指定完整路径。",
        )
    try:
        paths = backend.resolve_article(acts[0], citation.article or 0, citation.branch)
    except Exception as exc:  # noqa: BLE001
        return CitationResolution(
            status="article_lookup_failed",
            query=text,
            act=acts[0],
            article=citation.article,
            reason=str(exc)[:500],
        )
    if len(paths) == 1:
        return CitationResolution(
            status="resolved",
            query=text,
            path=paths[0],
            act=acts[0],
            article=citation.article,
            reason="由法律名称与条号确定性解析；读取前仍由上游校验版本与可读性。",
        )
    if not paths:
        return CitationResolution(
            status="article_not_found",
            query=text,
            act=acts[0],
            article=citation.article,
            reason=f"{acts[0]} 中未找到第 {citation.article} 条"
            + (f"（{citation.branch}）" if citation.branch else "")
            + "；请用 list_provisions 核对目录。",
        )
    return CitationResolution(
        status="ambiguous_article",
        query=text,
        act=acts[0],
        article=citation.article,
        candidates=paths,
        reason="同一条号对应多个文件，不能按目录顺序选择。",
    )
