from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

from china_law_mcp import official

VENDOR_TOOLS = official.VENDOR_TOOLS
if str(VENDOR_TOOLS) not in sys.path:
    sys.path.insert(0, str(VENDOR_TOOLS))

import mcp_server  # noqa: E402


class FakeIndex:
    def __init__(self, paths):
        self.paths = paths
        self.queries = []

    def head_matches(self, sha):
        return True

    def candidate_count(self, query, *, prefix=None):
        rows = self.paths.get(query)
        return None if rows is None else len(rows)

    def candidate_paths(self, query, limit, *, prefix=None):
        self.queries.append((query, limit, prefix))
        return self.paths.get(query)

    def lines(self, query, corpus, rev, names, most=None):
        return {name: [] for name in names}


def _original(rows=None):
    calls = []

    def run(args):
        calls.append(args)
        return "vendor", {"results": rows or []}

    return run, calls


def test_scope_pathspec_narrows_every_grep_in_the_act():
    cmd = [
        "git",
        "grep",
        "--threads=5",
        "-i",
        "-I",
        "-E",
        "-e",
        "^(#|heading:|title:).*(第四十条)",
        "018625",
        "--",
        "*.md",
    ]

    got = official._scope_grep_cmd(
        cmd, "china/national/acts/法律/劳动合同法", "china/national/acts"
    )

    assert got[-1] == ":(glob)法律/劳动合同法/**/*.md"


def test_scope_pathspec_is_not_added_for_the_whole_corpus():
    cmd = ["git", "grep", "-e", "裁员", "sha", "--", "*.md"]
    assert official._scope_grep_cmd(cmd, "china/national/acts", "china/national/acts") is cmd
    assert official._scope_grep_cmd(cmd, "", "china/national/acts") is cmd


def test_scope_pathspec_leaves_non_grep_commands_untouched():
    cmd = ["git", "show", "sha:README.md"]
    assert official._scope_grep_cmd(cmd, "china/national/acts/法律", "china/national/acts") is cmd


def test_scope_pathspec_handles_a_single_file_scope():
    cmd = ["git", "grep", "x", "sha", "--", "*.md"]
    scope = "china/national/acts/法律/劳动合同法/第040条.md"
    got = official._scope_grep_cmd(cmd, scope, "china/national/acts")
    assert got[-1] == "法律/劳动合同法/第040条.md"


def test_scope_pathspec_rejects_wildcards_in_user_scope():
    cmd = ["git", "grep", "x", "sha", "--", "*.md"]
    scope = "china/national/acts/法律/*"
    assert official._scope_grep_cmd(cmd, scope, "china/national/acts") is cmd


def test_git_run_wrapper_applies_the_current_scope(monkeypatch):
    calls = []

    def record(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok")

    monkeypatch.setattr(mcp_server, "git_run", record)
    monkeypatch.setattr(
        mcp_server,
        "_call",
        SimpleNamespace(scope="china/national/acts/法律/劳动合同法"),
    )
    official._mount_find_fastpath(mcp_server, None, "china/national/acts")

    mcp_server.git_run(["git", "grep", "x", "sha", "--", "*.md"])

    assert calls[0][-1] == ":(glob)法律/劳动合同法/**/*.md"
    mcp_server.git_run(["git", "show", "sha:README.md"])
    assert calls[1] == ["git", "show", "sha:README.md"]


def test_keyword_find_returns_heading_rows_from_fts_candidates(monkeypatch):
    name = "法律/劳动合同法/第040条.md"
    index = FakeIndex({"裁员": [name]})
    monkeypatch.setattr(mcp_server, "search_index", index)
    monkeypatch.setattr(mcp_server, "scope_arg", lambda args: args.get("jurisdiction", ""))
    monkeypatch.setattr(mcp_server, "acts_named", lambda query, scope: [])
    monkeypatch.setattr(mcp_server, "corpus_head", lambda corpus: "sha")
    monkeypatch.setattr(mcp_server, "names_of", lambda corpus, sha: (name,))
    monkeypatch.setattr(
        mcp_server,
        "read_headings",
        lambda corpus, sha, names: {name: "第四十条 裁员"},
    )
    original, calls = _original()

    wrapped = official._keyword_find_wrapper(mcp_server, original)
    text, data = wrapped({"query": "裁员", "jurisdiction": "china/national/acts", "max_results": 5})

    assert calls == []
    assert data["read_as"] == "index"
    assert data["results"] == [
        {
            "path": "china/national/acts/法律/劳动合同法/第040条.md",
            "heading": "第四十条 裁员",
            "score": 10,
            "matched_in": "heading",
        }
    ]
    assert "第040条.md" in text


def test_bare_article_numbers_use_path_index_without_fts(monkeypatch):
    names = (
        "法律/劳动合同法/第040条.md",
        "法律/劳动合同法/第041条.md",
        "法律/劳动合同法/第042条.md",
    )
    monkeypatch.setattr(mcp_server, "search_index", None)
    monkeypatch.setattr(mcp_server, "scope_arg", lambda args: "")
    monkeypatch.setattr(mcp_server, "acts_named", lambda query, scope: [])
    monkeypatch.setattr(mcp_server, "corpus_head", lambda corpus: "sha")
    monkeypatch.setattr(mcp_server, "names_of", lambda corpus, sha: names)
    monkeypatch.setattr(
        mcp_server,
        "read_headings",
        lambda corpus, sha, wanted: {n: "第四十条" for n in wanted},
    )
    original, calls = _original()
    wrapped = official._keyword_find_wrapper(mcp_server, original)

    text, data = wrapped({"query": "第四十条 第四十一条", "max_results": 15})

    assert calls == []
    assert [r["path"] for r in data["results"]] == [
        "china/national/acts/法律/劳动合同法/第040条.md",
        "china/national/acts/法律/劳动合同法/第041条.md",
    ]
    assert data["read_as"] == "index"


def test_keyword_find_skips_fts_when_head_is_stale(monkeypatch):
    class Stale(FakeIndex):
        def head_matches(self, sha):
            return False

    index = Stale({"裁员": ["a.md"]})
    original, calls = _original()
    monkeypatch.setattr(mcp_server, "search_index", index)
    monkeypatch.setattr(mcp_server, "scope_arg", lambda args: "")
    monkeypatch.setattr(mcp_server, "acts_named", lambda query, scope: [])
    monkeypatch.setattr(mcp_server, "corpus_head", lambda corpus: "sha")

    wrapped = official._keyword_find_wrapper(mcp_server, original)
    assert wrapped({"query": "裁员"})[0] == "vendor"
    assert len(calls) == 1
    assert index.queries == []


def test_keyword_find_leaves_act_names_to_vendor(monkeypatch):
    original, calls = _original()
    monkeypatch.setattr(mcp_server, "search_index", FakeIndex({}))
    monkeypatch.setattr(mcp_server, "scope_arg", lambda args: "")
    monkeypatch.setattr(mcp_server, "acts_named", lambda query, scope: [{"path": "act"}])

    wrapped = official._keyword_find_wrapper(mcp_server, original)
    wrapped({"query": "劳动合同法"})

    assert len(calls) == 1


def test_keyword_find_leaves_multiword_queries_to_vendor(monkeypatch):
    original, calls = _original()
    monkeypatch.setattr(mcp_server, "search_index", FakeIndex({}))

    wrapped = official._keyword_find_wrapper(mcp_server, original)
    for query in ["合同 成立", "违约金，利息", '合同 "成立"']:
        wrapped({"query": query})

    assert len(calls) == 3


def test_mount_search_index_returns_the_index_for_find_fastpath(tmp_path, monkeypatch):
    """Regression: a successful mount must not return implicit None."""
    acts = tmp_path / "china-law"
    acts.mkdir()
    fts = tmp_path / "law-fts"
    fts.mkdir()
    (fts / "law-fts.db").write_bytes(b"placeholder")

    class StubIndex:
        def __init__(self, db):
            self.db = db

    monkeypatch.setattr("china_law_mcp.index.hooks.LawIndex", StubIndex)
    got = official._mount_search_index(mcp_server, acts)
    assert isinstance(got, StubIndex)


def test_keyword_find_falls_back_when_index_fails(monkeypatch):
    original, calls = _original()

    class Broken(FakeIndex):
        def head_matches(self, sha):
            raise RuntimeError("index unavailable")

    monkeypatch.setattr(mcp_server, "search_index", Broken({}))
    monkeypatch.setattr(mcp_server, "scope_arg", lambda args: "")
    monkeypatch.setattr(mcp_server, "acts_named", lambda query, scope: [])
    monkeypatch.setattr(mcp_server, "corpus_head", lambda corpus: "sha")

    wrapped = official._keyword_find_wrapper(mcp_server, original)
    assert wrapped({"query": "裁员"})[0] == "vendor"
    assert len(calls) == 1
