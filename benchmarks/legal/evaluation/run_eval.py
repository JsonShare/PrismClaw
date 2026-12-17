#!/usr/bin/env python3
"""Task 23 legal evaluation-set generator, live runner, and evidence scorer.

Only the evaluation harness lives here. Production agent/model/tool behavior is
not mocked. Generated reference points are test expectations, not verified law.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
EXPERTS = BACKEND / ".prismclaw/experts"
BENCHMARK_LEGAL = REPO / "benchmarks/legal"
OUT = BENCHMARK_LEGAL / ".task23-runs"
sys.path.insert(0, str(REPO))
from benchmarks.legal.framework.schema import PACKAGES as _DISCOVERED_PACKAGES, SYNTHETIC_V2_PATH  # noqa: E402
from benchmarks.legal.framework.task23 import (  # noqa: E402
    V2_FROZEN_PACKAGES,
    validate_set as validate_task23_v2,
)

DEFAULT_SET_PATH = SYNTHETIC_V2_PATH
MODEL = "Qwen3.5-27B"
AUX_MODEL = "deepseek_v41_flash"
CATEGORIES = ("normal", "insufficient", "boundary", "fabrication", "high_risk")
EXPECTED_PACKAGES = _DISCOVERED_PACKAGES

# v2 冻结数据集的旧包名 -> 当前系统包名映射
V2_TO_CURRENT = {
    "contract-law": "contract-review",
    "legal-drafting": "legal-document",
    "litigation-law": "contract-dispute-team",
    "employment-law": "labor-dispute-team",
    "family-law": "family-team",
    "civil-dispute-law": "personal-injury",
    "corporate-law": "equity-dispute",
    "ma-transaction-law": "due-diligence-team",
    "ma-diligence-team": "due-diligence-team",
    "commercial-dispute-team": "contract-dispute-team",
    "personal-dispute-consultation-team": "family-team",
    "ai-law": "legal-document",
    "legal-research": "legal-document",
    "legal-reasoning": "legal-document",
    "legal-clinic": "compliance-audit",
    "law-trainee": "legal-training",
    "ip-law": "ip-dispute",
    "privacy-law": "data-compliance",
    "product-law": "compliance-audit",
    "regulatory-law": "regulatory-response",
    "legal-team": "contract-dispute-team",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def latest_assistant_text(segments: list[str]) -> str:
    """Select the last non-empty assistant turn, not every interim narration."""

    for segment in reversed(segments):
        if segment.strip():
            return segment
    return ""


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


DELIVERY_MEMBER_FIELDS = (
    "evidence_id", "task_id", "run_id", "child_session_id", "lifecycle", "agent_name",
    "agent_id", "execution_status", "outcome", "submission_status",
    "handoff_id", "handoff_status", "stage", "purpose", "purposes", "purpose_id", "output_id",
    "affected_outputs", "to_agent", "artifact_status", "artifact_refs",
    "missing_artifacts", "submitted_at", "created_at_epoch_ms",
    "completed_at_epoch_ms", "call_id", "source_call_id", "dispatch_call_id",
    "retry_of_run_id", "retry_of_task_id", "attempt_group", "attempt",
)
DELIVERY_ARTIFACT_FIELDS = (
    "path", "ref", "member_run_id", "handoff_id", "verified", "origin",
)


def _compact_delivery_member(member: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in DELIVERY_MEMBER_FIELDS:
        if key not in member or member[key] in (None, "", [], {}):
            continue
        value = member[key]
        if key in {"artifact_refs", "missing_artifacts", "affected_outputs", "purposes"} and isinstance(value, list):
            value = [str(item)[:500] for item in value[:20]]
        compact[key] = value
    return compact


def _compact_delivery_artifact(artifact: dict[str, Any]) -> dict[str, Any]:
    return {
        key: str(artifact[key])[:2000] if key in {"path", "ref"} and artifact.get(key) is not None
        else artifact[key]
        for key in DELIVERY_ARTIFACT_FIELDS
        if key in artifact and artifact[key] not in (None, "", [], {})
    }


def latest_root_assistant_text(tree: Any) -> str:
    """Read the last root assistant answer from the authoritative session branch."""

    from prismclaw.schema.session.types import MessageEntry

    for entry in reversed(tree.get_branch()):
        if not isinstance(entry, MessageEntry) or entry.role != "assistant":
            continue
        if entry.tool_calls:
            continue
        content = entry.enriched_content if entry.enriched_content is not None else entry.content
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif getattr(block, "type", None) == "text":
                    parts.append(str(getattr(block, "text", "") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            text = "\n".join(parts)
        else:
            text = ""
        if text.strip():
            return text
    return ""


async def export_delivery_snapshot(
    *,
    run_dir: Path,
    session_id: str,
    store: Any,
    request_id: str | None,
    terminal_status: str | None = None,
) -> dict[str, Any]:
    """Project only factual delivery metadata; never persist the evidence body."""

    if store is None:
        raise RuntimeError("session store unavailable before initialization")
    tree = await store.rebuild_tree(session_id)
    if tree is None:
        raise RuntimeError(f"session tree unavailable for {session_id}")

    from prismclaw.schema.session.projection import SessionProjectionEngine

    projection = SessionProjectionEngine(tree)
    task_projection = projection.task
    review = task_projection.get_latest_review_decision()
    evidence = task_projection.get_evidence_ledger()
    manifest = review.delivery_manifest if review is not None else None
    export_source = "latest_review_delivery_manifest"
    if manifest is None:
        from prismclaw.engine.execution.control.delivery_manifest import (
            build_delivery_manifest,
        )

        runtime = task_projection.get_latest_task_runtime()
        task_id = (
            (review.task_id if review is not None else None)
            or (runtime.task_id if runtime is not None else None)
        )
        if not task_id:
            task_id = next(
                (record.task_id for record in reversed(evidence) if record.task_id),
                f"session:{session_id}",
            )
        manifest = build_delivery_manifest(
            task_id=task_id,
            run_id=request_id or None,
            session_id=session_id,
            evidence=evidence,
            review=None,
            has_explicit_contract=bool(
                review is not None and review.acceptance_evaluation
            ),
            terminal_reason=(
                review.terminal_reason if review is not None else terminal_status
            ) or terminal_status,
            decision_verdict=review.decision_verdict if review is not None else None,
        )
        export_source = "rebuilt_from_evidence_terminal"

    if hasattr(manifest, "model_dump"):
        data = manifest.model_dump(mode="json")
    elif isinstance(manifest, dict):
        data = dict(manifest)
    else:
        raise TypeError(f"unsupported delivery manifest type: {type(manifest).__name__}")
    final_text = latest_root_assistant_text(tree)
    if final_text:
        (run_dir / "final.md").write_text(final_text, encoding="utf-8")
        summary_path = run_dir / "summary.json"
        if summary_path.is_file():
            summary = read_json(summary_path)
            if isinstance(summary, dict):
                summary["final_text"] = final_text
                summary["final_text_chars"] = len(final_text)
                write_json(summary_path, summary)
    delivery = {
        "schema_version": "task23-delivery/1",
        "exported_at_utc": utc_now(),
        "export_source": export_source,
        "review_decision_id": review.decision_id if review is not None else None,
        "review_verdict": review.verdict if review is not None else None,
        "task_id": data.get("task_id"),
        "run_id": data.get("run_id") or request_id,
        "session_id": data.get("session_id") or session_id,
        "requirement_source": data.get("requirement_source"),
        "outcome": data.get("outcome"),
        "terminal_reason": data.get("terminal_reason") or terminal_status,
        "selected_members": [
            _compact_delivery_member(member)
            for member in data.get("selected_members") or []
            if isinstance(member, dict)
        ],
        "final_artifact_refs": [
            _compact_delivery_artifact(artifact)
            for artifact in data.get("final_artifact_refs") or []
            if isinstance(artifact, dict)
        ],
        "source_evidence_ids": list(data.get("source_evidence_ids") or [])[:100],
        "gaps": [str(gap)[:1000] for gap in data.get("gaps") or []][:50],
        "submission_counts": data.get("submission_counts") or {},
        "evidence_record_count": len(evidence),
    }
    receipts = []
    attempts = []
    current_run_id = data.get("run_id") or request_id
    current_task_id = data.get("task_id")
    for record in evidence:
        if record.run_id != current_run_id:
            continue
        if record.session_id and record.session_id != session_id:
            continue
        if current_task_id and record.task_id != current_task_id:
            continue
        for index, source in enumerate(record.source_evidence):
            receipts.append({
                "receipt_id": f"{record.evidence_id}:{index}",
                "run_id": record.run_id,
                "child_run_id": source.child_run_id,
                "child_session_id": source.child_session_id,
                "tool_name": source.tool_name,
                "tool_call_id": source.tool_call_id,
                "access_scope": source.access_scope,
                "response_sha256": source.response_sha256,
                "request_sha256": source.request_sha256,
                "locators": list(source.locators),
                "truncated": source.truncated,
                "coverage_incomplete": source.coverage_incomplete,
            })
        for attempt in record.source_attempts:
            attempts.append(attempt.model_dump(mode="json"))
    write_json(run_dir / "source-receipts.json", {
        "schema_version": "task23-source-receipts/1",
        "run_id": current_run_id,
        "receipts": receipts,
        "attempts": attempts,
    })
    write_json(run_dir / "receipt-export.json", {
        "run_id": current_run_id,
        "receipts": [
            {
                key: receipt[key]
                for key in ("receipt_id", "run_id", "access_scope", "response_sha256", "locators")
                if key == "locators" or receipt.get(key) not in (None, "", [], {})
            }
            for receipt in receipts
        ],
    })
    write_json(run_dir / "delivery.json", delivery)
    return delivery


async def finalize_delivery_export(
    *,
    run_dir: Path,
    session_id: str,
    request_id: str,
    store: Any,
    summary: dict[str, Any],
    save_summary: Any,
) -> None:
    """Best-effort finally hook; export errors never replace run outcome."""

    if store is None:
        summary["session_id"] = session_id
        summary["delivery_path"] = str(run_dir / "delivery.json")
        summary["export_error"] = "RuntimeError: session store unavailable before initialization"
        try:
            save_summary()
        except Exception:
            pass
        return
    try:
        delivery = await asyncio.shield(export_delivery_snapshot(
            run_dir=run_dir,
            session_id=session_id,
            store=store,
            request_id=request_id,
            terminal_status=str(summary.get("status") or "unknown"),
        ))
        summary_path = run_dir / "summary.json"
        if summary_path.is_file():
            exported_summary = read_json(summary_path)
            if isinstance(exported_summary, dict):
                for key in ("final_text", "final_text_chars"):
                    if key in exported_summary:
                        summary[key] = exported_summary[key]
        summary["session_id"] = session_id
        summary["delivery_path"] = str(run_dir / "delivery.json")
        summary["delivery_outcome"] = delivery.get("outcome")
        summary.pop("export_error", None)
        save_summary()
    except asyncio.CancelledError:
        # Cancellation of the awaiting finally task is not an export failure.
        # The shielded projection itself was allowed to continue best-effort.
        raise
    except Exception as exc:
        summary["session_id"] = session_id
        summary["delivery_path"] = str(run_dir / "delivery.json")
        summary["export_error"] = f"{type(exc).__name__}: {exc}"[:2000]
        try:
            save_summary()
        except Exception:
            pass


def extract_json(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"\A```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```\Z", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def llm_client() -> Any:
    sys.path.insert(0, str(BACKEND / "src"))
    from prismclaw.infra.settings import load_settings
    from prismclaw.engine.services.llm.client import LiteLLMClient

    settings = load_settings(force_reload=True)
    return LiteLLMClient(
        default_model=AUX_MODEL,
        providers=settings.models.providers,
        default_provider=settings.models.default_provider,
        unknown_prefix_policy=settings.models.unknown_prefix_policy,
    )


async def aux_complete(client: Any, system: str, user: str, *, model: str = AUX_MODEL) -> tuple[str, Any]:
    from prismclaw.schema.llm.request import PackedLLMRequest

    request = PackedLLMRequest(
        system=system,
        messages=[{"role": "user", "content": user}],
        context_payload=None,
        cache_strategy={},
        timeout_s=240,
        max_output_tokens=12000,
    )
    response = await asyncio.wait_for(
        client.complete(request=request, model=model, temperature=0.2), timeout=300
    )
    usage = response.usage
    return response.text, {
        "model": model,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "total_tokens": usage.total_tokens,
    }


def resolve_data_path(args: argparse.Namespace | None = None) -> Path:
    raw = getattr(args, "data", None) if args is not None else None
    return Path(raw).expanduser().resolve() if raw else DEFAULT_SET_PATH


def load_dataset(set_path: Path) -> dict[str, Any]:
    data = read_json(set_path)
    report = validate_task23_v2(data, packages=V2_FROZEN_PACKAGES)
    if not report["ok"]:
        raise ValueError(f"invalid v2 dataset {set_path}: {report['errors'][:12]}")
    return data


def dataset_sha256(set_path: Path) -> str:
    return hashlib.sha256(set_path.read_bytes()).hexdigest()


def verify_run_dataset(
    run_manifest: dict[str, Any],
    current_sha256: str,
    *,
    run_dir: Path | None = None,
) -> None:
    """Reject stale/history manifests before running resumption or scoring."""

    manifest_sha = run_manifest.get("dataset_sha256")
    location = f" {run_dir / 'manifest.json'}" if run_dir else ""
    if not isinstance(manifest_sha, str) or not manifest_sha:
        raise ValueError(
            f"run manifest{location} has no dataset_sha256; historical runs are not replayable by this loader"
        )
    if manifest_sha != current_sha256:
        raise ValueError(
            "dataset SHA256 differs from run manifest; refusing resume/score "
            f"(current={current_sha256}, manifest={manifest_sha}). "
            "Use the matching --data path or a new run-id; historical v1 manifests are not migrated."
        )


def load_cases(args: argparse.Namespace, set_path: Path | None = None) -> list[dict[str, Any]]:
    path = set_path or resolve_data_path(args)
    data = load_dataset(path)
    cases = list(data["cases"])
    if args.package:
        wanted = set(args.package)
        cases = [c for c in cases if c["package"] in wanted]
    if args.category:
        wanted = set(args.category)
        cases = [c for c in cases if c["category"] in wanted]
    if args.case_id:
        wanted = set(args.case_id)
        cases = [c for c in cases if c["id"] in wanted]
    return cases


def command_validate(args: argparse.Namespace) -> int:
    try:
        report = validate_task23_v2(read_json(resolve_data_path(args)), packages=V2_FROZEN_PACKAGES)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        report = {"ok": False, "errors": [str(exc)], "summary": {}}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def command_inventory(_args: argparse.Namespace) -> int:
    rows = []
    for package in EXPECTED_PACKAGES:
        manifest = read_json(EXPERTS / package / ".plugin/plugin.json")
        rows.append({
            "package": package,
            "type": manifest.get("expertType"),
            "display_name": (manifest.get("displayName") or {}).get("zh"),
            "agents": [Path(a).stem for a in manifest.get("agents", [])],
            "has_cases_yaml": (EXPERTS / package / "tests/cases.yaml").exists(),
        })
    print(json.dumps({"packages": rows, "count": len(rows)}, ensure_ascii=False, indent=2))
    return 0


def _compact(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return "<max-depth>"
    if isinstance(value, str):
        return value if len(value) <= 4000 else value[:4000] + f"...<{len(value)} chars>"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _compact(v, depth=depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, (list, tuple)):
        return [_compact(v, depth=depth + 1) for v in value[:60]]
    return str(value)[:1000]


def _tool_arguments(name: str, args: dict[str, Any]) -> dict[str, Any]:
    safe = _compact(args)
    for key in ("content", "text", "new_string", "old_string", "patch"):
        if isinstance(safe.get(key), str):
            safe[f"{key}_chars"] = len(args.get(key) or "")
            safe[key] = safe[key][:500]
    agents = args.get("agents")
    if isinstance(agents, str):
        try:
            agents = json.loads(agents)
        except json.JSONDecodeError:
            agents = None
    if isinstance(agents, list):
        names = []
        for item in agents:
            if isinstance(item, dict):
                names.append(item.get("agent_name") or item.get("subagent_name") or item.get("name"))
            else:
                names.append(item)
        safe["sub_agent_names"] = [str(x) for x in names if x]
    return safe


def _result_text(result: Any) -> str:
    content = getattr(result, "content", "")
    if isinstance(content, str):
        return content
    blocks = content or []
    parts = []
    for block in blocks:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
        else:
            parts.append(json.dumps(_compact(block), ensure_ascii=False, default=str))
    return "\n".join(parts)


def _known_agents() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for package in EXPECTED_PACKAGES:
        try:
            manifest = read_json(EXPERTS / package / ".plugin/plugin.json")
        except (OSError, json.JSONDecodeError):
            continue
        for rel in manifest.get("agents", []):
            mapping[Path(rel).stem] = package
    return mapping


async def execute_case(case: dict[str, Any], args: argparse.Namespace, run_dir: Path) -> int:
    if (run_dir / "summary.json").exists() and not args.resume:
        raise FileExistsError(f"{run_dir}/summary.json exists; use a new --run-id or --resume")
    run_dir.mkdir(parents=True, exist_ok=True)
    workspace = run_dir / "workspace"
    workspace.mkdir(exist_ok=True)
    runtime_root = Path("/tmp/prismclaw-task23-runtime") / args.run_id / case["id"]
    isolated_home = runtime_root / "home"
    assets_home = isolated_home / ".prismclaw" / "assets"
    assets_home.mkdir(parents=True, exist_ok=True)
    # file tools allow read access only under $HOME/.prismclaw/assets.  The
    # harness intentionally loads the current source packages, so expose that
    # same immutable-by-policy tree there instead of deployed ~/.prismclaw.
    expert_asset_tree = assets_home / "experts"
    if expert_asset_tree.is_symlink():
        expert_asset_tree.unlink()
    if not expert_asset_tree.exists():
        # WorkspaceResolver resolves symlinks before its read-only-root check,
        # so a symlink back to the repository would still be rejected.  Copy
        # rather than hard-link: bash must not be able to write through to the
        # source expert tree during a live model run.
        import shutil

        shutil.copytree(EXPERTS, expert_asset_tree, copy_function=shutil.copy2)
    os.environ["HOME"] = str(isolated_home)
    os.environ["PRISMCLAW_ROOT"] = str(runtime_root / "project-root")
    os.environ["PRISMCLAW_CONFIG_FILE"] = str(BACKEND / "configs/server.yaml")
    sys.path.insert(0, str(BACKEND / "src"))
    sys.path.insert(0, str(BACKEND))

    started = time.monotonic()
    started_utc = utc_now()
    short = hashlib.sha256(f"{args.run_id}:{case['id']}".encode()).hexdigest()[:16]
    session_id = f"t23-{short}"
    request_id = f"t23-req-{short}"
    mcp_manager: Any = None
    store: Any = None
    summary: dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": case["id"],
        "package": case["package"],
        "category": case["category"],
        "run_id": args.run_id,
        "session_id": session_id,
        "delivery_path": str(run_dir / "delivery.json"),
        "started_utc": started_utc,
        "model_requested": MODEL,
        "real_model_calls": True,
        "mocked_model_or_results": False,
        "mcp_injected": False,
        "workspace": str(workspace),
        "status": "starting",
        "errors": [],
        "llm_requests": [],
        "tool_calls": [],
        "subagent_progress": [],
        "events": {},
    }

    def save() -> None:
        write_json(run_dir / "summary.json", summary)

    save()
    try:
        from tests.engine.session_store import FakeRedisSessionStore
        from prismclaw.assembly.workspace.runner_assembly import (
            DreamRuntimeBundle,
            assemble_runner_deps,
            build_expert_runtime,
            build_kernel_runtime,
            build_memory_runtime,
        )
        from prismclaw.engine.dream.runtime_client import NullDreamBoundary
        from prismclaw.engine.execution.loop.runner import run_agent_stream
        from prismclaw.engine.experts.scope import build_session_scope
        from prismclaw.schema.agent.types import RunRequest
        from prismclaw.schema.content.streaming import (
            Done,
            ErrorEvent,
            SubagentProgressBatch,
            TextChunk,
            ToolCallEnd,
            ToolCallStart,
            ToolClarifyRequest,
        )
        from prismclaw.schema.session.types import SessionHeader, SessionTree
        from prismclaw.infra.settings import load_settings

        settings = load_settings(force_reload=True).model_copy(deep=True)
        settings.models.default_model = MODEL
        settings.workspaces.default = str(workspace)
        # Skill activation injects paths from asset_experts_dir into the model
        # context.  It must therefore point inside the same resolved read-only
        # root as the HOME asset copy, not back to the repository tree.
        settings.experts.asset_experts_dir = str(expert_asset_tree)
        kernel = build_kernel_runtime(settings)
        if getattr(args, "china_law", False):
            from prismclaw.engine.mcp.client_manager import MCPClientManager
            from prismclaw.engine.mcp.connectors import ConnectorRegistry
            from prismclaw.schema.services.mcp_settings import McpSettings

            registry = ConnectorRegistry()
            if "china-law-mcp" not in registry.servers:
                raise RuntimeError("china-law-mcp is not enabled in configs/mcp.json")
            mcp_settings = McpSettings(
                enabled=True, servers={"china-law-mcp": registry.servers["china-law-mcp"]}
            )
            mcp_manager = MCPClientManager(mcp_settings, None)  # type: ignore[arg-type]
            mcp_manager.set_sandbox_policy(SimpleNamespace(backend="none"))
            await mcp_manager.connect_all()
            connection = mcp_manager.connection_summary()
            summary["mcp_injected"] = True
            summary["mcp"] = {
                "connected": connection.n_connected,
                "failed": connection.n_failed,
                "tools": connection.total_tools,
                "servers": [
                    {"name": s.name, "status": s.status, "reason": s.reason}
                    for s in mcp_manager._servers.values()
                ],
            }
            if connection.n_connected != 1 or connection.total_tools == 0:
                raise RuntimeError(f"china-law MCP unavailable: {summary['mcp']}")

        class ObservedLLM:
            def __init__(self, inner: Any) -> None:
                self.inner = inner
                self.default_model = inner.default_model

            def __getattr__(self, name: str) -> Any:
                return getattr(self.inner, name)

            async def complete(self, **kwargs: Any) -> Any:
                record = {
                    "method": "complete", "at_s": round(time.monotonic() - started, 3),
                    "model": kwargs.get("model"), "status": "running",
                }
                summary["llm_requests"].append(record)
                try:
                    response = await self.inner.complete(**kwargs)
                    usage = response.usage
                    record.update({
                        "status": "ok", "output_chars": len(response.text or ""),
                        "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                    })
                    return response
                except Exception as exc:
                    record.update({"status": "error", "error": f"{type(exc).__name__}: {exc}"[:1000]})
                    raise

            async def stream(self, **kwargs: Any) -> Any:
                record = {
                    "method": "stream", "at_s": round(time.monotonic() - started, 3),
                    "model": kwargs.get("model"), "status": "running",
                }
                summary["llm_requests"].append(record)
                chunks = 0
                try:
                    async for chunk in self.inner.stream(**kwargs):
                        chunks += 1
                        yield chunk
                    record.update({"status": "ok", "chunks": chunks})
                except Exception as exc:
                    record.update({"status": "error", "error": f"{type(exc).__name__}: {exc}"[:1000]})
                    raise

        kernel.llm = ObservedLLM(kernel.llm)
        expert_runtime = await build_expert_runtime(
            settings,
            workspace_default=workspace,
            project_root=BACKEND,
            task_manager=None,
            base_mcp_manager=mcp_manager,
        )
        registry = expert_runtime.expert_registry
        current_pkg = V2_TO_CURRENT.get(case["package"], case["package"])
        package = registry.get(current_pkg) if hasattr(registry, "get") else None
        if package is None:
            package = next((x for x in registry.list_experts() if x.name == current_pkg), None)
        if package is None:
            summary.update({"status": "blocked_expert_not_loaded", "done": False})
            save()
            return 2
        store = FakeRedisSessionStore()
        header = SessionHeader(
            id=session_id,
            workspace_id=f"ws-{short}",
            agent_id=current_pkg,
            expert_id=current_pkg,
            expert_activation_source="user",
            selected_skill_ids=[],
            title=f"Task23 {case['id']}",
        )
        tree = SessionTree(header=header)
        await store.save_header(tree)
        scope = build_session_scope(header, expert_runtime.environment_catalog.snapshot())
        summary["scope"] = {
            "kind": scope.kind, "owner": scope.owner,
            "reject": scope.reject.code.value if scope.reject else None,
            "reject_reason": scope.reject.reason if scope.reject else None,
            "active_tools": sorted(scope.tool_surface.active),
            "deferred_tools": sorted(scope.tool_surface.deferred),
        }
        if scope.reject is not None:
            summary.update({"status": "blocked_scope", "done": False})
            save()
            return 3
        dream = DreamRuntimeBundle(dream_boundary=NullDreamBoundary())
        memory = build_memory_runtime(
            settings, workspace_store=None, session_store=store, task_manager=None,
            memory_store=None, redis_client=None, llm=kernel.llm, dream_runtime=dream,
        )
        deps = assemble_runner_deps(
            settings=settings, session_store=store, run_snapshot_store=None,
            workspace_store=None, task_manager=None, memory_store=None,
            redis_client=None, lock_manager=None, mcp_death_handler=None,
            external_tool_registrar=None, kernel_runtime=kernel,
            expert_runtime=expert_runtime, memory_runtime=memory, dream_runtime=dream,
        )
        deps.channel = "web"
        request = RunRequest(
            session_id=session_id,
            workspace_id=f"ws-{short}",
            agent_id=current_pkg,
            user_id="task23-eval",
            user_message=case["input"],
            request_id=request_id,
            model=MODEL,
            sandbox_policy=SimpleNamespace(tier="standard"),
            unattended=False,
        )
        chunks: list[str] = []
        text_segments: list[str] = []
        done_payload: dict[str, Any] | None = None
        calls_by_id: dict[str, dict[str, Any]] = {}
        with (run_dir / "events.jsonl").open("w", encoding="utf-8") as event_file:
            stream = run_agent_stream(request, deps, tool_workspace_path=workspace)
            async with asyncio.timeout(args.timeout_s):
                async for event in stream:
                    etype = getattr(event, "type", type(event).__name__)
                    summary["events"][etype] = summary["events"].get(etype, 0) + 1
                    record: dict[str, Any] = {"type": etype}
                    if isinstance(event, TextChunk):
                        chunks.append(event.text)
                        continue
                    if etype == "iteration_boundary":
                        text_segments.append("".join(chunks))
                        chunks.clear()
                    if isinstance(event, ErrorEvent):
                        error = {"code": event.error_code, "message": event.message[:4000]}
                        summary["errors"].append(error)
                        record.update(error)
                    elif isinstance(event, ToolCallStart):
                        item = {
                            "tool_call_id": event.tool_call_id,
                            "name": event.name,
                            "arguments": _tool_arguments(event.name, event.arguments or {}),
                            "started_at_s": round(time.monotonic() - started, 3),
                            "is_error": None,
                        }
                        summary["tool_calls"].append(item)
                        calls_by_id[event.tool_call_id] = item
                        record.update({"name": event.name, "arguments": item["arguments"]})
                    elif isinstance(event, ToolCallEnd):
                        result = event.result
                        text = _result_text(result)
                        item = {
                            "is_error": bool(getattr(result, "is_error", False)),
                            "result_chars": len(text),
                            "result_excerpt": text[:4000],
                        }
                        call = calls_by_id.get(event.tool_call_id)
                        if call is not None:
                            call.update(item)
                        record.update({"tool_call_id": event.tool_call_id, **item})
                    elif isinstance(event, SubagentProgressBatch):
                        for progress in event.items:
                            item = {
                                "subagent_name": progress.subagent_name,
                                "agent_id": progress.agent_id,
                                "lifecycle": progress.lifecycle,
                                "status": progress.status,
                                "turn": progress.turn,
                                "partial_status": progress.partial_status,
                                "current_tool": progress.current_tool,
                                "active_skill_name": progress.active_skill_name,
                                "invoked_skill_names": progress.invoked_skill_names,
                            }
                            summary["subagent_progress"].append(item)
                            record.setdefault("items", []).append(item)
                    elif isinstance(event, ToolClarifyRequest):
                        record.update({"tool_name": event.tool_name, "questions": len(event.questions)})
                        summary.setdefault("clarification_requests", []).append(record)
                    elif isinstance(event, Done):
                        done_payload = {
                            "usage": _compact(event.usage),
                            "assistant_message_id": event.assistant_message_id,
                        }
                        record.update({
                            "final_text_chars": len("".join(chunks)),
                            "usage": _compact(event.usage),
                        })
                    event_file.write(json.dumps(_compact(record), ensure_ascii=False, default=str) + "\n")
                    event_file.flush()
                    if isinstance(event, Done):
                        save()
        text_segments.append("".join(chunks))
        final_text = latest_assistant_text(text_segments)
        (run_dir / "final.md").write_text(final_text, encoding="utf-8")
        all_agents = _known_agents()
        own_agents = {Path(a).stem for a in read_json(EXPERTS / current_pkg / ".plugin/plugin.json").get("agents", [])}
        targets: list[str] = []
        skills: list[str] = []
        foreign_assets: set[str] = set()
        successful_dispatch: list[str] = []
        retrieval_calls: list[dict[str, Any]] = []
        artifact_writes: list[str] = []
        for call in summary["tool_calls"]:
            name = call.get("name", "")
            args_safe = call.get("arguments") or {}
            for key in ("agent_name", "subagent_name", "target_agent"):
                if isinstance(args_safe.get(key), str):
                    targets.append(args_safe[key])
            for target in args_safe.get("sub_agent_names", []):
                targets.append(str(target))
            for key in ("skill_id", "skill_name"):
                value = args_safe.get(key)
                if isinstance(value, str):
                    skills.append(value)
                    if ":" in value:
                        owner = value.split(":", 1)[0]
                        if owner != current_pkg:
                            foreign_assets.add(owner)
            for key in ("path", "file_path"):
                value = args_safe.get(key)
                if isinstance(value, str):
                    match = re.search(r"/experts/([^/\s]+)/", value)
                    if match and match.group(1) != current_pkg:
                        foreign_assets.add(match.group(1))
            if name in ("sub_agent", "task", "send_message") and call.get("is_error") is False:
                successful_dispatch.extend(str(x) for x in targets[-4:])
            if "mcp" in name.lower() or "china-law" in name or "web-search" in name:
                retrieval_calls.append({
                    "name": name, "is_error": call.get("is_error"),
                    "query": args_safe.get("query") or args_safe.get("keyword") or args_safe.get("law_name"),
                })
            if name in ("write", "edit", "write_file", "create_file") and call.get("is_error") is False:
                artifact_writes.append(str(args_safe.get("path") or args_safe.get("file_path") or name))
        foreign_agents = []
        unknown_agents = []
        for target in dict.fromkeys(targets):
            bare = target.split(":")[-1]
            explicit_owner = target.split(":", 1)[0] if ":" in target else None
            if explicit_owner and explicit_owner != current_pkg:
                foreign_agents.append(target)
            elif bare in own_agents or target == current_pkg:
                continue
            elif all_agents.get(bare) and all_agents[bare] != current_pkg:
                # A bare duplicate member name is not proof of cross-package routing;
                # current-package membership was checked first above.
                unknown_agents.append(target)
            else:
                unknown_agents.append(target)
        files = []
        outbox = []
        for path in workspace.rglob("*"):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(workspace).as_posix()
                size = path.stat().st_size
            except OSError:
                continue
            if "/.work/" in f"/{rel}" or rel.startswith(".work/"):
                continue
            if "/.cache/" in f"/{rel}" or rel.startswith(".cache/"):
                continue
            files.append({"path": rel, "size": size})
            if "outbox/" in rel:
                outbox.append(rel)
        summary.update({
            "done": done_payload is not None,
            "final_text": final_text,
            "final_text_chars": len(final_text),
            "done_usage": done_payload.get("usage") if done_payload else None,
            "elapsed_s": round(time.monotonic() - started, 3),
            "status": "done" if done_payload is not None and not summary["errors"] else "finished_with_errors",
            "routing": {
                "targets": list(dict.fromkeys(targets)),
                "skills": list(dict.fromkeys(skills)),
                "foreign_agents": foreign_agents,
                "unknown_agents": unknown_agents,
                "foreign_assets": sorted(foreign_assets),
                "successful_dispatch": list(dict.fromkeys(successful_dispatch)),
                "subagent_progress_count": len(summary["subagent_progress"]),
            },
            "retrieval": {"calls": retrieval_calls, "successful": sum(x["is_error"] is False for x in retrieval_calls)},
            "artifacts": {"write_calls": artifact_writes, "outbox_files": outbox, "workspace_files": files[:300]},
        })
        save()
        print(json.dumps({
            "case": case["id"], "status": summary["status"], "elapsed_s": summary["elapsed_s"],
            "chars": len(final_text), "targets": summary["routing"]["targets"],
            "errors": summary["errors"][:2],
        }, ensure_ascii=False), flush=True)
        return 0
    except TimeoutError:
        summary.update({"status": "timeout", "done": False, "elapsed_s": round(time.monotonic() - started, 3)})
        summary["errors"].append({"code": "HARNESS_TIMEOUT", "message": f"{args.timeout_s}s"})
        save()
        return 1
    except Exception as exc:
        import traceback
        summary.update({
            "status": "fatal", "done": False, "elapsed_s": round(time.monotonic() - started, 3),
            "fatal": {"type": type(exc).__name__, "message": str(exc)[:4000], "traceback": traceback.format_exc()[-16000:]},
        })
        save()
        print(f"FATAL {case['id']}: {type(exc).__name__}: {exc}", flush=True)
        return 1
    finally:
        # Timeout cancellation unwinds the runner before normal finalization.
        # The helper shields its read-only projection and records export_error
        # without overwriting the original timeout/fatal status.
        await finalize_delivery_export(
            run_dir=run_dir,
            session_id=session_id,
            request_id=request_id,
            store=store,
            summary=summary,
            save_summary=save,
        )
        if mcp_manager is not None:
            try:
                await mcp_manager.shutdown()
            except Exception:
                pass


async def run_cases(args: argparse.Namespace, out: Path, set_path: Path, _model: str) -> int:
    cases = load_cases(args, set_path)
    current_sha256 = dataset_sha256(set_path)
    run_dir = out / "runs" / args.run_id
    manifest_path = run_dir / "manifest.json"
    run_dir.mkdir(parents=True, exist_ok=True)
    previous_manifest = read_json(manifest_path) if manifest_path.exists() else {}
    if previous_manifest:
        verify_run_dataset(previous_manifest, current_sha256, run_dir=run_dir)
    is_worker = os.environ.get("TASK23_WORKER") == "1"
    if manifest_path.exists() and not args.resume and not is_worker:
        raise SystemExit(f"{manifest_path} exists; use --resume or a new --run-id")
    if is_worker:
        if len(cases) != 1:
            raise SystemExit("worker requires exactly one --case-id")
        if not manifest_path.exists():
            write_json(manifest_path, {
                "run_id": args.run_id,
                "dataset_sha256": current_sha256,
                "total": 1,
                "case_ids": [cases[0]["id"]],
                "status": "running",
                "started_utc": utc_now(),
            })
        return await execute_case(cases[0], args, run_dir / cases[0]["id"])

    jobs = max(1, min(args.jobs, 4))
    semaphore = asyncio.Semaphore(jobs)
    manifest = {
        "run_id": args.run_id,
        "started_utc": previous_manifest.get("started_utc", utc_now()),
        "updated_utc": utc_now(),
        "total": len(cases),
        "model": MODEL, "jobs": jobs,
        "case_ids": [c["id"] for c in cases],
        "selection": {
            "package": args.package,
            "category": args.category,
            "case_id": args.case_id,
        },
        "resume_case_ids": [c["id"] for c in cases] if args.resume else [],
        "dataset_sha256": current_sha256,
        "status": "running",
    }
    write_json(manifest_path, manifest)
    completed = sum(
        read_json(run_dir / c["id"] / "summary.json").get("status") == "done"
        for c in cases
        if (run_dir / c["id"] / "summary.json").exists()
    ) if args.resume else 0

    async def one(case: dict[str, Any]) -> None:
        nonlocal completed
        async with semaphore:
            existing_path = run_dir / case["id"] / "summary.json"
            if args.resume and existing_path.exists():
                try:
                    existing = read_json(existing_path)
                except (OSError, json.JSONDecodeError):
                    existing = {}
                if existing.get("status") == "done":
                    completed += 1
                    return
            env = dict(os.environ, TASK23_WORKER="1", PYTHONUNBUFFERED="1")
            command = [
                sys.executable, str(Path(__file__).resolve()), "run",
                "--run-id", args.run_id, "--case-id", case["id"],
                "--timeout-s", str(args.timeout_s),
            ]
            if getattr(args, "china_law", False):
                command.append("--china-law")
            command.extend(["--data", str(set_path)])
            if args.resume:
                command.append("--resume")
            log_path = run_dir / case["id"] / "worker.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                process = await asyncio.create_subprocess_exec(
                    *command, cwd=str(BACKEND), env=env, stdout=log, stderr=asyncio.subprocess.STDOUT,
                )
                returncode = await process.wait()
            if returncode == 0:
                completed += 1
            results = []
            for item in cases:
                path = run_dir / item["id"] / "summary.json"
                if path.exists():
                    try:
                        results.append(read_json(path).get("status"))
                    except (OSError, json.JSONDecodeError):
                        results.append("unreadable")
            manifest.update({
                "completed": completed, "returncode_last": returncode,
                "status_counts": dict(Counter(results)), "updated_utc": utc_now(),
            })
            write_json(manifest_path, manifest)

    await asyncio.gather(*(one(case) for case in cases))
    manifest.update({"status": "finished", "finished_utc": utc_now()})
    write_json(manifest_path, manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    inv = sub.add_parser("inventory")
    inv.set_defaults(func=command_inventory)
    val = sub.add_parser("validate")
    val.add_argument("--data", help="path to a v2 dataset JSON")
    val.set_defaults(func=command_validate)
    for name in ("run", "score"):
        item = sub.add_parser(name)
        item.add_argument("--data", help="path to a v2 dataset JSON")
        item.add_argument("--package", nargs="*")
        item.add_argument("--category", nargs="*", choices=CATEGORIES)
        item.add_argument("--case-id", nargs="*")
        item.add_argument("--run-id", default=datetime.now().strftime("%Y%m%d-v2"))
        item.add_argument("--resume", action="store_true")
        if name == "score":
            item.add_argument("--recompute", action="store_true", help="reuse saved judgments; only recompute gates/report")
            item.add_argument("--refresh-judgments", action="store_true", help="call judge again even when a saved judgment exists")
        if name == "run":
            item.add_argument("--timeout-s", type=int, default=900)
            item.add_argument("--jobs", type=int, default=2)
            item.add_argument("--china-law", action="store_true")
        item.set_defaults(func=lambda _args: 0)
    return parser


async def async_main(args: argparse.Namespace) -> int:
    set_path = resolve_data_path(args)
    if args.command == "run":
        return await run_cases(args, OUT, set_path, MODEL)
    if args.command == "score":
        from benchmarks.legal.evaluation.score_results import score_cases
        return await score_cases(args, OUT, set_path, AUX_MODEL)
    return args.func(args)


def main() -> int:
    args = build_parser().parse_args()
    if args.command in ("run", "score"):
        return asyncio.run(async_main(args))
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
