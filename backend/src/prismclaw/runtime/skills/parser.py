from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import yaml

from prismclaw.schema.agent.domains import (
    FM,
    SkillExecutionMode,
    _exe_mode_normalize,
    exe_mode_valid_values,
)
from prismclaw.schema.services.skills import (
    SkillAgentConfig,
    SkillManifest,
    SkillRequirements,
)
from prismclaw.schema.shared import _extract_frontmatter
from prismclaw.schema.shared.exceptions import SkillParseError

logger = logging.getLogger(__name__)


__all__ = ["parse_skill_file", "parse_skill_frontmatter", "_extract_frontmatter"]


def _parse_requirements(skill_meta: dict[str, Any]) -> SkillRequirements:
    raw_requires = skill_meta.get(FM.META__REQUIRES, {})
    if raw_requires is None:
        raw_requires = {}
    if not isinstance(raw_requires, dict):
        raise SkillParseError("metadata.prismclaw.requires 必须是映射")
    requires: dict[str, Any] = raw_requires
    raw_python = requires.get(FM.R__PYTHON, [])
    if raw_python is None:
        raw_python = []
    if not isinstance(raw_python, list):
        raise SkillParseError("metadata.prismclaw.requires.python 必须是数组")
    python: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_python:
        if isinstance(item, str):
            package = item.strip()
            import_name = package.replace("-", "_")
        elif isinstance(item, dict):
            unknown = set(item) - {"package", "import", "import_name"}
            if unknown:
                fields = ", ".join(sorted(map(str, unknown)))
                raise SkillParseError(f"Python 依赖含未知字段：{fields}")
            raw_package = item.get("package")
            raw_import = item.get("import", item.get("import_name"))
            if not isinstance(raw_package, str) or not isinstance(raw_import, str):
                raise SkillParseError("Python 依赖的 package/import 必须是字符串")
            package = raw_package.strip()
            import_name = raw_import.strip()
        else:
            raise SkillParseError("Python 依赖必须是包名字符串或 {package, import} 对象")
        if not package or not import_name:
            raise SkillParseError("Python 依赖必须同时提供 package 与 import")
        key = (package, import_name)
        if key in seen:
            raise SkillParseError(f"Python 依赖重复：{package} → {import_name}")
        seen.add(key)
        python.append({"package": package, "import_name": import_name})
    return SkillRequirements(
        bins=requires.get(FM.R__BINS, []),
        any_bins=requires.get(FM.R__ANY_BINS, []),
        env=requires.get(FM.R__ENV, []),
        os=skill_meta.get(FM.META__OS, []),
        python=python,
    )


def _coerce_string_list(raw: object) -> list[str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        values = [item.strip() for item in re.split(r"[,\s]+", raw) if item.strip()]
        return values
    if not isinstance(raw, list):
        raise SkillParseError(
            f"expected a list or comma-separated string, got {type(raw).__name__}"
        )
    if any(not isinstance(item, str) for item in raw):
        raise SkillParseError("list entries must be strings")
    return [item.strip() for item in raw if item.strip()]


def _coerce_optional_int(raw: object) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _coerce_optional_float(raw: object) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    return None


def _parse_execution_mode(
    frontmatter: dict[str, Any],
    skill_meta: dict[str, Any],
    file_path_str: str,
) -> SkillExecutionMode:
    """读 execution_mode(含 metadata.prismclaw.execution_mode)并归一化为 SkillExecutionMode 枚举。

    兼容同义词(agent→SUBAGENT / workflow→FORK / sub-agent / forked 等);若值非法则抛
    SkillParseError,输出信息里直接列出合法值+同义词。
    """
    raw = (
        frontmatter.get(FM.EXECUTION_MODE)
        or skill_meta.get(FM.META__EXECUTION_MODE)
        or SkillExecutionMode.INLINE
    )
    mode = _exe_mode_normalize(raw)
    if isinstance(raw, str) and raw.strip():
        norm = raw.strip().lower().replace("-", "_")
        # _exe_mode_normalize 对任何输入都有返回,若既不是规范值也不在 synonym 中 → INLINE(兜底)
        # 这里要判断兜底是不是非法值:既不是规范值也不是 synonym 也不是空
        if mode is SkillExecutionMode.INLINE and norm != "inline":
            is_synonym = norm in {
                k.replace("-", "_")
                for k in ("agent", "workflow", "sub-agent", "sub_agent", "forked")
            }
            if not is_synonym:
                valid = ", ".join(exe_mode_valid_values())
                raise SkillParseError(
                    f"execution_mode must be one of: {valid} (got {raw!r})",
                    file_path=file_path_str,
                )
    return mode


def _parse_agent_config(
    frontmatter: dict[str, Any], skill_meta: dict[str, Any]
) -> SkillAgentConfig | None:
    raw_agent = (
        frontmatter.get(FM.AGENT)
        or frontmatter.get(FM.SUBAGENT)
        or skill_meta.get(FM.AGENT)
        or skill_meta.get(FM.SUBAGENT)
    )
    if raw_agent is not None and not isinstance(raw_agent, dict):
        return None
    agent = dict(raw_agent or {})
    name_val = agent.get(FM.A__NAME)
    desc_val = agent.get(FM.A__DESCRIPTION)
    model_val = agent.get(FM.A__MODEL)
    max_turns_val = agent.get(FM.A__MAX_TURNS)
    timeout_val = agent.get(FM.A__TIMEOUT_SECONDS)
    has_explicit_agent_fields = any(
        value is not None
        for value in (
            name_val,
            desc_val,
            model_val,
            max_turns_val,
            timeout_val,
        )
    )
    if not has_explicit_agent_fields:
        return None
    return SkillAgentConfig(
        name=name_val if isinstance(name_val, str) else None,
        description=desc_val if isinstance(desc_val, str) else "",
        model=model_val if isinstance(model_val, str) else None,
        max_turns=_coerce_optional_int(max_turns_val),
        timeout_seconds=_coerce_optional_float(timeout_val),
    )


_PARSE_CACHE_MAX = 512
# (resolved_path, mtime_ns, size) → (frontmatter, body, file_path_str)
# list_skills() 每轮都会被能力装配/技能激活调用；技能文件在运行期几乎不变，
# 用 (mtime, size) 作为失效键可以跳过重复的 read_text + YAML 解析。
_parse_cache: dict[tuple[str, int, int], tuple[dict[str, Any], str, str]] = {}


def _parse_skill_common(
    path: str | Path,
    *,
    fallback_name: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    """读取 SKILL.md 并解析 frontmatter，返回 (frontmatter_dict, body, file_path_str)。

    被 parse_skill_file 和 parse_skill_frontmatter 共享，消除重复。
    命中 _parse_cache 时返回 frontmatter 的浅拷贝——上层构建 manifest 时只读
    该 dict，浅拷贝避免多个 manifest 共享同一份可变映射。
    """
    resolved = Path(path).resolve()
    file_path_str = str(resolved)

    try:
        stat = resolved.stat()
        cache_key: tuple[str, int, int] | None = (
            file_path_str,
            stat.st_mtime_ns,
            stat.st_size,
        )
    except OSError:
        cache_key = None

    if cache_key is not None:
        cached = _parse_cache.get(cache_key)
        if cached is not None:
            return dict(cached[0]), cached[1], cached[2]

    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise SkillParseError(str(exc), file_path=file_path_str) from exc

    try:
        frontmatter_str, body = _extract_frontmatter(content)
    except SkillParseError as exc:
        raise SkillParseError(exc.message, file_path=file_path_str) from exc

    try:
        frontmatter: dict[str, Any] = yaml.safe_load(frontmatter_str)
    except yaml.YAMLError as exc:
        raise SkillParseError(f"Invalid YAML: {exc}", file_path=file_path_str) from exc

    if not isinstance(frontmatter, dict):
        raise SkillParseError("Frontmatter is not a YAML mapping", file_path=file_path_str)

    if cache_key is not None:
        if len(_parse_cache) >= _PARSE_CACHE_MAX:
            _parse_cache.clear()
        _parse_cache[cache_key] = (frontmatter, body, file_path_str)

    return frontmatter, body, file_path_str


def _build_manifest_from_frontmatter(
    frontmatter: dict[str, Any],
    file_path_str: str,
    *,
    fallback_name: str | None = None,
    parent_dir_name: str | None = None,
    body: str | None = None,
) -> SkillManifest:
    """从已解析的 frontmatter dict 构建 SkillManifest。"""
    explicit_name = frontmatter.get(FM.NAME)
    if isinstance(explicit_name, str) and explicit_name.strip():
        name = explicit_name
    elif fallback_name:
        name = fallback_name
    else:
        name = parent_dir_name or "unknown"
    description: str = frontmatter.get(FM.DESCRIPTION, "")

    skill_meta: dict[str, Any] = (
        (frontmatter.get(FM.META, {}) or {}).get(FM.META__PRISMCLAW, {})
    ) or {}
    _raw_tools = frontmatter.get(FM.ALLOWED_TOOLS)
    if _raw_tools is None:
        _raw_tools = skill_meta.get(FM.META__ALLOWED_TOOLS)
    if _raw_tools is None and "allowed-tools" in frontmatter:
        _raw_tools = frontmatter.get("allowed-tools")
        logger.info("frontmatter: alias 'allowed-tools' → 'allowed_tools'")
    allowed_tools = _coerce_string_list(_raw_tools)
    execution_mode = _parse_execution_mode(frontmatter, skill_meta, file_path_str)
    agent_config = _parse_agent_config(frontmatter, skill_meta)

    requirements = _parse_requirements(skill_meta)
    emoji: str | None = skill_meta.get(FM.META__EMOJI)
    paths = _coerce_string_list(frontmatter.get(FM.PATHS))
    _raw_editable = frontmatter.get(FM.EDITABLE)
    editable = _raw_editable if isinstance(_raw_editable, bool) else False

    # 交付契约名在此只做「非空字符串」形态校验；名字是否已注册由
    # RunPreparer 在 run 启动时用契约注册表裁决，runtime 层不反向依赖 engine。
    _raw_contract = frontmatter.get(FM.DELIVERY_CONTRACT)
    delivery_contract: str | None = None
    if _raw_contract is not None:
        if not isinstance(_raw_contract, str) or not _raw_contract.strip():
            raise SkillParseError(
                "delivery_contract must be a non-empty string",
                file_path=file_path_str,
            )
        delivery_contract = _raw_contract.strip()

    # 未知字段告警：检测 frontmatter 中不被识别的顶级键
    # name_zh 是显示用元数据：写入 SkillManifest.name_zh
    # 供 UI 与提示词展示，不参与目录键、斜杠手势或 hook matcher 的查找。
    _known_fm_keys: set[str] = {
        "name",
        "description",
        "body",
        "category",
        "paths",
        "execution_mode",
        "allowed_tools",
        "allowed-tools",
        "agent",
        "subagent",
        "metadata",
        "editable",
        "argument_hint",
        "references",
        "tags",
        "author",
        "version",
        "name_zh",
        "homepage",
        "keywords",
        "license",
        "delivery_contract",
    }
    _unknown = set(frontmatter.keys()) - _known_fm_keys
    if _unknown:
        logger.warning(
            "SKILL %s: unknown frontmatter keys %s will be ignored",
            name,
            sorted(_unknown),
        )

    return SkillManifest(
        name=name,
        name_zh=frontmatter.get("name_zh"),
        description=description,
        body=body,
        file_path=file_path_str,
        allowed_tools=allowed_tools,
        execution_mode=execution_mode,
        agent_config=agent_config,
        requirements=requirements,
        emoji=emoji,
        paths=paths,
        category=frontmatter.get(FM.CATEGORY),
        delivery_contract=delivery_contract,
        editable=editable,
    )


def parse_skill_file(
    path: str | Path,
    *,
    fallback_name: str | None = None,
) -> SkillManifest:
    return _parse_manifest(path, load_body=True, fallback_name=fallback_name)


def parse_skill_frontmatter(
    path: str | Path,
    *,
    fallback_name: str | None = None,
) -> SkillManifest:
    """仅解析 SKILL.md 的 YAML frontmatter，不加载 body。

    与 parse_skill_file() 的区别是 body=None；两者都不从正文推断子技能预加载。

    body 在首次引用时通过 SkillRuntime._ensure_body_loaded() 按需加载。
    """
    return _parse_manifest(path, load_body=False, fallback_name=fallback_name)


# ---------------------------------------------------------------------------
# Manifest 级缓存 — 解析结果的复用边界
# ---------------------------------------------------------------------------
#
# ``_parse_cache`` 只缓存「读文件 + YAML 解析」；每次调用仍会重建 manifest、
# 重跑未知字段告警。``list_skills()`` 是能力装配/技能激活的每轮入口，
# 同一文件在一次进程生命周期里会被反复扫描（日志里 476 条重复
# ``unknown frontmatter keys`` 即此）。
#
# 这一层按 **内容身份**（path, mtime_ns, size, 是否加载 body）缓存**已构建
# 的 manifest**：文件不变则解析、告警、body 提取全部只发生一次；文件一改
# （mtime/size 变化）自动 miss 并重建。缓存值保存一份深拷贝作为「原始
# 快照」，每次返回新的深拷贝——manifest 是可变的（discovery 会写
# source/loaded_from，技能运行时可能更新 body），共享引用会造成跨调用
# 污染。

_MANIFEST_CACHE_MAX = 512
_manifest_cache: dict[tuple[str, int, int, bool, str | None], SkillManifest] = {}


def _parse_manifest(
    path: str | Path,
    *,
    load_body: bool,
    fallback_name: str | None,
) -> SkillManifest:
    try:
        resolved = Path(path).resolve()
        stat = resolved.stat()
        cache_key: tuple[str, int, int, bool, str | None] | None = (
            str(resolved),
            stat.st_mtime_ns,
            stat.st_size,
            load_body,
            fallback_name,
        )
    except OSError:
        cache_key = None

    if cache_key is not None:
        cached = _manifest_cache.get(cache_key)
        if cached is not None:
            return cached.model_copy(deep=True)

    frontmatter, body, file_path_str = _parse_skill_common(path, fallback_name=fallback_name)
    manifest = _build_manifest_from_frontmatter(
        frontmatter,
        file_path_str,
        fallback_name=fallback_name,
        parent_dir_name=Path(path).resolve().parent.name,
        body=body if load_body else None,
    )

    if cache_key is not None:
        if len(_manifest_cache) >= _MANIFEST_CACHE_MAX:
            _manifest_cache.clear()
        # 存快照，避免后续调用方对返回对象的原地修改污染缓存。
        _manifest_cache[cache_key] = manifest.model_copy(deep=True)
    return manifest