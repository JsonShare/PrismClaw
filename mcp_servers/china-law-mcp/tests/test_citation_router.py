from __future__ import annotations

import pytest

from china_law_mcp.citation_router import install


class FakeVendor:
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
        self.PROPERTIES = {}

    def _find(self, args):
        self.calls.append(("find", args))
        return "search result", {"results": []}

    def _read(self, args):
        self.calls.append(("read", args))
        return "read result", {"path": args.get("path")}

    def corpus_head(self, corpus):
        return "sha"

    def acts_by_name(self, names, corpus, sha):
        if names == ["missing"]:
            return []
        return [(1.0, "法律/民法典", "民法典")]

    def act_dirs(self, corpus, sha):
        return ("法律/民法典",)

    def names_under(self, corpus, sha, folder):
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


def test_find_provision_returns_resolved_path_without_search(vendor):
    text, data = vendor.HANDLERS["find_provision"]({"query": "民法典第五百八十五条"})
    assert data["results"][0]["path"].endswith("第0585条.md")
    assert data["resolved_citation"]["status"] == "resolved"
    assert vendor.calls == []
    assert "可直接传给 read_law" in text


def test_read_law_rewrites_pseudo_path(vendor):
    _, data = vendor.HANDLERS["read_law"]({"path": "china/民法典/第五百八十五条"})
    assert data["path"] == "china/national/acts/法律/民法典/第0585条.md"
    assert vendor.calls[0][0] == "read"


def test_canonical_path_is_not_reinterpreted(vendor):
    path = "china/national/acts/法律/民法典/第0585条.md"
    vendor.HANDLERS["provision_history"]({"path": path})
    assert vendor.calls[0][1]["path"] == path


def test_ambiguity_returns_candidates(vendor):
    vendor.acts_by_name = lambda names, corpus, sha: [
        (1.0, "法律/民法典", "民法典"),
        (1.0, "其他/民法典", "民法典"),
    ]
    text, data = vendor.HANDLERS["read_law"]({"path": "民法典585"})
    assert data["status"] == "ambiguous_act"
    assert "其他/民法典" in text
    assert vendor.calls == []


def test_resolve_citation_tool_is_registered(vendor):
    assert "resolve_citation" in vendor.HANDLERS
    assert any(row[0] == "resolve_citation" for row in vendor.TOOLS)
    text, data = vendor.HANDLERS["resolve_citation"]({"citations": ["民法典585", "违约金"]})
    assert len(data["results"]) == 2
    assert data["results"][1]["status"] == "not_a_citation"
    assert "resolved" in text


def test_install_is_idempotent(vendor):

    wrapped = vendor.HANDLERS["read_law"]
    install(vendor)
    assert vendor.HANDLERS["read_law"] is wrapped
