"""模板验收器注册表：完成内核只依赖 verifier 名称与统一协议。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prismclaw.schema.agent.task_types import TaskSpec


@dataclass(frozen=True)
class ReceiptContext:
    """完成内核可证明的任务与产物事实，不信任回执自报。"""

    report_path: Path
    task_spec: TaskSpec | None


type ReceiptValidator = Callable[[object, ReceiptContext], bool]
type RendererProbe = Callable[[], bool]

_VERIFIERS: dict[str, tuple[ReceiptValidator, RendererProbe]] = {}


def register_verifier(
    name: str,
    *,
    receipt_valid: ReceiptValidator,
    renderer_available: RendererProbe,
) -> None:
    existing = _VERIFIERS.get(name)
    if existing is not None and existing != (receipt_valid, renderer_available):
        raise ValueError(f"conflicting template verifier: {name}")
    _VERIFIERS[name] = (receipt_valid, renderer_available)


def receipt_valid(name: str | None, verification: object, context: ReceiptContext) -> bool:
    if name is None:
        return False
    entry = _VERIFIERS.get(name)
    return entry is not None and entry[0](verification, context)


def renderer_available(name: str | None) -> bool:
    if name is None:
        return False
    entry = _VERIFIERS.get(name)
    return entry is not None and entry[1]()


def _register_builtin_verifiers() -> None:
    from prismclaw.engine.toolkit.office.discussion_delivery import (
        VERIFIER,
        valid_receipt,
    )
    from prismclaw.engine.toolkit.office.discussion_delivery import (
        renderer_available as discussion_renderer,
    )

    register_verifier(
        VERIFIER,
        receipt_valid=valid_receipt,
        renderer_available=discussion_renderer,
    )
    from prismclaw.engine.toolkit.document_review.receipt import (
        renderer_available as review_renderer,
    )
    from prismclaw.engine.toolkit.document_review.receipt import valid_receipt as review_receipt
    from prismclaw.schema.agent.review_profile import RECEIPT_VERIFIER

    register_verifier(
        RECEIPT_VERIFIER,
        receipt_valid=review_receipt,
        renderer_available=review_renderer,
    )


_register_builtin_verifiers()
