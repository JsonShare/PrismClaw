from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path

from prismclaw.engine.foundation.metrics import emit
from prismclaw.schema.agent.task_runtime import EvidenceRecord, SourceAttempt, SourceEvidence


_PATH_ARG_NAMES = ("file_path", "path", "file", "filepath")
_DECLARED_PATH_WRITE_TOOLS = frozenset({"write", "edit"})


def _workspace_relative(path: str, workspace_root: str) -> str | None:
    root = Path(workspace_root).resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    relative = candidate.resolve().relative_to(root).as_posix()
    return relative if relative != "." else None


def declared_paths(call: object) -> tuple[str, ...]:
    """从工具入参解析调用方声明的文件路径；解析失败即为空集。"""
    arguments = getattr(call, "arguments", None)
    if not isinstance(arguments, dict):
        return ()
    paths: list[str] = []
    for name in _PATH_ARG_NAMES:
        value = arguments.get(name)
        if isinstance(value, str) and value.strip():
            paths.append(value)
    return tuple(dict.fromkeys(paths))


def source_evidence_for_tool_result(
    call: object,
    result: object,
    *,
    child_run_id: str | None = None,
    child_session_id: str | None = None,
) -> list[SourceEvidence | SourceAttempt]:
    """Adapt parsed tool-call identity and arguments to source extraction."""
    from prismclaw.engine.execution.control.source_evidence import (
        extract_source_items,
    )

    return extract_source_items(
        tool_name=str(getattr(call, "name", "") or ""),
        arguments=getattr(call, "arguments", None),
        result=result,
        tool_call_id=getattr(call, "id", None),
        child_run_id=child_run_id,
        child_session_id=child_session_id,
    )


def record_tool_evidence(
    *,
    task_id: str,
    run_id: str,
    session_id: str,
    call: object,
    result: object,
    before: dict[str, tuple[int, int] | None],
    after: dict[str, tuple[int, int] | None],
    workspace_root: str,
    resolved_paths: dict[str, str],
    preserved_source_evidence: Sequence[object] | None = None,
) -> EvidenceRecord:
    """记录工具实际写入的工作区相对物理路径，禁止混入模型虚拟路径。

    ``before/after`` 以解析后的绝对路径为键；``evidence_files`` 直接使用
    工作区相对物理路径。
    """
    tool_name = str(getattr(call, "name", "") or "unknown_tool")
    status = "error" if bool(getattr(result, "is_error", False)) else "ok"
    wrote_paths: list[str] = []
    candidates: Iterable[str] = ()
    if status == "ok":
        control = getattr(result, "runtime_control", None)
        result_paths = getattr(control, "evidence_files", ()) if control else ()
        if result_paths:
            # 提交/生成工具最清楚实际产物；不能只从 file_path 入参猜测。
            candidates = (str(path) for path in result_paths)
        elif tool_name in _DECLARED_PATH_WRITE_TOOLS:
            # 只有声明路径的写工具能用前后 stat 推断；read 或同批其他工具
            # 造成的外部变化不能算到本次调用头上。bash 等由工具自报产物。
            candidates = (
                physical
                for path in declared_paths(call)
                if (physical := resolved_paths.get(path)) is not None
                and (observed := after.get(physical)) is not None
                and observed != before.get(physical)
            )
        for physical in candidates:
            try:
                path = _workspace_relative(physical, workspace_root)
            except (OSError, ValueError):
                continue
            if path is not None:
                wrote_paths.append(path)
    origin = "subagent" if tool_name == "sub_agent" else "main"
    if wrote_paths:
        emit(
            "evidence.write_paths_total",
            float(len(wrote_paths)),
            kind="counter",
            labels={"origin": origin},
        )
    verification = getattr(result, "metadata", None)
    runtime_control = getattr(result, "runtime_control", None)
    delivery_facts = getattr(runtime_control, "delivery_facts", None)
    from prismclaw.engine.execution.control.source_evidence import (
        parse_child_source_items,
    )

    source_evidence, source_attempts = parse_child_source_items(
        list(preserved_source_evidence or ())
    )
    if tool_name in {"sub_agent", "subagent_control"}:
        envelope = getattr(result, "subagent_envelope", None)
        child_payloads: list[object] = []
        if envelope:
            # 单成员 envelope 使用顶层字段；并行/批量 sub_agent 的各成员
            # 收据保存在 results[].source_evidence，不能只读顶层。
            # source_attempts 是主线可后续接入的独立字段；当前也接受带
            # record_type 的混合 source_evidence 列表。
            for attribute in ("source_evidence", "source_attempts"):
                child_payloads.extend(getattr(envelope, attribute, ()) or ())
        child_run_id = getattr(envelope, "run_id", None) if envelope else None
        child_session_id = getattr(envelope, "child_session_id", None) if envelope else None
        child_sources, child_attempts = parse_child_source_items(
            child_payloads,
            child_run_id=child_run_id,
            child_session_id=child_session_id,
        )
        source_evidence.extend(child_sources)
        source_attempts.extend(child_attempts)
        if envelope:
            for item in getattr(envelope, "results", ()) or ():
                item_payloads: list[object] = []
                for attribute in ("source_evidence", "source_attempts"):
                    item_payloads.extend(getattr(item, attribute, ()) or ())
                item_sources, item_attempts = parse_child_source_items(
                    item_payloads,
                    child_run_id=getattr(item, "run_id", None),
                    child_session_id=getattr(item, "child_session_id", None),
                )
                source_evidence.extend(item_sources)
                source_attempts.extend(item_attempts)
        # results[] 的成员身份优先于顶层批量调用身份；仅对缺少身份的
        # payload 补 envelope 身份。按稳定调用身份再次去重。
        source_evidence, _ = parse_child_source_items(
            [item.model_dump(mode="json") for item in source_evidence]
        )
        _, source_attempts = parse_child_source_items(
            [item.model_dump(mode="json") for item in source_attempts]
        )
    return EvidenceRecord(
        evidence_id=f"{task_id}:ev:{uuid.uuid4().hex[:12]}",
        task_id=task_id,
        run_id=run_id,
        session_id=session_id,
        tool_name=tool_name,
        status=status,
        wrote_paths=wrote_paths,
        origin=origin,
        content_sha256=(
            str(verification["content_sha256"])
            if isinstance(verification, dict) and verification.get("content_sha256")
            else None
        ),
        verification=(
            verification.get("delivery_verification")
            if isinstance(verification, dict)
            and isinstance(verification.get("delivery_verification"), dict)
            else None
        ),
        source_evidence=source_evidence,
        source_attempts=source_attempts,
        delivery_facts=delivery_facts if isinstance(delivery_facts, dict) else None,
    )
