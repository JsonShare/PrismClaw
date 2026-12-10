"""Load the operating profile from the resolved expert package only."""

from __future__ import annotations

from pathlib import Path


def _load_expert_profile(
    expert_name: str | None,
    *,
    expert_root: Path | None = None,
) -> str | None:
    """Read ``PLUGIN.md`` (or its lowercase/README variants) in this package.

    ``expert_root`` comes from the descriptor selected for the current skill.
    No name-based search across global assets or the repository is allowed:
    temporary and same-named packages must not read another package's profile.
    """
    if not expert_name or expert_root is None:
        return None

    for filename in ("PLUGIN.md", "plugin.md", "README.md"):
        candidate = expert_root / filename
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            return text
    return None
