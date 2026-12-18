"""DLP 扫描器契约的最小消费面。

persistence 层写入前脱敏只调用 ``scan``，读取决策的 ``action.value`` 与
``sanitized_text``；本模块只声明这些被调用成员，engine 的 ``DlpScanner``
结构性满足。schema 不 import engine（架构分层约束）。
"""

from __future__ import annotations

from typing import Protocol


class DlpActionProtocol(Protocol):
    """DLP 动作的最小消费面：仅 ``value``。"""

    @property
    def value(self) -> str: ...


class DlpDecisionProtocol(Protocol):
    """DLP 扫描决策的最小消费面：仅 ``action`` 与 ``sanitized_text``。"""

    @property
    def action(self) -> DlpActionProtocol: ...

    @property
    def sanitized_text(self) -> str: ...


class DlpScannerProtocol(Protocol):
    """DLP 扫描器的最小消费面：仅 ``scan``。"""

    def scan(self, text: str) -> DlpDecisionProtocol: ...


__all__ = [
    "DlpActionProtocol",
    "DlpDecisionProtocol",
    "DlpScannerProtocol",
]
