from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolLoopState:
    compaction_failures: int = 0
    # 配对 token 列表："{tool_signature}@{result_fingerprint}"。
    # 含结果指纹后，"同调用同结果"的重复（死循环真信号）才会累计
    # streak；结果一变 token 即不同，streak 自动归 1——"结果在变则
    # 放宽"无需任何额外阈值。每回合只 append 一次（由
    # record_tool_call_observation 唯一写入）。
    recent_tool_signatures: list[str] = field(default_factory=list)
    # Set of tool names frozen due to loop detection (wrapping/last_turn
    # 冻结搜索类/非写入类 + doom-loop Check 4 search-loop freeze).
    # When a tool is frozen, pre_request_pipeline removes it from
    # the visible tool names so the model cannot call it again.
    # Cleared only on terminate — a frozen tool stays frozen for the rest
    # of the run (that is the point of the intervention).
    frozen_tools: set[str] = field(default_factory=set)
    # 调用签名 → 连续被冻结阻止的次数（按回合归一：同一签名每回合
    # 至多 +1）。Check 2 判定"同调用同结果重复超过 absolute_max"后
    # 写入（初始 0），下一回合 before_tool_call 命中即 block 并计数；
    # 计数达 escalate_above 才置 frozen_call_defied 嫌疑标志。仅在
    # terminate 时清除。结果变化 → token 变 → streak 归 1 → 冻结自动失效。
    frozen_call_signatures: dict[str, int] = field(default_factory=dict)
    # 归因分流计数：external 失败
    # 不进 recent_tool_signatures——外部数据源挂掉不是模型空转
    # （科研检索高频场景，logs/mcp_server_* 实证）。
    # 同签名连续 external 失败 = 死磕单一挂掉源（换源/换参数归 0）。
    consecutive_external_errors: int = 0
    consecutive_external_same_signature: int = 0
    last_external_signature: str = ""
    # 台账不变量（吸收 Pi failToolCallsFromTruncatedMessage 纪律）：
    # 每一次工具尝试（成功/失败/截断）都确定性落账，消除"失败/截断静默
    # 跳过导致证据失真"的盲区。截断（消息被截断无 tool_result）伪造 error 入账。
    tool_attempt_events: list[dict[str, Any]] = field(default_factory=list)
    _TOOL_ATTEMPT_CAP = 128
    # 模型无视签名冻结重试达 escalate_above（此处只作嫌疑信号，
    # 不产生终态）。
    frozen_call_defied: bool = False
    # 语义进展：保存已见的成功结果指纹（有界），连续无新事实/产物/
    # 成员交接的回合数。只存哈希，不存材料正文。
    progress_result_fingerprints: list[str] = field(default_factory=list)
    no_progress_turns: int = 0
    progress_guidance_turns: int = 0

    _PROGRESS_FINGERPRINT_CAP = 64

    def note_progress(
        self,
        fingerprints: list[str],
        *,
        made_side_effect: bool = False,
    ) -> tuple[bool, int]:
        """Record one tool turn and return ``(made_progress, no_progress_turns)``.

        A turn makes progress if any successful result content was not seen
        before, or if it contains a real side effect / accepted handoff.
        Errors and blocked calls never count as new facts. Identical content
        from a different call is not new evidence; this deliberately favors
        false negatives over killing legitimate multi-direction retrieval.
        """
        seen = set(self.progress_result_fingerprints)
        new_fact = any(fingerprint and fingerprint not in seen for fingerprint in fingerprints)
        made_progress = new_fact or made_side_effect
        if new_fact:
            ordered = list(dict.fromkeys([*self.progress_result_fingerprints, *fingerprints]))
            self.progress_result_fingerprints = ordered[-self._PROGRESS_FINGERPRINT_CAP :]
        if made_progress:
            self.no_progress_turns = 0
        else:
            self.no_progress_turns += 1
        return made_progress, self.no_progress_turns

    def to_dict(self) -> dict[str, Any]:
        return {
            "compaction_failures": self.compaction_failures,
            "recent_tool_signatures": self.recent_tool_signatures,
            "frozen_tools": sorted(self.frozen_tools),
            "frozen_call_signatures": dict(self.frozen_call_signatures),
            "consecutive_external_errors": self.consecutive_external_errors,
            "consecutive_external_same_signature": self.consecutive_external_same_signature,
            "last_external_signature": self.last_external_signature,
            "tool_attempt_events": self.tool_attempt_events,
            "frozen_call_defied": self.frozen_call_defied,
            "progress_result_fingerprints": self.progress_result_fingerprints,
            "no_progress_turns": self.no_progress_turns,
            "progress_guidance_turns": self.progress_guidance_turns,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolLoopState:
        frozen = set(data.get("frozen_tools") or [])
        return cls(
            compaction_failures=data.get("compaction_failures", 0),
            recent_tool_signatures=data.get("recent_tool_signatures", []),
            frozen_tools=frozen,
            frozen_call_signatures=data.get("frozen_call_signatures") or {},
            consecutive_external_errors=int(data.get("consecutive_external_errors", 0) or 0),
            consecutive_external_same_signature=int(
                data.get("consecutive_external_same_signature", 0) or 0
            ),
            last_external_signature=str(data.get("last_external_signature") or ""),
            tool_attempt_events=list(data.get("tool_attempt_events") or []),
            frozen_call_defied=bool(data.get("frozen_call_defied", False)),
            progress_result_fingerprints=list(data.get("progress_result_fingerprints") or []),
            no_progress_turns=max(0, int(data.get("no_progress_turns", 0) or 0)),
            progress_guidance_turns=max(0, int(data.get("progress_guidance_turns", 0) or 0)),
        )
