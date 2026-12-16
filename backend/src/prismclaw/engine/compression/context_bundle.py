from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from prismclaw.engine.compression.assemble_coordinator import AssembleCoordinator
from prismclaw.engine.compression.bootstrap import BootstrapProvider
from prismclaw.engine.compression.history_compactor import HistoryCompactor
from prismclaw.engine.compression.memory_formatter import MemoryFormatter
from prismclaw.engine.compression.memory_retriever import MemoryRetriever
from prismclaw.engine.compression.state_store import SessionStateStore
from prismclaw.engine.compression.summary_engine import SummarizerCallable, SummaryEngine
from prismclaw.engine.compression.task_profile_inference import TaskProfileInference
from prismclaw.schema.agent.context import (
    ContextIngestor,
    MemoryAftermathBoundary,
)
from prismclaw.schema.audit.audit import RetrievalAuditLogger
from prismclaw.schema.config.config import DEFAULT_COMPACTION_TIMEOUT_SECONDS
from prismclaw.schema.llm.types import LLMClient
from prismclaw.schema.memory.memory_graph import EdgeStoreProtocol
from prismclaw.schema.storage.storage_types import MemoryStore, SessionStore, WorkspaceStore

if TYPE_CHECKING:
    from prismclaw.engine.memory.attribution import AttributionRecorder
    from prismclaw.engine.memory.validation_signals import ValidationSignalLedger
    from prismclaw.infra.settings._memory import MemorySettings


@dataclass(slots=True)
class ContextServiceBundle:
    bootstrap_provider: BootstrapProvider
    memory_retriever: MemoryRetriever
    retrieval_audit_log: RetrievalAuditLogger | None
    state_store: SessionStateStore
    assemble_coordinator: AssembleCoordinator
    summary_engine: SummaryEngine
    history_compactor: HistoryCompactor
    context_ingestor: ContextIngestor
    edge_store: EdgeStoreProtocol | None = None


def build_context_service_bundle(
    *,
    summarize: SummarizerCallable | None = None,
    compaction_timeout_s: float = DEFAULT_COMPACTION_TIMEOUT_SECONDS,
    workspace_store: WorkspaceStore | None = None,
    bootstrap_files: list[str] | None = None,
    memory_store: MemoryStore | None = None,
    memory_settings: MemorySettings | None = None,
    session_store: SessionStore | None = None,
    llm_client: LLMClient | None = None,
    evolution_settings: object | None = None,
    retrieval_audit_log: RetrievalAuditLogger | None = None,
    aftermath_boundary: MemoryAftermathBoundary | None = None,
    attribution_recorder: AttributionRecorder | None = None,
    edge_store: EdgeStoreProtocol | None = None,
    validation_ledger: ValidationSignalLedger | None = None,
) -> ContextServiceBundle:
    if memory_store is not None and memory_settings is None:
        raise ValueError("memory_settings must be provided when memory_store is set")

    bootstrap_provider = BootstrapProvider(
        workspace_store=workspace_store,
        bootstrap_files=bootstrap_files,
    )
    memory_retriever = MemoryRetriever(
        memory_store=memory_store,
        memory_settings=memory_settings,
        session_store=session_store,
        llm_client=llm_client,
        evolution_settings=evolution_settings,
        retrieval_audit_log=retrieval_audit_log,
        aftermath_boundary=aftermath_boundary,
        attribution_recorder=attribution_recorder,
        edge_store=edge_store,
        validation_ledger=validation_ledger,
    )
    state_store = SessionStateStore()
    assemble_coordinator = AssembleCoordinator(
        memory_retriever=memory_retriever,
        state_store=state_store,
        memory_formatter=MemoryFormatter(),
        task_profile_inference=TaskProfileInference(),
        session_store=session_store,
    )
    summary_engine = SummaryEngine(
        summarize=summarize,
        compaction_timeout_s=compaction_timeout_s,
    )
    history_compactor = HistoryCompactor(
        summary_engine=summary_engine,
    )
    context_ingestor = StateContextIngestor(state_store)
    return ContextServiceBundle(
        bootstrap_provider=bootstrap_provider,
        memory_retriever=memory_retriever,
        retrieval_audit_log=retrieval_audit_log,
        state_store=state_store,
        assemble_coordinator=assemble_coordinator,
        summary_engine=summary_engine,
        history_compactor=history_compactor,
        context_ingestor=context_ingestor,
        edge_store=edge_store,
    )


class StateContextIngestor:
    def __init__(self, state_store: SessionStateStore) -> None:
        self._state_store = state_store

    async def ingest(self, session_id: str, message: dict[str, Any]) -> None:
        self._state_store.ingest_message(session_id, message)
