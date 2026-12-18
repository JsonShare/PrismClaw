from __future__ import annotations

import difflib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from prismclaw.engine.execution.capabilities.catalog import (
    RuntimeCatalog,
    SkillCatalogEntry,
    SkillResolution,
)
from prismclaw.engine.execution.capabilities.view import SkillView
from prismclaw.engine.execution.skills.agent_adapter import (
    agent_manifest_to_skill_payload,
    build_agent_manifest_from_skill,
)
from prismclaw.engine.execution.skills.doc_inline import _inline_referenced_docs
from prismclaw.engine.execution.skills.expert_utils import _resolve_expert_name
from prismclaw.engine.execution.skills.profile_loader import _load_expert_profile
from prismclaw.engine.experts.registry.descriptors import SkillDescriptor
from prismclaw.engine.experts.registry.registry import DescriptorRegistry
from prismclaw.schema.services.skills import (
    McpPromptResolver,
    SkillExecutionStrategy,
    SkillIdentity,
    SkillInvocation,
    SkillInvocationState,
    SkillManifest,
    mcp_prompt_name,
)

logger = logging.getLogger(__name__)


def _coerce_allowed_tools(raw: object) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ValueError("skill allowed_tools must be a list of strings")
    return [item.strip() for item in raw if item.strip()]


def _render_skill_messages(
    *,
    skill_name: str,
    task_context: str,
    instructions: str,
    allowed_tools: list[str] | None,
    skill_dir: str | None = None,
) -> list[dict[str, Any]]:
    lines = [
        f"已激活技能：{skill_name}",
        "你已激活一个专用技能。下方指令是强制性的——请将其视为当前任务的执行契约。",
        "",
        "硬性规则（必须遵守，没有例外）：",
        "1. 只能使用技能指令中描述的脚本、命令、工具和工作流。"
        "这些是已获授权的实现方式，专为本任务编写。",
        "2. 不要编写自己的脚本替代技能脚本。"
        "例如：docx 技能提供了 runner.js，就不要写 python-docx 代码；"
        "xlsx 技能提供了脚本，就不要写 openpyxl 代码。",
        "3. 即使技能工作流看起来复杂或绕，也要严格遵循——"
        "这种复杂度正是该技能存在的理由。不要为了“简化”而重新造轮子。",
        "4. 技能指令引用了参考文件（references/*.md、assets/schemas/*.md）时，"
        "执行操作前先阅读这些文件，弄清脚本所需的确切输入；未引用则不必查找。",
    ]
    if skill_dir:
        lines.extend(
            [
                "",
                f"技能目录：{skill_dir}",
                "技能指令中的相对路径（例如 scripts/、references/、assets/）都相对于该目录；"
                "仅当指令确实引用了这些文件时才读取，并使用绝对路径运行其中命令"
                "（或先 cd 到该目录），不要在用户工作区根目录下查找它们。",
            ]
        )
    if allowed_tools:
        lines.append(
            "该技能激活期间内置工具限于以下工具："
            + "、".join(allowed_tools)
            + "；MCP 连接器工具不受此限，按当前可见工具列表正常使用。"
        )
    if task_context.strip():
        lines.extend(["", "任务上下文：", task_context.strip()])
    if instructions.strip():
        lines.extend(["", "技能指令：", instructions.strip()])
    return [{"role": "user", "content": "\n".join(lines)}]


def _coerce_skill_manifest(skill: object) -> SkillManifest:
    if isinstance(skill, SkillManifest):
        return skill
    return SkillManifest.model_validate(skill)


class SkillRuntime:
    def __init__(
        self,
        *,
        capability_catalog: RuntimeCatalog | None = None,
        mcp_prompt_resolver: McpPromptResolver | None = None,
        descriptor_registry: DescriptorRegistry | None = None,
        skill_parser: Callable[[str], SkillManifest] | None = None,
    ) -> None:
        self._capability_catalog = capability_catalog
        self._mcp_prompt_resolver = mcp_prompt_resolver
        self._descriptor_registry = descriptor_registry
        self._skill_parser = skill_parser

    def resolve_skill(
        self,
        skill_name: str,
        *,
        workspace_path: Path,
    ) -> SkillManifest | None:
        _ = workspace_path
        if self._capability_catalog is None:
            return None
        manifest = self._capability_catalog.resolve_skill_manifest(skill_name)
        if manifest is None:
            return None
        # frontmatter-only 扫描（项目级/专家包级统一）下 body 为 None；
        # resolve_skill 的调用语义就是"即将使用该技能"，因此在这里统一补载 body，
        # 避免 subagent preload 等消费者拿到空 body 静默跳过。
        return self._ensure_body_loaded(manifest)

    def list_skill_names(self, *, workspace_path: Path) -> list[str]:
        """Return the list of all currently available skill names."""
        _ = workspace_path
        if self._capability_catalog is None:
            return []
        entries = self._capability_catalog.list_skill_entries()
        return [e.name for e in entries]

    def _resolution_error_message(self, skill_name: str, resolution: SkillResolution | None) -> str:
        """activate_skill 失败时的路由消息——错误自带下一步指引，绝不自反。"""
        msg = f"Skill '{skill_name}' not found."
        if resolution is None or resolution.kind == "not_found":
            entries = (
                self._capability_catalog.list_skill_entries()
                if self._capability_catalog is not None
                else []
            )
            near = difflib.get_close_matches(
                skill_name, [entry.name for entry in entries], n=3, cutoff=0.6
            )
            if near:
                msg += f" 最接近的可用名称：{'；'.join(repr(name) for name in near)}。"
        msg += "用 skill_search 按主题检索，或直接使用通用工具（读写文件、搜索、编辑等）完成任务。"
        return msg

    def _descriptor_for_manifest(self, manifest: SkillManifest) -> SkillDescriptor | None:
        if self._descriptor_registry is None:
            return None
        return next(
            (
                descriptor
                for descriptor in self._descriptor_registry.skills.values()
                if descriptor.manifest is manifest
            ),
            None,
        )

    def _ensure_body_loaded(self, manifest: SkillManifest) -> SkillManifest:
        """如果 body 未加载（None，frontmatter-only 模式），
        从文件重新读取并更新注册表中的 manifest。

        直接操作 DescriptorRegistry 中的 manifest 引用
        （不是传入的 manifest 副本），确保后续所有消费者都能读到完整 body。

        调用链唯一入口：``build_skill_execution`` 在最开始调用此方法，
        后续所有 body 消费者（_resolve_instructions、build_agent_manifest_from_skill 等）
        无需再次守卫。
        """
        if manifest.body is not None:
            return manifest

        parse_skill_file = self._skill_parser
        if parse_skill_file is None:
            logger.error("skill_parser not injected; cannot load body for %s", manifest.name)
            return manifest

        try:
            full = parse_skill_file(manifest.file_path)
        except Exception as exc:
            logger.error("failed to load skill body on demand: %s (%s)", manifest.name, exc)
            return manifest

        # 执行延迟 content pipeline
        ctx = self._get_pipeline_context(manifest)
        processed_body = self._apply_delayed_pipeline(full, ctx)
        if processed_body is not None:
            full = full.model_copy(update={"body": processed_body})

        # 原地更新注册表中的 manifest：RuntimeCatalog 与 descriptor 共享同一对象，
        # 替换对象会让后续解析失去身份关联并重复加载。
        descriptor = self._descriptor_for_manifest(manifest)
        if descriptor is not None:
            manifest.body = full.body
            manifest.agent_config = full.agent_config
            logger.debug(
                "skill body loaded on demand: %s (%d chars)",
                manifest.name,
                len(full.body or ""),
            )
            # Token 上限告警：技能 body 过大时会挤占 LLM 上下文
            from prismclaw.schema.shared.utils import estimate_tokens

            body_tokens = estimate_tokens(full.body or "")
            if body_tokens > 10000:
                logger.warning(
                    "skill body exceeds token budget: %s (~%d tokens, recommended < 10000). "
                    "Large skill bodies consume significant LLM context.",
                    manifest.name,
                    body_tokens,
                )
            return manifest

        # 非 descriptor 技能（如 provider/MCP）直接返回完整 manifest。
        logger.warning("skill descriptor not found, returning full manifest: %s", manifest.name)
        return full

    def _get_pipeline_context(self, manifest: SkillManifest) -> dict[str, Any]:
        """从 DescriptorRegistry 获取 manifest 对应的 pipeline_context。"""
        descriptor = self._descriptor_for_manifest(manifest)
        if descriptor is not None:
            return descriptor.pipeline_context
        return dict(manifest.pipeline_context)

    def _apply_delayed_pipeline(self, manifest: SkillManifest, ctx: dict[str, Any]) -> str | None:
        """从 pipeline_context 重新执行 content pipeline。

        v5 渐进式披露：pipeline_context 在 _declarative_load.py 中保存，
        是纯 JSON 可序列化 dict，不含闭包。
        """
        if not ctx:
            return None

        from prismclaw.engine.experts.ingest.path_remap import PathRemapRule
        from prismclaw.engine.experts.loading.content_pipeline import apply_content_pipeline

        # 从 pipeline_context 恢复参数
        skill_dir = Path(manifest.file_path).parent if manifest.file_path else None
        if not ctx.get("install_path") or not ctx.get("expert_data_dir"):
            raise ValueError(f"incomplete content pipeline context for {manifest.name}")
        install_path = Path(ctx["install_path"])
        expert_data_dir = Path(ctx["expert_data_dir"])
        # 反序列化 remap_rules
        remap_rules = [
            PathRemapRule(source_prefix=r["source_prefix"], target_prefix=r["target_prefix"])
            for r in ctx.get("remap_rules", [])
        ]

        def _ensure_expert_data_dir() -> None:
            expert_data_dir.mkdir(parents=True, exist_ok=True)

        try:
            return apply_content_pipeline(
                manifest.body or "",
                install_path=install_path,
                expert_data_dir=expert_data_dir,
                skill_dir=skill_dir,
                remap_rules=remap_rules,
                ensure_expert_data_dir=_ensure_expert_data_dir,
            )
        except Exception as exc:
            logger.warning("delayed content pipeline failed for %s: %s", manifest.name, exc)
            return None

    def _resolve_instructions(
        self,
        manifest: SkillManifest,
        invocation: SkillInvocation,
    ) -> str:
        """Resolve the instruction text injected into the model context.

        Filesystem/expert skills carry their instructions in ``body``. MCP
        skills carry only discovery metadata in ``body``; the real content is
        fetched from the server via ``prompts/get`` at invocation time so
        prompt-template arguments are honored. A failed fetch raises — there
        is deliberately no fallback to the metadata body, which would
        silently inject a hollow skill.

        For filesystem/expert skills, any ``references/*.md`` paths mentioned
        in ``body`` are auto-inlined as an appendix so the LLM does not need
        to call ``read`` (which would fail with 'path escapes workspace' —
        skill files live outside the user workspace).

        v5 渐进式披露：调用方（build_skill_execution）已确保 body 已加载，
        此方法无需再次守卫空 body。
        """
        if manifest.source != "mcp":
            return _inline_referenced_docs(manifest.body, manifest.file_path)
        if self._mcp_prompt_resolver is None:
            raise RuntimeError(
                f"MCP 技能 '{manifest.name}' 无法调用：当前运行环境未接入 MCP prompt 解析器。"
            )
        arguments = (
            {key: str(value) for key, value in invocation.args.items()} if invocation.args else None
        )
        # Catalog names are namespaced ``{server}:{prompt}``; prompts/get
        # needs the raw prompt name.
        prompt_name = mcp_prompt_name(manifest.name, manifest.loaded_from)
        return self._mcp_prompt_resolver(manifest.loaded_from, prompt_name, arguments)

    def build_skill_execution(
        self,
        invocation: SkillInvocation,
        *,
        workspace_path: Path,
        resolved_entry: SkillCatalogEntry | None = None,
        skill_view: SkillView | None = None,
    ) -> SkillExecutionStrategy:
        resolution: SkillResolution | None = None
        if resolved_entry is not None:
            resolution = SkillResolution(kind="resolved", entry=resolved_entry)
        elif self._capability_catalog is not None:
            resolution = self._capability_catalog.resolve_skill_reference(invocation.skill_name)
        if resolution is None or resolution.kind != "resolved" or resolution.entry is None:
            raise LookupError(self._resolution_error_message(invocation.skill_name, resolution))
        manifest = _coerce_skill_manifest(resolution.entry.manifest)
        # v5 渐进式披露：确保 body 已加载（frontmatter-only 模式下 body 为空）
        # 必须在 _resolve_instructions 和 build_agent_manifest_from_skill 之前，
        # 因为两者都依赖 manifest.body 已填充
        if manifest.body is None and manifest.source != "mcp" and manifest.file_path:
            manifest = self._ensure_body_loaded(manifest)
        allowed_tools = _coerce_allowed_tools(manifest.allowed_tools)
        description = manifest.description or ""
        instructions = self._resolve_instructions(manifest, invocation)
        summary = f"Activated skill '{invocation.skill_name}'."
        if description:
            summary += f" {description}"
        skill_dir: str | None = None
        if manifest.source != "mcp" and manifest.file_path:
            skill_dir = str(Path(manifest.file_path).expanduser().resolve().parent)
        append_messages = _render_skill_messages(
            skill_name=invocation.skill_name,
            task_context=invocation.task_context,
            instructions=instructions,
            allowed_tools=allowed_tools,
            skill_dir=skill_dir,
        )
        subagent_manifest = None
        if manifest.execution_mode != "inline":
            agent_manifest = build_agent_manifest_from_skill(manifest)
            subagent_manifest = agent_manifest_to_skill_payload(agent_manifest)
            summary = (
                f"Prepared {manifest.execution_mode} execution plan for skill "
                f"'{invocation.skill_name}'."
            )
            if description:
                summary += f" {description}"
        resolved_expert_name = resolution.entry.expert_name or _resolve_expert_name(manifest)
        identity = SkillIdentity(
            name=manifest.name,
            expert_name=resolved_expert_name,
            origin=resolution.entry.origin,
        )
        invocation_state = SkillInvocationState(
            skill_name=invocation.skill_name,
            allowed_tools_override=allowed_tools,
            is_active=True,
            clear_after_terminal_result=True,
            identities=[identity],
            # 标准技能激活路径
            invocation_context="skill",
        )
        expert_descriptor = (
            self._descriptor_registry.by_name(resolved_expert_name)
            if self._descriptor_registry is not None and resolved_expert_name
            else None
        )
        expert_root = expert_descriptor.root_path if expert_descriptor is not None else None
        profile_text = _load_expert_profile(
            resolved_expert_name,
            expert_root=expert_root,
        )
        if profile_text:
            append_messages.append(
                {
                    "role": "user",
                    "content": f"## 专家包运行配置：{resolved_expert_name}\n\n{profile_text}",
                }
            )
        return SkillExecutionStrategy(
            skill_name=invocation.skill_name,
            execution_mode=manifest.execution_mode,
            allowed_tools=allowed_tools,
            subagent_manifest=subagent_manifest,
            append_messages=append_messages,
            summary=summary,
            invocation_state=invocation_state,
        )
