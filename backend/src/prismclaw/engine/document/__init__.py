"""PrismDoc 内核：事件存储、单一提交通道、节点映射、回滚（方案 v2.0）。"""

from .apply import (
    apply,
    content_hash,
    ensure_node_ids,
    find_node,
    replay,
    validate_anchors,
)
from .commit import commit, confirm, create_document, open_batch
from .context import (
    build_document_context,
    build_document_context_unavailable,
    build_quote_context,
    find_quote_snapshot,
)
from .errors import DocumentError
from .markdown import doc_to_markdown, markdown_to_nodes, structure_summary
from .production import (
    EXPORT_REQUEST_SUFFIX,
    materialize_prismdoc,
    read_export_request,
    split_prismdoc_keys,
)
from .revert import inverse_patches, revert
from .store import (
    DocumentStore,
    new_batch_id,
    new_doc_id,
    new_quote_id,
    utc_now,
)
from .export import export_prismdoc

__all__ = [
    "EXPORT_REQUEST_SUFFIX",
    "export_prismdoc",
    "read_export_request",
    "apply",
    "content_hash",
    "ensure_node_ids",
    "find_node",
    "replay",
    "validate_anchors",
    "commit",
    "confirm",
    "create_document",
    "open_batch",
    "build_document_context",
    "build_document_context_unavailable",
    "build_quote_context",
    "find_quote_snapshot",
    "DocumentError",
    "doc_to_markdown",
    "markdown_to_nodes",
    "structure_summary",
    "materialize_prismdoc",
    "split_prismdoc_keys",
    "inverse_patches",
    "revert",
    "DocumentStore",
    "new_batch_id",
    "new_doc_id",
    "new_quote_id",
    "utc_now",
]
