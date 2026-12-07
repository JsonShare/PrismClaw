"""交付契约：结果导向的终态校验规格，引擎侧一等能力。

契约只描述「本轮 outbox 增量里必须出现哪些产物」，不描述业务怎么做、
不记录工具调用过程。技能包在 frontmatter 里声明契约名；未声明的技能
完全不触发校验，普通问答零影响。
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from dataclasses import dataclass


class UnknownDeliveryContractError(ValueError):
    """技能声明了一个未注册的交付契约名。"""


@dataclass(frozen=True)
class DeliveryContract:
    name: str
    # 相对 session_root 的 posix glob。按 "/" 分段逐段匹配且段数必须相等，
    # 避免 fnmatch 的 "*" 跨越目录造成误判。
    required_artifacts: tuple[str, ...]
    # 本轮 outbox 是否由提交工具独占写入：为 True 时结构化 write/edit 写
    # outbox 被 dispatch 层拒绝（工作稿引导到 tool_results/）。默认 False，
    # 「模型自产产物」型契约不受影响——写策略归属契约声明，不做全局一刀切。
    tool_exclusive_outbox: bool = False
    # 独占 outbox 时唯一的提交入口工具名。拒绝理由据此指名，不在拦截层
    # 硬编码任何业务工具（未来新增交付型契约只改这里）。
    submit_tool: str | None = None


_CONTRACTS: dict[str, DeliveryContract] = {
    "contract-review": DeliveryContract(
        name="contract-review",
        # 审查意见书是所有输入格式都必然产出的最小充分证据；
        # 修订版 / 批注版按原件格式与落痕情况可选，不作为门禁必需项。
        required_artifacts=("outbox/*/*_审查意见书.md",),
        # 产物全部由 submit_review_findings 生成；模型写 outbox 只会制造
        # 交付面板里的中间稿噪声（2026-12-07 实证）。
        tool_exclusive_outbox=True,
        submit_tool="submit_review_findings",
    ),
}


def get_contract(name: str) -> DeliveryContract:
    """按名字取契约；未注册一律抛错，不做静默兜底。"""
    try:
        return _CONTRACTS[name]
    except KeyError as exc:
        raise UnknownDeliveryContractError(name) from exc


def collect_contracts(declared: Iterable[str | None]) -> tuple[str, ...]:
    """从一批技能的声明值收集去重后的契约名；未知名字立即抛错。"""
    names: list[str] = []
    for name in declared:
        if name is None:
            continue
        get_contract(name)
        if name not in names:
            names.append(name)
    return tuple(names)


def has_tool_exclusive_outbox(names: Iterable[str]) -> bool:
    """本轮任一契约声明 outbox 由提交工具独占写入。未知契约由 get_contract 抛错。"""
    return any(get_contract(name).tool_exclusive_outbox for name in names)


def submit_tool_for(names: Iterable[str]) -> str | None:
    """本轮独占 outbox 的契约所声明的提交工具名；未声明则 None。

    只用于生成拦截理由里的指名引导——调用方不应把它当作权限或路由依据。
    """
    for name in names:
        contract = get_contract(name)
        if contract.tool_exclusive_outbox:
            return contract.submit_tool
    return None


def _matches_pattern(path: str, pattern: str) -> bool:
    path_parts = path.split("/")
    pattern_parts = pattern.split("/")
    if len(path_parts) != len(pattern_parts):
        return False
    return all(
        fnmatch.fnmatchcase(part, pat)
        for part, pat in zip(path_parts, pattern_parts, strict=True)
    )


def contract_satisfied(contract: DeliveryContract, paths: Iterable[str]) -> bool:
    """结果导向判定：本轮产物路径增量是否满足契约的全部必需项。"""
    available = list(paths)
    return all(
        any(_matches_pattern(path, pattern) for path in available)
        for pattern in contract.required_artifacts
    )


def unmet_contracts(
    names: Iterable[str],
    delta_paths: Iterable[str],
) -> tuple[str, ...]:
    """返回本轮产物增量未满足的契约名；空元组表示全部满足。"""
    paths = list(delta_paths)
    return tuple(
        name
        for name in dict.fromkeys(names)
        if not contract_satisfied(get_contract(name), paths)
    )
