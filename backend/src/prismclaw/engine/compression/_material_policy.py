from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal

from prismclaw.engine.compression._helpers import _result_text
from prismclaw.engine.foundation.tool_output import resolve_max_output_chars
from prismclaw.engine.toolkit.registry.tool_classification import is_network_read_tool
from prismclaw.schema.content.content_types import ToolResult
from prismclaw.schema.content.context import ContextBlock

if TYPE_CHECKING:
    from prismclaw.engine.execution.loop.deps import AgentRunnerDeps

ResultMaterialType = Literal[
    "command_output",
    "retrieval_list",
    "long_web_page",
    "document_extraction",
    "structured_dataset_preview",
    "generic_text",
]

_MATERIAL_TYPES: tuple[ResultMaterialType, ...] = (
    "command_output",
    "retrieval_list",
    "long_web_page",
    "document_extraction",
    "structured_dataset_preview",
    "generic_text",
)

RESULT_MATERIAL_CAPS: Final[dict[str, tuple[int | None, int, int | None]]] = {
    "command_output": (None, 3, None),
    "retrieval_list": (10_000, 4, 2_200),
    "long_web_page": (12_000, 1, 1_800),
    "document_extraction": (11_000, 2, 2_000),
    "structured_dataset_preview": (8_000, 0, 1_600),
    "generic_text": (10_000, 5, 2_200),
}
"""默认档材料策略表：``{material_type: (per_result_ceiling, aggregate_priority, recent_chars)}``。

- ``per_result_ceiling``：每结果字符上限的封顶值，实际取
  ``min(per_result_cap, ceiling)``；``None`` 表示不封顶（command_output 沿用
  工具自身 max_output_chars 解析出的 per_result_cap）。
- ``aggregate_priority``：聚合裁剪排序优先级，**数值越小越优先保留**（0 最高）。
- ``recent_chars``：近期结果保留字符；``None`` 表示按 ``RESULT_COMMAND_RECENT_*``
  从 per_result_cap 推导（仅 command_output）。
"""

RESULT_MATERIAL_SQUEEZE_CAPS: Final[dict[str, tuple[int, int, int, int, int, int]]] = {
    # 字段顺序：cap_floor, cap_multiplier, aggregate_priority,
    #           recent_floor, recent_multiplier, recent_divisor
    "command_output": (1_000, 1, 5, 700, 1, 2),
    "retrieval_list": (1_200, 2, 2, 700, 1, 1),
    "long_web_page": (1_400, 2, 1, 800, 1, 1),
    "document_extraction": (1_400, 2, 1, 800, 1, 1),
    "structured_dataset_preview": (1_000, 1, 0, 700, 1, 2),
    "generic_text": (1_200, 2, 4, 700, 1, 1),
}
"""挤压档材料策略表（context block 聚合），六元组顺序固定：

``(cap_floor, cap_multiplier, aggregate_priority, recent_floor, recent_multiplier, recent_divisor)``

- ``per_result_chars = max(cap_floor, base_cap * cap_multiplier)``
- ``aggressive_chars = max(recent_floor, base_cap * recent_multiplier // recent_divisor)``
- ``base_cap = max(RESULT_SQUEEZE_BASE_CAP_FLOOR, aggregate_budget_chars // max(1, block_count))``

倍数字段存 1 或 2 而不是结果值：``base_cap`` 随轮次浮动，材料之间的相对宽紧
（检索/网页/文档 ×2，命令输出与数据集 ×1）才是策略本身。
"""

RESULT_COMMAND_RECENT_MIN_CHARS: Final = 1_200
"""command_output 近期结果保留字符的下界（bash 输出需要的上下文末尾）。"""

RESULT_COMMAND_RECENT_DIVISOR: Final = 3
"""command_output 近期保留字符 = per_result_cap // 本除数（再被上下界夹紧）。"""

RESULT_COMMAND_RECENT_MAX_CHARS: Final = 6_000
"""command_output 近期结果保留字符的上界，防止大 cap 下近期段吃掉整条预算。"""

RESULT_MIN_PER_RESULT_CHARS: Final = 500
"""单条结果 per_result_chars 的绝对下界（默认档封顶后再夹一次）。"""

RESULT_MIN_AGGRESSIVE_CHARS: Final = 600
"""aggressive_chars（近期段保留字符）的绝对下界。"""

RESULT_SQUEEZE_BASE_CAP_FLOOR: Final = 800
"""挤压档每个 block 分得 base_cap 的下界，避免聚合预算小时结果区消失。"""

RESULT_SNIFF_MIN_PIPE_ROWS: Final = 3
"""被判定为表格的最小竖线行数（每行 ≥ RESULT_SNIFF_MIN_PIPE_CELLS 个 ``|``）。"""

RESULT_SNIFF_MIN_PIPE_CELLS: Final = 3
"""竖线行算作表格行所需的 ``|`` 个数下界（≈3 列）。"""

RESULT_SNIFF_MIN_CSV_ROWS: Final = 5
"""被判定为 CSV 的最小行数（每行 ≥ RESULT_SNIFF_MIN_CSV_COMMAS 个 ``,``）。"""

RESULT_SNIFF_MIN_CSV_COMMAS: Final = 4
"""CSV 行算作数据行所需的 ``,`` 个数下界（≈5 列），比竖线严一档避免散文误判。"""


def coerce_result_material_type(value: object) -> ResultMaterialType:
    """把持久化产物里的字符串材料类型收敛到 Literal，未知值归 generic_text。"""
    for candidate in _MATERIAL_TYPES:
        if candidate == value:
            return candidate
    return "generic_text"


@dataclass(frozen=True)
class ResultCompactionPolicy:
    material_type: ResultMaterialType
    per_result_chars: int
    aggregate_priority: int
    aggressive_chars: int


# 源代码 / 标记类 / 配置类扩展名。read 工具读到这些文件时，结果归
# generic_text：该 material type 在 _semantic_compress.py 没有 reducer，
# 走无损 head/tail 截断而不是"取以 ':' 结尾的行"的文档启发式摘要——
# 后者对源码严重退化（Python 源码行极少以 ':' 结尾且多数 <40 字符），
# 是 read 同参重读死循环故障的根因。
_SOURCE_CODE_SUFFIXES = frozenset(
    {
        # 源代码
        ".py",
        ".pyi",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".h",
        ".cpp",
        ".cc",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".m",
        ".mm",
        ".scala",
        ".clj",
        ".ex",
        ".exs",
        ".erl",
        ".hs",
        ".lua",
        ".pl",
        ".pm",
        ".r",
        ".dart",
        ".zig",
        ".vue",
        ".svelte",
        ".astro",
        # 脚本 / 构建
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".sql",
        ".gradle",
        ".cmake",
        ".mk",
        ".makefile",
        ".proto",
        ".thrift",
        ".tf",
        ".tfvars",
        # 标记 / 样式
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".less",
        # 数据 / 配置
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".xml",
        ".env",
    }
)

# 结构化 Office 格式：read 读到这些文件时输出带编辑锚点的文本（非散文），
# 语义摘要器会破坏锚点，必须走 generic_text 的无损截断。
_STRUCTURED_OFFICE_SUFFIXES = frozenset({".xlsx", ".pptx"})

# 已知"文档"扩展名：read 读到这些扩展名时归 document_extraction
# （散文提取摘要）。不在此集合的未知扩展名（.txt/.log/…）也走
# 内容嗅探兜底，避免把源码误摘。注意：
#   - .html/.htm 在上面的源码集合里，判定顺序源码优先，故不在此重复
#     （重复会被静默忽略，形成假配置）。
#   - .doc/.ppt 不可读（read 直接报「另存为 .docx/.pptx」），不列。
_DOCUMENT_SUFFIXES = frozenset(
    {
        ".md",
        ".markdown",
        ".rst",
        ".docx",
        ".pdf",
        ".rtf",
        ".epub",
        ".odt",
        ".ods",
        ".odp",
        ".ofd",
        ".mhtml",
        ".mht",
        ".csv",
        ".tsv",
        ".xls",
        ".txt",
    }
)

# 无扩展名 / 未知扩展名文件的内容兜底：前 200 字符内命中源码特征才
# 归 generic_text。保守集合，避免把散文 Markdown 误判为源码（误判的
# 后果也仅是"不做文档摘要"，无损截断仍然保底）。
_SOURCE_CODE_SNIFF_PATTERNS = (
    "def ",
    "class ",
    "import ",
    "from ",
    "function ",
    "const ",
    "let ",
    "var ",
    "func ",
    "fn ",
    "package ",
    "pub ",
    "use ",
    "struct ",
    "impl ",
    "type ",
    "#!/usr/bin/env",
    "#!/bin/",
    "<?php",
)
_SNIFF_WINDOW = 200


def _extract_file_path(call: dict[str, Any] | None) -> str | None:
    """从原始 tool call 中提取 file_path 参数（容错 JSON 字符串参数）。"""
    if not call:
        return None
    args = ((call.get("function") or {}).get("arguments")) or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (json.JSONDecodeError, TypeError):
            return None
    if not isinstance(args, dict):
        return None
    path = args.get("file_path")
    return path if isinstance(path, str) else None


def _looks_like_source_code(text: str, file_path: str | None) -> bool:
    """read 类工具结果是否为源码/结构化文本。

    扩展名优先：源码扩展名 / 结构化 Office（.xlsx/.pptx，锚点文本，
    摘要器会破坏）→ True；已知文档扩展名 → False；
    无扩展名或未知扩展名 → 前 200 字符内容嗅探。
    """
    if file_path:
        suffix = os.path.splitext(file_path)[1].lower()
        if suffix in _SOURCE_CODE_SUFFIXES:
            return True
        if suffix in _STRUCTURED_OFFICE_SUFFIXES:
            return True
        if suffix in _DOCUMENT_SUFFIXES:
            return False
        # 无扩展名（Makefile / Dockerfile / LICENSE）或未知扩展名
        # （.log / 笔记型代码 .txt 之外的杂项）→ 内容嗅探
    head = text[:_SNIFF_WINDOW]
    return any(pattern in head for pattern in _SOURCE_CODE_SNIFF_PATTERNS)


def _detect_material_type(
    tool_name: str,
    result: ToolResult,
    call: dict[str, Any] | None = None,
) -> ResultMaterialType:
    text = _result_text(result).lower()
    if tool_name == "web_fetch":
        return "long_web_page"
    if tool_name == "read":
        # read 可读任意文本/文档文件。源码与结构化文本（含 .xlsx/.pptx
        # 锚点文本，经 _looks_like_source_code 扩展名判定）归 generic_text
        # （无摘要器，无损截断）；其余（散文、报告）归 document_extraction。
        if _looks_like_source_code(text, _extract_file_path(call)):
            return "generic_text"
        return "document_extraction"
    if tool_name in {"search", "grep", "glob"} or is_network_read_tool(tool_name):
        return "retrieval_list"
    if _looks_like_table(text) or _looks_like_structured_json(text):
        return "structured_dataset_preview"
    if tool_name == "bash":
        return "command_output"
    return "generic_text"


def _detect_context_block_material_type(block: ContextBlock) -> ResultMaterialType:
    text = block.content.lower()
    if block.source == "memory_archives":
        return "retrieval_list"
    if block.source in {"memory_facts", "memory_procedures"}:
        if _looks_like_table(text) or _looks_like_structured_json(text):
            return "structured_dataset_preview"
        return "retrieval_list"
    if (block.metadata or {}).get("source_kind") == "attachment":
        return "document_extraction"
    if _looks_like_table(text) or _looks_like_structured_json(text):
        return "structured_dataset_preview"
    return "generic_text"


def _looks_like_table(text: str) -> bool:
    pipe_rows = sum(
        1 for line in text.splitlines() if line.count("|") >= RESULT_SNIFF_MIN_PIPE_CELLS
    )
    csv_rows = sum(
        1 for line in text.splitlines() if line.count(",") >= RESULT_SNIFF_MIN_CSV_COMMAS
    )
    return pipe_rows >= RESULT_SNIFF_MIN_PIPE_ROWS or csv_rows >= RESULT_SNIFF_MIN_CSV_ROWS


def _looks_like_structured_json(text: str) -> bool:
    sample = text.strip()
    if len(sample) < 2 or sample[0] not in "[{":
        return False
    try:
        parsed = json.loads(sample)
    except Exception:
        return False
    return isinstance(parsed, (list, dict))


def _policy_for(
    call: dict[str, Any],
    result: ToolResult,
    deps: AgentRunnerDeps,
) -> ResultCompactionPolicy:
    from prismclaw.engine.compression._result_budget import _resolve_default_max_chars

    tool_name = ((call or {}).get("function") or {}).get("name") or ""
    # deps.tools 可能未注入（mock/桩）；显式 None 检查比嵌套 getattr 清晰。
    tools = getattr(deps, "tools", None)
    tool_obj = tools.get(tool_name) if tools is not None else None
    default_cap = _resolve_default_max_chars()
    per_result_cap = (
        resolve_max_output_chars(tool_obj, default_cap) if tool_obj is not None else default_cap
    )
    material_type = _detect_material_type(tool_name, result, call)

    # 策略数字全部来自本模块的 RESULT_MATERIAL_CAPS。
    ceiling, priority, recent_chars = RESULT_MATERIAL_CAPS[material_type]
    chosen_cap = per_result_cap if ceiling is None else min(per_result_cap, ceiling)
    if recent_chars is None:
        # 未给固定值的材料（command_output）按 per_result_cap 缩放近期段。
        recent_chars = max(
            RESULT_COMMAND_RECENT_MIN_CHARS,
            min(per_result_cap // RESULT_COMMAND_RECENT_DIVISOR, RESULT_COMMAND_RECENT_MAX_CHARS),
        )
    return ResultCompactionPolicy(
        material_type=material_type,
        per_result_chars=max(RESULT_MIN_PER_RESULT_CHARS, chosen_cap),
        aggregate_priority=priority,
        aggressive_chars=max(RESULT_MIN_AGGRESSIVE_CHARS, recent_chars),
    )


def _context_block_policy_for(
    *,
    block: ContextBlock,
    aggregate_budget_chars: int,
    block_count: int,
) -> ResultCompactionPolicy:
    material_type = _detect_context_block_material_type(block)
    # 无聚合预算时 base_cap=0：各 material 档位的 max(floor, base_cap) 下限
    # 已保证输出仍有保底尺寸，无需额外魔数兜底。
    base_cap = 0
    if aggregate_budget_chars > 0:
        base_cap = max(
            RESULT_SQUEEZE_BASE_CAP_FLOOR, aggregate_budget_chars // max(1, block_count)
        )

    # 挤压档：绝对下界 + 相对 base_cap 的倍数，全部来自
    # RESULT_MATERIAL_SQUEEZE_CAPS。
    (
        cap_floor,
        cap_multiplier,
        priority,
        recent_floor,
        recent_multiplier,
        recent_divisor,
    ) = RESULT_MATERIAL_SQUEEZE_CAPS[material_type]
    chosen_cap = max(cap_floor, base_cap * cap_multiplier)
    recent_chars = max(recent_floor, base_cap * recent_multiplier // recent_divisor)
    return ResultCompactionPolicy(
        material_type=material_type,
        per_result_chars=chosen_cap,
        aggregate_priority=priority,
        aggressive_chars=recent_chars,
    )
