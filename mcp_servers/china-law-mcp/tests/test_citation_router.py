from __future__ import annotations

import pytest

from china_law_mcp.citation_router import install


class FakeUserError(Exception):
    pass


class FakeCancelled(Exception):
    pass


class FakeVendor:
    UserError = FakeUserError
    Cancelled = FakeCancelled

    def __init__(self):
        self.calls = []
        self.HANDLERS = {
            "find_provision": self._find,
            "read_law": self._read,
            "provision_history": self._read,
            "compare_dates": self._read,
            "who_wrote": self._read,
        }
        self.TOOLS = []
        self.PROPERTIES = {
            name: ["path"]
            for name in (
                "find_provision",
                "read_law",
                "provision_history",
                "compare_dates",
                "who_wrote",
            )
        }
        self.PROPERTIES["read_law"] = ["path", "paths"]

    def checkpoint(self):
        return None

    def path_arg(self, value):
        if value.startswith("invalid/"):
            raise FakeUserError("invalid path")
        return value

    def _find(self, args):
        self.calls.append(("find", args))
        return "search result", {"results": []}

    def _read(self, args):
        self.calls.append(("read", args))
        return "read result", {"path": args.get("path")}

    def corpus_head(self, corpus="china/national/acts"):
        return "sha"

    def acts_by_name(self, names, corpus, sha):
        if names == ["missing"]:
            return []
        if names == ["劳动合同法"]:
            return [(1.0, "法律/劳动合同法", "劳动合同法")]
        return [(1.0, "法律/民法典", "民法典")]

    def act_dirs(self, corpus, sha):
        return ("法律/民法典", "法律/劳动合同法")

    def names_under(self, corpus, sha, folder):
        if folder == "法律/劳动合同法":
            return (f"{folder}/第040条.md", f"{folder}/第041条.md")
        return (f"{folder}/第0585条.md", f"{folder}/第0563条.md")

    def read_headings(self, corpus, sha, names):
        return {name: "第五百八十五条" for name in names}


@pytest.fixture
def vendor(monkeypatch):
    import china_law_mcp.citation_router as router

    monkeypatch.setattr(router, "_INSTALLED", None)
    monkeypatch.setattr(router, "_ORIGINALS", {})
    fake = FakeVendor()
    install(fake)
    return fake


def test_find_provision_always_delegates_search_and_pagination(vendor):
    args = {
        "query": "民法典第五百八十五条",
        "jurisdiction": "china/national/acts/法律",
        "offset": 20,
        "max_results": 5,
        "page": 4,
    }
    before = dict(args)

    text, data = vendor.HANDLERS["find_provision"](args)

    assert text == "search result"
    assert data == {"results": []}
    assert vendor.calls == [("find", before)]
    assert "resolved_citation" not in data


def test_find_provision_resolves_multiple_chinese_articles_before_search(vendor):
    text, data = vendor.HANDLERS["find_provision"](
        {"query": "劳动合同法 第四十条 第四十一条 裁员", "max_results": 15}
    )

    assert [row["path"] for row in data["results"]] == [
        "china/national/acts/法律/劳动合同法/第040条.md",
        "china/national/acts/法律/劳动合同法/第041条.md",
    ]
    assert data["read_as"] == "citation"
    assert data["citation_unresolved"] == ["裁员"]
    assert vendor.calls == []
    assert "第040条.md" in text and "第041条.md" in text


def test_find_provision_citation_miss_falls_back_to_vendor(vendor):
    text, data = vendor.HANDLERS["find_provision"]({"query": "劳动合同法 第九十九条 不存在的词"})

    assert text == "search result"
    assert data == {"results": []}
    assert [name for name, _ in vendor.calls] == ["find"]


def test_read_law_rewrites_pseudo_path(vendor):
    _, data = vendor.HANDLERS["read_law"]({"path": "china/民法典/第五百八十五条"})
    assert data["path"] == "china/national/acts/法律/民法典/第0585条.md"
    assert vendor.calls[0][0] == "read"


def test_canonical_path_is_not_reinterpreted(vendor):
    path = "china/national/acts/法律/民法典/第0585条.md"
    vendor.HANDLERS["provision_history"]({"path": path})
    assert vendor.calls[0][1]["path"] == path


def test_ambiguity_is_a_tool_error_with_candidates(vendor):
    vendor.acts_by_name = lambda names, corpus, sha: [
        (1.0, "法律/民法典", "民法典"),
        (1.0, "其他/民法典", "民法典"),
    ]
    with pytest.raises(FakeUserError) as exc_info:
        vendor.HANDLERS["read_law"]({"path": "民法典585"})
    message = str(exc_info.value)
    assert "多个法律目录" in message
    assert "其他/民法典" in message
    assert vendor.calls == []


def test_resolve_citation_tool_is_registered(vendor):
    assert "resolve_citation" in vendor.HANDLERS
    assert any(row[0] == "resolve_citation" for row in vendor.TOOLS)
    text, data = vendor.HANDLERS["resolve_citation"]({"citations": ["民法典585", "违约金"]})
    assert len(data["results"]) == 2
    assert data["results"][1]["status"] == "not_a_citation"
    assert "resolved" in text


def test_upstream_cancelled_is_not_wrapped_as_internal_failure(vendor):
    from china_law_mcp.citation_router import VendorBackend
    from china_law_mcp.citations import CitationConfig

    def _cancel():
        raise FakeCancelled()

    backend = VendorBackend(vendor, CitationConfig())
    with pytest.raises(FakeCancelled):
        backend._call(_cancel)


@pytest.mark.parametrize(
    "args",
    [{}, {"citation": ""}, {"citation": "   "}, {"citations": []}],
)
def test_empty_resolve_arguments_are_tool_errors(vendor, args):
    with pytest.raises(FakeUserError):
        vendor.HANDLERS["resolve_citation"](args)


def test_batch_limit_is_explicit_and_does_not_drop_silently(vendor, monkeypatch):
    import china_law_mcp.citation_router as router
    from china_law_mcp.citations import CitationConfig

    monkeypatch.setitem(router._ORIGINALS, "__config__", CitationConfig(batch_limit=1))

    _, data = vendor.HANDLERS["resolve_citation"]({"citations": ["民法典585", "民法典563"]})

    assert data["received"] == 2
    assert data["limit"] == 1
    assert data["truncated"] is True
    assert data["partial"] is True
    assert len(data["results"]) == 1


def test_act_file_and_heading_indexes_are_request_cached(vendor):
    from china_law_mcp.citation_router import VendorBackend
    from china_law_mcp.citations import CitationConfig, CitationResolver

    calls = {"names": 0, "headings": 0}
    original_names = vendor.names_under
    original_headings = vendor.read_headings

    def _names(*args):
        calls["names"] += 1
        return original_names(*args)

    def _headings(*args):
        calls["headings"] += 1
        return original_headings(*args)

    vendor.names_under = _names
    vendor.read_headings = _headings
    config = CitationConfig()
    resolver = CitationResolver(VendorBackend(vendor, config), config)

    first = resolver.resolve("民法典第9998条")
    second = resolver.resolve("民法典第9999条")

    assert first.status == second.status == "article_not_found"
    assert calls == {"names": 1, "headings": 1}


def test_preflight_path_arg_uses_the_same_request_resolution(vendor):
    validated = []

    def _original_handle(method, mid, params):
        path = params["arguments"]["path"]
        validated.append(vendor.path_arg(path))
        return {"isError": False}

    import china_law_mcp.citation_router as router

    wrapped = router._wrap_handle(_original_handle)
    wrapped(
        "tools/call",
        1,
        {"name": "provision_history", "arguments": {"path": "民法典585"}},
    )

    assert validated[0].endswith("第0585条.md")


def test_handle_adds_structured_resolution_to_user_error(vendor):
    import china_law_mcp.citation_router as router

    def _original_handle(method, mid, params):
        try:
            vendor.HANDLERS["read_law"](params["arguments"])
        except FakeUserError as exc:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
        raise AssertionError("expected citation failure")

    wrapped = router._wrap_handle(_original_handle)
    reply = wrapped(
        "tools/call",
        7,
        {"name": "read_law", "arguments": {"path": "民法典9999"}},
    )

    error = reply["result"]["structuredContent"]["error"]
    assert error["type"] == "citation_resolution"
    assert error["status"] == "article_not_found"
    assert error["resolution"]["article"] == 9999
    assert error["resolution"]["corpus"] == "china/national/acts"


def test_install_is_idempotent(vendor):

    wrapped = vendor.HANDLERS["read_law"]
    install(vendor)
    assert vendor.HANDLERS["read_law"] is wrapped
