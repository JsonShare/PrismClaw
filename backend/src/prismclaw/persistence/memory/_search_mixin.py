"""Auto-extracted Mixin from postgres.py — DO NOT edit method signatures."""

from __future__ import annotations

import json
import logging
from typing import Any

from prismclaw.persistence.memory._base_mixin import _PostgresBackendBase
from prismclaw.persistence.memory._helpers import (
    _candidate_limit,
    _clean_query,
    _sql_text,
)
from prismclaw.persistence.memory._row_mapping import (
    _build_search_meta_from_rows,
    _merge_artifact_candidates,
    _merge_memory_candidates,
)
from prismclaw.schema.memory.entry import (
    ArchiveEntry,
    L4ArtifactEntry,
    MemoryEntry,
    archive_entry_from_artifact,
)

logger = logging.getLogger(__name__)


class SearchMixin(_PostgresBackendBase):
    async def search(
        self,
        session_key: str,
        query: str,
        *,
        layers: list[str] | None = None,
        limit: int = 10,
        per_layer_limits: dict[str, int] | None = None,
        domain: str = "general",
    ) -> list[MemoryEntry]:
        await self._init_db()
        _ = domain
        normalized_query = _clean_query(query)
        vector_requested = self._embedding is not None and bool(normalized_query)
        query_vec = await self._embed(normalized_query) if vector_requested else None
        # 没有 embedding 能力与向量化失败都落到 None，两条路都退化为纯文本检索。
        vector_fallback = vector_requested and query_vec is None

        candidate_limit = _candidate_limit(limit, per_layer_limits)
        assert self._async_sessionmaker is not None
        async with self._async_sessionmaker() as session:
            text_rows = await self._search_memory_text_rows(
                session=session,
                session_key=session_key,
                query=normalized_query,
                layers=layers,
                limit=candidate_limit,
            )
            vector_rows: list[Any] = []
            if query_vec is not None:
                try:
                    vector_rows = await self._search_memory_vector_rows(
                        session=session,
                        session_key=session_key,
                        query_vec=query_vec,
                        layers=layers,
                        limit=candidate_limit,
                    )
                except Exception:
                    vector_fallback = True
                    logger.warning(
                        "pgvector similarity search failed; degrading to text-only search",
                        exc_info=True,
                    )
        merged = _merge_memory_candidates(
            text_rows,
            vector_rows,
            limit=limit,
            per_layer_limits=per_layer_limits,
        )
        self._last_memory_search_meta = _build_search_meta_from_rows(
            merged,
            text_rows=text_rows,
            vector_rows=vector_rows,
            vector_requested=vector_requested,
            vector_fallback=vector_fallback,
        )
        # SDD B1: expose the query embedding for attribution recording
        # (reference_log.query_embedding enables offline retrieval replay).
        if query_vec is not None:
            self._last_memory_search_meta["query_embedding"] = query_vec
        return merged

    async def search_archives(
        self, session_key: str, query: str, *, limit: int = 5, min_similarity: float = 0.0
    ) -> list[ArchiveEntry]:
        artifact_results = await self._search_l4_artifacts_core(
            session_key,
            query,
            artifact_kinds=["archive"],
            limit=limit,
            min_similarity=min_similarity,
        )
        archive_entries = [archive_entry_from_artifact(entry) for entry in artifact_results]
        self._last_archive_search_meta = dict(self._last_artifact_search_meta)
        return archive_entries

    async def _search_l4_artifacts_core(
        self,
        session_key: str,
        query: str,
        *,
        artifact_kinds: list[str] | None = None,
        limit: int = 5,
        min_similarity: float = 0.0,
    ) -> list[L4ArtifactEntry]:
        await self._init_db()
        normalized_query = _clean_query(query)
        normalized_kinds = [
            str(kind).strip().lower() for kind in (artifact_kinds or []) if str(kind).strip()
        ]
        vector_requested = self._embedding is not None and bool(normalized_query)
        query_vec = await self._embed(normalized_query) if vector_requested else None
        vector_fallback = vector_requested and query_vec is None

        candidate_limit = _candidate_limit(limit)
        assert self._async_sessionmaker is not None
        async with self._async_sessionmaker() as session:
            text_rows = await self._search_l4_text_rows(
                session=session,
                session_key=session_key,
                query=normalized_query,
                artifact_kinds=normalized_kinds or None,
                limit=candidate_limit,
            )
            vector_rows: list[Any] = []
            if query_vec is not None:
                try:
                    vector_rows = await self._search_l4_vector_rows(
                        session=session,
                        session_key=session_key,
                        query_vec=query_vec,
                        artifact_kinds=normalized_kinds or None,
                        limit=candidate_limit,
                        min_similarity=min_similarity,
                    )
                except Exception:
                    vector_fallback = True
                    logger.warning(
                        "pgvector L4 similarity search failed; degrading to text-only search",
                        exc_info=True,
                    )
        merged = _merge_artifact_candidates(text_rows, vector_rows, limit=limit)
        self._last_artifact_search_meta = _build_search_meta_from_rows(
            merged,
            text_rows=text_rows,
            vector_rows=vector_rows,
            vector_requested=vector_requested,
            vector_fallback=vector_fallback,
        )
        return merged

    async def search_l4_artifacts(
        self,
        session_key: str,
        query: str,
        *,
        artifact_kinds: list[str] | None = None,
        limit: int = 5,
        min_similarity: float = 0.0,
    ) -> list[L4ArtifactEntry]:
        return await self._search_l4_artifacts_core(
            session_key,
            query,
            artifact_kinds=artifact_kinds,
            limit=limit,
            min_similarity=min_similarity,
        )

    # ── 查询向量化（检索用，L1 索引排序则复用检索已算的那一份） ──────────

    async def _embed(self, normalized: str) -> list[float] | None:
        """已归一化的查询 → 向量；失败返回 None，由调用方退化为纯文本路径。"""
        if self._embedding is None or not normalized:
            return None
        try:
            return await self._embedding.embed(normalized)
        except Exception:
            logger.warning(
                "query embedding failed; degrading to text-only search", exc_info=True
            )
            return None

    # ── 按 id 打相关性分（L1 索引排序用） ─────────────────────────────

    async def rank_ids_by_query(
        self,
        session_key: str,
        ids: list[str],
        query_vec: list[float],
    ) -> dict[str, float]:
        """只给指定的 id 打相关性分，返回 {id: 相似度}。

        L1 索引里只有预览，向量挂在 L2/L3 行上且写入时已经算过，所以这里
        不做向量化，只按 id 取回相似度——排序不产生额外的 embedding 调用。
        没有向量的条目不会出现在返回值里，调用方据此把它们退回时间序。
        """
        if not ids or not query_vec:
            return {}
        await self._init_db()
        assert self._async_sessionmaker is not None
        async with self._async_sessionmaker() as session:
            result = await session.execute(
                _sql_text(
                    """
                    SELECT id, 1 - (embedding <=> :query_vec) AS similarity
                    FROM pc_memory_entries
                    WHERE session_key = :session_key
                      AND id = ANY(:ids)
                      AND embedding IS NOT NULL
                    """
                ),
                {
                    "session_key": session_key,
                    "ids": list(ids),
                    "query_vec": json.dumps(query_vec),
                },
            )
            return {
                str(row["id"]): float(row["similarity"] or 0.0) for row in result.mappings()
            }
