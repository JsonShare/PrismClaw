"""Deterministic Chinese citation parsing and provision-path resolution.

The vendored server finds acts but does not map Chinese article numbers to the
zero-padded Arabic filenames used by china-law.  This module keeps that mapping
outside ``vendor/`` and never invents a path unless a real file under a uniquely
identified act matches the article.
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from dataclasses import asdict, dataclass, replace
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
_CN_UNITS = {"十": 10, "百": 100, "千": 1_000}
_ARTICLE_NUMBER = r"[0-9〇零一二两三四五六七八九十百千万]+"
ARTICLE_RE = re.compile(
    rf"第(?P<number>{_ARTICLE_NUMBER})条\s*(?P<branch>之[一二三四五六七八九十]+)?"
    r"(?P<tail>[^，,。；;：:\s第]*)"
)
_ANY_ARTICLE_RE = re.compile(r"第[^第条]{1,24}条")
_SUBPROVISION_TAIL_RE = re.compile(r"^第.{0,16}[款项目]")
_BRANCH_LIST_RE = re.compile(r"^[、,，和及与]?之[一二三四五六七八九十]+")
_TRAILING_DIGITS_RE = re.compile(r"^(?P<act>.+?)\s*(?P<number>[0-9]{1,5})条?$")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
# Japanese kana is a reliable negative signal for Japanese citations written
# in the same 第…条 form.  Kanji-only Japanese names remain indistinguishable
# and must be resolved by the configured Chinese corpus/act uniqueness check.
_NON_CHINESE_SCRIPT_RE = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_BOOK_TITLE_RE = re.compile(r"《([^》]{1,100})》")
_LEADING_WORDS_RE = re.compile(r"^(?:根据|依据|按照|依照|遵照|参见|参考|见|关于)+")
_PSEUDO_PATH_RE = re.compile(
    r"^(?:china/)?(?:national/acts/)?(?P<act>.+?)/第?"
    r"(?P<number>[0-9〇零一二两三四五六七八九十百千万]+)条?"
    r"(?P<branch>之[一二三四五六七八九十]+)?/?$"
)
_PATH_PREFIXES = ("china/national/acts/", "china/", "national/acts/")
_PATH_SEGMENTS_TO_DROP = frozenset({"法律", "行政法规", "监察法规", "司法解释", "地方性法规"})


class CitationError(ValueError):
    """A citation is malformed or cannot be parsed unambiguously."""


class CitationTimeout(TimeoutError):
    """The request-scoped resolution deadline was reached."""


@dataclass(frozen=True, slots=True)
class CitationConfig:
    jurisdiction: str = "china"
    corpus: str = "china/national/acts"
    batch_limit: int = 100
    deadline_s: float = 30.0

    def __post_init__(self) -> None:
        if not self.corpus or not self.jurisdiction:
            raise ValueError("citation jurisdiction and corpus must be non-empty")
        if not (
            self.corpus == self.jurisdiction
            or self.corpus.startswith(self.jurisdiction.rstrip("/") + "/")
        ):
            raise ValueError("citation corpus must belong to its jurisdiction")
        if not 1 <= self.batch_limit <= 100:
            raise ValueError("citation batch_limit must be between 1 and 100")
        if not math.isfinite(self.deadline_s) or self.deadline_s <= 0:
            raise ValueError("citation deadline_s must be a finite positive number")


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
    corpus: str
    jurisdiction: str
    path: str | None = None
    act: str | None = None
    article: int | None = None
    branch: str = ""
    candidates: tuple[str, ...] = ()
    reason: str = ""
    # HEAD/pin is the concrete reviewed snapshot.  as_of is deliberately null:
    # no calendar date or historical version has been requested or verified.
    pin: str = ""
    as_of: None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["candidates"] = list(self.candidates)
        return data


class ProvisionBackend(Protocol):
    corpus: str
    cancelled_type: type[BaseException]

    def corpus_head(self) -> str: ...

    def checkpoint(self) -> None: ...

    def resolve_act(self, act: str, pin: str) -> tuple[str, ...]: ...

    def resolve_article(
        self, act_folder: str, article: int, branch: str, pin: str
    ) -> tuple[str, ...]: ...


def normalize_citation_text(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def chinese_number(value: str) -> int:
    """Convert a validated Chinese/Arabic article number to a positive int."""
    if any(unicodedata.category(ch) == "No" for ch in value):
        raise CitationError(f"不接受上标或其他序号数字：{value!r}")
    value = normalize_citation_text(value)
    if re.fullmatch(r"[0-9]+", value):
        number = int(value)
        if number <= 0:
            raise CitationError("条号必须大于 0")
        return number
    if not value or any(
        ch not in _CN_DIGITS and ch not in _CN_UNITS and ch != "万" for ch in value
    ):
        raise CitationError(f"无法识别中文数字：{value!r}")
    if value.count("万") > 1:
        raise CitationError(f"中文数字最多包含一个‘万’：{value!r}")
    if value[0] in "零〇" or value[-1] in "零〇":
        raise CitationError(f"零的位置不符合中文条号写法：{value!r}")
    if re.search(r"[零〇][零〇]", value):
        raise CitationError(f"中文数字不能连续写零：{value!r}")

    total = 0
    section = 0
    digit = 0
    seen_section_unit = False
    for ch in value:
        if ch in _CN_DIGITS:
            digit = _CN_DIGITS[ch]
            continue
        if ch == "万":
            if not seen_section_unit and digit == 0 and section == 0:
                raise CitationError(f"不完整的中文数字：{value!r}")
            total += (section + digit) * 10_000
            section = 0
            digit = 0
            seen_section_unit = False
            continue
        unit = _CN_UNITS[ch]
        if digit == 0 and unit == 10 and section == 0:
            digit = 1  # 十 = 一十
        section += digit * unit
        digit = 0
        seen_section_unit = True
    result = total + section + digit
    if result <= 0:
        raise CitationError(f"条号必须大于 0：{value!r}")
    canonical = value.replace("两", "二").replace("〇", "零")
    if canonical != chinese_number_text(result):
        raise CitationError(f"中文数字位序或零的写法不合法：{value!r}")
    return result


def _four_digit_section(number: int, *, omit_initial_one: bool) -> str:
    digits = "零一二三四五六七八九"
    thousands, remainder = divmod(number, 1_000)
    hundreds, remainder = divmod(remainder, 100)
    tens, ones = divmod(remainder, 10)
    parts: list[str] = []
    zero_pending = False

    for digit, unit in ((thousands, "千"), (hundreds, "百")):
        if digit:
            if zero_pending and parts:
                parts.append("零")
            parts.append(digits[digit] + unit)
            zero_pending = False
        elif parts:
            zero_pending = True

    if tens:
        if zero_pending and parts:
            parts.append("零")
        tens_text = "十" if omit_initial_one and not parts and tens == 1 else "一十"
        parts.append(tens_text if tens == 1 else digits[tens] + "十")
        zero_pending = False
    elif parts and ones:
        zero_pending = True

    if ones:
        if zero_pending and parts:
            parts.append("零")
        parts.append(digits[ones])
    return "".join(parts)


def chinese_number_text(number: int) -> str:
    """Render a positive integer using canonical Chinese article numerals."""
    if number <= 0:
        raise CitationError("条号必须大于 0")
    if number < 10_000:
        return _four_digit_section(number, omit_initial_one=True)
    wan, rest = divmod(number, 10_000)
    if wan >= 10_000:
        raise CitationError(f"条号过大，无法生成中文数字：{number}")
    out = chinese_number_text(wan) + "万"
    if rest:
        if rest < 1_000:
            out += "零"
        out += _four_digit_section(rest, omit_initial_one=False)
    return out


def article_heading(value: str) -> tuple[int, str] | None:
    match = ARTICLE_RE.search(normalize_citation_text(value))
    if match is None:
        return None
    return chinese_number(match.group("number")), match.group("branch") or ""


def _clean_act(value: str) -> str:
    act = normalize_citation_text(value).strip(" 《》，,：:；;")
    for prefix in _PATH_PREFIXES:
        if act.startswith(prefix):
            act = act[len(prefix) :]
            break
    parts = [part for part in act.split("/") if part and part not in _PATH_SEGMENTS_TO_DROP]
    return parts[-1] if parts else act


def _act_before_article(normalized: str, start: int) -> str | None:
    prefix = normalized[:start]
    titles = list(_BOOK_TITLE_RE.finditer(prefix))
    if titles:
        return _clean_act(titles[-1].group(1))
    # Without 《》 only the final punctuation-delimited segment can name the
    # act.  Leading sentence connectors are not part of its title.
    candidate = re.split(r"[，,。；;：:\n]", prefix)[-1]
    candidate = candidate.strip(" 《》")
    candidate = _LEADING_WORDS_RE.sub("", candidate).strip()
    return _clean_act(candidate) if candidate else None


def parse_citation(text: str) -> Citation | None:
    """Parse a restricted Chinese law name + article citation."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or len(raw) > 500:
        return None
    normalized = normalize_citation_text(raw)
    if _NON_CHINESE_SCRIPT_RE.search(normalized):
        return None
    compact = re.sub(r"\s+", "", normalized)

    pseudo = _PSEUDO_PATH_RE.match(compact)
    if pseudo and "/" in compact and _CJK_RE.search(pseudo.group("act")):
        return Citation(
            raw=raw,
            act=_clean_act(pseudo.group("act")),
            article=chinese_number(pseudo.group("number")),
            branch=pseudo.group("branch") or "",
            is_path_like=True,
        )

    if not _CJK_RE.search(compact):
        return None

    matches = list(ARTICLE_RE.finditer(compact))
    if len(matches) > 1 or len(list(_ANY_ARTICLE_RE.finditer(compact))) > 1:
        raise CitationError("一次只能解析一个条号；多条引用请使用 citations 数组")
    match = matches[0] if matches else None
    if match:
        tail = (match.group("tail") or "") + compact[match.end() :]
        if _SUBPROVISION_TAIL_RE.match(tail):
            raise CitationError("暂不支持条以下的款/项/目定位；请引用到条或‘之一’分支")
        if _BRANCH_LIST_RE.match(tail):
            raise CitationError("多个条/分支必须使用 citations 数组逐项解析")
        return Citation(
            raw=raw,
            act=_act_before_article(compact, match.start()),
            article=chinese_number(match.group("number")),
            branch=match.group("branch") or "",
            is_path_like="/" in compact,
        )

    any_article = _ANY_ARTICLE_RE.search(compact)
    if any_article and _act_before_article(compact, any_article.start()):
        raise CitationError("条号包含无法识别的字符或数字写法")

    trailing = _TRAILING_DIGITS_RE.match(compact)
    if trailing and "/" not in compact:
        act = _clean_act(trailing.group("act"))
        if _CJK_RE.search(act):
            return Citation(
                raw=raw,
                act=act,
                article=chinese_number(trailing.group("number")),
            )
    return None


class CitationResolver:
    """One request's resolver: shared deadline, act and article caches."""

    def __init__(self, backend: ProvisionBackend, config: CitationConfig | None = None) -> None:
        self.backend = backend
        self.config = config or CitationConfig()
        self.deadline = time.monotonic() + self.config.deadline_s
        self._pin: str | None = None
        self._acts: dict[tuple[str, str], tuple[str, ...]] = {}
        self._articles: dict[tuple[str, str, int, str], tuple[str, ...]] = {}
        self.timed_out = False

    def _base(
        self, status: str, query: str, citation: Citation | None, pin: str = ""
    ) -> CitationResolution:
        return CitationResolution(
            status=status,
            query=query,
            corpus=self.config.corpus,
            jurisdiction=self.config.jurisdiction,
            act=citation.act if citation else None,
            article=citation.article if citation else None,
            branch=citation.branch if citation else "",
            pin=pin,
        )

    def _checkpoint(self) -> None:
        self.backend.checkpoint()
        if time.monotonic() >= self.deadline:
            raise CitationTimeout("引用解析已达到本次请求的总 deadline")

    def _head(self) -> str:
        if self._pin is None:
            self._checkpoint()
            self._pin = self.backend.corpus_head()
        return self._pin

    def timeout_result(self, query: str) -> CitationResolution:
        self.timed_out = True
        return CitationResolution(
            status="timeout",
            query=query,
            corpus=self.config.corpus,
            jurisdiction=self.config.jurisdiction,
            reason="引用解析总 deadline 已到，未继续处理该条；请缩小批量或稍后重试。",
            pin=self._pin or "",
        )

    def resolve(self, text: str) -> CitationResolution:
        if self.timed_out:
            return self.timeout_result(text)
        try:
            citation = parse_citation(text)
        except CitationError as exc:
            return replace(
                self._base("invalid_argument", text, None), reason=str(exc)
            )
        if citation is None:
            return self._base("not_a_citation", text, None)
        if not citation.act:
            return replace(
                self._base("act_required", text, citation),
                reason="只有条号而没有法律名称，不能猜测所属法律。",
            )

        pin = self._pin or ""
        try:
            pin = self._head()
            self._checkpoint()
            act_key = (pin, citation.act)
            if act_key not in self._acts:
                self._acts[act_key] = self.backend.resolve_act(citation.act, pin)
            acts = self._acts[act_key]
            self._checkpoint()
        except CitationTimeout as exc:
            self.timed_out = True
            return replace(self._base("timeout", text, citation, pin), reason=str(exc))
        except self.backend.cancelled_type:
            raise
        except Exception as exc:  # noqa: BLE001 - boundary returns an actionable tool result
            return replace(
                self._base("act_lookup_failed", text, citation, pin),
                reason=str(exc)[:500],
            )

        if not acts:
            return replace(
                self._base("act_not_found", text, citation, pin),
                reason=f"语料中未唯一识别法律：{citation.act}",
            )
        if len(acts) > 1:
            return replace(
                self._base("ambiguous_act", text, citation, pin),
                candidates=acts,
                reason="多个法律目录同名或无法唯一确定，请指定完整路径。",
            )

        act_folder = acts[0]
        if act_folder.endswith(".md"):
            return replace(
                self._base("whole_act", text, citation, pin),
                act=act_folder,
                candidates=(act_folder,),
                reason=(
                    "该 act 是单个全文文件，不能按条文件确定具体条文；"
                    "请检索全文或直接读取该文件。"
                ),
            )

        cache_key = (pin, act_folder, citation.article or 0, citation.branch)
        try:
            self._checkpoint()
            if cache_key not in self._articles:
                self._articles[cache_key] = self.backend.resolve_article(
                    act_folder,
                    citation.article or 0,
                    citation.branch,
                    pin,
                )
            paths = self._articles[cache_key]
            self._checkpoint()
        except CitationTimeout as exc:
            self.timed_out = True
            return replace(
                self._base("timeout", text, citation, pin),
                act=act_folder,
                reason=str(exc),
            )
        except self.backend.cancelled_type:
            raise
        except Exception as exc:  # noqa: BLE001
            return replace(
                self._base("article_lookup_failed", text, citation, pin),
                act=act_folder,
                reason=str(exc)[:500],
            )

        if len(paths) == 1:
            return replace(
                self._base("resolved", text, citation, pin),
                path=paths[0],
                act=act_folder,
                reason="由法律名称与条号确定性解析；pin 为当前 HEAD 快照，不代表历史日期版本。",
            )
        if not paths:
            return replace(
                self._base("article_not_found", text, citation, pin),
                act=act_folder,
                reason=f"{act_folder} 中未找到第 {citation.article} 条"
                + (f"（{citation.branch}）" if citation.branch else "")
                + "；请用 list_provisions 核对目录。",
            )
        return replace(
            self._base("ambiguous_article", text, citation, pin),
            act=act_folder,
            candidates=paths,
            reason="同一条号对应多个文件，不能按目录顺序选择。",
        )


def resolve_citation(
    text: str,
    backend: ProvisionBackend,
    config: CitationConfig | None = None,
) -> CitationResolution:
    return CitationResolver(backend, config).resolve(text)
