"""Inline package-local Markdown references into skill instructions."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import unquote

from prismclaw.engine.experts.manifest.substitution import (
    build_expert_variables,
    substitute_variables,
)
from prismclaw.schema.shared.utils import estimate_tokens

_logger = logging.getLogger(__name__)

_MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_BACKTICK_REF_RE = re.compile(r"`((?:\.\./)*references/[^`\n]+?\.md)`")
_PACKAGE_ROOT_MARKERS = frozenset({"agents", "skills"})


def _inline_caps() -> tuple[int, int]:
    """Lazily read inline budgets; retain the 2500/7500 fallback."""
    try:
        from prismclaw.infra.settings import load_settings

        caps = load_settings().agent.context.budget.subcaps
        return caps.doc_inline_min_chars, caps.doc_inline_max_chars
    except Exception:
        return 2500, 7500


def _reference_targets(body: str) -> list[str]:
    """Extract literal local Markdown links and backticked references.

    URLs, anchors and template placeholders are deliberately ignored. The
    original relative spelling is retained: stripping ``../`` would resolve
    package-root references against the skill directory instead.
    """
    candidates = [match.group(1).strip() for match in _MARKDOWN_LINK_RE.finditer(body)]
    candidates.extend(match.group(1).strip() for match in _BACKTICK_REF_RE.finditer(body))
    targets: set[str] = set()
    for raw in candidates:
        if raw.startswith("<") and raw.endswith(">"):
            raw = raw[1:-1].strip()
        raw = raw.split("#", 1)[0].strip()
        if not raw or "://" in raw or raw.startswith(("mailto:", "#", "file:")):
            continue
        if "<" in raw or ">" in raw or "{" in raw or "}" in raw:
            continue
        targets.add(unquote(raw))
    return sorted(targets)


def _package_root(skill_dir: Path) -> Path:
    """Return the expert package root, or the skill dir for global skills.

    A global skills directory is also named ``skills`` but must not become the
    root of all sibling assets. Only a directory with ``.plugin/plugin.json``
    identifies an expert package whose ``references/`` may be shared by its
    skills.
    """
    for candidate in skill_dir.parents:
        if candidate.name not in _PACKAGE_ROOT_MARKERS:
            continue
        package_root = candidate.parent
        if (package_root / ".plugin" / "plugin.json").is_file():
            return package_root
        break
    return skill_dir


def _resolve_reference(skill_dir: Path, raw: str) -> tuple[Path | None, str]:
    candidate = (skill_dir / raw).resolve()
    root = _package_root(skill_dir).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None, "path escapes package root"
    if not candidate.is_file() and raw.startswith("references/") and root != skill_dir:
        # 技能正文常用包根相对的 references/...，但技能也可以携带同名私有
        # references/。本地存在时优先本地；仅本地缺失才回退到专家包根。
        root_candidate = (root / raw).resolve()
        try:
            root_candidate.relative_to(root)
        except ValueError:
            return None, "path escapes package root"
        if root_candidate.is_file():
            return root_candidate, ""
    if not candidate.is_file():
        return candidate, "not found"
    return candidate, ""


def _display_name(skill_dir: Path, root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _inline_referenced_docs(body: str | None, skill_file_path: str | Path) -> str:
    """Inline readable package-local references mentioned by a skill.

    References may be relative to the skill directory (``references/a.md``)
    or reach the package root (``../../references/a.md``). Only Markdown files
    inside the resolved package are eligible. Budget or size skips are listed
    with an absolute path for an explicit follow-up read.
    """
    if not body or not skill_file_path:
        return body or ""
    skill_dir = Path(skill_file_path).parent
    if not skill_dir.is_dir():
        return body

    targets = _reference_targets(body)
    if not targets:
        return body

    root = _package_root(skill_dir).resolve()
    sections: list[str] = [
        body,
        "",
        "---",
        "# 已加载的参考文档",
        "",
        "以下参考文档已自动加载到你的上下文中。不要重复读取这些文件。",
        "",
    ]
    total_tokens = 0
    loaded_count = 0
    skipped: list[tuple[str, str, Path | None]] = []
    _max_single, max_total = _inline_caps()

    for raw in targets:
        ref_file, error = _resolve_reference(skill_dir, raw)
        if error:
            skipped.append((str(ref_file) if ref_file is not None else raw, error, ref_file))
            continue
        assert ref_file is not None
        display = _display_name(skill_dir, root, ref_file)
        try:
            content = ref_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            _logger.warning("skill_ref_load_failed path=%s err=%s", ref_file, exc)
            skipped.append((str(ref_file), "read error", ref_file))
            continue
        content = substitute_variables(
            content,
            build_expert_variables(expert_root=root, skill_dir=skill_dir),
        )
        file_tokens = estimate_tokens(content)
        if file_tokens > _max_single:
            skipped.append((str(ref_file), f"too large: ~{file_tokens} tokens", ref_file))
            continue
        if total_tokens + file_tokens > max_total:
            skipped.append((str(ref_file), "inline budget exceeded", ref_file))
            continue
        total_tokens += file_tokens
        sections.extend([f"## {display}", "", content, ""])
        loaded_count += 1

    if skipped:
        sections.extend(
            [
                "---",
                "以下参考文档未能自动加载。需要其中内容时，使用 `read` 读取"
                "下列绝对路径；若工具拒绝访问，将该缺失明确报告为材料不可读，"
                "不要声称已经阅读。",
                "",
            ]
        )
        for raw, reason, path in skipped:
            location = str(path) if path is not None else raw
            sections.append(f"- `{location}` ({reason})")
        sections.append("")

    if loaded_count == 0 and not skipped:
        return body
    _logger.info(
        "skill_refs_inlined skill_dir=%s loaded=%d skipped=%d total_tokens=%d",
        skill_dir,
        loaded_count,
        len(skipped),
        total_tokens,
    )
    return "\n".join(sections)
