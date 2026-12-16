"""Bounded receipts and attempts for recognised external source tools.

The extractor reads only real tool arguments/results.  It never promotes a
model citation into evidence and never copies source text into the ledger.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import Any, Literal

from prismclaw.schema.agent.task_runtime import SourceAttempt, SourceEvidence

_MAX_LOCATORS = 20
_MAX_CAVEATS = 5
_MAX_TEXT = 500
_CHINA_LAW_TOOLS = frozenset(
    {
        "read_law",
        "find_provision",
        "search_law",
        "resolve_citation",
        "list_provisions",
        "provision_history",
    }
)
_ROW_KEYS = ("results", "references", "provisions", "folders", "changes")
_LOCATOR_KEYS = (
    "path",
    "url",
    "uri",
    "citation",
    "record_id",
    "docket_number",
    "file_path",
    "doc_id",
)
_WEB_SERVERS = frozenset(
    {
        "web-search-mcp",
        "web-search",
        "tavily",
        "brave-search",
        "brave_search",
        "fetch",
        "mcp-server-fetch",
    }
)
_TIMEOUT_RE = re.compile(r"timed?\s*out|timeout|deadline\s+exceeded|超时", re.I)
_DENIED_RE = re.compile(
    r"\b(?:401|403)\b|permission\s+denied|access\s+denied|forbidden|unauthori[sz]ed|"
    r"policy\s+denied|denied|not\s+allowed|权限拒绝|访问被拒|拒绝访问|权限不足|"
    r"无权|未授权|禁止访问|策略拒绝|不在当前轮可执行工具集",
    re.I,
)
_NO_HIT_RE = re.compile(
    r"no\s+(?:(?:usable|matching|relevant)\s+)?(?:results?|sources?|provisions?|matches|hits|documents?)\b|"
    r"0\s+(?:results?|sources?|provisions?|matches|hits)\b|nothing\s+found|"
    r"未找到|没有找到|无搜索结果|暂无结果|零结果|没有(?:找到|检索到)|"
    r"0\s*(?:条|个).*(?:结果|来源|条文)",
    re.I,
)
_EMPTY_OK = frozenset({"", "[]", "{}", "null", "none", "ok", "done", "success"})
Scope = Literal[
    "metadata_only",
    "search_result_rows",
    "citation_location_only",
    "provision_excerpt",
    "content_excerpt",
    "full_text",
    "unknown",
]
AttemptStatus = Literal["success", "denied", "error", "timeout", "no_hit"]


def digest_json(value: object) -> str:
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    except (TypeError, ValueError):
        encoded = str(value).encode(errors="replace")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _text(result: object) -> str:
    return "\n".join(
        text
        for block in (getattr(result, "content", ()) or ())
        if isinstance((text := getattr(block, "text", None)), str) and text
    )


def _structured(result: object) -> dict[str, Any]:
    value = getattr(result, "source_response", None)
    return value if isinstance(value, dict) else {}


def _bounded(value: object, limit: int = _MAX_TEXT) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _strings(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return list(
        dict.fromkeys(
            bounded
            for item in value
            if isinstance(item, (str, int)) and (bounded := _bounded(item)).strip()
        )
    )[:_MAX_CAVEATS]


def _rows(structured: dict[str, Any]) -> list[Any]:
    for key in _ROW_KEYS:
        value = structured.get(key)
        if isinstance(value, list) and value:
            return value
    return []


def _locators(arguments: dict[str, Any], data: dict[str, Any]) -> list[str]:
    candidates: list[Any] = []
    for key in ("path", "url", "uri"):
        if data.get(key):
            candidates.append(data[key])
    if not candidates:
        for key in ("path", "url", "uri"):
            if arguments.get(key):
                candidates.append(arguments[key])
        for key in ("paths", "urls"):
            if isinstance(arguments.get(key), list):
                candidates.extend(arguments[key])
    # 原始引用是独立定位信息，即使响应已给出 canonical path 也保留。
    if arguments.get("citation"):
        candidates.append(arguments["citation"])
    if isinstance(arguments.get("citations"), list):
        candidates.extend(arguments["citations"])
    for rows in [data[key] for key in _ROW_KEYS if isinstance(data.get(key), list)]:
        for row in rows[:_MAX_LOCATORS]:
            if isinstance(row, dict):
                candidates.extend(row[key] for key in _LOCATOR_KEYS if row.get(key))
    resolution = data.get("resolution")
    if isinstance(resolution, dict):
        candidates.extend(resolution.get("candidates") or [])
        if resolution.get("path"):
            candidates.append(resolution["path"])
    output: list[str] = []
    for candidate in candidates:
        if isinstance(candidate, dict):
            candidate = candidate.get("path") or candidate.get("url") or candidate.get("citation")
        if isinstance(candidate, (str, int)) and str(candidate).strip():
            output.append(str(candidate).strip()[:1000])
    return list(dict.fromkeys(output))[:_MAX_LOCATORS]


def _truncated(data: dict[str, Any]) -> bool:
    if data.get("truncated") is True or data.get("text_cut") or data.get("cut"):
        return True
    return any(
        isinstance(data.get(key), dict)
        and (data[key].get("next_offset") is not None or data[key].get("truncated") is True)
        for key in ("page", "text_part")
    )


def _canonical_name(tool_name: str) -> tuple[str | None, str]:
    separator = ":" if ":" in tool_name else "__" if "__" in tool_name else None
    if separator:
        server, remote = tool_name.split(separator, 1)
        return server or None, remote
    return None, tool_name


def _external_http(data: dict[str, Any]) -> bool:
    return any(
        isinstance(row, dict)
        and any(
            isinstance(row.get(key), str) and row[key].startswith(("http://", "https://"))
            for key in ("url", "uri", "link")
        )
        for key in ("results", "references")
        if isinstance(data.get(key), list)
        for row in data[key]
    )


def _family(tool_name: str, data: dict[str, Any]) -> Literal["china", "web", "internal"] | None:
    server, remote = _canonical_name(tool_name)
    if not server:
        return None
    if remote in _CHINA_LAW_TOOLS and server in {"china-law-mcp", "china_law_mcp"}:
        return "china"
    if server in _WEB_SERVERS and any(t in remote for t in ("search", "fetch", "browser")):
        return "web"
    if any(token in server for token in ("lightrag", "rag", "knowledge")):
        return "internal"
    # 未知 server 只有真实响应给出外部 HTTP 定位时才按 web；mode 等自报
    # 字段和本地 read/bash 不会把调用提升为外部来源。
    return "web" if _external_http(data) else None


def _error_code(result: object, data: dict[str, Any]) -> str | None:
    metadata = getattr(result, "metadata", None)
    values = [getattr(result, "error_code", None), data.get("error_code")]
    if isinstance(metadata, dict):
        values.extend((metadata.get("error_code"), metadata.get("error_kind")))
        if isinstance(metadata.get("error"), dict):
            error = metadata["error"]
            values.extend((error.get("code"), error.get("kind")))
    if isinstance(data.get("error"), dict):
        error = data["error"]
        values.extend((error.get("code"), error.get("kind"), error.get("type")))
    return next(
        (
            _bounded(value, 80).lower()
            for value in values
            if isinstance(value, str) and value.strip()
        ),
        None,
    )


def _failure(result: object, data: dict[str, Any], text: str) -> tuple[AttemptStatus, str] | None:
    error = data.get("error")
    explicit_error = (
        data.get("success") is False
        or data.get("status") == "error"
        or (
            (
                isinstance(error, str)
                and bool(error.strip())
                or isinstance(error, dict)
                and bool(error)
            )
            and not data.get("text")
        )
    )
    is_error = bool(getattr(result, "is_error", False)) or explicit_error
    external = getattr(result, "error_origin", None) == "external"
    if not (is_error or external):
        return None
    code = _error_code(result, data)
    if code:
        if "timeout" in code or "timed_out" in code:
            return "timeout", "timeout"
        if any(
            t in code for t in ("denied", "forbidden", "permission", "unauthorized", "401", "403")
        ):
            return "denied", "denied"
        # 只持久化固定类别，避免把远端 message/token 放进 error_kind。
        for token, kind in (
            ("rate_limit", "rate_limit"),
            ("not_found", "not_found"),
            ("unavailable", "unavailable"),
            ("network", "network_error"),
            ("server", "server_error"),
        ):
            if token in code:
                return "error", kind
        return "error", "external_error" if external else "tool_error"
    if _TIMEOUT_RE.search(text):
        return "timeout", "timeout"
    if _DENIED_RE.search(text):
        return "denied", "http_403" if "403" in text else "denied"
    return "error", "external_error" if external else "tool_error"


def _is_no_hit(
    data: dict[str, Any],
    text: str,
    *,
    family: str,
    remote: str,
    arguments: dict[str, Any],
) -> bool:
    """Distinguish explicit zero rows from metadata or substantive content."""
    if _rows(data):
        return False
    has_body = any(
        isinstance(data.get(key), str) and data[key].strip() for key in ("text", "content")
    )
    if not has_body and _NO_HIT_RE.search(text):
        return True
    resolution = data.get("resolution")
    if family == "china" and remote == "resolve_citation" and isinstance(resolution, dict):
        return not resolution.get("path") and not resolution.get("candidates")
    if family == "china" and remote == "read_law" and arguments.get("include_text") is not False:
        # text=null/缺失且没有 text_chars 是未取到正文，不把 why/summary
        # 等错误说明伪装成 metadata 成功收据。
        if not isinstance(data.get("text"), str) and data.get("text_chars") is None:
            return True
    if any(
        data.get(key) not in (None, "", [], {}, 0)
        for key in (
            "path",
            "resolution",
            "cite",
            "sources",
            "last_change",
            "text_chars",
            "provisions",
            "history",
            "folder",
            "text",
            "content",
            "count",
        )
    ):
        return False
    empty_rows = any(
        isinstance(data.get(key), list) and not data[key] for key in ("results", "references")
    )
    if empty_rows:
        return not text.strip() or text.strip().lower() in _EMPTY_OK
    if data:
        # 未识别的非空结构化响应不能被断言为 zero-hit；保留 unknown 收据。
        return False
    return text.strip().lower() in _EMPTY_OK


def _read_law_scope(arguments: dict[str, Any], data: dict[str, Any], truncated: bool) -> Scope:
    if arguments.get("include_text") is False:
        return "metadata_only"
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return "metadata_only"
    path = arguments.get("path")
    response_path = data.get("path")
    # citation router 可能把伪目录改写成单个 .md；以真实响应 path 为准。
    effective_path = response_path if isinstance(response_path, str) and response_path else path
    folder_requested = isinstance(effective_path, str) and not effective_path.endswith(".md")
    multiple = bool(arguments.get("paths")) or folder_requested or bool(data.get("folder"))
    if not multiple:
        # 单个 .md 也只是单条款/单文件，不代表整部法律已核验。
        return "provision_excerpt"
    if (
        folder_requested
        and not truncated
        and data.get("folder")
        and data.get("folder_files") == data.get("count")
    ):
        return "full_text"
    return "content_excerpt"


def _scope(
    family: Literal["china", "web", "internal"],
    remote: str,
    arguments: dict[str, Any],
    data: dict[str, Any],
    text: str,
    truncated: bool,
) -> Scope:
    if family == "china":
        if remote == "read_law":
            return _read_law_scope(arguments, data, truncated)
        if remote == "resolve_citation":
            return "citation_location_only"
        if remote in {"find_provision", "search_law", "list_provisions"}:
            return "search_result_rows"
        if _rows(data) and remote != "provision_history":
            return "search_result_rows"
        if isinstance(data.get("text"), str) and data["text"].strip():
            return "content_excerpt"
        return "metadata_only"
    if family == "web":
        if "search" in remote or ("fetch" not in remote and _rows(data)):
            return "search_result_rows"
        if (data.get("content") or data.get("text") or text).strip():
            return "content_excerpt"
        return "metadata_only"
    return "search_result_rows" if _rows(data) else "unknown"


def _caveats(data: dict[str, Any]) -> list[str]:
    output = _strings(data.get("caveats"))
    for key in ("freshness", "not_searched_note"):
        if isinstance(data.get(key), str):
            output.extend(_strings([data[key]]))
    for key, note in (
        ("not_searched_corpora", "个语料库未搜索；不得宣称已全面检索。"),
        ("case_law_not_read_count", "个案例语料库未读取。"),
    ):
        count = data.get(key)
        if isinstance(count, int) and count > 0:
            output.append(f"另有 {count} {note}")
    return list(dict.fromkeys(output))[:_MAX_CAVEATS]


def _extract(
    *,
    tool_name: str,
    arguments: dict[str, Any] | None,
    result: object,
    tool_call_id: str | None,
    child_run_id: str | None,
    child_session_id: str | None,
    retrieved_at: str | None,
) -> tuple[list[SourceEvidence], SourceAttempt | None]:
    args = arguments if isinstance(arguments, dict) else {}
    data, text = _structured(result), _text(result)
    family = _family(tool_name, data)
    if family is None:
        return [], None
    _, remote = _canonical_name(tool_name)
    call_id = tool_call_id or getattr(result, "tool_call_id", None)
    call_id = call_id if isinstance(call_id, str) and call_id else None
    timestamp = retrieved_at or datetime.now(UTC).isoformat()
    request_hash = digest_json(args)
    common = {
        "tool_name": tool_name,
        "tool_call_id": call_id,
        "child_run_id": child_run_id,
        "child_session_id": child_session_id,
        "attempted_at": timestamp,
        "request_sha256": request_hash,
    }
    failure = _failure(result, data, text)
    if failure:
        status, kind = failure
        return [], SourceAttempt(**common, status=status, error_kind=kind)
    if _is_no_hit(data, text, family=family, remote=remote, arguments=args):
        return [], SourceAttempt(**common, status="no_hit", error_kind="empty_source_response")

    truncated = _truncated(data)
    evidence = SourceEvidence(
        tool_name=tool_name,
        tool_call_id=call_id,
        child_run_id=child_run_id,
        child_session_id=child_session_id,
        request_sha256=request_hash,
        response_sha256=digest_json(data if data else text),
        retrieved_at=timestamp,
        access_scope=_scope(family, remote, args, data, text, truncated),
        locators=_locators(args, data),
        truncated=truncated,
        coverage_incomplete=any(
            isinstance(data.get(key), int) and data[key] > 0
            for key in ("not_searched_corpora", "case_law_not_read_count")
        ),
        caveats=_caveats(data),
    )
    return [evidence], SourceAttempt(**common, status="success")


def extract_source_items(
    *,
    tool_name: str,
    arguments: dict[str, Any] | None,
    result: object,
    tool_call_id: str | None = None,
    child_run_id: str | None = None,
    child_session_id: str | None = None,
    retrieved_at: str | None = None,
) -> list[SourceEvidence | SourceAttempt]:
    """Extract receipt then attempt for the unchanged dispatch/child pipeline.

    Both models carry explicit ``record_type`` so existing envelope lists can
    be transported without guessing their kind from optional fields.
    """
    evidence, attempt = _extract(
        tool_name=tool_name,
        arguments=arguments,
        result=result,
        tool_call_id=tool_call_id,
        child_run_id=child_run_id,
        child_session_id=child_session_id,
        retrieved_at=retrieved_at,
    )
    merged: list[SourceEvidence | SourceAttempt] = [*evidence]
    if attempt is not None:
        merged.append(attempt)
    return merged


def parse_child_source_items(
    items: list[object] | tuple[object, ...],
    *,
    child_run_id: str | None = None,
    child_session_id: str | None = None,
) -> tuple[list[SourceEvidence], list[SourceAttempt]]:
    """Validate explicitly tagged items, attach identity and deduplicate."""
    evidence: list[SourceEvidence] = []
    attempts: list[SourceAttempt] = []
    seen_evidence: set[tuple[object, ...]] = set()
    seen_attempts: set[tuple[object, ...]] = set()
    for raw in items:
        if isinstance(raw, (SourceEvidence, SourceAttempt)):
            payload = raw.model_dump(mode="json")
        elif isinstance(raw, dict) and raw.get("record_type") in {"evidence", "attempt"}:
            payload = dict(raw)
        else:
            continue
        if not payload.get("child_run_id") and child_run_id:
            payload["child_run_id"] = child_run_id
        if not payload.get("child_session_id") and child_session_id:
            payload["child_session_id"] = child_session_id
        try:
            # 两个 identity 维度不同（attempt 7 元、evidence 6 元），不能共用一个
            # 变量名：mypy 会按第一处赋值定死 tuple 形状。
            if payload["record_type"] == "attempt":
                attempt = SourceAttempt.model_validate(payload)
                attempt_identity = (
                    attempt.child_run_id,
                    attempt.child_session_id,
                    attempt.tool_call_id,
                    attempt.tool_name,
                    attempt.status,
                    attempt.request_sha256,
                    attempt.attempted_at if not attempt.tool_call_id else None,
                )
                if attempt_identity not in seen_attempts:
                    seen_attempts.add(attempt_identity)
                    attempts.append(attempt)
            else:
                item = SourceEvidence.model_validate(payload)
                evidence_identity = (
                    item.child_run_id,
                    item.child_session_id,
                    item.tool_call_id,
                    item.request_sha256,
                    item.response_sha256,
                    item.retrieved_at if not item.tool_call_id else None,
                )
                if evidence_identity not in seen_evidence:
                    seen_evidence.add(evidence_identity)
                    evidence.append(item)
        except (TypeError, ValueError):
            continue
    return evidence, attempts


__all__ = [
    "digest_json",
    "extract_source_items",
    "parse_child_source_items",
]
