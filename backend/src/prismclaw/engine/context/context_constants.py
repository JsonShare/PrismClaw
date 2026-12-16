"""上下文域的常量表（只收录确有消费者的固定值）。

INV13/INV14/D32/D33：上下文预算、压缩、段级 cap、缓存断点中真正被业务代码
消费的固定值，只在本文件定义一次。业务代码 import 这里的命名常量，不写数值
字面量，也不在 schema 里重复定义默认值。

范围严格限定上下文域；memory/document/security/hooks 等域的常量不在本表。
本表不是"所有上下文相关数字的登记册"：尚无实现的功能参数、已由 config 字段
承载的可配项不在此登记——它们的唯一来源是配置模型与 yaml，重复登记只会制造
"看似单一来源、实际无人消费"的假象。

注意：本表是有意的设计收敛——把散落在 config.py 默认值、引擎函数签名默认值、
内联魔数三处的同一个值合并为唯一来源。修改本表一处即全链生效。
"""

from __future__ import annotations

from typing import Final

# ── 窗口与几何 ────────────────────────────────────────────────────────────

UNKNOWN_WINDOW_TOKENS: Final = 32_768
"""模型未登记 context_window 时的保守兜底（INV4）；原来错误地退 131072。"""

RESERVE_FLOOR: Final = 1_024
"""输出预留 r 的下界。"""

RESERVE_CAP_DIVISOR: Final = 4
"""输出预留 r 的上界 = w // RESERVE_CAP_DIVISOR。"""

CHARS_PER_TOKEN: Final = 4
"""字符/token 换算，仅用于段级 cap 换算，不进 h / 阈值（INV9）。"""

KEEP_RECENT_CAP_RATIO: Final = 0.5
"""保留最近段的硬上限占 h 比例（clamp_keep_recent）。"""

# ── 档位表（按 w 自动选，用户不可配）──────────────────────────────────────

# 仅本模块 select_profile 内部使用，不对外导出。
PROFILE_THRESHOLD_SMALL: Final = 65_536
"""w < 64K → conservative。"""

PROFILE_THRESHOLD_LARGE: Final = 262_144
"""w ≥ 256K → aggressive；其间 balanced。"""


def select_profile(window: int) -> str:
    """按窗口大小自动选档（INV12）。用户不可配，纯代码逻辑。"""
    if window < PROFILE_THRESHOLD_SMALL:
        return "conservative"
    if window < PROFILE_THRESHOLD_LARGE:
        return "balanced"
    return "aggressive"


# 档位比例：ratio 固定，派生量随 h 浮动（V10 用户已确认采纳 A 方案）。
# 注意 D34：working_set_ratio=0.0916 历史上按 ×w=12000 校准，
# 但 v5 公式用 ×h，故 keep_recent 重基线到约 7585–8043，属行为重基线而非缺陷。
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

# ── 段级 cap（含原 subcaps 5 项）─────────────────────────────────────────

SEGMENT_CAPS: Final[dict[str, int]] = {
    "result_per_result_chars": 8_000,
    # 原 subcaps（D31：并入同一张表，不再可配）
    "runtime_status": 500,
    "l1_snapshot": 650,
    "doc_inline_per_doc_tokens": 2_500,
    "doc_inline_total_tokens": 7_500,
    "max_constraints": 4,
    "reinject_file_tokens": 3_200,
    # 其它上下文展示上限
    "profile_max_chars": 4_000,
    "package_list_limit": 5,
    "package_desc_tokens": 30,
    "subagent_desc_truncate": 100,
    "attachment_char_budget": 30_000,
}

MAX_STATIC_ENTRIES: Final = 64
"""静态段缓存条目上限；原 32，5 并发子代理会挤出父壳。"""

BOOTSTRAP_FILE_WARN_BYTES: Final = 10_240
"""bootstrap 文件体积告警阈值。"""

TOOL_RESULT_SKELETON_BYTES_PER_TOKEN: Final = 2
"""工具结果超过「窗口 token 数 × 本倍数」个 UTF-8 字节即剥成骨架
（SDD §5.3/§5.7 / 验收 17）。

单位是 UTF-8 字节，不是字符：CJK 结果 100K 字符就是 300K 字节，按字符判会漏。
倍数而非绝对字节：阈值必须跟着模型窗口缩放。写死 262144 在 131072 窗口下等价于
本倍数（262144 / 131072 == 2），但在 32768 窗口下相当于 131072 token、永不触发，
骨架保护对小模型失效；在 1M 窗口下又过早剥骨架。派生入口唯一：
``ResolvedBudget.result_skeleton_bytes``。
"""

# ── 压缩治理 ─────────────────────────────────────────────────────────────

MAX_PTL_RETRIES: Final = 3
"""prompt-too-long 重试上限。"""

MAX_COMPACTIONS_PER_SESSION: Final = 8
"""同一会话历史压缩次数上限，达到后进入 limit-reached，不再尝试压缩。"""

MAX_COMPACTION_RETRIES: Final = 2
"""单轮内压缩失败后的重试次数（首次失败后再试 2 次，共 3 次尝试）。"""

MAX_OVERFLOW_RETRY: Final = 1
"""溢出后「压缩 + 续跑」的许可次数（会话级一次性；与上面的 8 次配额分开计数）。"""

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
"""同一会话两次历史压缩之间的冷却窗口，按 session-tree 条目数计。

原 ``compaction.history.min_interval_entries``。消费点只有一处，没有任何部署
需要按环境调它——配置面留一个恒定值只会让人以为它可调。
"""

MAX_CONSECUTIVE_FAILURES: Final = 3
"""自动压缩连续失败多少次后熔断。

原 ``compaction.safety.max_consecutive_failures``。同上：无人调，收为常量。
"""

PREDICTIVE_HORIZON: Final = 3
"""预测性压缩向前预判的轮数（原 ``compaction.history.predictive_horizon``）。

与 ``PREDICTIVE_MIN_SAMPLES`` 一起构成预测器的形状参数；它们描述算法本身，
不是部署策略，因此不进配置面。
"""

PREDICTIVE_MIN_SAMPLES: Final = 4
"""预测性压缩所需的最小 history_tokens 快照数。

少于这个样本量的线性外推不可信，宁可不触发。原
``compaction.history.predictive_min_samples``。
"""

# ── 压缩阈值（分母不同，必须独立；D38）──────────────────────────────────

GROWTH_P75_QUANTILE: Final = 0.75
"""per-turn 增长 delta 的 p75 分位点。"""

EMERGENCY_RATIO: Final = 0.90
"""紧急压缩阈值，分母是 history 预算 h（INV2）。"""

SOFT_BUDGET_WARNING_RATIO: Final = 0.90
"""软预算警告阈值，分母是 ``effective_window``（= 毛窗口 − 输出预留）。

与上面的 ``EMERGENCY_RATIO`` **数值相同但分母不同，不得合并**（D38）：把两者
并成一个常量，改一处就会同时移动"历史占满"和"整窗占满"两条互不相干的判据。
原 ``compaction.safety.soft_budget.warning_ratio``。
"""

SOFT_BUDGET_TERMINATE_RATIO: Final = 0.95
"""软预算强制收尾阈值，分母同 ``effective_window``。原同名配置键。"""

PTL_MIN_KEEP_DIVISOR: Final = 2
"""PTL 重试保留上下限的除数：``ptl_min_keep = keep_recent // PTL_MIN_KEEP_DIVISOR``。

原 ``compaction.ptl_min_keep_tokens``（固定 6400）。固定值只在 128K 上勉强
成立——8192 窗口下 6400 等于"刚溢出就要求保留窗口的 78%"，PTL 重试必然
再溢出。改为随 ``keep_recent`` 派生后，每个窗口都拿到自己的量级。
"""

CHUNK_BUDGET_NUMERATOR: Final = 2
"""分块摘要单块上限的分子：``chunk = keep_recent × NUMERATOR / DENOMINATOR``。

原 ``compaction.chunk_token_budget``（固定 8000）。同一个固定值缺陷：8192
窗口下 8000 的单块预算等于"不分块"，分块摘要退化为一次性全文摘要。
"""

CHUNK_BUDGET_DENOMINATOR: Final = 3
"""分块摘要单块上限的分母。"""

# ── 摘要 ─────────────────────────────────────────────────────────────────

# 引擎函数签名兜底默认（原 compaction_defaults.py 三常量，迁入单一表）
DEFAULT_THRESHOLD: Final = 0.75
"""引擎签名兜底压缩阈值（生产值来自档位 compact_trigger）。"""

DEFAULT_COMPACTION_SAFETY_TIMEOUT_S: Final = 900.0
"""引擎签名兜底压缩超时。"""

SUMMARY_MAX_TOKENS_RATIO: Final = 0.8
"""摘要请求输出上限占输出预留 r 的比例（SDD §5.4.3）。

``max_tokens = min(ratio × r, model.max_output_tokens)``；r 由 zone_budget.resolve
产出，本系数只负责比例，不参与几何。
"""

SUMMARY_MAX_TOKENS_RATIO_RETRY: Final = 0.5
"""重试轮的摘要输出上限比例（SDD §5.4.3 轮前缀摘要）。

重试说明上一轮拿到的摘要不可用，输出减半避免再次被截断。
"""

# ── 语义摘要输出形状（裸数字收敛，仅搬移不改值）──────────────────────────
#
# 同一数值在不同语义位置出现时各自命名：数值相同只是当下的巧合，将来会分头调整。
# 例如 180 同时用于「网页关键段落 / 文档高信息量行 / 数据集样例行」三种行，
# 三者取舍理由不同（段落要读得下去、证据要留全、表格行要保住列对齐），故不合并。

SEMANTIC_SUMMARY_RETRIEVAL_MAX_KEPT_LINES: Final = 12
"""检索结果列表摘要最多保留的条目数（达到即停止收集，不是截断已有条目）。"""

SEMANTIC_SUMMARY_RETRIEVAL_LINE_MAX_CHARS: Final = 160
"""检索结果列表摘要里单条目保留的字符宽度。"""

SEMANTIC_SUMMARY_WEB_MAX_HEADINGS: Final = 10
"""网页摘要最多保留的标题/小标题行数。"""

SEMANTIC_SUMMARY_HEADING_MAX_CHARS: Final = 120
"""网页摘要里单条标题行的字符宽度（标题短，宽的留给正文）。"""

SEMANTIC_SUMMARY_WEB_MAX_PARAGRAPHS: Final = 4
"""网页摘要最多保留的关键段落数。"""

SEMANTIC_SUMMARY_PARAGRAPH_MIN_CHARS: Final = 60
"""网页摘要认定「关键段落」的最小行长；低于此长度视为噪声行不入选。"""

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
"""文档抽取摘要认定「高信息量行」的最小行长（门槛低于网页段落：文档行普遍更短）。"""

SEMANTIC_SUMMARY_EVIDENCE_MAX_CHARS: Final = 180
"""文档抽取摘要里单条高信息量行的字符宽度。"""

SEMANTIC_SUMMARY_DATASET_SAMPLE_ROWS: Final = 4
"""结构化数据集摘要采样的数据行数（不含表头）。

`lines[1 : 1 + 本值]` 取头部样例行，`len(lines) > 1 + 本值` 判断是否还有未采样的行
需要补省略号与尾部行——两处必须同源，否则样例窗口与"是否截断"的判定会打架。
"""

SEMANTIC_SUMMARY_DATASET_HEADER_MAX_CHARS: Final = 200
"""结构化数据集摘要里表头行的字符宽度（表头列多，宽度给得最宽）。"""

SEMANTIC_SUMMARY_DATASET_ROW_MAX_CHARS: Final = 180
"""结构化数据集摘要里单条样例行（含尾部行）的字符宽度。"""

FALLBACK_SUMMARY_RECENT_USER_MESSAGES: Final = 5
"""回退摘要保留的最近 user 消息条数。

四处派生必须同源：取尾切片 `[-N:]`、编号起点 `len - N + 1`、省略提示的触发条件
`len > N`、以及"更早 N 条已省略"的计数 `len - N`。
"""

FALLBACK_SUMMARY_USER_SNIPPET_CHARS: Final = 300
"""回退摘要里单条 user 消息的片段字符宽度（同时决定「被截断」提示的触发点）。"""

FALLBACK_SUMMARY_RECENT_ASSISTANT_MESSAGES: Final = 3
"""回退摘要保留的最近助手回复条数。

与 user 侧同理：尾切片 `[-N:]`、编号起点 `len - N + 1`、`len > N`、`len - N` 同源。
助手回复单条常带工具调用，条数比 user 侧更省，故为 3 而非 5。
"""

FALLBACK_SUMMARY_ASSISTANT_SNIPPET_CHARS: Final = 200
"""回退摘要里单条助手回复的片段字符宽度（比 user 侧窄：正文之外还要带工具调用名）。"""

# ── 工具调用占位符（SDD §5.7 / 验收 25）─────────────────────────────────

PREVIOUS_TOOL_CALL_TAG: Final = "previous_tool_call"
"""旧工具调用占位符的标签名（写作 ``<previous_tool_call>…</previous_tool_call>``）。

占位符保留 ``tool_name`` 与内容摘要，不整条删除：模型需要知道「这里曾经有过
什么」，才能判断是否值得重取（SDD §5.7 / 验收 25）。
"""

TOOL_CALL_SUMMARY_MAX_CHARS: Final = 200
"""占位符里保留的单条工具内容摘要上限（字符）。"""

# ── 缓存协议下限 ─────────────────────────────────────────────────────────

MIN_CACHE_TOKENS: Final = 1_024
"""协议允许的 cache_control 最小 token 数。"""

# ── 结果区预算推导系数（原 _result_budget.py 内联魔数）─────────────────
#
# 只有系数，没有绝对下界：字符预算必须随窗口缩放。曾经有
# ``RESULT_MIN_CHARS=2000`` / ``RESULT_MIN_BLOCK_CHARS=1200`` 两个绝对下界，
# 实测 w=2048 时前者是 ``d × 16.4``、占整个 effective_window 的 130%，
# 后者是 context block 预算的 4 倍——小模型上"结果区预算比整个窗口还大"。

RESULT_DYNAMIC_CHARS_FACTOR: Final = 4
"""dynamic token → 字符的换算系数（结果区聚合字符预算 = ``dynamic × 本系数``）。"""

CONTEXT_BLOCK_RATIO: Final = 0.6
"""context block 占 token_budget 的默认比例。"""

# ── 结果区材料策略表（原 _material_policy.py 两张内联表）─────────────────
#
# 两张表按「结果材料类型」给出压缩参数，键与 ResultMaterialType 一致。
# 默认档用于单条工具结果（_policy_for）；挤压档用于 context block 聚合
# （_context_block_policy_for，随 aggregate_budget_chars 缩放）。
# 数值按原文逐字搬运，表内不含派生公式——公式留在消费模块里，只把系数
# 与绝对阈值放进来。

RESULT_MATERIAL_CAPS: Final[dict[str, tuple[int | None, int, int | None]]] = {
    "command_output": (None, 3, None),
    "retrieval_list": (10_000, 4, 2_200),
    "long_web_page": (12_000, 1, 1_800),
    "document_extraction": (11_000, 2, 2_000),
    "structured_dataset_preview": (8_000, 0, 1_600),
    "generic_text": (10_000, 5, 2_200),
}
"""默认档材料策略表：``{material_type: (per_result_ceiling, aggregate_priority, recent_chars)}``。

字段含义（顺序固定）：
- ``per_result_ceiling``：每结果字符上限的封顶值，实际取值是
  ``min(per_result_cap, ceiling)``；``None`` 表示不封顶（command_output 直接
  沿用工具自身 max_output_chars 解析出的 per_result_cap）。
- ``aggregate_priority``：聚合裁剪排序优先级，**数值越小越优先保留**（0 最高）。
- ``recent_chars``：近期结果保留字符；``None`` 表示按
  ``RESULT_COMMAND_RECENT_*`` 三个系数从 per_result_cap 推导（仅 command_output）。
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
"""挤压档材料策略表（context block 聚合），字段顺序固定为六元组：

``(cap_floor, cap_multiplier, aggregate_priority, recent_floor, recent_multiplier, recent_divisor)``

- ``per_result_chars = max(cap_floor, base_cap * cap_multiplier)``
- ``aggressive_chars = max(recent_floor, base_cap * recent_multiplier // recent_divisor)``
- ``base_cap = max(RESULT_SQUEEZE_BASE_CAP_FLOOR, aggregate_budget_chars // max(1, block_count))``

倍数字段存 1/2 而不是结果值：每个 block 分到的字符预算 ``base_cap`` 随轮次
浮动，材料之间的相对宽紧（retrieval/网页/文档 ×2，命令输出与数据集 ×1，
近期结果取一半）才是策略本身。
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
"""aggressive_chars（近期段保留字符）的绝对下界（默认档夹紧用）。"""

RESULT_SQUEEZE_BASE_CAP_FLOOR: Final = 800
"""挤压档每个 block 分得字符预算 base_cap 的下界，避免聚合预算小时结果区消失。"""

# ── 结果区分流嗅探阈值（原 _material_policy.py _looks_like_table）────────

RESULT_SNIFF_MIN_PIPE_ROWS: Final = 3
"""被判定为表格的最小竖线行数（每行 ≥ RESULT_SNIFF_MIN_PIPE_CELLS 个 ``|``）。"""

RESULT_SNIFF_MIN_PIPE_CELLS: Final = 3
"""竖线行算作表格行所需的 ``|`` 个数下界（≈3 列）。"""

RESULT_SNIFF_MIN_CSV_ROWS: Final = 5
"""被判定为 CSV 的最小行数（每行 ≥ RESULT_SNIFF_MIN_CSV_COMMAS 个 ``,``）。"""

RESULT_SNIFF_MIN_CSV_COMMAS: Final = 4
"""CSV 行算作数据行所需的 ``,`` 个数下界（≈5 列），比竖线严一档避免散文误判。"""

# ── 结果区预览裁剪几何（原 _helpers.py _preview_text）────────────────────

RESULT_TRUNCATE_HEAD_RATIO: Final = 0.7
"""截断预览里头部占 limit 的比例；尾部拿剩下的 30%。"""

RESULT_TRUNCATE_MIN_HEAD_CHARS: Final = 120
"""截断预览头部字符数下界（limit 极小时仍要露出足够上下文）。"""

RESULT_TRUNCATE_MIN_TAIL_CHARS: Final = 40
"""截断预览尾部字符数下界（保证结果末尾的结论/报错可见）。"""

# ── 工具结果保留窗口（原 microcompact.py 内联分档）──────────────────────

TOOL_RESULT_KEEP_RECENT: Final[dict[str, int]] = {
    # Tier 1: ephemeral — 当前推理步用完即弃
    "fetch_mcp_resource": 1,
    "tool_search": 1,
    "skill_search": 1,
    "activate_skill": 1,
    # Tier 2: short-term — 1~3 轮后可能被回指
    "bash": 3,
    "ls": 4,
    "grep": 4,
    "glob": 4,
    # Tier 3: persistent — 跨多轮引用（代码、文档、报告）
    "read": 8,
}
"""按工具登记「microcompact 保留最近 N 条结果」，超出后旧结果被清理成占位符。

保留条数越小越早被清；1 表示当前步用完即可清（ephemeral 层）。
未登记的工具走 ``TOOL_RESULT_KEEP_RECENT_DEFAULT``。
"""

TOOL_RESULT_KEEP_RECENT_DEFAULT: Final = 3
"""未登记（但可压缩）的工具的保留条数兜底。"""

# ── 记忆选择器提示词（engine/compression/memory_selector.py）─────────────

MEMORY_TASK_NOTE_MAX_CHARS: Final = 160
"""``TaskProfile.notes`` 单条在记忆选择器提示词里的字符上限。

notes 是自由文本（"只改前端""保留原 API"），不设上限会让一条备注挤掉候选
清单；160 字符够放下一整句约束。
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
