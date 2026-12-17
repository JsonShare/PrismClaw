from __future__ import annotations

import codecs
import json
import logging
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from prismclaw.engine.execution.control.artifacts import (
    ArtifactScanner,
    matches_delivery_pattern,
)
from prismclaw.engine.foundation.metrics import emit
from prismclaw.schema.agent.task_runtime import (
    AcceptanceEvaluation,
    EvidenceRecord,
    ReviewDecisionRecord,
    TaskRuntimeState,
)
from prismclaw.schema.agent.task_types import TaskSpec

logger = logging.getLogger(__name__)

CriterionKind = Literal["file_exists", "file_nonempty", "format_parsable", "template_verified"]
CriterionStatus = Literal["met", "unmet", "unverifiable"]
CriterionScope = Literal["exact_file", "artifact_set"]

_TEXT_SUFFIXES = frozenset(
    {
        ".md",
        ".pdoc",
        ".txt",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".log",
        ".html",
    }
)
_ZIP_SUFFIXES = frozenset({".zip", ".xlsx", ".pptx", ".docx", ".odt", ".odp", ".ods"})


@dataclass(frozen=True)
class Criterion:
    """一条必需的完成要求。

    ``scope=exact_file`` 时 target 是 workspace 根相对路径；
    ``scope=artifact_set`` 时 target 是 session outbox 相对 glob，
    本轮增量中任一匹配文件合格即可。不存在“可选准则”或“仅提醒准则”。
    """

    kind: CriterionKind
    target: str | None = None
    scope: CriterionScope = "exact_file"
    verifier: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in {
            "file_exists",
            "file_nonempty",
            "format_parsable",
            "template_verified",
        }:
            raise ValueError(f"unknown criterion kind: {self.kind}")
        if self.scope not in {"exact_file", "artifact_set"}:
            raise ValueError(f"unknown criterion scope: {self.scope}")
        if self.kind == "template_verified" and not self.verifier:
            raise ValueError("template_verified criterion requires a verifier")

    def describe(self) -> str:
        subject = self.target or "本次运行产出的文件"
        return {
            "file_exists": f"存在产物：{subject}",
            "file_nonempty": f"产物非空：{subject}",
            "format_parsable": f"产物可解析：{subject}",
            "template_verified": f"模板验收通过：{subject}",
        }[self.kind]


@dataclass(frozen=True)
class CompletionContract:
    """一次 run 的机械完成要求；所有 criterion 均为 required。"""

    criteria: tuple[Criterion, ...]


@dataclass(frozen=True)
class CriterionOutcome:
    criterion: Criterion
    status: CriterionStatus
    evidence_ids: tuple[str, ...] = ()

    @property
    def code(self) -> str:
        if self.status == "unverifiable":
            return "verification_unavailable"
        return {
            "file_exists": "file_missing",
            "file_nonempty": "file_empty",
            "format_parsable": "format_unreadable",
            "template_verified": "template_verification_failed",
        }[self.criterion.kind]

    def describe(self) -> str:
        subject = self.criterion.target or "本次运行写出的文件"
        if self.status == "unverifiable":
            return f"无法完成必需验收：{subject}"
        return {
            "file_exists": f"缺少产物：{subject}",
            "file_nonempty": f"产物为空：{subject}",
            "format_parsable": f"产物无法解析：{subject}",
            "template_verified": f"模板验收未通过：{subject}",
        }[self.criterion.kind]


@dataclass(frozen=True)
class ReviewResult:
    outcomes: tuple[CriterionOutcome, ...]

    @property
    def gaps(self) -> tuple[CriterionOutcome, ...]:
        # 所有准则都是 required；unknown 不是通过，而是无法证明完成。
        return tuple(outcome for outcome in self.outcomes if outcome.status != "met")

    @property
    def accepted(self) -> bool:
        return not self.gaps

    def describe(self) -> tuple[str, ...]:
        return tuple(gap.describe() for gap in self.gaps)


def build_completion_contract(task_spec: TaskSpec) -> CompletionContract | None:
    """合并 TaskSpec 中已持久化的交付契约。"""
    from prismclaw.engine.execution.delivery.contracts import completion_criteria

    criteria: list[Criterion] = []
    if task_spec.review_contract is not None:
        criteria.extend(completion_criteria(task_spec.review_contract))
    if not criteria:
        return None
    return CompletionContract(tuple(criteria))


class CompletionReviewer:
    """准则逐条评估器。只读产物事实与证据台账，纯函数式，不写状态。

    ``artifact_candidates`` 提供「本次 run 实际产出」的绝对路径（outbox 增量）。
    精确文件只检查 target；artifact_set 在本轮增量中按 glob 选择候选。
    """

    def __init__(
        self,
        scanner: ArtifactScanner,
        *,
        artifact_candidates: Callable[[], Iterable[str]] | None = None,
        session_root: str | Path | None = None,
        allow_prior_task_writes: bool = False,
    ) -> None:
        self._scanner = scanner
        self._artifact_candidates = artifact_candidates
        self._session_root = Path(session_root) if session_root is not None else None
        self._allow_prior_task_writes = allow_prior_task_writes
        self._path_cache: dict[str, str | None] = {}

    def merge_criteria(
        self,
        existing: CompletionContract | None,
        extra: Iterable[Criterion],
    ) -> tuple[CompletionContract, int]:
        """合并新旧义务并按物理目标去重，返回实际新增数量。"""
        current = existing.criteria if existing is not None else ()
        unique_current = self.unique_criteria(current)
        merged = self.unique_criteria((*current, *extra))
        if len(merged) == len(unique_current) and existing is not None:
            return existing, 0
        return (
            CompletionContract(merged),
            len(merged) - len(unique_current),
        )

    def unique_criteria(self, criteria: Iterable[Criterion]) -> tuple[Criterion, ...]:
        """按物理目标合并 exact 义务的路径别名；无效 target 不丢弃。"""
        unique: list[Criterion] = []
        seen: set[tuple[object, ...]] = set()
        for criterion in criteria:
            identity: object = criterion.target
            if criterion.scope == "exact_file" and criterion.target:
                physical = self._physical_path(criterion.target)
                identity = physical if physical is not None else f"invalid:{criterion.target}"
            key = (
                criterion.kind,
                criterion.scope,
                criterion.verifier,
                identity,
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(criterion)
        return tuple(unique)

    def evaluate(
        self,
        contract: CompletionContract | None,
        evidence: Iterable[EvidenceRecord],
        *,
        run_id: str,
        session_id: str,
        task_id: str,
        task_spec: TaskSpec | None = None,
    ) -> ReviewResult:
        if contract is None:
            return ReviewResult(())
        records = tuple(
            record
            for record in evidence
            if record.status == "ok"
            and record.session_id == session_id
            and record.task_id == task_id
            and (self._allow_prior_task_writes or record.run_id == run_id)
        )
        run_artifacts = tuple(self._artifact_candidates()) if self._artifact_candidates else ()
        if self._allow_prior_task_writes:
            run_artifacts = tuple(
                dict.fromkeys(
                    (
                        *run_artifacts,
                        *(path for record in records for path in record.wrote_paths),
                    )
                )
            )
        criteria = self.unique_criteria(contract.criteria)
        outcomes = tuple(
            self._evaluate(criterion, records, run_artifacts, task_spec)
            for criterion in criteria
        )
        for outcome in outcomes:
            emit(
                "criterion.status_total",
                1.0,
                kind="counter",
                labels={"kind": outcome.criterion.kind, "status": outcome.status},
            )
        logger.info(
            "completion_review: revision_criteria=%d outcomes=%s",
            len(criteria),
            [
                (
                    outcome.criterion.kind,
                    outcome.criterion.target,
                    outcome.code,
                    outcome.status,
                )
                for outcome in outcomes
            ],
        )
        return ReviewResult(outcomes)

    def _physical_path(self, raw_path: str) -> str | None:
        """Normalize evidence and criterion paths to absolute physical identity."""
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        if raw_path in self._path_cache:
            return self._path_cache[raw_path]
        from prismclaw.engine.toolkit.file.workspace import (
            WorkspaceBoundaryError,
            WorkspaceResolver,
        )
        from prismclaw.schema.config.config import WorkspaceConfig

        workspace = self._scanner.workspace_root
        if workspace is None:
            resolved = str(Path(raw_path).expanduser())
        else:
            workspace = workspace.resolve()
            normalized = raw_path.replace("\\", "/")
            first = normalized.split("/", 1)[0]
            explicit_tool_path = first in {
                "outbox",
                "inbox",
                "context_blocks",
                "tool_results",
                "project",
                "sessions",
                ".refs",
            }
            if not explicit_tool_path:
                # 普通证据使用工作区根相对路径；任何上级穿越都拒绝。
                candidate = (workspace / normalized).resolve()
                try:
                    candidate.relative_to(workspace)
                except ValueError:
                    return None
                resolved = str(candidate)
            else:
                resolver = WorkspaceResolver(
                    WorkspaceConfig(workspaces={"default": str(workspace)})
                )
                try:
                    resolved = str(
                        resolver.resolve_within(
                            workspace,
                            normalized,
                            session_root=self._session_root,
                            for_write=False,
                        )
                    )
                except (WorkspaceBoundaryError, OSError, RuntimeError, ValueError):
                    if self._session_root is None:
                        # 纯评审/headless 没有会话映射，显式工具路径按唯一的
                        # workspace 根相对引用处理；越界仍一律拒绝。
                        candidate = (workspace / normalized).resolve()
                        try:
                            candidate.relative_to(workspace)
                        except ValueError:
                            resolved = None
                        else:
                            resolved = str(candidate)
                    else:
                        resolved = None
        self._path_cache[raw_path] = resolved
        return resolved

    def _evaluate(
        self,
        criterion: Criterion,
        records: tuple[EvidenceRecord, ...],
        run_artifacts: tuple[str, ...],
        task_spec: TaskSpec | None,
    ) -> CriterionOutcome:
        target = criterion.target if criterion.scope == "exact_file" else None
        if criterion.scope == "artifact_set":
            pattern = criterion.target or ""
            candidates = tuple(
                path
                for path in run_artifacts
                if matches_delivery_pattern(Path(path).name, pattern)
                or matches_delivery_pattern(self._outbox_rel(path), pattern)
            )
        else:
            candidates = (target,) if target else ()
        physical_candidates = tuple(
            physical for path in candidates if (physical := self._physical_path(path)) is not None
        )
        if candidates and not physical_candidates:
            return CriterionOutcome(criterion, "unverifiable")
        if not physical_candidates:
            return CriterionOutcome(criterion, "unmet")

        if criterion.kind == "file_exists":
            met = any(self._scanner.inspect(path).exists for path in physical_candidates)
            evidence_ids = self._evidence_ids_for_target(target, records) if target else ()
            return CriterionOutcome(
                criterion, "met" if met else "unmet", evidence_ids if met else ()
            )

        if criterion.kind == "file_nonempty":
            met = any(self._scanner.inspect(path).size > 0 for path in physical_candidates)
            evidence_ids = self._evidence_ids_for_target(target, records) if target else ()
            return CriterionOutcome(
                criterion, "met" if met else "unmet", evidence_ids if met else ()
            )

        if criterion.kind == "template_verified":
            return self._template_verification(
                criterion, physical_candidates, records, task_spec
            )

        verdicts = [self._parsable(path) for path in physical_candidates]
        evidence_ids = self._evidence_ids_for_target(target, records) if target else ()
        if any(verdict is True for verdict in verdicts):
            return CriterionOutcome(criterion, "met", evidence_ids)
        if all(verdict is None for verdict in verdicts):
            # 必需格式没有探针时不能伪装成通过。
            return CriterionOutcome(criterion, "unverifiable")
        return CriterionOutcome(criterion, "unmet")

    def _evidence_ids_for_target(
        self, target: str | None, records: tuple[EvidenceRecord, ...]
    ) -> tuple[str, ...]:
        physical_target = self._physical_path(target) if target else None
        if physical_target is None:
            return ()
        return tuple(
            dict.fromkeys(
                record.evidence_id
                for record in records
                if any(
                    self._physical_path(raw_path) == physical_target
                    for raw_path in record.wrote_paths
                )
            )
        )

    def _outbox_rel(self, path: str) -> str:
        normalized = path.replace("\\", "/")
        marker = "/outbox/"
        if marker in normalized:
            return "outbox/" + normalized.split(marker, 1)[1]
        return Path(normalized).name

    def _template_verification(
        self,
        criterion: Criterion,
        candidates: tuple[str, ...],
        records: tuple[EvidenceRecord, ...],
        task_spec: TaskSpec | None,
    ) -> CriterionOutcome:
        import hashlib

        for physical_path in candidates:
            resolved = Path(physical_path)
            if not resolved.is_file():
                continue
            digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            receipt = next(
                (
                    record
                    for record in reversed(records)
                    if record.content_sha256 == digest
                    and self._valid_verification(
                        record, criterion.verifier, resolved, task_spec
                    )
                    and any(
                        self._physical_path(wrote_path) == physical_path
                        for wrote_path in record.wrote_paths
                    )
                ),
                None,
            )
            if receipt is not None and self._renderer_available(criterion.verifier):
                return CriterionOutcome(criterion, "met", (receipt.evidence_id,))
        return CriterionOutcome(criterion, "unverifiable")

    @staticmethod
    def _renderer_available(verifier: str | None) -> bool:
        from prismclaw.engine.execution.delivery.verifiers import (
            renderer_available,
        )

        return renderer_available(verifier)

    @staticmethod
    def _valid_verification(
        record: EvidenceRecord,
        verifier: str | None,
        report_path: Path,
        task_spec: TaskSpec | None,
    ) -> bool:
        from prismclaw.engine.execution.delivery.verifiers import (
            ReceiptContext,
            receipt_valid,
        )

        return receipt_valid(
            verifier,
            record.verification,
            ReceiptContext(report_path=report_path, task_spec=task_spec),
        )

    def _parsable(self, path: str) -> bool | None:
        """True/False 是机械判定；None 表示该扩展名无结构探针（不可核）。"""
        resolved = self._scanner.resolve(path)
        suffix = resolved.suffix.lower()
        if not resolved.is_file():
            return False
        if suffix in _ZIP_SUFFIXES:
            return zipfile.is_zipfile(resolved)
        if suffix == ".svg":
            try:
                root = ET.parse(resolved).getroot()
            except (OSError, ET.ParseError):
                return False
            return root.tag.rsplit("}", 1)[-1] == "svg"
        if suffix in {".tif", ".tiff"}:
            try:
                from PIL import Image, UnidentifiedImageError

                with Image.open(resolved) as image:
                    image.verify()
            except (OSError, UnidentifiedImageError, ValueError):
                return False
            return True
        if suffix in _TEXT_SUFFIXES:
            try:
                with resolved.open("rb") as handle:
                    head = handle.read(8192)
                # 8192 字节边界可能正好切断一个多字节 UTF-8 字符。增量解码
                # final=False 只容忍末尾不完整序列，文件中间的非法字节仍会
                # 报错；JSON 等结构化格式随后仍会完整读取并严格解析。
                decoder = codecs.getincrementaldecoder("utf-8")("strict")
                decoder.decode(head, final=False)
            except (OSError, UnicodeDecodeError):
                return False
            if suffix == ".json":
                try:
                    json.loads(resolved.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    return False
            return True
        return None


_STATUS_MAP: dict[CriterionStatus, str] = {
    "met": "met",
    "unmet": "unmet",
    "unverifiable": "unknown",
}


def build_review_record(
    *,
    task_runtime: TaskRuntimeState,
    result: ReviewResult,
    evidence: Iterable[EvidenceRecord] = (),
    source_user_entry_id: str = "",
    run_id: str | None = None,
    session_id: str | None = None,
    has_explicit_contract: bool = False,
    decision_verdict: str | None = None,
    terminal_reason: str | None = None,
) -> ReviewDecisionRecord:
    from prismclaw.engine.execution.control.delivery_manifest import (
        build_delivery_manifest,
    )

    gaps = result.describe()
    if decision_verdict == "TERMINATE":
        verdict = (
            "blocked"
            if terminal_reason
            in {
                "needs_user_input",
                "blocked_member",
                "blocked_declared",
                "blocked_tools_denied",
                "blocked_background_job",
                "blocked_no_progress",
            }
            else "terminated"
        )
        if terminal_reason == "blocked_no_progress" and gaps:
            reason = "交付物未通过验收：" + "；".join(gaps)
        else:
            reason = f"内核终止，不作为完成受理：{terminal_reason or 'unspecified'}。"
    else:
        verdict = "complete" if result.accepted else "repair"
        reason = (
            "完成申报受理：机械可核对项无缺口。"
            if result.accepted
            else "完成申报未受理：" + "；".join(gaps)
        )
    return ReviewDecisionRecord(
        decision_id=f"{task_runtime.task_id}:review:{uuid.uuid4().hex[:10]}",
        task_id=task_runtime.task_id,
        source_user_entry_id=source_user_entry_id,
        verdict=verdict,
        reason=reason,
        terminal_reason=terminal_reason,
        decision_verdict=decision_verdict,
        evidence_ids=sorted(
            {
                evidence_id
                for outcome in result.outcomes
                if outcome.status == "met"
                for evidence_id in outcome.evidence_ids
            }
        ),
        acceptance_evaluation=[
            AcceptanceEvaluation(
                criterion=outcome.criterion.describe(),
                status=_STATUS_MAP[outcome.status],
                evidence_ids=list(outcome.evidence_ids),
                note=None if outcome.status == "met" else outcome.describe(),
            )
            for outcome in result.outcomes
        ],
        delivery_manifest=build_delivery_manifest(
            task_id=task_runtime.task_id,
            run_id=run_id,
            session_id=session_id or task_runtime.session_id,
            evidence=evidence,
            review=result if has_explicit_contract else None,
            has_explicit_contract=has_explicit_contract,
            terminal_reason=terminal_reason,
            decision_verdict=decision_verdict,
        ),
    )
