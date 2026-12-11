from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.engine.subagent.definition.manifest import AgentManifest
    from prismclaw.engine.toolkit.registry.tool_runtime import ToolContext

from prismclaw.engine.execution.skills.scope_activation import resolve_preload_in_scope
from prismclaw.engine.subagent.shared_types import PreloadedSkillContext
from prismclaw.schema.services.skills import SkillManifest

logger = logging.getLogger(__name__)


def coerce_preloaded_skill_manifest(raw: object, *, skill_name: str) -> SkillManifest:
    if isinstance(raw, SkillManifest):
        return raw
    try:
        return SkillManifest.model_validate(raw)
    except Exception as exc:
        raise ValueError(f"预加载技能 {skill_name!r} 生成了无效的清单数据") from exc


def render_preloaded_skill_catalog(skills: list[SkillManifest]) -> str:
    if not skills:
        return ""
    lines = [
        "已预加载技能目录：",
        "以下技能已作为配套工作流上下文提供。",
    ]
    for skill in skills:
        description = skill.description.strip()
        location = skill.file_path.strip()
        item = f"- {skill.name}"
        if description:
            item += f"：{description}"
        lines.append(item)
        if location:
            lines.append(f"  位置：{location}")
    return "\n".join(lines).strip()


def render_preloaded_skill_instructions(skills: list[SkillManifest]) -> str:
    if not skills:
        return ""
    rendered: list[str] = [
        "已预加载技能指令：",
        "以下技能指令作为额外的执行指导。",
    ]
    for skill in skills:
        description = skill.description.strip()
        instructions = skill.body.strip() if skill.body else ""
        rendered.extend(
            [
                "",
                f"[{skill.name}]",
                *(["描述：" + description] if description else []),
                "指令：",
                instructions,
            ]
        )
    return "\n".join(rendered).strip()


def compose_subagent_system_prompt(
    *,
    system_prompt: str,
    preload_catalog_block: str,
    preload_instructions_block: str,
    memory_block: str,
) -> str:
    parts = [system_prompt.strip()]
    if preload_catalog_block:
        parts.append(preload_catalog_block)
    if preload_instructions_block:
        parts.append(preload_instructions_block)
    if memory_block:
        parts.append(memory_block)
    return "\n\n".join(part for part in parts if part).strip()


def resolve_preloaded_skill_context(
    *,
    parent_ctx: ToolContext,
    manifest: AgentManifest,
    skill_runtime: object,
) -> PreloadedSkillContext:
    # AgentManifest 的运行时预加载字段是 preload_skills。
    declared = getattr(manifest, "preload_skills", None)
    names: list[str] = []
    for raw_name in declared or []:
        if isinstance(raw_name, str):
            name = raw_name.strip()
            if name and name not in names:
                names.append(name)
    if not names:
        return PreloadedSkillContext(
            manifests=[],
            catalog_block="",
            instructions_block="",
        )
    if skill_runtime is None:
        raise RuntimeError("skill_runtime is required when preload_skills requests preloads")
    view = parent_ctx.skill_view()
    resolved_manifests: list[SkillManifest] = []
    scope = getattr(parent_ctx, "session_scope", None)
    owner = getattr(scope, "owner", None)
    for skill_name in names:
        resolved = resolve_preload_in_scope(view, skill_name, owner=owner)
        if resolved is None:
            raise LookupError(f"Skill '{skill_name}' not found in the current SkillView.")
        skill = coerce_preloaded_skill_manifest(resolved, skill_name=skill_name)
        # body 未加载（frontmatter-only）时按需从文件读取
        if skill.body is None and skill.file_path:
            ensure_loaded = getattr(skill_runtime, "_ensure_body_loaded", None)
            if callable(ensure_loaded):
                try:
                    skill = ensure_loaded(skill)
                except Exception as exc:
                    logger.warning("failed to load preloaded skill body: %s (%s)", skill.name, exc)
        from prismclaw.engine.execution.skills.doc_inline import _inline_referenced_docs

        skill = skill.model_copy(
            update={
                "body": _inline_referenced_docs(
                    skill.body or "", skill.file_path or ""
                )
            }
        )
        instructions = (skill.body or "").strip()
        if not instructions:
            raise ValueError(f"preloaded skill {skill_name!r} does not define any instructions")
        resolved_manifests.append(skill)
    catalog_block = render_preloaded_skill_catalog(resolved_manifests)
    instructions_block = render_preloaded_skill_instructions(resolved_manifests)
    from prismclaw.schema.shared.utils import estimate_tokens

    preload_tokens = estimate_tokens(catalog_block) + estimate_tokens(instructions_block)
    if preload_tokens > 32_000:
        logger.warning(
            "subagent.preload_budget_exceeded name=%s skills=%d tokens=%d",
            manifest.name,
            len(resolved_manifests),
            preload_tokens,
        )
    return PreloadedSkillContext(
        manifests=resolved_manifests,
        catalog_block=catalog_block,
        instructions_block=instructions_block,
    )
