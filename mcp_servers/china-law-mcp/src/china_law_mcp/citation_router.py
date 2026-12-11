"""Runtime adapter between Chinese semantic citations and vendor tool handlers.

The adapter is installed once after ``mcp_server`` is imported.  It does not
modify vendor sources.  A request-scoped resolver is shared by vendor's early
``path_arg`` validation and the actual handler, so every path entry receives the
same canonical path and one request never rebuilds the same act/article lookup.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import subprocess
import threading
from contextlib import contextmanager
from typing import Any

from .citations import (
    CitationConfig,
    CitationResolution,
    CitationResolver,
    CitationTimeout,
    article_heading,
    chinese_number_text,
)

logger = logging.getLogger("china_law_mcp.citation_router")

# Directory inspection is not single-provision access: resolving its ``path``
# to one article file would change the tool's meaning.
_EXCLUDED_PATH_TOOLS = frozenset({"list_provisions"})
_INSTALLED: Any = None
_ORIGINALS: dict[str, Any] = {}
_STATE = threading.local()


class CitationToolError(Exception):
    """A correctable citation failure with a stable machine-readable status."""

    def __init__(self, message: str, resolution: CitationResolution) -> None:
        super().__init__(message)
        self.resolution = resolution


class VendorBackend:
    def __init__(self, vendor: Any, config: CitationConfig) -> None:
        self.vendor = vendor
        self.corpus = config.corpus
        self.cancelled_type = getattr(vendor, "Cancelled", ())
        self._names: dict[tuple[str, str], tuple[str, ...]] = {}
        self._standard_articles: dict[tuple[str, str], dict[tuple[int, str], tuple[str, ...]]] = {}
        self._headings: dict[tuple[str, str], dict[str, str]] = {}

    def _call(self, fn: Any, *args: Any) -> Any:
        cancelled = getattr(self.vendor, "Cancelled", ())
        try:
            return fn(*args)
        except cancelled:
            raise
        except subprocess.TimeoutExpired as exc:
            raise CitationTimeout("上游语料查询达到引用解析 deadline") from exc

    def checkpoint(self) -> None:
        self._call(self.vendor.checkpoint)

    def corpus_head(self) -> str:
        return self._call(self.vendor.corpus_head, self.corpus)

    def resolve_act(self, act: str, pin: str) -> tuple[str, ...]:
        return self._call(self._resolve_act, act, pin)

    def _resolve_act(self, act: str, sha: str) -> tuple[str, ...]:
        rows = self.vendor.acts_by_name([act], self.corpus, sha)
        exact = [row for row in rows if row[0] >= 0.999 and row[1]]
        folders = tuple(dict.fromkeys(row[1] for row in exact))
        if folders:
            return folders
        # Folder basenames are a deterministic alias fallback in every top-level
        # legal category, not only 法律/.  Multiple matches stay ambiguous.
        suffix = f"/{act}"
        return tuple(
            folder
            for folder in self.vendor.act_dirs(self.corpus, sha)
            if folder == act or folder.endswith(suffix)
        )

    def resolve_article(
        self, act_folder: str, article: int, branch: str, pin: str
    ) -> tuple[str, ...]:
        return self._call(self._resolve_article, act_folder, article, branch, pin)

    def _resolve_article(
        self, act_folder: str, article: int, branch: str, sha: str
    ) -> tuple[str, ...]:
        if act_folder.endswith(".md"):
            return ()
        names_key = (sha, act_folder)
        if names_key not in self._names:
            self._names[names_key] = tuple(self.vendor.names_under(self.corpus, sha, act_folder))
        names = self._names[names_key]
        prefix = f"{act_folder}/"
        wanted = (article, branch)
        if names_key not in self._standard_articles:
            index: dict[tuple[int, str], list[str]] = {}
            for name in names:
                rel = name[len(prefix) :] if name.startswith(prefix) else name
                stem = rel.rsplit("/", 1)[-1][:-3] if rel.endswith(".md") else rel
                heading = article_heading(stem)
                if heading is not None:
                    index.setdefault(heading, []).append(f"{self.corpus}/{name}")
            self._standard_articles[names_key] = {
                key: tuple(dict.fromkeys(paths)) for key, paths in index.items()
            }
        standard = self._standard_articles[names_key].get(wanted, ())
        if standard:
            return standard

        # Non-standard filenames: read the act's headings at most once per request.
        if names_key not in self._headings:
            self._headings[names_key] = self.vendor.read_headings(self.corpus, sha, names)
        wanted_text = f"第{chinese_number_text(article)}条"
        heads = self._headings[names_key]
        candidates: list[str] = []
        for name in names:
            heading = heads.get(name, "")
            first = heading.splitlines()[0] if heading else ""
            parsed = article_heading(first)
            if parsed == wanted or (
                parsed is None and wanted_text in first and (not branch or branch in first)
            ):
                candidates.append(f"{self.corpus}/{name}")
        return tuple(dict.fromkeys(candidates))


def _resolver(config: CitationConfig | None = None) -> CitationResolver:
    resolved_config = config or _ORIGINALS["__config__"]
    backend = VendorBackend(_ORIGINALS["__vendor__"], resolved_config)
    return CitationResolver(backend, resolved_config)


@contextmanager
def _request_scope(tool: str, resolver: CitationResolver | None = None):
    previous_resolver = getattr(_STATE, "resolver", None)
    previous_tool = getattr(_STATE, "tool", "")
    previous_deadline = None
    vendor_call = getattr(_ORIGINALS["__vendor__"], "_call", None)
    if previous_resolver is None:
        _STATE.resolver = resolver or _resolver()
        if vendor_call is not None and hasattr(vendor_call, "deadline"):
            previous_deadline = vendor_call.deadline
            own_deadline = previous_deadline or float("inf")
            vendor_call.deadline = min(own_deadline, _STATE.resolver.deadline)
    _STATE.tool = tool
    try:
        yield _STATE.resolver
    finally:
        if previous_deadline is not None:
            vendor_call.deadline = previous_deadline
        _STATE.resolver = previous_resolver
        _STATE.tool = previous_tool


def _sync_vendor_deadline(resolver: CitationResolver) -> None:
    """Reapply our nearer deadline after vendor resets it for its own call."""
    vendor_call = getattr(_ORIGINALS["__vendor__"], "_call", None)
    if vendor_call is not None and hasattr(vendor_call, "deadline"):
        current = vendor_call.deadline or float("inf")
        vendor_call.deadline = min(current, resolver.deadline)


def _canonical(value: str, resolver: CitationResolver) -> bool:
    return value == resolver.config.corpus or value.startswith(resolver.config.corpus + "/")


def _resolution_message(resolution: CitationResolution) -> str:
    candidates = "\n".join(f"- {path}" for path in resolution.candidates)
    message = (
        f"{resolution.reason}\n"
        "请改用 find_provision 获取真实 path，或用 list_provisions 浏览该法律目录；"
        "不要手工拼接 china/民法典/第五百八十五条 这类路径。"
    )
    if candidates:
        message += "\n候选：\n" + candidates
    return message


def _user_error(
    vendor: Any, message: str, resolution: CitationResolution | None = None
) -> Exception:
    error_type = getattr(vendor, "UserError", ValueError)
    if resolution is None:
        return error_type(message)
    citation_error = type(
        "VendorCitationToolError",
        (CitationToolError, error_type),
        {},
    )(message, resolution)
    _STATE.error = citation_error
    return citation_error


def _resolve_path_value(value: Any, resolver: CitationResolver) -> Any:
    if not isinstance(value, str) or not value.strip() or _canonical(value.strip(), resolver):
        return value
    _sync_vendor_deadline(resolver)
    resolution = resolver.resolve(value)
    if resolution.status == "resolved" and resolution.path:
        return resolution.path
    if resolution.status == "not_a_citation":
        # Let the vendor's own path validator produce its normal correction.
        return value
    raise _user_error(_ORIGINALS["__vendor__"], _resolution_message(resolution), resolution)


_FIND_ARTICLE_RE = re.compile(
    r"第[0-9〇零一二两三四五六七八九十百千万]+条(?:之[一二三四五六七八九十]+)?"
)


def _find_article_queries(query: str) -> list[tuple[str, str]]:
    """Extract ``(citation, remainder)`` for a Chinese act + article query.

    ``parse_citation`` intentionally rejects multiple article numbers for the
    single-citation API.  ``find_provision`` commonly receives a research
    request such as "劳动合同法 第四十条 第四十一条 裁员"; splitting the article
    clauses here lets each one use the deterministic resolver, while the
    non-article words remain a fallback search.
    """
    text = str(query or "").strip()
    matches = list(_FIND_ARTICLE_RE.finditer(text))
    if not matches:
        return []
    first = matches[0]
    act_text = text[: first.start()].strip(" 《》，,：:；;")
    if not act_text:
        return []
    out: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        tail_start = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        tail = text[match.end() : tail_start].strip(" ，,、和及与")
        # Between two article clauses only connectors are allowed; words there
        # mean this is not a clean "act + article list" query.  Words after the
        # last clause are kept as unresolved search terms.
        if index + 1 < len(matches) and tail:
            continue
        citation = f"{act_text} {match.group(0)}"
        remainder = text[match.end() :] if index + 1 == len(matches) else ""
        out.append((citation, remainder))
    return out


def _resolved_find_rows(
    resolutions: list[CitationResolution],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for resolution in resolutions:
        if resolution.status != "resolved" or not resolution.path or resolution.path in seen:
            continue
        seen.add(resolution.path)
        article = f"第{resolution.article}条" if resolution.article else ""
        rows.append(
            {
                "path": resolution.path,
                "heading": article,
                "score": 100,
                "read_as": "citation",
                "act": resolution.act,
                "article": resolution.article,
                "branch": resolution.branch,
                "pin": resolution.pin,
            }
        )
    return rows


def _try_citation_find(
    query: str, resolver: CitationResolver
) -> tuple[list[dict], list[str]] | None:
    queries = _find_article_queries(query)
    if not queries:
        return None
    resolutions = [resolver.resolve(citation) for citation, _ in queries]
    rows = _resolved_find_rows(resolutions)
    if not rows:
        return None
    last_remainder = queries[-1][1]
    unresolved = [w for w in re.split(r"[\s,，、;；]+", last_remainder) if w]
    return rows, unresolved


def _wrap_find_provision(original: Any) -> Any:
    @functools.wraps(original)
    def run(args: dict) -> tuple[str, dict]:
        query = args.get("query")
        if not isinstance(query, str) or args.get("offset"):
            return original(args)
        with _request_scope("find_provision") as resolver:
            try:
                hit = _try_citation_find(query, resolver)
            except Exception:  # noqa: BLE001 - routing is an optimization, never a new failure
                logger.warning("find_provision citation fast path failed", exc_info=True)
                hit = None
            if hit is None:
                return original(args)
            rows, unresolved = hit
            try:
                limit = max(1, min(int(args.get("max_results") or 15), 100))
            except (TypeError, ValueError):
                return original(args)
            shown = rows[:limit]
            lines = "\n".join(f"{row['path']}  {row['heading']}" for row in shown)
            summary = (
                f"{len(rows)} provision(s) resolved from the Chinese citation in {query!r}; "
                "read_law each path for its text."
            )
            data = {
                "summary": summary,
                "results": shown,
                "page": {
                    "total": len(rows),
                    "shown": len(shown),
                    "offset": 0,
                    "next_offset": None,
                },
                "read_as": "citation",
                "citation_unresolved": unresolved,
            }
            if unresolved:
                data["citation_note"] = (
                    "These words were not used to choose the provision: "
                    + " ".join(unresolved)
                    + ". Use search_law or a keyword-only find_provision for text hits."
                )
                data["summary"] += " " + data["citation_note"]
            return lines, data

    run.__wrapped__ = original
    run.__name__ = getattr(original, "__name__", "find_provision")
    return run


def _wrap_path_tool(name: str, original: Any) -> Any:
    @functools.wraps(original)
    def run(args: dict) -> tuple[str, dict]:
        with _request_scope(name) as resolver:
            next_args = dict(args)
            if "path" in next_args:
                next_args["path"] = _resolve_path_value(next_args["path"], resolver)
            paths = next_args.get("paths")
            if isinstance(paths, list):
                next_args["paths"] = [_resolve_path_value(value, resolver) for value in paths]
            return original(next_args)

    run.__wrapped__ = original
    run.__name__ = name
    return run


def _wrap_path_arg(original: Any) -> Any:
    @functools.wraps(original)
    def run(value: Any) -> str:
        resolver = getattr(_STATE, "resolver", None)
        tool = getattr(_STATE, "tool", "")
        if resolver is not None and tool in _ORIGINALS["__path_tools__"]:
            value = _resolve_path_value(value, resolver)
        return original(value)

    return run


def _with_citation_error(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    payload = result.get("result")
    if not isinstance(payload, dict) or not payload.get("isError"):
        return result
    error = getattr(_STATE, "error", None)
    if not isinstance(error, CitationToolError):
        return result
    payload["structuredContent"] = {
        "error": {
            "type": "citation_resolution",
            "status": error.resolution.status,
            "message": str(error),
            "resolution": error.resolution.to_dict(),
        }
    }
    return result


def _wrap_handle(original: Any) -> Any:
    @functools.wraps(original)
    def run(method: str, mid: Any, params: dict) -> dict | None:
        if method == "tools/call":
            tool = str((params or {}).get("name") or "")
        elif method == "resources/read":
            tool = "read_law"
        else:
            return original(method, mid, params)
        previous_error = getattr(_STATE, "error", None)
        _STATE.error = None
        try:
            with _request_scope(tool):
                return _with_citation_error(original(method, mid, params))
        finally:
            _STATE.error = previous_error

    return run


def _wrap_tool_list(original: Any) -> Any:
    @functools.wraps(original)
    def run() -> list[dict]:
        tools = original()
        for tool in tools:
            if tool.get("name") != "resolve_citation":
                continue
            schema = tool["inputSchema"]
            schema["oneOf"] = [
                {"required": ["citation"], "not": {"required": ["citations"]}},
                {"required": ["citations"], "not": {"required": ["citation"]}},
            ]
            schema["properties"]["citation"].update({"minLength": 1, "pattern": r"\S"})
            schema["properties"]["citations"].pop("maxItems", None)
            schema["properties"]["citations"]["minItems"] = 1
        return tools

    return run


def _resolve_citation_tool(args: dict) -> tuple[str, dict]:
    config = _ORIGINALS["__config__"]
    has_single = "citation" in args
    has_batch = "citations" in args
    if has_single == has_batch:
        raise _user_error(
            _ORIGINALS["__vendor__"],
            "citation 与 citations 必须二选一，不能同时提供或同时省略。",
        )
    raw_batch = args["citations"] if has_batch else [args["citation"]]
    if not isinstance(raw_batch, list) or not raw_batch:
        raise _user_error(
            _ORIGINALS["__vendor__"],
            "citations 必须是非空数组。",
        )
    if has_single and (not isinstance(raw_batch[0], str) or not raw_batch[0].strip()):
        raise _user_error(_ORIGINALS["__vendor__"], "citation 必须是非空字符串。")

    received = len(raw_batch)
    selected = raw_batch[: config.batch_limit]
    truncated = received > len(selected)
    with _request_scope("resolve_citation") as resolver:
        results: list[dict] = []
        _sync_vendor_deadline(resolver)
        for value in selected:
            if not isinstance(value, str):
                results.append(
                    CitationResolution(
                        status="invalid_argument",
                        query=str(value),
                        corpus=config.corpus,
                        jurisdiction=config.jurisdiction,
                        reason="每条引用必须是字符串。",
                    ).to_dict()
                )
            else:
                results.append(resolver.resolve(value).to_dict())

    text = json.dumps(results, ensure_ascii=False, indent=2)
    return text, {
        "results": results,
        "truncated": truncated,
        "received": received,
        "limit": config.batch_limit,
        "partial": truncated or any(row["status"] == "timeout" for row in results),
    }


def _path_tool_names(vendor: Any) -> set[str]:
    properties = getattr(vendor, "PROPERTIES", {})
    if not properties:
        properties = {
            row[0]: list(row[2])
            for row in getattr(vendor, "TOOLS", [])
            if isinstance(row, tuple) and len(row) >= 3
        }
    return {
        name
        for name, keys in properties.items()
        if "path" in keys and name not in _EXCLUDED_PATH_TOOLS
    }


def install(vendor: Any, config: CitationConfig | None = None) -> None:
    """Install idempotently and retain originals for tests/inspection."""
    global _INSTALLED
    if _INSTALLED is vendor:
        return
    if _INSTALLED is not None:
        raise RuntimeError("citation router already installed on a different vendor module")
    config = config or CitationConfig()
    if not config.corpus.startswith(config.jurisdiction.rstrip("/") + "/"):
        raise ValueError("citation corpus must belong to the configured jurisdiction")

    _ORIGINALS["__vendor__"] = vendor
    _ORIGINALS["__config__"] = config
    path_tools = _path_tool_names(vendor)
    _ORIGINALS["__path_tools__"] = path_tools
    for name in path_tools:
        if name in vendor.HANDLERS:
            original = vendor.HANDLERS[name]
            _ORIGINALS[name] = original
            vendor.HANDLERS[name] = _wrap_path_tool(name, original)
    if "find_provision" in vendor.HANDLERS:
        original = vendor.HANDLERS["find_provision"]
        _ORIGINALS["find_provision_citation"] = original
        vendor.HANDLERS["find_provision"] = _wrap_find_provision(original)
    if hasattr(vendor, "path_arg"):
        _ORIGINALS["path_arg"] = vendor.path_arg
        vendor.path_arg = _wrap_path_arg(vendor.path_arg)
    if hasattr(vendor, "_handle"):
        _ORIGINALS["_handle"] = vendor._handle
        vendor._handle = _wrap_handle(vendor._handle)
    if hasattr(vendor, "tool_list"):
        _ORIGINALS["tool_list"] = vendor.tool_list
        vendor.tool_list = _wrap_tool_list(vendor.tool_list)

    vendor.HANDLERS["resolve_citation"] = _resolve_citation_tool
    if not any(row[0] == "resolve_citation" for row in vendor.TOOLS):
        vendor.TOOLS.append(
            (
                "resolve_citation",
                "Deterministically resolve a Chinese law name and article number "
                "to real provision paths. Accepts 根据《民法典》第五百八十五条 or a "
                "pseudo path; never guesses when ambiguous. Batch failures are per item.",
                {
                    "citation": {"type": "string", "description": "One law citation"},
                    "citations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": config.batch_limit,
                        "description": f"Up to {config.batch_limit} law citations",
                    },
                },
                [],
                _resolve_citation_tool,
            )
        )
        vendor.PROPERTIES["resolve_citation"] = ["citation", "citations"]
    _INSTALLED = vendor
    logger.info("Chinese citation resolver installed: corpus=%s", config.corpus)
