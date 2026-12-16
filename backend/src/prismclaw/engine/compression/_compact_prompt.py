from __future__ import annotations

import contextlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from prismclaw.engine.foundation.metrics import emit

logger = logging.getLogger(__name__)


def _strip_md_frontmatter(text: str) -> str:
    """Strip HTML comment blocks (<!-- ... -->) and YAML frontmatter (--- ... ---)
    from the head of an md prompt file.  Only strips a single leading block;
    does not touch inline comments.  Returns the remainder verbatim.

    compact_summary.md uses an HTML comment header for human-readable docs;
    we don't want that fed to the LLM as part of the prompt.
    """
    stripped = text.lstrip()
    if stripped.startswith("<!--"):
        end = stripped.find("-->")
        if end != -1:
            stripped = stripped[end + 3 :].lstrip()
    elif stripped.startswith("---"):
        # YAML frontmatter
        end = stripped.find("\n---", 3)
        if end == -1:
            end = stripped.find("---\n", 3)
        if end != -1:
            stripped = stripped[end + 4 :].lstrip()
    return stripped


# ──────────────────────────── No-Tools Preamble ────────────────────────────


# 给执行压缩 pass 的 LLM 的「禁止工具调用」前置指令。
# 某些模型（如带自适应思考的 Sonnet 4.6+）即使被要求返回纯文本
# 仍可能尝试工具调用，触发 prompt_too_long 风暴。
#
# 前置指令刻意追加到 **user message** 而非 system message，
# 避免扰动 system 侧的 prefix-cache 键。
NO_TOOLS_PREAMBLE = (
    "关键：只输出文本，不要调用任何工具。\n"
    "\n"
    "- 不要使用 `read`、`bash`、`grep`、`glob`、`edit`、`write` 或任何其他工具。\n"
    "- 你已经在上述对话中拥有所需的全部上下文。\n"
    "- 工具调用会被拒绝，并浪费你唯一的回合——你将无法完成任务。\n"
    "- 整个回答必须是纯文本：一个 <analysis> 块，后跟一个 <summary> 块。\n"
    "\n"
)

_METRIC_COMPACT_PREAMBLE_INJECTED = "compact.preamble_injected"


def inject_no_tools_preamble(messages: list[Any]) -> list[Any]:
    """Prepend ``NO_TOOLS_PREAMBLE`` to the first user message.

    Returns a new list; the input is not mutated.

    **不变量，不留开关**（SDD §3.3）：摘要器绝不调工具。原先有
    ``history.preamble_no_tools`` 可以让它调工具，但那个分支从未被打开过——
    让摘要器调工具意味着一次压缩可以花掉几十轮工具往返，而它只需要把已有
    消息压成文本。

    前置指令追加在 user message 而非 system message，
    避免扰动 system 侧的 prefix-cache 键。"""
    if not messages:
        return list(messages)
    preamble = NO_TOOLS_PREAMBLE
    out: list[Any] = []
    injected = False
    for msg in messages:
        if not injected and isinstance(msg, dict) and msg.get("role") == "user":
            content = msg.get("content")
            if isinstance(content, str):
                new_msg = {**msg, "content": f"{preamble}{content}"}
                out.append(new_msg)
                injected = True
                continue
        out.append(msg)
    if not injected:
        # No user message to extend — synthesize one at the head.
        out.insert(0, {"role": "user", "content": preamble})
    with contextlib.suppress(Exception):
        emit(_METRIC_COMPACT_PREAMBLE_INJECTED, 1.0, kind="counter")
    return out


# ──────────────────────────── 11-Section Prompt ───────────────────────────


# Regular expression used by ``strip_analysis_block`` to remove
# the draft <analysis>...</analysis> section from the LLM output.
# The pattern is intentionally case-insensitive (some models
# capitalize the tag) and non-greedy (so the first matching
# close-tag wins).
_ANALYSIS_BLOCK_RE = re.compile(
    r"<\s*analysis\s*>.*?<\s*/\s*analysis\s*>",
    re.IGNORECASE | re.DOTALL,
)

_METRIC_COMPACT_ANALYSIS_STRIPPED = "compact.analysis_stripped"
_METRIC_COMPACT_PROMPT_TOKENS = "compact.prompt_tokens"
_METRIC_COMPACT_OUTPUT_TOKENS = "compact.output_tokens"


def strip_analysis_block(text: str) -> str:
    """Remove the draft ``<analysis>...</analysis>`` block.

    The 11-section prompt asks the LLM to first reason privately in
    an ``<analysis>`` block and then emit the structured
    ``<summary>``.  The analysis is for the model's benefit; we do
    not want to store it (it bloats the summary) or bill tokens for
    it twice.

    Unclosed-tag defense (SDD context-governance W5): a truncated
    generation can emit ``<analysis>`` without the closing tag. A
    dangling opener is never legitimate summary content — everything
    from it to the end of the text is dropped.
    """
    if not text:
        return text
    stripped, n = _ANALYSIS_BLOCK_RE.subn("", text)
    if n > 0:
        with contextlib.suppress(Exception):
            emit(_METRIC_COMPACT_ANALYSIS_STRIPPED, float(n), kind="counter")
        # Trim leading/trailing blank lines that the removal left
        # behind so the stored summary is clean.
        return stripped.strip()
    # No closed block — check for a dangling opener (truncated reasoning).
    open_match = re.search(r"<\s*analysis\s*>", stripped, re.IGNORECASE)
    if open_match:
        return stripped[: open_match.start()].strip()
    return text


# ──────────────────── 压缩生命周期：逐代输入与续接语 ────────────────────


@dataclass(frozen=True, slots=True)
class CompactionPromptInputs:
    """一次压缩摘要的逐代输入（SDD §4.2 / 验收 30/31）。

    文件清单按代际继承：新一代的 ``read_files`` 是历史各代并集，
    ``modified_files`` 同理；``will_retry`` 决定续接语采用哪种语气。
    """

    read_files: tuple[str, ...] = ()
    modified_files: tuple[str, ...] = ()
    will_retry: bool = False


# 续接语两种语气，互斥使用（验收 31）：自动重试后是「继续执行」，
# 手动 /compact 是「陈述摘要」，混用会让模型误判自己是否处于重试中。
_CONTINUATION_INSTRUCTIONAL = (
    "上一条消息是压缩前的对话摘要。继续完成当前任务：从上次中断处接着做，"
    "不要重复已完成的工作，也不要重新向我确认已经确认过的内容。"
)
_CONTINUATION_DESCRIPTIVE = "以上是此前对话的压缩摘要，作为后续工作的背景。请基于它继续。"


def build_continuation_phrase(*, will_retry: bool) -> str:
    """按 ``will_retry`` 产出续接语：True 指令式 / False 陈述式。"""
    return _CONTINUATION_INSTRUCTIONAL if will_retry else _CONTINUATION_DESCRIPTIVE


def _resolve_prompt_template(
    template: str | None,
    *,
    default_path: Path,
    config_label: str,
) -> str:
    """Resolve the configured prompt template into prompt text.

    ``template`` has two shapes:

    1. ``None`` / empty → read ``default_path`` (the bundled
       ``compact_summary.md``, which is the single source of truth) and
       strip its HTML comment header.  A missing file is a deployment
       error, so ``FileNotFoundError`` propagates to the caller.
    2. A non-empty string → a value containing a newline is treated as
       an inline template and returned verbatim; a single-line value is
       treated as a path (relative paths resolve against ``default_path``'s
       parent).  If that path cannot be read, the literal string itself
       is used instead.

    ``config_label`` is used only for diagnostic messages on the path
    fallback in shape 2.
    """
    if not template or not isinstance(template, str):
        # default_path 是单一真相源（R4: compact_summary 模板单份化）
        return _strip_md_frontmatter(default_path.read_text(encoding="utf-8"))
    # Heuristic: multi-line inputs are always inline.  Single-line
    # inputs: try to read as a filesystem path; on failure, treat
    # the value as an inline template.  This is more permissive than
    # "contains a format placeholder" — a single-line marker
    # ("CUSTOM-PROMPT-MARKER") is still a valid inline template.
    if "\n" in template:
        return template
    candidate = Path(template)
    if not candidate.is_absolute():
        candidate = default_path.parent / template
    try:
        return _strip_md_frontmatter(candidate.read_text(encoding="utf-8"))
    except OSError as exc:
        logger.debug(
            "prompt_template.inline_used label=%s value=%s err=%s",
            config_label,
            template,
            exc,
        )
        return template


def resolve_compact_prompt() -> str:
    """随包发布的 11 段摘要模板正文。

    单一来源：prompts/compact_summary.md。原先还有 history.prompt.template
    覆写通道（多行当内联正文、单行当路径去读文件），靠"含不含换行"猜意图——
    运维写一句单词正文就会被当成相对路径。模板属产品语义，随包发布即可；
    history.prompt.enabled 这个"能关掉摘要模板"的开关同样删掉：关掉它只会让
    摘要退化成 HARDENED_SUMMARIZER_SYSTEM_PROMPT，没有任何部署需要这个状态。
    """
    default_path = Path(__file__).resolve().parent / "prompts" / "compact_summary.md"
    return _strip_md_frontmatter(default_path.read_text(encoding="utf-8"))
