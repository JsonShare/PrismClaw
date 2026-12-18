"""审阅契约的完成准则；契约内容随 TaskSpec 和完成快照持久化。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from prismclaw.schema.agent.task_types import DeliveryContract

if TYPE_CHECKING:
    from prismclaw.engine.execution.control.completion import Criterion

__all__ = ["completion_criteria"]


def completion_criteria(contract: DeliveryContract) -> tuple[Criterion, ...]:
    """报告 glob 与同任务回执都是基础义务，不能只凭文件存在完成。"""
    from prismclaw.engine.execution.control.completion import Criterion
    from prismclaw.engine.toolkit.document_review.profile import required_artifacts
    from prismclaw.schema.agent.review_profile import RECEIPT_VERIFIER

    criteria: list[Criterion] = []
    for pattern in required_artifacts(contract):
        criteria.extend(
            (
                Criterion("file_exists", pattern, scope="artifact_set"),
                Criterion(
                    "template_verified",
                    pattern,
                    scope="artifact_set",
                    verifier=RECEIPT_VERIFIER,
                ),
            )
        )
    return tuple(criteria)
