"""上下文域的常量表：预算、压缩、段级 cap、缓存断点用到的固定值只在这里定义一次。

业务代码 import 这里的命名常量，不写数值字面量，也不在 schema 里重复定义默认值。
范围严格限定上下文域；memory/document/security/hooks 等域的常量不在此表。

本表不是"上下文相关数字的登记册"：尚未实现的参数、已由配置模型承载的可配项
不在此登记，否则会制造"看似单一来源、实际无人消费"的假象。
"""

from __future__ import annotations

from typing import Final

# 窗口与几何

UNKNOWN_WINDOW_TOKENS: Final = 32_768
"""模型未登记 context_window 时的保守兜底。"""

RESERVE_FLOOR: Final = 1_024
"""输出预留 r 的下界。"""

RESERVE_CAP_DIVISOR: Final = 4
"""输出预留 r 的上界 = w // RESERVE_CAP_DIVISOR。"""

CHARS_PER_TOKEN: Final = 4
"""字符/token 换算，只用于段级 cap 换算，不进 h 与任何阈值。"""

KEEP_RECENT_CAP_RATIO: Final = 0.5
"""保留最近段的硬上限占 h 的比例（clamp_keep_recent）。"""

# 档位表（按 w 自动选，用户不可配）

PROFILE_THRESHOLD_SMALL: Final = 65_536
"""w < 64K → conservative。"""

PROFILE_THRESHOLD_LARGE: Final = 262_144
"""w ≥ 256K → aggressive；其间 balanced。"""


def select_profile(window: int) -> str:
    """按窗口大小自动选档。用户不可配，纯代码逻辑。"""
    if window < PROFILE_THRESHOLD_SMALL:
        return "conservative"
    if window < PROFILE_THRESHOLD_LARGE:
        return "balanced"
    return "aggressive"


# ratio 固定，派生量随 h 浮动。working_set_ratio=0.0916 是按 ×w 校准出来的，
# 这里公式用 ×h，故 keep_recent 落在约 7585–8043。
PROFILE_TABLE: Final[dict[str, dict[str, float]]] = {
    "conservative": {
        "output_ratio": 0.25,
        "dynamic_ratio": 0.06,
        "system_cap_ratio": 0.20,
        "working_set_ratio": 0.06,
        "compact_trigger": 0.60,
    },
    "balanced": {
        "output_ratio": 0.1875,
        "dynamic_ratio": 0.09375,
        "system_cap_ratio": 0.25,
        "working_set_ratio": 0.0916,
        "compact_trigger": 0.65,
    },
    "aggressive": {
        "output_ratio": 0.125,
        "dynamic_ratio": 0.125,
        "system_cap_ratio": 0.30,
        "working_set_ratio": 0.15,
        "compact_trigger": 0.75,
    },
}

# 段级 cap

SEGMENT_CAPS: Final[dict[str, int]] = {
    "result_per_result_chars": 8_000,
    "runtime_status": 500,
    "l1_snapshot": 650,
    "doc_inline_per_doc_tokens": 2_500,
    "doc_inline_total_tokens": 7_500,
    "max_constraints": 4,
    "reinject_file_tokens": 3_200,
    "profile_max_chars": 4_000,
    "package_list_limit": 5,
    "package_desc_tokens": 30,
    "subagent_desc_truncate": 100,
    "attachment_char_budget": 30_000,
}

MAX_STATIC_ENTRIES: Final = 64
"""静态段缓存条目上限；5 并发子代理会挤出父壳，故不能更小。"""

BOOTSTRAP_FILE_WARN_BYTES: Final = 10_240
"""bootstrap 文件体积告警阈值。"""

TOOL_RESULT_SKELETON_BYTES_PER_TOKEN: Final = 2
"""工具结果超过「窗口 token 数 × 本倍数」个 UTF-8 字节即剥成骨架。

单位是 UTF-8 字节而非字符：CJK 结果 100K 字符就是 300K 字节，按字符判会漏。
用倍数而非绝对字节，阈值才能跟着窗口缩放——写死 262144 在 32K 窗口下等于
永不触发。派生入口唯一：``ResolvedBudget.result_skeleton_bytes``。
"""

# 压缩治理

MAX_PTL_RETRIES: Final = 3
"""prompt-too-long 重试上限。"""

MAX_COMPACTIONS_PER_SESSION: Final = 8
"""同一会话历史压缩次数上限，达到后进入 limit-reached，不再尝试压缩。"""

MAX_COMPACTION_RETRIES: Final = 2
"""单轮内压缩失败后的重试次数（首次失败后再试 2 次，共 3 次尝试）。"""

MAX_OVERFLOW_RETRY: Final = 1
"""溢出后「压缩 + 续跑」的许可次数；与上面的会话配额分开计数。"""

OVERFLOW_FILL_RATIO: Final = 0.99
"""填满型溢出判据：input + cache_read ≥ ratio × 毛窗口。"""

CONTEXT_LENGTH_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "prompt is too long",
    "input length",
)
"""报错型溢出的文案特征（小写比较）；限流文案必须先被排除。"""

RATE_LIMIT_TOKENS_MARKER: Final = "Too many tokens, please wait"
"""Bedrock 限流文案：含 tokens / too many，但不是上下文溢出，不得触发压缩。"""

REINJECT_MAX_FILES: Final = 5
"""压缩后允许重注入的最大文件数。"""

MIN_INTERVAL_ENTRIES: Final = 25
"""同一会话两次历史压缩之间的冷却窗口，按 session-tree 条目数计。"""

MAX_CONSECUTIVE_FAILURES: Final = 3
"""自动压缩连续失败多少次后熔断。"""

PREDICTIVE_HORIZON: Final = 3
"""预测性压缩向前预判的轮数。"""

PREDICTIVE_MIN_SAMPLES: Final = 4
"""预测性压缩所需的最小 history_tokens 快照数；样本更少时线性外推不可信。"""

# 压缩阈值（分母不同，必须独立）

GROWTH_P75_QUANTILE: Final = 0.75
"""per-turn 增长 delta 的 p75 分位点。"""

EMERGENCY_RATIO: Final = 0.90
"""紧急压缩阈值，分母是 history 预算 h。"""

SOFT_BUDGET_WARNING_RATIO: Final = 0.90
"""软预算警告阈值，分母是 ``effective_window``（毛窗口 − 输出预留）。

与 ``EMERGENCY_RATIO`` 数值相同但**分母不同，不得合并**：并成一个常量，
改一处会同时移动"历史占满"和"整窗占满"两条互不相干的判据。
"""

SOFT_BUDGET_TERMINATE_RATIO: Final = 0.95
"""软预算强制收尾阈值，分母同 ``effective_window``。"""

PTL_MIN_KEEP_DIVISOR: Final = 2
"""PTL 重试保留量：``ptl_min_keep = keep_recent // PTL_MIN_KEEP_DIVISOR``。

必须随 ``keep_recent`` 派生：固定 6400 在 8K 窗口下等于"刚溢出就要求保留窗口
的 78%"，PTL 重试必然再溢出。
"""

CHUNK_BUDGET_NUMERATOR: Final = 2
"""分块摘要单块上限的分子：``chunk = keep_recent × NUMERATOR / DENOMINATOR``。

同 PTL：固定 8000 在 8K 窗口下等于不分块，分块摘要退化为一次性全文摘要。
"""

CHUNK_BUDGET_DENOMINATOR: Final = 3
"""分块摘要单块上限的分母。"""

# 摘要

DEFAULT_THRESHOLD: Final = 0.75
"""引擎签名兜底压缩阈值（生产值来自档位 compact_trigger）。"""

DEFAULT_COMPACTION_SAFETY_TIMEOUT_S: Final = 900.0
"""引擎签名兜底压缩超时。"""

SUMMARY_MAX_TOKENS_RATIO: Final = 0.8
"""摘要请求输出上限占输出预留 r 的比例：``min(ratio × r, model.max_output_tokens)``。"""

SUMMARY_MAX_TOKENS_RATIO_RETRY: Final = 0.5
"""重试轮的摘要输出上限比例；减半避免再次被截断。"""

# 语义摘要输出形状
#
# 同一数值在不同语义位置出现时各自命名：数值相同只是当下的巧合。例如 180 同时
# 用于网页关键段落、文档高信息量行、数据集样例行，三者取舍理由不同，故不合并。

SEMANTIC_SUMMARY_RETRIEVAL_MAX_KEPT_LINES: Final = 12
"""检索结果列表摘要最多保留的条目数（达到即停止收集，不是截断已有条目）。"""

SEMANTIC_SUMMARY_RETRIEVAL_LINE_MAX_CHARS: Final = 160
"""检索结果列表摘要里单条目保留的字符宽度。"""

SEMANTIC_SUMMARY_WEB_MAX_HEADINGS: Final = 10
"""网页摘要最多保留的标题行数。"""

SEMANTIC_SUMMARY_HEADING_MAX_CHARS: Final = 120
"""网页摘要里单条标题行的字符宽度（标题短，宽度留给正文）。"""

SEMANTIC_SUMMARY_WEB_MAX_PARAGRAPHS: Final = 4
"""网页摘要最多保留的关键段落数。"""

SEMANTIC_SUMMARY_PARAGRAPH_MIN_CHARS: Final = 60
"""网页摘要认定「关键段落」的最小行长；更短视为噪声行。"""

SEMANTIC_SUMMARY_PARAGRAPH_MAX_CHARS: Final = 180
"""网页摘要里单条关键段落行的字符宽度。"""

SEMANTIC_SUMMARY_DOC_MAX_SECTIONS: Final = 8
"""文档抽取摘要最多保留的章节行数。"""

SEMANTIC_SUMMARY_DOC_TITLE_MAX_CHARS: Final = 160
"""文档抽取摘要里标题的字符宽度（与检索条目的 160 语义不同，不共用）。"""

SEMANTIC_SUMMARY_SECTION_MAX_CHARS: Final = 140
"""文档抽取摘要里单条章节行的字符宽度。"""

SEMANTIC_SUMMARY_DOC_MAX_EVIDENCE_LINES: Final = 5
"""文档抽取摘要最多保留的高信息量行数。"""

SEMANTIC_SUMMARY_EVIDENCE_MIN_CHARS: Final = 40
"""文档抽取摘要认定「高信息量行」的最小行长（文档行普遍比网页段落短）。"""

SEMANTIC_SUMMARY_EVIDENCE_MAX_CHARS: Final = 180
"""文档抽取摘要里单条高信息量行的字符宽度。"""

SEMANTIC_SUMMARY_DATASET_SAMPLE_ROWS: Final = 4
"""结构化数据集摘要采样的数据行数（不含表头）。

取样例窗口 ``lines[1 : 1 + 本值]`` 与「是否还有未采样行」的判定
``len(lines) > 1 + 本值`` 必须同源，否则样例与截断判定会打架。
"""

SEMANTIC_SUMMARY_DATASET_HEADER_MAX_CHARS: Final = 200
"""结构化数据集摘要里表头行的字符宽度（表头列多，宽度最宽）。"""

SEMANTIC_SUMMARY_DATASET_ROW_MAX_CHARS: Final = 180
"""结构化数据集摘要里单条样例行（含尾部行）的字符宽度。"""

FALLBACK_SUMMARY_RECENT_USER_MESSAGES: Final = 5
"""回退摘要保留的最近 user 消息条数。

尾切片 ``[-N:]``、编号起点 ``len - N + 1``、省略提示触发条件 ``len > N``、
"更早 N 条已省略"的计数 ``len - N`` 四处派生必须同源。
"""

FALLBACK_SUMMARY_USER_SNIPPET_CHARS: Final = 300
"""回退摘要里单条 user 消息的片段字符宽度（同时决定「被截断」提示的触发点）。"""

FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES: Final = 3
"""回退摘要保留的最近助手回复条数。

与 user 侧同理，四处派生同源。助手回复单条常带工具调用，条数比 user 侧更省。
"""

FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS: Final = 200
"""回退摘要里单条助手回复的片段字符宽度（正文之外还要带工具调用名）。"""

# 工具调用占位符

PREVIOUS_TOOL_CALL_TAG: Final = "previous_tool_call"
"""旧工具调用占位符的标签名（写作 ``<previous_tool_call>…</previous_tool_call>``）。

占位符保留 ``tool_name`` 与内容摘要而不整条删除：模型需要知道这里曾经有过什么，
才能判断是否值得重取。
"""

TOOL_CALL_SUMMARY_MAX_CHARS: Final = 200
"""占位符里保留的单条工具内容摘要上限（字符）。"""

# 缓存协议下限

MIN_CACHE_TOKENS: Final = 1_024
"""协议允许的 cache_control 最小 token 数。"""

# 结果区预算推导系数
#
# 只有系数，没有绝对下界：字符预算必须随窗口缩放。

RESULT_DYNAMIC_CHARS_FACTOR: Final = 4
"""dynamic token → 字符的换算系数（结果区聚合字符预算 = ``dynamic × 本系数``）。"""

CONTEXT_BLOCK_RATIO: Final = 0.6
"""context block 占 token_budget 的默认比例。"""

# 结果区材料策略表（键与 ResultMaterialType 一致）
#
# 默认档用于单条工具结果，挤压档用于 context block 聚合（随
# aggregate_budget_chars 缩放）。表内只放系数与绝对阈值，公式留在消费模块。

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

# 结果区分流嗅探阈值（_looks_like_table）

RESULT_SNIFF_MIN_PIPE_ROWS: Final = 3
"""被判定为表格的最小竖线行数（每行 ≥ RESULT_SNIFF_MIN_PIPE_CELLS 个 ``|``）。"""

RESULT_SNIFF_MIN_PIPE_CELLS: Final = 3
"""竖线行算作表格行所需的 ``|`` 个数下界（≈3 列）。"""

RESULT_SNIFF_MIN_CSV_ROWS: Final = 5
"""被判定为 CSV 的最小行数（每行 ≥ RESULT_SNIFF_MIN_CSV_COMMAS 个 ``,``）。"""

RESULT_SNIFF_MIN_CSV_COMMAS: Final = 4
"""CSV 行算作数据行所需的 ``,`` 个数下界（≈5 列），比竖线严一档避免散文误判。"""

# 结果区预览裁剪几何（_preview_text）

RESULT_TRUNCATE_HEAD_RATIO: Final = 0.7
"""截断预览里头部占 limit 的比例；尾部拿剩下的 30%。"""

RESULT_TRUNCATE_MIN_HEAD_CHARS: Final = 120
"""截断预览头部字符数下界（limit 极小时仍要露出足够上下文）。"""

RESULT_TRUNCATE_MIN_TAIL_CHARS: Final = 40
"""截断预览尾部字符数下界（保证结果末尾的结论/报错可见）。"""

# 工具结果保留窗口（microcompact 分档）

TOOL_RESULT_KEEP_RECENT: Final[dict[str, int]] = {
    # ephemeral：当前推理步用完即弃
    "fetch_mcp_resource": 1,
    "tool_search": 1,
    "skill_search": 1,
    "activate_skill": 1,
    # short-term：1~3 轮后可能被回指
    "bash": 3,
    "ls": 4,
    "grep": 4,
    "glob": 4,
    # persistent：跨多轮引用（代码、文档、报告）
    "read": 8,
}
"""按工具登记「microcompact 保留最近 N 条结果」，超出后旧结果被清理成占位符。

保留条数越小越早被清；1 表示当前步用完即可清。未登记的工具走
``TOOL_RESULT_KEEP_RECENT_DEFAULT``。
"""

TOOL_RESULT_KEEP_RECENT_DEFAULT: Final = 3
"""未登记（但可压缩）的工具的保留条数兜底。"""

# 记忆选择器提示词（memory_selector）

MEMORY_TASK_NOTE_MAX_CHARS: Final = 160
"""``TaskProfile.notes`` 单条在记忆选择器提示词里的字符上限。

notes 是自由文本（"只改前端""保留原 API"），不设上限会让一条备注挤掉候选清单。
"""

__all__ = [
    "UNKNOWN_WINDOW_TOKENS",
    "RESERVE_FLOOR",
    "RESERVE_CAP_DIVISOR",
    "CHARS_PER_TOKEN",
    "KEEP_RECENT_CAP_RATIO",
    "select_profile",
    "PROFILE_TABLE",
    "SEGMENT_CAPS",
    "MAX_STATIC_ENTRIES",
    "BOOTSTRAP_FILE_WARN_BYTES",
    "TOOL_RESULT_SKELETON_BYTES_PER_TOKEN",
    "MAX_PTL_RETRIES",
    "MAX_COMPACTIONS_PER_SESSION",
    "MAX_COMPACTION_RETRIES",
    "MAX_OVERFLOW_RETRY",
    "OVERFLOW_FILL_RATIO",
    "CONTEXT_LENGTH_ERROR_MARKERS",
    "RATE_LIMIT_TOKENS_MARKER",
    "REINJECT_MAX_FILES",
    "GROWTH_P75_QUANTILE",
    "EMERGENCY_RATIO",
    "DEFAULT_THRESHOLD",
    "DEFAULT_COMPACTION_SAFETY_TIMEOUT_S",
    "SUMMARY_MAX_TOKENS_RATIO",
    "SUMMARY_MAX_TOKENS_RATIO_RETRY",
    "SEMANTIC_SUMMARY_RETRIEVAL_MAX_KEPT_LINES",
    "SEMANTIC_SUMMARY_RETRIEVAL_LINE_MAX_CHARS",
    "SEMANTIC_SUMMARY_WEB_MAX_HEADINGS",
    "SEMANTIC_SUMMARY_HEADING_MAX_CHARS",
    "SEMANTIC_SUMMARY_WEB_MAX_PARAGRAPHS",
    "SEMANTIC_SUMMARY_PARAGRAPH_MIN_CHARS",
    "SEMANTIC_SUMMARY_PARAGRAPH_MAX_CHARS",
    "SEMANTIC_SUMMARY_DOC_MAX_SECTIONS",
    "SEMANTIC_SUMMARY_DOC_TITLE_MAX_CHARS",
    "SEMANTIC_SUMMARY_SECTION_MAX_CHARS",
    "SEMANTIC_SUMMARY_EVIDENCE_MIN_CHARS",
    "SEMANTIC_SUMMARY_EVIDENCE_MAX_CHARS",
    "SEMANTIC_SUMMARY_DOC_MAX_EVIDENCE_LINES",
    "SEMANTIC_SUMMARY_DATASET_SAMPLE_ROWS",
    "SEMANTIC_SUMMARY_DATASET_HEADER_MAX_CHARS",
    "SEMANTIC_SUMMARY_DATASET_ROW_MAX_CHARS",
    "FALLBACK_SUMMARY_RECENT_USER_MESSAGES",
    "FALLBACK_SUMMARY_USER_SNIPPET_CHARS",
    "FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES",
    "FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS",
    "PREVIOUS_TOOL_CALL_TAG",
    "TOOL_CALL_SUMMARY_MAX_CHARS",
    "MIN_CACHE_TOKENS",
    "RESULT_DYNAMIC_CHARS_FACTOR",
    "CONTEXT_BLOCK_RATIO",
    "RESULT_MATERIAL_CAPS",
    "RESULT_MATERIAL_SQUEEZE_CAPS",
    "RESULT_COMMAND_RECENT_MIN_CHARS",
    "RESULT_COMMAND_RECENT_DIVISOR",
    "RESULT_COMMAND_RECENT_MAX_CHARS",
    "RESULT_MIN_PER_RESULT_CHARS",
    "RESULT_MIN_AGGRESSIVE_CHARS",
    "RESULT_SQUEEZE_BASE_CAP_FLOOR",
    "RESULT_SNIFF_MIN_PIPE_ROWS",
    "RESULT_SNIFF_MIN_PIPE_CELLS",
    "RESULT_SNIFF_MIN_CSV_ROWS",
    "RESULT_SNIFF_MIN_CSV_COMMAS",
    "RESULT_TRUNCATE_HEAD_RATIO",
    "RESULT_TRUNCATE_MIN_HEAD_CHARS",
    "RESULT_TRUNCATE_MIN_TAIL_CHARS",
    "TOOL_RESULT_KEEP_RECENT",
    "TOOL_RESULT_KEEP_RECENT_DEFAULT",
    "MEMORY_TASK_NOTE_MAX_CHARS",
]
