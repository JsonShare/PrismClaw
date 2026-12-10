"""Expert-authored Markdown path and variable substitution."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from prismclaw.engine.experts.ingest.path_remap import (
    DEFAULT_REMAP_RULES,
    PathRemapRule,
    apply_path_remap,
    parse_remap_rules,
)
from prismclaw.engine.experts.manifest.substitution import (
    PRISMCLAW_PLUGIN_DATA,
    build_expert_variables,
    substitute_variables,
)

__all__ = ["apply_content_pipeline", "effective_remap_rules"]


def effective_remap_rules(porting: dict[str, Any] | None) -> list[PathRemapRule]:
    """Combine engine defaults with package-specific, ordered remap rules."""
    own = porting.get("remap") if isinstance(porting, dict) else None
    return list(DEFAULT_REMAP_RULES) + parse_remap_rules(own)


def apply_content_pipeline(
    body: str,
    *,
    install_path: Path,
    expert_data_dir: Path,
    skill_dir: Path | None,
    remap_rules: Sequence[PathRemapRule],
    ensure_expert_data_dir: Callable[[], None],
) -> str | None:
    """Apply path remapping followed by expert variable substitution.

    Return ``None`` when the body contains neither a remap source nor a
    variable placeholder, allowing callers to preserve the original object.
    """
    data_dir_placeholder = "${" + PRISMCLAW_PLUGIN_DATA + "}"
    remapped = apply_path_remap(body, remap_rules)
    if remapped == body and "${" not in body:
        return None
    if data_dir_placeholder in remapped:
        ensure_expert_data_dir()
    return substitute_variables(
        remapped,
        build_expert_variables(
            expert_root=install_path,
            expert_data_dir=expert_data_dir,
            skill_dir=skill_dir,
        ),
    )
