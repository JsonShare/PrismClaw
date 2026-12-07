"""Runtime adapter between Chinese semantic citations and vendor tool handlers.

The adapter is installed once after ``mcp_server`` is imported.  It does not
modify vendor sources and leaves ordinary paths/search queries untouched.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from .citations import CitationResolution, resolve_citation

logger = logging.getLogger("china_law_mcp.citation_router")
CORPUS = "china/national/acts"
_PATH_TOOLS = ("read_law", "provision_history", "compare_dates", "who_wrote")
_INSTALLED: Any = None
_ORIGINALS: dict[str, Any] = {}


@dataclass(slots=True)
class VendorBackend:
    vendor: Any

    def _sha(self) -> str:
        return self.vendor.corpus_head(CORPUS)

    def resolve_act(self, act: str) -> tuple[str, ...]:
        rows = self.vendor.acts_by_name([act], CORPUS, self._sha())
        exact = [row for row in rows if row[0] >= 0.999 and row[1]]
        folders = tuple(dict.fromkeys(row[1] for row in exact))
        if folders:
            return folders
        # 文件夹名本身就是高置信别名时，acts_by_name 的精确匹配可能因标题
        # 索引缺失而为空；只接受一个真实目录，不做模糊猜测。
        direct = f"法律/{act}"
        if direct in self.vendor.act_dirs(CORPUS, self._sha()):
            return (direct,)
        return ()

    def resolve_article(self, act_folder: str, article: int, branch: str) -> tuple[str, ...]:
        # act 可能是目录，也可能是单个 .md 全文；后者没有“条文件”可定位。
        if act_folder.endswith(".md"):
            return ()
        names = self.vendor.names_under(CORPUS, self._sha(), act_folder)
        prefix = f"{act_folder}/"
        candidates = []
        for name in names:
            rel = name[len(prefix) :] if name.startswith(prefix) else name
            stem = rel.rsplit("/", 1)[-1][:-3] if rel.endswith(".md") else rel
            match = re.fullmatch(r"第0*(\d+)条(之一|之二|之三)?", stem)
            if match and int(match.group(1)) == article and (match.group(2) or "") == branch:
                candidates.append(f"{CORPUS}/{name}")
        if candidates:
            return tuple(dict.fromkeys(candidates))

        # 非标准文件名：只读该 act 的标题，按“第…条”核验，避免任意 path 猜测。
        wanted = f"第{_cn_number(article)}条"
        heads = self.vendor.read_headings(CORPUS, self._sha(), tuple(names))
        for name in names:
            heading = heads.get(name, "")
            first = heading.splitlines()[0] if heading else ""
            if wanted in first and (not branch or branch in first):
                candidates.append(f"{CORPUS}/{name}")
        return tuple(dict.fromkeys(candidates))


def _cn_number(number: int) -> str:
    digits = "零一二三四五六七八九"
    if number < 10:
        return digits[number]
    if number < 20:
        return "十" + (digits[number % 10] if number % 10 else "")
    if number < 100:
        return digits[number // 10] + "十" + (digits[number % 10] if number % 10 else "")
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        out = digits[hundreds] + "百"
        if rest == 0:
            return out
        if rest < 10:
            return out + "零" + digits[rest]
        return out + _cn_number(rest)
    thousands, rest = divmod(number, 1000)
    out = digits[thousands] + "千"
    if rest == 0:
        return out
    if rest < 100:
        return out + "零" + _cn_number(rest)
    return out + _cn_number(rest)


def _resolve(value: str, vendor: Any) -> CitationResolution:
    return resolve_citation(value, VendorBackend(vendor))


def _text_result(text: str, data: dict | None = None) -> tuple[str, dict]:
    return text, data or {}


def _failure(resolution: CitationResolution) -> tuple[str, dict]:
    payload = resolution.to_dict()
    candidates = "\n".join(f"- {path}" for path in resolution.candidates)
    message = (
        f"{resolution.reason}\n"
        "请改用 find_provision 获取真实 path，或用 list_provisions 浏览该法律目录；"
        "不要手工拼接 china/民法典/第五百八十五条 这类路径。"
    )
    if candidates:
        message += "\n候选：\n" + candidates
    return message, payload


def _is_canonical_path(value: str) -> bool:
    return value.startswith(f"{CORPUS}/")


def _wrap_path_tool(name: str, original: Any, vendor: Any) -> Any:
    def run(args: dict) -> tuple[str, dict]:
        args = dict(args)
        value = args.get("path")
        if isinstance(value, str) and not _is_canonical_path(value):
            resolution = _resolve(value, vendor)
            if resolution.status == "resolved" and resolution.path:
                args["path"] = resolution.path
            elif resolution.status in {
                "act_not_found",
                "ambiguous_act",
                "article_not_found",
                "ambiguous_article",
                "act_required",
            }:
                return _failure(resolution)
        paths = args.get("paths")
        if isinstance(paths, list):
            resolved_paths = []
            for value in paths:
                if not isinstance(value, str) or _is_canonical_path(value):
                    resolved_paths.append(value)
                    continue
                resolution = _resolve(value, vendor)
                if resolution.status == "resolved" and resolution.path:
                    resolved_paths.append(resolution.path)
                elif resolution.status in {
                    "act_not_found",
                    "ambiguous_act",
                    "article_not_found",
                    "ambiguous_article",
                    "act_required",
                }:
                    return _failure(resolution)
                else:
                    resolved_paths.append(value)
            args["paths"] = resolved_paths
        return original(args)

    run.__wrapped__ = original
    run.__name__ = name
    return run


def _wrap_find(original: Any, vendor: Any) -> Any:
    def run(args: dict) -> tuple[str, dict]:
        query = args.get("query")
        if isinstance(query, str):
            resolution = _resolve(query, vendor)
            if resolution.status == "resolved" and resolution.path:
                payload = resolution.to_dict()
                text = (
                    f"{resolution.path}  第{resolution.article}条"
                    f"（{resolution.act}；由中文引用确定性解析，可直接传给 read_law）"
                )
                return text, {
                    "summary": text,
                    "results": [
                        {
                            "path": resolution.path,
                            "heading": f"第{resolution.article}条",
                            "score": 100,
                        }
                    ],
                    "resolved_citation": payload,
                }
            elif resolution.status in {"ambiguous_act", "ambiguous_article"}:
                return _failure(resolution)
        return original(args)

    run.__wrapped__ = original
    run.__name__ = "find_provision"
    return run


def _resolve_citation_tool(args: dict) -> tuple[str, dict]:
    citations = args.get("citations")
    if citations is None:
        citations = [args.get("citation", "")]
    if not isinstance(citations, list) or not citations:
        return _failure(
            CitationResolution(
                status="invalid_arguments", query="", reason="citation 或 citations 必须提供。"
            )
        )
    results = []
    for value in citations[:100]:
        if not isinstance(value, str):
            results.append(
                CitationResolution(
                    status="invalid_arguments", query=str(value), reason="每条引用必须是字符串。"
                ).to_dict()
            )
        else:
            results.append(_resolve(value, _ORIGINALS["__vendor__"]).to_dict())
    text = json.dumps(results, ensure_ascii=False, indent=2)
    return text, {"results": results}


def install(vendor: Any) -> None:
    """Install idempotently and retain originals for tests/inspection."""
    global _INSTALLED
    if _INSTALLED is vendor:
        return
    if _INSTALLED is not None:
        raise RuntimeError("citation router already installed on a different vendor module")
    _ORIGINALS["__vendor__"] = vendor
    for name in _PATH_TOOLS:
        if name in vendor.HANDLERS:
            original = vendor.HANDLERS[name]
            _ORIGINALS[name] = original
            vendor.HANDLERS[name] = _wrap_path_tool(name, original, vendor)
    if "find_provision" in vendor.HANDLERS:
        original = vendor.HANDLERS["find_provision"]
        _ORIGINALS["find_provision"] = original
        vendor.HANDLERS["find_provision"] = _wrap_find(original, vendor)

    vendor.HANDLERS["resolve_citation"] = _resolve_citation_tool
    # TOOLS 是 tools/list 的描述源；新增工具必须同时登记，否则客户端看不到。
    if not any(row[0] == "resolve_citation" for row in vendor.TOOLS):
        vendor.TOOLS.append(
            (
                "resolve_citation",
                "Deterministically resolve a Chinese law name and article number "
                "to real provision paths. Accepts 民法典第五百八十五条 or a pseudo "
                "path; never guesses when ambiguous.",
                {
                    "citation": {"type": "string", "description": "One law citation"},
                    "citations": {
                        "type": "array",
                        "items": {"type": "string"},
                        "maxItems": 100,
                        "description": "Several law citations",
                    },
                },
                [],
                _resolve_citation_tool,
            )
        )
        vendor.PROPERTIES["resolve_citation"] = ["citation", "citations"]
    _INSTALLED = vendor
    logger.info("Chinese citation resolver installed")
